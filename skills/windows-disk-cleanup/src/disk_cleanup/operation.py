"""Durable, append-only operation records for cleanup workflows.

Creating the operation directory is the exclusive creation lock.  Subsequent
mutations serialize through an atomically created ``.lock`` directory, which
also works across processes without platform-specific locking APIs.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

from disk_cleanup.audit import (
    GENESIS_HASH,
    REQUIRED_DIRS,
    OperationError,
    canonical_json,
    event_digest,
    read_events,
    read_operation_file,
    set_read_only,
    validate_operation_dir,
    verify_operation,
)

_OPERATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_LOCK_TIMEOUT = 10.0


def new_operation_id() -> str:
    """Return a sortable, filesystem-safe operation identifier."""
    now = datetime.now(timezone.utc)
    return f"{now:%Y%m%dT%H%M%S}-{uuid.uuid4().hex}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path: Path, content: str) -> None:
    """Durably replace one file without exposing a partial JSON document."""
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary_path), str(path))
        _fsync_directory(path.parent)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def _write_json(path: Path, value: Dict[str, Any]) -> None:
    _atomic_write(path, canonical_json(value) + "\n")


def _load_active(operation_dir: Path) -> Dict[str, Any]:
    operation = validate_operation_dir(operation_dir)
    if operation["status"] != "active":
        raise OperationError("操作已终结，只能读取")
    return operation


@contextmanager
def _operation_lock(operation_dir: Path) -> Iterator[None]:
    lock = operation_dir / ".lock"
    deadline = time.monotonic() + _LOCK_TIMEOUT
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise OperationError(f"获取操作锁超时：{operation_dir}")
            time.sleep(0.01)
        except OSError as exc:
            # Windows can report ERROR_ACCESS_DENIED instead of
            # ERROR_ALREADY_EXISTS while a competing lock is being removed.
            if os.name == "nt" or lock.exists():
                if time.monotonic() >= deadline:
                    raise OperationError(f"获取操作锁超时：{operation_dir}") from exc
                time.sleep(0.01)
                continue
            raise OperationError(f"无法获取操作锁：{exc}") from exc
    try:
        yield
    finally:
        try:
            lock.rmdir()
        except OSError:
            pass


def _append_event_locked(
    operation_dir: Path,
    event_type: str,
    data: Optional[Dict[str, Any]],
    *,
    allow_finalize: bool = False,
) -> Dict[str, Any]:
    if not isinstance(event_type, str) or not event_type.strip():
        raise OperationError("event_type 必须为非空字符串")
    if event_type == "finalize" and not allow_finalize:
        raise OperationError("finalize 事件只能由 finalize_operation 写入")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise OperationError("事件 data 必须是对象")
    events = read_events(operation_dir)
    event = {
        "seq": len(events) + 1,
        "event_type": event_type,
        "timestamp": _utc_now(),
        "data": data,
        "prev_hash": events[-1]["event_hash"] if events else GENESIS_HASH,
    }
    event["event_hash"] = event_digest(event)
    path = operation_dir / "events.jsonl"
    # Validate serializability before opening the append-only audit trail.
    line = canonical_json(event) + "\n"
    try:
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
    except (OSError, UnicodeError) as exc:
        raise OperationError(f"追加审计事件失败：{exc}") from exc
    return event


def create_operation(base_dir: Path, payload: Dict[str, Any]) -> Path:
    """Create one complete operation, or fail without changing an existing one."""
    if not isinstance(payload, dict):
        raise OperationError("payload 必须是对象")
    if "schema" in payload and (
        isinstance(payload["schema"], bool) or payload["schema"] != 1
    ):
        raise OperationError("不支持的 operation schema（当前仅支持 1）")
    operation_id = payload.get("operation_id", new_operation_id())
    if not isinstance(operation_id, str) or not _OPERATION_ID_RE.fullmatch(operation_id):
        raise OperationError("operation_id 必须为 1..80 位安全文件名字符")
    base = Path(base_dir)
    operation_dir = base / operation_id
    try:
        base.mkdir(parents=True, exist_ok=True)
        # mkdir without exist_ok is an atomic, cross-process exclusive lock.
        operation_dir.mkdir()
    except FileExistsError as exc:
        raise OperationError(f"操作已存在，拒绝重复创建：{operation_dir}") from exc
    except OSError as exc:
        raise OperationError(f"创建操作目录失败：{exc}") from exc

    try:
        for name in REQUIRED_DIRS:
            (operation_dir / name).mkdir()
        operation = dict(payload)
        operation.update(
            {
                "schema": 1,
                "operation_id": operation_id,
                "created_at": payload.get("created_at", _utc_now()),
                "status": "active",
            }
        )
        # Reject invalid caller-supplied timestamps instead of persisting bad data.
        if not isinstance(operation["created_at"], str) or not operation["created_at"]:
            raise OperationError("created_at 必须为非空字符串")
        _write_json(operation_dir / "operation.json", operation)
        (operation_dir / "events.jsonl").touch(exist_ok=False)
        _append_event_locked(operation_dir, "operation_created", {"operation_id": operation_id})
    except Exception:
        # Only the directory exclusively created by this call is rolled back.
        shutil.rmtree(str(operation_dir), ignore_errors=True)
        raise
    return operation_dir


def append_event(
    operation_dir: Path, event_type: str, data: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    operation_dir = Path(operation_dir)
    _load_active(operation_dir)
    with _operation_lock(operation_dir):
        _load_active(operation_dir)
        return _append_event_locked(operation_dir, event_type, data)


def finalize_operation(operation_dir: Path) -> Dict[str, Any]:
    """Append the terminal event, persist finalized status, then mark read-only."""
    operation_dir = Path(operation_dir)
    operation = read_operation_file(operation_dir)
    if operation["status"] == "finalized":
        return verify_operation(operation_dir)
    with _operation_lock(operation_dir):
        operation = read_operation_file(operation_dir)
        if operation["status"] == "finalized":
            return verify_operation(operation_dir)
        if operation["status"] != "active":
            raise OperationError(f"未知操作状态：{operation['status']}")
        validate_operation_dir(operation_dir)
        timestamp = _utc_now()
        _append_event_locked(
            operation_dir,
            "finalize",
            {"finalized_at": timestamp},
            allow_finalize=True,
        )
        operation["status"] = "finalized"
        operation["finalized_at"] = timestamp
        _write_json(operation_dir / "operation.json", operation)
        set_read_only(operation_dir)
        return verify_operation(operation_dir)


def load_operation(operation_dir: Path) -> Dict[str, Any]:
    """Load metadata and events only after validating the complete audit trail."""
    return verify_operation(Path(operation_dir))
