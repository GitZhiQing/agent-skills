from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import helpers

helpers.setup_env()

from disk_cleanup.model import (
    DeleteItem,
    DeleteResult,
    Entry,
    ScanResult,
    ScanStats,
)
from disk_cleanup.plan import load_plan, validate_plan
from disk_cleanup.report import (
    _entry_for_js,
    build_plan_payload,
    select_report_entries,
    summarize_entries,
    write_cleanup_outputs,
    write_plan_outputs,
    write_scan_outputs,
)


def report_data(html: str) -> dict:
    marker = "const DATA = "
    start = html.index(marker) + len(marker)
    end = html.index("\n", start)
    raw = html[start:end].strip()
    if raw.endswith(";"):
        raw = raw[:-1]
    return json.loads(raw)


def sample_scan(root: str) -> ScanResult:
    entry = Entry(
        path=root.rstrip("/\\") + "\\cache",
        name="cache",
        kind="dir",
        role="cleanup",
        is_top_level=True,
        size=12345,
        files=3,
        dirs=1,
        size_known=True,
        title="测试缓存",
        category="测试",
        scope="user",
        description="说明 <script>alert(1)</script>",
        action="可以删除",
        risk="可重新生成",
        recommendation="safe",
        selectable=True,
        method="permanent",
        depth=1,
    )
    return ScanResult(
        schema=1,
        scan_id="scan-test-0001",
        root=root,
        root_display=root,
        output_dir="",
        started_at="2026-10-27T10:00:00+08:00",
        finished_at="2026-10-27T10:00:01+08:00",
        duration_s=1.0,
        volume={"total": 1000, "used": 500, "free": 500, "root": root, "label": "Test", "filesystem": "NTFS", "drive_type": "fixed"},
        environment={"platform": "nt", "admin": False, "python": "3.13", "drive_type": "fixed", "drive_type_label": "本地磁盘"},
        options={"min_size": 1, "listing_depth": 3, "max_entries": 1500, "max_seconds": 0, "exclude": []},
        stats=ScanStats(dirs=1, files=3, bytes=12345),
        entries=[entry],
        notes=["note"],
        rules_version="2026-10-27",
    )


class ReportTests(unittest.TestCase):
    def test_summary_covers_five_tiers_and_suggest_is_actionable(self):
        entry = Entry(
            path=r"C:\Windows.old",
            name="Windows.old",
            role="cleanup",
            size=100,
            selectable=True,
            recommendation="suggest",
        )
        summary = summarize_entries([entry])
        self.assertEqual(summary["suggest_count"], 1)
        self.assertEqual(summary["suggest_bytes"], 100)
        self.assertEqual(summary["counts"]["suggest"], 1)
        js = _entry_for_js(entry)
        self.assertTrue(js["is_actionable"])
        self.assertEqual(js["recommendation_label"], "建议清理")

    def test_scan_report_is_standalone_and_escaped(self):
        with tempfile.TemporaryDirectory(prefix="wdc-report-") as tmp:
            out = Path(tmp) / "out"
            outputs = write_scan_outputs(sample_scan(r"C:\Temp"), str(out))
            html = Path(outputs["report_html"]).read_text(encoding="utf-8")
            self.assertIn("磁盘扫描报告", html)
            self.assertIn("scan-test-0001", html)
            self.assertIn("\\u003cscript", html)
            self.assertNotIn("__TITLE__", html)
            self.assertNotIn("/*__WINDOWS_DISK_CLEANUP_DATA__*/", html)
            # 报告完全离线：无外部脚本/样式/字体/图片 URL。
            self.assertNotIn("http://", html)
            self.assertNotIn("https://", html)
            self.assertNotIn("<script src=", html)
            self.assertNotIn("<link ", html)
            self.assertIn("<style>", html)
            # 核心交互仍在。
            for text in ("复制选中路径", "移入回收站", "彻底删除", "全部建议档", "归属", "性质", "生态"):
                self.assertIn(text, html)
            self.assertNotIn("AI 定档", html)
            self.assertNotIn("AI 参考", html)
            self.assertTrue(Path(outputs["scan_json"]).exists())

    def test_report_templates_have_no_external_resources(self):
        assets = helpers.SKILL_ROOT / "assets"
        for name in ("report.template.html", "cleanup.template.html"):
            text = (assets / name).read_text(encoding="utf-8")
            with self.subTest(template=name):
                self.assertNotIn("http://", text)
                self.assertNotIn("https://", text)
                self.assertNotIn("<script src=", text)
                self.assertNotIn("@import", text)
                self.assertNotIn("cdn.", text.lower())

    def test_cleanup_report_renders_statuses(self):
        with tempfile.TemporaryDirectory(prefix="wdc-report-") as tmp:
            out = Path(tmp) / "out"
            item = DeleteItem(
                path=r"C:\Temp\cache",
                title="测试缓存",
                category="测试",
                recommendation="safe",
                size=100,
                status="deleted",
                freed=100,
            )
            result = DeleteResult(
                schema=1,
                scan_id="scan-test-0001",
                root=r"C:\Temp",
                mode="permanent",
                started_at="2026-10-27T10:00:00+08:00",
                finished_at="2026-10-27T10:00:01+08:00",
                duration_s=1.0,
                dry_run=False,
                confirmed=True,
                volume_before={"total": 1000, "used": 500, "free": 500, "root": "C:/"},
                volume_after={"total": 1000, "used": 400, "free": 600, "root": "C:/"},
                items=[item],
                notes=["彻底删除不可恢复。"],
            )
            outputs = write_cleanup_outputs(result, str(out), r"C:\Temp", "2026-10-27")
            html = Path(outputs["cleanup_html"]).read_text(encoding="utf-8")
            self.assertIn("清理报告", html)
            self.assertIn("已删除", html)
            self.assertIn("测试缓存", html)
            self.assertIn("2026-10-27", html)
            self.assertNotIn("__TITLE__", html)
            self.assertNotIn("http://", html)
            self.assertNotIn("https://", html)
            self.assertNotIn("<script src=", html)
            self.assertNotIn("<link ", html)
            self.assertTrue(Path(outputs["cleanup_json"]).exists())

    def _plan_fixture(self, tmp: Path):
        root = helpers.make_fixture(tmp / "fixture")
        out = tmp / "out"
        scan_result = helpers.scan_fixture(root, output_dir=out)
        helpers.write_scan(scan_result, out)
        scan = json.loads((out / "scan.json").read_text(encoding="utf-8"))
        temp = helpers.entry_by_suffix(scan, "AppData\\Local\\Temp")
        modules = helpers.entry_by_suffix(scan, "node_modules")
        downloads = helpers.entry_by_suffix(scan, "Downloads")
        big = helpers.entry_by_suffix(scan, "big")
        documents = helpers.entry_by_suffix(scan, "Documents")
        plans = [
            {
                "id": "recommended",
                "title": "推荐：缓存与构建产物",
                "summary": "默认清可再生成项，谨慎项与待定项单列。",
                "estimated_bytes": 0,
                "needs_admin": [r"C:\Windows\Temp"],
                "needs_close": ["Chrome"],
                "items": [
                    helpers.plan_item(
                        temp["path"],
                        evidence=[
                            "规则 dev-temp：临时目录，可再生成。",
                            "<script>alert(1)</script> 只是文本证据。",
                        ],
                    ),
                    helpers.plan_item(modules["path"]),
                    helpers.plan_item(
                        downloads["path"],
                        rule_recommendation="caution",
                        reason="下载目录可能含用户文件，需确认。",
                    ),
                    helpers.plan_item(
                        big["path"],
                        rule_recommendation="review",
                        needs_user_review=True,
                        reason="未识别的大目录，需逐项确认。",
                    ),
                    helpers.plan_item(
                        documents["path"],
                        action="keep",
                        rule_recommendation="keep",
                        reason="用户文档，保留。",
                    ),
                ],
                "excluded": [
                    {"path": helpers.entry_by_suffix(scan, "Desktop")["path"], "reason": "桌面文件。"}
                ],
                "notes": ["回收站模式需清空回收站才释放空间。"],
            }
        ]
        plan_path = helpers.write_plan(out, scan, plans=plans)
        validation = validate_plan(scan, load_plan(str(plan_path)))
        self.assertTrue(validation.ok, validation.errors)
        return scan, scan_result, out, validation, plan_path

    def test_plan_report_writes_only_html_and_forces_plan_items(self):
        with tempfile.TemporaryDirectory(prefix="wdc-report-") as tmp:
            scan, scan_result, out, validation, plan_path = self._plan_fixture(Path(tmp))
            scan_json = out / "scan.json"
            report_html = out / "report.html"
            before = scan_json.read_bytes()
            report_before = report_html.read_bytes()
            inspect_data = {
                "schema": 1,
                "scan_id": scan["scan_id"],
                "targets": [
                    {
                        "path": helpers.entry_by_suffix(scan, "big")["path"],
                        "markers": ["README.md"],
                        "child_dirs": ["Cache"],
                        "ext_histogram": [{"ext": ".bin", "bytes": 100, "files": 1}],
                        "top_files": [{"name": "old.bin", "size": 100}],
                        "recent_30d_ratio": 0.0,
                        "truncated": True,
                        "sensitive": False,
                        "untrusted": True,
                        "snippets": ["<script>alert(2)</script>"],
                    }
                ],
            }
            payload = build_plan_payload(
                validation,
                plan_file=str(plan_path),
                scan_file=str(scan_json),
                inspect_data=inspect_data,
            )
            outputs = write_plan_outputs(scan_result, payload, str(out), max_entries=1)
            html = Path(outputs["plan_html"]).read_text(encoding="utf-8")
            data = report_data(html)

            self.assertEqual(before, scan_json.read_bytes())
            self.assertEqual(report_before, report_html.read_bytes())
            self.assertEqual(data["kind"], "plan")
            self.assertEqual(data["meta"]["plan_id"], "recommended")
            self.assertEqual(len(data["meta"]["plan_hash"]), 64)
            self.assertEqual(data["plan"]["active"], "recommended")
            self.assertEqual(len(data["plan"]["plans"]), 1)

            plan = data["plan"]["plans"][0]
            tiers = [item["tier"] for item in plan["items"]]
            self.assertEqual(tiers, ["safe", "safe", "caution", "review", ""])
            self.assertEqual(plan["estimated_bytes"], 600 + 300 + 2 * 1024 * 1024)

            forced = {item["path"] for item in plan["items"]}
            reported = {entry["path"] for entry in data["entries"]}
            self.assertEqual(reported, forced)
            big_path = helpers.entry_by_suffix(scan, "big")["path"]
            big_entry = next(
                entry for entry in data["entries"] if entry["path"] == big_path
            )
            self.assertTrue(big_entry["inspect"]["truncated"])
            self.assertEqual(big_entry["inspect"]["snippets"], ["<script>alert(2)</script>"])

            self.assertIn("\\u003cscript", html)
            self.assertNotIn("<script>alert", html)
            self.assertNotIn("__TITLE__", html)
            self.assertNotIn("http://", html)
            self.assertNotIn("https://", html)
            self.assertNotIn("<script src=", html)
            self.assertNotIn("<link ", html)
            self.assertIn("磁盘清理方案", html)
            for text in ("采用推荐方案", "加入谨慎项", "待定项（逐项确认，不会默认选中）", "校验警告"):
                self.assertIn(text, html)

    def test_plan_report_source_defaults_safe_and_payload_schema(self):
        assets = helpers.SKILL_ROOT / "assets"
        text = (assets / "report.template.html").read_text(encoding="utf-8")
        self.assertIn('item.tier === "safe" || (includeCaution && item.tier === "caution")', text)
        self.assertIn("activatePlan(PLAN.active, false)", text)
        self.assertIn("$(\"confirm\").checked = false;", text)
        self.assertIn("schema: 3", text)
        self.assertIn("schema: 2", text)
        self.assertIn("planDeleteSet()", text)
        self.assertIn("paths.every((p) => allowed.has(p))", text)
        self.assertIn('tier === "caution"', text)
        self.assertIn('tier === "review"', text)
        self.assertNotIn("innerHTML", text)


if __name__ == "__main__":
    unittest.main()
