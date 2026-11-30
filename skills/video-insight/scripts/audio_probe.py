#!/usr/bin/env python3
"""Three-layer audio probing: pauses, loudness, noise floor + spectrogram.

No single measurement proves "no BGM" — silencedetect (pauses), loudnorm
(LUFS/TP/LRA), astats (noise floor, per-pause RMS) and the spectrogram must
agree. This script only produces data; the verdict is written by the analyst
after cross-checking the layers.

Usage:
    python audio_probe.py <input> [--output-dir DIR] [--noise-db -30]
        [--min-pause 0.2] [--range 11:21]

Writes data/audio.json, evidence/audio/spectrogram_full.png and, with
--range, evidence/audio/spectrogram_<start>-<end>s.png.
"""

from __future__ import annotations

import argparse
import json
import re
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


def detect_pauses(input_path: Path, noise_db: str, min_pause: float) -> list[dict]:
    proc = run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(input_path),
            "-af", f"silencedetect=noise={noise_db}dB:d={min_pause}",
            "-f", "null", "-",
        ],
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"silencedetect failed:\n{proc.stderr[-1500:]}")
    starts = [float(m) for m in re.findall(r"silence_start:\s*([\d.]+)", proc.stderr)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*([\d.]+)", proc.stderr)]
    pauses = []
    for i, start in enumerate(starts):
        end = ends[i] if i < len(ends) else None
        pauses.append(
            {
                "start": round(start, 2),
                "end": round(end, 2) if end is not None else None,
                "duration_s": round(end - start, 2) if end is not None else None,
            }
        )
    return pauses


def loudness(input_path: Path) -> dict:
    proc = run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(input_path),
            "-af", "loudnorm=print_format=json", "-f", "null", "-",
        ],
        check=False,
    )
    blocks = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", proc.stderr, re.S)
    if not blocks:
        raise RuntimeError("loudnorm produced no JSON (analysis pass failed)")
    data = json.loads(blocks[-1])

    def _num(key: str) -> float | None:
        try:
            return float(data.get(key))
        except (TypeError, ValueError):
            return None

    return {
        "lufs": _num("input_i"),
        "true_peak_dbtp": _num("input_tp"),
        "lra": _num("input_lra"),
        "threshold": _num("input_thresh"),
    }


def _astats_overall(stderr: str, keys: tuple[str, ...]) -> dict:
    """Pull requested keys from the 'Overall' section of astats output."""
    result: dict = {}
    section = None
    for line in stderr.splitlines():
        if "Overall" in line:
            section = "overall"
            continue
        if "Channel layout" in line:
            section = "channel"
            continue
        if section != "overall":
            continue
        for key in keys:
            match = re.search(rf"{re.escape(key)}:\s*(-?[\d.]+|-inf)", line)
            if match:
                value = match.group(1)
                result[key] = float(value) if value != "-inf" else float("-inf")
    return result


def overall_stats(input_path: Path) -> dict:
    proc = run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", str(input_path),
            "-af", "astats", "-f", "null", "-",
        ],
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"astats failed:\n{proc.stderr[-1500:]}")
    return _astats_overall(
        proc.stderr, ("RMS level dB", "Peak level dB", "Noise floor dB")
    )


def pause_rms(input_path: Path, pause: dict) -> float | None:
    if pause["end"] is None:
        return None
    proc = run(
        [
            "ffmpeg", "-hide_banner", "-nostats",
            "-ss", str(pause["start"]), "-t", str(pause["duration_s"]),
            "-i", str(input_path),
            "-af", "astats", "-f", "null", "-",
        ],
        check=False,
    )
    if proc.returncode != 0:
        return None
    stats = _astats_overall(proc.stderr, ("RMS level dB",))
    return stats.get("RMS level dB")


def spectrogram(input_path: Path, target: Path, start: float | None, end: float | None) -> bool:
    cmd = ["ffmpeg", "-hide_banner", "-nostats"]
    if start is not None:
        cmd += ["-ss", str(start), "-t", str((end or 0) - start)]
    cmd += [
        "-i", str(input_path),
        "-lavfi", "showspectrumpic=s=1600x900:legend=1",
        "-y", str(target),
    ]
    proc = run(cmd, check=False)
    return proc.returncode == 0 and target.exists() and target.stat().st_size > 0


CONTOUR_RE = re.compile(r"t:\s*([\d.]+).*?\bM:\s*(-?[\d.]+|-inf)")


def parse_contour(stderr: str, step: float = 1.0) -> list[dict]:
    """ebur128 momentary loudness (M:, every 100 ms) -> the loudest value in each `step`-second bucket."""
    if step <= 0:
        raise ValueError("contour step must be positive")
    buckets: dict[int, tuple[float, float]] = {}
    for match in CONTOUR_RE.finditer(stderr):
        if match.group(2) == "-inf":
            continue
        moment = float(match.group(1))
        value = float(match.group(2))
        bucket = int(moment // step)
        previous = buckets.get(bucket)
        if previous is None or value > previous[1]:
            buckets[bucket] = (moment, value)
    return [{"t": round(buckets[bucket][0], 2), "m_lufs": buckets[bucket][1]}
            for bucket in sorted(buckets)]


def find_peaks(contour: list[dict], *, rise_lu: float = 3.0, gap_s: float = 2.0,
               max_peaks: int = 40) -> list[dict]:
    """Moments noticeably louder than the median — the emphasis points."""
    if not contour:
        return []
    values = sorted(point["m_lufs"] for point in contour)
    median = values[len(values) // 2]
    loud = sorted((point for point in contour if point["m_lufs"] >= median + rise_lu),
                  key=lambda point: -point["m_lufs"])
    peaks = []
    for point in loud:
        if all(abs(point["t"] - peak["t"]) >= gap_s for peak in peaks):
            peaks.append({"t": point["t"], "m_lufs": point["m_lufs"],
                          "rise_lu": round(point["m_lufs"] - median, 1)})
        if len(peaks) >= max_peaks:
            break
    return sorted(peaks, key=lambda peak: peak["t"])


def loudness_contour(input_path: Path, step: float, rise_lu: float,
                     gap_s: float) -> tuple[list[dict], list[dict], str | None]:
    """(contour, peaks, error): the error is set when this ffmpeg lacks ebur128."""
    proc = run(
        ["ffmpeg", "-hide_banner", "-nostats", "-i", str(input_path),
         "-af", "ebur128=peak=none", "-f", "null", "-"],
        check=False,
    )
    if proc.returncode != 0:
        return [], [], proc.stderr[-300:]
    contour = parse_contour(proc.stderr, step)
    return contour, find_peaks(contour, rise_lu=rise_lu, gap_s=gap_s), None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input")
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("--noise-db", default="-30", help="silencedetect noise floor (default -30)")
    parser.add_argument("--min-pause", type=float, default=0.2, help="Minimum pause length (default 0.2s)")
    parser.add_argument("--range", default=None,
                        help="Extra zoomed spectrogram as START:END seconds, e.g. 11:21")
    parser.add_argument("--contour-step", type=float, default=1.0,
                        help="Loudness contour bucket in seconds (default 1.0)")
    parser.add_argument("--peak-rise-lu", type=float, default=3.0,
                        help="A moment this far above the median loudness is an emphasis peak (default 3.0)")
    parser.add_argument("--peak-gap", type=float, default=2.0,
                        help="Minimum distance between reported peaks in seconds (default 2.0)")
    args = parser.parse_args(argv)
    if args.contour_step <= 0:
        parser.error("--contour-step must be positive")
    if args.peak_gap < 0:
        parser.error("--peak-gap must be non-negative")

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
        audio_dir = out_dir / "evidence" / "audio"
        audio_dir.mkdir(parents=True, exist_ok=True)

        pauses = detect_pauses(input_path, args.noise_db, args.min_pause)
        for pause in pauses:
            rms = pause_rms(input_path, pause)
            pause["rms_db"] = round(rms, 1) if rms is not None else None
        levels = loudness(input_path)
        stats = overall_stats(input_path)
        contour, peaks, contour_error = loudness_contour(
            input_path, args.contour_step, args.peak_rise_lu, args.peak_gap)

        spectrograms = []
        full = audio_dir / "spectrogram_full.png"
        if spectrogram(input_path, full, None, None):
            spectrograms.append({"file": str(full), "range_s": [0.0, None]})
        if args.range:
            try:
                start_s, end_s = (float(x) for x in args.range.split(":", 1))
                zoom = audio_dir / f"spectrogram_{start_s:g}-{end_s:g}s.png"
                if spectrogram(input_path, zoom, start_s, end_s):
                    spectrograms.append({"file": str(zoom), "range_s": [start_s, end_s]})
            except ValueError:
                pass

        payload = {
            "input": str(input_path),
            "params": {"noise_db": args.noise_db, "min_pause_s": args.min_pause},
            "loudness": levels,
            "overall": {
                "rms_db": stats.get("RMS level dB"),
                "peak_db": stats.get("Peak level dB"),
                "noise_floor_db": stats.get("Noise floor dB"),
            },
            "pauses": pauses,
            "contour": contour,
            "peaks": peaks,
            "peak_params": {"step_s": args.contour_step, "rise_lu": args.peak_rise_lu,
                            "gap_s": args.peak_gap,
                            "note": "momentary loudness per bucket; peaks sit rise_lu above the median = emphasis points"},
            "spectrograms": spectrograms,
            "reading_guide": (
                "dry voice only: noise floor very low (<-70dB or ≈-53 with room tone), "
                "pause RMS ≈ overall RMS - 20dB or lower, spectrogram shows energy only "
                "in speech band; a BGM layer keeps pauses well above the noise floor "
                "and adds sustained tonal energy below 500Hz."
            ),
        }
        audio_path = out_dir / "data" / "audio.json"
        if contour_error:
            payload["contour_error"] = contour_error
        write_json(audio_path, payload)
        outputs = [audio_path] + [Path(s["file"]) for s in spectrograms]
        record = update_manifest(out_dir, "audio_probe", status="ok", outputs=outputs,
                                 extra={"pauses": len(pauses), "spectrograms": len(spectrograms)})
        print(json.dumps({
            "loudness": levels,
            "overall": payload["overall"],
            "pauses": len(pauses),
            "peaks": len(peaks),
            "spectrograms": len(spectrograms),
            "status": record["status"],
        }, ensure_ascii=False))
        return 0
    except Exception as exc:
        fail_manifest(out_dir, "audio_probe", exc)
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
