"""Tests for evidence.py: the importable API model-written scripts compose,
and the `check` command that guards the delivery."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from test_common import load_module

ROOT = Path(__file__).resolve().parents[1]


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def grid_doc(events):
    return {"summary": {"n_events": len(events)}, "grid": {"events": events}}


class TestEvidenceSession(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("evidence")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "out"
        (self.out / "data").mkdir(parents=True)
        self.ev = self.mod.Evidence(self.out, Path("v.mp4"), labels=False)

    def test_grid_events_filters_by_band_strength_and_budget(self):
        write_json(self.out / "data" / "changes.json", grid_doc([
            {"t": 1.9, "strength": 90, "zone": "middle-left"},
            {"t": 6.0, "strength": 77, "zone": "bottom-right"},
            {"t": 7.5, "strength": 28, "zone": "middle-left"},
            {"t": 9.9, "strength": 26, "zone": "top-center"},
        ]))
        self.assertEqual([e["t"] for e in self.ev.grid_events()], [1.9, 6.0, 7.5, 9.9])
        # a band name matches every zone in that band
        self.assertEqual([e["t"] for e in self.ev.grid_events(zone="middle")], [1.9, 7.5])
        self.assertEqual([e["t"] for e in self.ev.grid_events(zone="bottom-center")], [])
        # the budget keeps the strongest and re-sorts by time
        self.assertEqual([e["t"] for e in self.ev.grid_events(max_events=2)], [1.9, 6.0])
        self.assertEqual([e["t"] for e in self.ev.grid_events(min_strength=70)], [1.9, 6.0])

    def test_keyframe_creates_dir_records_grab_and_manifest(self):
        target = self.out / "evidence" / "keyframes" / "layout_4s.jpg"

        def fake_grab(input_path, t, path, **kwargs):
            self.assertEqual(kwargs["scale"], "1124:2000")
            Path(path).write_bytes(b"jpg")
            return {"type": "keyframe", "t": t, "file": str(path), "scale": kwargs["scale"]}

        with mock.patch.object(self.mod.grab_frames, "grab", side_effect=fake_grab), \
                mock.patch.object(self.mod, "video_dims", return_value=(2160, 3840, 30)):
            produced = self.ev.keyframe(4, name="layout")
        self.assertEqual(produced, target)
        grabs = json.loads((self.out / "data" / "grabs.json").read_text(encoding="utf-8"))
        self.assertEqual(len(grabs["grabs"]), 1)
        record = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(set(record["scripts"]), {"evidence"})
        self.assertEqual(record["scripts"]["evidence"]["status"], "ok")

    def test_crop_records_effective_zoom(self):
        calls = []

        def fake_grab(input_path, t, path, **kwargs):
            calls.append(kwargs)
            Path(path).write_bytes(b"png")
            return {"type": "crop", "t": t, "file": str(path)}

        with mock.patch.object(self.mod.grab_frames, "grab", side_effect=fake_grab):
            self.ev.crop(10.5, "900x700+60+480", zoom=4)
        self.assertEqual(calls[0]["crop"], (900, 700, 60, 480))
        grabs = json.loads((self.out / "data" / "grabs.json").read_text(encoding="utf-8"))
        crop = grabs["grabs"][0]
        self.assertEqual(crop["effective_zoom"], 2.22)
        self.assertTrue(crop["zoom_clipped"])

    def test_filmstrip_and_sheet_delegate_to_tile_frames(self):
        made = []

        def fake_tile(input_path, out_dir, times, **kwargs):
            made.append((times, kwargs["name"], kwargs.get("tag")))
            path = self.out / "evidence" / "filmstrip" / f"{kwargs['name']}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"jpg")
            return {"type": "sheet", "t": times[0], "times": times, "file": str(path)}

        with mock.patch.object(self.mod.grab_frames, "tile_frames", side_effect=fake_tile), \
                mock.patch.object(self.mod, "video_dims", return_value=(1080, 1920, 30)):
            strip = self.ev.filmstrip(9.87)
            sheet = self.ev.sheet([1.0, 2.0, 3.0], "anchors", cols=3)
        self.assertEqual(made[0][1:], ("ev", "around_9.87s"))
        self.assertEqual(len(made[0][0]), 10)  # t-0.4 .. t+1.4 every 0.2 s
        self.assertEqual(made[1][1:], ("anchors", None))
        self.assertTrue(strip.exists() and sheet.exists())

    def test_figure_returns_markdown_and_digest_echoes_it(self):
        source = self.out / "evidence" / "filmstrip" / "ann.jpg"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"jpg")
        target = self.out / "evidence" / "figures" / "fig_01_ann.jpg"

        def fake_run(cmd, **kwargs):
            self.assertIn(str(source), cmd)
            self.assertEqual(cmd[cmd.index("-vf") + 1], "scale=900:1600:flags=lanczos")
            target.write_bytes(b"jpg")

        with mock.patch.object(self.mod, "run", side_effect=fake_run), \
                mock.patch.object(self.mod, "_image_dims", return_value=(1080, 1920)):
            line = self.ev.figure(source, "7.5s 标注出现")
        self.assertEqual(line, "![7.5s 标注出现](../evidence/figures/fig_01_ann.jpg)")
        self.assertTrue(target.exists())
        self.assertEqual(self.ev.counts["figure"], 1)

    def test_digest_is_the_single_stdout_value(self):
        first = self.out / "evidence" / "figures" / "a.jpg"
        first.parent.mkdir(parents=True)
        first.write_bytes(b"jpg")
        self.ev._keep([first], "figure")
        self.ev.markdown.append("![x](../evidence/figures/a.jpg)")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            payload = self.ev.digest(round=1)
        parsed = json.loads(buffer.getvalue())  # stdout parses as one JSON value
        self.assertEqual(parsed, payload)
        self.assertEqual(parsed["produced"], {"figure": 1})
        self.assertEqual(parsed["files"], ["evidence/figures/a.jpg"])
        self.assertEqual(parsed["figures"], ["![x](../evidence/figures/a.jpg)"])
        self.assertEqual(parsed["round"], 1)

    def test_video_required_for_image_calls(self):
        bare = self.mod.Evidence(self.out, None, labels=False)
        with self.assertRaises(ValueError):
            bare.filmstrip(1.0)


class TestRecordEvidence(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("evidence")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def test_accumulates_and_counts_a_path_once(self):
        a = self.out / "a.jpg"
        a.write_bytes(b"jpg")
        self.mod.record_evidence(self.out, [a])
        b = self.out / "b.jpg"
        b.write_bytes(b"jpg")
        record = self.mod.record_evidence(self.out, [a, b])
        self.assertEqual((record["status"], len(record["outputs"])), ("ok", 2))
        # an existing manifest from the pipeline keeps its other records
        write_json(self.out / "manifest.json", {"scripts": {"pipeline": {"status": "ok"}}})
        self.mod.record_evidence(self.out, [a])
        self.assertEqual(set(json.loads((self.out / "manifest.json").read_text(
            encoding="utf-8"))["scripts"]), {"pipeline", "evidence"})

    def test_empty_file_flips_to_missing_files(self):
        empty = self.out / "empty.jpg"
        empty.write_bytes(b"")
        record = self.mod.record_evidence(self.out, [empty])
        self.assertEqual(record["status"], "missing_files")
        self.assertEqual(record["missing"], [str(empty)])


class TestIssues(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("evidence")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "out"
        (self.out / "data").mkdir(parents=True)
        self.ev = self.mod.Evidence(self.out, None, labels=False)

    def _files(self):
        evidence = self.out / "evidence" / "filmstrip" / "ann.jpg"
        figure = self.out / "evidence" / "figures" / "fig_ann.jpg"
        evidence.parent.mkdir(parents=True)
        figure.parent.mkdir(parents=True)
        evidence.write_bytes(b"jpg")
        figure.write_bytes(b"jpg")
        return evidence, figure

    def test_issue_normalises_paths_and_records_manifest(self):
        evidence, figure = self._files()
        entry = self.ev.issue(
            "P1", "标注遮挡字幕", evidence=[evidence], t=7.5, where="左下角",
            layer="画面", why="影响阅读", fix="上移标注",
            figure=f"![标注](../evidence/figures/{figure.name})")
        self.assertEqual(entry["id"], "P1-1")
        self.assertEqual(entry["evidence"], ["evidence/filmstrip/ann.jpg"])
        self.assertEqual(entry["figure"], "evidence/figures/fig_ann.jpg")
        issues, problems = self.mod.load_issues(self.out)
        self.assertEqual(problems, [])
        self.assertEqual(issues[0]["problem"], "标注遮挡字幕")
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["scripts"]["evidence"]["status"], "ok")

    def test_rerunning_the_same_issue_updates_instead_of_duplicating(self):
        evidence, figure = self._files()
        kwargs = dict(evidence=[evidence], t=7.5, where="左下角", figure=figure)
        first = self.ev.issue("P1", "同一问题", fix="旧建议", **kwargs)
        second = self.ev.issue("P1", "同一问题", fix="新建议", **kwargs)
        issues, problems = self.mod.load_issues(self.out)
        self.assertEqual(problems, [])
        self.assertEqual(len(issues), 1)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(issues[0]["fix"], "新建议")

    def test_invalid_severity_is_rejected(self):
        with self.assertRaises(ValueError):
            self.ev.issue("P3", "bad", evidence=[])

    def test_p0_frame_evidence_requires_a_figure(self):
        evidence, _ = self._files()
        self.ev.issue("P0", "缺图", evidence=[evidence])
        issues, problems = self.mod.load_issues(self.out)
        self.assertEqual(len(issues), 1)
        self.assertTrue(any("needs a figure" in problem for problem in problems))

    def test_malformed_entries_and_absolute_figure_are_structured_errors(self):
        write_json(self.out / "data" / "issues.json", {"issues": [
            None,
            {"id": "P0-1", "severity": "P0", "problem": 123, "t": "later",
             "evidence": "not-a-list", "figure": r"C:\absolute\fig.jpg"},
        ]})
        issues, problems = self.mod.load_issues(self.out)
        self.assertEqual(len(issues), 1)
        self.assertTrue(any("issue must be an object" in p for p in problems))
        self.assertTrue(any("empty problem" in p for p in problems))
        self.assertTrue(any("t must be" in p for p in problems))
        self.assertTrue(any("evidence must be a list" in p for p in problems))
        self.assertTrue(any("figure path must be relative" in p for p in problems))
        self.assertFalse(self.mod.check_out(self.out)["ok"])

    def test_issues_cli_renders_markdown_and_validation_exit_code(self):
        evidence, figure = self._files()
        self.ev.issue("P2", "细节问题", evidence=[evidence], fix="微调")
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = self.mod.main(["issues", str(self.out)])
        self.assertEqual(code, 0)
        self.assertIn("细节问题", stdout.getvalue())
        self.assertIn("evidence/filmstrip/ann.jpg", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")

        write_json(self.out / "data" / "issues.json", {"issues": [
            {"id": "P0-1", "severity": "P0", "problem": "坏问题", "evidence": []}]})
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.mod.main(["issues", str(self.out)]), 1)


class TestCheckOut(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("evidence")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def _link(self, name, target):
        analysis = self.out / "analysis"
        analysis.mkdir(parents=True, exist_ok=True)
        (analysis / name).write_text(f"# 报告\n\n![图]({target})\n[链接](https://example.com) [锚](#目录)\n",
                                     encoding="utf-8")

    def test_healthy_out_passes(self):
        (self.out / "evidence").mkdir()
        (self.out / "evidence" / "a.jpg").write_bytes(b"jpg")
        write_json(self.out / "manifest.json", {"scripts": {"pipeline": {"status": "ok"},
                                                           "transcribe": {"status": "no_speech"}}})
        self._link("REPORT.md", "../evidence/a.jpg")
        result = self.mod.check_out(self.out)
        self.assertEqual(result, {"ok": True, "problems": [],
                                  "checked": {"manifest_scripts": 2, "links": 1, "issues": 0}})

    def test_broken_link_and_unhealthy_manifest_are_reported(self):
        write_json(self.out / "manifest.json", {"scripts": {
            "grab_frames": {"status": "missing_files", "missing": ["x.jpg"]}}})
        self._link("REPORT.md", "../evidence/nope.jpg")
        result = self.mod.check_out(self.out)
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["problems"]), 3)
        self.assertTrue(any("broken link ../evidence/nope.jpg" in p for p in result["problems"]))
        self.assertTrue(any("grab_frames status missing_files" in p for p in result["problems"]))

    def test_missing_manifest_is_a_problem(self):
        result = self.mod.check_out(self.out)
        self.assertEqual(result["problems"], ["manifest.json missing"])


class TestCli(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("evidence")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def test_api_card_prints_every_public_method(self):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = self.mod.main(["--api"])
        self.assertEqual(code, 0)
        card = buffer.getvalue()
        for method in ("Evidence(", "grid_events(", "filmstrip(", "sheet(", "keyframe(",
                       "crop(", "palette(", "figure(", "issue(", "digest("):
            self.assertIn(method, card)

    def test_check_exit_codes(self):
        write_json(self.out / "manifest.json", {"scripts": {"pipeline": {"status": "ok"}}})
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            self.assertEqual(self.mod.main(["check", str(self.out)]), 0)
            self.assertEqual(self.mod.main(["check", str(self.out / "nope")]), 1)
        (self.out / "analysis").mkdir()
        (self.out / "analysis" / "REPORT.md").write_text("![x](../missing.jpg)", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.mod.main(["check", str(self.out)]), 1)

    def test_no_command_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.mod.main([]), 2)

    def test_reference_doc_stays_in_sync_with_the_card(self):
        reference = (ROOT / "references" / "scripted-evidence.md").read_text(encoding="utf-8")
        for method in ("grid_events(", "filmstrip(", "sheet(", "keyframe(", "crop(",
                       "palette(", "figure(", "digest()"):
            self.assertIn(method, reference)


if __name__ == "__main__":
    unittest.main()
