"""Audit primitives for cleanup operations.

Events form an append-only SHA-256 chain.  Only the canonical JSON encoding of
an event's semantic fields is hashed, so whitespace or key order in an event
line cannot change its meaning.  A valid chain proves internal consistency,
not the identity of the process that wrote it.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List

GENESIS_HASH = "0" * 64
EVENT_FIELDS = {"seq", "event_type", "timestamp", "data", "prev_hash", "event_hash"}
_REQUIRED_OPERATION_FIELDS = {"schema", "operation_id", "created_at", "status"}
REQUIRED_DIRS = ("inputs", "selection", "approval", "results")


class OperationError(Exception):
    """An operation is invalid, corrupt, or no longer writable."""


class AuditError(OperationError):
    """The operation audit trail failed verification."""


def canonical_json(value: Any) -> str:
    """Return the one JSON representation used for hashes and atomic writes."""
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise OperationError(f"JSON 数据无法序列化：{exc}") from exc


def event_digest(event: Dict[str, Any]) -> str:
    semantic = {
        key: event[key]
        for key in ("seq", "event_type", "timestamp", "data", "prev_hash")
    }
    return hashlib.sha256(canonical_json(semantic).encode("utf-8")).hexdigest()


def validate_event_shape(event: Any) -> Dict[str, Any]:
    if not isinstance(event, dict) or set(event) != EVENT_FIELDS:
        raise AuditError("事件字段不完整或包含未知字段")
    seq = event["seq"]
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise AuditError("事件 seq 必须为正整数")
    if not isinstance(event["event_type"], str) or not event["event_type"].strip():
        raise AuditError("事件 event_type 必须为非空字符串")
    if not isinstance(event["timestamp"], str) or not event["timestamp"]:
        raise AuditError("事件 timestamp 必须为非空字符串")
    if not isinstance(event["data"], dict):
        raise AuditError("事件 data 必须是对象")
    for key in ("prev_hash", "event_hash"):
        value = event[key]
        if (
            not isinstance(value, str)
            or len(value) != 64
            or any(char not in "0123456789abcdef" for char in value)
        ):
            raise AuditError(f"事件 {key} 必须是 SHA256 十六进制字符串")
    return event


def verify_events(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Verify sequence, links, and hashes; return the events in stored order."""
    previous = GENESIS_HASH
    verified = []
    for index, raw in enumerate(events, 1):
        event = validate_event_shape(raw)
        if event["seq"] != index:
            raise AuditError(f"事件序号断裂：期望 {index}，实际 {event['seq']}")
        if event["prev_hash"] != previous:
            raise AuditError(f"第 {index} 条事件的前驱哈希不匹配")
        if event["event_hash"] != event_digest(event):
            raise AuditError(f"第 {index} 条事件哈希不匹配")
        verified.append(event)
        previous = event["event_hash"]
    return verified


def read_events(operation_dir: Path) -> List[Dict[str, Any]]:
    path = operation_dir / "events.jsonl"
    events = []
    try:
        with path.open("r", encoding="utf-8", newline="") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.endswith("\n"):
                    raise AuditError(
                        f"events.jsonl 第 {line_number} 行不完整（可能写入中断）"
                    )
                if not line.strip():
                    raise AuditError(f"events.jsonl 第 {line_number} 行为空")
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise AuditError(
                        f"events.jsonl 第 {line_number} 行不是合法 JSON"
                    ) from exc
    except AuditError:
        raise
    except (OSError, UnicodeDecodeError) as exc:
        raise AuditError(f"读取审计事件失败：{exc}") from exc
    return verify_events(events)


def read_operation_file(operation_dir: Path) -> Dict[str, Any]:
    try:
        with (operation_dir / "operation.json").open("r", encoding="utf-8") as handle:
            operation = json.load(handle)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OperationError(f"读取 operation.json 失败：{exc}") from exc
    if not isinstance(operation, dict) or not _REQUIRED_OPERATION_FIELDS.issubset(
        operation
    ):
        raise OperationError("operation.json 缺少必要字段或顶层不是对象")
    if operation["schema"] != 1 or isinstance(operation["schema"], bool):
        raise OperationError("不支持的 operation schema（当前仅支持 1）")
    for key in ("operation_id", "created_at", "status"):
        if not isinstance(operation[key], str) or not operation[key].strip():
            raise OperationError(f"operation.json 的 {key} 必须为非空字符串")
    return operation


def validate_operation_dir(operation_dir: Path) -> Dict[str, Any]:
    if not operation_dir.is_dir():
        raise OperationError(f"操作目录不存在：{operation_dir}")
    for name in REQUIRED_DIRS:
        if not (operation_dir / name).is_dir():
            raise OperationError(f"操作目录缺少 {name}/")
    operation = read_operation_file(operation_dir)
    if operation["operation_id"] != operation_dir.name:
        raise OperationError("operation_id 与操作目录名不一致")
    return operation


def verify_operation(operation_dir: Path) -> Dict[str, Any]:
    operation_dir = Path(operation_dir)
    operation = validate_operation_dir(operation_dir)
    events = read_events(operation_dir)
    if operation["status"] == "finalized":
        if not operation.get("finalized_at"):
            raise AuditError("已终结操作缺少 finalized_at")
        if not events or events[-1]["event_type"] != "finalize":
            raise AuditError("已终结操作缺少 finalize 终止事件")
        if any(event["event_type"] == "finalize" for event in events[:-1]):
            raise AuditError("finalize 终止事件不唯一")
    elif operation["status"] != "active":
        raise OperationError(f"未知操作状态：{operation['status']}")
    if any(event["event_type"] == "finalize" for event in events) and operation[
        "status"
    ] != "finalized":
        raise AuditError("存在 finalize 事件但操作尚未标记为 finalized")
    return {"operation": operation, "events": events}


def set_read_only(operation_dir: Path) -> None:
    """Best-effort OS read-only attributes; API guards remain authoritative."""
    for root, dirs, files in os.walk(str(operation_dir)):
        for name in files:
            path = Path(root) / name
            try:
                path.chmod(path.stat().st_mode | 0o444)
            except OSError:
                pass
        for name in dirs:
            path = Path(root) / name
            try:
                path.chmod(path.stat().st_mode | 0o555)
            except OSError:
                pass
    try:
        operation_dir.chmod(operation_dir.stat().st_mode | 0o555)
    except OSError:
        pass
