"""Validate an Agent-authored cleanup plan.

The plan is a proposal, not authorization.  This module checks its shape and
paths, binds it to the immutable scan and computes a stable hash.  A schema-3
selection plus an explicit confirmation are still required before deletion.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from disk_cleanup.safety import protected_reason, sensitive_reason
from disk_cleanup.selection import (
    OPT_INS,
    Selection,
    SelectionError,
    ValidationResult,
    entry_map,
    validate_selection,
)
from disk_cleanup.winutil import display_path, is_subpath, normalize

PLAN_SCHEMA = 1
MAX_PLANS = 3
MAX_DELETE_ITEMS = 30
MAX_ITEMS = 60
MAX_EXCLUDED = 50
MAX_PLAN_BYTES = 1024 * 1024

GOAL_RISKS = ("conservative", "balanced", "aggressive")
ACTIONS = ("delete", "keep", "manual")
CONFIDENCES = ("high", "medium", "low")
RECOMMENDATIONS = ("suggest", "safe", "caution", "keep", "review")
TIER_KEYS = ("safe", "caution", "review")
PLAN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_URL_RE = re.compile(r"https?://", re.IGNORECASE)

_SOURCE_MARKERS = {
    ".git",
    "package.json",
    "pyproject.toml",
    "cargo.toml",
    "go.mod",
    "readme.md",
    "readme",
    "*.sln",
}
_CACHE_BUILD_BASENAMES = {
    ".cache",
    ".coverage",
    ".gradle",
    ".m2",
    ".mypy_cache",
    ".next",
    ".nox",
    ".nuxt",
    ".parcel-cache",
    ".pytest_cache",
    ".ruff_cache",
    ".svelte-kit",
    ".tox",
    ".turbo",
    ".venv",
    "__pycache__",
    "bin",
    "bower_components",
    "build",
    "cache",
    "caches",
    "cargo",
    "coverage",
    "dist",
    "env",
    "go-build",
    "gocache",
    "gomodcache",
    "htmlcov",
    "node_modules",
    "npm-cache",
    "obj",
    "out",
    "pip",
    "pip-cache",
    "target",
    "uv",
    "vendor",
    "venv",
}


class PlanError(SelectionError):
    """Invalid or unusable plan (exit code 2)."""


@dataclass
class PlanTier:
    count: int = 0
    bytes: int = 0
    paths: List[str] = field(default_factory=list)

    def add(self, path: str, size: Optional[int]) -> None:
        self.count += 1
        self.bytes += int(size or 0)
        self.paths.append(path)

    def to_dict(self) -> Dict[str, Any]:
        return {"count": self.count, "bytes": self.bytes, "paths": list(self.paths)}


@dataclass
class PlanInfo:
    id: str
    title: str
    summary: str
    estimated_bytes: int
    declared_bytes: Optional[int]
    needs_admin: List[str]
    needs_close: List[str]
    items: List[Dict[str, Any]]
    excluded: List[Dict[str, Any]]
    notes: List[str]
    tiers: Dict[str, PlanTier]
    covered: List[Dict[str, str]]
    missing: List[Dict[str, str]]
    plan_hash: str
    plan_object: Dict[str, Any]

    @property
    def delete_paths(self) -> List[str]:
        return [
            str(item["path"])
            for item in self.items
            if item.get("action") == "delete" and item.get("path")
        ]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "estimated_bytes": self.estimated_bytes,
            "declared_bytes": self.declared_bytes,
            "needs_admin": list(self.needs_admin),
            "needs_close": list(self.needs_close),
            "notes": list(self.notes),
            "tiers": {key: self.tiers[key].to_dict() for key in TIER_KEYS},
            "covered": list(self.covered),
            "missing": list(self.missing),
            "plan_hash": self.plan_hash,
            "delete_count": len(self.delete_paths),
            "item_count": len(self.items),
            "excluded_count": len(self.excluded),
            "excluded": list(self.excluded),
        }


@dataclass
class PlanValidation:
    scan_id: str
    goal: Dict[str, Any]
    recommended: str
    plan: Dict[str, Any]
    infos: Dict[str, PlanInfo] = field(default_factory=dict)
    errors: List[Dict[str, str]] = field(default_factory=list)
    warnings: List[Dict[str, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.infos)

    def info(self, plan_id: Optional[str] = None) -> PlanInfo:
        pid = plan_id or self.recommended
        info = self.infos.get(pid)
        if info is None:
            raise PlanError(f"方案不存在：{pid or '(空)'}")
        return info

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "scan_id": self.scan_id,
            "goal": self.goal,
            "recommended": self.recommended,
            "plans": [info.to_dict() for info in self.infos.values()],
            "errors": self.errors,
            "warnings": self.warnings,
        }


def _error(
    errors: List[Dict[str, str]],
    reason: str,
    *,
    plan_id: str = "",
    path: str = "",
    field_name: str = "",
) -> None:
    errors.append(
        {"plan_id": plan_id, "path": path, "field": field_name, "reason": reason}
    )


def _warning(
    warnings: List[Dict[str, str]],
    reason: str,
    *,
    plan_id: str = "",
    path: str = "",
    field_name: str = "",
) -> None:
    warnings.append(
        {"plan_id": plan_id, "path": path, "field": field_name, "reason": reason}
    )


def _dedupe(items: Iterable[Dict[str, str]]) -> List[Dict[str, str]]:
    seen = set()
    result: List[Dict[str, str]] = []
    for item in items:
        key = (
            item.get("plan_id", ""),
            item.get("path", "").lower(),
            item.get("field", ""),
            item.get("reason", ""),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _text(
    value: Any,
    *,
    field_name: str,
    max_len: int,
    required: bool,
    errors: List[Dict[str, str]],
    plan_id: str = "",
    path: str = "",
) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        _error(
            errors,
            f"{field_name} 必须是字符串",
            plan_id=plan_id,
            path=path,
            field_name=field_name,
        )
        return ""
    cleaned = value.strip()
    if required and not cleaned:
        _error(
            errors,
            f"{field_name} 不能为空",
            plan_id=plan_id,
            path=path,
            field_name=field_name,
        )
    if len(cleaned) > max_len:
        _error(
            errors,
            f"{field_name} 超过 {max_len} 字符",
            plan_id=plan_id,
            path=path,
            field_name=field_name,
        )
        cleaned = cleaned[:max_len]
    if _URL_RE.search(cleaned):
        _error(
            errors,
            f"{field_name} 不得包含 http:// 或 https:// 链接",
            plan_id=plan_id,
            path=path,
            field_name=field_name,
        )
    if _CONTROL_RE.search(cleaned):
        _error(
            errors,
            f"{field_name} 含控制字符",
            plan_id=plan_id,
            path=path,
            field_name=field_name,
        )
    return cleaned


def _string_list(
    value: Any,
    *,
    field_name: str,
    max_items: int,
    max_len: int,
    errors: List[Dict[str, str]],
    plan_id: str = "",
    path: str = "",
    required_items: bool = False,
) -> List[str]:
    if value is None:
        value = []
    if not isinstance(value, list):
        _error(
            errors,
            f"{field_name} 必须是数组",
            plan_id=plan_id,
            path=path,
            field_name=field_name,
        )
        return []
    if len(value) > max_items:
        _error(
            errors,
            f"{field_name} 最多 {max_items} 条",
            plan_id=plan_id,
            path=path,
            field_name=field_name,
        )
        value = value[:max_items]
    result: List[str] = []
    for raw in value:
        text = _text(
            raw,
            field_name=field_name,
            max_len=max_len,
            required=required_items,
            errors=errors,
            plan_id=plan_id,
            path=path,
        )
        if text:
            result.append(text)
    return result


def load_plan(path: str) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise PlanError(f"方案文件不存在：{path}")
    try:
        if p.stat().st_size > MAX_PLAN_BYTES:
            raise PlanError(f"方案文件过大（上限 {MAX_PLAN_BYTES} 字节）：{path}")
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except PlanError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PlanError(f"读取方案文件失败：{exc}") from exc
    if not isinstance(data, dict):
        raise PlanError("plan.json 格式非法：顶层不是对象。")
    try:
        schema = int(data.get("schema", 0) or 0)
    except (TypeError, ValueError):
        schema = 0
    if schema != PLAN_SCHEMA:
        raise PlanError(
            f"不支持的 plan schema：{data.get('schema')!r}（当前支持 {PLAN_SCHEMA}）。"
        )
    return data


def compute_plan_hash(scan_id: str, plan_id: str, plan_object: Dict[str, Any]) -> str:
    payload = {
        "scan_id": scan_id,
        "plan_id": plan_id,
        "plan_object": plan_object,
    }
    text = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_path(
    raw: Any,
    entries: Dict[str, Dict[str, Any]],
    *,
    plan_id: str,
    field_name: str,
    errors: List[Dict[str, str]],
) -> Tuple[str, Optional[Dict[str, Any]]]:
    if not isinstance(raw, str) or not raw.strip():
        _error(
            errors,
            f"{field_name} 必须是非空路径字符串",
            plan_id=plan_id,
            field_name=field_name,
        )
        return "", None
    candidate = raw.strip().strip('"')
    if not os.path.isabs(candidate):
        _error(
            errors,
            f"方案路径不是绝对路径：{candidate}",
            plan_id=plan_id,
            path=candidate,
            field_name=field_name,
        )
        return candidate, None
    entry = entries.get(normalize(candidate))
    if entry is None:
        _error(
            errors,
            "方案路径不在本次扫描结果中（写错、扫描过期或已被移动）",
            plan_id=plan_id,
            path=display_path(os.path.abspath(candidate)),
            field_name=field_name,
        )
        return display_path(os.path.abspath(candidate)), None
    return str(entry.get("path", "")), entry


def _inspect_targets(
    inspect_data: Optional[Dict[str, Any]],
    scan_id: str,
    errors: List[Dict[str, str]],
) -> Dict[str, Dict[str, Any]]:
    if inspect_data is None:
        return {}
    if not isinstance(inspect_data, dict):
        _error(errors, "inspect 数据格式非法：顶层不是对象", field_name="inspect")
        return {}
    try:
        schema = int(inspect_data.get("schema", 0) or 0)
    except (TypeError, ValueError):
        schema = 0
    if schema != 1:
        _error(errors, "inspect snapshot schema 不是 1", field_name="inspect")
    if str(inspect_data.get("scan_id", "")) != scan_id:
        _error(errors, "inspect 与本次扫描不匹配（scan_id 不一致）", field_name="inspect")
    targets = inspect_data.get("targets")
    if not isinstance(targets, list):
        _error(errors, "inspect 数据缺少 targets 数组", field_name="inspect")
        return {}
    result: Dict[str, Dict[str, Any]] = {}
    for target in targets:
        if isinstance(target, dict) and target.get("path"):
            result[normalize(str(target["path"]))] = target
    return result


def _check_inspect_item(
    item_path: str,
    fingerprints: Dict[str, Dict[str, Any]],
    *,
    plan_id: str,
    errors: List[Dict[str, str]],
    warnings: List[Dict[str, str]],
) -> None:
    if not fingerprints:
        return
    base = os.path.basename(normalize(item_path).rstrip("\\"))
    for fingerprint in fingerprints.values():
        fp_path = str(fingerprint.get("path", ""))
        if not fp_path or not is_subpath(fp_path, item_path):
            continue
        markers = {
            str(marker).strip().lower()
            for marker in (fingerprint.get("markers") or [])
            if str(marker).strip()
        }
        child_dirs = {
            str(child).strip().lower()
            for child in (fingerprint.get("child_dirs") or [])
            if str(child).strip()
        }
        if ".git" in markers or ".git" in child_dirs:
            _error(
                errors,
                "inspect 发现 .git 工作树；源码/版本库不能进入清理方案",
                plan_id=plan_id,
                path=item_path,
                field_name="inspect",
            )
        if fingerprint.get("sensitive"):
            _error(
                errors,
                "inspect 将该项标记为敏感目录（凭据/个人数据）",
                plan_id=plan_id,
                path=item_path,
                field_name="inspect",
            )
        other_markers = (markers | child_dirs) & _SOURCE_MARKERS
        other_markers.discard(".git")
        if other_markers and base not in _CACHE_BUILD_BASENAMES:
            _warning(
                warnings,
                "inspect 发现源码标记（"
                + "、".join(sorted(other_markers))
                + "），请确认不是项目工作树",
                plan_id=plan_id,
                path=item_path,
                field_name="inspect",
            )
        if fingerprint.get("truncated"):
            _warning(
                warnings,
                "inspect 指纹不完整（truncated），请人工确认",
                plan_id=plan_id,
                path=item_path,
                field_name="inspect",
            )


def _empty_validation(
    scan_id: str,
    errors: List[Dict[str, str]],
    warnings: List[Dict[str, str]],
    *,
    goal: Optional[Dict[str, Any]] = None,
    recommended: str = "",
) -> PlanValidation:
    return PlanValidation(
        scan_id=scan_id,
        goal=goal or {"target_bytes": 0, "risk": "balanced"},
        recommended=recommended,
        plan={},
        infos={},
        errors=_dedupe(errors),
        warnings=_dedupe(warnings),
    )


def validate_plan(
    scan: Dict[str, Any],
    plan_data: Dict[str, Any],
    inspect_data: Optional[Dict[str, Any]] = None,
) -> PlanValidation:
    if not isinstance(scan, dict) or not scan.get("scan_id"):
        raise PlanError("scan.json 缺少 scan_id。")
    if not isinstance(plan_data, dict):
        raise PlanError("plan.json 顶层必须是对象。")
    scan_id = str(scan.get("scan_id"))
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []

    try:
        schema = int(plan_data.get("schema", 0) or 0)
    except (TypeError, ValueError):
        schema = 0
    if schema != PLAN_SCHEMA:
        _error(errors, f"plan schema 必须是 {PLAN_SCHEMA}", field_name="schema")
        return _empty_validation(scan_id, errors, warnings)
    if str(plan_data.get("scan_id", "")) != scan_id:
        _error(errors, "plan 与 scan 不匹配（scan_id 不一致）", field_name="scan_id")
        return _empty_validation(scan_id, errors, warnings)

    raw_goal = plan_data.get("goal")
    if raw_goal is None:
        goal = {"target_bytes": 0, "risk": "balanced"}
        _warning(warnings, "方案未声明 goal，按无目标/balanced 处理", field_name="goal")
    elif not isinstance(raw_goal, dict):
        _error(errors, "goal 必须是对象", field_name="goal")
        goal = {"target_bytes": 0, "risk": "balanced"}
    else:
        target = raw_goal.get("target_bytes", 0)
        if isinstance(target, bool) or not isinstance(target, int) or target < 0:
            _error(errors, "goal.target_bytes 必须是非负整数", field_name="goal")
            target = 0
        risk = str(raw_goal.get("risk", "balanced")).strip().lower()
        if risk not in GOAL_RISKS:
            _error(
                errors,
                "goal.risk 只允许 " + " / ".join(GOAL_RISKS),
                field_name="goal",
            )
            risk = "balanced"
        goal = {"target_bytes": target, "risk": risk}

    raw_plans = plan_data.get("plans")
    if not isinstance(raw_plans, list) or not raw_plans:
        _error(errors, "plans 必须包含 1..3 个方案", field_name="plans")
        return _empty_validation(scan_id, errors, warnings, goal=goal)
    if len(raw_plans) > MAX_PLANS:
        _error(errors, f"plans 最多 {MAX_PLANS} 个", field_name="plans")
        raw_plans = raw_plans[:MAX_PLANS]

    entries = entry_map(scan)
    fingerprints = _inspect_targets(inspect_data, scan_id, errors)
    infos: Dict[str, PlanInfo] = {}
    canonical_plans: List[Dict[str, Any]] = []
    seen_ids = set()

    for plan_index, raw_plan in enumerate(raw_plans):
        if not isinstance(raw_plan, dict):
            _error(
                errors,
                f"第 {plan_index + 1} 个方案不是对象",
                field_name="plans",
            )
            continue
        pid = str(raw_plan.get("id", "")).strip()
        if not pid or not PLAN_ID_RE.fullmatch(pid):
            _error(
                errors,
                "方案 id 必须为 1..40 位字母/数字/._-，且以字母或数字开头",
                plan_id=pid,
                field_name="id",
            )
            continue
        if pid in seen_ids:
            _error(errors, f"方案 id 重复：{pid}", plan_id=pid, field_name="id")
            continue
        seen_ids.add(pid)

        title = _text(
            raw_plan.get("title"),
            field_name="title",
            max_len=80,
            required=True,
            errors=errors,
            plan_id=pid,
        )
        summary = _text(
            raw_plan.get("summary"),
            field_name="summary",
            max_len=400,
            required=True,
            errors=errors,
            plan_id=pid,
        )
        needs_admin = _string_list(
            raw_plan.get("needs_admin"),
            field_name="needs_admin",
            max_items=30,
            max_len=200,
            errors=errors,
            plan_id=pid,
        )
        needs_close = _string_list(
            raw_plan.get("needs_close"),
            field_name="needs_close",
            max_items=30,
            max_len=80,
            errors=errors,
            plan_id=pid,
        )
        notes = _string_list(
            raw_plan.get("notes"),
            field_name="notes",
            max_items=10,
            max_len=240,
            errors=errors,
            plan_id=pid,
        )

        declared: Optional[int] = None
        raw_declared = raw_plan.get("estimated_bytes")
        if raw_declared is not None:
            if (
                isinstance(raw_declared, bool)
                or not isinstance(raw_declared, int)
                or raw_declared < 0
            ):
                _error(
                    errors,
                    "estimated_bytes 必须是非负整数",
                    plan_id=pid,
                    field_name="estimated_bytes",
                )
            else:
                declared = raw_declared

        raw_items = raw_plan.get("items")
        if not isinstance(raw_items, list):
            _error(errors, "items 必须是数组", plan_id=pid, field_name="items")
            raw_items = []
        if len(raw_items) > MAX_ITEMS:
            _error(
                errors,
                f"每个方案 items 最多 {MAX_ITEMS} 条",
                plan_id=pid,
                field_name="items",
            )
            raw_items = raw_items[:MAX_ITEMS]
        delete_count = 0
        canonical_items: List[Dict[str, Any]] = []
        seen_paths = set()
        for item_index, raw_item in enumerate(raw_items):
            if not isinstance(raw_item, dict):
                _error(
                    errors,
                    f"第 {item_index + 1} 个 item 不是对象",
                    plan_id=pid,
                    field_name="items",
                )
                continue
            path, entry = _canonical_path(
                raw_item.get("path"),
                entries,
                plan_id=pid,
                field_name="path",
                errors=errors,
            )
            if not path:
                continue
            key = normalize(path)
            if key in seen_paths:
                _error(
                    errors,
                    "同一方案中路径重复",
                    plan_id=pid,
                    path=path,
                    field_name="path",
                )
                continue
            seen_paths.add(key)

            action = str(raw_item.get("action", "")).strip().lower()
            if action not in ACTIONS:
                _error(
                    errors,
                    "action 只允许 delete / keep / manual",
                    plan_id=pid,
                    path=path,
                    field_name="action",
                )
                action = "keep"
            confidence = str(raw_item.get("confidence", "medium")).strip().lower()
            if confidence not in CONFIDENCES:
                _error(
                    errors,
                    "confidence 只允许 high / medium / low",
                    plan_id=pid,
                    path=path,
                    field_name="confidence",
                )
                confidence = "medium"

            rule_recommendation = str(
                raw_item.get("rule_recommendation", "")
            ).strip().lower()
            entry_recommendation = (
                str(entry.get("recommendation", "review")).strip().lower()
                if entry
                else ""
            )
            if rule_recommendation not in RECOMMENDATIONS:
                _error(
                    errors,
                    "rule_recommendation 必须是扫描建议档之一",
                    plan_id=pid,
                    path=path,
                    field_name="rule_recommendation",
                )
            elif rule_recommendation != entry_recommendation:
                _error(
                    errors,
                    "rule_recommendation 必须等于扫描建议"
                    f"（{entry_recommendation or '未知'}）；Agent 只能降级，不能升级",
                    plan_id=pid,
                    path=path,
                    field_name="rule_recommendation",
                )

            evidence = _string_list(
                raw_item.get("evidence"),
                field_name="evidence",
                max_items=10,
                max_len=240,
                errors=errors,
                plan_id=pid,
                path=path,
                required_items=action == "delete",
            )
            reason = _text(
                raw_item.get("reason"),
                field_name="reason",
                max_len=400,
                required=action == "delete",
                errors=errors,
                plan_id=pid,
                path=path,
            )
            recovery = _text(
                raw_item.get("recovery"),
                field_name="recovery",
                max_len=400,
                required=False,
                errors=errors,
                plan_id=pid,
                path=path,
            )
            rebuild_cost = _text(
                raw_item.get("rebuild_cost"),
                field_name="rebuild_cost",
                max_len=80,
                required=False,
                errors=errors,
                plan_id=pid,
                path=path,
            )
            mode = str(raw_item.get("mode", "recycle")).strip().lower()
            if mode not in ("recycle", "permanent"):
                _error(
                    errors,
                    "mode 只允许 recycle / permanent",
                    plan_id=pid,
                    path=path,
                    field_name="mode",
                )
                mode = "recycle"
            needs_review = bool(raw_item.get("needs_user_review", False))

            if action == "delete":
                delete_count += 1
                if not evidence:
                    _error(
                        errors,
                        "删除项至少需要 1 条 evidence",
                        plan_id=pid,
                        path=path,
                        field_name="evidence",
                    )
                if rule_recommendation == "review" and not needs_review:
                    _error(
                        errors,
                        "review 项删除必须设置 needs_user_review=true",
                        plan_id=pid,
                        path=path,
                        field_name="needs_user_review",
                    )
                if entry is None:
                    pass
                else:
                    if str(entry.get("recommendation")) == "keep":
                        _error(
                            errors,
                            "扫描建议保留的路径不能进入删除项",
                            plan_id=pid,
                            path=path,
                            field_name="action",
                        )
                    if not entry.get("selectable", False):
                        _error(
                            errors,
                            "扫描标记为不可选择的路径不能进入删除项",
                            plan_id=pid,
                            path=path,
                            field_name="action",
                        )
                    if entry.get("reparse"):
                        _error(
                            errors,
                            "符号链接/目录联接不能进入删除项",
                            plan_id=pid,
                            path=path,
                            field_name="action",
                        )
                    protected = protected_reason(path)
                    if protected:
                        _error(
                            errors,
                            f"系统保护路径不能进入删除项：{protected}",
                            plan_id=pid,
                            path=path,
                            field_name="action",
                        )
                sensitive = sensitive_reason(path)
                if sensitive:
                    _error(
                        errors,
                        f"敏感路径不能进入删除项：{sensitive}",
                        plan_id=pid,
                        path=path,
                        field_name="action",
                    )
                _check_inspect_item(
                    path,
                    fingerprints,
                    plan_id=pid,
                    errors=errors,
                    warnings=warnings,
                )

            canonical_items.append(
                {
                    "path": path,
                    "action": action,
                    "confidence": confidence,
                    "rule_recommendation": rule_recommendation,
                    "evidence": evidence,
                    "reason": reason,
                    "recovery": recovery,
                    "rebuild_cost": rebuild_cost,
                    "mode": mode,
                    "needs_user_review": needs_review,
                    "size": entry.get("size") if entry else None,
                }
            )

        if delete_count > MAX_DELETE_ITEMS:
            _error(
                errors,
                f"每个方案 delete 项最多 {MAX_DELETE_ITEMS} 条",
                plan_id=pid,
                field_name="items",
            )

        raw_excluded = raw_plan.get("excluded")
        if raw_excluded is None:
            raw_excluded = []
        if not isinstance(raw_excluded, list):
            _error(errors, "excluded 必须是数组", plan_id=pid, field_name="excluded")
            raw_excluded = []
        if len(raw_excluded) > MAX_EXCLUDED:
            _error(
                errors,
                f"每个方案 excluded 最多 {MAX_EXCLUDED} 条",
                plan_id=pid,
                field_name="excluded",
            )
            raw_excluded = raw_excluded[:MAX_EXCLUDED]
        canonical_excluded: List[Dict[str, Any]] = []
        excluded_keys = set()
        delete_keys = {
            normalize(str(item["path"]))
            for item in canonical_items
            if item.get("action") == "delete"
        }
        for raw_ex in raw_excluded:
            if not isinstance(raw_ex, dict):
                _error(
                    errors,
                    "excluded 条目必须是对象",
                    plan_id=pid,
                    field_name="excluded",
                )
                continue
            path, entry = _canonical_path(
                raw_ex.get("path"),
                entries,
                plan_id=pid,
                field_name="excluded.path",
                errors=errors,
            )
            if not path:
                continue
            key = normalize(path)
            if key in excluded_keys:
                _error(
                    errors,
                    "excluded 中路径重复",
                    plan_id=pid,
                    path=path,
                    field_name="excluded",
                )
                continue
            excluded_keys.add(key)
            if key in delete_keys:
                _error(
                    errors,
                    "同一路径不能同时出现在 delete 与 excluded",
                    plan_id=pid,
                    path=path,
                    field_name="excluded",
                )
            reason = _text(
                raw_ex.get("reason"),
                field_name="excluded.reason",
                max_len=400,
                required=True,
                errors=errors,
                plan_id=pid,
                path=path,
            )
            canonical_excluded.append(
                {
                    "path": path,
                    "reason": reason,
                    "size": entry.get("size") if entry else None,
                }
            )

        delete_paths = [
            str(item["path"])
            for item in canonical_items
            if item.get("action") == "delete" and item.get("path")
        ]
        probe: Optional[ValidationResult] = None
        if delete_paths:
            probe_selection = Selection(
                scan_id=scan_id,
                paths=delete_paths,
                mode="recycle",
                confirmed=False,
                schema=1,
            )
            try:
                probe = validate_selection(scan, probe_selection)
            except SelectionError as exc:
                _error(
                    errors,
                    f"方案路径校验失败：{exc}",
                    plan_id=pid,
                    field_name="paths",
                )
            else:
                for invalid in probe.invalid:
                    _error(
                        errors,
                        invalid.get("reason", "路径无效"),
                        plan_id=pid,
                        path=invalid.get("path", ""),
                        field_name="paths",
                    )
                for covered in probe.covered:
                    _warning(
                        warnings,
                        f"父子重叠：{covered.get('path', '')} 已被 "
                        f"{covered.get('covered_by', '')} 覆盖",
                        plan_id=pid,
                        path=covered.get("path", ""),
                        field_name="paths",
                    )
                for missing in probe.missing:
                    _warning(
                        warnings,
                        "路径当前已不存在，执行时会跳过",
                        plan_id=pid,
                        path=missing.get("path", ""),
                        field_name="paths",
                    )

        covered_keys = {
            normalize(str(item.get("path", "")))
            for item in (probe.covered if probe else [])
        }
        missing_keys = {
            normalize(str(item.get("path", "")))
            for item in (probe.missing if probe else [])
        }
        tiers = {key: PlanTier() for key in TIER_KEYS}
        for item in canonical_items:
            if item.get("action") != "delete":
                continue
            key = normalize(str(item["path"]))
            if key in covered_keys or key in missing_keys:
                continue
            recommendation = str(item.get("rule_recommendation", ""))
            if recommendation in ("suggest", "safe"):
                tiers["safe"].add(str(item["path"]), item.get("size"))
            elif recommendation == "caution":
                tiers["caution"].add(str(item["path"]), item.get("size"))
            elif recommendation == "review":
                tiers["review"].add(str(item["path"]), item.get("size"))
        estimated_bytes = sum(tier.bytes for tier in tiers.values())
        if declared is None:
            _warning(
                warnings,
                "方案未声明 estimated_bytes，已按扫描大小计算",
                plan_id=pid,
                field_name="estimated_bytes",
            )
        elif declared != estimated_bytes:
            tolerance = max(1, int(estimated_bytes * 0.10))
            if abs(declared - estimated_bytes) > tolerance:
                _warning(
                    warnings,
                    "声明的 estimated_bytes 与扫描大小偏差超过 10%，"
                    "以扫描大小为准",
                    plan_id=pid,
                    field_name="estimated_bytes",
                )

        plan_object = {
            "id": pid,
            "title": title,
            "summary": summary,
            "estimated_bytes": estimated_bytes,
            "needs_admin": needs_admin,
            "needs_close": needs_close,
            "items": canonical_items,
            "excluded": canonical_excluded,
            "notes": notes,
        }
        plan_hash = compute_plan_hash(scan_id, pid, plan_object)
        infos[pid] = PlanInfo(
            id=pid,
            title=title,
            summary=summary,
            estimated_bytes=estimated_bytes,
            declared_bytes=declared,
            needs_admin=needs_admin,
            needs_close=needs_close,
            items=canonical_items,
            excluded=canonical_excluded,
            notes=notes,
            tiers=tiers,
            covered=list(probe.covered if probe else []),
            missing=list(probe.missing if probe else []),
            plan_hash=plan_hash,
            plan_object=plan_object,
        )
        canonical_plans.append(plan_object)

    recommended = str(plan_data.get("recommended", "")).strip()
    if not recommended:
        _error(errors, "recommended 不能为空", field_name="recommended")
    elif recommended not in infos:
        _error(
            errors,
            f"recommended 指向不存在的方案：{recommended}",
            field_name="recommended",
        )

    canonical = {
        "schema": PLAN_SCHEMA,
        "scan_id": scan_id,
        "goal": goal,
        "recommended": recommended,
        "plans": canonical_plans,
    }
    return PlanValidation(
        scan_id=scan_id,
        goal=goal,
        recommended=recommended,
        plan=canonical,
        infos=infos,
        errors=_dedupe(errors),
        warnings=_dedupe(warnings),
    )


def canonicalize_plan(
    scan: Dict[str, Any], plan_data: Dict[str, Any]
) -> Dict[str, Any]:
    validation = validate_plan(scan, plan_data)
    if not validation.ok:
        reasons = "；".join(item["reason"] for item in validation.errors[:5])
        raise PlanError(f"方案校验未通过：{reasons}")
    return validation.plan


def select_plan(
    plan_data: Any, plan_id: Optional[str] = None
) -> Dict[str, Any]:
    if isinstance(plan_data, PlanValidation):
        validation = plan_data
        return validation.info(plan_id).plan_object
    if not isinstance(plan_data, dict):
        raise PlanError("plan 必须是对象。")
    pid = str(plan_id or plan_data.get("recommended", "")).strip()
    plans = plan_data.get("plans")
    if not isinstance(plans, list):
        raise PlanError("plan 缺少 plans 数组。")
    for item in plans:
        if isinstance(item, dict) and str(item.get("id", "")) == pid:
            return item
    raise PlanError(f"方案不存在：{pid or '(空)'}")


def plan_summary(
    validation: PlanValidation, plan_id: Optional[str] = None
) -> Dict[str, Any]:
    info = validation.info(plan_id)
    data = info.to_dict()
    data.update(
        {
            "scan_id": validation.scan_id,
            "recommended": validation.recommended,
            "goal": validation.goal,
            "warnings": list(validation.warnings),
        }
    )
    return data


def build_selection_payload(
    scan: Dict[str, Any],
    validation: PlanValidation,
    plan_id: Optional[str] = None,
    *,
    include_caution: bool = False,
    include_review: bool = False,
    scan_file: str = "",
    plan_file: str = "",
    mode: str = "recycle",
) -> Dict[str, Any]:
    if not validation.ok:
        reasons = "；".join(item["reason"] for item in validation.errors[:5])
        raise PlanError(f"方案校验未通过：{reasons}")
    info = validation.info(plan_id)
    if mode not in ("recycle", "permanent"):
        raise PlanError(f"删除方式非法：{mode}")

    selected_tiers: List[str] = ["safe"]
    if include_caution:
        selected_tiers.append("caution")
    if include_review:
        selected_tiers.append("review")

    paths: List[str] = []
    opt_ins: List[str] = []
    for tier in selected_tiers:
        tier_paths = info.tiers[tier].paths
        if not tier_paths:
            continue
        if tier != "safe":
            opt_ins.append(tier)
        for path in tier_paths:
            if path not in paths:
                paths.append(path)

    modes_by_path = {
        normalize(str(item.get("path", ""))): str(item.get("mode", "recycle"))
        for item in info.items
        if item.get("action") == "delete"
    }
    per_path_modes: Dict[str, str] = {}
    for path in paths:
        item_mode = modes_by_path.get(normalize(path), "recycle")
        if item_mode != mode:
            per_path_modes[path] = item_mode

    return {
        "skill": "windows-disk-cleanup",
        "schema": 3,
        "scan_id": str(scan.get("scan_id", "")),
        "scan_file": scan_file,
        "root": str(scan.get("root", "")),
        "mode": mode,
        "modes": per_path_modes,
        "plan_id": info.id,
        "plan_file": plan_file,
        "plan_hash": info.plan_hash,
        "opt_ins": [item for item in OPT_INS if item in opt_ins],
        "confirmed": False,
        "paths": paths,
    }


def authorize_plan_selection(
    scan: Dict[str, Any],
    selection: Selection,
    validation: PlanValidation,
    delete_validation: ValidationResult,
) -> Dict[str, Any]:
    if selection.schema != 3:
        raise PlanError("该选择不是 schema 3 方案选择。")
    if not validation.ok:
        reasons = "；".join(item["reason"] for item in validation.errors[:5])
        raise PlanError(f"方案校验未通过：{reasons}")
    if str(selection.scan_id) != str(scan.get("scan_id")):
        raise PlanError("选择与扫描结果不匹配（scan_id 不一致）。")
    info = validation.infos.get(selection.plan_id)
    if info is None:
        raise PlanError(f"选择引用的方案不存在：{selection.plan_id or '(空)'}")
    if selection.plan_hash.lower() != info.plan_hash.lower():
        raise PlanError(
            "plan_hash 与当前 plan.json 不匹配；方案在批准后被修改，拒绝执行。"
        )
    if delete_validation.invalid:
        raise PlanError("选择包含无效路径，拒绝执行。")
    plan_keys = {normalize(path) for path in info.delete_paths}
    outside = [path for path in selection.paths if normalize(path) not in plan_keys]
    if outside:
        raise PlanError(
            "选择包含方案外路径，拒绝按方案授权执行："
            + "；".join(outside[:5])
        )
    if delete_validation.caution and "caution" not in selection.opt_ins:
        raise PlanError("选择包含谨慎清理项，但 opt_ins 未声明 caution。")
    if delete_validation.review and "review" not in selection.opt_ins:
        raise PlanError("选择包含待定项，但 opt_ins 未声明 review。")
    return {
        "plan_id": info.id,
        "plan_hash": info.plan_hash,
        "plan_file": selection.plan_file,
        "opt_ins": list(selection.opt_ins),
    }
