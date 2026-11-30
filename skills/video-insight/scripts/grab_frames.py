#!/usr/bin/env python3
"""Grab exact frames by timestamp, optionally cropped & zoomed.

Any timeline assertion you are about to write down must survive one of these
grabs — "looked right in the mosaic" is not evidence.

Usage:
    python grab_frames.py <input> --at "5.0,10.5" [--output-dir DIR] [--label NAME]
    python grab_frames.py <input> --range "4.0:5.3" --step 0.5
        [--output-dir DIR]                  even-step scan window (inclusive end),
                                            expands to the equivalent --at list
    python grab_frames.py <input> --at "20.5" --crop 720x80+0+930 --zoom 6
        [--flags neighbor|lanczos] [--output-dir DIR]
    python grab_frames.py <input> --around 9.87 [--before 0.4] [--after 1.4]
        [--step 0.2] [--tile 5x2] [--cell-width 360] [--output-dir DIR]
                                            filmstrip: the frames around T in
                                            one image, each cell stamped with
                                            its own timestamp

--at, --range and --around are mutually exclusive; exactly one is required. A
scan window should stay narrow — frame count is (T2-T1)/step + 1 ffmpeg calls.

Outputs:
    evidence/keyframes/<label>_<t>s.jpg    whole frame (scaled down only past --long-edge)
    evidence/crops/<label>_<t>s_<WxH>_x<zoom>.png   when --crop is given
    evidence/filmstrip/<label>_around_<t>s_<COLS>x<ROWS>.jpg   with --around
    data/grabs.json                        every grab so far: where, with what params

Crop records carry `effective_zoom`: image readers downscale anything longer
than --long-edge (default 2000 px), so a zoomed crop larger than that arrives
smaller than requested. Crop a smaller region to magnify further.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    LONG_EDGE_DEFAULT,
    default_output_dir,
    fail_manifest,
    find_font,
    fmt_label,
    label_filter,
    read_json,
    run,
    update_manifest,
    write_json,
)
from extract_frames import video_dims  # noqa: E402

CROP_RE = re.compile(r"(\d+)x(\d+)\+(\d+)\+(\d+)")


def parse_crop(spec: str) -> tuple[int, int, int, int]:
    match = CROP_RE.fullmatch(spec.strip())
    if not match:
        raise ValueError(f"crop must look like 720x120+0+915, got: {spec}")
    return tuple(int(g) for g in match.groups())  # type: ignore[return-value]


def parse_range(spec: str) -> tuple[float, float]:
    parts = spec.split(":")
    if len(parts) != 2:
        raise ValueError(f"range must look like 4.0:5.3, got: {spec}")
    return float(parts[0]), float(parts[1])


def expand_range(t1: float, t2: float, step: float) -> list[float]:
    """Expand an even-step scan window into explicit timestamps (end inclusive)."""
    if step <= 0:
        raise ValueError(f"step must be > 0, got: {step}")
    if t2 < t1:
        raise ValueError(f"range end before start: {t1}:{t2}")
    times: list[float] = []
    i = 0
    while True:
        t = round(t1 + i * step, 3)
        if t > t2 + 1e-9:
            break
        times.append(t)
        i += 1
    return times


def expand_around(t: float, before: float, after: float, step: float) -> list[float]:
    """Filmstrip timestamps: t-before to t+after inclusive, never below 0, in order."""
    if before < 0 or after < 0:
        raise ValueError(f"before/after must be >= 0, got: {before}/{after}")
    return list(dict.fromkeys(expand_range(max(0.0, t - before), t + after, step)))


def effective_zoom(crop: tuple[int, int, int, int], zoom: int, long_edge: int) -> float:
    """Magnification that survives the reader's long-edge downscale."""
    longest = max(crop[0], crop[1]) * zoom
    if not longest:
        return float(zoom)
    return round(zoom * min(1.0, long_edge / longest), 2)


def fit_scale(width: int, height: int, long_edge: int) -> str | None:
    """'W:H' bringing a frame's long edge down to long_edge, or None when it fits."""
    longest = max(width, height)
    if longest <= long_edge:
        return None
    factor = long_edge / longest
    w = max(2, int(round(width * factor)))
    h = max(2, int(round(height * factor)))
    return f"{w - w % 2}:{h - h % 2}"


def grab(
    input_path: Path,
    t: float,
    target: Path,
    *,
    crop: tuple[int, int, int, int] | None = None,
    zoom: int = 4,
    flags: str = "neighbor",
    label: str | None = None,
    scale: str | None = None,
) -> dict:
    """Grab the frame at t into target; returns its record for grabs.json.

    crop+zoom magnify one region, scale (an ffmpeg W:H) resizes the whole
    frame, label is a drawtext filter stamping the cell's own time.
    """
    filters: list[str] = []
    if crop:
        w, h, x, y = crop
        filters.append(f"crop={w}:{h}:{x}:{y}")
        filters.append(f"scale=iw*{zoom}:ih*{zoom}:flags={flags}")
    elif scale:
        filters.append(f"scale={scale}:flags=lanczos")
    if label:
        filters.append(label)
    # mjpeg 拒绝有限色域 YUV（ffmpeg 8+ 需要 strict unofficial）；t 越过最后一帧时
    # input seek 取不到帧，向前回退 0.2s 重试一次。
    last_err: Exception | None = None
    for attempt, t_eff in enumerate((t, max(0.0, round(t - 0.2, 3)))):
        cmd = ["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{t_eff:.3f}", "-i", str(input_path)]
        if filters:
            cmd += ["-vf", ",".join(filters)]
        cmd += ["-frames:v", "1", "-q:v", "2", "-strict", "unofficial", "-y", str(target)]
        try:
            run(cmd)
            if target.exists():
                record = {
                    "type": "crop" if crop else "keyframe",
                    "t": t,
                    "file": str(target),
                    "crop": "x".join(map(str, crop[:2])) + "+" + "+".join(map(str, crop[2:])) if crop else None,
                    "zoom": zoom if crop else None,
                    "flags": flags if crop else None,
                    "scale": scale,
                    "labelled": bool(label),
                }
                if attempt:
                    record["t_effective"] = t_eff
                return record
        except Exception as exc:
            last_err = exc
    raise last_err or RuntimeError(f"no frame produced at t={t} (past last frame?)")


def tile_frames(
    input_path: Path,
    out_dir: Path,
    times: list[float],
    *,
    name: str,
    tile: str,
    cell_width: int,
    long_edge: int,
    font: str | None,
    dims: tuple[int, int, int],
    subdir: str = "filmstrip",
    tag: str | None = None,
) -> dict:
    """One tiled image of the frames at `times`, each cell stamped with its own time.

    `tag` tells filmstrips apart in the file name; a sheet without one is
    named after `name` alone, so re-running a script overwrites its own
    products instead of piling up copies."""
    cols, rows = (int(x) for x in tile.split("x"))
    width, height, _ = dims
    # Cells as large as the long-edge budget allows in both directions.
    cell_w = min(cell_width, long_edge // cols, (long_edge // rows) * width // height)
    cell_w = max(2, cell_w - cell_w % 2)
    dropped = max(0, len(times) - cols * rows)
    times = times[: cols * rows]

    target_dir = out_dir / "evidence" / subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{name}_{tag}" if tag else name
    tmp = out_dir / "tmp" / f"{subdir}_{stem}"
    tmp.mkdir(parents=True, exist_ok=True)
    labelled = False
    try:
        for i, moment in enumerate(times):
            label = label_filter(font, 16, text=fmt_label(moment)) if font else None
            cell = grab(input_path, moment, tmp / f"f{i:02d}.png", crop=None, zoom=1,
                        flags="neighbor", label=label, scale=f"{cell_w}:-2")
            labelled = labelled or bool(cell["labelled"])
        target = target_dir / f"{stem}_{cols}x{rows}.jpg"
        run([
            "ffmpeg", "-hide_banner", "-nostats", "-start_number", "0",
            "-i", str(tmp / "f%02d.png"), "-vf", f"tile={cols}x{rows}",
            "-frames:v", "1", "-q:v", "3", "-y", str(target),
        ])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            (out_dir / "tmp").rmdir()
        except OSError:
            pass
    return {
        "type": "sheet",
        "name": name,
        "tag": tag,
        "t": times[0] if times else None,
        "times": times,
        "tile": f"{cols}x{rows}",
        "cell_width": cell_w,
        "frames_dropped": dropped,
        "time_labels": labelled,
        "file": str(target),
    }


def filmstrip(
    input_path: Path,
    out_dir: Path,
    t: float,
    *,
    name: str,
    before: float,
    after: float,
    step: float,
    tile: str,
    cell_width: int,
    long_edge: int,
    font: str | None,
    dims: tuple[int, int, int],
) -> dict:
    """Filmstrip: tile_frames over the frames from t-before to t+after."""
    record = tile_frames(
        input_path, out_dir, expand_around(t, before, after, step),
        name=name, tile=tile, cell_width=cell_width, long_edge=long_edge,
        font=font, dims=dims, tag=f"around_{t:g}s",
    )
    record.update(type="filmstrip", t=t)
    return record


def merge_grabs(grabs_path: Path, input_path: Path, records: list[dict]) -> dict:
    """This run's records on top of earlier ones pointing at the same video,
    replacing any that were re-grabbed to the same file."""
    prior = {}
    if grabs_path.exists():
        try:
            prior = read_json(grabs_path)
        except Exception:
            prior = {}
    old = prior.get("grabs", []) if prior.get("input") == str(input_path) else []
    replaced = {record["file"] for record in records}
    return {
        "input": str(input_path),
        "seek": "input seek + decode (accurate frame at requested t)",
        "grabs": [g for g in old if g.get("file") not in replaced] + records,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input")
    parser.add_argument("--at", default=None,
                        help="Comma-separated timestamps in seconds, e.g. \"5.0,10.5,20.37\"")
    parser.add_argument("--range", dest="range_spec", default=None,
                        help="Even-step scan window T1:T2 (end inclusive); expands to the "
                             "equivalent --at list. Keep the window narrow.")
    parser.add_argument("--around", type=float, default=None,
                        help="Filmstrip centred on this timestamp; spans --before .. --after")
    parser.add_argument("--step", type=float, default=None,
                        help="Frame step in seconds for --range (default 0.5) and --around (default 0.2)")
    parser.add_argument("--before", type=float, default=0.4,
                        help="Filmstrip span before --around (default 0.4)")
    parser.add_argument("--after", type=float, default=1.4,
                        help="Filmstrip span after --around (default 1.4)")
    parser.add_argument("--tile", default="5x2", help="Filmstrip layout COLSxROWS (default 5x2)")
    parser.add_argument("--cell-width", type=int, default=360,
                        help="Filmstrip cell width in px, narrowed to respect --long-edge (default 360)")
    parser.add_argument("--crop", default=None, help="Region crop WxH+X+Y; switches to crop mode")
    parser.add_argument("--zoom", type=int, default=4, help="Crop upscale factor (default 4; 4-8 recommended)")
    parser.add_argument("--flags", choices=("neighbor", "lanczos"), default="neighbor",
                        help="Upscale interpolation: neighbor for text/pixels, lanczos for photos")
    parser.add_argument("--long-edge", type=int, default=LONG_EDGE_DEFAULT,
                        help="Long edge image readers stop downscaling at (default 2000)")
    parser.add_argument("--no-labels", action="store_true",
                        help="Skip stamping filmstrip cells with their time")
    parser.add_argument("--label", default=None, help="Filename prefix (default: input slug)")
    parser.add_argument("--output-dir", default=None)
    args = parser.parse_args(argv)

    if sum(bool(x) for x in (args.at, args.range_spec, args.around is not None)) != 1:
        parser.error("exactly one of --at / --range / --around is required")

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        print(json.dumps({"error": f"input not found: {input_path}"}))
        return 1
    out_dir = (
        Path(args.output_dir).expanduser().resolve()
        if args.output_dir
        else default_output_dir(input_path)
    )
    from _common import slugify

    label = args.label or slugify(str(input_path))
    crop = parse_crop(args.crop) if args.crop else None
    font = None if args.no_labels else find_font()
    step = args.step if args.step is not None else (0.2 if args.around is not None else 0.5)

    records: list[dict] = []
    outputs: list[Path] = []
    try:
        if args.around is not None:
            if crop:
                raise ValueError("--crop does not combine with --around; crop the filmstrip's frames in a script instead")
            record = filmstrip(
                input_path, out_dir, args.around, name=label,
                before=args.before, after=args.after, step=step, tile=args.tile,
                cell_width=args.cell_width, long_edge=args.long_edge, font=font,
                dims=video_dims(input_path),
            )
            records.append(record)
            outputs.append(Path(record["file"]))
        else:
            subdir = "crops" if crop else "keyframes"
            target_dir = out_dir / "evidence" / subdir
            target_dir.mkdir(parents=True, exist_ok=True)
            if args.range_spec:
                t1, t2 = parse_range(args.range_spec)
                times = expand_range(t1, t2, step)
            else:
                times = [float(x) for x in args.at.split(",") if x.strip()]
            scale = None
            if not crop:
                width, height, _ = video_dims(input_path)
                scale = fit_scale(width, height, args.long_edge)
            for t in times:
                if crop:
                    w, h, _, _ = crop
                    name = f"{label}_{t:g}s_{w}x{h}_x{args.zoom}.png"
                else:
                    name = f"{label}_{t:g}s.jpg"
                target = target_dir / name
                record = grab(input_path, t, target, crop=crop, zoom=args.zoom,
                              flags=args.flags, scale=scale)
                if crop:
                    record["effective_zoom"] = effective_zoom(crop, args.zoom, args.long_edge)
                    record["zoom_clipped"] = record["effective_zoom"] < args.zoom
                records.append(record)
                outputs.append(target)

        grabs_path = out_dir / "data" / "grabs.json"
        write_json(grabs_path, merge_grabs(grabs_path, input_path, records))
        outputs.append(grabs_path)
        record = update_manifest(out_dir, "grab_frames", status="ok", outputs=outputs,
                                 extra={"grabs": len(records)})
        clipped = [r["t"] for r in records if r.get("zoom_clipped")]
        summary = {"grabbed": len(records), "status": record["status"]}
        if args.around is not None:
            summary.update({"filmstrip": records[0]["file"],
                            "frames": len(records[0]["times"]),
                            "time_labels": records[0]["time_labels"]})
        if clipped:
            summary["zoom_clipped"] = clipped
            summary["hint"] = (f"crop output longer than --long-edge {args.long_edge} is "
                               "downscaled by image readers; crop a smaller region to magnify further")
        print(json.dumps(summary, ensure_ascii=False))
        return 0
    except ValueError as exc:
        print(json.dumps({"error": f"bad time/crop spec: {exc}"}, ensure_ascii=False))
        return 1
    except Exception as exc:
        fail_manifest(out_dir, "grab_frames", exc)
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
