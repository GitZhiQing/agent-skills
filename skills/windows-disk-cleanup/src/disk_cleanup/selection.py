"""Path-first Selection v4 and Approval v1."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

from disk_cleanup.safety import protected_reason, sensitive_reason
from disk_cleanup.winutil import display_path, fs_path, is_reparse_path, is_subpath, normalize

SELECTION_V4_SCHEMA = 4
APPROVAL_SCHEMA = 1
SCAN_V2_SCHEMA = 2


class SelectionError(Exception):
    pass


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_bytes(_canonical_bytes(value))


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_scan_v2(path: str) -> Dict[str, Any]:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SelectionError(f"读取 scan.json 失败：{exc}") from exc
    if not isinstance(data, dict) or int(data.get("schema") or 0) != SCAN_V2_SCHEMA:
        raise SelectionError("只接受 Scan v2；旧扫描文件已停止支持，请重新扫描。")
    if not data.get("scan_id") or not data.get("root"):
        raise SelectionError("Scan v2 缺少 scan_id 或 root。")
    return data


def scan_fingerprint(scan: Dict[str, Any]) -> str:
    return sha256_json(scan)


def fingerprint_path(path: str, max_files: int = 200000) -> Dict[str, Any]:
    root = os.path.abspath(display_path(path))
    digest = hashlib.sha256()
    files = 0
    dirs = 0
    total = 0
    truncated = False
    try:
        root_stat = os.stat(fs_path(root), follow_symlinks=False)
    except OSError as exc:
        return {"sha256": "", "files": 0, "dirs": 0, "bytes": 0, "truncated": True, "error": str(exc)}
    digest.update(f"root|{root_stat.st_mode}|{root_stat.st_size}|{root_stat.st_mtime_ns}|{root_stat.st_ctime_ns}".encode())
    if os.path.isdir(fs_path(root)):
        for base, dirnames, filenames in os.walk(fs_path(root), topdown=True, followlinks=False):
            rel_base = os.path.relpath(base, fs_path(root))
            dirnames[:] = sorted(d for d in dirnames if not os.path.islink(os.path.join(base, d)))
            for name in list(dirnames):
                p = os.path.join(base, name)
                try:
                    st = os.stat(p, follow_symlinks=False)
                except OSError:
                    truncated = True
                    dirnames.remove(name)
                    continue
                dirs += 1
                rel = os.path.normpath(os.path.join(rel_base, name)).encode("utf-8", "replace")
                digest.update(b"D|" + rel + b"|" + str(st.st_mtime_ns).encode())
            for name in sorted(filenames):
                p = os.path.join(base, name)
                try:
                    st = os.stat(p, follow_symlinks=False)
                except OSError:
                    truncated = True
                    continue
                files += 1
                total += st.st_size
                rel = os.path.normpath(os.path.join(rel_base, name)).encode("utf-8", "replace")
                digest.update(b"F|" + rel + b"|" + str(st.st_size).encode() + b"|" + str(st.st_mtime_ns).encode())
                if files > max_files:
                    truncated = True
                    break
            if truncated:
                break
    else:
        files = 1
        total = root_stat.st_size
        digest.update(b"F|" + str(root_stat.st_size).encode() + b"|" + str(root_stat.st_mtime_ns).encode())
    return {"sha256": digest.hexdigest(), "files": files, "dirs": dirs, "bytes": total, "truncated": truncated}


def _entry_map(scan: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {normalize(str(entry.get("path", ""))): entry for entry in scan.get("entries", []) if entry.get("path")}


def create_selection(scan_files: List[str], targets: List[str], output_path: str) -> Dict[str, Any]:
    if not scan_files:
        raise SelectionError("至少需要一个 Scan v2 文件。")
    if not targets:
        raise SelectionError("至少选择一个路径。")
    scans = [load_scan_v2(path) for path in scan_files]
    scan_refs = []
    entries: Dict[str, tuple[Dict[str, Any], Dict[str, Any], str]] = {}
    for scan_path, scan in zip(scan_files, scans):
        ref = {
            "scan_file": str(Path(scan_path).resolve()),
            "scan_id": str(scan["scan_id"]),
            "scan_fingerprint": scan_fingerprint(scan),
            "root": str(scan["root"]),
        }
        scan_refs.append(ref)
        for key, entry in _entry_map(scan).items():
            entries.setdefault(key, (entry, scan, ref["scan_file"]))
    items = []
    invalid = []
    for target in targets:
        found = entries.get(normalize(target))
        if not found:
            invalid.append({"path": target, "reason": "不在任何 Scan v2 结果中"})
            continue
        entry, scan, scan_file = found
        if not entry.get("selectable") or entry.get("recommendation") == "keep":
            invalid.append({"path": target, "reason": "扫描标记为不可删除"})
            continue
        reason = protected_reason(target) or sensitive_reason(target)
        if reason:
            invalid.append({"path": target, "reason": reason})
            continue
        if is_reparse_path(target):
            invalid.append({"path": target, "reason": "符号链接/目录联接不能删除"})
            continue
        fp = fingerprint_path(target)
        if fp["truncated"]:
            invalid.append({"path": target, "reason": "路径指纹不完整，拒绝生成选择"})
            continue
        items.append({
            "path": str(entry["path"]),
            "scan_file": scan_file,
            "size": int(entry.get("size") or 0),
            "files": int(entry.get("files") or 0),
            "mtime": entry.get("mtime"),
            "ctime": entry.get("ctime"),
            "recommendation": entry.get("recommendation"),
            "rule_id": entry.get("rule_id"),
            "title": entry.get("title") or entry.get("name") or os.path.basename(target),
            "fingerprint": fp["sha256"],
            "fingerprint_files": fp["files"],
            "fingerprint_bytes": fp["bytes"],
            "evidence": [f"Scan v2 {scan['scan_id']}；规则 {entry.get('rule_id') or 'generic'}；用户指定路径。"],
        })
    if invalid:
        raise SelectionError("选择包含无效路径：" + "；".join(f"{x['path']}（{x['reason']}）" for x in invalid[:5]))
    items.sort(key=lambda item: (len(normalize(item["path"])), normalize(item["path"])))
    deduped = []
    covered = []
    for item in items:
        key = normalize(item["path"])
        parent = next((p for p in deduped if is_subpath(key, normalize(p["path"]))), None)
        if parent:
            covered.append({"path": item["path"], "covered_by": parent["path"]})
        else:
            deduped.append(item)
    core = {"scans": scan_refs, "items": deduped, "covered": covered}
    selection = {
        "schema": SELECTION_V4_SCHEMA,
        "selection_id": datetime.now().strftime("%Y%m%d-%H%M%S-") + os.urandom(4).hex(),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        **core,
        "selection_hash": sha256_json(core),
    }
    atomic_write_json(Path(output_path), selection)
    return selection


def validate_selection_v4(selection_path: str) -> Dict[str, Any]:
    p = Path(selection_path)
    try:
        selection = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SelectionError(f"读取 selection 失败：{exc}") from exc
    if int(selection.get("schema") or 0) != SELECTION_V4_SCHEMA:
        raise SelectionError("只接受 Selection v4。")
    core = {key: selection.get(key) for key in ("scans", "items", "covered")}
    if selection.get("selection_hash") != sha256_json(core):
        raise SelectionError("selection_hash 不匹配，选择文件已被修改。")
    scans = {}
    for ref in selection.get("scans", []):
        scan = load_scan_v2(ref["scan_file"])
        if scan_fingerprint(scan) != ref.get("scan_fingerprint"):
            raise SelectionError(f"扫描文件已变化：{ref['scan_file']}")
        scans[ref["scan_id"]] = scan
    planned = []
    invalid = []
    missing = []
    for item in selection.get("items", []):
        path = item["path"]
        reason = protected_reason(path) or sensitive_reason(path)
        if reason:
            invalid.append({"path": path, "reason": reason})
            continue
        if is_reparse_path(path):
            invalid.append({"path": path, "reason": "符号链接/目录联接不能删除"})
            continue
        if not os.path.exists(path):
            missing.append({"path": path, "reason": "当前已不存在"})
            continue
        current = fingerprint_path(path)
        if current["truncated"] or current["sha256"] != item.get("fingerprint"):
            invalid.append({"path": path, "reason": "路径内容在批准前已变化，请重扫"})
            continue
        planned.append({**item, "mode": "recycle"})
    if invalid:
        raise SelectionError("选择校验失败：" + "；".join(f"{x['path']}（{x['reason']}）" for x in invalid[:5]))
    return {
        "selection": selection,
        "planned": planned,
        "invalid": invalid,
        "missing": missing,
        "covered": selection.get("covered") or [],
        "estimated_bytes": sum(int(item.get("size") or 0) for item in planned),
    }


def create_approval(selection_path: str, approved_paths: List[str], output_path: str, source: str = "chat") -> Dict[str, Any]:
    selection = json.loads(Path(selection_path).read_text(encoding="utf-8-sig"))
    if int(selection.get("schema") or 0) != SELECTION_V4_SCHEMA:
        raise SelectionError("只接受 Selection v4。")
    allowed = {normalize(item["path"]) for item in selection.get("items", [])}
    requested = {normalize(path) for path in approved_paths}
    outside = sorted(requested - allowed)
    if outside:
        raise SelectionError("批准包含选择外路径：" + "；".join(outside[:5]))
    if not requested:
        raise SelectionError("批准路径不能为空。")
    approval = {
        "schema": APPROVAL_SCHEMA,
        "selection_file": str(Path(selection_path).resolve()),
        "selection_hash": selection["selection_hash"],
        "approved_paths": sorted(approved_paths),
        "approved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": source,
        "confirmed": True,
    }
    atomic_write_json(Path(output_path), approval)
    return approval
