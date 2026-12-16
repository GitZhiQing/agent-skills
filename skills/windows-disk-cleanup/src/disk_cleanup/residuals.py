"""Read-only application residual discovery.

The collector deliberately stops at evidence: it never deletes files, never
executes uninstall commands or ``.reg`` files, and never opens file contents.
PowerShell is used only for registry, Appx and process metadata.  Filesystem
checks use ``os.scandir``/``stat`` and can be constrained with ``roots``.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from disk_cleanup.safety import sensitive_reason
from disk_cleanup.winutil import (
    display_path,
    fs_path,
    is_reparse_entry,
    is_reparse_path,
    iso_from_timestamp,
    is_subpath,
    normalize,
)

RESIDUAL_SCHEMA = 1

_POWERSHELL_TIMEOUT = 20
_FILESYSTEM_TIMEOUT = 15.0
_MAX_DEPTH = 6
_MAX_ENTRIES = 200_000
_MAX_SIZE_FILES = 200_000

_CONFIDENCE_RANK = {"low": 1, "medium": 2, "high": 3}
_KNOWN_DIR_SUFFIXES = {
    "files",
    "data",
    "cache",
    "caches",
    "log",
    "logs",
    "crashdumps",
    "backup",
    "old",
    "temp",
}
_EXECUTABLE_SUFFIXES = {".exe", ".com", ".bat", ".cmd", ".msi"}
_SHORTCUT_SUFFIXES = {".lnk", ".url"}
_TOKEN_SPLIT_RE = re.compile(r"[\s_\-./\\:()\[\]{}]+")
_EXE_IN_TEXT_RE = re.compile(
    r"(?i)([a-z0-9_.()\- ]+\.(?:exe|com|bat|cmd|msi))"
)

_POWERSHELL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$result = [ordered]@{}

try {
  $registryPaths = @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall',
    'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall',
    'HKCU:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall'
  )
  $registry = @()
  foreach ($registryPath in $registryPaths) {
    if (Test-Path -LiteralPath $registryPath) {
      foreach ($key in Get-ChildItem -LiteralPath $registryPath -ErrorAction SilentlyContinue) {
        $item = Get-ItemProperty -LiteralPath $key.PSPath -ErrorAction SilentlyContinue
        if ($null -ne $item -and $item.DisplayName) {
          $registry += [pscustomobject]@{
            key_path = $registryPath + '\' + $key.PSChildName
            display_name = [string]$item.DisplayName
            publisher = [string]$item.Publisher
            install_location = [string]$item.InstallLocation
            display_icon = [string]$item.DisplayIcon
            uninstall_string = [string]$item.UninstallString
          }
        }
      }
    }
  }
  $result.registry = @($registry)
} catch {
  $result.registry_error = $_.Exception.Message
}

try {
  $appx = @()
  foreach ($package in @(Get-AppxPackage -ErrorAction Stop)) {
    $appx += [pscustomobject]@{
      name = [string]$package.Name
      package_full_name = [string]$package.PackageFullName
      package_family_name = [string]$package.PackageFamilyName
      publisher = [string]$package.Publisher
      install_location = [string]$package.InstallLocation
    }
  }
  $result.appx = @($appx)
} catch {
  $result.appx_error = $_.Exception.Message
}

try {
  $allUsers = @()
  foreach ($package in @(Get-AppxPackage -AllUsers -ErrorAction Stop)) {
    $allUsers += [pscustomobject]@{
      name = [string]$package.Name
      package_full_name = [string]$package.PackageFullName
      package_family_name = [string]$package.PackageFamilyName
      publisher = [string]$package.Publisher
      install_location = [string]$package.InstallLocation
    }
  }
  $result.appx_allusers = @($allUsers)
} catch {
  $result.appx_allusers_error = $_.Exception.Message
}

try {
  $processes = @()
  foreach ($process in @(Get-Process -ErrorAction Stop)) {
    $processes += [pscustomobject]@{
      name = [string]$process.ProcessName
      path = [string]$process.Path
      pid = [int]$process.Id
    }
  }
  $result.processes = @($processes)
} catch {
  $result.processes_error = $_.Exception.Message
}

$result | ConvertTo-Json -Depth 5 -Compress
"""


def _run_powershell(script: str, timeout: int = _POWERSHELL_TIMEOUT) -> Tuple[int, str, str]:
    """Run a fixed read-only PowerShell command.

    Kept as a small seam so tests can inject a fake runner without touching the
    host registry or process list.  User input is never interpolated into the
    command; matching is done in Python after JSON metadata is returned.
    """

    executable = shutil.which("powershell") or shutil.which("pwsh")
    if not executable:
        return 127, "", "PowerShell 不可用（找不到 powershell 或 pwsh）"
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    command = [
        executable,
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-EncodedCommand",
        encoded,
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "PowerShell 超时（%ss）" % timeout
    except OSError as exc:
        return 126, "", "PowerShell 启动失败：%s" % exc


def _parse_json(text: str) -> Optional[Any]:
    cleaned = (text or "").strip().lstrip("\ufeff")
    if not cleaned:
        return None
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                return None
    return None


def _query_strings(app_query: Union[str, Sequence[str]]) -> List[str]:
    if isinstance(app_query, str):
        raw: Iterable[Any] = [app_query]
    elif isinstance(app_query, Sequence):
        raw = app_query
    else:
        raw = [app_query]
    values: List[str] = []
    for value in raw:
        text = str(value).strip()
        if not text:
            continue
        for part in re.split(r"[,;\r\n]+", text):
            part = part.strip()
            if part:
                values.append(part)
    return values


def _tokens(value: Any) -> List[str]:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    return [token for token in _TOKEN_SPLIT_RE.split(text) if token]


def _phrase_key(value: Any) -> str:
    return " ".join(_tokens(value))


def _phrase_matches(value: Any, alias: str) -> bool:
    haystack = _phrase_key(value)
    needle = _phrase_key(alias)
    if not haystack or not needle:
        return False
    return haystack == needle or (" " + needle + " ") in (" " + haystack + " ")


def _basename(value: Any) -> str:
    text = str(value or "").strip().strip('"').replace("\\", "/")
    return text.rsplit("/", 1)[-1]


def _name_matches(name: str, alias: str, is_dir: bool) -> bool:
    """Match exact names and a few well-known residual directory suffixes.

    Token/phrase matching avoids the common false positive where query ``Foo``
    matches unrelated ``FooBar`` or ``NotFoo``.  Executable queries also match
    crash dumps such as ``foo.exe.123.dmp``.
    """

    alias = alias.strip()
    if not alias:
        return False
    name_key = _phrase_key(name)
    alias_key = _phrase_key(alias)
    if not name_key or not alias_key:
        return False
    if name_key == alias_key:
        return True

    name_raw = unicodedata.normalize("NFKC", name).casefold().strip()
    alias_raw = unicodedata.normalize("NFKC", alias).casefold().strip()
    alias_suffix = os.path.splitext(alias_raw)[1]
    name_suffix = os.path.splitext(name_raw)[1]
    if alias_suffix in _EXECUTABLE_SUFFIXES:
        return name_key.startswith(alias_key + " ")

    if not is_dir:
        if name_suffix in (_EXECUTABLE_SUFFIXES | _SHORTCUT_SUFFIXES):
            stem = _phrase_key(os.path.splitext(name_raw)[0])
            return stem == alias_key
        return False

    name_tokens = name_key.split()
    alias_tokens = alias_key.split()
    if len(name_tokens) <= len(alias_tokens):
        return False
    if name_tokens[: len(alias_tokens)] != alias_tokens:
        return False
    return all(token in _KNOWN_DIR_SUFFIXES for token in name_tokens[len(alias_tokens) :])


def _text_has_executable(value: Any, alias: str) -> bool:
    for match in _EXE_IN_TEXT_RE.findall(str(value or "")):
        if _name_matches(_basename(match), alias, False):
            return True
    return False


def _registry_confidence(item: Dict[str, Any], aliases: Sequence[str]) -> Optional[str]:
    strong = [
        item.get("display_name"),
        item.get("publisher"),
    ]
    weak = [
        item.get("install_location"),
        item.get("display_icon"),
        item.get("uninstall_string"),
    ]
    for alias in aliases:
        if any(_phrase_matches(value, alias) for value in strong):
            return "high"
        if any(_phrase_matches(value, alias) for value in weak):
            return "medium"
        if any(_text_has_executable(value, alias) for value in weak):
            return "medium"
    return None


def _appx_confidence(item: Dict[str, Any], aliases: Sequence[str]) -> Optional[str]:
    strong = [
        item.get("name"),
        item.get("package_full_name"),
        item.get("package_family_name"),
        item.get("publisher"),
    ]
    for alias in aliases:
        if any(_phrase_matches(value, alias) for value in strong):
            return "high"
        location = item.get("install_location")
        if location and (_phrase_matches(_basename(location), alias) or _text_has_executable(location, alias)):
            return "medium"
    return None


def _process_confidence(item: Dict[str, Any], aliases: Sequence[str]) -> Optional[str]:
    name = str(item.get("name") or "")
    path = str(item.get("path") or "")
    for alias in aliases:
        if _phrase_matches(name, alias) or _phrase_matches(_basename(path), alias):
            return "high"
        alias_raw = unicodedata.normalize("NFKC", alias).casefold().strip()
        if os.path.splitext(alias_raw)[1] in _EXECUTABLE_SUFFIXES:
            stem = os.path.splitext(alias_raw)[0]
            if _phrase_matches(name, stem):
                return "high"
        if _text_has_executable(path, alias):
            return "high"
    return None


def _source_for_registry(path: str) -> str:
    return "registry_hklm" if path.upper().startswith("HKLM") else "registry_hkcu"


def _source_for_path(path: str) -> str:
    normalized = normalize(path)
    if "crashdumps" in normalized:
        return "crashdumps"
    if "start menu" in normalized or "quick launch" in normalized:
        return "start_menu"
    if "program files" in normalized or "\\local\\programs" in normalized:
        return "install_dir"
    if "\\appdata\\" in normalized or normalized.endswith("\\appdata"):
        return "appdata"
    return "filesystem"


def _safe_stat(path: str) -> Optional[os.stat_result]:
    try:
        return os.stat(fs_path(path), follow_symlinks=False)
    except OSError:
        return None


def _match_dict(
    path: str,
    kind: str,
    source: str,
    confidence: str,
    *,
    size: Optional[int] = None,
    mtime: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "path": display_path(str(path)),
        "kind": kind,
        "source": source,
        "confidence": confidence,
        "size": size,
        "mtime": mtime,
    }


def _add_match(
    matches: List[Dict[str, Any]],
    seen: set,
    match: Dict[str, Any],
) -> None:
    path = str(match.get("path") or "")
    kind = str(match.get("kind") or "")
    source = str(match.get("source") or "")
    key = (normalize(path), kind, source)
    previous = seen.get(key)
    if previous is not None:
        old = matches[previous]
        if _CONFIDENCE_RANK.get(match["confidence"], 0) > _CONFIDENCE_RANK.get(old["confidence"], 0):
            matches[previous] = match
        return
    seen[key] = len(matches)
    matches.append(match)


def _env_path(name: str, fallback: str = "") -> str:
    return os.environ.get(name) or fallback


def _default_roots() -> List[str]:
    system_drive = _env_path("SystemDrive", "C:").rstrip("\\") + "\\"
    user_profile = _env_path("USERPROFILE", os.path.join(system_drive, "Users", "Default"))
    local = _env_path("LOCALAPPDATA", os.path.join(user_profile, "AppData", "Local"))
    roaming = _env_path("APPDATA", os.path.join(user_profile, "AppData", "Roaming"))
    local_low = os.path.join(os.path.dirname(local), "LocalLow")

    program_data = _env_path("ProgramData", os.path.join(system_drive, "ProgramData"))
    values: List[str] = []
    for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        value = os.environ.get(name)
        if value:
            values.append(value)
    values.extend(
        [
            os.path.join(system_drive, "Program Files"),
            os.path.join(system_drive, "Program Files (x86)"),
            local,
            roaming,
            local_low,
            os.path.join(program_data, "Microsoft", "Windows", "Start Menu", "Programs"),
        ]
    )
    return values


def _normalize_roots(roots: Optional[Union[str, os.PathLike, Sequence[Union[str, os.PathLike]]]]) -> List[str]:
    if roots is None:
        return _default_roots()
    if isinstance(roots, (str, os.PathLike)):
        raw: Sequence[Union[str, os.PathLike]] = [roots]
    else:
        raw = roots
    return [os.path.abspath(display_path(os.fspath(value))) for value in raw if str(value).strip()]


def _unique_roots(roots: Sequence[str]) -> List[str]:
    unique: List[str] = []
    seen = set()
    for root in sorted(roots, key=lambda value: (len(normalize(value)), normalize(value))):
        key = normalize(root)
        if key in seen:
            continue
        if any(is_subpath(root, parent) for parent in unique):
            continue
        seen.add(key)
        unique.append(root)
    return unique


def _directory_size(
    path: str,
    deadline: float,
    state: Dict[str, Any],
) -> Optional[int]:
    total = 0
    stack = [path]
    files = 0
    while stack:
        if time.monotonic() > deadline or files >= _MAX_SIZE_FILES:
            state["size_truncated"] = True
            return None
        directory = stack.pop()
        try:
            with os.scandir(fs_path(directory)) as iterator:
                entries = list(iterator)
        except OSError:
            return None
        for entry in entries:
            if time.monotonic() > deadline or files >= _MAX_SIZE_FILES:
                state["size_truncated"] = True
                return None
            try:
                if is_reparse_entry(entry):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                    continue
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            files += 1
            total += max(0, int(stat.st_size))
    return total


def _scan_filesystem(
    roots: Sequence[str],
    aliases: Sequence[str],
    matches: List[Dict[str, Any]],
    seen: dict,
    errors: List[Dict[str, str]],
    limitations: List[str],
    explicit_roots: bool,
) -> None:
    if not roots:
        limitations.append("未提供文件系统搜索根目录，文件系统检查已跳过。")
        return

    deadline = time.monotonic() + _FILESYSTEM_TIMEOUT
    state: Dict[str, Any] = {"entries": 0, "truncated": False, "size_truncated": False}

    def add_path(path: str, is_dir: bool, confidence: str, stat: Optional[os.stat_result]) -> None:
        source = _source_for_path(path)
        if source == "filesystem":
            confidence = "low"
        size: Optional[int] = None
        if stat is not None:
            if is_dir:
                size = _directory_size(path, deadline, state)
            else:
                size = max(0, int(stat.st_size))
        mtime = iso_from_timestamp(stat.st_mtime) if stat is not None else None
        _add_match(
            matches,
            seen,
            _match_dict(
                path,
                "dir" if is_dir else "file",
                source,
                confidence,
                size=size,
                mtime=mtime,
            ),
        )

    def walk(directory: str, depth: int) -> None:
        if state["truncated"]:
            return
        if time.monotonic() > deadline:
            state["truncated"] = True
            return
        if depth > _MAX_DEPTH:
            state["truncated"] = True
            return
        try:
            with os.scandir(fs_path(directory)) as iterator:
                entries = list(iterator)
        except OSError as exc:
            if explicit_roots:
                errors.append({"source": "filesystem", "path": display_path(directory), "error": str(exc)})
            return

        for entry in entries:
            if state["truncated"]:
                return
            if time.monotonic() > deadline or state["entries"] >= _MAX_ENTRIES:
                state["truncated"] = True
                return
            state["entries"] += 1
            try:
                if is_reparse_entry(entry):
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue

            path = entry.path
            matched = any(_name_matches(entry.name, alias, is_dir) for alias in aliases)
            if matched:
                try:
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    stat = None
                add_path(path, is_dir, "medium", stat)
                if is_dir:
                    continue

            if is_dir and depth < _MAX_DEPTH:
                if sensitive_reason(path):
                    continue
                walk(path, depth + 1)

    for root in _unique_roots(roots):
        if state["truncated"]:
            break
        if is_reparse_path(root):
            limitations.append("已跳过 reparse point 根目录：%s" % display_path(root))
            continue
        try:
            stat = os.stat(fs_path(root), follow_symlinks=False)
        except OSError as exc:
            if explicit_roots:
                errors.append({"source": "filesystem", "path": display_path(root), "error": str(exc)})
            continue
        is_dir = os.path.isdir(fs_path(root))
        if any(_name_matches(os.path.basename(root), alias, is_dir) for alias in aliases):
            add_path(root, is_dir, "medium", stat)
            continue
        if is_dir:
            walk(root, 0)

    if state["truncated"]:
        limitations.append(
            "文件系统搜索达到深度、条目或时间上限，结果可能不完整。"
        )
    if state["size_truncated"]:
        limitations.append("至少一个匹配目录的大小未完整统计，size 设为 null。")


def _collect_system_data(
    errors: List[Dict[str, str]],
    limitations: List[str],
) -> Dict[str, Any]:
    code, out, err = _run_powershell(_POWERSHELL_SCRIPT, _POWERSHELL_TIMEOUT)
    if code != 0:
        message = (err or out or "PowerShell 返回退出码 %s" % code).strip()
        errors.append({"source": "powershell", "path": "", "error": message})
        if code == 127:
            limitations.append("PowerShell 不可用，注册表、Appx 与运行进程检查已降级为跳过。")
        elif code == 124:
            limitations.append("PowerShell 超时，注册表、Appx 与运行进程检查已降级为跳过。")
        else:
            limitations.append("PowerShell 检查失败，注册表、Appx 与运行进程检查已降级为跳过。")
        return {}

    data = _parse_json(out)
    if not isinstance(data, dict):
        message = (err or "PowerShell 未返回有效 JSON").strip()
        errors.append({"source": "powershell", "path": "", "error": message})
        limitations.append("PowerShell 输出不可解析，注册表、Appx 与运行进程检查已降级为跳过。")
        return {}

    for key, source in (
        ("registry_error", "registry"),
        ("appx_error", "appx"),
        ("appx_allusers_error", "appx_allusers"),
        ("processes_error", "process"),
    ):
        message = data.get(key)
        if message:
            errors.append({"source": source, "path": "", "error": str(message)})
            if key == "appx_allusers_error":
                limitations.append("当前权限无法枚举所有用户的 Appx 包，仅检查当前用户 Appx。")
            else:
                limitations.append("PowerShell 的 %s 检查失败，其他检查继续。" % source)
    return data


def _add_system_matches(
    data: Dict[str, Any],
    aliases: Sequence[str],
    matches: List[Dict[str, Any]],
    seen: dict,
) -> None:
    for item in data.get("registry") or []:
        if not isinstance(item, dict):
            continue
        confidence = _registry_confidence(item, aliases)
        path = str(item.get("key_path") or "").strip()
        if confidence and path:
            _add_match(
                matches,
                seen,
                _match_dict(path, "registry", _source_for_registry(path), confidence),
            )

    appx_items: List[Dict[str, Any]] = []
    for key in ("appx", "appx_allusers"):
        value = data.get(key) or []
        if isinstance(value, list):
            appx_items.extend(item for item in value if isinstance(item, dict))
    for item in appx_items:
        confidence = _appx_confidence(item, aliases)
        if not confidence:
            continue
        path = str(item.get("install_location") or item.get("package_full_name") or item.get("name") or "").strip()
        if path:
            _add_match(matches, seen, _match_dict(path, "appx", "appx", confidence))

    for item in data.get("processes") or []:
        if not isinstance(item, dict):
            continue
        confidence = _process_confidence(item, aliases)
        if not confidence:
            continue
        path = str(item.get("path") or item.get("name") or "").strip()
        if path:
            _add_match(matches, seen, _match_dict(path, "process", "process", confidence))


def _summary(matches: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    by_source: Dict[str, int] = {}
    by_confidence: Dict[str, int] = {}
    by_kind: Dict[str, int] = {}
    total_size = 0
    size_known = 0
    for match in matches:
        source = str(match.get("source") or "")
        confidence = str(match.get("confidence") or "")
        kind = str(match.get("kind") or "")
        by_source[source] = by_source.get(source, 0) + 1
        by_confidence[confidence] = by_confidence.get(confidence, 0) + 1
        by_kind[kind] = by_kind.get(kind, 0) + 1
        size = match.get("size")
        if isinstance(size, int):
            total_size += size
            size_known += 1
    return {
        "total": len(matches),
        "match_count": len(matches),
        "total_size": total_size,
        "size_known": size_known,
        "by_source": by_source,
        "by_confidence": by_confidence,
        "by_kind": by_kind,
    }


def collect_residuals(
    app_query: Union[str, Sequence[str]],
    roots: Optional[Union[str, os.PathLike, Sequence[Union[str, os.PathLike]]]] = None,
) -> Dict[str, Any]:
    """Collect read-only evidence of residuals for one or more app identifiers.

    ``app_query`` may be a Chinese/English name, publisher, executable file
    name, or a sequence of those identifiers.  ``roots`` restricts filesystem
    traversal; registry, Appx and process metadata checks are independent.
    """

    matches: List[Dict[str, Any]] = []
    seen: dict = {}
    errors: List[Dict[str, str]] = []
    limitations: List[str] = [
        "只读扫描：不删除内容，不执行卸载命令或 .reg 文件，也不读取文件内容。",
        "注册表卸载项、Appx 与运行进程只作为残留证据，不代表可以安全删除。",
    ]

    aliases = _query_strings(app_query)
    if not aliases:
        errors.append({"source": "input", "path": "", "error": "app_query 不能为空"})
        aliases = []

    if aliases:
        data = _collect_system_data(errors, limitations)
        _add_system_matches(data, aliases, matches, seen)
        normalized_roots = _normalize_roots(roots)
        _scan_filesystem(
            normalized_roots,
            aliases,
            matches,
            seen,
            errors,
            limitations,
            explicit_roots=roots is not None,
        )
    else:
        limitations.append("缺少有效应用标识，系统与文件系统检查已跳过。")

    matches.sort(
        key=lambda item: (
            -_CONFIDENCE_RANK.get(str(item.get("confidence")), 0),
            str(item.get("source")),
            str(item.get("path")).casefold(),
        )
    )
    return {
        "schema": RESIDUAL_SCHEMA,
        "app_query": app_query if isinstance(app_query, str) else list(app_query),
        "matches": matches,
        "summary": _summary(matches),
        "errors": errors,
        "limitations": limitations,
    }
