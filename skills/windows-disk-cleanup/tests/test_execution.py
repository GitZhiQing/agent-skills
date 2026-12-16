from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers

helpers.setup_env()

from disk_cleanup.execution import ExecutionError, empty_recycle, recycle_planned


class ExecutionTests(unittest.TestCase):
    def test_recycle_planned_maps_results_and_rejects_permanent(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "cache"
            path.mkdir()
            planned = [{"path": str(path), "size": 123, "mode": "recycle"}]
            with mock.patch("disk_cleanup.execution.recycle_paths", return_value=[{"path": str(path), "ok": True}]) as recycle:
                result = recycle_planned(planned)
            recycle.assert_called_once_with([str(path)])
            self.assertEqual(result["summary"]["deleted"], 1)
            self.assertEqual(result["summary"]["moved_to_recycle_bin_bytes"], 123)
            with self.assertRaises(ExecutionError):
                recycle_planned([{"path": str(path), "size": 1, "mode": "permanent"}])

    def test_empty_recycle_requires_matching_confirmation(self):
        with mock.patch("disk_cleanup.execution.run_powershell") as run:
            with self.assertRaises(ExecutionError):
                empty_recycle("C:", "D:")
            run.assert_not_called()

    def test_empty_recycle_reports_powershell_result(self):
        with mock.patch("disk_cleanup.execution.get_volume_info", side_effect=[{"free": 100}, {"free": 250}]), mock.patch(
            "disk_cleanup.execution.run_powershell",
            return_value=(0, '{"ok":true,"drive":"C:\\\\","freed":150}', ""),
        ):
            result = empty_recycle("C:", "C:")
        self.assertTrue(result["ok"])
        self.assertEqual(result["freed_bytes"], 150)


if __name__ == "__main__":
    unittest.main()
