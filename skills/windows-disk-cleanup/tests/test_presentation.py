from __future__ import annotations

import unittest

import helpers

helpers.setup_env()

from disk_cleanup.model import Entry, ScanResult, ScanStats
from disk_cleanup.presentation import chat_lines, scan_summary


class PresentationTests(unittest.TestCase):
    def test_scan_summary_and_chat_lines_are_top_and_tier_focused(self):
        entries = [
            Entry(path=r"C:\Temp\a", name="a", size=200, recommendation="safe", selectable=True, title="A"),
            Entry(path=r"C:\Temp\b", name="b", size=100, recommendation="review", selectable=True, title="B"),
        ]
        scan = ScanResult(
            schema=2, scan_id="s", root=r"C:\Temp", root_display=r"C:\Temp", output_dir="",
            started_at="", finished_at="", duration_s=0, volume={}, environment={}, options={},
            stats=ScanStats(dirs=2, files=2, bytes=300), entries=entries,
        )
        summary = scan_summary(scan)
        self.assertEqual(summary["top"][0]["path"], r"C:\Temp\a")
        self.assertEqual(summary["tiers"]["safe"]["bytes"], 200)
        lines = chat_lines(summary, "scan")
        self.assertLessEqual(len(lines), 40)
        self.assertTrue(any("C:\\Temp\\a" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
