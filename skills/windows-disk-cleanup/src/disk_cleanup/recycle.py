"""Windows Recycle Bin integration."""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any, Dict, List

from disk_cleanup.rules import asset_file
from disk_cleanup.winutil import parse_json_output, run_powershell


class RecycleError(Exception):
    pass


def recycle_paths(paths: List[str]) -> List[Dict[str, Any]]:
    script = asset_file("ps/recycle.ps1")
    if not script.exists():
        raise RecycleError("缺少 PowerShell 回收站脚本 assets/ps/recycle.ps1。")
    handle = tempfile.NamedTemporaryFile(
        mode="w", suffix=".json", prefix="wdc-recycle-", delete=False, encoding="utf-8"
    )
    temp_name = handle.name
    try:
        json.dump({"paths": paths}, handle, ensure_ascii=False)
        handle.close()
        code, out, err = run_powershell(script, ["-InputFile", temp_name], timeout=1800)
        if code == 127:
            raise RecycleError("找不到 PowerShell，无法移入回收站。")
        if code != 0:
            detail = (err or out or "").strip()
            raise RecycleError(f"PowerShell 回收站操作失败（exit {code}）：{detail[:500]}")
        data = parse_json_output(out)
        if not isinstance(data, dict):
            raise RecycleError("无法解析 PowerShell 回收站结果。")
        results = data.get("results")
        if isinstance(results, dict):
            results = [results]
        if not isinstance(results, list):
            raise RecycleError("PowerShell 回收站结果缺少 results 数组。")
        return [item for item in results if isinstance(item, dict)]
    finally:
        try:
            handle.close()
        except Exception:
            pass
        try:
            os.unlink(temp_name)
        except OSError:
            pass
