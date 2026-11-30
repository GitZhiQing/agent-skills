import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from test_common import load_module


class TestParseShowinfo(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("extract_frames")

    def test_real_format(self):
        stderr = (
            "[Parsed_showinfo_1 @ 0x22d4e004340] n:   0 pts:       0 pts_time:0            pos:   -1 fps:0.0 q:0.0\n"
            "[Parsed_showinfo_1 @ 0x22d4e004340] n:   1 pts:    5120 pts_time:1            pos:  512\n"
            "[Parsed_showinfo_1 @ 0x22d4e004340] n:  12 pts:   61440 pts_time:12           pos: 6144\n"
        )
        stamps = self.mod.parse_showinfo(stderr)
        self.assertEqual(stamps, {0: 0.0, 1: 1.0, 12: 12.0})

    def test_fractional_times(self):
        stderr = "n:   3 pts:   15360 pts_time:3.000000\n"
        self.assertEqual(self.mod.parse_showinfo(stderr), {3: 3.0})


class TestCellsFor(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("extract_frames")

    def test_mapping_and_padding(self):
        from pathlib import Path

        images = [Path("overview_01.jpg"), Path("overview_02.jpg")]
        stamps = {g: float(g) for g in range(10)}  # 10 real frames, 6 padded
        manifest = self.mod.cells_for(images, stamps, cells_per_image=8)
        self.assertEqual(manifest[0]["file"], "overview_01.jpg")
        self.assertEqual(manifest[0]["cells"][5]["t_exact"], 5.0)
        self.assertEqual(manifest[1]["cells"][0]["t_exact"], 8.0)
        self.assertIsNone(manifest[1]["cells"][2]["t_exact"])  # padded cell
        self.assertEqual(manifest[1]["cells"][2]["frame_index"], 10)


class TestParseCrop(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("extract_frames")

    def test_valid(self):
        self.assertEqual(self.mod.parse_crop("720x120+0+915"), "720:120:0:915")

    def test_invalid(self):
        with self.assertRaises(ValueError):
            self.mod.parse_crop("720x120")

    def test_rect_keeps_pixels_for_layout(self):
        self.assertEqual(self.mod.crop_rect("720x120+0+915"), (720, 120, 0, 915))


class TestStripLayout(unittest.TestCase):
    """The subtitle strip is a grid sized for the reader, not one endless column."""

    def setUp(self):
        self.mod = load_module("extract_frames")

    def test_portrait_band_two_columns_fill_long_edge(self):
        # 1080x180 band in 2 columns: 540x90 cells (text at half size, readable)
        # and as many rows as a 2000 px long edge allows
        self.assertEqual(self.mod.strip_layout(1080, 180, 2, 2000), (540, 90, 22, 44))

    def test_short_clip_stops_rows_at_frame_count(self):
        # 12 sampled frames need 6 rows of 2, not 22 rows of mostly black
        self.assertEqual(self.mod.strip_layout(1080, 180, 2, 2000, n_samples=12),
                         (540, 90, 6, 12))

    def test_odd_sizes_round_to_encodable_cells(self):
        cell_w, cell_h, rows, cells = self.mod.strip_layout(321, 23, 3, 2000)
        self.assertEqual((cell_w % 2, cell_h % 2), (0, 0))
        self.assertEqual(cells, 3 * rows)


class TestTileGraph(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("extract_frames")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def _graph_for(self, filters):
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["vf"] = cmd[cmd.index("-vf") + 1]
            return SimpleNamespace(returncode=0, stderr="", stdout="")

        with mock.patch.object(self.mod, "run", side_effect=fake_run):
            self.mod.extract_tiles(Path("in.mp4"), self.out, fps=1.0, tile="4x2",
                                   filters=filters, subdir="overview", stem="overview")
        return seen["vf"].split(",")

    def test_label_sits_after_scaling_before_showinfo_and_tile(self):
        label = "drawtext=fontfile='C\\:/f.ttf':text='%{pts\\:hms}'"
        parts = self._graph_for(["scale=360:-2:flags=lanczos", label])
        self.assertEqual(parts[0], "fps=1.0")
        self.assertLess(parts.index("scale=360:-2:flags=lanczos"), parts.index(label))
        self.assertEqual(parts[-2:], ["showinfo", "tile=4x2"])

    def test_absent_label_leaves_no_empty_segment(self):
        # no font / no drawtext -> the caller passes None and the graph stays clean
        parts = self._graph_for(["scale=360:-2:flags=lanczos", None])
        self.assertEqual(parts, ["fps=1.0", "scale=360:-2:flags=lanczos", "showinfo", "tile=4x2"])


if __name__ == "__main__":
    unittest.main()
