from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers

helpers.setup_env()

from disk_cleanup.forensics import forensics_path


class ForensicsPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "root"
        self.root.mkdir()
        self.scan = {"scan_id": "s1", "root": str(self.root)}

    def write_aged(self, relative, size, days):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        timestamp = time.time() - days * 86400
        os.utime(path, (timestamp, timestamp))
        return path

    def test_recent_writes_largest_files_and_extensions(self):
        now = time.time()
        self.write_aged("new.TXT", 10, 0)
        self.write_aged("week.log", 20, 3)
        self.write_aged("month.bin", 30, 20)
        self.write_aged("old.bin", 40, 60)
        with mock.patch("disk_cleanup.forensics.time.time", return_value=now):
            data = forensics_path(self.scan, self.root)
        self.assertEqual(data["size"], 100)
        self.assertEqual(data["files"], 4)
        self.assertEqual(data["recent_write_bytes"], {"1d": 10, "7d": 30, "30d": 60})
        self.assertEqual(data["largest_files"][0]["size"], 40)
        self.assertEqual(len(data["largest_files"]), 4)
        dist = {item["extension"]: item for item in data["extension_distribution"]}
        self.assertEqual(dist[".bin"]["bytes"], 70)
        self.assertEqual(dist[".txt"]["files"], 1)
        self.assertIn("mtime", data)
        self.assertIn("ctime", data)
        self.assertFalse(data["truncated"])

    def test_default_does_not_query_processes_or_usn(self):
        self.write_aged("a.txt", 3, 1)
        with mock.patch("disk_cleanup.forensics.subprocess.run") as run:
            data = forensics_path(self.scan, self.root)
        run.assert_not_called()
        self.assertIsNone(data["processes"])
        self.assertFalse(data["usn"]["queried"])
        self.assertEqual(data["usn"]["status"], "not_implemented")
        explicit = forensics_path(self.scan, self.root, include_usn=True)
        self.assertEqual(explicit["usn"]["records"], [])
        self.assertIn("supported", explicit["usn"])

    def test_process_lookup_success_and_failure_are_bounded(self):
        path = self.write_aged("a.txt", 1, 0)
        process = {"pid": 12, "name": "app.exe", "path": str(self.root / "app.exe")}
        completed = subprocess.CompletedProcess([], 0, json.dumps(process), "")
        with mock.patch("disk_cleanup.forensics.os.name", "nt"), mock.patch(
            "disk_cleanup.forensics.subprocess.run", return_value=completed
        ) as run:
            data = forensics_path(self.scan, self.root, include_process=True)
        self.assertTrue(data["processes"]["queried"])
        self.assertEqual(data["processes"]["matches"][0]["pid"], 12)
        self.assertLessEqual(run.call_args.kwargs["timeout"], 10)
        self.assertFalse(run.call_args.kwargs.get("shell", False))
        self.assertTrue(path.exists())

    def test_process_failure_does_not_hide_forensics(self):
        self.write_aged("a.txt", 8, 2)
        with mock.patch("disk_cleanup.forensics.os.name", "nt"), mock.patch(
            "disk_cleanup.forensics.subprocess.run",
            side_effect=OSError("powershell unavailable"),
        ):
            data = forensics_path(self.scan, self.root, include_process=True)
        self.assertEqual(data["size"], 8)
        self.assertFalse(data["processes"]["supported"])
        self.assertIn("powershell unavailable", data["processes"]["error"])
        self.assertTrue(data["errors"])

    def test_reparse_and_outside_root(self):
        target = self.root / "target"
        target.mkdir()
        (target / "a.bin").write_bytes(b"x" * 20)
        link = self.root / "link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            link.mkdir()
            with mock.patch(
                "disk_cleanup.forensics.is_reparse_path",
                side_effect=lambda path: os.path.abspath(path) == str(link),
            ):
                data = forensics_path(self.scan, link)
            self.assertTrue(data["truncated"])
            self.assertEqual(data["files"], 0)
            with self.assertRaises(ValueError):
                forensics_path(self.scan, self.root.parent)
            return
        data = forensics_path(self.scan, link)
        self.assertTrue(data["truncated"])
        self.assertEqual(data["files"], 0)
        self.assertEqual(data["largest_files"], [])
        with self.assertRaises(ValueError):
            forensics_path(self.scan, self.root.parent)

    def test_missing_target_returns_error(self):
        data = forensics_path(self.scan, self.root / "missing")
        self.assertTrue(data["truncated"])
        self.assertTrue(data["errors"])


if __name__ == "__main__":
    unittest.main()
