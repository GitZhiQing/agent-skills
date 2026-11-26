"""Independent deletion guard.

The scan report already marks protected items as non-selectable, but the
cleaner re-checks every path against this module.  A forged/edited scan.json
therefore still cannot delete Windows, Program Files, user profiles, credential
directories, or a drive root.
"""

from __future__ import annotations

import os
from typing import List, Optional, Tuple

from disk_cleanup.winutil import is_subpath, normalize, volume_root

_PROTECTED_BASENAMES = {
    ".git",
    ".ssh",
    ".gnupg",
    ".aws",
    ".azure",
    ".kube",
    ".docker",
}

_SYSTEM_FILES = {
    "pagefile.sys",
    "hiberfil.sys",
    "swapfile.sys",
    "dumpstack.log.tmp",
}

_USER_DATA_NAMES = {
    "desktop",
    "documents",
    "pictures",
    "videos",
    "music",
    "onedrive",
    "favorites",
    "saved games",
    "contacts",
    "links",
    "searches",
}

# Read-only sensitivity hints used by inspect/plan.  These never weaken
# protected_reason(); they only keep credentials and personal data out of an
# automatically generated cleanup plan.
_SENSITIVE_BASENAMES = {
    ".ssh",
    ".gnupg",
    ".aws",
    ".azure",
    ".kube",
    ".docker",
    ".password-store",
    "login data",
    "cookies",
    "web data",
    "local state",
    "key4.db",
    "logins.json",
    "signons.sqlite",
    "cert9.db",
    "wallet.dat",
    "tdata",
    "credentials",
    "vault",
    "systemcertificates",
    "local storage",
    "session storage",
    "indexeddb",
    "bookmarks",
    "bookmarks.bak",
    "history",
    "history-journal",
    "favicons",
    "top sites",
    "visited links",
    "current session",
    "last session",
    "current tabs",
    "last tabs",
    "preferences",
    "secure preferences",
    "prefs.js",
    "places.sqlite",
    "cookies.sqlite",
    "formhistory.sqlite",
    "downloads.sqlite",
    "permissions.sqlite",
    "content-prefs.sqlite",
    "msgstore.db",
    "wa.db",
    "telegram desktop",
}
_SENSITIVE_DIR_PARTS = {
    "wechat files",
    "xwechat_files",
    "tencent files",
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "dashlane",
    "enpass",
}
_CREDENTIAL_SEQUENCES = (
    ("microsoft", "credentials"),
    ("microsoft", "protect"),
    ("microsoft", "vault"),
    ("microsoft", "systemcertificates"),
    ("microsoft", "crypto"),
    (".config", "gh"),
    (".config", "gcloud"),
    (".config", "hub"),
)
_BROWSER_PROFILE_ROOTS = (
    ("google", "chrome", "user data"),
    ("microsoft", "edge", "user data"),
    ("bravesoftware", "brave-browser", "user data"),
    ("vivaldi", "user data"),
    ("yandex", "yandexbrowser", "user data"),
)
_OPERA_PROFILE_ROOTS = (
    ("opera software", "opera stable"),
    ("opera software", "opera gx stable"),
    ("opera software", "opera beta"),
    ("opera software", "opera developer"),
)
_GECKO_PROFILE_ROOTS = (
    ("mozilla", "firefox", "profiles"),
    ("thunderbird", "profiles"),
)
_BROWSER_SENSITIVE_SEGMENTS = {
    "network",
    "local storage",
    "session storage",
    "indexeddb",
    "extensions",
    "web applications",
    "sync data",
    "platform notifications",
    "extension state",
    "local extension settings",
    "sync extension settings",
    "managed extension settings",
    "bookmarks",
    "history",
    "favicons",
    "top sites",
    "visited links",
    "shortcuts",
    "current session",
    "last session",
    "current tabs",
    "last tabs",
    "preferences",
    "secure preferences",
}
_GECKO_SENSITIVE_SEGMENTS = {
    "bookmarkbackups",
    "sessionstore-backups",
    "prefs.js",
    "places.sqlite",
    "cookies.sqlite",
    "formhistory.sqlite",
    "downloads.sqlite",
    "permissions.sqlite",
    "content-prefs.sqlite",
    "key4.db",
    "cert9.db",
    "logins.json",
}


def _env(name: str, fallback: str) -> str:
    value = os.environ.get(name)
    return value if value else fallback


def _systemdrive() -> str:
    return _env("SystemDrive", "C:").rstrip("\\") + "\\"


def _windir() -> str:
    return _env("WINDIR", os.path.join(_systemdrive(), "Windows"))


def _programdata() -> str:
    return _env("ProgramData", os.path.join(_systemdrive(), "ProgramData"))


def _program_files() -> List[str]:
    values = []
    for name in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        value = os.environ.get(name)
        if value:
            values.append(value)
    values.append(os.path.join(_systemdrive(), "Program Files"))
    values.append(os.path.join(_systemdrive(), "Program Files (x86)"))
    return values


def windows_allowlist() -> List[str]:
    windir = _windir()
    return [
        os.path.join(windir, "Temp"),
        os.path.join(windir, "SystemTemp"),
        os.path.join(windir, "SoftwareDistribution", "Download"),
        os.path.join(windir, "Logs"),
        os.path.join(windir, "Panther"),
        os.path.join(windir, "LiveKernelReports"),
        os.path.join(windir, "Minidump"),
        os.path.join(windir, "MEMORY.DMP"),
        os.path.join(windir, "System32", "LogFiles"),
        os.path.join(
            windir,
            "ServiceProfiles",
            "LocalService",
            "AppData",
            "Local",
            "FontCache",
        ),
    ]


def programdata_allowlist() -> List[str]:
    programdata = _programdata()
    return [
        os.path.join(programdata, "Microsoft", "Windows", "WER"),
        os.path.join(programdata, "Microsoft", "Network", "Downloader"),
        os.path.join(programdata, "Microsoft", "Windows", "RetailDemo"),
        os.path.join(programdata, "NVIDIA Corporation", "Downloader"),
    ]


def _is_drive_root(path: str) -> bool:
    p = normalize(path)
    if p.startswith("\\\\"):
        parts = [x for x in p.split("\\") if x]
        return len(parts) <= 2
    drive, rest = os.path.splitdrive(p)
    return bool(drive) and rest.strip("\\") == ""


def _top_component(path: str) -> str:
    p = normalize(path)
    _drive, rest = os.path.splitdrive(p)
    parts = [x for x in rest.split("\\") if x]
    return parts[0].lower() if parts else ""


def _basename(path: str) -> str:
    return os.path.basename(normalize(path).rstrip("\\")).lower()


def _parent(path: str) -> str:
    return os.path.dirname(normalize(path).rstrip("\\"))


def _has_user_component(path: str) -> bool:
    parts = [p for p in normalize(path).split("\\") if p]
    return "users" in parts


def protected_reason(path: str) -> Optional[str]:
    """Return a human-readable reason, or None when deletion may proceed."""
    p = normalize(path)
    if _is_drive_root(p):
        return "磁盘/共享根目录不能删除"
    base = _basename(p)
    if base in _PROTECTED_BASENAMES:
        return "版本库/凭据/配置文件目录，不能删除"
    if base in _SYSTEM_FILES:
        return "系统托管文件，不能直接删除"

    windir = normalize(_windir())
    if p == windir:
        return "Windows 系统目录不能整体删除"
    if is_subpath(p, windir):
        if any(is_subpath(p, normalize(item)) for item in windows_allowlist()):
            return None
        return "Windows 系统目录（不在可清理白名单内）"

    for pf in _program_files():
        if is_subpath(p, normalize(pf)):
            return "程序安装目录不能删除；请用卸载器"

    programdata = normalize(_programdata())
    if p == programdata:
        return "共享应用数据根目录不能整体删除"
    if is_subpath(p, programdata):
        if any(is_subpath(p, normalize(item)) for item in programdata_allowlist()):
            return None
        for blocked in (
            os.path.join(_programdata(), "Package Cache"),
            os.path.join(_programdata(), "Microsoft", "Windows Defender"),
            os.path.join(_programdata(), "Microsoft", "Search"),
        ):
            if is_subpath(p, normalize(blocked)):
                return "安装器/Defender/搜索索引目录，不能删除"
        return "ProgramData 下的共享数据（不在可清理白名单内）"

    # Any drive's top-level system-looking folder is protected.  A backup copy
    # nested deeper (e.g. D:\Backup\Windows) is still data and may be selected.
    if _top_component(p) in ("windows", "program files", "program files (x86)", "programdata"):
        return "系统/程序目录不能删除"

    # User profiles on any drive: profile root, standard folders and AppData
    # roots are always protected.  Downloads is intentionally allowed.
    if _has_user_component(p):
        if base == "users":
            return "用户配置文件根目录不能删除"
        parent = _parent(p)
        if _basename(parent) == "users":
            return "用户配置文件根目录不能删除"
        if base in _USER_DATA_NAMES:
            return "用户数据目录不能整体删除"
        if base == "appdata":
            return "AppData 根目录不能整体删除"
        if base in ("local", "roaming", "locallow") and _basename(parent) == "appdata":
            return "AppData 子根目录不能整体删除"
        if base == "packages" and normalize(parent).endswith("\\appdata\\local"):
            return "UWP 应用数据根目录不能整体删除"
        if base == "programs" and normalize(parent).endswith("\\appdata\\local"):
            return "用户级程序安装目录不能删除"
        if base == "windowsapps" and normalize(parent).endswith(
            "\\appdata\\local\\microsoft"
        ):
            return "应用执行别名目录不能删除"

    for name in ("Recovery", "Boot", "System Volume Information", "$Recycle.Bin", "Config.Msi"):
        candidate = normalize(os.path.join(volume_root(path), name))
        if is_subpath(p, candidate):
            return f"{name} 是系统托管目录，不能删除"

    if p.endswith("\\system volume information"):
        return "System Volume Information 是系统托管目录，不能删除"
    if p.endswith("\\$recycle.bin"):
        return "回收站目录不能整体删除；请清空回收站"
    return None


def _path_parts(path: str) -> List[str]:
    return [part for part in normalize(path).split("\\") if part]


def _find_sequence(parts: List[str], sequence: Tuple[str, ...]) -> int:
    n = len(sequence)
    for index in range(len(parts) - n + 1):
        if tuple(parts[index : index + n]) == sequence:
            return index
    return -1


def _is_chromium_profile(name: str) -> bool:
    lower = name.lower()
    return (
        lower in ("default", "guest profile", "system profile")
        or lower.startswith("profile ")
    )


def sensitive_reason(path: str) -> Optional[str]:
    """Read-only hint: credentials, browser profiles or chat data.

    This is deliberately narrower than ``protected_reason`` and is not wired
    into deletion validation.  It lets the plan/inspect layers mark risky
    targets without blocking legitimate cache subdirectories.
    """
    parts = _path_parts(path)
    if not parts:
        return None
    base = parts[-1]

    if base in _SENSITIVE_BASENAMES:
        return "凭据/登录态/个人数据文件，不能删除"
    if base.endswith((".ost", ".pst")):
        return "邮件数据文件，不能删除"
    if base in ("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"):
        return "SSH 私钥文件，不能删除"
    if any(part in _SENSITIVE_DIR_PARTS for part in parts):
        return "聊天/密码管理器数据目录，不能删除"
    for sequence in _CREDENTIAL_SEQUENCES:
        if _find_sequence(parts, sequence) >= 0:
            return "系统凭据/密钥存储目录，不能删除"

    for sequence in _BROWSER_PROFILE_ROOTS:
        index = _find_sequence(parts, sequence)
        if index < 0:
            continue
        relative = parts[index + len(sequence) :]
        if not relative:
            return "浏览器配置目录（含登录态/书签），不能删除"
        if not _is_chromium_profile(relative[0]):
            continue
        if len(relative) == 1:
            return "浏览器用户配置目录，不能删除"
        if any(segment in _BROWSER_SENSITIVE_SEGMENTS for segment in relative[1:]):
            return "浏览器会话/登录数据，不能删除"

    for sequence in _OPERA_PROFILE_ROOTS:
        index = _find_sequence(parts, sequence)
        if index < 0:
            continue
        relative = parts[index + len(sequence) :]
        if not relative:
            return "浏览器配置目录（含登录态/书签），不能删除"
        if any(segment in _BROWSER_SENSITIVE_SEGMENTS for segment in relative):
            return "浏览器会话/登录数据，不能删除"

    for sequence in _GECKO_PROFILE_ROOTS:
        index = _find_sequence(parts, sequence)
        if index < 0:
            continue
        relative = parts[index + len(sequence) :]
        if not relative:
            return "浏览器/邮件配置目录，不能删除"
        if len(relative) == 1:
            return "浏览器/邮件用户配置目录，不能删除"
        if any(segment in _GECKO_SENSITIVE_SEGMENTS for segment in relative[1:]):
            return "浏览器/邮件配置数据，不能删除"

    if _find_sequence(parts, ("appdata", "local", "packages")) >= 0 and base == "localstate":
        return "UWP 应用数据目录，不能删除"
    return None


def is_sensitive_path(path: str) -> bool:
    return sensitive_reason(path) is not None
