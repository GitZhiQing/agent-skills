import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from test_common import load_module


ASTATS_SAMPLE = """[Parsed_astats_0 @ 0x1fe1d0c5f00] Channel layout: stereo
[Parsed_astats_0 @ 0x1fe1d0c5f00] Flat factor: 0.000000
[Parsed_astats_0 @ 0x1fe1d0c5f00] RMS level dB: -18.960000
[Parsed_astats_0 @ 0x1fe1d0c5f00] Channel layout: stereo
[Parsed_astats_0 @ 0x1fe1d0c5f00] Flat factor: 0.000000
[Parsed_astats_0 @ 0x1fe1d0c5f00] RMS level dB: -19.100000
[Parsed_astats_0 @ 0x1fe1d0c5f00] Overall
[Parsed_astats_0 @ 0x1fe1d0c5f00] Flat factor: 0.000000
[Parsed_astats_0 @ 0x1fe1d0c5f00] Peak level dB: -1.428177
[Parsed_astats_0 @ 0x1fe1d0c5f00] RMS level dB: -19.077420
[Parsed_astats_0 @ 0x1fe1d0c5f00] Noise floor dB: -53.109982
"""


class TestAstatsOverall(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("audio_probe")

    def test_overall_section_only(self):
        stats = self.mod._astats_overall(
            ASTATS_SAMPLE, ("RMS level dB", "Peak level dB", "Noise floor dB")
        )
        self.assertAlmostEqual(stats["RMS level dB"], -19.07742)
        self.assertAlmostEqual(stats["Peak level dB"], -1.428177)
        self.assertAlmostEqual(stats["Noise floor dB"], -53.109982)

    def test_no_overall_returns_empty(self):
        stats = self.mod._astats_overall("no astats here", ("RMS level dB",))
        self.assertEqual(stats, {})

    def test_minus_inf(self):
        sample = "Overall\n[Parsed_astats_0 @ x] RMS level dB: -inf\n"
        stats = self.mod._astats_overall(sample, ("RMS level dB",))
        self.assertEqual(stats["RMS level dB"], float("-inf"))


class TestLoudnessContour(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("audio_probe")

    def test_parse_contour_keeps_loudest_value_per_bucket(self):
        stderr = """
 t: 0.1 M: -20.0
 t: 0.9 M: -18.0
 t: 1.1 M: -16.0
 t: 2.0 M: -inf
"""
        self.assertEqual(self.mod.parse_contour(stderr, step=1.0), [
            {"t": 0.9, "m_lufs": -18.0},
            {"t": 1.1, "m_lufs": -16.0},
        ])

    def test_find_peaks_uses_median_rise_gap_and_limit(self):
        contour = [{"t": t, "m_lufs": value} for t, value in [
            (0, -20), (1, -19), (2, -18), (3, -12), (4, -11), (5, -19), (6, -10)
        ]]
        peaks = self.mod.find_peaks(contour, rise_lu=3.0, gap_s=2.0, max_peaks=2)
        self.assertEqual([peak["t"] for peak in peaks], [4, 6])
        self.assertTrue(all(peak["rise_lu"] >= 3 for peak in peaks))

    def test_invalid_contour_and_gap_parameters_are_usage_errors(self):
        with self.assertRaises(SystemExit) as step:
            self.mod.main(["missing.mp4", "--contour-step", "0"])
        self.assertEqual(step.exception.code, 2)
        with self.assertRaises(SystemExit) as gap:
            self.mod.main(["missing.mp4", "--peak-gap", "-1"])
        self.assertEqual(gap.exception.code, 2)

    def test_loudness_contour_reports_ffmpeg_failure(self):
        with mock.patch.object(self.mod, "run", return_value=SimpleNamespace(
                returncode=1, stderr="unknown filter ebur128")):
            contour, peaks, error = self.mod.loudness_contour(
                Path("v.mp4"), step=1.0, rise_lu=3.0, gap_s=2.0)
        self.assertEqual((contour, peaks), ([], []))
        self.assertIn("ebur128", error)


if __name__ == "__main__":
    unittest.main()
