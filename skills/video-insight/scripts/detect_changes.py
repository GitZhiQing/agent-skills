#!/usr/bin/env python3
"""Quantify per-frame visual change via tblend difference, two ways.

Global pass: tblend=all_mode=difference -> signalstats -> metadata=print YAVG.
Frame-to-frame YAVG is the mean absolute luma difference over the whole frame;
values above --threshold count as "the picture changed". Turns "looks slow"
into a checkable timeline of change events + still segments. Its weakness is
the whole-frame mean: film grain keeps it above the still threshold and a
small annotation appearing never reaches the event threshold.

Grid pass: the frame is area-averaged to a coarse gray grid (~40 px cells,
1080x1920 -> 27x48) and differenced cell by cell. Grain averages out and a
small local change lights up its own cell, so each grid event also says where
the change happened (`cell`, `zone`). `grid.frame_strength` spreads the
per-frame strongest cell over p50/p90/p99 — counting facts for picking a
floor: --grid-floor is a reference value calibrated on synthetic clips, and a
floor well above p90 flags changes rather than the footage's own motion.

Usage:
    python detect_changes.py <input> [--output-dir DIR]
        [--threshold 0.55] [--merge-gap 0.15] [--still-threshold 0.1]
        [--min-still 1.0] [--grid-floor 8] [--grid-gap 0.5] [--grid-max-events 400]

Writes data/changes.json and prints a compact event list to stdout.
The 0.55 default is calibrated on 720x1280 K-line shorts; raise it for busier
footage (camera motion, live action).
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    default_output_dir,
    fail_manifest,
    run,
    update_manifest,
    write_json,
)
from extract_frames import video_dims  # noqa: E402

GRID_CELL_PX = 40


def collect_frames(input_path: Path) -> list[dict]:
    proc = run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(input_path),
            "-vf",
            "tblend=all_mode=difference,signalstats,"
            "metadata=print:key=lavfi.signalstats.YAVG:file=-",
            "-f", "null", "-",
        ],
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"frame-diff pass failed:\n{proc.stderr[-2000:]}")
    frames: list[dict] = []
    pending_t: float | None = None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if "pts_time:" in line:
            try:
                pending_t = float(line.split("pts_time:")[1].split()[0])
            except (IndexError, ValueError):
                pending_t = None
        elif "lavfi.signalstats.YAVG=" in line and pending_t is not None:
            try:
                value = float(line.split("=")[1])
            except (IndexError, ValueError):
                continue
            frames.append({"t": pending_t, "v": value})
            pending_t = None
    return frames


def merge_events(
    frames: list[dict], threshold: float, merge_gap: float
) -> list[dict]:
    """Group above-threshold frames separated by <= merge_gap seconds."""
    events: list[dict] = []
    current: list[dict] = []
    for frame in frames:
        if frame["v"] > threshold:
            if current and frame["t"] - current[-1]["t"] > merge_gap:
                events.append(_finalize(current))
                current = []
            current.append(frame)
    if current:
        events.append(_finalize(current))
    return events


def _finalize(group: list[dict]) -> dict:
    peak = max(group, key=lambda f: f["v"])
    return {
        "t_start": group[0]["t"],
        "t_end": group[-1]["t"],
        "peak": peak["v"],
        "peak_t": peak["t"],
        "frames": len(group),
    }


def find_stills(frames: list[dict], still_threshold: float, min_still: float) -> list[dict]:
    """Runs of consecutive below-threshold frames lasting >= min_still seconds."""
    stills: list[dict] = []
    current: list[dict] = []
    for frame in frames:
        if frame["v"] < still_threshold:
            current.append(frame)
        else:
            if current and current[-1]["t"] - current[0]["t"] >= min_still:
                stills.append(
                    {
                        "t_start": current[0]["t"],
                        "t_end": current[-1]["t"],
                        "duration_s": round(current[-1]["t"] - current[0]["t"], 2),
                    }
                )
            current = []
    if current and current[-1]["t"] - current[0]["t"] >= min_still:
        stills.append(
            {
                "t_start": current[0]["t"],
                "t_end": current[-1]["t"],
                "duration_s": round(current[-1]["t"] - current[0]["t"], 2),
            }
        )
    return stills


def percentile(values, pct: float):
    """Nearest-rank percentile of a list (None when empty)."""
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[index]


def grid_dims(width: int, height: int, cell_px: int = GRID_CELL_PX) -> tuple[int, int]:
    """Coarse grid with roughly cell_px source pixels per cell (1080x1920 -> 27x48)."""
    return max(4, round(width / cell_px)), max(4, round(height / cell_px))


def zone_name(cell_x: int, cell_y: int, gw: int, gh: int) -> str:
    """Which ninth of the frame a cell lies in: 'bottom-center' and friends."""
    bands = ("top", "middle", "bottom")
    sides = ("left", "center", "right")
    return f"{bands[min(2, cell_y * 3 // gh)]}-{sides[min(2, cell_x * 3 // gw)]}"


def collect_grid(input_path: Path, gw: int, gh: int) -> tuple[bytes, list[float]]:
    """Area-averaged gray frames differenced cell-wise with their predecessor,
    plus each output frame's pts (showinfo)."""
    proc = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(input_path),
            "-vf", f"format=gray,scale={gw}:{gh}:flags=area,"
                   f"tblend=all_mode=difference,format=gray,showinfo",
            "-f", "rawvideo", "-pix_fmt", "gray", "-",
        ],
        capture_output=True, timeout=900,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"grid frame-diff pass failed:\n{proc.stderr.decode('utf-8', 'replace')[-2000:]}"
        )
    times = [
        float(line.split("pts_time:")[1].split()[0])
        for line in proc.stderr.decode("utf-8", "replace").splitlines()
        if "pts_time:" in line
    ]
    return proc.stdout, times


def grid_events(
    raw: bytes, gw: int, gh: int, times: list[float], *, floor: float = 8.0, gap: float = 0.5
) -> tuple[list[dict], dict]:
    """Bursts of frames whose strongest cell difference reaches `floor`.

    An event carries its first and last frame time, the peak strength and the
    cell / zone of that peak. The second value spreads the per-frame strongest
    cell over percentiles — counting facts for choosing a floor: one that sits
    well above p90 flags changes rather than the footage's own motion.
    """
    n = gw * gh
    maxima = []
    for index in range(len(raw) // n):
        frame = raw[index * n:(index + 1) * n]
        best = max(range(n), key=frame.__getitem__)
        maxima.append((times[index] if index < len(times) else None, frame[best], best))
    strengths = [strength for _, strength, _ in maxima]
    spread = {name: percentile(strengths, pct) for name, pct in (("p50", 50), ("p90", 90), ("p99", 99))}
    events: list[dict] = []
    for t, strength, best in maxima:
        if t is None or strength < floor:
            continue
        cell = [best % gw, best // gw]
        last = events[-1] if events else None
        if last is not None and t - last["t_end"] <= gap:
            last["t_end"] = round(t, 2)
            if strength > last["strength"]:
                last.update(strength=strength, t_peak=round(t, 2), cell=cell,
                            zone=zone_name(cell[0], cell[1], gw, gh))
            continue
        events.append({"t": round(t, 2), "t_end": round(t, 2), "t_peak": round(t, 2),
                       "strength": strength, "cell": cell,
                       "zone": zone_name(cell[0], cell[1], gw, gh)})
    return events, spread


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input")
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--threshold", type=float, default=0.55)
    parser.add_argument("--merge-gap", type=float, default=0.15,
                        help="Merge above-threshold frames <= this many seconds apart into one event")
    parser.add_argument("--still-threshold", type=float, default=0.1)
    parser.add_argument("--min-still", type=float, default=1.0)
    parser.add_argument("--grid-floor", type=float, default=8.0,
                        help="Strongest-cell difference (0-255) that makes a grid event; "
                             "compare with the reported noise floor (default 8)")
    parser.add_argument("--grid-gap", type=float, default=0.5,
                        help="Grid frames this close belong to one event (default 0.5)")
    parser.add_argument("--grid-max-events", type=int, default=400,
                        help="Events kept in the grid list; beyond it the strongest survive (default 400)")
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
        frames = collect_frames(input_path)
        if not frames:
            raise RuntimeError("no frame-diff values parsed from ffmpeg output")
        values = [f["v"] for f in frames]
        duration = frames[-1]["t"]
        events = merge_events(frames, args.threshold, args.merge_gap)
        stills = find_stills(frames, args.still_threshold, args.min_still)
        gw, gh = grid_dims(*video_dims(input_path)[:2])
        grid_raw, grid_times = collect_grid(input_path, gw, gh)
        grid, strength_spread = grid_events(grid_raw, gw, gh, grid_times,
                                            floor=args.grid_floor, gap=args.grid_gap)
        n_grid = len(grid)
        truncated = max(0, n_grid - args.grid_max_events)
        if truncated:
            strongest = sorted(grid, key=lambda e: -e["strength"])[: args.grid_max_events]
            grid = sorted(strongest, key=lambda e: e["t"])
        payload = {
            "input": str(input_path),
            "method": "tblend difference + signalstats YAVG (per-frame mean luma diff)",
            "params": {
                "threshold": args.threshold,
                "merge_gap_s": args.merge_gap,
                "still_threshold": args.still_threshold,
                "min_still_s": args.min_still,
            },
            "n_frames": len(frames),
            "duration_s": round(duration, 3),
            "stats": {
                "min": min(values),
                "mean": round(sum(values) / len(values), 4),
                "max": max(values),
                "p50": percentile(values, 50),
                "p90": percentile(values, 90),
                "p99": percentile(values, 99),
            },
            "events": [
                {**e, "t_start": round(e["t_start"], 2), "t_end": round(e["t_end"], 2),
                 "peak": round(e["peak"], 2), "peak_t": round(e["peak_t"], 2)}
                for e in events
            ],
            "stills": stills,
            "summary": {
                "n_events": len(events),
                "events_per_sec": round(len(events) / duration, 3) if duration else None,
                "max_peak": round(max(values), 2),
                "longest_still_s": max((s["duration_s"] for s in stills), default=0.0),
            },
            "grid": {
                "method": (f"per-cell mean luma diff on a {gw}x{gh} area-averaged gray frame "
                           "(grain averages out; small local changes stay visible)"),
                "params": {"grid": [gw, gh], "cell_px": GRID_CELL_PX, "floor": args.grid_floor,
                           "gap_s": args.grid_gap, "max_events": args.grid_max_events},
                "frame_strength": strength_spread,
                "frame_strength_note": "percentiles of the per-frame strongest cell; a floor well above p90 flags changes, not the footage's own motion",
                "n_events": n_grid,
                "truncated": truncated,
                "events": grid,
            },
        }
        changes_path = out_dir / "data" / "changes.json"
        write_json(changes_path, payload)
        update_manifest(out_dir, "detect_changes", status="ok", outputs=[changes_path])
        grid_top = sorted(grid, key=lambda e: -e["strength"])[:8]
        print(json.dumps({
            "n_events": payload["summary"]["n_events"],
            "events_per_sec": payload["summary"]["events_per_sec"],
            "events": [
                f"{e['t_start']}({e['peak']})" for e in payload["events"]
            ],
            "grid_events": n_grid,
            "grid_strength": strength_spread,
            "grid_top": [
                f"{e['t']}({e['strength']} {e['zone']})" for e in grid_top
            ],
        }, ensure_ascii=False))
        return 0
    except Exception as exc:
        fail_manifest(out_dir, "detect_changes", exc)
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
