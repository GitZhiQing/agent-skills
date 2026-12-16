"""Recycle-bin-only execution for v1.0 operations."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from disk_cleanup.recycle import RecycleError, recycle_paths
from disk_cleanup.rules import asset_file
from disk_cleanup.winutil import (
    get_volume_info,
    is_reparse_path,
    iso_now,
    normalize,
    parse_json_output,
    run_powershell,
    volume_root,
)


class ExecutionError(Exception):
    pass


def _volume_for(path: str) -> Dict[str, Any]:
    return get_volume_info(volume_root(path))


def dry_run(planned: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "ok": not any(item.get("invalid") for item in planned),
        "dry_run": True,
        "mode": "recycle",
        "planned": planned,
        "estimated_bytes": sum(int(item.get("size") or 0) for item in planned),
        "volume_before": _volume_for(planned[0]["path"]) if planned else {},
    }


def recycle_planned(planned: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not planned:
        raise ExecutionError("没有可执行的回收站条目。")
    for item in planned:
        if item.get("mode", "recycle") != "recycle":
            raise ExecutionError("v1.0 只支持回收站模式。")
        if is_reparse_path(item["path"]):
            raise ExecutionError(f"符号链接/目录联接不能删除：{item['path']}")
    before = _volume_for(planned[0]["path"])
    results = recycle_paths([item["path"] for item in planned])
    by_path = {normalize(str(result.get("path", ""))): result for result in results}
    items = []
    for item in planned:
        result = by_path.get(normalize(item["path"]), {})
        ok = bool(result.get("ok"))
        error = str(result.get("error") or "")
        if not ok and "no longer exists" in error.lower():
            status = "skipped_missing"
        else:
            status = "moved_to_recycle_bin" if ok else "failed"
        items.append({
            **item,
            "status": status,
            "moved_bytes": int(item.get("size") or 0) if ok else 0,
            "error": "" if ok else error or "回收站操作未返回结果",
        })
    after = _volume_for(planned[0]["path"])
    failed = sum(1 for item in items if item["status"] in ("failed", "partial"))
    skipped = sum(1 for item in items if item["status"].startswith("skipped"))
    return {
        "schema": 1,
        "started_at": iso_now(),
        "finished_at": iso_now(),
        "mode": "recycle",
        "volume_before": before,
        "volume_after": after,
        "items": items,
        "summary": {
            "selected": len(items),
            "deleted": sum(1 for item in items if item["status"] == "moved_to_recycle_bin"),
            "partial": 0,
            "failed": failed,
            "skipped": skipped,
            "moved_to_recycle_bin_bytes": sum(item["moved_bytes"] for item in items),
            "volume_freed": max(0, int(after.get("free") or 0) - int(before.get("free") or 0)),
        },
        "notes": ["条目已移入回收站；清空回收站后才会真正释放空间。"],
        "ok": failed == 0,
    }


def empty_recycle(drive: str, confirm_text: str) -> Dict[str, Any]:
    root = volume_root(drive)
    expected = root.rstrip("\\")
    if confirm_text.rstrip("\\").lower() != expected.lower():
        raise ExecutionError("确认文本必须与目标盘符一致，例如 C:")
    script = asset_file("ps/empty_recycle.ps1")
    if not script.exists():
        raise ExecutionError("缺少 empty_recycle.ps1。")
    before = _volume_for(root)
    code, out, err = run_powershell(script, ["-DriveRoot", root, "-ConfirmText", confirm_text], timeout=600)
    data = parse_json_output(out)
    if code == 127:
        raise ExecutionError("找不到 PowerShell，无法清空回收站。")
    if not isinstance(data, dict):
        raise ExecutionError(f"无法解析回收站清空结果：{(err or out)[:500]}")
    after = _volume_for(root)
    return {
        "schema": 1,
        "drive": root,
        "confirmed": True,
        "volume_before": before,
        "volume_after": after,
        "powershell": data,
        "freed_bytes": max(0, int(after.get("free") or 0) - int(before.get("free") or 0)),
        "ok": bool(data.get("ok")) and code == 0,
    }
