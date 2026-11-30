#!/usr/bin/env python3
"""Lesson runner for L-001 / L-002: dense events, no stills, short screens.

When screen_segments collapsed a text-card video (stills: 0, dense events, far
fewer screens than the overview shows), the documented action used to be typed
by hand every time: re-segment uniformly, then grab the event anchors the
sampling may have skipped. This runs the whole action through the evidence
API, with every product landing flat under evidence/filmstrip/.

Usage:
    python dense_events_backfill.py <OUT> <video> [--interval 2.0] [--per-sheet 12]

<OUT> must already hold data/changes.json (pipeline.py or detect_changes.py).
Exit codes: 0 ok / 1 failure / 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from _common import read_json  # noqa: E402
from evidence import Evidence  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out_dir", help="OUT directory holding data/changes.json")
    parser.add_argument("video", help="The video")
    parser.add_argument("--interval", type=float, default=2.0,
                        help="Uniform sampling interval in seconds (default 2.0)")
    parser.add_argument("--per-sheet", type=int, default=12,
                        help="Anchors per sheet image (default 12)")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir).expanduser().resolve()
    video = Path(args.video).expanduser().resolve()
    changes = out_dir / "data" / "changes.json"
    if not changes.exists():
        print(json.dumps(
            {"error": f"{changes} not found: run pipeline.py or detect_changes.py first"},
            ensure_ascii=False))
        return 1

    # 1. uniform re-segmentation, recorded by screen_segments itself
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "screen_segments.py"), str(changes),
         "--output-dir", str(out_dir), "--mode", "uniform",
         "--uniform-interval", str(args.interval)],
        capture_output=True, timeout=300,
    )
    if proc.returncode != 0:
        print(proc.stdout.decode("utf-8", "replace") or json.dumps(
            {"error": proc.stderr.decode("utf-8", "replace")[-1500:]}, ensure_ascii=False))
        return 1

    # 2. every segment midpoint and every event anchor inside it becomes a cell
    segments = read_json(out_dir / "data" / "screen_segments.json").get("segments") or []
    anchors = sorted({round(float(t), 2) for seg in segments
                      for t in [seg["grab_at"], *(seg.get("events_in_segment") or [])]})
    ev = Evidence(out_dir, video)
    for index in range(0, len(anchors), args.per_sheet):
        ev.sheet(anchors[index:index + args.per_sheet],
                 name=f"anchors_{index // args.per_sheet + 1}",
                 cols=max(1, min(6, args.per_sheet)))
    ev.digest(segments=len(segments), anchors=len(anchors),
              next="read the anchor sheets in one batch, then merge identical neighbouring screens")
    return 0


if __name__ == "__main__":
    sys.exit(main())
