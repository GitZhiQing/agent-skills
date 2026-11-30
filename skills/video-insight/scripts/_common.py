"""Shared helpers for video-insight scripts.

Conventions enforced here:
- Scripts emit structured JSON; ffmpeg stderr is never parsed by eye.
- No /tmp: the default workdir is <cwd>/video-insight/<slug>/, overridable
  with --output-dir (/tmp has no reliable meaning on Windows Git Bash).
- Every run records itself in <output-dir>/manifest.json and stat-checks its
  outputs, so a broken archive shows up immediately rather than silently.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

# Windows consoles may default to a legacy codepage; force UTF-8 so printing
# JSON with Chinese filenames never crashes.
try:  # pragma: no cover - environment dependent
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

WORKDIR_NAME = "video-insight"
SKILL_DIR = Path(__file__).resolve().parent.parent

# Image readers downscale anything longer than this (ZCode's Read tool measured
# at 2000 px), so evidence images are sized to stay within it.
LONG_EDGE_DEFAULT = 2000

# drawtext needs an explicit font file per platform; first existing one wins.
FONT_CANDIDATES = (
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
)


def _read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines (comments/blank lines skipped, quotes stripped)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        values[name.strip()] = value.strip().strip('"').strip("'")
    return values


def get_config(name: str, default: str | None = None) -> str | None:
    """Resolve a config value: environment variable > <skill>/.env > default.

    Both hosted-API credentials (VOLC_BIGMODEL_API_KEY for transcription,
    PADDLEOCR_ACCESS_TOKEN for the OCR fallback) go through here so every
    script and doctor.py agree on one precedence.
    """
    value = os.environ.get(name, "").strip()
    if value:
        return value
    value = _read_env_file(SKILL_DIR / ".env").get(name, "").strip()
    if value:
        return value
    return default


def run(
    cmd: Sequence[str | Path], *, check: bool = True, timeout: int = 900
) -> subprocess.CompletedProcess[str]:
    """Run a command and capture stdout/stderr as text (encoding-tolerant)."""
    argv = [str(c) for c in cmd]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout)
    stdout = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"command failed (exit {proc.returncode}): {' '.join(argv)}\n"
            f"--- stderr (tail) ---\n{stderr[-4000:]}"
        )
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def run_bytes(
    cmd: Sequence[str | Path], *, check: bool = True, timeout: int = 900
) -> bytes:
    """Run a command and capture raw stdout bytes (for rawvideo/palette reads)."""
    argv = [str(c) for c in cmd]
    proc = subprocess.run(argv, capture_output=True, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"command failed (exit {proc.returncode}): {' '.join(argv)}\n"
            f"--- stderr (tail) ---\n{proc.stderr.decode('utf-8', 'replace')[-4000:]}"
        )
    return proc.stdout


def slugify(name: str) -> str:
    """Filesystem-safe slug from a filename; keeps CJK word characters."""
    stem = Path(name).stem or "video"
    slug = re.sub(r"[^\w]+", "_", stem, flags=re.UNICODE).strip("_")
    return slug[:60] or "video"


def default_output_dir(source: str | Path) -> Path:
    return Path.cwd() / WORKDIR_NAME / slugify(str(source))


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def fmt_ts(seconds: float) -> str:
    """SRT timestamp HH:MM:SS,mmm (shared by transcript renderers)."""
    ms = round(max(seconds, 0) * 1000)
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def find_font() -> str | None:
    """First existing font file for drawtext time labels, or None."""
    return next((path for path in FONT_CANDIDATES if Path(path).exists()), None)


def fmt_label(seconds: float) -> str:
    """Compact wall-clock label for a frame: MM:SS.s (HH:MM:SS past an hour)."""
    tenths = int(round(max(0.0, float(seconds)) * 10))
    hours, rest = divmod(tenths, 36_000)
    minutes, rest = divmod(rest, 600)
    secs, tenth = divmod(rest, 10)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}.{tenth}"
    return f"{minutes:02d}:{secs:02d}.{tenth}"


def _drawtext_escape(text: str) -> str:
    """Escape the characters drawtext's text expansion treats specially."""
    return "".join("\\" + ch if ch in "\\'%:" else ch for ch in text)


_FILTER_CACHE: dict[str, bool] = {}


def has_filter(name: str) -> bool:
    """Whether this ffmpeg build lists the filter (cached; False without ffmpeg)."""
    if name not in _FILTER_CACHE:
        names: set[str] = set()
        try:
            proc = run(["ffmpeg", "-hide_banner", "-filters"], check=False, timeout=60)
        except Exception:
            proc = None
        for line in (proc.stdout if proc else "").splitlines():
            # filter rows look like: " TSC name  caps  description"
            parts = line.split()
            if len(parts) >= 3 and parts[0] and set(parts[0]) <= {".", "T", "S", "C"}:
                names.add(parts[1])
        _FILTER_CACHE[name] = name in names
    return _FILTER_CACHE[name]


def label_filter(font: str | None, fontsize: int, text: str | None = None) -> str | None:
    """drawtext stamping a timestamp in a frame's top-left corner.

    text=None stamps the frame's own pts (fps-sampled tiles); a literal text is
    for frames whose pts says nothing (filmstrip cells). Returns None when
    labels are impossible (no font, no drawtext) so callers can record
    `time_labels: false` instead of failing.
    """
    if not font or not has_filter("drawtext"):
        return None
    body = "%{pts\\:hms}" if text is None else _drawtext_escape(text)
    fontfile = font.replace(":", r"\:")  # the drive colon would end the option
    return (
        f"drawtext=fontfile='{fontfile}':text='{body}'"
        f":fontsize={fontsize}:fontcolor=white:box=1:boxcolor=black@0.6:x=4:y=4"
    )


def update_manifest(
    output_dir: Path,
    script: str,
    *,
    status: str,
    outputs: Iterable[Path] = (),
    error: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict:
    """Record one script run into <output_dir>/manifest.json.

    Every listed output is stat-checked: a missing/empty file flips the record
    status to "missing_files" so archive failures are visible right away.
    """
    manifest_path = Path(output_dir) / "manifest.json"
    manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            manifest = read_json(manifest_path)
        except Exception:
            manifest = {}
    entries = []
    missing = []
    for out in outputs:
        out = Path(out)
        if out.exists() and out.stat().st_size > 0:
            entries.append(
                {"file": out.name, "path": str(out), "bytes": out.stat().st_size}
            )
        else:
            missing.append(str(out))
    record: dict[str, Any] = {
        "status": status if not missing else "missing_files",
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "outputs": entries,
    }
    if missing:
        record["missing"] = missing
    if error:
        record["error"] = error
    if extra:
        record.update(extra)
    manifest.setdefault("scripts", {})[script] = record
    write_json(manifest_path, manifest)
    return record


def fail_manifest(output_dir: Path, script: str, exc: Exception) -> None:
    """Best-effort manifest record when a script dies mid-run."""
    try:
        update_manifest(
            Path(output_dir), script, status="failed", error=str(exc)[:2000]
        )
    except Exception:
        pass
