"""Command-line interface.

Exit codes: 0 success, 1 business failure, 2 usage/selection error.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from disk_cleanup import __version__
from disk_cleanup.cleaner import CleanupError, execute_cleanup
from disk_cleanup.inspect import InspectOptions, inspect_scan, write_inspect
from disk_cleanup.model import ScanResult
from disk_cleanup.plan import (
    PlanError,
    authorize_plan_selection,
    build_selection_payload,
    load_plan,
    validate_plan,
)
from disk_cleanup.report import (
    build_plan_payload,
    summarize_entries,
    write_plan_outputs,
    write_scan_outputs,
)
from disk_cleanup.rules import asset_file, load_rules, validate_rules
from disk_cleanup.scanner import ScanError, ScanOptions, Scanner, UsageError
from disk_cleanup.selection import (
    SelectionError,
    load_scan,
    load_selection,
    resolve_plan_file,
    resolve_scan_file,
    validate_selection,
)
from disk_cleanup.winutil import (
    drive_type_label,
    ensure_utf8_stdio,
    get_drive_type,
    get_volume_info,
    human_size,
    is_admin,
    iso_now,
)

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2


def _default_output_dir() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = Path.home() / "disk-cleanup" / stamp
    if base.exists():
        base = base.with_name(stamp + "-" + os.urandom(2).hex())
    return str(base)


def _ensure_output_dir(path: str) -> None:
    out = Path(path)
    if out.exists() and not out.is_dir():
        raise UsageError(f"输出路径不是目录：{path}")
    if out.exists():
        for name in ("scan.json", "report.html", "cleanup.json", "cleanup-report.html"):
            if (out / name).exists():
                raise UsageError(
                    f"输出目录已有报告文件：{out / name}；请换一个 --output-dir，避免覆盖。"
                )


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def _print_error(exc: BaseException, as_json: bool, kind: str = "failure") -> None:
    if as_json:
        _print_json({"ok": False, "error": {"type": kind, "message": str(exc)}})
    else:
        print(f"ERROR: {exc}", file=sys.stderr)


def _top_entries(entries: Sequence[Any], limit: int = 8) -> List[Dict[str, Any]]:
    items = sorted(
        (e for e in entries if e.selectable and e.size),
        key=lambda e: -(e.size or 0),
    )[:limit]
    return [
        {
            "path": e.path,
            "title": e.title,
            "size": e.size,
            "size_h": human_size(e.size),
            "recommendation": e.recommendation,
        }
        for e in items
    ]


def _load_inspect_file(path: str) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise SelectionError(f"inspect.json 不存在：{path}")
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SelectionError(f"读取 inspect.json 失败：{exc}") from exc
    if not isinstance(data, dict):
        raise SelectionError("inspect.json 格式非法：顶层不是对象。")
    return data


def _tier_stats(validation: Any) -> Dict[str, Dict[str, int]]:
    tiers = {key: {"count": 0, "bytes": 0} for key in ("safe", "caution", "review")}
    for item in validation.planned:
        recommendation = str(item.get("recommendation", ""))
        if recommendation in ("suggest", "safe"):
            tier = "safe"
        elif recommendation in ("caution", "review"):
            tier = recommendation
        else:
            continue
        tiers[tier]["count"] += 1
        tiers[tier]["bytes"] += int(item.get("size") or 0)
    return tiers


# -- commands -----------------------------------------------------------------


def cmd_doctor(args: argparse.Namespace) -> int:
    root = os.path.abspath(args.root or os.getcwd())
    checks: List[Dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str, level: str = "error") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail, "level": level})

    check("windows", os.name == "nt", "Windows" if os.name == "nt" else f"当前系统：{os.name}")
    py_ok = sys.version_info >= (3, 9)
    check("python", py_ok, f"Python {sys.version.split()[0]}（需要 >= 3.9）")
    uv_path = shutil.which("uv")
    check("uv", bool(uv_path), uv_path or "未找到 uv（可选；也可直接用 python 运行）", "warn")
    ps_path = shutil.which("powershell") or shutil.which("pwsh")
    check(
        "powershell",
        bool(ps_path),
        ps_path or "未找到 PowerShell；回收站模式不可用，只能 --mode permanent",
        "warn",
    )
    check("admin", is_admin(), "管理员" if is_admin() else "普通用户（系统级目录可能失败）", "warn")
    root_ok = os.path.isdir(root)
    check("root", root_ok, root if root_ok else f"目录不存在：{root}")
    drive_type = get_drive_type(root) if root_ok else "unknown"
    check("drive_type", drive_type not in ("cdrom",), drive_type_label(drive_type), "error")
    volume = get_volume_info(root) if root_ok else {}
    writable = os.access(root, os.W_OK) if root_ok else False
    check("writable", writable, "根目录可写" if writable else "根目录不可写（删除会失败）", "warn")
    hard_ok = all(c["ok"] for c in checks if c["level"] == "error")
    data = {
        "ok": hard_ok,
        "version": __version__,
        "root": root,
        "checks": checks,
        "volume": volume,
        "rules": {"path": str(asset_file("rules.json")), "exists": asset_file("rules.json").exists()},
        "ai_next": (
            "环境可用：运行 scan。"
            if hard_ok
            else "先修复 error 级检查项（Windows 目标目录/Python 版本），再运行 scan。"
        ),
    }
    if args.json:
        _print_json(data)
    else:
        print(f"windows-disk-cleanup {__version__}")
        for c in checks:
            mark = "ok" if c["ok"] else ("warn" if c["level"] == "warn" else "ERROR")
            print(f"  [{mark}] {c['name']}: {c['detail']}")
        print(f"rules: {data['rules']['path']} ({'存在' if data['rules']['exists'] else '缺失'})")
        if volume:
            print(
                f"volume: {volume.get('label') or ''} {volume.get('filesystem') or ''} "
                f"{human_size(volume.get('free'))} free / {human_size(volume.get('total'))}"
            )
        print(data["ai_next"])
    return EXIT_OK if hard_ok else EXIT_FAIL


def cmd_scan(args: argparse.Namespace) -> int:
    if os.name != "nt":
        raise UsageError("windows-disk-cleanup 仅支持 Windows 10/11。")
    if args.min_size < 0:
        raise UsageError("--min-size 不能为负数")
    if args.listing_depth < 0:
        raise UsageError("--listing-depth 不能为负数")
    if args.max_entries < 1:
        raise UsageError("--max-entries 至少为 1")
    if args.max_seconds < 0:
        raise UsageError("--max-seconds 不能为负数")
    output_dir = os.path.abspath(args.output_dir or _default_output_dir())
    _ensure_output_dir(output_dir)
    rules_data = load_rules(Path(args.rules)) if args.rules else load_rules()
    errors = validate_rules(rules_data)
    if errors:
        raise ScanError("规则库校验失败：" + "；".join(errors[:5]))
    progress = (not args.quiet) and (args.progress or sys.stderr.isatty())
    options = ScanOptions(
        root=args.root,
        output_dir=output_dir,
        min_size=int(args.min_size) * 1024 * 1024,
        listing_depth=int(args.listing_depth),
        max_entries=int(args.max_entries),
        max_seconds=float(args.max_seconds),
        exclude=list(args.exclude or []),
        allow_network=bool(args.allow_network),
        progress=progress,
    )
    scanner = Scanner(options, rules_data=rules_data)
    result = scanner.scan()
    outputs = write_scan_outputs(result, output_dir, max_entries=args.max_entries)
    summary = summarize_entries(result.entries)
    payload = {
        "ok": True,
        "scan_id": result.scan_id,
        "root": result.root_display,
        "output_dir": os.path.abspath(output_dir),
        "report": outputs["report_html"],
        "scan_json": outputs["scan_json"],
        "stats": result.stats.to_dict(),
        "summary": {
            "suggest": summary["suggest_count"],
            "safe": summary["safe_count"],
            "caution": summary["caution_count"],
            "review": summary["review_count"],
            "keep": summary["keep_count"],
            "selectable": summary["selectable"],
            "suggest_bytes": summary["suggest_bytes"],
            "safe_bytes": summary["safe_bytes"],
            "caution_bytes": summary["caution_bytes"],
            "review_bytes": summary["review_bytes"],
            "entries": len(result.entries),
            "omitted": result.omitted_entries,
        },
        "top": _top_entries(result.entries),
        "notes": result.notes,
        "ai_next": (
            "让 Agent 先运行 inspect（review/generic 大项），再读取 scan.json/inspect.json "
            "写 plan.json 并运行 plan；用户批准方案后执行 delete --selection selection.plan.json "
            "--dry-run --json。仍可在浏览器打开 report.html 手动勾选并复制。"
        ),
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"扫描完成：{result.root_display}")
        print(
            f"  目录 {result.stats.dirs:,} / 文件 {result.stats.files:,} / "
            f"{human_size(result.stats.bytes)} · 耗时 {result.duration_s:.1f}s"
        )
        print(
            f"  建议清理 {summary['suggest_count']} · 安全 {summary['safe_count']} · "
            f"谨慎 {summary['caution_count']} · 保留 {summary['keep_count']} · "
            f"待定 {summary['review_count']}"
        )
        print(f"  报告：{outputs['report_html']}")
        print(f"  数据：{outputs['scan_json']}")
        if result.omitted_entries:
            print(f"  报告省略 {result.omitted_entries} 条较小条目（完整数据在 scan.json）")
        print()
        print("下一步：Agent 先 inspect 大项 → 写 plan.json → 运行 plan；用户批准后再 delete。")
        print("也可打开 report.html 手动勾选后复制选择。")
    return EXIT_OK


def cmd_inspect(args: argparse.Namespace) -> int:
    if os.name != "nt":
        raise UsageError("windows-disk-cleanup 仅支持 Windows 10/11。")
    if args.min_size < 0:
        raise UsageError("--min-size 不能为负数")
    if args.top < 1:
        raise UsageError("--top 至少为 1")
    if args.max_seconds < 0:
        raise UsageError("--max-seconds 不能为负数")
    scan_file = os.path.abspath(args.scan)
    scan = load_scan(scan_file)
    output_dir = os.path.abspath(
        args.output or str(Path(scan_file).resolve().parent)
    )
    out = Path(output_dir)
    if out.exists() and not out.is_dir():
        raise UsageError(f"输出路径不是目录：{output_dir}")
    options = InspectOptions(
        top=int(args.top),
        min_size=int(args.min_size) * 1024 * 1024,
        include_caution=bool(args.include_caution),
        read_snippets=bool(args.read_snippets),
        max_seconds=float(args.max_seconds),
    )
    try:
        data = inspect_scan(scan, options)
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    inspect_file = write_inspect(data, output_dir)
    targets = data.get("targets", [])
    skipped = data.get("skipped", [])
    target_bytes = sum(int(item.get("size") or 0) for item in targets)
    target_files = sum(int(item.get("files") or 0) for item in targets)
    sensitive = sum(1 for item in targets if item.get("sensitive"))
    truncated = sum(1 for item in targets if item.get("truncated"))
    snippets = sum(1 for item in targets if item.get("snippets"))
    payload = {
        "ok": True,
        "scan_id": data.get("scan_id"),
        "root": data.get("root"),
        "inspect_file": inspect_file,
        "targets": len(targets),
        "sensitive": sensitive,
        "truncated": truncated,
        "with_snippets": snippets,
        "skipped": skipped,
        "target_bytes": target_bytes,
        "target_files": target_files,
        "budget": data.get("budget"),
        "top_targets": [
            {
                "path": item.get("path"),
                "size": item.get("size"),
                "size_h": human_size(item.get("size")),
                "files": item.get("files"),
                "child_dirs": item.get("child_dirs", [])[:8],
                "markers": item.get("markers", [])[:8],
                "recent_30d_ratio": item.get("recent_30d_ratio"),
                "truncated": item.get("truncated"),
                "sensitive": item.get("sensitive"),
            }
            for item in targets[:8]
        ],
        "ai_next": (
            "让 Agent 读取 inspect.json 的指纹，结合 scan.json 写 plan.json；"
            "再运行 plan 校验并生成方案报告。"
            if targets
            else "没有满足阈值的 review 大项；可减小 --min-size 后重试，或直接基于 scan 写 plan。"
        ),
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"指纹采集完成：{data.get('root', '')}")
        print(
            f"  目标 {len(targets)}（敏感 {sensitive} · 截断 {truncated} · 含摘要 {snippets}）"
            f" · 跳过 {len(skipped)} · 约 {human_size(target_bytes)} / {target_files:,} 文件"
        )
        print(f"  数据：{inspect_file}")
        for item in targets[:5]:
            flags = []
            if item.get("sensitive"):
                flags.append("敏感")
            if item.get("truncated"):
                flags.append("截断")
            suffix = f" [{'/'.join(flags)}]" if flags else ""
            print(
                f"  - {item.get('path')}  {human_size(item.get('size'))}"
                f" · {item.get('files') or 0:,} 文件{suffix}"
            )
        for item in skipped[:5]:
            print(f"  ! 跳过 {item.get('path')}（{item.get('reason')}）", file=sys.stderr)
        print()
        print(payload["ai_next"])
    return EXIT_OK


def cmd_plan(args: argparse.Namespace) -> int:
    if os.name != "nt":
        raise UsageError("windows-disk-cleanup 仅支持 Windows 10/11。")
    scan_file = os.path.abspath(args.scan)
    plan_path = os.path.abspath(args.plan)
    scan = load_scan(scan_file)
    plan_data = load_plan(plan_path)
    inspect_data = _load_inspect_file(args.inspect) if args.inspect else None
    inspect_file = os.path.abspath(args.inspect) if args.inspect else ""
    validation = validate_plan(scan, plan_data, inspect_data)
    output_dir = os.path.abspath(
        args.output_dir or str(scan.get("output_dir") or "") or str(Path(scan_file).resolve().parent)
    )
    plan_id = str(args.plan_id or validation.recommended or "").strip()
    errors = list(validation.errors)
    info = None
    if validation.ok:
        try:
            info = validation.info(plan_id)
        except PlanError as exc:
            errors.append(
                {"plan_id": plan_id, "path": "", "field": "plan_id", "reason": str(exc)}
            )
    tiers = {
        key: (
            {"count": info.tiers[key].count, "bytes": info.tiers[key].bytes}
            if info
            else {"count": 0, "bytes": 0}
        )
        for key in ("safe", "caution", "review")
    }
    target_bytes = int((validation.goal or {}).get("target_bytes") or 0)
    default_bytes = tiers["safe"]["bytes"]
    estimated_bytes = info.estimated_bytes if info else 0
    selected_bytes = default_bytes
    if info and args.include_caution:
        selected_bytes += tiers["caution"]["bytes"]
    if info and args.include_review:
        selected_bytes += tiers["review"]["bytes"]
    payload: Dict[str, Any] = {
        "ok": bool(validation.ok and info is not None),
        "scan_id": validation.scan_id,
        "root": scan.get("root", ""),
        "plan_file": plan_path,
        "inspect_file": inspect_file,
        "plan_id": plan_id,
        "plan_hash": info.plan_hash if info else "",
        "report": "",
        "selection_file": "",
        "estimated_bytes": estimated_bytes,
        "estimated_h": human_size(estimated_bytes),
        "default_bytes": default_bytes,
        "default_h": human_size(default_bytes),
        "selected_bytes": selected_bytes,
        "selected_h": human_size(selected_bytes),
        "goal": {
            "target_bytes": target_bytes,
            "met_all": estimated_bytes >= target_bytes if target_bytes else True,
            "met_default": default_bytes >= target_bytes if target_bytes else True,
        },
        "tiers": tiers,
        "caution_pending": (tiers["caution"]["count"] if info and not args.include_caution else 0),
        "review_pending": (tiers["review"]["count"] if info and not args.include_review else 0),
        "needs_admin": list(info.needs_admin) if info else [],
        "needs_close": list(info.needs_close) if info else [],
        "warnings": list(validation.warnings),
        "errors": errors,
        "recommended": validation.recommended,
        "ai_next": "",
    }
    if not payload["ok"]:
        if args.json:
            _print_json(payload)
        else:
            print(f"方案校验失败：{plan_path}", file=sys.stderr)
            for item in errors[:12]:
                where = item.get("path") or item.get("field") or ""
                print(
                    f"  - {where}：{item['reason']}" if where else f"  - {item['reason']}",
                    file=sys.stderr,
                )
        return EXIT_USAGE
    if args.check:
        payload["ai_next"] = "方案校验通过；去掉 --check 可生成 plan-report.html 与 selection.plan.json。"
        if args.json:
            _print_json(payload)
        else:
            print(f"方案校验通过：{info.title}（{info.id}）")
            print(
                f"  预计可释放 {human_size(info.estimated_bytes)} · "
                f"默认可释放 {human_size(default_bytes)} · 目标 {human_size(target_bytes)}"
            )
            print(
                f"  安全 {tiers['safe']['count']} / 谨慎 {tiers['caution']['count']} / "
                f"待定 {tiers['review']['count']}"
            )
            if validation.warnings:
                print(f"  警告 {len(validation.warnings)} 条（详见 JSON）", file=sys.stderr)
            print()
            print(payload["ai_next"])
        return EXIT_OK

    out = Path(output_dir)
    if out.exists() and not out.is_dir():
        raise UsageError(f"输出路径不是目录：{output_dir}")
    out.mkdir(parents=True, exist_ok=True)
    try:
        max_entries = int((scan.get("options") or {}).get("max_entries") or 1500)
    except (TypeError, ValueError):
        max_entries = 1500
    report_data = build_plan_payload(
        validation,
        plan_file=plan_path,
        scan_file=scan_file,
        inspect_data=inspect_data,
        plan_id=plan_id,
    )
    report_outputs = write_plan_outputs(
        ScanResult.from_dict(scan), report_data, output_dir, max_entries=max_entries
    )
    selection_data = build_selection_payload(
        scan,
        validation,
        plan_id,
        include_caution=bool(args.include_caution),
        include_review=bool(args.include_review),
        scan_file=scan_file,
        plan_file=plan_path,
        mode=args.mode,
    )
    selection_file = ""
    if selection_data["paths"]:
        selection_path = out / "selection.plan.json"
        selection_path.write_text(
            json.dumps(selection_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        selection_file = str(selection_path)
    payload.update(
        {
            "report": report_outputs["plan_html"],
            "selection_file": selection_file,
            "confirmed": False,
            "opt_ins": selection_data["opt_ins"],
            "selected": len(selection_data["paths"]),
        }
    )
    if selection_file:
        payload["ai_next"] = (
            "打开 plan-report.html 给用户核对；用户在会话中批准后，先运行 "
            f"delete --selection {selection_file} --dry-run --json，再加 --yes --confirm 执行。"
            "选择含待定项时还需 --allow-review。"
        )
    else:
        payload["ai_next"] = (
            "该方案没有可安全清理项，未生成 selection.plan.json；"
            "如实告知用户，必要时调整目标或方案，不要为凑目标推荐待定项。"
        )
    if args.json:
        _print_json(payload)
    else:
        print(f"方案已生成：{info.title}（{info.id}）")
        print(
            f"  预计可释放 {human_size(info.estimated_bytes)} · "
            f"默认可释放 {human_size(default_bytes)} · 本次选择 {human_size(selected_bytes)}"
        )
        print(
            f"  安全 {tiers['safe']['count']} / 谨慎 {tiers['caution']['count']} / "
            f"待定 {tiers['review']['count']}"
            + (
                f"（谨慎 {payload['caution_pending']} 项、待定 {payload['review_pending']} 项未加入）"
                if payload["caution_pending"] or payload["review_pending"]
                else ""
            )
        )
        if info.needs_admin:
            print(f"  需管理员：{'; '.join(info.needs_admin)}")
        if info.needs_close:
            print(f"  建议先关闭：{'; '.join(info.needs_close)}")
        if validation.warnings:
            print(f"  警告 {len(validation.warnings)} 条（详见 JSON）", file=sys.stderr)
        print(f"  报告：{report_outputs['plan_html']}")
        print(f"  选择：{selection_file or '未生成（方案没有可安全清理项）'}")
        print()
        print(payload["ai_next"])
    return EXIT_OK


def cmd_delete(args: argparse.Namespace) -> int:
    if os.name != "nt":
        raise UsageError("windows-disk-cleanup 仅支持 Windows 10/11。")
    if args.dry_run and args.yes:
        raise UsageError("--dry-run 与 --yes 不能同时使用")
    selection = load_selection(args.selection)
    scan_file = resolve_scan_file(selection, args.selection, args.scan)
    scan = load_scan(scan_file)
    validation = validate_selection(scan, selection, args.mode)
    if selection.schema == 3:
        used_plan_file = resolve_plan_file(selection, args.selection, args.plan)
        plan_data = load_plan(used_plan_file)
        plan_validation = validate_plan(scan, plan_data)
        authorize_plan_selection(scan, selection, plan_validation, validation)
        validation.plan_file = used_plan_file
    confirmed = bool(validation.confirmed or args.confirm)
    plan = {
        "ok": not validation.invalid,
        "dry_run": True,
        "scan_id": validation.scan_id,
        "root": validation.root,
        "mode": validation.mode,
        "modes": validation.mode_counts,
        "confirmed": confirmed,
        "selected": len(validation.paths),
        "planned": validation.planned,
        "covered": validation.covered,
        "invalid": validation.invalid,
        "missing": validation.missing,
        "review": validation.review,
        "caution": validation.caution,
        "estimated_bytes": validation.estimated_bytes,
        "estimated_h": human_size(validation.estimated_bytes),
        "requires_allow_review": validation.requires_allow_review,
        "requires_confirm": not confirmed,
        "requires_yes": True,
        "plan_id": validation.plan_id,
        "plan_hash": validation.plan_hash,
        "plan_file": validation.plan_file,
        "opt_ins": list(validation.opt_ins),
        "tiers": _tier_stats(validation),
        "ai_next": (
            "先处理 invalid（如有），确认 confirmed 为 true；执行时加 --yes。"
            "若 requires_allow_review 为 true，还需 --allow-review。"
        ),
    }
    if not args.yes:
        if args.json:
            _print_json(plan)
        else:
            counts = validation.mode_counts
            mode_text = " · ".join(
                f"{'回收站' if m == 'recycle' else '彻底删除'} {n} 项"
                for m, n in counts.items()
            ) or validation.mode
            print(f"预演（未删除）：{validation.root}")
            print(
                f"  方式：{mode_text} · 计划 {len(validation.planned)} 项 · "
                f"约 {human_size(validation.estimated_bytes)}"
            )
            if validation.plan_id:
                tier_stats = plan["tiers"]
                print(
                    f"  方案：{validation.plan_id} · hash {validation.plan_hash[:12]}… · "
                    f"opt_ins {'/'.join(validation.opt_ins) or '无'}"
                )
                print(
                    f"  层级：安全 {tier_stats['safe']['count']} / "
                    f"谨慎 {tier_stats['caution']['count']} / "
                    f"待定 {tier_stats['review']['count']}"
                )
            if validation.invalid:
                print("  无效路径：", file=sys.stderr)
                for item in validation.invalid:
                    print(f"    - {item['path']}（{item['reason']}）", file=sys.stderr)
            for item in validation.planned:
                print(f"  + {item['path']}  [{item.get('recommendation', '')}]")
            if validation.covered:
                print(f"  父子重叠被覆盖：{len(validation.covered)} 项")
            if validation.missing:
                print(f"  已不存在：{len(validation.missing)} 项")
            if validation.requires_allow_review:
                print("  包含待确认项：执行时需 --allow-review")
            if not confirmed:
                print("  选择未确认：请在报告页勾选确认，或执行时加 --confirm")
        return EXIT_OK if not validation.invalid else EXIT_USAGE

    if validation.invalid:
        raise SelectionError(
            "选择中有无效路径，已拒绝执行："
            + "；".join(f"{i['path']}（{i['reason']}）" for i in validation.invalid[:5])
        )
    if not confirmed:
        raise SelectionError(
            "选择尚未确认。请在报告页勾选确认框后重新复制，或在聊天中明确确认后加 --confirm。"
        )
    if validation.requires_allow_review and not args.allow_review:
        raise SelectionError(
            "选择包含待确认目录（recommendation=review），执行需加 --allow-review。"
            f"涉及：{'; '.join(validation.review[:5])}"
        )
    if not validation.planned:
        raise SelectionError("没有可执行的条目（可能全部被覆盖或已不存在）。")
    output_dir = str(scan.get("output_dir") or Path(scan_file).resolve().parent)
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    result, outputs = execute_cleanup(
        scan,
        validation,
        output_dir,
        confirmed,
        rules_version=str(scan.get("rules_version", "")),
    )
    data = result.to_dict()
    data.update(
        {
            "ok": result.summary().get("failed", 0) == 0
            and result.summary().get("partial", 0) == 0,
            "cleanup_report": outputs["cleanup_html"],
            "cleanup_json": outputs["cleanup_json"],
            "tiers": _tier_stats(validation),
            "notes": result.notes,
            "ai_next": (
                "打开 cleanup-report.html；如 failed/partial > 0，按错误列处理（关闭占用程序/管理员重试）。"
            ),
        }
    )
    if args.json:
        _print_json(data)
    else:
        summary = result.summary()
        print(f"清理完成：{result.root}")
        print(
            f"  选中 {summary['selected']} · 成功 {summary['deleted']} · "
            f"失败/部分 {summary['failed'] + summary['partial']} · 跳过 {summary['skipped']}"
        )
        if result.plan_id:
            print(
                f"  方案：{result.plan_id} · hash {result.plan_hash[:12]}… · "
                f"opt_ins {'/'.join(result.opt_ins) or '无'}"
            )
        print(f"  释放/移入：{human_size(summary['moved_bytes'])} · 实际可用变化：{human_size(summary['volume_freed'])}")
        print(f"  报告：{outputs['cleanup_html']}")
        for item in result.items:
            if item.status in ("failed", "partial"):
                print(f"  ! {item.path}：{item.error}", file=sys.stderr)
        print()
        print("下一步：查看清理报告；回收站模式需清空回收站才会真正释放空间。")
    return EXIT_OK if data["ok"] else EXIT_FAIL


def cmd_rules(args: argparse.Namespace) -> int:
    data = load_rules(Path(args.rules)) if args.rules else load_rules()
    errors = validate_rules(data)
    if args.check:
        payload = {
            "ok": not errors,
            "count": len(data.get("rules", [])),
            "updated": data.get("updated", ""),
            "source": data.get("_source", ""),
            "errors": errors,
        }
        if args.json:
            _print_json(payload)
        else:
            print(f"rules: {payload['count']} 条 · updated {payload['updated']}")
            print(f"source: {payload['source']}")
            for e in errors:
                print(f"ERROR: {e}", file=sys.stderr)
        return EXIT_OK if not errors else EXIT_FAIL
    if args.json:
        _print_json(data)
    else:
        print(f"rules: {len(data.get('rules', []))} 条 · updated {data.get('updated', '')}")
        print(f"source: {data.get('_source', '')}")
    return EXIT_OK


# -- parser -------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="windows-disk-cleanup",
        description=(
            "扫描 Windows 磁盘/文件夹，生成可勾选的 HTML 报告；"
            "用户确认后安全删除并生成清理报告。"
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="检查 Windows/Python/PowerShell/管理员/目标盘环境")
    doctor.add_argument("--root", default="", help="要检查的目标路径（默认当前目录）")
    doctor.add_argument("--json", action="store_true", help="输出单行 JSON")

    scan = sub.add_parser("scan", help="只读扫描并生成 report.html + scan.json")
    scan.add_argument("--root", required=True, help="盘符（如 C:\\）或文件夹")
    scan.add_argument("--output-dir", default="", help="输出目录（默认 ~/disk-cleanup/<时间戳>/）")
    scan.add_argument("--min-size", type=int, default=50, metavar="MB", help="通用大目录阈值，默认 50MB")
    scan.add_argument("--listing-depth", type=int, default=3, help="通用大目录列出深度，默认 3")
    scan.add_argument("--max-entries", type=int, default=1500, help="HTML 报告最多嵌入条目，默认 1500")
    scan.add_argument("--max-seconds", type=float, default=0, help="扫描时间上限（秒），0 表示不限")
    scan.add_argument("--exclude", action="append", default=[], metavar="PATTERN", help="排除路径或名称（可重复）")
    scan.add_argument("--allow-network", action="store_true", help="允许扫描网络/未知类型驱动器")
    scan.add_argument("--rules", default="", help="自定义 rules.json（调试/维护）")
    scan.add_argument("--progress", action="store_true", help="强制在 stderr 输出进度")
    scan.add_argument("--quiet", action="store_true", help="不输出进度")
    scan.add_argument("--json", action="store_true", help="输出单行 JSON")

    inspect = sub.add_parser("inspect", help="对 review 大项做只读元数据指纹（默认不读内容）")
    inspect.add_argument("--scan", required=True, help="scan.json 路径")
    inspect.add_argument("--output", default="", help="inspect.json 输出目录（默认 scan.json 同目录）")
    inspect.add_argument("--top", type=int, default=30, help="最多检查多少个大项，默认 30")
    inspect.add_argument("--min-size", type=int, default=300, metavar="MB", help="最小目标大小，默认 300MB")
    inspect.add_argument("--include-caution", action="store_true", help="加入无规则解释的 caution 大项")
    inspect.add_argument("--read-snippets", action="store_true", help="读取 marker 文件前 4KB（内容不可信）")
    inspect.add_argument("--max-seconds", type=float, default=60, help="全局时间上限（秒），默认 60")
    inspect.add_argument("--json", action="store_true", help="输出单行摘要 JSON")

    plan = sub.add_parser("plan", help="校验 plan.json 并生成 plan-report.html + selection.plan.json")
    plan.add_argument("--scan", required=True, help="scan.json 路径")
    plan.add_argument("--plan", required=True, help="Agent 编写的 plan.json 路径")
    plan.add_argument("--inspect", default="", help="可选 inspect.json 路径")
    plan.add_argument("--plan-id", default="", help="要激活的方案 id（默认 recommended）")
    plan.add_argument("--output-dir", default="", help="输出目录（默认 scan.json 同目录）")
    plan.add_argument("--mode", choices=["recycle", "permanent"], default="recycle", help="默认删除方式")
    plan.add_argument("--include-caution", action="store_true", help="把谨慎项加入默认选择")
    plan.add_argument("--include-review", action="store_true", help="把待定项加入选择（执行仍需 --allow-review）")
    plan.add_argument("--check", action="store_true", help="只校验，不写报告/选择文件")
    plan.add_argument("--json", action="store_true", help="输出单行 JSON")

    delete = sub.add_parser("delete", help="校验选择并删除（默认只预演，--yes 才执行）")
    delete.add_argument("--selection", required=True, help="从报告页复制的选择 JSON 文件")
    delete.add_argument("--scan", default=None, help="scan.json 路径（默认从选择 JSON/同目录推断）")
    delete.add_argument("--plan", default=None, help="schema 3 的 plan.json（默认按选择文件推断）")
    delete.add_argument("--mode", choices=["recycle", "permanent"], default=None, help="覆盖选择 JSON 的删除方式")
    delete.add_argument("--dry-run", action="store_true", help="只校验与预演（默认行为）")
    delete.add_argument("--yes", action="store_true", help="确认执行删除")
    delete.add_argument("--confirm", action="store_true", help="用户已在聊天中明确确认（替代报告页确认框）")
    delete.add_argument("--allow-review", action="store_true", help="允许删除 recommendation=review 的待确认项")
    delete.add_argument("--json", action="store_true", help="输出单行 JSON")

    rules = sub.add_parser("rules", help="查看/校验内置规则库")
    rules.add_argument("--rules", default="", help="自定义 rules.json")
    rules.add_argument("--check", action="store_true", help="校验规则字段与 id 唯一性")
    rules.add_argument("--json", action="store_true", help="输出 JSON")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "json", False))
    try:
        if args.command == "doctor":
            return cmd_doctor(args)
        if args.command == "scan":
            return cmd_scan(args)
        if args.command == "inspect":
            return cmd_inspect(args)
        if args.command == "plan":
            return cmd_plan(args)
        if args.command == "delete":
            return cmd_delete(args)
        if args.command == "rules":
            return cmd_rules(args)
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    except UsageError as exc:
        _print_error(exc, as_json, "usage")
        return EXIT_USAGE
    except SelectionError as exc:
        _print_error(exc, as_json, "selection")
        return EXIT_USAGE
    except ScanError as exc:
        _print_error(exc, as_json, "scan")
        return EXIT_FAIL
    except CleanupError as exc:
        _print_error(exc, as_json, "cleanup")
        return EXIT_FAIL
    except KeyboardInterrupt:
        _print_error(RuntimeError("用户中断"), as_json, "interrupted")
        return 130
    except OSError as exc:
        _print_error(exc, as_json, "io")
        return EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
