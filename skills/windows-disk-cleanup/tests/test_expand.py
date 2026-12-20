from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers

helpers.setup_env()

from disk_cleanup.expand import expand_path


class ExpandPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "root"
        self.root.mkdir()
        self.scan = {"scan_id": "s1", "root": str(self.root), "entries": []}

    def make_tree(self):
        (self.root / "a" / "deep").mkdir(parents=True)
        (self.root / "a" / "one.txt").write_bytes(b"abc")
        (self.root / "a" / "deep" / "two.bin").write_bytes(b"12345")
        (self.root / "top.log").write_bytes(b"x" * 7)

    def test_recursive_metadata_and_depth_zero(self):
        self.make_tree()
        data = expand_path(self.scan, self.root)
        self.assertEqual(data["size"], 15)
        self.assertEqual(data["files"], 3)
        self.assertEqual(data["scan_id"], "s1")
        self.assertIn("mtime", data)
        self.assertIn("ctime", data)
        self.assertFalse(data["truncated"])
        self.assertEqual(data["errors"], [])
        shallow = expand_path(self.scan, self.root, max_depth=0)
        self.assertEqual(shallow["size"], 7)
        self.assertEqual(shallow["files"], 1)
        self.assertEqual(shallow["children"][0]["truncated"], True)
        self.assertTrue(shallow["truncated"])

    def test_entry_and_time_limits(self):
        self.make_tree()
        limited = expand_path(self.scan, self.root, max_entries=1)
        self.assertTrue(limited["truncated"])
        self.assertLessEqual(sum(1 + len(c["children"]) for c in limited["children"]), 2)
        zero = expand_path(self.scan, self.root, max_entries=0)
        self.assertTrue(zero["truncated"])
        self.assertEqual(zero["children"], [])
        with mock.patch("disk_cleanup.expand.time.monotonic", side_effect=[0, 2]):
            expired = expand_path(self.scan, self.root, max_seconds=1)
        self.assertTrue(expired["truncated"])

    def test_outside_root_and_invalid_arguments_rejected(self):
        with self.assertRaises(ValueError):
            expand_path(self.scan, self.root.parent)
        for kwargs in ({"max_depth": -1}, {"max_entries": -1}, {"max_seconds": -1}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                expand_path(self.scan, self.root, **kwargs)

    def test_reparse_is_listed_but_not_followed(self):
        target = self.root / "target"
        target.mkdir()
        (target / "secret.bin").write_bytes(b"z" * 99)
        link = self.root / "link"
        try:
            link.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            link.mkdir()
            real_is_reparse = os.path.islink

            def fake_link(path):
                return os.path.abspath(path) == str(link) or real_is_reparse(path)

            with mock.patch("disk_cleanup.expand.is_reparse_path", side_effect=fake_link), mock.patch(
                "disk_cleanup.expand.is_reparse_entry",
                side_effect=lambda entry: os.path.abspath(entry.path) == str(link),
            ):
                data = expand_path(self.scan, self.root)
                direct = expand_path(self.scan, link)
            child = next(c for c in data["children"] if c["name"] == "link")
            self.assertTrue(child["reparse"])
            self.assertEqual(child["size"], 0)
            self.assertEqual(data["size"], 99)
            self.assertTrue(direct["truncated"])
            self.assertEqual(direct["children"], [])
            return
        data = expand_path(self.scan, self.root)
        child = next(c for c in data["children"] if c["name"] == "link")
        self.assertTrue(child["reparse"])
        self.assertEqual(child["size"], 0)
        # target 在 root 内会被正常统计；link 不跟随、只贡献 0 字节
        self.assertEqual(data["size"], 99)
        direct = expand_path(self.scan, link)
        self.assertTrue(direct["truncated"])
        self.assertEqual(direct["children"], [])

    def test_read_error_is_reported_without_raising(self):
        with mock.patch("disk_cleanup.expand.os.scandir", side_effect=PermissionError("denied")):
            data = expand_path(self.scan, self.root)
        self.assertTrue(data["truncated"])
        self.assertEqual(data["errors"][0]["path"], str(self.root))
        self.assertIn("PermissionError", data["errors"][0]["error"])

    def test_file_target_and_scan_unchanged(self):
        path = self.root / "a.txt"
        path.write_bytes(b"hello")
        before = dict(self.scan)
        data = expand_path(self.scan, path)
        self.assertEqual((data["size"], data["files"], data["children"]), (5, 1, []))
        self.assertEqual(self.scan, before)
        self.assertNotIn("recommendation", data)
        self.assertNotIn("authorized", data)

    def test_relative_path_inside_root(self):
        path = self.root / "x.txt"
        path.write_bytes(b"ok")
        data = expand_path(self.scan, "x.txt")
        self.assertEqual(data["path"], str(path))


if __name__ == "__main__":
    unittest.main()
