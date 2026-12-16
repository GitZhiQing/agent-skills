"""Read-only forensic summaries for a path inside an existing scan.

Recent writes are estimated from file modification time, not USN records.  No
file content is opened and no cleanup recommendation or delete authority is
produced.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import subprocess
import time
from collections import defaultdict
from typing import Any, Dict, List, Tuple

from disk_cleanup.expand import _error, _reparse_ancestor, _resolve_target, _scan_value
from disk_cleanup.winutil import (
    fs_path,
    is_reparse_entry,
    is_reparse_path,
    iso_from_timestamp,
    is_subpath,
)

RECENT_DAYS = (1, 7, 30)
TOP_FILE_LIMIT = 10
EXTENSION_LIMIT = 20
MAX_FORENSIC_FILES = 200_000
MAX_FORENSIC_SECONDS = 60.0


def _metadata(st: os.stat_result) -> Dict[str, Any]:
    return {
        "size": int(st.st_size),
        "files": 1 if stat.S_ISREG(st.st_mode) else 0,
        "mtime": iso_from_timestamp(st.st_mtime),
        "ctime": iso_from_timestamp(st.st_ctime),
    }


def _query_processes(target: str) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    """Best-effort read-only Win32_Process query; failure never raises."""
    empty = {"supported": False, "queried": False, "matches": [], "error": ""}
    if os.name != "nt":
        empty["error"] = "process lookup is only supported on Windows"
        return empty, []
    # Base64 transport avoids embedding user-controlled paths in script source.
    encoded = base64.b64encode(target.encode("utf-16le")).decode("ascii")
    script = (
        "$p=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String('" + encoded + "'));"
        "@(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object { "
        "$_.ExecutablePath -and $_.ExecutablePath.StartsWith($p,"
        "[StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { "
        "@{pid=$_.ProcessId;name=$_.Name;path=$_.ExecutablePath} }) | "
        "ConvertTo-Json -Compress"
    )
    try:
        completed = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=10, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "PowerShell query failed").strip()
            empty["error"] = detail[:500]
            return empty, []
        text = completed.stdout.strip()
        if not text:
            return {"supported": True, "queried": True, "matches": [], "error": ""}, []
        raw = json.loads(text)
        records = raw if isinstance(raw, list) else [raw]
        matches = []
        for item in records:
            if not isinstance(item, dict) or not item.get("path"):
                continue
            if is_subpath(str(item["path"]), target):
                matches.append({
                    "pid": item.get("pid"),
                    "name": str(item.get("name") or ""),
                    "path": str(item["path"]),
                })
        return {"supported": True, "queried": True, "matches": matches, "error": ""}, []
    except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
        empty["error"] = f"{type(exc).__name__}: {exc}"[:500]
        return empty, [{"path": target, "error": empty["error"]}]


def forensics_path(
    scan: Any, path: os.PathLike, include_process: bool = False,
    include_usn: bool = False,
) -> Dict[str, Any]:
    """Collect metadata and activity evidence without modifying the filesystem."""
    target, context = _resolve_target(scan, path)
    result: Dict[str, Any] = {
        "schema": 1,
        "scan_id": str(_scan_value(scan, "scan_id")),
        "path": target,
        "root": context["root"],
        "size": 0,
        "files": 0,
        "mtime": None,
        "ctime": None,
        "recent_write_bytes": {f"{days}d": 0 for days in RECENT_DAYS},
        "largest_files": [],
        "extension_distribution": [],
        "processes": None,
        "usn": {
            "supported": False,
            "queried": False,
            "status": "not_implemented",
            "records": [],
            "reason": "v1.0 reports support status only; no USN journal is read",
        },
        "truncated": False,
        "errors": [],
    }
    try:
        target_stat = os.stat(fs_path(target), follow_symlinks=False)
    except OSError as exc:
        result["errors"].append(_error(target, exc))
        result["truncated"] = True
    else:
        result.update(_metadata(target_stat))
        reparse = _reparse_ancestor(target, context["root"])
        if reparse or is_reparse_path(target):
            result["errors"].append({"path": reparse or target, "error": "reparse point was not followed"})
            result["truncated"] = True
        elif stat.S_ISDIR(target_stat.st_mode):
            _collect_directory(result, target)
        else:
            _collect_file(result, target, target_stat)

    if include_process:
        processes, errors = _query_processes(target)
        result["processes"] = processes
        result["errors"].extend(errors)
    return result


def _collect_file(result: Dict[str, Any], path: str, st: os.stat_result) -> None:
    size = int(st.st_size)
    result["size"] += size
    result["files"] += 1
    now = time.time()
    for days in RECENT_DAYS:
        if st.st_mtime >= now - days * 86400:
            result["recent_write_bytes"][f"{days}d"] += size
    result["largest_files"].append({
        "path": path, "size": size, "mtime": iso_from_timestamp(st.st_mtime),
    })
    result["largest_files"].sort(key=lambda item: (-item["size"], item["path"]))
    del result["largest_files"][TOP_FILE_LIMIT:]


def _collect_directory(result: Dict[str, Any], target: str) -> None:
    # Do not count the root directory's own st_size as file bytes.
    result["size"] = 0
    result["files"] = 0
    now = time.time()
    extensions: Dict[str, Dict[str, int]] = defaultdict(lambda: {"bytes": 0, "files": 0})
    stack = [target]
    processed = 0
    started = time.monotonic()
    while stack:
        directory = stack.pop()
        try:
            iterator = os.scandir(fs_path(directory))
        except OSError as exc:
            result["errors"].append(_error(directory, exc))
            result["truncated"] = True
            continue
        with iterator:
            for child in iterator:
                if processed >= MAX_FORENSIC_FILES or time.monotonic() - started >= MAX_FORENSIC_SECONDS:
                    result["truncated"] = True
                    return
                processed += 1
                try:
                    if is_reparse_entry(child):
                        continue
                    if child.is_dir(follow_symlinks=False):
                        stack.append(child.path)
                        continue
                    if not child.is_file(follow_symlinks=False):
                        continue
                    st = child.stat(follow_symlinks=False)
                except OSError as exc:
                    result["errors"].append(_error(child.path, exc))
                    result["truncated"] = True
                    continue
                size = int(st.st_size)
                result["size"] += size
                result["files"] += 1
                for days in RECENT_DAYS:
                    if st.st_mtime >= now - days * 86400:
                        result["recent_write_bytes"][f"{days}d"] += size
                result["largest_files"].append({
                    "path": child.path, "size": size, "mtime": iso_from_timestamp(st.st_mtime),
                })
                result["largest_files"].sort(key=lambda item: (-item["size"], item["path"]))
                del result["largest_files"][TOP_FILE_LIMIT:]
                ext = os.path.splitext(child.name)[1].lower() or "(none)"
                extensions[ext]["bytes"] += size
                extensions[ext]["files"] += 1
    distribution = [
        {"extension": ext, "bytes": bucket["bytes"], "files": bucket["files"]}
        for ext, bucket in extensions.items()
    ]
    distribution.sort(key=lambda item: (-item["bytes"], item["extension"]))
    result["extension_distribution"] = distribution[:EXTENSION_LIMIT]
    if len(distribution) > EXTENSION_LIMIT:
        result["truncated"] = True
