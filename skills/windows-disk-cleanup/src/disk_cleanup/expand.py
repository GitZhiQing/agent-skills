"""Read-only, bounded directory expansion.

This module only inspects directory metadata.  It never changes a scan, emits
cleanup recommendations, or grants permission to delete anything.
"""

from __future__ import annotations

import os
import stat
import time
from typing import Any, Dict, Tuple

from disk_cleanup.winutil import (
    fs_path,
    is_reparse_entry,
    is_reparse_path,
    is_subpath,
    iso_from_timestamp,
    is_subpath,
)


def _scan_value(scan: Any, key: str, default: Any = "") -> Any:
    if isinstance(scan, dict):
        return scan.get(key, default)
    return getattr(scan, key, default)


def _resolve_target(scan: Any, path: os.PathLike) -> Tuple[str, Dict[str, str]]:
    """Resolve a target and prove it is lexically inside the scanned root."""
    root = os.path.abspath(os.fspath(_scan_value(scan, "root")))
    if not root:
        raise ValueError("扫描结果缺少 root")
    requested = os.fspath(path)
    if not requested:
        raise ValueError("path 不能为空")
    target = os.path.abspath(os.path.join(root, requested)) if not os.path.isabs(requested) else os.path.abspath(requested)
    if not is_subpath(target, root):
        raise ValueError(f"path 不属于扫描根目录：{target}")
    return target, {"path": target, "root": root}


def _reparse_ancestor(target: str, root: str) -> str:
    """Return a reparse ancestor below root, preventing indirect link traversal."""
    relative = os.path.relpath(target, root)
    current = root
    for part in relative.split(os.sep):
        if part in ("", ".", ".."):
            continue
        current = os.path.join(current, part)
        if is_reparse_path(current):
            return current
    return ""


def _error(path: str, exc: BaseException) -> Dict[str, str]:
    return {"path": path, "error": f"{type(exc).__name__}: {exc}"}



def expand_path(
    scan: Any, path: os.PathLike, max_depth: int = 2,
    max_entries: int = 500, max_seconds: float = 30,
) -> Dict[str, Any]:
    """Return a bounded recursive metadata tree without following reparse points.

    Depth zero returns only target metadata.  ``max_entries`` counts descendant
    files and directories (not the target); reaching it marks the tree partial.
    """
    if not isinstance(max_depth, int) or max_depth < 0:
        raise ValueError("max_depth 必须是非负整数")
    if not isinstance(max_entries, int) or max_entries < 0:
        raise ValueError("max_entries 必须是非负整数")
    if max_seconds < 0:
        raise ValueError("max_seconds 不能为负数")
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
        "children": [],
        "truncated": False,
        "errors": [],
    }
    started = time.monotonic()

    def expired() -> bool:
        return max_seconds > 0 and time.monotonic() - started >= max_seconds

    try:
        target_stat = os.stat(fs_path(target), follow_symlinks=False)
    except OSError as exc:
        result["errors"].append(_error(target, exc))
        result["truncated"] = True
        return result
    result["mtime"] = iso_from_timestamp(target_stat.st_mtime)
    result["ctime"] = iso_from_timestamp(target_stat.st_ctime)
    reparse = _reparse_ancestor(target, context["root"])
    if reparse or is_reparse_path(target):
        result["errors"].append({"path": reparse or target, "error": "reparse point was not followed"})
        result["truncated"] = True
        return result
    if not stat.S_ISDIR(target_stat.st_mode):
        result["size"] = int(target_stat.st_size)
        result["files"] = 1
        return result

    visited = 0

    def walk(directory: str, depth: int) -> Dict[str, Any]:
        nonlocal visited
        node: Dict[str, Any] = {
            "path": directory,
            "name": os.path.basename(directory.rstrip(os.sep)),
            "kind": "dir",
            "size": 0,
            "files": 0,
            "mtime": None,
            "ctime": None,
            "reparse": False,
            "children": [],
            "truncated": False,
        }
        if expired():
            result["truncated"] = node["truncated"] = True
            return node
        try:
            st = os.stat(fs_path(directory), follow_symlinks=False)
            node["mtime"] = iso_from_timestamp(st.st_mtime)
            node["ctime"] = iso_from_timestamp(st.st_ctime)
            iterator = os.scandir(fs_path(directory))
        except OSError as exc:
            result["errors"].append(_error(directory, exc))
            result["truncated"] = node["truncated"] = True
            return node
        with iterator:
            for child in iterator:
                if expired() or visited >= max_entries:
                    result["truncated"] = node["truncated"] = True
                    break
                visited += 1
                try:
                    reparse = is_reparse_entry(child)
                    is_dir = child.is_dir(follow_symlinks=False)
                    child_stat = child.stat(follow_symlinks=False)
                except OSError as exc:
                    result["errors"].append(_error(child.path, exc))
                    result["truncated"] = node["truncated"] = True
                    continue
                item: Dict[str, Any] = {
                    "path": child.path,
                    "name": child.name,
                    "kind": "dir" if is_dir else "file",
                    "size": 0 if reparse else int(child_stat.st_size),
                    "files": 0,
                    "mtime": iso_from_timestamp(child_stat.st_mtime),
                    "ctime": iso_from_timestamp(child_stat.st_ctime),
                    "reparse": reparse,
                    "children": [],
                    "truncated": False,
                }
                node["children"].append(item)
                if reparse:
                    continue
                if is_dir:
                    if depth + 1 > max_depth:
                        item["truncated"] = result["truncated"] = True
                        continue
                    sub = walk(child.path, depth + 1)
                    item.update(sub)
                else:
                    item["files"] = 1
                node["size"] += item["size"]
                node["files"] += item["files"]
        node["children"].sort(key=lambda item: (item["kind"] != "dir", item["name"].lower(), item["name"]))
        return node

    expanded = walk(target, 0)
    result["size"] = expanded["size"]
    result["files"] = expanded["files"]
    result["children"] = expanded["children"]
    result["truncated"] = bool(result["truncated"] or expanded["truncated"])
    return result
