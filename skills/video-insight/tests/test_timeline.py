"""Tests for timeline.py: one aligned table out of transcript, grid events,
stills, pauses and loudness peaks."""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from test_common import load_module


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


SRT = (
    "1\n00:00:00,000 --> 00:00:04,000\n注意这里成交量并没有放大\n\n"
    "2\n00:00:04,500 --> 00:00:08,000\n但是股价却跌破了支撑位\n\n"
    "3\n00:00:09,000 --> 00:00:09,400\n所以\n"
)
GRID_EVENTS = [
    {"t": 1.93, "strength": 90, "zone": "middle-left"},
    {"t": 4.63, "strength": 95, "zone": "middle-center"},
    {"t": 6.03, "strength": 77, "zone": "bottom-right"},
    {"t": 7.53, "strength": 28, "zone": "middle-left"},
    {"t": 9.93, "strength": 26, "zone": "top-center"},
]


def collect(out: Path) -> dict:
    return load_module("timeline").build_timeline(out)


class TestParseSrt(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("timeline")

    def test_timestamps(self):
        self.assertEqual(self.mod.parse_ts("00:00:01,250"), 1.25)
        self.assertEqual(self.mod.parse_ts("01:02:03.500"), 3723.5)
        with self.assertRaises(ValueError):
            self.mod.parse_ts("1.25")

    def test_cues_with_multiline_text(self):
        with TemporaryDirectory() as tmp:
            srt = Path(tmp) / "transcript.srt"
            srt.write_bytes(
                "1\r\n00:00:00,000 --> 00:00:02,000\r\n第一行\r\n第二行\r\n\r\n"
                "2\r\n00:00:02,000 --> 00:00:03,000\r\n\r\n".encode("utf-8")
            )
            rows = self.mod.parse_srt(srt)
        self.assertEqual(rows, [{"i": 1, "t_start": 0.0, "t_end": 2.0, "text": "第一行 第二行"}])


class TestBuildTimeline(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        (self.out / "transcript.srt").write_text(SRT, encoding="utf-8")
        write_json(self.out / "meta.json", {"duration_s": 12.0})
        write_json(self.out / "data" / "changes.json", {
            "duration_s": 12.0,
            "grid": {"events": GRID_EVENTS},
            "stills": [{"t_start": 1.93, "t_end": 4.56, "duration_s": 2.63}],
        })
        write_json(self.out / "data" / "audio.json", {
            "pauses": [{"start": 2.02, "end": 3.02, "duration_s": 1.0},
                       {"start": 8.01, "end": 9.01, "duration_s": 1.0}],
            "peaks": [{"t": 4.0, "m_lufs": -6.3, "rise_lu": 15.5}],
        })

    def test_rows_join_everything_by_time(self):
        doc = collect(self.out)
        rows = doc["rows"]
        self.assertEqual(doc["summary"]["source"], "transcript.srt")
        self.assertEqual([r["chars_per_sec"] for r in rows], [3.0, 3.14, 5.0])
        self.assertEqual([e["t"] for e in rows[0]["grid_events"]], [1.93])
        self.assertEqual([e["t"] for e in rows[1]["grid_events"]], [4.63, 6.03, 7.53])
        self.assertEqual([e["t"] for e in rows[2]["grid_events"]], [9.93])
        self.assertEqual(rows[0]["stills"], [{"t_start": 1.93, "duration_s": 2.63}])
        self.assertEqual(rows[0]["loudness_peaks"], [4.0])
        flattened = [event["t"] for row in rows for event in row["grid_events"]]
        self.assertEqual(flattened, [event["t"] for event in GRID_EVENTS])

    def test_each_pause_has_one_owner(self):
        rows = collect(self.out)["rows"]
        # 2.02–3.02 overlaps cue 1; 8.01–9.01 falls in the gap after cue 2
        self.assertEqual([r["pauses"] for r in rows],
                         [[{"t_start": 2.02, "duration_s": 1.0}],
                          [{"t_start": 8.01, "duration_s": 1.0}], []])

    def test_summary_counts_and_rate_spread(self):
        summary = collect(self.out)["summary"]
        self.assertEqual(summary["rows"], 3)
        self.assertEqual((summary["grid_events"], summary["pauses"], summary["loudness_peaks"]),
                         (5, 2, 1))
        self.assertEqual(summary["chars_per_sec_mean"], 3.16)
        self.assertEqual(summary["chars_per_sec_range"], [3.0, 5.0])
        self.assertNotIn("fastest", summary)  # three rows: the lists would mirror each other
        self.assertEqual(summary["grid_events_per_10s"], [5, 0])
        self.assertEqual(summary["longest_pause"], {"t_start": 2.02, "duration_s": 1.0})

    def test_fastest_and_slowest_appear_with_enough_rows(self):
        cues = "".join(
            f"{n}\n00:00:{n - 1:02d},000 --> 00:00:{n:02d},000\n{'字' * n}\n\n" for n in range(1, 9)
        )
        (self.out / "transcript.srt").write_text(cues, encoding="utf-8")
        summary = collect(self.out)["summary"]
        self.assertEqual([r["chars_per_sec"] for r in summary["fastest"]], [8.0, 7.0, 6.0])
        self.assertEqual([r["chars_per_sec"] for r in summary["slowest"]], [1.0, 2.0, 3.0])

    def test_gap_stills_and_pre_first_pause_are_retained(self):
        write_json(self.out / "data" / "changes.json", {
            "duration_s": 12.0,
            "grid": {"events": []},
            "stills": [
                {"t_start": -1.0, "t_end": 0.5, "duration_s": 1.5},
                {"t_start": 4.1, "t_end": 4.4, "duration_s": 0.3},
                {"t_start": 11.0, "t_end": 12.0, "duration_s": 1.0},
            ],
        })
        write_json(self.out / "data" / "audio.json", {
            "pauses": [{"start": -0.5, "end": 0.2, "duration_s": 0.7}],
            "peaks": [],
        })
        doc = collect(self.out)
        self.assertEqual(doc["summary"]["stills"], 3)
        self.assertEqual(doc["summary"]["pauses"], 1)
        self.assertEqual(len(doc["rows"][0]["stills"]), 2)
        self.assertEqual(len(doc["rows"][2]["stills"]), 1)
        self.assertEqual(doc["rows"][0]["pauses"][0]["t_start"], -0.5)

    def test_transcript_txt_without_duration_still_produces_a_row(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "transcript.txt").write_text("没有时长的文本稿", encoding="utf-8")
            doc = collect(out)
        self.assertEqual(doc["summary"]["source"], "transcript.txt")
        self.assertEqual(doc["summary"]["rows"], 1)
        self.assertEqual(doc["rows"][0]["text"], "没有时长的文本稿")
        self.assertIsNone(doc["rows"][0]["chars_per_sec"])

    def test_corrupt_json_is_not_silently_treated_as_empty(self):
        (self.out / "data" / "changes.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            collect(self.out)

    def test_fallbacks_follow_what_the_out_holds(self):
        (self.out / "transcript.srt").unlink()
        (self.out / "transcript.txt").write_text("只有一段文字", encoding="utf-8")
        doc = collect(self.out)
        self.assertEqual((doc["summary"]["source"], doc["summary"]["rows"]), ("transcript.txt", 1))
        self.assertEqual(doc["rows"][0]["t_end"], 12.0)

        (self.out / "transcript.txt").unlink()
        (self.out / "transcript.screen.json").write_text(
            json.dumps({"screens": [{"t_start": 0.0, "t_end": 2.0, "text": "屏一"}]}), encoding="utf-8")
        self.assertEqual(collect(self.out)["summary"]["source"], "transcript.screen.json")

        (self.out / "transcript.screen.json").unlink()
        write_json(self.out / "data" / "screen_segments.json",
                   {"segments": [{"i": 1, "t_start": 0.0, "t_end": 6.0}]})
        self.assertEqual(collect(self.out)["summary"]["source"], "screen_segments")

        (self.out / "data" / "screen_segments.json").unlink()
        (self.out / "data" / "changes.json").unlink()
        doc = collect(self.out)  # only a duration: fixed windows
        self.assertEqual((doc["summary"]["source"], doc["summary"]["rows"]), ("windows", 1))

        (self.out / "meta.json").unlink()
        self.assertEqual(collect(self.out)["summary"]["source"], "none")


class TestCoalesceAndRender(unittest.TestCase):
    def setUp(self):
        self.mod = load_module("timeline")
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    @staticmethod
    def _rows(n):
        return [{"i": k + 1, "t_start": float(k), "t_end": float(k + 1),
                 "t": f"{k}–{k + 1}", "text": f"句{k}", "chars": 5, "chars_per_sec": 5.0,
                 "grid_events": [], "stills": [], "pauses": [], "loudness_peaks": []}
                for k in range(n)]

    def test_long_transcripts_merge_consecutive_rows_for_markdown(self):
        merged = self.mod.coalesce(self._rows(250))
        self.assertEqual(len(merged), 84)
        self.assertEqual((merged[0]["i"], merged[0]["t_end"], merged[0]["chars"]), (1, 3.0, 15))
        self.assertEqual(merged[0]["text"], "句0 / 句1 / 句2")
        self.assertEqual(merged[0]["chars_per_sec"], 5.0)
        self.assertEqual(len(self.mod.coalesce(self._rows(40))), 40)  # short ones stay whole

    def test_render_markdown(self):
        (self.out / "transcript.srt").write_text(SRT.replace("但是", "但|是"), encoding="utf-8")
        write_json(self.out / "data" / "changes.json", {"grid": {"events": GRID_EVENTS}})
        write_json(self.out / "data" / "audio.json",
                   {"pauses": [{"start": 2.02, "end": 3.02, "duration_s": 1.0}]})
        md = self.mod.render_md(collect(self.out))
        self.assertIn("| # | 时间 | 字/秒 | 文本 | 画面变化", md)
        self.assertIn("| 1 | 00:00.0–00:04.0 | 3.0 | 注意这里成交量并没有放大 | 1.93 90 middle-left |",
                      md)
        self.assertIn("但\\|是", md)  # a pipe in the transcript cannot break the table
        self.assertIn("- 最长停顿：00:02.0 起 1.0 秒", md)

    def test_render_without_sources_says_so(self):
        md = self.mod.render_md(collect(self.out))
        self.assertIn("没有可用的时间轴来源", md)
        self.assertNotIn("| # |", md)

    def test_cli_writes_both_files_and_records(self):
        (self.out / "transcript.srt").write_text(SRT, encoding="utf-8")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = self.mod.main(["--output-dir", str(self.out)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["status"], "ok")
        self.assertTrue((self.out / "data" / "timeline.json").exists())
        self.assertTrue((self.out / "data" / "timeline.md").exists())
        manifest = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["scripts"]["timeline"]["status"], "ok")

    def test_cli_needs_output_dir(self):
        with self.assertRaises(SystemExit) as ctx:
            self.mod.main([])
        self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
