#!/usr/bin/env python3
"""Align the collection into one timeline: speech (or screen text) x grid
events x stills x pauses x loudness peaks.

Pure JSON transform over what pipeline.py already collected — no ffmpeg. The
model reasons on one table instead of joining transcript.srt, changes.json
and audio.json by hand.

Usage:
    python timeline.py --output-dir DIR

Reads, whatever exists in DIR: transcript.srt | transcript.txt,
transcript.screen.json, data/screen_segments.json, data/changes.json,
data/audio.json, meta.json.
Writes data/timeline.json and data/timeline.md; records in manifest.json.
Exit codes: 0 ok (also when no source exists — an empty timeline is a fact)
/ 1 failure / 2 usage error.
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
    fail_manifest,
    fmt_label,
    read_json,
    update_manifest,
    write_json,
)

WINDOW_S = 15.0        # fallback rows when there is no text and no segmentation
MD_ROWS_TARGET = 100   # the markdown table stays readable; the JSON keeps every row
TS_RE = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)")


def parse_ts(text: str) -> float:
    match = TS_RE.match(text.strip())
    if not match:
        raise ValueError(f"bad SRT timestamp: {text}")
    hours, minutes, seconds, millis = (int(group) for group in match.groups())
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def parse_srt(path: Path) -> list[dict]:
    """SRT cues -> [{i, t_start, t_end, text}]."""
    rows: list[dict] = []
    content = path.read_text(encoding="utf-8", errors="replace").strip()
    for block in re.split(r"\r?\n\s*\r?\n", content):
        lines = [line for line in block.splitlines() if line.strip()]
        time_line = next((line for line in lines[:2] if " --> " in line), None)
        if time_line is None:
            continue
        start_text, end_text = time_line.split(" --> ")[:2]
        text_lines = lines[lines.index(time_line) + 1:]
        if not text_lines:
            continue
        rows.append({
            "i": len(rows) + 1,
            "t_start": parse_ts(start_text),
            "t_end": parse_ts(end_text),
            "text": " ".join(line.strip() for line in text_lines),
        })
    return rows


def count_chars(text: str) -> int:
    """Same rule as transcribe.py: CJK/alnum characters, no punctuation."""
    return sum(1 for ch in text if ch.isalnum())


def _load(path: Path, default):
    if not path.exists():
        return default
    return read_json(path)


def base_rows(out_dir: Path, changes: dict, meta: dict) -> tuple[str, list[dict], float]:
    """(source, rows with t_start/t_end/text, duration) by what the OUT holds."""
    duration = meta.get("duration_s") or changes.get("duration_s") or 0.0
    if (out_dir / "transcript.srt").exists():
        rows = parse_srt(out_dir / "transcript.srt")
        return "transcript.srt", rows, duration or max((r["t_end"] for r in rows), default=0.0)
    screen_path = out_dir / "transcript.screen.json"
    if screen_path.exists():
        screens = _load(screen_path, {}).get("screens") or []
        rows = [{"i": n + 1, "t_start": float(s["t_start"]), "t_end": float(s["t_end"]),
                 "text": s.get("text") or ""} for n, s in enumerate(screens)]
        return "transcript.screen.json", rows, duration or max((r["t_end"] for r in rows), default=0.0)
    txt_path = out_dir / "transcript.txt"
    if txt_path.exists():
        text = txt_path.read_text(encoding="utf-8", errors="replace").strip()
        end = float(duration) if duration else 0.0
        return "transcript.txt", [{"i": 1, "t_start": 0.0, "t_end": end,
                                   "text": text}], float(duration) if duration else 0.0
    segments_path = out_dir / "data" / "screen_segments.json"
    segments = _load(segments_path, {}).get("segments") or []
    if segments:
        rows = [{"i": s["i"], "t_start": float(s["t_start"]), "t_end": float(s["t_end"]),
                 "text": ""} for s in segments]
        return "screen_segments", rows, duration or rows[-1]["t_end"]
    if duration:
        rows = [{"i": k + 1, "t_start": round(k * WINDOW_S, 2),
                 "t_end": round(min((k + 1) * WINDOW_S, duration), 2), "text": ""}
                for k in range(math.ceil(duration / WINDOW_S))]
        return "windows", rows, float(duration)
    return "none", [], 0.0


def build_timeline(out_dir: Path) -> dict:
    out_dir = Path(out_dir)
    changes = _load(out_dir / "data" / "changes.json", {})
    audio = _load(out_dir / "data" / "audio.json", {})
    meta = _load(out_dir / "meta.json", {})
    grid_events = (changes.get("grid") or {}).get("events") or []
    stills = changes.get("stills") or []
    pauses = [p for p in (audio.get("pauses") or [])
              if p.get("start") is not None and p.get("end") is not None]
    peaks = [p for p in (audio.get("peaks") or []) if p.get("t") is not None]

    source, base, duration = base_rows(out_dir, changes, meta)

    def pause_owner(pause: dict):
        """The row a pause belongs to: the one it overlaps by more than a
        frame, or — falling in the gap between rows — the row it follows."""
        for n, item in enumerate(base):
            overlap = (min(float(item["t_end"]), pause["end"])
                       - max(float(item["t_start"]), pause["start"]))
            if overlap > 0.05:
                return n
        before = [n for n, item in enumerate(base)
                  if float(item["t_end"]) <= pause["start"] + 0.05]
        if before:
            return before[-1]
        return 0 if base else None

    def point_owner(moment: float):
        """Attach a point in a speech gap to the preceding row so no event or
        loudness peak disappears from the aligned table."""
        for n, item in enumerate(base):
            start, end = float(item["t_start"]), float(item["t_end"])
            if start <= moment < end or (n == len(base) - 1 and moment == end):
                return n
        before = [n for n, item in enumerate(base)
                  if float(item["t_end"]) <= moment]
        return before[-1] if before else (0 if base else None)

    pause_rows: dict[int, list[dict]] = {}
    for pause in pauses:
        owner = pause_owner(pause)
        if owner is not None:
            pause_rows.setdefault(owner, []).append(
                {"t_start": pause["start"], "duration_s": pause.get("duration_s")})

    rows = []
    for n, item in enumerate(base):
        start, end = float(item["t_start"]), float(item["t_end"])
        chars = count_chars(item["text"])
        owned_events = []
        for event in grid_events:
            if event.get("t") is not None and point_owner(float(event["t"])) == n:
                owned_events.append({"t": event.get("t"), "strength": event.get("strength"),
                                     "zone": event.get("zone")})
        owned_peaks = [peak["t"] for peak in peaks
                       if point_owner(float(peak["t"])) == n]
        owned_stills = []
        for still in stills:
            still_start = still.get("t_start")
            still_end = still.get("t_end")
            if still_start is None or still_end is None:
                continue
            overlaps = min(end, float(still_end)) > max(start, float(still_start))
            if overlaps or point_owner(float(still_start)) == n:
                owned_stills.append({"t_start": round(float(still_start), 2),
                                     "duration_s": still.get("duration_s")})
        rows.append({
            "i": item["i"],
            "t_start": round(start, 2),
            "t_end": round(end, 2),
            "t": f"{fmt_label(start)}–{fmt_label(end)}",
            "text": item["text"],
            "chars": chars,
            "chars_per_sec": round(chars / (end - start), 2) if end > start and chars else None,
            "grid_events": owned_events,
            "stills": owned_stills,
            "pauses": pause_rows.get(n, []),
            "loudness_peaks": owned_peaks,
        })

    summary = {
        "source": source,
        "rows": len(rows),
        "duration_s": round(duration, 2) if duration else None,
        "chars": sum(r["chars"] for r in rows),
        "grid_events": len(grid_events),
        "stills": len(stills),
        "pauses": len(pauses),
        "loudness_peaks": len(peaks),
    }
    rated = [r for r in rows if r["chars_per_sec"]]
    if rated:
        rates = [r["chars_per_sec"] for r in rated]
        total_chars = sum(r["chars"] for r in rated)
        total_seconds = sum(r["t_end"] - r["t_start"] for r in rated)
        summary["chars_per_sec_mean"] = round(total_chars / total_seconds, 2)
        summary["chars_per_sec_range"] = [min(rates), max(rates)]
        by_rate = sorted(rated, key=lambda r: r["chars_per_sec"])
        if len(rated) >= 6:  # with fewer rows the two lists would just mirror each other
            summary["slowest"] = [{"i": r["i"], "t": r["t"], "chars_per_sec": r["chars_per_sec"]}
                                  for r in by_rate[:3]]
            summary["fastest"] = [{"i": r["i"], "t": r["t"], "chars_per_sec": r["chars_per_sec"]}
                                  for r in by_rate[-3:][::-1]]
    if pauses:
        longest = max(pauses, key=lambda p: p.get("duration_s") or 0)
        summary["longest_pause"] = {"t_start": longest["start"],
                                    "duration_s": longest.get("duration_s")}
    if duration and grid_events:
        buckets: dict[int, int] = {}
        for event in grid_events:
            buckets[int(event["t"] // 10)] = buckets.get(int(event["t"] // 10), 0) + 1
        summary["grid_events_per_10s"] = [buckets.get(k, 0) for k in range(math.ceil(duration / 10))]
    return {"summary": summary, "rows": rows}


def coalesce(rows: list[dict], target: int = MD_ROWS_TARGET) -> list[dict]:
    """Merge consecutive rows so the markdown table keeps about `target` rows."""
    if len(rows) <= target:
        return rows
    size = math.ceil(len(rows) / target)
    merged = []
    for index in range(0, len(rows), size):
        chunk = rows[index:index + size]
        first, last = chunk[0], chunk[-1]
        chars = sum(r["chars"] for r in chunk)
        span = last["t_end"] - first["t_start"]
        merged.append({
            **first,
            "t_end": last["t_end"],
            "t": f"{fmt_label(first['t_start'])}–{fmt_label(last['t_end'])}",
            "text": " / ".join(r["text"] for r in chunk if r["text"]),
            "chars": chars,
            "chars_per_sec": round(chars / span, 2) if span > 0 and chars else None,
            "grid_events": [e for r in chunk for e in r["grid_events"]],
            "stills": [s for r in chunk for s in r["stills"]],
            "pauses": [p for r in chunk for p in r["pauses"]],
            "loudness_peaks": [p for r in chunk for p in r["loudness_peaks"]],
        })
    return merged


def _cell(text) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def render_md(doc: dict) -> str:
    summary = doc["summary"]
    rows = coalesce(doc["rows"])
    lines = [
        "# 时间轴",
        "",
        f"- 来源：{summary['source']}｜行数 {summary['rows']}｜时长 "
        f"{fmt_label(summary['duration_s']) if summary['duration_s'] else '—'}｜"
        f"网格事件 {summary['grid_events']}｜静止期 {summary['stills']}｜"
        f"停顿 {summary['pauses']}｜响度峰值 {summary['loudness_peaks']}",
    ]
    if "chars_per_sec_mean" in summary:
        low, high = summary["chars_per_sec_range"]
        text = f"- 语速：均值 {summary['chars_per_sec_mean']} 字/秒；范围 {low}–{high}"
        fastest = "、".join(f"#{r['i']} {r['t']}（{r['chars_per_sec']}）"
                           for r in summary.get("fastest") or [])
        slowest = "、".join(f"#{r['i']} {r['t']}（{r['chars_per_sec']}）"
                           for r in summary.get("slowest") or [])
        if fastest:
            text += f"；最快 {fastest}；最慢 {slowest}"
        lines.append(text)
    if "longest_pause" in summary:
        pause = summary["longest_pause"]
        lines.append(f"- 最长停顿：{fmt_label(pause['t_start'])} 起 {pause['duration_s']} 秒")
    if summary.get("grid_events_per_10s"):
        lines.append("- 每 10 秒网格事件数：" + " ".join(str(n) for n in summary["grid_events_per_10s"]))
    if not rows:
        lines += ["", "（没有可用的时间轴来源：既无转写稿，也无分段或时长信息）"]
        return "\n".join(lines) + "\n"
    lines += [
        "",
        "| # | 时间 | 字/秒 | 文本 | 画面变化（秒 强度 区域） | 静止（起,时长） | 停顿（起,时长） | 响度峰值 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        events = "；".join(f"{e['t']:g} {e['strength']} {e['zone']}"
                          for e in row["grid_events"] if e.get("t") is not None)
        stills = "；".join(f"{s['t_start']:g},{s['duration_s']}" for s in row["stills"])
        pauses = "；".join(f"{p['t_start']:g},{p['duration_s']}" for p in row["pauses"])
        peaks = " ".join(f"{t:g}" for t in row["loudness_peaks"])
        rate = row["chars_per_sec"] if row["chars_per_sec"] is not None else ""
        lines.append(
            f"| {row['i']} | {row['t']} | {rate} | {_cell(row['text'])} | {_cell(events)} | "
            f"{_cell(stills)} | {_cell(pauses)} | {_cell(peaks)} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", required=True, help="The OUT directory pipeline collected into")
    args = parser.parse_args(argv)
    out_dir = Path(args.output_dir).expanduser().resolve()
    try:
        doc = build_timeline(out_dir)
        data_dir = out_dir / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        json_path = data_dir / "timeline.json"
        md_path = data_dir / "timeline.md"
        write_json(json_path, doc)
        md_path.write_text(render_md(doc), encoding="utf-8")
        record = update_manifest(out_dir, "timeline", status="ok", outputs=[json_path, md_path])
        print(json.dumps({"rows": doc["summary"]["rows"], "source": doc["summary"]["source"],
                          "status": record["status"]}, ensure_ascii=False))
        return 0
    except Exception as exc:
        fail_manifest(out_dir, "timeline", exc)
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
