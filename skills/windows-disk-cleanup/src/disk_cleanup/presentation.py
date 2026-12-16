"""Chat-first JSON projections for v1.0."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List

from disk_cleanup.model import RECOMMENDATION_LABELS, ScanResult
from disk_cleanup.winutil import human_size, normalize


def _deepest_selectable(entries: Iterable[Any]) -> List[Any]:
    candidates = [entry for entry in entries if getattr(entry, "selectable", False) and getattr(entry, "size", None)]
    keys = {normalize(entry.path) for entry in candidates}
    parents = set()
    for entry in candidates:
        parent = os.path.dirname(normalize(entry.path))
        while parent and parent != normalize(entry.path):
            if parent in keys:
                parents.add(parent)
            next_parent = os.path.dirname(parent)
            if next_parent == parent:
                break
            parent = next_parent
    return [entry for entry in candidates if normalize(entry.path) not in parents]


def scan_summary(scan: ScanResult, top: int = 8) -> Dict[str, Any]:
    deepest = _deepest_selectable(scan.entries)
    counts = {key: 0 for key in RECOMMENDATION_LABELS}
    byte_counts = {key: 0 for key in RECOMMENDATION_LABELS}
    for entry in scan.entries:
        counts[entry.recommendation] = counts.get(entry.recommendation, 0) + 1
    for entry in deepest:
        byte_counts[entry.recommendation] = byte_counts.get(entry.recommendation, 0) + int(entry.size or 0)
    largest = sorted(deepest, key=lambda entry: -(entry.size or 0))[:top]
    return {
        "scan_id": scan.scan_id,
        "root": scan.root_display,
        "volume": scan.volume,
        "stats": scan.stats.to_dict(),
        "partial": bool(scan.stats.partial),
        "tiers": {
            key: {"count": counts.get(key, 0), "bytes": byte_counts.get(key, 0), "label": label}
            for key, label in RECOMMENDATION_LABELS.items()
        },
        "top": [
            {
                "path": entry.path,
                "title": entry.title,
                "size": entry.size,
                "size_h": human_size(entry.size),
                "recommendation": entry.recommendation,
                "rule_id": entry.rule_id,
            }
            for entry in largest
        ],
        "notes": list(scan.notes),
        "errors": list(scan.errors[:20]),
        "omitted_entries": scan.omitted_entries,
    }


def selection_summary(validation: Dict[str, Any]) -> Dict[str, Any]:
    planned = validation.get("planned") or []
    return {
        "selection_id": (validation.get("selection") or {}).get("selection_id", ""),
        "selected": len(planned),
        "estimated_bytes": validation.get("estimated_bytes") or 0,
        "estimated_h": human_size(validation.get("estimated_bytes") or 0),
        "items": [
            {
                "path": item.get("path"),
                "title": item.get("title"),
                "size": item.get("size"),
                "size_h": human_size(item.get("size")),
                "recommendation": item.get("recommendation"),
                "rule_id": item.get("rule_id"),
            }
            for item in planned[:30]
        ],
        "missing": validation.get("missing") or [],
        "covered": validation.get("covered") or [],
        "invalid": validation.get("invalid") or [],
    }


def cleanup_summary(result: Dict[str, Any]) -> Dict[str, Any]:
    summary = result.get("summary") or {}
    return {
        "ok": bool(result.get("ok")),
        "mode": result.get("mode", "recycle"),
        "selected": summary.get("selected", 0),
        "deleted": summary.get("deleted", 0),
        "failed": summary.get("failed", 0),
        "partial": summary.get("partial", 0),
        "skipped": summary.get("skipped", 0),
        "moved_to_recycle_bin_bytes": summary.get("moved_to_recycle_bin_bytes", summary.get("moved_bytes", 0)),
        "volume_freed": summary.get("volume_freed", 0),
        "items": result.get("items") or [],
        "notes": result.get("notes") or [],
    }


def chat_lines(payload: Dict[str, Any], kind: str) -> List[str]:
    if kind == "doctor":
        lines = [f"windows-disk-cleanup 环境检查：{payload.get('root', '')}"]
        for item in payload.get("checks", []):
            lines.append(f"- {item.get('name')}: {'OK' if item.get('ok') else item.get('detail')}")
        volume = payload.get("volume") or {}
        lines.append(f"可用 {human_size(volume.get('free'))} / 总容量 {human_size(volume.get('total'))}")
        return lines[:40]
    if kind == "rules":
        return [f"规则库：{payload.get('count', 0)} 条，更新 {payload.get('updated', '')}，错误 {len(payload.get('errors') or [])}"]
    if kind == "residuals":
        lines = [f"残留调查：{payload.get('app_query', '')}，命中 {len(payload.get('matches') or [])} 项"]
        for item in (payload.get("matches") or [])[:20]:
            lines.append(f"- {item.get('path')}（{item.get('kind')} / {item.get('confidence')}）")
        lines.extend(payload.get("limitations") or [])
        return lines[:40]
    if kind == "expand":
        return [
            f"展开：{payload.get('path', '')}",
            f"大小 {human_size(payload.get('size'))}，文件 {payload.get('files', 0)}，子项 {len(payload.get('children') or [])}，truncated={payload.get('truncated', False)}",
        ]
    if kind == "inspect":
        lines = [
            f"指纹：{payload.get('path', '')}",
            f"大小 {human_size(payload.get('size'))}，文件 {payload.get('files', 0)}，truncated={payload.get('truncated', False)}，sensitive={payload.get('sensitive', False)}",
        ]
        for item in (payload.get("top_files") or [])[:8]:
            lines.append(f"- {item.get('name')}：{human_size(item.get('size'))}")
        return lines[:40]
    if kind == "forensics":
        lines = [
            f"取证：{payload.get('path', '')}",
            f"大小 {human_size(payload.get('size'))}，文件 {payload.get('files', 0)}，truncated={payload.get('truncated', False)}",
            f"近 1/7/30 天写入：{payload.get('recent_write_bytes', {})}",
        ]
        for item in (payload.get("largest_files") or [])[:8]:
            lines.append(f"- {item.get('path')}：{human_size(item.get('size'))}")
        return lines[:40]
    if kind == "approve":
        return [
            f"已生成 confirmed operation：{payload.get('operation_dir', '')}",
            f"批准路径：{len(payload.get('approved_paths') or [])} 项",
        ]
    if kind == "dry_run":
        return [
            f"预演：{len(payload.get('planned') or [])} 项，约 {human_size(payload.get('estimated_bytes'))}",
            "未删除；执行前会再次复核 scan 与路径指纹。",
        ]
    if kind == "empty_recycle":
        return [
            f"回收站清空：{payload.get('drive', '')}，ok={payload.get('ok', False)}",
            f"可用空间变化：{human_size(payload.get('freed_bytes'))}",
        ]
    if kind == "scan":
        lines = [
            f"扫描完成：{payload.get('root', '')}（{payload.get('stats', {}).get('dirs', 0):,} 目录 / {payload.get('stats', {}).get('files', 0):,} 文件）",
            f"逻辑大小：{human_size(payload.get('stats', {}).get('bytes'))}；partial={payload.get('partial', False)}",
        ]
        for item in payload.get("top", [])[:8]:
            lines.append(f"- {item['path']}：{item['size_h']}（{item['recommendation']}）")
        lines.append("下一步：对目标路径运行 expand/select；批准前不会删除。")
        return lines[:40]
    if kind == "selection":
        lines = [
            f"选择 {payload.get('selection_id', '')}：{payload.get('selected', 0)} 项，约 {payload.get('estimated_h', '0 B')}",
        ]
        for item in payload.get("items", [])[:20]:
            lines.append(f"- {item['path']}：{item['size_h']}（{item['recommendation']}）")
        if payload.get("missing"):
            lines.append(f"已不存在：{len(payload['missing'])} 项")
        if payload.get("covered"):
            lines.append(f"父子覆盖：{len(payload['covered'])} 项")
        lines.append("批准后将生成 confirmed operation；普通删除只移入回收站。")
        return lines[:40]
    if kind == "cleanup":
        return [
            f"清理完成：成功 {payload.get('deleted', 0)}，失败 {payload.get('failed', 0)}，部分 {payload.get('partial', 0)}，跳过 {payload.get('skipped', 0)}",
            f"移入回收站：{human_size(payload.get('moved_to_recycle_bin_bytes'))}；可用空间变化：{human_size(payload.get('volume_freed'))}",
            "清空回收站后才会真正释放空间。",
        ]
    return [json.dumps(payload, ensure_ascii=False)]


def write_scan_json(scan: ScanResult, output_dir: str) -> str:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    scan.output_dir = str(out)
    path = out / "scan.json"
    temp = path.with_suffix(".json.tmp")
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(scan.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
    return str(path)
