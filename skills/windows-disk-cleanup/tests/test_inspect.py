from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers

helpers.setup_env()

from disk_cleanup.cli import main
from disk_cleanup.inspect import (
    InspectOptions,
    fingerprint_target,
    inspect_scan,
    select_targets,
)


class SelectTargetsTests(unittest.TestCase):
    def test_default_only_review_and_top_limit(self):
        scan = {
            "entries": [
                {"path": r"C:\x\big", "size": 900, "recommendation": "review", "selectable": True},
                {"path": r"C:\x\medium", "size": 500, "recommendation": "review", "selectable": True},
                {"path": r"C:\x\small", "size": 10, "recommendation": "review", "selectable": True},
                {"path": r"C:\x\safe", "size": 999, "recommendation": "safe", "selectable": True},
                {"path": r"C:\x\keep", "size": 999, "recommendation": "review", "selectable": False},
            ]
        }
        options = InspectOptions(min_size=100, top=1)
        targets = select_targets(scan, options)
        self.assertEqual([t["path"] for t in targets], [r"C:\x\big"])

    def test_include_caution_only_unexplained(self):
        scan = {
            "entries": [
                {"path": r"C:\x\explained", "size": 500, "recommendation": "caution", "rule_id": "r1", "selectable": True},
                {"path": r"C:\x\unknown", "size": 400, "recommendation": "caution", "selectable": True},
            ]
        }
        self.assertEqual(
            [t["path"] for t in select_targets(scan, InspectOptions(min_size=0))],
            [],
        )
        self.assertEqual(
            [
                t["path"]
                for t in select_targets(
                    scan, InspectOptions(min_size=0, include_caution=True)
                )
            ],
            [r"C:\x\unknown"],
        )


class FingerprintTests(unittest.TestCase):
    def test_directory_fingerprint(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "big"
            root.mkdir(parents=True)
            (root / "old.bin").write_bytes(b"x" * 64)
            entry = {
                "path": str(root),
                "kind": "dir",
                "size": 64,
                "files": 1,
                "recommendation": "review",
                "selectable": True,
            }
            data = fingerprint_target(entry, InspectOptions(), now=time.time())
            self.assertFalse(data["sensitive"])
            self.assertFalse(data["truncated"])
            self.assertEqual(data["files"], 1)
            self.assertEqual(data["markers"], [])
            self.assertEqual(data["ext_histogram"][0]["ext"], ".bin")
            self.assertEqual(data["top_files"][0]["name"], "old.bin")
            self.assertEqual(data["recent_30d_ratio"], 1.0)
            self.assertEqual(data["snippets"], [])

    def test_default_does_not_read_markers(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            root.mkdir()
            (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
            (root / "README.md").write_text("hello", encoding="utf-8")
            entry = {"path": str(root), "kind": "dir", "size": 30, "files": 2}
            data = fingerprint_target(entry, InspectOptions())
            self.assertIn("package.json", data["markers"])
            self.assertIn("README.md", data["markers"])
            self.assertEqual(data["snippets"], [])
            self.assertFalse(data["untrusted"])

    def test_read_snippets_only_markers_and_truncates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            root.mkdir()
            (root / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
            (root / "notes.txt").write_text("not a marker", encoding="utf-8")
            (root / "README.md").write_text("x" * 5000, encoding="utf-8")
            entry = {"path": str(root), "kind": "dir", "size": 30, "files": 3}
            data = fingerprint_target(
                entry, InspectOptions(read_snippets=True)
            )
            names = {item["file"] for item in data["snippets"]}
            self.assertEqual(names, {"package.json", "README.md"})
            self.assertTrue(data["untrusted"])
            readme = next(i for i in data["snippets"] if i["file"] == "README.md")
            self.assertEqual(len(readme["text"]), 4096)
            self.assertTrue(readme["truncated"])
            self.assertNotIn("not a marker", [i["text"] for i in data["snippets"]])

    def test_sensitive_target_is_metadata_only(self):
        path = (
            r"C:\Users\alice\AppData\Local\Google\Chrome\User Data\Default"
        )
        entry = {"path": path, "kind": "dir", "size": 100, "files": 5}
        data = fingerprint_target(
            entry, InspectOptions(read_snippets=True), now=time.time()
        )
        self.assertTrue(data["sensitive"])
        self.assertEqual(data["skipped_reason"], "sensitive")
        self.assertEqual(data["child_dirs"], [])
        self.assertEqual(data["markers"], [])
        self.assertEqual(data["snippets"], [])

    def test_budget_truncates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            root.mkdir()
            for index in range(5):
                (root / f"f{index}.bin").write_bytes(b"x")
            entry = {"path": str(root), "kind": "dir", "size": 5, "files": 5}
            data = fingerprint_target(
                entry, InspectOptions(max_files=1)
            )
            self.assertTrue(data["truncated"])
            self.assertEqual(data["sampled_files"], 1)


class InspectScanTests(unittest.TestCase):
    def test_scan_skips_reparse_and_writes_json(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            target = root / "target"
            target.mkdir(parents=True)
            (target / "a.bin").write_bytes(b"x")
            scan = {
                "schema": 1,
                "scan_id": "scan-1",
                "root": str(root),
                "entries": [
                    {
                        "path": str(target),
                        "kind": "dir",
                        "size": 1,
                        "files": 1,
                        "recommendation": "review",
                        "selectable": True,
                    }
                ],
            }
            with mock.patch(
                "disk_cleanup.inspect.is_reparse_path", return_value=True
            ):
                data = inspect_scan(scan, InspectOptions(min_size=0))
            self.assertEqual(data["targets"], [])
            self.assertEqual(data["skipped"][0]["reason"], "reparse")
            self.assertEqual(data["scan_id"], "scan-1")
            self.assertEqual(data["budget"]["read_snippets"], False)

    def test_inspect_output_keeps_full_fingerprint_off_stdout(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            big = root / "big"
            big.mkdir(parents=True)
            (big / "old.bin").write_bytes(b"x" * 64)
            big2 = root / "big2"
            big2.mkdir(parents=True)
            (big2 / "old.log").write_bytes(b"x" * 32)
            scan = helpers.scan_fixture(root, Path(td) / "out", min_size=1)
            scan_file = Path(helpers.write_scan(scan, Path(td) / "out")["scan_json"])
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = main(
                    [
                        "inspect",
                        "--scan",
                        str(scan_file),
                        "--min-size",
                        "0",
                        "--top",
                        "2",
                        "--json",
                    ]
                )
            self.assertEqual(code, 0)
            payload = json.loads(buffer.getvalue().strip())
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["targets"], 2)
            self.assertIn("inspect_file", payload)
            inspect_file = Path(payload["inspect_file"])
            self.assertTrue(inspect_file.exists())
            full = json.loads(inspect_file.read_text(encoding="utf-8"))
            self.assertEqual(full["schema"], 1)
            self.assertEqual(len(full["targets"]), 2)
            self.assertGreaterEqual(len(full["targets"][0]["top_files"]), 1)


if __name__ == "__main__":
    unittest.main()
