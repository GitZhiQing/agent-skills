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
        proc = run_cli(
            [
                "scan",
                "--root",
                str(root),
                "--output-dir",
                str(out),
                "--min-size",
                "0",
                "--json",
            ],
            helpers.SKILL_ROOT,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        scan = json.loads((out / "scan.json").read_text(encoding="utf-8"))
        return root, out, scan

    def test_version_and_rules_check(self):
        proc = run_cli(["--version"], helpers.SKILL_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("windows-disk-cleanup", proc.stdout)
        proc = run_cli(["rules", "--check", "--json"], helpers.SKILL_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(data["count"], 200)

    def test_scan_delete_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root = helpers.make_fixture(tmp_path / "fixture")
            out = tmp_path / "out"
            proc = run_cli(
                [
                    "scan",
                    "--root",
                    str(root),
                    "--output-dir",
                    str(out),
                    "--min-size",
                    "0",
                    "--json",
                ],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertTrue(Path(payload["report"]).exists())
            scan = json.loads((out / "scan.json").read_text(encoding="utf-8"))
            paths = [
                helpers.entry_by_suffix(scan, "AppData\\Local\\Temp")["path"],
                helpers.entry_by_suffix(scan, "node_modules")["path"],
            ]
            selection = helpers.write_selection(out, scan, paths)

            dry = run_cli(
                ["delete", "--selection", str(selection), "--dry-run", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            plan = json.loads(dry.stdout)
            self.assertTrue(plan["ok"])
            self.assertEqual(len(plan["planned"]), 2)

            execute = run_cli(
                ["delete", "--selection", str(selection), "--yes", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(execute.returncode, 0, execute.stderr)
            result = json.loads(execute.stdout)
            self.assertTrue(result["ok"])
            self.assertEqual(result["summary"]["deleted"], 2)
            self.assertTrue(Path(result["cleanup_report"]).exists())
            for path in paths:
                self.assertFalse(Path(path).exists())

    def test_scan_delete_roundtrip_schema2_modes(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root = helpers.make_fixture(tmp_path / "fixture")
            out = tmp_path / "out"
            proc = run_cli(
                [
                    "scan",
                    "--root",
                    str(root),
                    "--output-dir",
                    str(out),
                    "--min-size",
                    "0",
                    "--json",
                ],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            scan = json.loads((out / "scan.json").read_text(encoding="utf-8"))
            temp = helpers.entry_by_suffix(scan, "AppData\\Local\\Temp")["path"]
            modules = helpers.entry_by_suffix(scan, "node_modules")["path"]
            selection = helpers.write_selection(
                out, scan, [temp, modules],
                mode="permanent", schema=2, modes={temp: "recycle"},
            )

            dry = run_cli(
                ["delete", "--selection", str(selection), "--dry-run", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            plan = json.loads(dry.stdout)
            self.assertTrue(plan["ok"])
            self.assertEqual(plan["modes"], {"recycle": 1, "permanent": 1})
            modes_by_path = {item["path"]: item["mode"] for item in plan["planned"]}
            self.assertEqual(modes_by_path[temp], "recycle")
            self.assertEqual(modes_by_path[modules], "permanent")

            execute = run_cli(
                ["delete", "--selection", str(selection), "--yes", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertIn(execute.returncode, (0, 1), execute.stderr)
            result = json.loads(execute.stdout)
            # 回收站在受限环境可能失败，只断言方式字段贯穿执行结果。
            item_modes = {item["path"]: item["mode"] for item in result["items"]}
            self.assertEqual(item_modes[temp], "recycle")
            self.assertEqual(item_modes[modules], "permanent")
            self.assertFalse(Path(modules).exists())

    def test_plan_check_generate_and_zero_delete(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            _, out, scan = self._scan_fixture(tmp_path)
            plan_path = helpers.write_plan(out, scan)
            check_out = tmp_path / "check"
            proc = run_cli(
                [
                    "plan",
                    "--scan",
                    str(out / "scan.json"),
                    "--plan",
                    str(plan_path),
                    "--output-dir",
                    str(check_out),
                    "--check",
                    "--json",
                ],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            checked = json.loads(proc.stdout)
            self.assertTrue(checked["ok"])
            self.assertEqual(checked["selection_file"], "")
            self.assertEqual(checked["report"], "")
            self.assertFalse(check_out.exists())

            proc = run_cli(
                [
                    "plan",
                    "--scan",
                    str(out / "scan.json"),
                    "--plan",
                    str(plan_path),
                    "--json",
                ],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["plan_id"], "recommended")
            self.assertEqual(len(payload["plan_hash"]), 64)
            self.assertEqual(payload["default_bytes"], 600)
            self.assertEqual(payload["tiers"]["safe"]["count"], 2)
            self.assertTrue(Path(payload["report"]).exists())
            selection_file = Path(payload["selection_file"])
            self.assertTrue(selection_file.exists())
            self.assertEqual(selection_file.name, "selection.plan.json")
            selection = json.loads(selection_file.read_text(encoding="utf-8"))
            self.assertEqual(selection["schema"], 3)
            self.assertEqual(selection["plan_id"], "recommended")
            self.assertEqual(selection["plan_hash"], payload["plan_hash"])
            self.assertEqual(selection["opt_ins"], [])
            self.assertFalse(selection["confirmed"])
            self.assertEqual(len(selection["paths"]), 2)
            html = Path(payload["report"]).read_text(encoding="utf-8")
            self.assertIn("磁盘清理方案", html)

            documents = helpers.entry_by_suffix(scan, "Documents")["path"]
            zero_plan = helpers.write_plan(
                out,
                scan,
                plans=[
                    {
                        "id": "recommended",
                        "title": "保留方案",
                        "summary": "没有可安全清理项。",
                        "estimated_bytes": 0,
                        "items": [
                            helpers.plan_item(
                                documents,
                                action="keep",
                                rule_recommendation="keep",
                                reason="用户文档。",
                            )
                        ],
                        "excluded": [],
                    }
                ],
                name="plan-zero.json",
            )
            zero_out = tmp_path / "zero"
            proc = run_cli(
                [
                    "plan",
                    "--scan",
                    str(out / "scan.json"),
                    "--plan",
                    str(zero_plan),
                    "--output-dir",
                    str(zero_out),
                    "--json",
                ],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            zero = json.loads(proc.stdout)
            self.assertTrue(zero["ok"])
            self.assertEqual(zero["selection_file"], "")
            self.assertEqual(zero["selected_bytes"], 0)
            self.assertTrue(Path(zero["report"]).exists())
            self.assertFalse((zero_out / "selection.plan.json").exists())

    def test_plan_delete_authorization_and_audit(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            _, out, scan = self._scan_fixture(tmp_path)
            plan_path = helpers.write_plan(out, scan)
            proc = run_cli(
                [
                    "plan",
                    "--scan",
                    str(out / "scan.json"),
                    "--plan",
                    str(plan_path),
                    "--json",
                ],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            generated = json.loads(proc.stdout)
            selection_file = Path(generated["selection_file"])
            selection = json.loads(selection_file.read_text(encoding="utf-8"))

            tampered = dict(selection)
            tampered["plan_hash"] = "0" * 64
            tampered_path = out / "selection.tampered.json"
            tampered_path.write_text(
                json.dumps(tampered, ensure_ascii=False), encoding="utf-8"
            )
            proc = run_cli(
                ["delete", "--selection", str(tampered_path), "--dry-run", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("plan_hash", json.loads(proc.stdout)["error"]["message"])

            proc = run_cli(
                ["delete", "--selection", str(selection_file), "--dry-run", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            dry = json.loads(proc.stdout)
            self.assertTrue(dry["ok"])
            self.assertEqual(dry["plan_id"], "recommended")
            self.assertEqual(dry["plan_hash"], generated["plan_hash"])
            self.assertEqual(dry["opt_ins"], [])
            self.assertEqual(dry["tiers"]["safe"]["count"], 2)

            proc = run_cli(
                [
                    "delete",
                    "--selection",
                    str(selection_file),
                    "--yes",
                    "--confirm",
                    "--json",
                ],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertTrue(result["ok"])
            self.assertEqual(result["plan_id"], "recommended")
            self.assertEqual(result["plan_hash"], generated["plan_hash"])
            cleanup = json.loads(
                Path(result["cleanup_json"]).read_text(encoding="utf-8")
            )
            self.assertEqual(cleanup["plan_id"], "recommended")
            self.assertEqual(cleanup["plan_hash"], generated["plan_hash"])
            self.assertEqual(cleanup["opt_ins"], [])

            downloads = helpers.entry_by_suffix(scan, "Downloads")["path"]
            big = helpers.entry_by_suffix(scan, "big")["path"]
            option_plan = helpers.write_plan(
                out,
                scan,
                plans=[
                    {
                        "id": "recommended",
                        "title": "含谨慎/待定项",
                        "summary": "验证 opt_ins。",
                        "estimated_bytes": 0,
                        "items": [
                            helpers.plan_item(
                                downloads,
                                rule_recommendation="caution",
                                reason="下载目录需确认。",
                            ),
                            helpers.plan_item(
                                big,
                                rule_recommendation="review",
                                needs_user_review=True,
                                reason="未识别大目录。",
                            ),
                        ],
                        "excluded": [],
                    }
                ],
                name="plan-options.json",
            )
            option_out = tmp_path / "options"
            proc = run_cli(
                [
                    "plan",
                    "--scan",
                    str(out / "scan.json"),
                    "--plan",
                    str(option_plan),
                    "--output-dir",
                    str(option_out),
                    "--include-caution",
                    "--include-review",
                    "--json",
                ],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            option = json.loads(proc.stdout)
            option_selection = json.loads(
                Path(option["selection_file"]).read_text(encoding="utf-8")
            )
            self.assertEqual(option_selection["opt_ins"], ["caution", "review"])

            missing_opt_in = dict(option_selection)
            missing_opt_in["opt_ins"] = []
            missing_path = option_out / "selection.missing-opt-in.json"
            missing_path.write_text(
                json.dumps(missing_opt_in, ensure_ascii=False), encoding="utf-8"
            )
            proc = run_cli(
                ["delete", "--selection", str(missing_path), "--dry-run", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("caution", json.loads(proc.stdout)["error"]["message"])

            proc = run_cli(
                ["delete", "--selection", str(option["selection_file"]), "--yes", "--confirm", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("allow-review", json.loads(proc.stdout)["error"]["message"])

    def test_review_requires_allow_review(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root = helpers.make_fixture(tmp_path / "fixture")
            out = tmp_path / "out"
            proc = run_cli(
                ["scan", "--root", str(root), "--output-dir", str(out), "--min-size", "0", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            scan = json.loads((out / "scan.json").read_text(encoding="utf-8"))
            big = helpers.entry_by_suffix(scan, "big")["path"]
            selection = helpers.write_selection(out, scan, [big])
            proc = run_cli(
                ["delete", "--selection", str(selection), "--yes", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertFalse(data["ok"])
            self.assertIn("allow-review", data["error"]["message"])

    def test_invalid_selection_and_missing_root(self):
        with tempfile.TemporaryDirectory(prefix="wdc-cli-") as tmp:
            tmp_path = Path(tmp)
            root = helpers.make_fixture(tmp_path / "fixture")
            out = tmp_path / "out"
            proc = run_cli(
                ["scan", "--root", str(root), "--output-dir", str(out), "--min-size", "0", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            scan = json.loads((out / "scan.json").read_text(encoding="utf-8"))
            selection = helpers.write_selection(out, scan, [str(root / "not-in-scan")])
            proc = run_cli(
                ["delete", "--selection", str(selection), "--dry-run", "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertFalse(json.loads(proc.stdout)["ok"])

            proc = run_cli(
                ["scan", "--root", str(tmp_path / "missing"), "--output-dir", str(tmp_path / "o2"), "--json"],
                helpers.SKILL_ROOT,
            )
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertFalse(json.loads(proc.stdout)["ok"])

    def test_enrich_subcommand_is_gone(self):
        proc = run_cli(["--help"], helpers.SKILL_ROOT)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("enrich", proc.stdout)
        proc = run_cli(["enrich", "--help"], helpers.SKILL_ROOT)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("invalid choice", proc.stderr)


if __name__ == "__main__":
    unittest.main()
