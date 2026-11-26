"""HTML/JSON report rendering."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from disk_cleanup.model import (
    GROUP_LABELS,
    NATURE_LABELS,
    RECOMMENDATION_LABELS,
    RECOMMENDATION_SHORT,
    ROLE_LABELS,
    SCOPE_LABELS,
    DeleteResult,
    Entry,
    ScanResult,
)
from disk_cleanup.rules import asset_file
from disk_cleanup.winutil import (
    display_time,
    human_count,
    human_size,
    iso_now,
    normalize,
)

STATUS_LABELS = {
    "pending": "待处理",
    "deleted": "已删除",
    "moved_to_recycle_bin": "已移入回收站",
    "partial": "部分删除",
    "failed": "失败",
    "skipped_missing": "已不存在",
    "skipped_covered": "被父目录覆盖",
    "skipped_reparse": "链接已跳过",
    "dry_run": "仅预演",
}

STATUS_CLASS = {
    "deleted": "ok",
    "moved_to_recycle_bin": "ok",
    "partial": "warn",
    "failed": "bad",
    "skipped_missing": "muted",
    "skipped_covered": "muted",
    "skipped_reparse": "muted",
    "pending": "muted",
    "dry_run": "muted",
}


def _entry_sort_key(entry: Entry) -> Tuple[int, int, int, str]:
    return (
        0 if entry.is_root else (1 if entry.is_top_level else 2),
        0 if entry.role in ("data", "cleanup", "file") else 1,
        -(entry.size or 0),
        entry.path.lower(),
    )


def select_report_entries(
    entries: List[Entry], max_entries: int, include_paths: Iterable[str] = ()
) -> Tuple[List[Entry], int]:
    """Pick the entries embedded in the HTML, keeping the page small.

    The full list stays in ``scan.json``.  Mandatory entries are top-level
    directories, user-data folders, every known safe/caution item, and plan
    items passed through ``include_paths``; remaining slots go to the largest
    review/keep entries.
    """
    forced_keys = {normalize(path) for path in include_paths if path}
    base: List[Entry] = []
    forced: List[Entry] = []
    actionable: List[Entry] = []
    optional: List[Entry] = []
    seen = set()
    for entry in entries:
        key = normalize(entry.path)
        if key in seen:
            continue
        seen.add(key)
        if key in forced_keys:
            forced.append(entry)
        elif entry.is_root or entry.is_top_level or entry.role == "data":
            base.append(entry)
        elif entry.recommendation in ("suggest", "safe", "caution"):
            actionable.append(entry)
        else:
            optional.append(entry)
    base.sort(key=_entry_sort_key)
    forced.sort(key=_entry_sort_key)
    actionable.sort(key=lambda e: (-(e.size or 0), e.path.lower()))
    optional.sort(key=lambda e: (-(e.size or 0), e.path.lower()))
    remaining = max(0, max_entries - len(forced))
    selected = forced + (base + actionable + optional)[:remaining]
    selected.sort(key=_entry_sort_key)
    return selected, max(0, len(entries) - len(selected))


def _deepest_selectable(entries: List[Entry]) -> List[Entry]:
    """Drop selected parents that contain another selectable entry.

    This keeps the dashboard from counting ``project/`` and
    ``project/node_modules/`` as two separate wins.
    """
    candidates = [e for e in entries if e.selectable and e.size]
    keys = {normalize(e.path) for e in candidates}
    has_descendant = set()
    for entry in candidates:
        parent = os.path.dirname(normalize(entry.path))
        while parent:
            if parent in keys:
                has_descendant.add(parent)
            next_parent = os.path.dirname(parent)
            if next_parent == parent:
                break
            parent = next_parent
    return [e for e in candidates if normalize(e.path) not in has_descendant]


def summarize_entries(entries: Iterable[Entry]) -> Dict[str, Any]:
    all_entries = list(entries)
    counts = {key: 0 for key in RECOMMENDATION_LABELS}
    byte_counts = {key: 0 for key in RECOMMENDATION_LABELS}
    selectable = 0
    known_actionable = 0
    for entry in all_entries:
        rec = entry.recommendation
        counts[rec] = counts.get(rec, 0) + 1
        if entry.selectable:
            selectable += 1
            if entry.role in ("cleanup", "data", "file"):
                known_actionable += 1
    for entry in _deepest_selectable(all_entries):
        rec = entry.recommendation
        byte_counts[rec] = byte_counts.get(rec, 0) + (entry.size or 0)
    largest = sorted(
        _deepest_selectable(all_entries),
        key=lambda e: -(e.size or 0),
    )[:8]
    return {
        "counts": counts,
        "bytes": byte_counts,
        "selectable": selectable,
        "known_actionable": known_actionable,
        "suggest_bytes": byte_counts.get("suggest", 0),
        "safe_bytes": byte_counts.get("safe", 0),
        "caution_bytes": byte_counts.get("caution", 0),
        "review_bytes": byte_counts.get("review", 0),
        "suggest_count": counts.get("suggest", 0),
        "safe_count": counts.get("safe", 0),
        "caution_count": counts.get("caution", 0),
        "review_count": counts.get("review", 0),
        "keep_count": counts.get("keep", 0),
        "largest": [
            {
                "path": e.path,
                "title": e.title,
                "size_h": human_size(e.size),
                "recommendation": e.recommendation,
            }
            for e in largest
        ],
    }


def _entry_for_js(entry: Entry) -> Dict[str, Any]:
    data = entry.to_dict()
    data.update(
        {
            "size_h": human_size(entry.size),
            "files_h": human_count(entry.files),
            "mtime_display": display_time(entry.mtime),
            "recommendation_label": RECOMMENDATION_LABELS.get(
                entry.recommendation, entry.recommendation
            ),
            "recommendation_short": RECOMMENDATION_SHORT.get(
                entry.recommendation, entry.recommendation
            ),
            "role_label": ROLE_LABELS.get(entry.role, entry.role),
            "scope_label": SCOPE_LABELS.get(entry.scope, entry.scope),
            "group_label": GROUP_LABELS.get(entry.group, ""),
            "nature_label": NATURE_LABELS.get(entry.nature, ""),
            "is_actionable": entry.selectable
            and entry.recommendation in ("suggest", "safe", "caution", "review"),
        }
    )
    return data


def _volume_for_js(volume: Dict[str, Any]) -> Dict[str, Any]:
    total = volume.get("total")
    free = volume.get("free")
    used = volume.get("used")
    pct = None
    if isinstance(total, int) and total > 0 and isinstance(used, int):
        pct = round(used * 100.0 / total, 1)
    return {
        **volume,
        "total_h": human_size(total if isinstance(total, int) else None),
        "free_h": human_size(free if isinstance(free, int) else None),
        "used_h": human_size(used if isinstance(used, int) else None),
        "used_pct": pct,
    }


def _safe_json(data: Any) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # Avoid breaking out of the inline <script> element.
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _render(template_name: str, title: str, data: Dict[str, Any], output: Path) -> None:
    template_path = asset_file(template_name)
    with open(template_path, "r", encoding="utf-8") as handle:
        template = handle.read()
    html = (
        template.replace("__TITLE__", _html_escape(title))
        .replace("/*__WINDOWS_DISK_CLEANUP_DATA__*/", _safe_json(data))
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(html)


def _html_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _inspect_for_js(target: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "path": target.get("path", ""),
        "markers": list(target.get("markers") or []),
        "child_dirs": list(target.get("child_dirs") or []),
        "ext_histogram": list(target.get("ext_histogram") or []),
        "top_files": list(target.get("top_files") or []),
        "recent_30d_ratio": target.get("recent_30d_ratio", 0.0),
        "truncated": bool(target.get("truncated")),
        "sensitive": bool(target.get("sensitive")),
        "untrusted": bool(target.get("untrusted")),
        "snippets": list(target.get("snippets") or []),
        "skipped_reason": target.get("skipped_reason", ""),
    }


def _plan_tier(item: Dict[str, Any]) -> str:
    recommendation = str(item.get("rule_recommendation", ""))
    if item.get("action") != "delete":
        return ""
    if recommendation in ("suggest", "safe"):
        return "safe"
    if recommendation in ("caution", "review"):
        return recommendation
    return ""


def build_plan_payload(
    validation: Any,
    plan_file: str = "",
    scan_file: str = "",
    inspect_data: Optional[Dict[str, Any]] = None,
    plan_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Serialize a validated plan for the plan-report page.

    The active plan defaults to ``validation.recommended``; all plans stay in
    the page so the user can compare and switch without a CLI round trip.
    """
    if not validation.ok:
        reasons = "；".join(item["reason"] for item in validation.errors[:5])
        raise ValueError(f"方案校验未通过：{reasons}")
    active = validation.info(plan_id)
    plans: List[Dict[str, Any]] = []
    for info in validation.infos.values():
        items = []
        for item in info.items:
            data = dict(item)
            data["size_h"] = human_size(item.get("size"))
            data["tier"] = _plan_tier(item)
            data["is_delete"] = item.get("action") == "delete"
            items.append(data)
        summary = info.to_dict()
        summary.update(
            {
                "items": items,
                "estimated_h": human_size(info.estimated_bytes),
                "safe_bytes": info.tiers["safe"].bytes,
                "caution_bytes": info.tiers["caution"].bytes,
                "review_bytes": info.tiers["review"].bytes,
                "delete_paths": list(info.delete_paths),
                "excluded": [
                    {
                        **item,
                        "size_h": human_size(item.get("size")),
                    }
                    for item in info.excluded
                ],
            }
        )
        plans.append(summary)
    inspect_map: Dict[str, Any] = {}
    if isinstance(inspect_data, dict):
        for target in inspect_data.get("targets", []):
            if isinstance(target, dict) and target.get("path"):
                inspect_map[normalize(str(target["path"]))] = _inspect_for_js(target)
    return {
        "active_plan": active.id,
        "recommended": validation.recommended,
        "goal": validation.goal,
        "plan_file": plan_file,
        "scan_file": scan_file,
        "plans": plans,
        "warnings": list(validation.warnings),
        "inspect": inspect_map,
    }


def write_scan_outputs(
    scan: ScanResult, output_dir: str, max_entries: int = 1500
) -> Dict[str, str]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    scan.output_dir = str(out)
    scan_json = out / "scan.json"
    report_entries, omitted = select_report_entries(scan.entries, max_entries)
    scan.omitted_entries = omitted
    with open(scan_json, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(scan.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")

    summary = summarize_entries(scan.entries)
    report_html = out / "report.html"
    data = {
        "kind": "scan",
        "generated_at": iso_now(),
        "meta": {
            "scan_id": scan.scan_id,
            "root": scan.root,
            "root_display": scan.root_display,
            "started_at": scan.started_at,
            "finished_at": scan.finished_at,
            "duration_s": scan.duration_s,
            "volume": _volume_for_js(scan.volume),
            "environment": scan.environment,
            "stats": scan.stats.to_dict(),
            "notes": list(scan.notes)
            + ["摘要卡片按最深可清理项合计，避免父子目录重复计数；表格仍逐条列出。"],
            "errors": scan.errors[:50],
            "rules_version": scan.rules_version,
            "omitted_entries": omitted,
            "entry_count": len(scan.entries),
            "scan_file": str(scan_json),
            "report_file": str(report_html),
        },
        "summary": summary,
        "entries": [_entry_for_js(e) for e in report_entries],
    }
    _render("report.template.html", f"磁盘扫描报告 · {scan.root_display}", data, report_html)
    return {"scan_json": str(scan_json), "report_html": str(report_html)}


def write_plan_outputs(
    scan: ScanResult,
    plan_payload: Dict[str, Any],
    output_dir: str,
    max_entries: int = 1500,
) -> Dict[str, str]:
    """Write ``plan-report.html`` only; the scan stays immutable."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    plans = plan_payload.get("plans") or []
    active_id = str(plan_payload.get("active_plan") or "")
    active = next(
        (plan for plan in plans if str(plan.get("id", "")) == active_id),
        plans[0] if plans else {},
    )
    include_paths = [
        str(item.get("path", ""))
        for plan in plans
        for item in (plan.get("items") or [])
        if item.get("path")
    ]
    report_entries, omitted = select_report_entries(
        scan.entries, max_entries, include_paths=include_paths
    )
    inspect_map = plan_payload.get("inspect") or {}
    entries: List[Dict[str, Any]] = []
    for entry in report_entries:
        data = _entry_for_js(entry)
        fingerprint = inspect_map.get(normalize(entry.path))
        if fingerprint:
            data["inspect"] = fingerprint
        entries.append(data)

    report_html = out / "plan-report.html"
    data = {
        "kind": "plan",
        "generated_at": iso_now(),
        "meta": {
            "scan_id": scan.scan_id,
            "root": scan.root,
            "root_display": scan.root_display,
            "started_at": scan.started_at,
            "finished_at": scan.finished_at,
            "duration_s": scan.duration_s,
            "volume": _volume_for_js(scan.volume),
            "environment": scan.environment,
            "stats": scan.stats.to_dict(),
            "notes": list(scan.notes)
            + [
                "方案报告默认只勾选 safe 层；谨慎项和待定项需要用户明确加入。",
                "本页不执行删除；复制选择后仍需在会话中确认，再由 Agent 预演与执行。",
                "报告中的 Agent 证据与 inspect 摘要用于核对，不代表系统能验证语义真值。",
            ],
            "errors": scan.errors[:50],
            "rules_version": scan.rules_version,
            "omitted_entries": omitted,
            "entry_count": len(scan.entries),
            "scan_file": plan_payload.get("scan_file", ""),
            "report_file": str(report_html),
            "plan_file": plan_payload.get("plan_file", ""),
            "plan_id": active.get("id", ""),
            "plan_title": active.get("title", ""),
            "plan_summary": active.get("summary", ""),
            "plan_hash": active.get("plan_hash", ""),
            "goal": plan_payload.get("goal", {}),
            "plan_warnings": plan_payload.get("warnings", []),
        },
        "summary": summarize_entries(scan.entries),
        "entries": entries,
        "plan": {
            "active": active.get("id", ""),
            "recommended": plan_payload.get("recommended", ""),
            "plans": plans,
            "goal": plan_payload.get("goal", {}),
            "warnings": plan_payload.get("warnings", []),
            "plan_file": plan_payload.get("plan_file", ""),
        },
    }
    _render("report.template.html", f"磁盘清理方案 · {scan.root_display}", data, report_html)
    return {"plan_html": str(report_html)}


def write_cleanup_outputs(
    result: DeleteResult,
    output_dir: str,
    scan_display: str,
    rules_version: str = "",
) -> Dict[str, str]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    cleanup_json = out / "cleanup.json"
    with open(cleanup_json, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(result.to_dict(), handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    data = result.to_dict()
    data["generated_at"] = iso_now()
    data["root_display"] = scan_display
    data["rules_version"] = rules_version
    data["volume_before"] = _volume_for_js(result.volume_before)
    data["volume_after"] = _volume_for_js(result.volume_after)
    for item in data["items"]:
        item["size_h"] = human_size(item.get("size"))
        item["freed_h"] = human_size(item.get("freed"))
        item["status_label"] = STATUS_LABELS.get(item.get("status", ""), item.get("status", ""))
        item["status_class"] = STATUS_CLASS.get(item.get("status", ""), "muted")
        item["recommendation_label"] = RECOMMENDATION_LABELS.get(
            item.get("recommendation", ""), item.get("recommendation", "")
        )
    data["summary"]["moved_bytes_h"] = human_size(data["summary"].get("moved_bytes"))
    data["summary"]["volume_freed_h"] = human_size(data["summary"].get("volume_freed"))
    cleanup_html = out / "cleanup-report.html"
    _render(
        "cleanup.template.html",
        f"清理报告 · {scan_display}",
        data,
        cleanup_html,
    )
    return {"cleanup_json": str(cleanup_json), "cleanup_html": str(cleanup_html)}
