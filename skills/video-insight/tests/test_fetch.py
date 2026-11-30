import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from test_common import load_module


class TestClassify(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("fetch")

    def test_bilibili_variants(self):
        for url in (
            "https://www.bilibili.com/video/BV1DJYe6AEgP",
            "https://bilibili.com/video/BV1DJYe6AEgP",
            "https://m.bilibili.com/video/BV1DJYe6AEgP",
            "https://b23.tv/abc123",
        ):
            platform, host = self.mod.classify(url)
            self.assertEqual(platform, "bilibili", url)

    def test_dropped_platforms(self):
        cases = {
            "https://v.douyin.com/rVWFVso/": "douyin",
            "https://www.douyin.com/video/7168743658076900608": "douyin",
            "https://www.xiaohongshu.com/explore/xyz": "xiaohongshu",
            "https://xhslink.com/abc": "xiaohongshu",
            "https://www.kuaishou.com/short-video/xyz": "kuaishou",
        }
        for url, expected in cases.items():
            platform, _ = self.mod.classify(url)
            self.assertEqual(platform, expected, url)

    def test_unknown(self):
        platform, host = self.mod.classify("https://example.com/video")
        self.assertEqual(platform, "unknown")
        self.assertEqual(host, "example.com")


class TestSupportPolicy(unittest.TestCase):
    """Every dropped platform must carry a concrete reason + re-entry rule."""

    def setUp(self):
        self.mod = load_module("fetch")

    def test_dropped_reasons_are_substantive(self):
        for platform, reason in self.mod.DROPPED.items():
            self.assertGreater(len(reason), 20, platform)
            # every reason must cite its evidence class: extractor issues,
            # absence of a link-parsing path, or lack of verification
            self.assertRegex(reason, r"yt-dlp|无链接|未验证", platform)

    def test_supported_and_dropped_are_disjoint(self):
        self.assertFalse(set(self.mod.SUPPORTED_HOSTS) & set(self.mod.DROPPED_HOSTS))


class TestBuildCmd(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("fetch")

    def test_command_shape(self):
        with mock.patch.object(self.mod, "yt_dlp_cmd", return_value=["yt-dlp"]):
            cmd = self.mod.build_cmd(
                "https://www.bilibili.com/video/BV1x",
                target=Path("out/video.mp4"),
                ytdl_format="bv*+ba/b",
                cookies_from_browser=None,
            )
        self.assertEqual(cmd[0], "yt-dlp")
        self.assertIn("--no-playlist", cmd)
        self.assertIn("--merge-output-format", cmd)
        self.assertEqual(cmd[-1], "https://www.bilibili.com/video/BV1x")

    def test_cookies_passthrough(self):
        with mock.patch.object(self.mod, "yt_dlp_cmd", return_value=["yt-dlp"]):
            cmd = self.mod.build_cmd(
                "https://www.bilibili.com/video/BV1x",
                target=Path("out/video.mp4"),
                ytdl_format="bv*+ba/b",
                cookies_from_browser="chrome",
            )
        self.assertIn("chrome", cmd)


class TestPlatformMeta(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("fetch")

    def test_pick_meta_keeps_report_fields_and_truncates_description(self):
        picked = self.mod.pick_meta({
            "title": "标题", "uploader": "作者", "upload_date": "20261130",
            "duration": 12.5, "view_count": 100, "tags": ["AI", "视频"],
            "chapters": [{"start_time": 0, "title": "开场"}],
            "description": "长" * 2500, "webpage_url": "ignored",
        })
        self.assertEqual(picked["title"], "标题")
        self.assertEqual(picked["tags"], ["AI", "视频"])
        self.assertEqual(len(picked["description"]), 2000)
        self.assertNotIn("webpage_url", picked)

    def test_fetch_platform_meta_writes_json_and_failure_is_nonfatal(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            info = {"title": "标题", "tags": ["热词"]}
            with mock.patch.object(self.mod, "build_meta_cmd", return_value=["yt-dlp", "-J"]), \
                    mock.patch.object(self.mod, "run", return_value=SimpleNamespace(
                        returncode=0, stdout=json.dumps(info), stderr="")):
                path, error = self.mod.fetch_platform_meta("https://b23.tv/x", None, out)
            self.assertIsNone(error)
            self.assertEqual(path, out / "meta.platform.json")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["tags"], ["热词"])

            with mock.patch.object(self.mod, "build_meta_cmd", return_value=["yt-dlp", "-J"]), \
                    mock.patch.object(self.mod, "run", return_value=SimpleNamespace(
                        returncode=1, stdout="", stderr="metadata failed")):
                path, error = self.mod.fetch_platform_meta("https://b23.tv/x", None, out)
            self.assertIsNone(path)
            self.assertIn("metadata failed", error)
            self.assertFalse((out / "meta.platform.json").exists())


if __name__ == "__main__":
    unittest.main()
