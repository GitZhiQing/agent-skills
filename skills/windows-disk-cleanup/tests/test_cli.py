from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import helpers

helpers.setup_env()


def run_cli(args, cwd: Path):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(helpers.SRC) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-m", "disk_cleanup"] + list(args),
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )


class CliTests(unittest.TestCase):
    def _scan_fixture(self, tmp_path: Path):
        root = helpers.make_fixture(tmp_path / "fixture")
        out = tmp_path / "out"
        proc = run_cli([
            "scan", "--root", str(root), "--output-dir", str(out),
            "--min-size", "0", "--json",
        ], helpers.SKILL_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        scan = json.loads((out / "scan.json").read_text(encoding="utf-8"))
        return root, out, scan, payload

    def test_version_and_rules_check(self):
        proc = run_cli(["--version"], helpers.SKILL_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("windows-disk-cleanup", proc.stdout)
        proc = run_cli(["rules", "--check", "--json"], helpers.SKILL_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(data["count"], 200)

    def test_scan_writes_v2_without_html(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            _, out, scan, payload = self._scan_fixture(Path(tmp))
            self.assertEqual(scan["schema"], 2)
            self.assertTrue((out / "scan.json").exists())
            self.assertFalse((out / "report.html").exists())
            self.assertEqual(payload["scan_id"], scan["scan_id"])
            self.assertIn("top", payload)

    def test_select_approve_dry_run_and_audit(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root, out, scan, _ = self._scan_fixture(tmp_path)
            target = root / "proj" / "node_modules"
            selection = tmp_path / "selection.json"
            proc = run_cli([
                "select", "--scan", str(out / "scan.json"), "--paths", str(target),
                "--output", str(selection), "--json",
            ], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            selected = json.loads(proc.stdout)
            self.assertEqual(selected["selected"], 1)
            proc = run_cli([
                "approve", "--selection", str(selection), "--paths", str(target),
                "--output-dir", str(tmp_path / "ops"), "--json",
            ], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            operation = json.loads(proc.stdout)
            proc = run_cli(["delete", "--operation", operation["operation_dir"], "--dry-run", "--json"], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            dry = json.loads(proc.stdout)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(dry["mode"], "recycle")
            proc = run_cli(["audit", "--operation", operation["operation_dir"], "--json"], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            audit = json.loads(proc.stdout)
            self.assertGreaterEqual(len(audit["events"]), 2)

    def test_execute_recycles_and_finalizes(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root, out, _, _ = self._scan_fixture(tmp_path)
            target = root / "proj" / "node_modules"
            selection = tmp_path / "selection.json"
            run_cli(["select", "--scan", str(out / "scan.json"), "--paths", str(target), "--output", str(selection), "--json"], helpers.SKILL_ROOT)
            approved = json.loads(run_cli(["approve", "--selection", str(selection), "--paths", str(target), "--output-dir", str(tmp_path / "ops"), "--json"], helpers.SKILL_ROOT).stdout)
            proc = run_cli(["delete", "--operation", approved["operation_dir"], "--execute", "--json"], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertEqual(result["deleted"], 1)
            self.assertFalse(target.exists())
            audit = json.loads(run_cli(["audit", "--operation", approved["operation_dir"], "--json"], helpers.SKILL_ROOT).stdout)
            self.assertEqual(audit["operation"]["status"], "finalized")

    def test_protected_path_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root, out, _, _ = self._scan_fixture(tmp_path)
            target = root / "Users" / "alice" / "Documents"
            proc = run_cli([
                "select", "--scan", str(out / "scan.json"), "--paths", str(target),
                "--output", str(tmp_path / "selection.json"), "--json",
            ], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertFalse(json.loads(proc.stdout)["ok"])

    def test_expand_returns_children(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root, out, _, _ = self._scan_fixture(tmp_path)
            target = root / "proj" / "node_modules"
            proc = run_cli([
                "expand", "--scan", str(out / "scan.json"), "--path", str(target),
                "--depth", "2", "--json",
            ], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertEqual(payload["path"], str(target))
            self.assertTrue(payload["children"])

    def test_scan_job_resume_uses_checkpoint(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root1 = helpers.make_fixture(tmp_path / "one")
            root2 = helpers.make_fixture(tmp_path / "two")
            job = tmp_path / "job.json"
            job.write_text(json.dumps({"roots": [str(root1), str(root2)]}), encoding="utf-8")
            out = tmp_path / "batch"
            first = run_cli(["scan", "--job", str(job), "--output-dir", str(out), "--min-size", "0", "--json"], helpers.SKILL_ROOT)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertTrue((out / "checkpoint.json").exists())
            second = run_cli(["scan", "--job", str(job), "--output-dir", str(out), "--min-size", "0", "--resume", "--json"], helpers.SKILL_ROOT)
            self.assertEqual(second.returncode, 0, second.stderr)
            payload = json.loads(second.stdout)
            self.assertEqual(len(payload["scans"]), 2)

    def test_empty_recycle_requires_explicit_confirmation(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            proc = run_cli(["empty-recycle", "--drive", "C:", "--confirm-text", "C:", "--json"], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            proc = run_cli(["empty-recycle", "--drive", "C:", "--confirm-text", "D:", "--yes", "--json"], helpers.SKILL_ROOT)
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertFalse(json.loads(proc.stdout)["ok"])
