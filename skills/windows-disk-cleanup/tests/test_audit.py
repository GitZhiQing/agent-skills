from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path

import helpers

helpers.setup_env()

from disk_cleanup.audit import (
    GENESIS_HASH,
    AuditError,
    canonical_json,
    event_digest,
    verify_events,
)
from disk_cleanup.operation import (
    OperationError,
    append_event,
    create_operation,
    finalize_operation,
    load_operation,
)


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="wdc-audit-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.directory = create_operation(self.base, {"operation_id": "audit"})
        self.events_path = self.directory / "events.jsonl"

    def tearDown(self):
        if os.name != "nt":
            for root, dirs, files in os.walk(str(self.base)):
                Path(root).chmod(0o755)
                for name in files:
                    (Path(root) / name).chmod(0o644)

    def events(self):
        return [
            json.loads(line)
            for line in self.events_path.read_text(encoding="utf-8").splitlines()
        ]

    def write_events(self, events):
        self.events_path.write_text(
            "".join(canonical_json(event) + "\n" for event in events),
            encoding="utf-8",
        )

    def test_hash_chain_uses_canonical_json_and_genesis(self):
        append_event(self.directory, "scan", {"path": "C:\\缓存", "size": 10})
        events = self.events()
        self.assertEqual(events[0]["prev_hash"], GENESIS_HASH)
        self.assertEqual(events[1]["prev_hash"], events[0]["event_hash"])
        for event in events:
            semantic = {
                key: event[key]
                for key in ("seq", "event_type", "timestamp", "data", "prev_hash")
            }
            expected = hashlib.sha256(
                canonical_json(semantic).encode("utf-8")
            ).hexdigest()
            self.assertEqual(event["event_hash"], expected)
            self.assertEqual(event["event_hash"], event_digest(event))

    def test_reformatting_json_does_not_invalidate_chain(self):
        append_event(self.directory, "scan", {"z": 1, "a": "中文"})
        events = self.events()
        self.events_path.write_text(
            "".join(
                json.dumps(event, ensure_ascii=False, indent=None, sort_keys=False) + "\n"
                for event in events
            ),
            encoding="utf-8",
        )
        self.assertEqual(len(load_operation(self.directory)["events"]), 2)

    def test_tampered_data_hash_prev_link_and_sequence_are_detected(self):
        append_event(self.directory, "scan", {"size": 10})
        original = self.events()

        mutations = []
        changed = json.loads(json.dumps(original))
        changed[1]["data"]["size"] = 999
        mutations.append(changed)
        changed = json.loads(json.dumps(original))
        changed[1]["prev_hash"] = "f" * 64
        mutations.append(changed)
        changed = json.loads(json.dumps(original))
        changed[1]["seq"] = 3
        mutations.append(changed)
        changed = json.loads(json.dumps(original))
        changed[1]["event_hash"] = "a" * 64
        mutations.append(changed)
        for index, events in enumerate(mutations):
            with self.subTest(mutation=index):
                self.write_events(events)
                with self.assertRaises(AuditError):
                    load_operation(self.directory)

    def test_deleted_reordered_and_extra_events_are_detected(self):
        append_event(self.directory, "one", {})
        append_event(self.directory, "two", {})
        append_event(self.directory, "three", {})
        original = self.events()
        variants = [original[1:], [original[1], original[0], original[2]]]
        extra = json.loads(json.dumps(original))
        extra[1]["unexpected"] = True
        variants.append(extra)
        for events in variants:
            self.write_events(events)
            with self.assertRaises(AuditError):
                load_operation(self.directory)

    def test_invalid_json_blank_truncated_and_invalid_utf8_are_detected(self):
        append_event(self.directory, "scan", {})
        valid = self.events_path.read_bytes()
        variants = [b"{not json}\n", b"\n", valid.rstrip(b"\n"), b"\xff\n"]
        for content in variants:
            with self.subTest(content=content):
                self.events_path.write_bytes(content)
                with self.assertRaises(AuditError):
                    load_operation(self.directory)

    def test_event_shape_validation(self):
        valid = self.events()[0]
        invalid = []
        for key, value in (
            ("seq", 0),
            ("seq", True),
            ("event_type", ""),
            ("timestamp", ""),
            ("data", []),
            ("prev_hash", "xyz"),
            ("event_hash", "A" * 64),
        ):
            event = json.loads(json.dumps(valid))
            event[key] = value
            invalid.append(event)
        invalid.extend([[], {}, None])
        for event in invalid:
            with self.subTest(event=event), self.assertRaises(AuditError):
                verify_events([event])

    def test_finalize_terminal_event_and_operation_status_must_agree(self):
        append_event(self.directory, "scan", {})
        finalized = finalize_operation(self.directory)
        self.assertEqual(finalized["operation"]["status"], "finalized")
        self.assertEqual(finalized["events"][-1]["event_type"], "finalize")

        operation_path = self.directory / "operation.json"
        operation = json.loads(operation_path.read_text(encoding="utf-8"))
        operation["status"] = "active"
        operation_path.write_text(json.dumps(operation), encoding="utf-8")
        with self.assertRaises(AuditError):
            load_operation(self.directory)

    def test_finalized_operation_requires_unique_terminal_event(self):
        finalize_operation(self.directory)
        events = self.events()
        operation_path = self.directory / "operation.json"
        original_operation = operation_path.read_bytes()

        without_terminal = events[:-1]
        self.write_events(without_terminal)
        with self.assertRaises(AuditError):
            load_operation(self.directory)

        duplicate = json.loads(json.dumps(events))
        terminal = duplicate[-1]
        terminal["seq"] = len(duplicate) + 1
        terminal["prev_hash"] = duplicate[-1]["event_hash"]
        terminal["timestamp"] = "2026-01-01T00:00:00.000Z"
        terminal["event_hash"] = event_digest(terminal)
        duplicate.append(terminal)
        self.write_events(duplicate)
        with self.assertRaises(AuditError):
            load_operation(self.directory)

        operation_path.write_bytes(original_operation)
        self.write_events(events)

    def test_missing_required_subdirectory_is_rejected(self):
        (self.directory / "approval").rmdir()
        with self.assertRaises(OperationError):
            load_operation(self.directory)

    def test_operation_id_must_match_directory_name(self):
        path = self.directory / "operation.json"
        operation = json.loads(path.read_text(encoding="utf-8"))
        operation["operation_id"] = "another"
        path.write_text(json.dumps(operation), encoding="utf-8")
        with self.assertRaises(OperationError):
            load_operation(self.directory)


if __name__ == "__main__":
    unittest.main()
