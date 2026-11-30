import importlib.util
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def load_module(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class TestSlugify(unittest.TestCase):
    def setUp(self):
        self.common = load_module("_common")

    def test_plain(self):
        self.assertEqual(self.common.slugify("2.mp4"), "2")

    def test_spaces_and_punctuation(self):
        self.assertEqual(self.common.slugify("my video (final).mp4"), "my_video_final")

    def test_cjk_kept(self):
        self.assertEqual(self.common.slugify("视频一.mp4"), "视频一")

    def test_fallback(self):
        self.assertEqual(self.common.slugify("???"), "video")


class TestManifest(unittest.TestCase):
    def setUp(self):
        self.common = load_module("_common")

    def test_ok_record(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = tmp_path / "out.bin"
            target.write_bytes(b"x")
            record = self.common.update_manifest(tmp_path, "probe", status="ok", outputs=[target])
            self.assertEqual(record["status"], "ok")
            manifest = self.common.read_json(tmp_path / "manifest.json")
            self.assertEqual(manifest["scripts"]["probe"]["status"], "ok")

    def test_missing_output_flips_status(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            record = self.common.update_manifest(
                tmp_path, "extract", status="ok", outputs=[tmp_path / "nope.jpg"]
            )
            self.assertEqual(record["status"], "missing_files")
            self.assertEqual(len(record["missing"]), 1)

    def test_second_run_keeps_first(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            f1 = tmp_path / "a.json"; f1.write_text("{}")
            f2 = tmp_path / "b.json"; f2.write_text("{}")
            self.common.update_manifest(tmp_path, "probe", status="ok", outputs=[f1])
            self.common.update_manifest(tmp_path, "palette", status="ok", outputs=[f2])
            manifest = self.common.read_json(tmp_path / "manifest.json")
            self.assertEqual(set(manifest["scripts"]), {"probe", "palette"})

    def test_empty_file_counts_as_missing(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            empty = tmp_path / "empty.jpg"
            empty.write_bytes(b"")
            record = self.common.update_manifest(tmp_path, "x", status="ok", outputs=[empty])
            self.assertEqual(record["status"], "missing_files")


class TestGetConfig(unittest.TestCase):
    def setUp(self):
        self.common = load_module("_common")

    def test_env_var_wins_over_env_file(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("TEST_KEY=from_file\n", encoding="utf-8")
            with mock.patch.object(self.common, "SKILL_DIR", Path(tmp)), \
                    mock.patch.dict(os.environ, {"TEST_KEY": "from_env"}):
                self.assertEqual(self.common.get_config("TEST_KEY"), "from_env")

    def test_env_file_value_and_quote_stripping(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text(
                '# comment\nTEST_A="quoted"\nTEST_B = \'single\'\n'
                "TEST_C=bare\nMALFORMED_LINE\n\n",
                encoding="utf-8",
            )
            with mock.patch.object(self.common, "SKILL_DIR", Path(tmp)), \
                    mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(self.common.get_config("TEST_A"), "quoted")
                self.assertEqual(self.common.get_config("TEST_B"), "single")
                self.assertEqual(self.common.get_config("TEST_C"), "bare")
                self.assertIsNone(self.common.get_config("TEST_MISSING"))
                self.assertEqual(
                    self.common.get_config("TEST_MISSING", "fallback"), "fallback"
                )


class TestTimeLabels(unittest.TestCase):
    """Burned-in timestamps: when they are possible and how they are escaped."""

    def setUp(self):
        self.common = load_module("_common")

    def test_fmt_label_minutes_seconds_tenths(self):
        self.assertEqual(self.common.fmt_label(7.27), "00:07.3")
        self.assertEqual(self.common.fmt_label(0.0), "00:00.0")
        self.assertEqual(self.common.fmt_label(59.96), "01:00.0")
        self.assertEqual(self.common.fmt_label(3661.26), "01:01:01.3")

    def test_find_font_first_existing(self):
        with TemporaryDirectory() as tmp:
            candidates = (str(Path(tmp) / "none.ttf"), str(Path(tmp) / "there.ttf"))
            with mock.patch.object(self.common, "FONT_CANDIDATES", candidates):
                self.assertIsNone(self.common.find_font())
                (Path(tmp) / "there.ttf").write_bytes(b"x")
                self.assertEqual(self.common.find_font(), candidates[1])

    def test_label_filter_needs_font_and_drawtext(self):
        with mock.patch.object(self.common, "has_filter", return_value=False):
            self.assertIsNone(self.common.label_filter("C:/f.ttf", 16))
        with mock.patch.object(self.common, "has_filter", return_value=True):
            self.assertIsNone(self.common.label_filter(None, 16))

    def test_label_filter_escapes_colons(self):
        with mock.patch.object(self.common, "has_filter", return_value=True):
            literal = self.common.label_filter("C:/f.ttf", 16, text="00:07.3")
            pts = self.common.label_filter("C:/f.ttf", 16)
        self.assertIn("fontfile='C\\:/f.ttf'", literal)
        self.assertIn("text='00\\:07.3'", literal)
        self.assertIn("text='%{pts\\:hms}'", pts)

    def test_has_filter_reads_the_filter_table(self):
        table = ("Filters:\n  TSC drawtext      V..V Render text onto video\n"
                 "  ..C scale         V->V Scale the input video size\n")
        fake = mock.Mock(stdout=table)
        with mock.patch.object(self.common, "run", return_value=fake), \
                mock.patch.object(self.common, "_FILTER_CACHE", {}):
            self.assertTrue(self.common.has_filter("drawtext"))
            self.assertTrue(self.common.has_filter("scale"))
            self.assertFalse(self.common.has_filter("nope"))

    def test_has_filter_false_without_ffmpeg(self):
        with mock.patch.object(self.common, "run", side_effect=FileNotFoundError("ffmpeg")), \
                mock.patch.object(self.common, "_FILTER_CACHE", {}):
            self.assertFalse(self.common.has_filter("drawtext"))


if __name__ == "__main__":
    unittest.main()
