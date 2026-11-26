from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

SKILL_ROOT = Path(__file__).resolve().parents[1]
SRC = SKILL_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def setup_env() -> None:
    os.environ.setdefault("SystemDrive", "C:")
    os.environ.setdefault("WINDIR", r"C:\Windows")
    os.environ.setdefault("SystemRoot", r"C:\Windows")
    os.environ.setdefault("ProgramData", r"C:\ProgramData")
    os.environ.setdefault("ProgramFiles", r"C:\Program Files")
    os.environ.setdefault("ProgramFiles(x86)", r"C:\Program Files (x86)")
    os.environ.setdefault("USERPROFILE", r"C:\Users\test")
    os.environ.setdefault("LOCALAPPDATA", r"C:\Users\test\AppData\Local")
    os.environ.setdefault("APPDATA", r"C:\Users\test\AppData\Roaming")


def make_fixture(root: Path) -> Path:
    files = {
        "Users/alice/AppData/Local/Temp/a.txt": 100,
        "Users/alice/AppData/Local/pip/Cache/b.bin": 200,
        "Users/alice/Downloads/d.bin": 300,
        "Users/alice/Documents/doc.txt": 400,
        "Users/alice/Desktop/x.txt": 50,
        "proj/node_modules/pkg/index.js": 500,
        "proj/src/main.py": 10,
        "proj/.venv/pyvenv.cfg": 30,
        "big/old.bin": 2 * 1024 * 1024,
    }
    for rel, size in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
    return root


def scan_fixture(
    root: Path,
    output_dir: Optional[Path] = None,
    min_size: int = 1,
    listing_depth: int = 3,
    exclude: Optional[Iterable[str]] = None,
):
    from disk_cleanup.scanner import ScanOptions, Scanner

    options = ScanOptions(
        root=str(root),
        output_dir=str(output_dir or (root.parent / (root.name + "-out"))),
        min_size=min_size,
        listing_depth=listing_depth,
        max_entries=1500,
        exclude=list(exclude or []),
    )
    return Scanner(options).scan()


def write_scan(scan, output_dir: Path) -> Dict[str, str]:
    from disk_cleanup.report import write_scan_outputs

    return write_scan_outputs(scan, str(output_dir), max_entries=1500)


def write_selection(
    output_dir: Path,
    scan: Dict[str, Any],
    paths: Iterable[str],
    mode: str = "permanent",
    confirmed: bool = True,
    name: str = "selection.json",
    modes: Optional[Dict[str, str]] = None,
    schema: int = 1,
) -> Path:
    data = {
        "skill": "windows-disk-cleanup",
        "schema": schema,
        "scan_id": scan["scan_id"],
        "scan_file": str((output_dir / "scan.json").resolve()),
        "root": scan["root"],
        "mode": mode,
        "confirmed": confirmed,
        "paths": list(paths),
    }
    if modes is not None:
        data["modes"] = modes
    path = output_dir / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def entry_by_suffix(scan: Dict[str, Any], suffix: str) -> Dict[str, Any]:
    for entry in scan.get("entries", []):
        if str(entry.get("path", "")).lower().endswith(suffix.lower()):
            return entry
    raise KeyError(suffix)


def plan_item(
    path: str,
    action: str = "delete",
    rule_recommendation: str = "safe",
    *,
    evidence: Optional[Iterable[str]] = None,
    reason: str = "测试方案：缓存可再生成。",
    mode: str = "recycle",
    needs_user_review: bool = False,
    confidence: str = "high",
    recovery: str = "重新生成",
    rebuild_cost: str = "低",
) -> Dict[str, Any]:
    item = {
        "path": path,
        "action": action,
        "confidence": confidence,
        "rule_recommendation": rule_recommendation,
        "evidence": list(evidence) if evidence is not None else (
            ["测试证据：规则标记为可再生成"] if action == "delete" else []
        ),
        "reason": reason,
        "mode": mode,
        "needs_user_review": needs_user_review,
    }
    if recovery:
        item["recovery"] = recovery
    if rebuild_cost:
        item["rebuild_cost"] = rebuild_cost
    return item


def write_plan(
    output_dir: Path,
    scan: Dict[str, Any],
    plans: Optional[list] = None,
    recommended: str = "recommended",
    goal: Optional[Dict[str, Any]] = None,
    name: str = "plan.json",
) -> Path:
    if plans is None:
        temp = entry_by_suffix(scan, "AppData\\Local\\Temp")
        modules = entry_by_suffix(scan, "node_modules")
        documents = entry_by_suffix(scan, "Documents")
        plans = [
            {
                "id": "recommended",
                "title": "推荐：清理缓存与构建产物",
                "summary": "只清理可再生成的缓存和 node_modules。",
                "estimated_bytes": int(temp["size"] or 0) + int(modules["size"] or 0),
                "needs_admin": [],
                "needs_close": [],
                "items": [
                    plan_item(temp["path"]),
                    plan_item(modules["path"]),
                    plan_item(
                        documents["path"],
                        action="keep",
                        rule_recommendation="keep",
                        reason="用户文档，保留下次再决定。",
                    ),
                ],
                "excluded": [
                    {"path": documents["path"], "reason": "用户文档，不进入方案。"}
                ],
                "notes": ["回收站模式需清空回收站才释放空间。"],
            }
        ]
    data = {
        "schema": 1,
        "scan_id": scan["scan_id"],
        "goal": goal or {"target_bytes": 1024 * 1024 * 1024, "risk": "balanced"},
        "recommended": recommended,
        "plans": plans,
    }
    path = output_dir / name
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_plan_selection(
    output_dir: Path,
    scan: Dict[str, Any],
    plan_path: Path,
    plan_id: Optional[str] = None,
    *,
    include_caution: bool = False,
    include_review: bool = False,
    name: str = "selection.plan.json",
) -> Path:
    from disk_cleanup.plan import build_selection_payload, load_plan, validate_plan

    plan = load_plan(str(plan_path))
    validation = validate_plan(scan, plan)
    payload = build_selection_payload(
        scan,
        validation,
        plan_id,
        include_caution=include_caution,
        include_review=include_review,
        scan_file=str((output_dir / "scan.json").resolve()),
        plan_file=str(Path(plan_path).resolve()),
    )
    path = output_dir / name
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path
