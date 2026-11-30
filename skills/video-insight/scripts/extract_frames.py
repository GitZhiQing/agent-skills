#!/usr/bin/env python3
"""Extract per-second overview tiles + a subtitle timeline strip.

Every image cell gets its exact timestamp recorded in JSON, taken from
ffmpeg's own showinfo output, so no one has to infer "which second is this
cell" from a grid position. When ffmpeg has drawtext and a font is found, the
same timestamp is burned into each cell (top-left); the JSON stays the source
of truth and `time_labels: false` says the burn-in was skipped.

Usage:
    python extract_frames.py <input> [--output-dir DIR] [--fps 1]
        [--tile 4x2] [--scale-width 360] [--long-edge 2000] [--no-labels]
        [--strip-crop WxH+X+Y] [--strip-cols 2] [--strip-cells N] [--no-strip]

Outputs:
    evidence/overview/overview_NN.jpg      tile mosaic (default 8 cells each)
    evidence/subtitle-strip/strip_NN.jpg   subtitle band grid (default 2 columns)
    data/frames_overview.json              per-image cell -> exact pts map
    data/frames_subtitle_strip.json        per-image cell -> exact pts map

Both products keep their long edge within --long-edge (default 2000 px, where
common image readers stop downscaling), so cells arrive at the resolution they
were rendered at. The subtitle strip lays --strip-cols cells per row and fills
the height with rows; --strip-cells overrides the auto-computed cells per image.

Default subtitle strip crop is proportional to the 720x1280 finance template
(y = 71.5% of height, h = 9.4% of height, full width); override with
--strip-crop WxH+X+Y when the layout differs.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    LONG_EDGE_DEFAULT,
    default_output_dir,
    fail_manifest,
    find_font,
    label_filter,
    run,
    update_manifest,
    write_json,
)

SHOWINFO_RE = re.compile(r"n:\s*(\d+)\s+pts:\s*\d+\s+pts_time:([\d.]+)")
CROP_RE = re.compile(r"(\d+)x(\d+)\+(\d+)\+(\d+)")


def parse_showinfo(stderr: str) -> dict[int, float]:
    """Map frame index n -> exact pts_time, straight from ffmpeg."""
    mapping: dict[int, float] = {}
    for match in SHOWINFO_RE.finditer(stderr):
        mapping[int(match.group(1))] = float(match.group(2))
    return mapping


def video_dims(input_path: Path) -> tuple[int, int, float]:
    proc = run(
        [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_streams", str(input_path),
        ]
    )
    streams = json.loads(proc.stdout).get("streams", [])
    for stream in streams:
        if stream.get("codec_type") == "video":
            rate = stream.get("avg_frame_rate") or "0/1"
            try:
                num, _, den = rate.partition("/")
                fps = float(num) / float(den or 1) if float(den or 1) else 0.0
            except ValueError:
                fps = 0.0
            return int(stream["width"]), int(stream["height"]), fps
    raise RuntimeError(f"no video stream in {input_path}")


def duration_of(input_path: Path) -> float:
    proc = run(
        [
            "ffprobe", "-v", "quiet", "-print_format", "json",
            "-show_format", str(input_path),
        ]
    )
    try:
        return float(json.loads(proc.stdout)["format"]["duration"])
    except (KeyError, ValueError):
        return 0.0


def parse_crop(spec: str) -> str:
    """Validate 'WxH+X+Y' and return an ffmpeg crop=w:h:x:y expression."""
    match = re.fullmatch(r"(\d+)x(\d+)\+(\d+)\+(\d+)", spec.strip())
    if not match:
        raise ValueError(f"--strip-crop must look like 720x120+0+915, got: {spec}")
    return ":".join(match.groups())


def crop_rect(spec: str) -> tuple[int, int, int, int]:
    """'WxH+X+Y' -> (w, h, x, y)."""
    match = CROP_RE.fullmatch(spec.strip())
    if not match:
        raise ValueError(f"--strip-crop must look like 720x120+0+915, got: {spec}")
    return tuple(int(group) for group in match.groups())  # type: ignore[return-value]


def _even(value: float) -> int:
    """Round to an even pixel count of at least 2 (yuv420p needs even edges)."""
    rounded = max(2, int(round(value)))
    return rounded - (rounded % 2)


def strip_layout(
    band_w: int, band_h: int, cols: int, long_edge: int, n_samples: int | None = None
) -> tuple[int, int, int, int]:
    """(cell_w, cell_h, rows, cells_per_image) for the subtitle strip.

    Cells keep the band's aspect after scaling so `cols` of them fit the
    long-edge budget; rows then fill the remaining height (at least one). With
    n_samples (a short clip) rows stop at what the frames need, so no image is
    mostly black padding.
    """
    cols = max(1, int(cols))
    cell_w = _even(min(int(band_w), int(long_edge)) // cols)
    cell_h = _even(band_h * cell_w / band_w)
    rows = max(1, int(long_edge) // cell_h)
    if n_samples:
        rows = min(rows, math.ceil(n_samples / cols))
    return cell_w, cell_h, rows, cols * rows


def extract_tiles(
    input_path: Path,
    out_dir: Path,
    *,
    fps: float,
    tile: str,
    filters: list[str | None],
    subdir: str,
    stem: str,
) -> tuple[list[Path], dict[int, float]]:
    """fps-sample -> the caller's filters (crop / scale / label) -> showinfo -> tile.

    Returns the images and their per-frame timestamps."""
    graph = ",".join(
        [f"fps={fps}", *[item for item in filters if item], "showinfo", f"tile={tile}"]
    )
    target = out_dir / "evidence" / subdir
    target.mkdir(parents=True, exist_ok=True)
    proc = run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(input_path),
            "-vf", graph, "-y", str(target / f"{stem}_%02d.jpg"),
        ],
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tile extraction failed:\n{proc.stderr[-2000:]}")
    images = sorted(target.glob(f"{stem}_*.jpg"))
    return images, parse_showinfo(proc.stderr)


def cells_for(images: list[Path], stamps: dict[int, float], cells_per_image: int) -> list[dict]:
    """Build per-image cell manifests; missing stamps mark padded cells."""
    result = []
    for image_index, image in enumerate(images):
        cells = []
        for cell in range(cells_per_image):
            g = image_index * cells_per_image + cell
            cells.append(
                {
                    "cell": cell,
                    "frame_index": g,
                    "t_exact": stamps.get(g),  # None => padding after the last frame
                }
            )
        result.append({"file": image.name, "cells": cells})
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input", help="Video file path")
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--fps", type=float, default=1.0, help="Sampling rate (default 1 = one frame per second)")
    parser.add_argument("--tile", default="4x2", help="Tile layout COLSxROWS (default 4x2)")
    parser.add_argument("--scale-width", type=int, default=360, help="Overview cell width in the mosaic (default 360)")
    parser.add_argument("--long-edge", type=int, default=LONG_EDGE_DEFAULT,
                        help="Max long edge in px for tiled images; strip rows are computed from it (default 2000)")
    parser.add_argument("--no-labels", action="store_true",
                        help="Skip burning timestamps into cells (the JSON keeps them)")
    parser.add_argument("--strip-crop", default=None,
                        help="Subtitle strip crop 'WxH+X+Y'; default = full width, y=71.5%%h, h=9.4%%h")
    parser.add_argument("--strip-cols", type=int, default=2,
                        help="Subtitle strip cells per row; each cell is the band scaled to fit --long-edge (default 2)")
    parser.add_argument("--strip-cells", type=int, default=None,
                        help="Explicit cells per strip image; default = cols x rows computed from --long-edge")
    parser.add_argument("--no-strip", action="store_true", help="Skip the subtitle strip")
    args = parser.parse_args(argv)

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        print(json.dumps({"error": f"input not found: {input_path}"}))
        return 1
    out_dir = (
        Path(args.output_dir).expanduser().resolve()
        if args.output_dir
        else default_output_dir(input_path)
    )

    try:
        width, height, _ = video_dims(input_path)
        duration = duration_of(input_path)
        cols, rows = (int(x) for x in args.tile.split("x"))
        cells_per_image = cols * rows
        n_samples = math.ceil(duration * args.fps) if duration else None

        font = None if args.no_labels else find_font()
        overview_label = label_filter(font, 16)
        labels_on = overview_label is not None

        images, stamps = extract_tiles(
            input_path, out_dir,
            fps=args.fps, tile=args.tile,
            filters=[f"scale={args.scale_width}:-2:flags=lanczos", overview_label],
            subdir="overview", stem="overview",
        )
        overview_manifest = {
            "input": str(input_path),
            "sampling": f"fps={args.fps} (round=near: cell content = source frame closest to t_exact)",
            "tile": args.tile,
            "scale_width": args.scale_width,
            "time_labels": labels_on,
            "label_note": ("each cell carries its sampling time in the top-left corner (the same value as t_exact, ±0.5s at fps=1)"
                           if labels_on else "drawtext or a font is missing: read t_exact here, nothing is burned in"),
            "video": {"width": width, "height": height, "duration_s": duration},
            "expected_images": math.ceil(n_samples / cells_per_image) if n_samples else None,
            "images": cells_for(images, stamps, cells_per_image),
        }

        outputs = list(images)
        data_dir = out_dir / "data"
        overview_json = data_dir / "frames_overview.json"
        write_json(overview_json, overview_manifest)
        outputs.append(overview_json)

        strip_images: list[Path] = []
        strip_grid: list[int] | None = None
        if not args.no_strip:
            if args.strip_crop:
                crop = parse_crop(args.strip_crop)
                band_w, band_h, _, _ = crop_rect(args.strip_crop)
            else:
                band_h = int(height * 0.094)
                band_w = width
                crop = f"{width}:{band_h}:0:{int(height * 0.715)}"
            cell_w, cell_h, strip_rows, cells_per_strip = strip_layout(
                band_w, band_h, args.strip_cols, args.long_edge, n_samples
            )
            if args.strip_cells:
                # Explicit count wins; rows follow from the column count.
                cells_per_strip = max(1, args.strip_cells)
                strip_rows = math.ceil(cells_per_strip / max(1, args.strip_cols))
            strip_grid = [max(1, args.strip_cols), strip_rows]
            strip_label = label_filter(font, max(9, min(18, round(cell_h * 0.3))))
            strip_images, strip_stamps = extract_tiles(
                input_path, out_dir,
                fps=args.fps, tile=f"{strip_grid[0]}x{strip_rows}",
                filters=[f"crop={crop}", f"scale={cell_w}:{cell_h}:flags=lanczos", strip_label],
                subdir="subtitle-strip", stem="strip",
            )
            strip_manifest = {
                "input": str(input_path),
                "sampling": f"fps={args.fps} (round=near: cell content = source frame closest to t_exact)",
                "crop": crop,
                "grid": {"cols": strip_grid[0], "rows": strip_rows, "cell": [cell_w, cell_h]},
                "long_edge": args.long_edge,
                "time_labels": strip_label is not None,
                "note": "each cell = one sampling interval of the subtitle band; row-major: left to right, then down",
                "images": cells_for(strip_images, strip_stamps, cells_per_strip),
            }
            strip_json = data_dir / "frames_subtitle_strip.json"
            write_json(strip_json, strip_manifest)
            outputs.append(strip_json)
            outputs.extend(strip_images)

        record = update_manifest(
            out_dir, "extract_frames", status="ok", outputs=outputs,
            extra={
                "overview_images": len(images),
                "overview_expected": overview_manifest["expected_images"],
                "strip_images": len(strip_images),
                "time_labels": labels_on,
            },
        )
        print(json.dumps({
            "overview_images": len(images),
            "overview_expected": overview_manifest["expected_images"],
            "strip_images": len(strip_images),
            "strip_grid": strip_grid,
            "time_labels": labels_on,
            "status": record["status"],
        }, ensure_ascii=False))
        return 0
    except Exception as exc:
        fail_manifest(out_dir, "extract_frames", exc)
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
