"""Read-only metadata fingerprint for large unknown directories.

Inspect never reads file contents unless ``read_snippets`` is explicit.  It
does not follow reparse points and does not expand sensitive directories
(credentials, browser profiles, chat data); those are returned as metadata
only so the Agent can exclude them.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from disk_cleanup.safety import sensitive_reason
from disk_cleanup.winutil import (
    fs_path,
    is_reparse_entry,
    is_reparse_path,
    iso_from_timestamp,
    iso_now,
    normalize,
)

INSPECT_SCHEMA = 1
DEFAULT_TOP = 30
DEFAULT_MIN_SIZE = 300 * 1024 * 1024
DEFAULT_MAX_SECONDS = 60.0
DEFAULT_MAX_DEPTH = 2
DEFAULT_MAX_FILES = 200_000
DEFAULT_SECONDS_PER_TARGET = 10.0
MAX_CHILD_DIRS = 50
MAX_MARKERS = 20
MAX_EXTENSIONS = 8
MAX_TOP_FILES = 5
MAX_SNIPPETS = 5
MAX_SNIPPET_BYTES = 4096
MAX_SKIPPED = 200
RECENT_SECONDS = 30 * 24 * 60 * 60
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_MARKER_NAMES = {
    ".git",
    "package.json",
    "pyproject.toml",
    "cargo.toml",
    "go.mod",
    "readme",
    "readme.md",
    "readme.txt",
}
_SNIPPET_PREFIXES = ("readme",)


def _is_marker(name: str) -> bool:
    lower = name.lower()
    return lower in _MARKER_NAMES or lower.endswith(".sln")


def _is_snippet_marker(name: str) -> bool:
    lower = name.lower()
    if not (_is_marker(name) and lower != ".git"):
        return False
    return (
        lower in ("package.json", "pyproject.toml", "cargo.toml", "go.mod")
        or lower.endswith(".sln")
        or lower.startswith(_SNIPPET_PREFIXES)
    )


@dataclass
class InspectOptions:
    top: int = DEFAULT_TOP
    min_size: int = DEFAULT_MIN_SIZE
    include_caution: bool = False
    read_snippets: bool = False
    max_seconds: float = DEFAULT_MAX_SECONDS
    max_depth: int = DEFAULT_MAX_DEPTH
    max_files: int = DEFAULT_MAX_FILES
    seconds_per_target: float = DEFAULT_SECONDS_PER_TARGET


def _entry_size(entry: Dict[str, Any]) -> int:
    try:
        return max(0, int(entry.get("size") or 0))
    except (TypeError, ValueError):
        return 0


def select_targets(
    scan: Dict[str, Any], options: InspectOptions
) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    seen = set()
    for entry in scan.get("entries", []):
        if not isinstance(entry, dict) or not entry.get("path"):
            continue
        if entry.get("is_root") or not entry.get("selectable", False):
            continue
        recommendation = str(entry.get("recommendation", ""))
        if recommendation == "review":
            pass
        elif (
            recommendation == "caution"
            and options.include_caution
            and not entry.get("rule_id")
        ):
            pass
        else:
            continue
        if _entry_size(entry) < options.min_size:
            continue
        key = normalize(str(entry["path"]))
        if key in seen:
            continue
        seen.add(key)
        candidates.append(entry)
    candidates.sort(
        key=lambda item: (-_entry_size(item), str(item.get("path", "")).lower())
    )
    return candidates[: max(0, options.top)]


def _safe_mtime(path: str) -> Optional[str]:
    try:
        return iso_from_timestamp(os.stat(fs_path(path), follow_symlinks=False).st_mtime)
    except OSError:
        return None


def _empty_fingerprint(entry: Dict[str, Any], path: str) -> Dict[str, Any]:
    return {
        "path": str(entry.get("path", path)),
        "kind": str(entry.get("kind", "dir")),
        "size": entry.get("size"),
        "files": entry.get("files"),
        "mtime": entry.get("mtime") or _safe_mtime(path),
        "child_dirs": [],
        "markers": [],
        "ext_histogram": [],
        "top_files": [],
        "recent_30d_ratio": 0.0,
        "truncated": False,
        "sensitive": False,
        "untrusted": False,
        "snippets": [],
        "skipped_reason": "",
    }


def _read_snippets(
    target: str, names: List[str]
) -> List[Dict[str, Any]]:
    snippets: List[Dict[str, Any]] = []
    for name in names:
        if len(snippets) >= MAX_SNIPPETS:
            break
        full = os.path.join(target, name)
        try:
            with open(fs_path(full), "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read(MAX_SNIPPET_BYTES + 1)
        except OSError:
            continue
        truncated = len(text) > MAX_SNIPPET_BYTES
        text = text[:MAX_SNIPPET_BYTES]
        text = _CONTROL_RE.sub(" ", text)
        snippets.append({"file": name, "text": text, "truncated": truncated})
    return snippets


def fingerprint_target(
    entry: Dict[str, Any],
    options: InspectOptions,
    deadline: Optional[float] = None,
    now: Optional[float] = None,
) -> Dict[str, Any]:
    path = str(entry.get("path", ""))
    fingerprint = _empty_fingerprint(entry, path)
    if not path:
        fingerprint["skipped_reason"] = "missing"
        return fingerprint

    sensitive = sensitive_reason(path)
    if sensitive:
        fingerprint.update(
            {
                "sensitive": True,
                "skipped_reason": "sensitive",
                "untrusted": False,
                "snippets": [],
            }
        )
        return fingerprint

    if is_reparse_path(path):
        fingerprint["skipped_reason"] = "reparse"
        return fingerprint
    if not os.path.exists(fs_path(path)):
        fingerprint["skipped_reason"] = "missing"
        return fingerprint

    now = time.time() if now is None else now
    is_dir = os.path.isdir(fs_path(path))
    if not is_dir:
        ext = os.path.splitext(path)[1].lower() or "(none)"
        try:
            stat = os.stat(fs_path(path), follow_symlinks=False)
            size = int(stat.st_size)
            mtime = stat.st_mtime
        except OSError:
            size = 0
            mtime = now
        fingerprint.update(
            {
                "kind": "file",
                "size": entry.get("size") if entry.get("size") is not None else size,
                "files": 1,
                "ext_histogram": [
                    {"ext": ext, "bytes": size, "files": 1}
                ],
                "top_files": [
                    {
                        "name": os.path.basename(path),
                        "size": size,
                        "mtime": iso_from_timestamp(mtime),
                    }
                ],
                "recent_30d_ratio": 1.0 if mtime >= now - RECENT_SECONDS else 0.0,
            }
        )
        if options.read_snippets and _is_snippet_marker(os.path.basename(path)):
            snippets = _read_snippets(os.path.dirname(path) or ".", [os.path.basename(path)])
            fingerprint["snippets"] = snippets
            fingerprint["untrusted"] = bool(snippets)
        return fingerprint

    state: Dict[str, Any] = {
        "sampled_files": 0,
        "recent": 0,
        "ext": {},
        "top": [],
        "child_dirs": [],
        "markers": [],
        "snippet_names": [],
        "truncated": False,
        "reparse_skipped": 0,
    }

    def stop() -> bool:
        if state["truncated"]:
            return True
        if deadline is not None and time.monotonic() > deadline:
            state["truncated"] = True
            return True
        if state["sampled_files"] >= options.max_files:
            state["truncated"] = True
            return True
        return False

    def walk(directory: str, depth: int) -> None:
        if stop():
            return
        try:
            with os.scandir(fs_path(directory)) as iterator:
                entries = list(iterator)
        except OSError:
            state["truncated"] = True
            return
        for child in entries:
            if stop():
                return
            if is_reparse_entry(child):
                state["reparse_skipped"] += 1
                continue
            try:
                is_child_dir = child.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_child_dir:
                if depth == 0:
                    state["child_dirs"].append(child.name)
                if depth + 1 <= options.max_depth:
                    walk(child.path, depth + 1)
                else:
                    # The directory exists but is beyond the depth budget.
                    state["truncated"] = True
                continue
            if depth == 0:
                if _is_marker(child.name):
                    state["markers"].append(child.name)
                    if _is_snippet_marker(child.name):
                        state["snippet_names"].append(child.name)
            try:
                stat = child.stat(follow_symlinks=False)
            except OSError:
                continue
            state["sampled_files"] += 1
            size = int(stat.st_size)
            mtime = stat.st_mtime
            if mtime >= now - RECENT_SECONDS:
                state["recent"] += 1
            extension = os.path.splitext(child.name)[1].lower() or "(none)"
            bucket = state["ext"].setdefault(extension, {"bytes": 0, "files": 0})
            bucket["bytes"] += size
            bucket["files"] += 1
            if (
                len(state["top"]) < MAX_TOP_FILES
                or size > state["top"][-1]["size"]
            ):
                state["top"].append(
                    {
                        "name": os.path.relpath(child.path, path),
                        "size": size,
                        "mtime": iso_from_timestamp(mtime),
                    }
                )
                state["top"].sort(key=lambda item: (-item["size"], item["name"]))
                del state["top"][MAX_TOP_FILES:]

    walk(path, 0)
    if len(state["child_dirs"]) > MAX_CHILD_DIRS:
        state["truncated"] = True
    if len(state["markers"]) > MAX_MARKERS:
        state["truncated"] = True

    ext_histogram = [
        {"ext": ext, "bytes": bucket["bytes"], "files": bucket["files"]}
        for ext, bucket in state["ext"].items()
    ]
    ext_histogram.sort(key=lambda item: (-item["bytes"], item["ext"]))
    ext_histogram = ext_histogram[:MAX_EXTENSIONS]

    sampled = state["sampled_files"]
    fingerprint.update(
        {
            "child_dirs": sorted(set(state["child_dirs"]))[:MAX_CHILD_DIRS],
            "markers": sorted(set(state["markers"]))[:MAX_MARKERS],
            "ext_histogram": ext_histogram,
            "top_files": state["top"],
            "recent_30d_ratio": round(state["recent"] / sampled, 3) if sampled else 0.0,
            "truncated": bool(state["truncated"]),
            "reparse_skipped": int(state["reparse_skipped"]),
            "sampled_files": sampled,
        }
    )
    if options.read_snippets and state["snippet_names"]:
        snippets = _read_snippets(path, state["snippet_names"])
        fingerprint["snippets"] = snippets
        fingerprint["untrusted"] = bool(snippets)
    return fingerprint


def inspect_scan(scan: Dict[str, Any], options: InspectOptions) -> Dict[str, Any]:
    if options.top < 1:
        raise ValueError("--top 至少为 1")
    if options.min_size < 0:
        raise ValueError("--min-size 不能为负数")
    if options.max_seconds < 0:
        raise ValueError("--max-seconds 不能为负数")
    if options.max_depth < 0:
        raise ValueError("--max-depth 不能为负数")
    if options.max_files < 0:
        raise ValueError("--max-files 不能为负数")

    targets = select_targets(scan, options)
    started = time.monotonic()
    global_deadline = (
        started + options.max_seconds if options.max_seconds > 0 else None
    )
    results: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    for entry in targets:
        path = str(entry.get("path", ""))
        if global_deadline is not None and time.monotonic() > global_deadline:
            skipped.append({"path": path, "reason": "budget"})
            continue
        if not path:
            continue
        if is_reparse_path(path):
            skipped.append({"path": path, "reason": "reparse"})
            continue
        if not os.path.exists(fs_path(path)):
            skipped.append({"path": path, "reason": "missing"})
            continue
        target_deadline = (
            min(global_deadline, time.monotonic() + options.seconds_per_target)
            if global_deadline is not None
            else time.monotonic() + options.seconds_per_target
        )
        fingerprint = fingerprint_target(entry, options, deadline=target_deadline)
        reason = str(fingerprint.get("skipped_reason", ""))
        if reason in ("reparse", "missing"):
            skipped.append({"path": path, "reason": reason})
            continue
        results.append(fingerprint)

    return {
        "schema": INSPECT_SCHEMA,
        "scan_id": str(scan.get("scan_id", "")),
        "root": str(scan.get("root", "")),
        "generated_at": iso_now(),
        "budget": {
            "max_seconds": options.max_seconds,
            "max_files": options.max_files,
            "max_depth": options.max_depth,
            "seconds_per_target": options.seconds_per_target,
            "read_snippets": options.read_snippets,
            "top": options.top,
            "min_size": options.min_size,
            "include_caution": options.include_caution,
        },
        "targets": results,
        "skipped": skipped[:MAX_SKIPPED],
    }


def write_inspect(
    inspect_data: Dict[str, Any], output_dir: str, name: str = "inspect.json"
) -> str:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / name
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(inspect_data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return str(path)
