from __future__ import annotations

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import helpers

helpers.setup_env()

from disk_cleanup.operation import (
    OperationError,
    append_event,
    create_operation,
    finalize_operation,
    load_operation,
    new_operation_id,
)


class OperationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="wdc-operation-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)

    def create(self, **extra):
        payload = {"goal": "test cleanup"}
        payload.update(extra)
        return create_operation(self.base, payload)

    def make_writable(self, path):
        if os.name != "nt":
            for root, dirs, files in os.walk(str(path)):
                Path(root).chmod(0o755)
                for name in files:
                    (Path(root) / name).chmod(0o644)

    def test_new_operation_ids_are_unique_and_safe(self):
        ids = {new_operation_id() for _ in range(100)}
        self.assertEqual(len(ids), 100)
        for operation_id in ids:
            self.assertRegex(operation_id, r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")

    def test_create_builds_complete_operation_and_preserves_payload(self):
        payload = {"goal": "cache", "custom": {"中文": True}}
        original = json.loads(json.dumps(payload))
        directory = create_operation(self.base, payload)
        self.assertEqual(payload, original)
        self.assertEqual(directory.parent, self.base)
        for name in ("inputs", "selection", "approval", "results"):
            self.assertTrue((directory / name).is_dir())
        loaded = load_operation(directory)
        operation = loaded["operation"]
        self.assertEqual(operation["schema"], 1)
        self.assertEqual(operation["operation_id"], directory.name)
        self.assertEqual(operation["status"], "active")
        self.assertTrue(operation["created_at"].endswith("Z"))
        self.assertEqual(operation["custom"], {"中文": True})
        self.assertEqual(len(loaded["events"]), 1)
        self.assertEqual(loaded["events"][0]["event_type"], "operation_created")
        self.assertFalse((directory / ".lock").exists())

    def test_duplicate_create_is_rejected_without_changing_existing(self):
        directory = self.create(operation_id="same", goal="first")
        before = {
            path.relative_to(directory): path.read_bytes()
            for path in directory.rglob("*")
            if path.is_file()
        }
        with self.assertRaises(OperationError):
            self.create(operation_id="same", goal="second")
        after = {
            path.relative_to(directory): path.read_bytes()
            for path in directory.rglob("*")
            if path.is_file()
        }
        self.assertEqual(before, after)
        self.assertEqual(load_operation(directory)["operation"]["goal"], "first")

    def test_atomic_write_failure_rolls_back_new_operation(self):
        with mock.patch(
            "disk_cleanup.operation.os.replace", side_effect=OSError("simulated")
        ):
            with self.assertRaises(OSError):
                self.create(operation_id="rollback")
        self.assertFalse((self.base / "rollback").exists())
        self.assertEqual(list(self.base.iterdir()), [])

    def test_atomic_write_failure_keeps_previous_json(self):
        directory = self.create(operation_id="atomic")
        path = directory / "operation.json"
        before = path.read_bytes()
        with mock.patch(
            "disk_cleanup.operation.os.replace", side_effect=OSError("simulated")
        ):
            with self.assertRaises(OSError):
                from disk_cleanup.operation import _write_json

                _write_json(path, {"schema": 1})
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(directory.glob("*.tmp")), [])

    def test_exclusive_creation_allows_only_one_concurrent_winner(self):
        def create_same(_):
            try:
                return create_operation(self.base, {"operation_id": "race"})
            except OperationError:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(create_same, range(16)))
        winners = [result for result in results if result is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(load_operation(winners[0])["events"]), 1)

    def test_invalid_payload_and_ids_are_rejected(self):
        for payload in (None, [], {"schema": 2}, {"schema": True}):
            with self.subTest(payload=payload), self.assertRaises(OperationError):
                create_operation(self.base, payload)
        for operation_id in ("../escape", "a/b", ".", "", "a" * 81, 12):
            with self.subTest(operation_id=operation_id), self.assertRaises(
                OperationError
            ):
                self.create(operation_id=operation_id)
        with self.assertRaises(OperationError):
            self.create(created_at="")

    def test_append_event_serializes_concurrent_writers(self):
        directory = self.create(operation_id="concurrent")
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda n: append_event(directory, "item", {"n": n}), range(40)))
        loaded = load_operation(directory)
        self.assertEqual([event["seq"] for event in loaded["events"]], list(range(1, 42)))
        self.assertEqual(
            sorted(event["data"]["n"] for event in loaded["events"][1:]), list(range(40))
        )

    def test_append_validates_input_and_rejects_corrupt_history(self):
        directory = self.create()
        with self.assertRaises(OperationError):
            append_event(directory, "", {})
        with self.assertRaises(OperationError):
            append_event(directory, "bad", [])
        with self.assertRaises(OperationError):
            append_event(directory, "bad", {"value": float("nan")})
        before = (directory / "events.jsonl").read_bytes()
        with self.assertRaises(OperationError):
            append_event(directory, "finalize", {})
        self.assertEqual((directory / "events.jsonl").read_bytes(), before)

        path = directory / "events.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        event = json.loads(lines[0])
        event["data"]["tampered"] = True
        path.write_text(json.dumps(event) + "\n", encoding="utf-8")
        with self.assertRaises(OperationError):
            append_event(directory, "after-corruption", {})

    def test_finalize_is_durable_idempotent_and_read_only(self):
        directory = self.create(operation_id="finished")
        append_event(directory, "selection", {"paths": []})
        finalized = finalize_operation(directory)
        self.assertEqual(finalized["operation"]["status"], "finalized")
        self.assertEqual(finalized["events"][-1]["event_type"], "finalize")
        self.assertEqual(len(finalized["events"]), 3)
        self.assertEqual(finalize_operation(directory), finalized)
        with self.assertRaises(OperationError):
            append_event(directory, "late", {})
        operation_file = directory / "operation.json"
        if os.name != "nt":
            self.assertFalse(operation_file.stat().st_mode & 0o222)
            self.assertFalse(directory.stat().st_mode & 0o222)
        self.make_writable(directory)

    def test_load_missing_directory_and_malformed_metadata(self):
        with self.assertRaises(OperationError):
            load_operation(self.base / "missing")
        directory = self.create()
        (directory / "operation.json").write_text("not json", encoding="utf-8")
        with self.assertRaises(OperationError):
            load_operation(directory)


if __name__ == "__main__":
    unittest.main()
