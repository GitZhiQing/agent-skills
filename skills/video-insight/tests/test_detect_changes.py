import unittest

from test_common import load_module


def frames_from(pairs):
    """(t, v) pairs -> frames list like collect_frames produces."""
    return [{"t": t, "v": v} for t, v in pairs]


class TestMergeEvents(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("detect_changes")

    def test_two_mp4_burst_pattern(self):
        # Expected values are 2.mp4 (33.3s, 720x1280, 30fps K-line short):
        # 0.37(3.3) 1.93(4.3) 2.97(2.4) 4.57(7.8) 9.63(1.9) 9.87(2.9)
        # 12.00(0.8)+12.10(1.8) 14.80–14.97(3.0–4.7) 18.20(0.7) 20.37(3.7)
        # bursts span several consecutive frames (30fps -> 0.033s apart)
        frames = frames_from([
            (0.37, 3.3), (1.93, 4.3), (2.13, 1.2), (2.17, 0.9), (2.23, 0.9),
            (2.27, 0.6), (2.33, 0.6), (2.97, 2.4), (4.57, 7.8),
            (9.63, 1.9), (9.87, 2.9),
            (12.00, 0.8), (12.03, 0.9), (12.07, 1.2), (12.10, 1.8),
            (14.80, 3.0), (14.83, 2.5), (14.87, 3.4), (14.90, 3.9), (14.93, 3.6), (14.97, 4.7),
            (18.20, 0.7), (20.37, 3.7),
        ])
        events = self.mod.merge_events(frames, threshold=0.55, merge_gap=0.15)
        starts = [round(e["t_start"], 2) for e in events]
        peaks = [round(e["peak"], 1) for e in events]
        self.assertEqual(
            starts,
            [0.37, 1.93, 2.13, 2.97, 4.57, 9.63, 9.87, 12.0, 14.8, 18.2, 20.37],
        )
        self.assertEqual(
            peaks,
            [3.3, 4.3, 1.2, 2.4, 7.8, 1.9, 2.9, 1.8, 4.7, 0.7, 3.7],
        )

    def test_gap_rule(self):
        # 0.10s apart merges into one event; 0.20s apart stays separate
        # (2.mp4 keeps 6.40/6.60 and 9.63/9.87 as distinct events)
        frames = frames_from([(1.0, 2.0), (1.1, 1.0), (2.0, 2.0), (2.2, 1.0)])
        events = self.mod.merge_events(frames, threshold=0.55, merge_gap=0.15)
        self.assertEqual([e["t_start"] for e in events], [1.0, 2.0, 2.2])

    def test_threshold_excludes_small_changes(self):
        frames = frames_from([(1.0, 0.5), (2.0, 0.56)])
        events = self.mod.merge_events(frames, threshold=0.55, merge_gap=0.15)
        self.assertEqual([e["t_start"] for e in events], [2.0])


class TestFindStills(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("detect_changes")

    def test_still_detected(self):
        frames = frames_from([(0.0, 2.0)] + [(t, 0.02) for t in (1.0, 2.0, 3.0, 4.0)] + [(5.0, 2.0)])
        stills = self.mod.find_stills(frames, still_threshold=0.1, min_still=1.0)
        self.assertEqual(len(stills), 1)
        self.assertEqual(stills[0]["t_start"], 1.0)
        self.assertEqual(stills[0]["duration_s"], 3.0)

    def test_short_run_ignored(self):
        frames = frames_from([(0.0, 2.0), (1.0, 0.02), (1.5, 2.0)])
        stills = self.mod.find_stills(frames, still_threshold=0.1, min_still=1.0)
        self.assertEqual(stills, [])

    def test_still_extends_to_end(self):
        frames = frames_from([(0.0, 2.0)] + [(t, 0.02) for t in (1.0, 2.0, 3.0)])
        stills = self.mod.find_stills(frames, still_threshold=0.1, min_still=1.0)
        self.assertEqual(len(stills), 1)
        self.assertEqual(stills[0]["t_end"], 3.0)


class TestGridEvents(unittest.TestCase):
    """Per-cell differences on a tiny grid: bursts, their peak cell and zone."""

    def setUp(self):
        self.mod = load_module("detect_changes")

    @staticmethod
    def _raw(frames):
        return b"".join(bytes(frame) for frame in frames)

    def test_bursts_carry_peak_cell_and_zone(self):
        quiet = [0] * 9
        frames = [list(quiet) for _ in range(16)]
        frames[1][7] = 20  # bottom-center (x=1, y=2) reaches the floor
        frames[2][7] = 60  # 0.1 s later: same burst, brighter peak
        frames[9][7] = 30  # 0.7 s after the burst ended: a new event
        frames[15][0] = 40  # top-left, 0.6 s after that one
        times = [index / 10 for index in range(16)]
        events, spread = self.mod.grid_events(self._raw(frames), 3, 3, times,
                                              floor=8, gap=0.5)
        self.assertEqual([event["t"] for event in events], [0.1, 0.9, 1.5])
        first = events[0]
        self.assertEqual((first["strength"], first["t_peak"], first["t_end"]), (60, 0.2, 0.2))
        self.assertEqual((first["cell"], first["zone"]), ([1, 2], "bottom-center"))
        self.assertEqual(events[2]["zone"], "top-left")
        self.assertEqual(spread, {"p50": 0, "p90": 40, "p99": 60})

    def test_grain_below_floor_never_events(self):
        frames = [[3, 5, 4, 2], [4, 6, 3, 1], [2, 7, 5, 3], [5, 4, 2, 6]] * 4
        events, spread = self.mod.grid_events(self._raw(frames), 2, 2,
                                              [i / 30 for i in range(16)], floor=8)
        self.assertEqual(events, [])
        self.assertEqual(spread["p90"], 7)

    def test_frames_without_a_timestamp_are_skipped(self):
        frames = [[0, 0, 0, 90], [0, 0, 0, 90]]
        events, _ = self.mod.grid_events(self._raw(frames), 2, 2, [0.0], floor=8)
        self.assertEqual([event["t"] for event in events], [0.0])


class TestGridHelpers(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("detect_changes")

    def test_grid_dims_follow_the_frame(self):
        self.assertEqual(self.mod.grid_dims(1080, 1920), (27, 48))
        self.assertEqual(self.mod.grid_dims(1920, 1080), (48, 27))
        self.assertEqual(self.mod.grid_dims(320, 240), (8, 6))

    def test_zone_is_a_ninth_of_the_frame(self):
        self.assertEqual(self.mod.zone_name(1, 2, 3, 3), "bottom-center")
        self.assertEqual(self.mod.zone_name(2, 0, 3, 3), "top-right")
        self.assertEqual(self.mod.zone_name(26, 47, 27, 48), "bottom-right")

    def test_percentile_nearest_rank(self):
        values = list(range(1, 101))
        self.assertEqual([self.mod.percentile(values, p) for p in (50, 90, 99)], [50, 90, 99])
        self.assertIsNone(self.mod.percentile([], 50))


if __name__ == "__main__":
    unittest.main()
