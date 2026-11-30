import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from test_common import load_module


class TestParseRange(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("grab_frames")

    def test_plain(self):
        self.assertEqual(self.mod.parse_range("4.0:5.3"), (4.0, 5.3))

    def test_bad_shape_raises(self):
        for spec in ("4.0", "4.0:5.3:6", "4-5", ""):
            with self.assertRaises(ValueError):
                self.mod.parse_range(spec)


class TestExpandRange(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("grab_frames")

    def test_even_step_inclusive_end(self):
        self.assertEqual(self.mod.expand_range(4.0, 5.5, 0.5), [4.0, 4.5, 5.0, 5.5])

    def test_end_not_on_step_grid(self):
        self.assertEqual(self.mod.expand_range(4.0, 5.3, 2.0), [4.0])

    def test_single_point_window(self):
        self.assertEqual(self.mod.expand_range(3.2, 3.2, 0.5), [3.2])

    def test_float_drift_is_rounded(self):
        times = self.mod.expand_range(0.0, 1.0, 0.1)
        self.assertEqual(times[-1], 1.0)
        self.assertTrue(all(round(t, 3) == t for t in times))

    def test_non_positive_step_raises(self):
        with self.assertRaises(ValueError):
            self.mod.expand_range(0.0, 1.0, 0.0)

    def test_end_before_start_raises(self):
        with self.assertRaises(ValueError):
            self.mod.expand_range(5.0, 4.0, 0.5)


class TestExpandAround(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("grab_frames")

    def test_default_span_is_ten_frames(self):
        times = self.mod.expand_around(9.87, 0.4, 1.4, 0.2)
        self.assertEqual(len(times), 10)
        self.assertAlmostEqual(times[0], 9.47)
        self.assertAlmostEqual(times[-1], 11.27)

    def test_never_below_zero_and_no_duplicates(self):
        times = self.mod.expand_around(0.1, 0.4, 1.4, 0.2)
        self.assertEqual(times[0], 0.0)
        self.assertEqual(len(times), len(set(times)))

    def test_negative_span_raises(self):
        with self.assertRaises(ValueError):
            self.mod.expand_around(1.0, -0.4, 1.4, 0.2)


class TestZoomAndScale(unittest.TestCase):
    """What a reader with a long-edge limit actually delivers."""

    def setUp(self):
        self.mod = load_module("grab_frames")

    def test_effective_zoom_capped_by_long_edge(self):
        # 900x700 at x4 is 3600 px long; a 2000 px reader delivers x2.22
        self.assertEqual(self.mod.effective_zoom((900, 700, 0, 0), 4, 2000), 2.22)

    def test_effective_zoom_untouched_when_it_fits(self):
        self.assertEqual(self.mod.effective_zoom((400, 50, 0, 0), 4, 2000), 4.0)

    def test_fit_scale_only_past_long_edge(self):
        self.assertIsNone(self.mod.fit_scale(1080, 1920, 2000))
        self.assertEqual(self.mod.fit_scale(2160, 3840, 2000), "1124:2000")


class TestGrabFilters(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("grab_frames")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name) / "cell.png"

    def test_label_and_scale_go_into_the_filter_chain(self):
        cmds = []

        def fake_run(cmd):
            cmds.append(cmd)
            self.target.write_bytes(b"png")

        with mock.patch.object(self.mod, "run", side_effect=fake_run):
            record = self.mod.grab(Path("in.mp4"), 3.0, self.target, crop=None, zoom=1,
                                   flags="neighbor", label="drawtext=text='00\\:03.0'",
                                   scale="360:-2")
        vf = cmds[0][cmds[0].index("-vf") + 1]
        self.assertEqual(vf, "scale=360:-2:flags=lanczos,drawtext=text='00\\:03.0'")
        self.assertTrue(record["labelled"])
        self.assertEqual(record["scale"], "360:-2")


class TestFilmstrip(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("grab_frames")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def test_cells_are_grabbed_then_tiled_and_tmp_is_cleaned(self):
        grabbed, cmds = [], []

        def fake_grab(input_path, t, target, **kwargs):
            grabbed.append((t, kwargs.get("scale")))
            Path(target).write_bytes(b"png")
            return {"type": "keyframe", "t": t, "file": str(target),
                    "labelled": bool(kwargs.get("label"))}

        with mock.patch.object(self.mod, "grab", side_effect=fake_grab), \
                mock.patch.object(self.mod, "run", side_effect=lambda cmd: cmds.append(cmd)), \
                mock.patch.object(self.mod, "label_filter",
                                  side_effect=lambda font, size, text=None: f"text={text}"):
            record = self.mod.filmstrip(
                Path("in.mp4"), self.out, 5.0, name="ev", before=0.4, after=1.4, step=0.2,
                tile="5x2", cell_width=360, long_edge=2000,
                font="C:/Windows/Fonts/arial.ttf", dims=(1080, 1920, 30),
            )
        self.assertEqual(len(grabbed), 10)
        self.assertEqual({scale for _, scale in grabbed}, {"360:-2"})
        self.assertIn("tile=5x2", cmds[-1])
        self.assertEqual((record["tile"], record["cell_width"], record["time_labels"]),
                         ("5x2", 360, True))
        self.assertFalse((self.out / "tmp").exists())


class TestMergeGrabs(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("grab_frames")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "grabs.json"

    def test_same_video_kept_same_file_replaced(self):
        self.mod.write_json(self.path, {
            "input": "v.mp4",
            "grabs": [{"file": "a.jpg", "t": 1}, {"file": "b.jpg", "t": 2}],
        })
        merged = self.mod.merge_grabs(self.path, Path("v.mp4"), [{"file": "b.jpg", "t": 2.5}])
        self.assertEqual([(g["file"], g["t"]) for g in merged["grabs"]],
                         [("a.jpg", 1), ("b.jpg", 2.5)])

    def test_other_video_starts_clean(self):
        self.mod.write_json(self.path, {"input": "other.mp4", "grabs": [{"file": "a.jpg"}]})
        merged = self.mod.merge_grabs(self.path, Path("v.mp4"), [{"file": "b.jpg"}])
        self.assertEqual([g["file"] for g in merged["grabs"]], ["b.jpg"])


class TestGrabRetry(unittest.TestCase):
    """Hot-fix coverage: -strict unofficial + last-frame fallback retry."""

    def setUp(self):
        self.mod = load_module("grab_frames")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.target = Path(self.tmp.name) / "frame.jpg"

    def test_strict_unofficial_in_both_branches(self):
        cmds: list[list[str]] = []

        def fake_run(cmd):
            cmds.append(cmd)
            self.target.write_bytes(b"jpg")

        with mock.patch.object(self.mod, "run", side_effect=fake_run):
            self.mod.grab(Path("in.mp4"), 1.0, self.target, crop=None, zoom=4, flags="neighbor")
            self.mod.grab(Path("in.mp4"), 1.0, self.target,
                          crop=(720, 80, 0, 930), zoom=4, flags="neighbor")
        for cmd in cmds:
            self.assertIn("-strict", cmd)
            self.assertIn("unofficial", cmd)

    def test_retry_records_t_effective(self):
        def fake_run(cmd):
            if "10.000" in cmd:  # first attempt at t=10.0 fails
                raise RuntimeError("no frame")
            self.target.write_bytes(b"jpg")  # retry at t-0.2 produces the frame

        with mock.patch.object(self.mod, "run", side_effect=fake_run):
            record = self.mod.grab(Path("in.mp4"), 10.0, self.target,
                                   crop=None, zoom=4, flags="neighbor")
        self.assertEqual(record["t"], 10.0)
        self.assertEqual(record["t_effective"], 9.8)

    def test_both_attempts_fail_raises(self):
        with mock.patch.object(self.mod, "run", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.mod.grab(Path("in.mp4"), 10.0, self.target,
                              crop=None, zoom=4, flags="neighbor")


class TestCliMutualExclusion(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("grab_frames")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.input = Path(self.tmp.name) / "in.mp4"
        self.input.write_bytes(b"0")

    def test_at_and_range_together_exit_2(self):
        with self.assertRaises(SystemExit) as ctx:
            self.mod.main([str(self.input), "--at", "1.0", "--range", "0:2.0"])
        self.assertEqual(ctx.exception.code, 2)

    def test_neither_at_nor_range_exit_2(self):
        with self.assertRaises(SystemExit) as ctx:
            self.mod.main([str(self.input)])
        self.assertEqual(ctx.exception.code, 2)

    def test_around_is_a_third_exclusive_mode(self):
        for extra in (["--at", "1.0"], ["--range", "0:2.0"]):
            with self.assertRaises(SystemExit) as ctx:
                self.mod.main([str(self.input), "--around", "1.5", *extra])
            self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
