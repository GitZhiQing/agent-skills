from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

import helpers

helpers.setup_env()

from disk_cleanup.plan import (
    PlanError,
    authorize_plan_selection,
    build_selection_payload,
    load_plan,
    validate_plan,
)
from disk_cleanup.selection import Selection, validate_selection


class PlanTests(unittest.TestCase):
    def _fixture_scan(self, tmp: Path):
        root = helpers.make_fixture(tmp / "fixture")
        out = tmp / "out"
        scan = helpers.scan_fixture(root, output_dir=out)
        helpers.write_scan(scan, out)
        return json.loads((out / "scan.json").read_text(encoding="utf-8"))

    def _entry(self, scan, suffix):
        return helpers.entry_by_suffix(scan, suffix)

    def _base_plan(self, scan):
        temp = self._entry(scan, "AppData\\Local\\Temp")
        modules = self._entry(scan, "node_modules")
        pip_cache = self._entry(scan, "pip\\Cache")
        venv = self._entry(scan, ".venv")
        downloads = self._entry(scan, "Downloads")
        big = self._entry(scan, "big")
        documents = self._entry(scan, "Documents")
        desktop = self._entry(scan, "Desktop")
        items = [
            helpers.plan_item(temp["path"]),
            helpers.plan_item(modules["path"]),
            helpers.plan_item(pip_cache["path"]),
            helpers.plan_item(venv["path"]),
            helpers.plan_item(
                downloads["path"],
                rule_recommendation="caution",
                reason="下载目录可能含用户文件，逐项确认后再删。",
            ),
            helpers.plan_item(
                big["path"],
                rule_recommendation="review",
                needs_user_review=True,
                reason="未识别的大目录，需用户逐项确认。",
            ),
            helpers.plan_item(
                documents["path"],
                action="keep",
                rule_recommendation="keep",
                reason="用户文档，保留。",
            ),
        ]
        estimated = 0
        for item in items:
            if item["action"] == "delete":
                for entry in scan["entries"]:
                    if entry["path"] == item["path"]:
                        estimated += int(entry.get("size") or 0)
        return {
            "schema": 1,
            "scan_id": scan["scan_id"],
            "goal": {"target_bytes": 10 * 1024**3, "risk": "balanced"},
            "recommended": "recommended",
            "plans": [
                {
                    "id": "recommended",
                    "title": "推荐：清缓存与构建产物",
                    "summary": "默认清可再生成项，谨慎项与待定项单列。",
                    "estimated_bytes": estimated,
                    "needs_admin": [],
                    "needs_close": [],
                    "items": items,
                    "excluded": [
                        {"path": desktop["path"], "reason": "桌面文件，保留。"}
                    ],
                    "notes": ["回收站模式需清空回收站才释放空间。"],
                }
            ],
        }

    def test_valid_plan_tiers_payload_and_hash(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))
            validation = validate_plan(scan, self._base_plan(scan))
            self.assertTrue(validation.ok, validation.errors)
            info = validation.info()
            self.assertEqual(info.tiers["safe"].count, 4)
            self.assertEqual(info.tiers["safe"].bytes, 830)
            self.assertEqual(info.tiers["caution"].count, 1)
            self.assertEqual(info.tiers["review"].count, 1)
            self.assertEqual(info.estimated_bytes, 830 + 300 + 2 * 1024 * 1024)
            self.assertEqual(len(info.plan_hash), 64)

            payload = build_selection_payload(scan, validation)
            self.assertEqual(payload["schema"], 3)
            self.assertEqual(payload["plan_id"], "recommended")
            self.assertEqual(payload["plan_hash"], info.plan_hash)
            self.assertEqual(payload["opt_ins"], [])
            self.assertEqual(len(payload["paths"]), 4)
            self.assertFalse(payload["confirmed"])

            payload_all = build_selection_payload(
                scan, validation, include_caution=True, include_review=True
            )
            self.assertEqual(payload_all["opt_ins"], ["caution", "review"])
            self.assertEqual(len(payload_all["paths"]), 6)

            edited = deepcopy(self._base_plan(scan))
            edited["plans"][0]["title"] = "改过的标题"
            changed = validate_plan(scan, edited)
            self.assertNotEqual(changed.info().plan_hash, info.plan_hash)

    def test_outside_scan_path_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))
            plan = self._base_plan(scan)
            plan["plans"][0]["items"].append(
                helpers.plan_item(str(Path(scan["root"]) / "not-in-scan"))
            )
            validation = validate_plan(scan, plan)
            self.assertFalse(validation.ok)
            self.assertTrue(
                any("不在本次扫描结果中" in item["reason"] for item in validation.errors)
            )

    def test_keep_path_cannot_be_deleted(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))
            plan = self._base_plan(scan)
            for item in plan["plans"][0]["items"]:
                if item["rule_recommendation"] == "keep":
                    item["action"] = "delete"
                    item["evidence"] = ["测试证据"]
                    item["reason"] = "试图删除保留项。"
            validation = validate_plan(scan, plan)
            self.assertFalse(validation.ok)
            reasons = " ".join(item["reason"] for item in validation.errors)
            self.assertTrue("保留" in reasons or "不可选择" in reasons)

    def test_agent_cannot_upgrade_rule_tier(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))
            plan = self._base_plan(scan)
            for item in plan["plans"][0]["items"]:
                if item["rule_recommendation"] == "review":
                    item["rule_recommendation"] = "safe"
            validation = validate_plan(scan, plan)
            self.assertFalse(validation.ok)
            reasons = " ".join(item["reason"] for item in validation.errors)
            self.assertIn("只能降级", reasons)

    def test_review_delete_needs_user_review_flag(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))
            plan = self._base_plan(scan)
            for item in plan["plans"][0]["items"]:
                if item["rule_recommendation"] == "review":
                    item["needs_user_review"] = False
            validation = validate_plan(scan, plan)
            self.assertFalse(validation.ok)
            reasons = " ".join(item["reason"] for item in validation.errors)
            self.assertIn("needs_user_review", reasons)

    def test_duplicate_evidence_and_url_are_rejected(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))

            duplicate = self._base_plan(scan)
            duplicate["plans"][0]["items"].append(
                helpers.plan_item(self._entry(scan, "AppData\\Local\\Temp")["path"])
            )
            validation = validate_plan(scan, duplicate)
            self.assertFalse(validation.ok)
            self.assertTrue(any("重复" in item["reason"] for item in validation.errors))

            evidence = self._base_plan(scan)
            evidence["plans"][0]["items"][0]["evidence"] = [
                "参见 https://example.com/cache"
            ]
            validation = validate_plan(scan, evidence)
            self.assertFalse(validation.ok)
            self.assertTrue(any("http" in item["reason"] for item in validation.errors))

            missing = self._base_plan(scan)
            missing["plans"][0]["items"][0]["evidence"] = []
            validation = validate_plan(scan, missing)
            self.assertFalse(validation.ok)
            self.assertTrue(
                any("至少需要 1 条 evidence" in item["reason"] for item in validation.errors)
            )

    def test_sensitive_path_is_rejected(self):
        path = r"C:\Users\alice\AppData\Local\Google\Chrome\User Data\Default"
        scan = {
            "schema": 1,
            "scan_id": "sensitive-scan",
            "root": r"C:\Users\alice\AppData\Local",
            "entries": [
                {
                    "path": path,
                    "recommendation": "safe",
                    "selectable": True,
                    "size": 10,
                    "title": "browser profile",
                    "category": "浏览器缓存",
                }
            ],
        }
        plan = {
            "schema": 1,
            "scan_id": "sensitive-scan",
            "goal": {"target_bytes": 0, "risk": "balanced"},
            "recommended": "recommended",
            "plans": [
                {
                    "id": "recommended",
                    "title": "测试",
                    "summary": "测试敏感目录",
                    "estimated_bytes": 10,
                    "items": [helpers.plan_item(path)],
                    "excluded": [],
                }
            ],
        }
        validation = validate_plan(scan, plan)
        self.assertFalse(validation.ok)
        self.assertTrue(any("敏感" in item["reason"] for item in validation.errors))

    def test_inspect_git_marker_is_rejected_and_mismatch_is_flagged(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))
            modules = self._entry(scan, "node_modules")["path"]
            inspect = {
                "schema": 1,
                "scan_id": scan["scan_id"],
                "targets": [
                    {
                        "path": modules,
                        "markers": [],
                        "child_dirs": [".git"],
                        "sensitive": False,
                        "truncated": False,
                    }
                ],
            }
            validation = validate_plan(scan, self._base_plan(scan), inspect)
            self.assertFalse(validation.ok)
            self.assertTrue(any(".git" in item["reason"] for item in validation.errors))

            mismatch = dict(inspect)
            mismatch["scan_id"] = "other"
            validation = validate_plan(scan, self._base_plan(scan), mismatch)
            self.assertFalse(validation.ok)
            self.assertTrue(any("scan_id" in item["reason"] for item in validation.errors))

    def test_too_many_delete_items_is_rejected(self):
        paths = [rf"C:\Temp\cache{index:02d}" for index in range(31)]
        scan = {
            "schema": 1,
            "scan_id": "many-scan",
            "root": r"C:\Temp",
            "entries": [
                {
                    "path": path,
                    "recommendation": "safe",
                    "selectable": True,
                    "size": 1,
                    "title": "cache",
                    "category": "应用缓存",
                }
                for path in paths
            ],
        }
        plan = {
            "schema": 1,
            "scan_id": "many-scan",
            "goal": {"target_bytes": 0, "risk": "balanced"},
            "recommended": "recommended",
            "plans": [
                {
                    "id": "recommended",
                    "title": "测试",
                    "summary": "测试上限",
                    "items": [helpers.plan_item(path) for path in paths],
                    "excluded": [],
                }
            ],
        }
        validation = validate_plan(scan, plan)
        self.assertFalse(validation.ok)
        self.assertTrue(
            any("最多 30" in item["reason"] for item in validation.errors)
        )

    def test_authorize_checks_hash_subset_and_opt_ins(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))
            validation = validate_plan(scan, self._base_plan(scan))
            payload = build_selection_payload(scan, validation, include_caution=True)
            selection = Selection(
                scan_id=payload["scan_id"],
                paths=payload["paths"],
                mode="recycle",
                schema=3,
                plan_id=payload["plan_id"],
                plan_file=payload["plan_file"],
                plan_hash=payload["plan_hash"],
                opt_ins=payload["opt_ins"],
                confirmed=True,
            )
            delete_validation = validate_selection(scan, selection)
            metadata = authorize_plan_selection(scan, selection, validation, delete_validation)
            self.assertEqual(metadata["plan_id"], "recommended")
            self.assertEqual(metadata["plan_hash"], validation.info().plan_hash)
            self.assertEqual(metadata["opt_ins"], ["caution"])

            tampered = Selection(
                scan_id=selection.scan_id,
                paths=selection.paths,
                schema=3,
                plan_id=selection.plan_id,
                plan_file=selection.plan_file,
                plan_hash="b" * 64,
                opt_ins=selection.opt_ins,
                confirmed=True,
            )
            with self.assertRaises(PlanError) as ctx:
                authorize_plan_selection(scan, tampered, validation, delete_validation)
            self.assertIn("plan_hash", str(ctx.exception))

            missing_opt_in = Selection(
                scan_id=selection.scan_id,
                paths=selection.paths,
                schema=3,
                plan_id=selection.plan_id,
                plan_file=selection.plan_file,
                plan_hash=selection.plan_hash,
                opt_ins=[],
                confirmed=True,
            )
            with self.assertRaises(PlanError) as ctx:
                authorize_plan_selection(
                    scan, missing_opt_in, validation, delete_validation
                )
            self.assertIn("caution", str(ctx.exception))

            outside = Selection(
                scan_id=selection.scan_id,
                paths=selection.paths
                + [self._entry(scan, "proj")["path"]],
                schema=3,
                plan_id=selection.plan_id,
                plan_file=selection.plan_file,
                plan_hash=selection.plan_hash,
                opt_ins=selection.opt_ins,
                confirmed=True,
            )
            outside_validation = validate_selection(scan, outside)
            with self.assertRaises(PlanError) as ctx:
                authorize_plan_selection(scan, outside, validation, outside_validation)
            self.assertIn("方案外路径", str(ctx.exception))

    def test_zero_delete_plan_is_allowed(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            scan = self._fixture_scan(Path(tmp))
            documents = self._entry(scan, "Documents")["path"]
            plan = {
                "schema": 1,
                "scan_id": scan["scan_id"],
                "goal": {"target_bytes": 0, "risk": "conservative"},
                "recommended": "recommended",
                "plans": [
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
            }
            validation = validate_plan(scan, plan)
            self.assertTrue(validation.ok, validation.errors)
            info = validation.info()
            self.assertEqual(info.tiers["safe"].count, 0)
            self.assertEqual(info.estimated_bytes, 0)
            payload = build_selection_payload(scan, validation)
            self.assertEqual(payload["paths"], [])
            self.assertEqual(payload["opt_ins"], [])

    def test_load_plan_rejects_wrong_schema(self):
        with tempfile.TemporaryDirectory(prefix="wdc-plan-") as tmp:
            path = Path(tmp) / "plan.json"
            path.write_text(
                json.dumps({"schema": 2, "scan_id": "x", "plans": []}),
                encoding="utf-8",
            )
            with self.assertRaises(PlanError) as ctx:
                load_plan(str(path))
            self.assertIn("schema", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
