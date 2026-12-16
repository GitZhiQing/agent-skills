"""windows-disk-cleanup v1.0 command-line interface."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from disk_cleanup import __version__
from disk_cleanup.inspect import InspectOptions, fingerprint_target
from disk_cleanup.presentation import chat_lines, cleanup_summary, scan_summary, selection_summary, write_scan_json
from disk_cleanup.operation import OperationError
from disk_cleanup.recycle import RecycleError
from disk_cleanup.rules import asset_file, load_rules, validate_rules
from disk_cleanup.scanner import ScanError, ScanOptions, Scanner, UsageError
from disk_cleanup.selection import (
    SelectionError,
    create_approval,
    create_selection,
    load_scan_v2,
    validate_selection_v4,
)
from disk_cleanup.winutil import ensure_utf8_stdio, get_drive_type, get_volume_info, human_size, is_admin, iso_now

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def _default_scan_dir() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return str(Path.home() / "disk-cleanup" / "v1" / "scans" / stamp)


def _default_operation_dir() -> str:
    return str(Path.home() / "disk-cleanup" / "v1" / "operations")


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def _print_error(exc: BaseException, as_json: bool, kind: str = "failure") -> None:
    if as_json:
        _print_json({"ok": False, "error": {"type": kind, "message": str(exc)}})
    else:
        print(f"ERROR: {exc}", file=sys.stderr)


def _emit(data: Dict[str, Any], args: argparse.Namespace, kind: str = "") -> None:
    if getattr(args, "json", False):
        _print_json(data)
    else:
        if not kind:
            if "checks" in data:
                kind = "doctor"
            elif "matches" in data and "limitations" in data:
                kind = "residuals"
            elif "children" in data:
                kind = "expand"
            elif "recent_write_bytes" in data:
                kind = "forensics"
            elif "top_files" in data and "ext_histogram" in data:
                kind = "inspect"
            elif "operation_dir" in data and "approved_paths" in data:
                kind = "approve"
            elif "planned" in data and "dry_run" in data:
                kind = "dry_run"
            elif "drive" in data and "freed_bytes" in data:
                kind = "empty_recycle"
            elif "count" in data and "updated" in data:
                kind = "rules"
        for line in chat_lines(data, kind):
            print(line)


def _load_json(path: str) -> Dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UsageError(f"读取 JSON 失败：{path}（{exc}）") from exc
    if not isinstance(value, dict):
        raise UsageError(f"JSON 顶层必须是对象：{path}")
    return value


def _scan_one(root: str, output_dir: str, args: argparse.Namespace, rules_data: Dict[str, Any]) -> Dict[str, Any]:
    options = ScanOptions(
        root=root,
        output_dir=output_dir,
        min_size=int(args.min_size) * 1024 * 1024,
        listing_depth=int(args.listing_depth),
        max_entries=int(args.max_entries),
        max_seconds=float(args.max_seconds),
        exclude=list(args.exclude or []),
        allow_network=bool(args.allow_network),
        progress=bool(args.progress and not args.json),
    )
    result = Scanner(options, rules_data=rules_data).scan()
    scan_path = write_scan_json(result, output_dir)
    return {"scan": result, "scan_path": scan_path, "summary": scan_summary(result)}


def cmd_doctor(args: argparse.Namespace) -> int:
    root = os.path.abspath(args.root or os.getcwd())
    checks = [
        {"name": "windows", "ok": os.name == "nt", "level": "error", "detail": "Windows" if os.name == "nt" else "非 Windows"},
        {"name": "python", "ok": sys.version_info >= (3, 9), "level": "error", "detail": sys.version.split()[0]},
        {"name": "powershell", "ok": bool(shutil.which("powershell") or shutil.which("pwsh")), "level": "error", "detail": "回收站操作必需"},
        {"name": "admin", "ok": is_admin(), "level": "warn", "detail": "管理员" if is_admin() else "普通用户"},
        {"name": "root", "ok": os.path.isdir(root), "level": "error", "detail": root},
    ]
    if os.path.isdir(root):
        checks.append({"name": "drive_type", "ok": get_drive_type(root) != "cdrom", "level": "error", "detail": get_drive_type(root)})
    ok = all(item["ok"] for item in checks if item["level"] == "error")
    payload = {"ok": ok, "version": __version__, "root": root, "checks": checks, "volume": get_volume_info(root) if os.path.isdir(root) else {}}
    _emit(payload, args)
    return EXIT_OK if ok else EXIT_FAIL


def cmd_scan(args: argparse.Namespace) -> int:
    if os.name != "nt":
        raise UsageError("windows-disk-cleanup 仅支持 Windows 10/11。")
    if args.min_size < 0 or args.listing_depth < 0 or args.max_entries < 1 or args.max_seconds < 0:
        raise UsageError("扫描参数非法。")
    rules_data = load_rules(Path(args.rules)) if args.rules else load_rules()
    errors = validate_rules(rules_data)
    if errors:
        raise ScanError("规则库校验失败：" + "；".join(errors[:5]))
    if args.job:
        job = _load_json(args.job)
        roots = job.get("roots") or ([job["root"]] if job.get("root") else [])
        if not roots:
            raise UsageError("scan job 缺少 roots。")
        output_root = Path(args.output_dir or _default_scan_dir())
        output_root.mkdir(parents=True, exist_ok=True)
        checkpoint_path = output_root / "checkpoint.json"
        completed = {}
        if args.resume and checkpoint_path.exists():
            completed = _load_json(str(checkpoint_path)).get("completed", {})
        scans = []
        for index, root in enumerate(roots, start=1):
            if str(index) in completed:
                scans.append(completed[str(index)])
                continue
            out = output_root / f"{index:02d}"
            item = _scan_one(str(root), str(out), args, rules_data)
            record = {"root": item["scan"].root_display, "scan_file": item["scan_path"], "summary": item["summary"]}
            scans.append(record)
            completed[str(index)] = record
            checkpoint_path.write_text(json.dumps({"completed": completed}, ensure_ascii=False, indent=2), encoding="utf-8")
        batch = {"schema": 1, "batch_id": datetime.now().strftime("%Y%m%d-%H%M%S-") + os.urandom(2).hex(), "scans": scans}
        batch_path = output_root / "batch.json"
        output_root.mkdir(parents=True, exist_ok=True)
        batch_path.write_text(json.dumps(batch, ensure_ascii=False, indent=2), encoding="utf-8")
        payload = {"ok": True, "batch_file": str(batch_path), "scans": scans}
        _emit(payload, args, "scan")
        return EXIT_OK
    output_dir = os.path.abspath(args.output_dir or _default_scan_dir())
    if os.path.exists(os.path.join(output_dir, "scan.json")):
        raise UsageError("输出目录已有 scan.json；请使用新的 --output-dir。")
    item = _scan_one(args.root, output_dir, args, rules_data)
    payload = {"ok": True, "scan_file": item["scan_path"], **item["summary"]}
    _emit(payload, args, "scan")
    return EXIT_OK


def cmd_expand(args: argparse.Namespace) -> int:
    from disk_cleanup.expand import expand_path
    scan = load_scan_v2(args.scan)
    payload = expand_path(scan, args.path, max_depth=args.depth, max_entries=args.max_entries, max_seconds=args.max_seconds)
    _emit(payload, args)
    return EXIT_OK if payload.get("ok", True) else EXIT_FAIL


def cmd_inspect(args: argparse.Namespace) -> int:
    scan = load_scan_v2(args.scan)
    entries = {os.path.normcase(e["path"]): e for e in scan.get("entries", []) if e.get("path")}
    entry = entries.get(os.path.normcase(args.path))
    if not entry:
        raise UsageError("路径不在 Scan v2 结果中。")
    options = InspectOptions(max_seconds=args.max_seconds, read_snippets=args.read_snippets)
    payload = fingerprint_target(entry, options)
    _emit(payload, args)
    return EXIT_OK


def cmd_forensics(args: argparse.Namespace) -> int:
    from disk_cleanup.forensics import forensics_path
    scan = load_scan_v2(args.scan)
    payload = forensics_path(scan, args.path, include_process=args.include_process, include_usn=args.include_usn)
    _emit(payload, args)
    return EXIT_OK if payload.get("ok", True) else EXIT_FAIL


def cmd_residuals(args: argparse.Namespace) -> int:
    from disk_cleanup.residuals import collect_residuals
    payload = collect_residuals(args.app, roots=args.root or None)
    _emit(payload, args)
    return EXIT_OK if payload.get("ok", True) else EXIT_FAIL


def cmd_select(args: argparse.Namespace) -> int:
    if not args.scan:
        raise UsageError("select 至少需要一个 --scan。")
    selection = create_selection(args.scan, args.paths, args.output)
    validation = validate_selection_v4(args.output)
    payload = {"ok": True, "selection_file": str(Path(args.output).resolve()), **selection_summary(validation)}
    _emit(payload, args, "selection")
    return EXIT_OK


def cmd_batch(args: argparse.Namespace) -> int:
    manifest = _load_json(args.manifest)
    scans = manifest.get("scans") or []
    paths = manifest.get("paths") or []
    if not scans or not paths:
        raise UsageError("batch manifest 必须包含 scans 和 paths。")
    selection = create_selection([str(path) for path in scans], [str(path) for path in paths], args.output)
    validation = validate_selection_v4(args.output)
    payload = {"ok": True, "selection_file": str(Path(args.output).resolve()), **selection_summary(validation)}
    _emit(payload, args, "selection")
    return EXIT_OK


def _create_operation(selection_path: str, approval: Dict[str, Any], args: argparse.Namespace) -> Path:
    from disk_cleanup.operation import create_operation
    selection = _load_json(selection_path)
    base = args.output_dir or _default_operation_dir()
    payload = {
        "schema": 1,
        "kind": "cleanup",
        "created_at": iso_now(),
        "status": "approved",
        "selection_file": str(Path(selection_path).resolve()),
        "selection_hash": selection["selection_hash"],
        "approval": approval,
    }
    operation_dir = create_operation(base, payload)
    selection_dir = operation_dir / "selection"
    approval_dir = operation_dir / "approval"
    selection_dir.mkdir(parents=True, exist_ok=True)
    approval_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(selection_path, selection_dir / "selection.json")
    (approval_dir / "approval.json").write_text(json.dumps(approval, ensure_ascii=False, indent=2), encoding="utf-8")
    return operation_dir


def cmd_approve(args: argparse.Namespace) -> int:
    selection = _load_json(args.selection)
    if args.approval:
        approval = _load_json(args.approval)
        if approval.get("selection_hash") != selection.get("selection_hash"):
            raise UsageError("approval 与 selection 不匹配。")
        allowed = {os.path.normcase(item["path"]) for item in selection.get("items", [])}
        outside = [path for path in approval.get("approved_paths", []) if os.path.normcase(path) not in allowed]
        if outside:
            raise UsageError("approval 包含选择外路径：" + "；".join(outside[:5]))
    else:
        if not args.paths:
            raise UsageError("请用 --paths 指定批准路径，或提供 --approval。")
        approval = create_approval(args.selection, args.paths, str(Path(args.output_dir or _default_operation_dir()) / "approval.json"))
    operation_dir = _create_operation(args.selection, approval, args)
    payload = {"ok": True, "operation_dir": str(operation_dir), "operation_file": str(operation_dir / "operation.json"), "approved_paths": approval["approved_paths"]}
    _emit(payload, args)
    return EXIT_OK


def cmd_delete(args: argparse.Namespace) -> int:
    from disk_cleanup.operation import append_event, finalize_operation, load_operation
    from disk_cleanup.execution import dry_run, recycle_planned
    operation_dir = Path(args.operation).resolve()
    if operation_dir.is_file():
        operation_dir = operation_dir.parent
    operation = load_operation(operation_dir)["operation"]
    if operation.get("status") == "finalized":
        raise UsageError("operation 已 finalize，不能重复执行。")
    selection_path = operation.get("selection_file")
    if not selection_path:
        raise SelectionError("operation 缺少 selection_file。")
    approval_path = operation_dir / "approval" / "approval.json"
    approval = _load_json(str(approval_path)) if approval_path.exists() else operation.get("approval", {})
    if approval.get("selection_hash") != operation.get("selection_hash"):
        raise SelectionError("operation 的 approval 与 selection_hash 不匹配。")
    validation = validate_selection_v4(selection_path)
    approved = {os.path.normcase(path) for path in approval.get("approved_paths", [])}
    planned = [item for item in validation["planned"] if os.path.normcase(item["path"]) in approved]
    if not planned:
        raise SelectionError("没有已批准且可执行的路径。")
    if args.dry_run or not args.execute:
        result = dry_run(planned)
        append_event(operation_dir, "dry_run", result)
        _emit({"ok": True, "operation_dir": str(operation_dir), **result}, args)
        return EXIT_OK
    result = recycle_planned(planned)
    result["operation_id"] = operation.get("operation_id")
    result["selection_hash"] = operation.get("selection_hash")
    results_dir = operation_dir / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "cleanup.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    append_event(operation_dir, "executed", result)
    finalize_operation(operation_dir)
    _emit({"ok": result["ok"], "operation_dir": str(operation_dir), **cleanup_summary(result)}, args, "cleanup")
    return EXIT_OK if result["ok"] else EXIT_FAIL


def cmd_empty_recycle(args: argparse.Namespace) -> int:
    from disk_cleanup.operation import append_event, create_operation, finalize_operation, load_operation
    from disk_cleanup.execution import empty_recycle
    if not args.yes:
        raise UsageError("清空回收站必须同时提供 --yes。")
    operation_dir = create_operation(args.output_dir or _default_operation_dir(), {
        "schema": 1,
        "kind": "empty_recycle",
        "created_at": iso_now(),
        "status": "running",
        "drive": args.drive,
        "confirmed": True,
    })
    result = empty_recycle(args.drive, args.confirm_text)
    result["operation_id"] = load_operation(operation_dir)["operation"].get("operation_id")
    (operation_dir / "results").mkdir(parents=True, exist_ok=True)
    (operation_dir / "results" / "empty-recycle.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    append_event(operation_dir, "executed", result)
    finalize_operation(operation_dir)
    _emit(result, args)
    return EXIT_OK if result["ok"] else EXIT_FAIL


def cmd_audit(args: argparse.Namespace) -> int:
    from disk_cleanup.operation import load_operation
    path = Path(args.operation).resolve()
    if path.is_file():
        path = path.parent
    _emit(load_operation(path), args)
    return EXIT_OK


def cmd_rules(args: argparse.Namespace) -> int:
    data = load_rules(Path(args.rules)) if args.rules else load_rules()
    errors = validate_rules(data)
    payload = {"ok": not errors, "version": __version__, "count": len(data.get("rules", [])), "updated": data.get("updated", ""), "errors": errors}
    _emit(payload, args)
    return EXIT_OK if not errors else EXIT_FAIL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="windows-disk-cleanup", description="Windows 磁盘清理 v1.0")
    parser.add_argument("--version", action="version", version=f"windows-disk-cleanup {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor")
    doctor.add_argument("--root", default="")
    doctor.add_argument("--json", action="store_true")
    doctor.set_defaults(func=cmd_doctor)

    scan = sub.add_parser("scan")
    scan.add_argument("--root", default="")
    scan.add_argument("--job", default="")
    scan.add_argument("--resume", action="store_true")
    scan.add_argument("--output-dir", default="")
    scan.add_argument("--min-size", type=int, default=50)
    scan.add_argument("--listing-depth", type=int, default=3)
    scan.add_argument("--max-entries", type=int, default=1500)
    scan.add_argument("--max-seconds", type=float, default=0)
    scan.add_argument("--exclude", action="append", default=[])
    scan.add_argument("--allow-network", action="store_true")
    scan.add_argument("--rules", default="")
    scan.add_argument("--progress", action="store_true")
    scan.add_argument("--json", action="store_true")
    scan.set_defaults(func=cmd_scan)

    expand = sub.add_parser("expand")
    expand.add_argument("--scan", required=True)
    expand.add_argument("--path", required=True)
    expand.add_argument("--depth", type=int, default=2)
    expand.add_argument("--max-entries", type=int, default=500)
    expand.add_argument("--max-seconds", type=float, default=30)
    expand.add_argument("--json", action="store_true")
    expand.set_defaults(func=cmd_expand)

    inspect = sub.add_parser("inspect")
    inspect.add_argument("--scan", required=True)
    inspect.add_argument("--path", required=True)
    inspect.add_argument("--max-seconds", type=float, default=30)
    inspect.add_argument("--read-snippets", action="store_true")
    inspect.add_argument("--json", action="store_true")
    inspect.set_defaults(func=cmd_inspect)

    forensics = sub.add_parser("forensics")
    forensics.add_argument("--scan", required=True)
    forensics.add_argument("--path", required=True)
    forensics.add_argument("--include-process", action="store_true")
    forensics.add_argument("--include-usn", action="store_true")
    forensics.add_argument("--json", action="store_true")
    forensics.set_defaults(func=cmd_forensics)

    residuals = sub.add_parser("residuals")
    residuals.add_argument("--app", required=True)
    residuals.add_argument("--root", action="append", default=[])
    residuals.add_argument("--json", action="store_true")
    residuals.set_defaults(func=cmd_residuals)

    select = sub.add_parser("select")
    select.add_argument("--scan", action="append", required=True)
    select.add_argument("--paths", nargs="+", required=True)
    select.add_argument("--output", required=True)
    select.add_argument("--json", action="store_true")
    select.set_defaults(func=cmd_select)

    batch = sub.add_parser("batch")
    batch.add_argument("--manifest", required=True)
    batch.add_argument("--output", required=True)
    batch.add_argument("--json", action="store_true")
    batch.set_defaults(func=cmd_batch)

    approve = sub.add_parser("approve")
    approve.add_argument("--selection", required=True)
    approve.add_argument("--paths", nargs="+", default=[])
    approve.add_argument("--approval", default="")
    approve.add_argument("--output-dir", default="")
    approve.add_argument("--json", action="store_true")
    approve.set_defaults(func=cmd_approve)

    delete = sub.add_parser("delete")
    delete.add_argument("--operation", required=True)
    delete.add_argument("--dry-run", action="store_true")
    delete.add_argument("--execute", action="store_true")
    delete.add_argument("--json", action="store_true")
    delete.set_defaults(func=cmd_delete)

    empty = sub.add_parser("empty-recycle")
    empty.add_argument("--drive", required=True)
    empty.add_argument("--confirm-text", required=True)
    empty.add_argument("--yes", action="store_true")
    empty.add_argument("--output-dir", default="")
    empty.add_argument("--json", action="store_true")
    empty.set_defaults(func=cmd_empty_recycle)

    audit = sub.add_parser("audit")
    audit.add_argument("--operation", required=True)
    audit.add_argument("--json", action="store_true")
    audit.set_defaults(func=cmd_audit)

    rules = sub.add_parser("rules")
    rules.add_argument("--rules", default="")
    rules.add_argument("--check", action="store_true")
    rules.add_argument("--json", action="store_true")
    rules.set_defaults(func=cmd_rules)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (UsageError, SelectionError, OperationError) as exc:
        _print_error(exc, bool(getattr(args, "json", False)), "usage")
        return EXIT_USAGE
    except (ScanError, ExecutionError, RecycleError) as exc:
        _print_error(exc, bool(getattr(args, "json", False)), "failure")
        return EXIT_FAIL
    except Exception as exc:
        _print_error(exc, bool(getattr(args, "json", False)), "failure")
        return EXIT_FAIL


# Imported lazily by command handlers; kept here for exception mapping.
from disk_cleanup.execution import ExecutionError
