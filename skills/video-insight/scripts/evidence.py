#!/usr/bin/env python3
"""Evidence API for model-written collection scripts (import it, or --api).

pipeline.py is the fixed collection run; this module is the adaptive half. A
script the model writes for one video composes the primitives below in one
process — pick moments from the grid events, cut a filmstrip for each, crop
and magnify a few regions, pick palettes — and ends with one digest. The
script lives in <OUT>/scripts/, so "how was this evidence collected" has an
exact, re-runnable answer for the report's method section.

    import sys
    sys.path.insert(0, r"<skill>/skills/video-insight/scripts")
    from evidence import Evidence

    ev = Evidence(out_dir=r"<OUT>", video=r"<video>")
    for event in ev.grid_events(zone="middle")[:8]:
        ev.filmstrip(event["t"], name=f"ann_{event['t']:g}")
    ev.crop(10.5, "400x50+110+555", zoom=6, name="support_level")
    ev.figure(ev.filmstrip(7.5, name="ann_7.5"), "7.5s 标注出现")   # markdown lands in the digest
    ev.digest()

Products accumulate under the manifest's `evidence` entry across calls and
scripts. Scripts collect, they do not conclude: reading the images and judging
them stays with the model.

Usage:
    python evidence.py --api            print the one-page API card
    python evidence.py issues <OUT>     validate data/issues.json and print the
                                        report's problem list as markdown
    python evidence.py check <OUT>      verify a finished OUT: manifest statuses,
                                        every evidence link in analysis/*.md, the
                                        issue list's evidence and figures
Exit codes: 0 ok / 1 problems found / 2 usage error.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
import grab_frames  # noqa: E402
import palette as palette_mod  # noqa: E402
from _common import (  # noqa: E402
    LONG_EDGE_DEFAULT,
    find_font,
    fmt_label,
    read_json,
    run,
    write_json,
)
from extract_frames import video_dims  # noqa: E402

API_CARD = """video-insight 取证 API — scripts/evidence.py（可 import；脚本放 $OUT/scripts/，结尾必须 ev.digest()）

引入
    import sys
    sys.path.insert(0, r"<skill>/skills/video-insight/scripts")
    from evidence import Evidence
    ev = Evidence(out_dir=OUT, video=VIDEO)      # labels=False 关时间标；long_edge=2000

数据
    ev.changes                                   # data/changes.json（没有就先跑 detect_changes）
    ev.grid_events(min_strength=20, zone="bottom", max_events=12)
                                                 # 网格事件按时间序；zone 写九宫格全名或整带（top / middle / bottom）

图像（返回 Path；同名覆盖，重跑幂等）
    ev.filmstrip(t, name="ann", before=0.4, after=1.4, step=0.2)     # 一个事件前后 10 帧拼成一张，evidence/filmstrip/
    ev.sheet(times, name="anchors", cols=6)                         # 任意时间点拼成一张带时间标的图
    ev.keyframe(t, name="k")                                        # 整帧定帧，evidence/keyframes/
    ev.crop(t, "WxH+X+Y", zoom=6, name="num")                       # 区域放大，evidence/crops/（effective_zoom 入 grabs.json）
    ev.palette(t, "WxH+X+Y")                                        # 区域众数取色，结果追加进 data/palettes.json

交付
    ev.figure(图或t, "图注", name="slug", crop=None, zoom=4)        # 生成 evidence/figures/ 副本，markdown 图片行进 digest
    ev.issue("P0", "问题", evidence=[路径...], t=7.5, where="…", fix="…", figure=图片行)
                                                                     # 追加一条发现到 data/issues.json（路径自动转相对）
    ev.digest()                                                     # 打印并返回本轮产物清单（唯一的 stdout 输出）——脚本的最后一行

规则
    脚本只采集不下结论；长采集走 pipeline；写 .py 文件运行（不要 python -c）
    python evidence.py issues <OUT>    校验 data/issues.json 并打印报告的问题清单
    python evidence.py check <OUT>      交付前校验 manifest、analysis/*.md 证据链接、问题清单
"""

LINK_RE = re.compile(r"\]\(([^)]+)\)")
SEVERITIES = ("P0", "P1", "P2")
LEVEL_TITLES = {"P0": "P0（不改就等于没改）", "P1": "P1（明显提升）", "P2": "P2（细节）"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _image_dims(path: Path) -> tuple[int, int]:
    proc = run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path),
    ])
    width, height = proc.stdout.strip().split(",")[:2]
    return int(width), int(height)


def record_evidence(out_dir: Path, paths) -> dict:
    """Accumulate products under the manifest's `evidence` entry.

    The same path counts once (re-running a script overwrites its own files);
    an empty or vanished file flips the record to missing_files, exactly like
    every other script's record.
    """
    manifest_path = Path(out_dir) / "manifest.json"
    try:
        manifest = read_json(manifest_path) if manifest_path.exists() else {}
    except Exception:
        manifest = {}
    record = manifest.setdefault("scripts", {}).get("evidence") or {}
    entries = {entry["path"]: entry for entry in record.get("outputs", [])}
    for path in paths:
        path = Path(path)
        size = path.stat().st_size if path.exists() else 0
        entries[str(path)] = {"file": path.name, "path": str(path), "bytes": size}
    outputs = list(entries.values())
    missing = [entry["path"] for entry in outputs if not entry["bytes"]]
    record.update({
        "status": "missing_files" if missing else "ok",
        "updated_at": _now(),
        "outputs": outputs,
    })
    if missing:
        record["missing"] = missing
    else:
        record.pop("missing", None)
    manifest["scripts"]["evidence"] = record
    write_json(manifest_path, manifest)
    return record


class Evidence:
    """One collection session for one video; every product lands in out_dir."""

    def __init__(self, out_dir, video=None, *, long_edge: int = LONG_EDGE_DEFAULT,
                 labels: bool = True):
        self.out_dir = Path(out_dir).expanduser().resolve()
        self.video = Path(video).expanduser().resolve() if video else None
        self.long_edge = int(long_edge)
        self.font = find_font() if labels else None
        self.produced: list[Path] = []
        self.counts: Counter = Counter()
        self.markdown: list[str] = []  # figure() lines, echoed by digest()
        self._dims = None

    def _require_video(self) -> Path:
        if self.video is None:
            raise ValueError("Evidence was created without a video; "
                             "only figure() from existing images and digest() work")
        return self.video

    @property
    def dims(self) -> tuple[int, int, int]:
        if self._dims is None:
            self._dims = video_dims(self._require_video())
        return self._dims

    def _keep(self, paths, kind: str) -> None:
        paths = [Path(path) for path in paths]
        self.produced.extend(paths)
        self.counts[kind] += len(paths)
        record_evidence(self.out_dir, paths)

    def _append_grabs(self, records: list[dict]) -> None:
        grabs_path = self.out_dir / "data" / "grabs.json"
        write_json(grabs_path, grab_frames.merge_grabs(grabs_path, self._require_video(), records))

    # ---------------------------------------------------------------- data
    @property
    def changes(self) -> dict:
        """data/changes.json; produced first when this session has a video."""
        path = self.out_dir / "data" / "changes.json"
        if not path.exists():
            proc = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "detect_changes.py"),
                 str(self._require_video()), "--output-dir", str(self.out_dir)],
                capture_output=True, timeout=900,
            )
            if proc.returncode != 0 or not path.exists():
                raise RuntimeError(
                    "detect_changes failed: "
                    + proc.stderr.decode("utf-8", "replace")[-1500:]
                )
        return read_json(path)

    def grid_events(self, *, min_strength=None, zone=None, floor=None,
                    max_events=None) -> list[dict]:
        """Grid events (changes.json `grid.events`) in time order.

        zone is an exact zone ('bottom-center') or a whole band ('bottom'
        matches every bottom-* zone); min_strength and floor are the same cut;
        max_events keeps the strongest and re-sorts by time.
        """
        events = list((self.changes.get("grid") or {}).get("events") or [])
        cuts = [cut for cut in (min_strength, floor) if cut is not None]
        if cuts:
            events = [e for e in events if (e.get("strength") or 0) >= max(cuts)]
        if zone:
            zones = [zone] if isinstance(zone, str) else list(zone)
            events = [
                event for event in events
                if any(event.get("zone") == z or event.get("zone", "").startswith(z + "-")
                       for z in zones)
            ]
        if max_events is not None and len(events) > max_events:
            strongest = sorted(events, key=lambda e: -(e.get("strength") or 0))[:max_events]
            events = sorted(strongest, key=lambda e: e.get("t", 0))
        return sorted(events, key=lambda e: e.get("t", 0))

    # -------------------------------------------------------------- images
    def sheet(self, times, name, *, cols: int = 4, rows=None, cell_width: int = 360) -> Path:
        """One image of the frames at `times`, each cell stamped with its time."""
        times = [float(t) for t in times]
        if not times:
            raise ValueError("sheet needs at least one timestamp")
        rows = rows or math.ceil(len(times) / cols)
        record = grab_frames.tile_frames(
            self._require_video(), self.out_dir, times, name=name, tile=f"{cols}x{rows}",
            cell_width=cell_width, long_edge=self.long_edge, font=self.font, dims=self.dims,
        )
        self._append_grabs([record])
        self._keep([record["file"]], "sheet")
        return Path(record["file"])

    def filmstrip(self, t, *, name=None, before=0.4, after=1.4, step=0.2,
                  tile="5x2") -> Path:
        """The frames around one event in one image (visual-analysis S13)."""
        record = grab_frames.filmstrip(
            self._require_video(), self.out_dir, float(t), name=name or "ev",
            before=before, after=after, step=step, tile=tile, cell_width=360,
            long_edge=self.long_edge, font=self.font, dims=self.dims,
        )
        self._append_grabs([record])
        self._keep([record["file"]], "filmstrip")
        return Path(record["file"])

    def keyframe(self, t, *, name=None) -> Path:
        """Whole frame at t (shrunk to long_edge only when larger)."""
        t = float(t)
        target = self.out_dir / "evidence" / "keyframes" / f"{name or 'k'}_{t:g}s.jpg"
        target.parent.mkdir(parents=True, exist_ok=True)
        record = grab_frames.grab(
            self._require_video(), t, target, crop=None, zoom=1, flags="neighbor",
            scale=grab_frames.fit_scale(*self.dims[:2], self.long_edge),
        )
        self._append_grabs([record])
        self._keep([target], "keyframe")
        return target

    def crop(self, t, crop: str, *, zoom: int = 4, flags: str = "neighbor",
             name=None) -> Path:
        """One region at t, magnified; the record carries effective_zoom."""
        t = float(t)
        rect = grab_frames.parse_crop(crop)
        w, h = rect[:2]
        target = (self.out_dir / "evidence" / "crops"
                  / f"{name or 'crop'}_{t:g}s_{w}x{h}_x{zoom}.png")
        target.parent.mkdir(parents=True, exist_ok=True)
        record = grab_frames.grab(self._require_video(), t, target, crop=rect,
                                  zoom=zoom, flags=flags)
        record["effective_zoom"] = grab_frames.effective_zoom(rect, zoom, self.long_edge)
        record["zoom_clipped"] = record["effective_zoom"] < zoom
        self._append_grabs([record])
        self._keep([target], "crop")
        return target

    def palette(self, t, crop: str, **options) -> dict:
        """Region-mode colours at t; the result is appended to data/palettes.json."""
        result = palette_mod.analyze(
            self._require_video(), float(t), grab_frames.parse_crop(crop),
            options.get("min_sat", 40), options.get("min_share", 0.005),
            options.get("top", 8), options.get("merge", 16),
        )
        path = self.out_dir / "data" / "palettes.json"
        entries = read_json(path) if path.exists() else []
        entries.append(result)
        write_json(path, entries)
        self._keep([path], "palette")
        return result

    # ------------------------------------------------------------ findings
    def issue(self, severity: str, problem: str, *, evidence, t=None, where=None,
              layer=None, why=None, fix=None, figure=None) -> dict:
        """Append one finding to data/issues.json — what `evidence.py issues`
        renders into the report. Paths are stored relative to the OUT; a
        figure() markdown line is accepted as `figure`."""
        if severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {SEVERITIES}, got {severity!r}")
        path = self.out_dir / "data" / "issues.json"
        issues = (read_json(path) if path.exists() else {}).get("issues") or []
        entry = {
            "id": f"{severity}-{sum(1 for i in issues if i.get('severity') == severity) + 1}",
            "severity": severity,
            "layer": layer,
            "t": t,
            "where": where,
            "problem": problem,
            "why": why,
            "fix": fix,
            "evidence": [self._relative(item) for item in evidence],
            "figure": self._relative(figure) if figure else None,
        }
        for index, existing in enumerate(issues):
            if all(existing.get(key) == entry[key]
                   for key in ("severity", "t", "where", "problem")):
                entry["id"] = existing.get("id") or entry["id"]
                issues[index] = entry
                break
        else:
            issues.append(entry)
        write_json(path, {"issues": issues})
        self._keep([path], "issues")
        return entry

    def _relative(self, target) -> str:
        """OUT-relative posix path; a markdown line from figure() yields its path."""
        if isinstance(target, str) and target.startswith("!["):
            target = (self.out_dir / "analysis"
                      / target.rsplit("](", 1)[1].rstrip(")")).resolve()
        try:
            return Path(target).resolve().relative_to(self.out_dir).as_posix()
        except ValueError:
            return str(target)

    # ----------------------------------------------------------- delivery
    def figure(self, source, caption, *, name=None, crop=None, zoom: int = 4,
               max_edge: int = 1600) -> str:
        """Report-ready copy of one image under evidence/figures/.

        `source` is an image already produced, or a timestamp (the whole frame
        at that moment, or its `crop` region magnified). The copy is shrunk to
        `max_edge` so the report stays light; the original stays as the
        evidence of record. Returns the markdown image line, its path relative
        to analysis/; the line is also kept and echoed by digest().
        """
        if isinstance(source, (int, float)):
            moment = float(source)
            if crop:
                path = self.crop(moment, crop, zoom=zoom, name=name)
            else:
                path = self.keyframe(moment, name=name)
            stem = name or f"fig_{moment:g}s"
        else:
            path = Path(source)
            stem = name or path.stem
        if not path.exists():
            raise FileNotFoundError(f"figure source does not exist: {path}")
        figures = self.out_dir / "evidence" / "figures"
        figures.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^\w\-]+", "_", stem).strip("_")[:60] or "fig"
        target = figures / f"fig_{self.counts['figure'] + 1:02d}_{slug}.jpg"
        scale = grab_frames.fit_scale(*_image_dims(path), int(max_edge))
        cmd = ["ffmpeg", "-hide_banner", "-nostats", "-i", str(path)]
        if scale:
            cmd += ["-vf", f"scale={scale}:flags=lanczos"]
        run(cmd + ["-q:v", "3", "-y", str(target)])
        self._keep([target], "figure")
        line = f"![{caption}](../evidence/figures/{target.name})"
        self.markdown.append(line)
        return line

    def digest(self, **extra) -> dict:
        """Print and return what this session produced — a script's last line.

        The only thing a script writes to stdout: counts, files, the figure
        markdown lines, so the model reads one JSON value per run."""
        payload = {
            "produced": dict(sorted(self.counts.items())),
            "files": sorted(path.relative_to(self.out_dir).as_posix() for path in self.produced),
            "figures": list(self.markdown),
        }
        payload.update(extra)
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        return payload


def _resolve(out_dir: Path, target: str) -> Path:
    path = Path(target)
    return path if path.is_absolute() else out_dir / path


def _alive(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0


def load_issues(out_dir: Path) -> tuple[list[dict], list[str]]:
    """(issues, problems) from data/issues.json.

    Every issue needs a P0/P1/P2 severity, a problem, and evidence that exists;
    a P0 or P1 whose evidence lives under evidence/ (a frame-based finding)
    also needs a figure — the report shows what the reader should look at.
    """
    out_dir = Path(out_dir)
    path = out_dir / "data" / "issues.json"
    if not path.exists():
        return [], ["data/issues.json missing"]
    try:
        issues = (read_json(path) or {}).get("issues")
    except Exception as exc:
        return [], [f"data/issues.json unreadable: {exc}"]
    if not isinstance(issues, list):
        return [], ["data/issues.json has no \"issues\" list"]
    problems: list[str] = []
    clean: list[dict] = []
    for index, issue in enumerate(issues, 1):
        if not isinstance(issue, dict):
            problems.append(f"#{index}: issue must be an object")
            continue
        label = str(issue.get("id") or f"#{index}")
        if issue.get("severity") not in SEVERITIES:
            problems.append(f"{label}: severity must be one of {SEVERITIES}")
        problem = issue.get("problem")
        if not isinstance(problem, str) or not problem.strip():
            problems.append(f"{label}: empty problem")
            problem = ""
        moment = issue.get("t")
        if moment is not None and (
                isinstance(moment, bool) or not isinstance(moment, (int, float))
                or not math.isfinite(float(moment))):
            problems.append(f"{label}: t must be a finite number or null")
            moment = None
        evidence = issue.get("evidence")
        if not isinstance(evidence, list):
            problems.append(f"{label}: evidence must be a list")
            evidence = []
        if not evidence:
            problems.append(f"{label}: no evidence path")
        clean_evidence = []
        for target in evidence:
            if not isinstance(target, str) or not target:
                problems.append(f"{label}: evidence path must be a non-empty string")
                continue
            if Path(target).is_absolute() or PureWindowsPath(target).is_absolute():
                problems.append(f"{label}: evidence path must be relative: {target}")
                continue
            clean_evidence.append(target)
            if not _alive(_resolve(out_dir, target)):
                problems.append(f"{label}: evidence missing or empty: {target}")
        figure = issue.get("figure")
        if figure is not None:
            if not isinstance(figure, str) or Path(figure).is_absolute() \
                    or PureWindowsPath(figure).is_absolute():
                problems.append(f"{label}: figure path must be relative")
                figure = None
            else:
                try:
                    _resolve(out_dir, figure).resolve().relative_to(out_dir.resolve())
                except ValueError:
                    problems.append(f"{label}: figure path escapes OUT: {figure}")
                    figure = None
        frame_based = any(target.replace("\\", "/").startswith("evidence/")
                          for target in clean_evidence)
        if frame_based and issue.get("severity") in ("P0", "P1"):
            if not figure or not _alive(_resolve(out_dir, figure)):
                problems.append(f"{label}: {issue.get('severity')} with frame evidence needs a figure")
        clean.append({**issue, "problem": problem, "t": moment,
                      "evidence": clean_evidence, "figure": figure})
    order = {level: n for n, level in enumerate(SEVERITIES)}
    clean.sort(key=lambda i: (order.get(i.get("severity"), 9), i.get("t") or 0))
    return clean, problems


def _where(issue: dict) -> str:
    parts = [fmt_label(issue["t"]) if issue.get("t") is not None else None,
             issue.get("where"), issue.get("layer")]
    return " · ".join(str(part) for part in parts if part)


def _cell(text) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ")


def render_issues(issues: list[dict]) -> str:
    """The report's problem list: P0/P1 one block each with their figure,
    P2 as a compact table. Paths are relative to analysis/."""
    lines: list[str] = []
    for level in ("P0", "P1"):
        group = [issue for issue in issues if issue.get("severity") == level]
        if not group:
            continue
        lines += [f"**{LEVEL_TITLES[level]}**", ""]
        for issue in group:
            lines += [f"### {issue.get('id') or level} · {_where(issue)}", "",
                      f"**问题**：{issue['problem']}", ""]
            if issue.get("why"):
                lines += [f"**为什么重要**：{issue['why']}", ""]
            if issue.get("fix"):
                lines += [f"**改法**：{issue['fix']}", ""]
            if issue.get("figure"):
                lines += [f"![{_cell(issue['problem'])[:40]}](../{issue['figure']})", ""]
            lines += ["证据：" + "、".join(f"`{target}`" for target in issue["evidence"]), ""]
    minor = [issue for issue in issues if issue.get("severity") == "P2"]
    if minor:
        lines += [f"**{LEVEL_TITLES['P2']}**", "",
                  "| # | 位置 | 问题 | 改法 | 证据 |", "| --- | --- | --- | --- | --- |"]
        for number, issue in enumerate(minor, 1):
            lines.append(f"| {number} | {_cell(_where(issue))} | {_cell(issue['problem'])} | "
                         f"{_cell(issue.get('fix'))} | "
                         f"{_cell('、'.join(issue['evidence']))} |")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def check_out(out_dir: Path) -> dict:
    """Verify a finished OUT: every manifest record healthy, every evidence
    link in analysis/*.md resolving to a non-empty file, the issue list sound."""
    problems: list[str] = []
    checked = {"manifest_scripts": 0, "links": 0, "issues": 0}
    out_dir = Path(out_dir)
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.exists():
        problems.append("manifest.json missing")
    else:
        for name, record in (read_json(manifest_path).get("scripts") or {}).items():
            checked["manifest_scripts"] += 1
            status = record.get("status")
            if status not in ("ok", "no_speech"):
                problems.append(f"manifest: {name} status {status}")
            for missing in record.get("missing") or []:
                problems.append(f"manifest: {name} output missing: {missing}")
    analysis = Path(out_dir) / "analysis"
    for doc in sorted(analysis.glob("*.md")) if analysis.exists() else []:
        text = doc.read_text(encoding="utf-8", errors="replace")
        for target in LINK_RE.findall(text):
            target = target.strip().split(" ")[0].strip("<>")
            if re.match(r"^[a-z]+://", target) or target.startswith("#"):
                continue
            checked["links"] += 1
            path = (doc.parent / target).resolve()
            if not _alive(path):
                problems.append(f"{doc.name}: broken link {target}")
    if (out_dir / "data" / "issues.json").exists():
        issues, issue_problems = load_issues(out_dir)
        checked["issues"] = len(issues)
        problems.extend(issue_problems)
    return {"ok": not problems, "problems": problems, "checked": checked}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--api", action="store_true",
                        help="Print the one-page API card for model-written scripts")
    parser.add_argument("command", nargs="?", choices=("check", "issues"),
                        help="check: verify a finished OUT directory; "
                             "issues: validate data/issues.json and print the "
                             "problem list as markdown")
    parser.add_argument("out_dir", nargs="?", help="OUT directory for check / issues")
    args = parser.parse_args(argv)

    if args.api:
        print(API_CARD)
        return 0
    if args.command in ("check", "issues"):
        if not args.out_dir:
            parser.error(f"{args.command} needs <OUT>")
        out_dir = Path(args.out_dir).expanduser().resolve()
        if not out_dir.is_dir():
            print(json.dumps({"ok": False, "problems": [f"not a directory: {out_dir}"]},
                             ensure_ascii=False))
            return 1
        if args.command == "issues":
            issues, problems = load_issues(out_dir)
            if problems:
                # validation goes to stderr, the markdown to stdout
                print(json.dumps({"ok": False, "problems": problems},
                                 ensure_ascii=False), file=sys.stderr)
                return 1
            print(render_issues(issues), end="")
            return 0
        result = check_out(out_dir)
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0 if result["ok"] else 1
    parser.print_help(sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
