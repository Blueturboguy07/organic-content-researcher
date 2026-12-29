"""Unit & real-FFmpeg integration tests for researcher.scale_signals."""
from __future__ import annotations

import ast
import concurrent.futures
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

_ENGINE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_DIR not in sys.path:
    sys.path.insert(0, _ENGINE_DIR)

import tests._safe_env  # noqa: F401  # isolate test env before importing researcher

from researcher import db as researcher_db
from researcher import scale_signals as S


def _make_synthetic_mp4(
    out_path: str,
    *,
    duration: float = 4.0,
    with_audio: bool = True,
    leading_silence: float = 0.0,
    scene_cuts: bool = False,
) -> None:
    """Create a tiny synthetic MP4 using local ffmpeg for real telemetry verification."""
    if scene_cuts:
        # 1.5s solid black -> 1.0s moving testsrc -> 1.5s solid white (2 sharp cuts in 0-3s!)
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=black:s=160x284:r=15:d=1.5,format=yuv420p",
            "-f", "lavfi", "-i", "testsrc=s=160x284:r=15:d=1.0,format=yuv420p",
            "-f", "lavfi", "-i", "color=c=white:s=160x284:r=15:d=1.5,format=yuv420p",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=4.0",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map", "[v]", "-map", "3:a",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest",
            out_path,
        ]
        subprocess.run(cmd, check=True, capture_output=True, timeout=30)
        return

    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc=size=160x284:rate=15:duration={duration}",
    ]
    if with_audio:
        if leading_silence > 0.0:
            tone_dur = max(0.5, duration - leading_silence)
            cmd.extend([
                "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=mono:d={leading_silence}",
                "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={tone_dur}",
                "-filter_complex", "[1:a][2:a]concat=n=2:v=0:a=1[a]",
                "-map", "0:v", "-map", "[a]",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest",
                out_path,
            ])
        else:
            cmd.extend([
                "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration}",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest",
                out_path,
            ])
    else:
        cmd.extend([
            "-an",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            out_path,
        ])
    subprocess.run(cmd, check=True, capture_output=True, timeout=30)


class TestArchitectureConstraints(unittest.TestCase):
    """Verify zero heavy ML/CV imports and strict TemporaryDirectory cleanup."""

    def test_zero_heavy_dependencies_imported(self):
        src_path = os.path.abspath(S.__file__)
        with open(src_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=src_path)

        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

        forbidden = {
            "torch", "whisper", "whisperx", "faster_whisper", "cv2",
            "mediapipe", "numpy", "scipy", "PIL", "av", "moviepy", "pandas",
        }
        self.assertEqual(imported & forbidden, set())

    def test_no_unsafe_temp_helpers_used(self):
        src_path = os.path.abspath(S.__file__)
        with open(src_path, "r", encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("TemporaryDirectory", text)
        self.assertIn("finally:", text)
        self.assertNotIn("mkdtemp", text)
        self.assertNotIn("mktemp", text)
        self.assertNotIn("delete=False", text)


class TestParseTimedCaptions(unittest.TestCase):
    """Tests for WebVTT, rolling YouTube VTT, SRT, and json3 parsing."""

    def test_parse_standard_webvtt(self):
        vtt = (
            "WEBVTT\n"
            "Kind: captions\n"
            "Language: en\n\n"
            "NOTE This comment should be ignored\n\n"
            "00:00:00.200 --> 00:00:02.400 align:start position:0%\n"
            "<v Host>Stop making <b>this</b> mistake &amp; watch!</v>\n\n"
            "00:02.800 --> 00:05.100\n"
            "Here is the <00:00:03.200><c>exact</c> fix.\n"
        )
        segs = S.parse_timed_captions(vtt)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0], {"start": 0.2, "end": 2.4, "text": "Stop making this mistake & watch!"})
        self.assertEqual(segs[1], {"start": 2.8, "end": 5.1, "text": "Here is the exact fix."})

    def test_parse_rolling_youtube_auto_vtt_deduplicates_cleanly(self):
        vtt = (
            "WEBVTT\n\n"
            "00:00:00.100 --> 00:00:02.000\n"
            "Stop doing this one mistake\n\n"
            "00:00:02.000 --> 00:00:02.010\n"
            "Stop doing this one mistake\n\n"
            "00:00:02.010 --> 00:00:04.200\n"
            "Stop doing this one mistake\n"
            "when you edit your reels\n\n"
            "00:00:04.200 --> 00:00:04.210\n"
            "when you edit your reels\n\n"
            "00:00:04.210 --> 00:00:06.500\n"
            "when you edit your reels\n"
            "because it kills retention\n"
        )
        segs = S.parse_timed_captions(vtt, fmt="vtt")
        self.assertEqual([s["text"] for s in segs], [
            "Stop doing this one mistake",
            "when you edit your reels",
            "because it kills retention",
        ])
        self.assertEqual(segs[0]["start"], 0.1)
        self.assertEqual(segs[1]["start"], 2.01)
        self.assertEqual(segs[2]["start"], 4.21)

    def test_parse_rolling_prefix_expansion_vtt(self):
        vtt = (
            "WEBVTT\n\n"
            "00:00:00.000 --> 00:00:01.000\n"
            "Never pay for\n\n"
            "00:00:01.000 --> 00:00:02.500\n"
            "Never pay for expensive plugins\n"
        )
        segs = S.parse_timed_captions(vtt)
        self.assertEqual([s["text"] for s in segs], ["Never pay for", "expensive plugins"])

    def test_parse_sliding_window_overlap_dedup(self):
        vtt = (
            "WEBVTT\n\n"
            "00:00:00.000 --> 00:00:01.500\n"
            "three secrets every creator needs\n\n"
            "00:00:01.500 --> 00:00:03.000\n"
            "every creator needs to know today\n"
        )
        segs = S.parse_timed_captions(vtt)
        self.assertEqual([s["text"] for s in segs], [
            "three secrets every creator needs",
            "to know today",
        ])

    def test_parse_srt_with_bom_crlf_and_tags(self):
        srt = (
            "\ufeff1\r\n"
            "00:00:00,500 --> 00:00:02,750\r\n"
            "{\\an8}<i>Why do 90% of reels flop?</i>\r\n\r\n"
            "2\r\n"
            "00:00:03,100 --> 00:00:06,000\r\n"
            "Because the first 3 seconds&#39; hook is weak.\r\n"
        )
        segs = S.parse_timed_captions(srt)
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0], {"start": 0.5, "end": 2.75, "text": "Why do 90% of reels flop?"})
        self.assertEqual(segs[1], {"start": 3.1, "end": 6.0, "text": "Because the first 3 seconds' hook is weak."})

    def test_parse_youtube_json3_with_word_offsets_and_newlines(self):
        payload = {
            "events": [
                {"tStartMs": 0, "dDurationMs": 100, "segs": [{"utf8": "\n"}]},
                {
                    "tStartMs": 250,
                    "dDurationMs": 2200,
                    "segs": [
                        {"utf8": "Here"},
                        {"utf8": " are", "tOffsetMs": 200},
                        {"utf8": " 3 secrets", "tOffsetMs": 500},
                    ],
                },
                {
                    "tStartMs": 3200,
                    "dDurationMs": 2400,
                    "segs": [{"utf8": "nobody tells you about editing"}],
                },
            ]
        }
        segs = S.parse_timed_captions(json.dumps(payload), fmt="auto")
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0], {"start": 0.25, "end": 2.45, "text": "Here are 3 secrets"})
        self.assertEqual(segs[1], {"start": 3.2, "end": 5.6, "text": "nobody tells you about editing"})

    def test_parse_youtube_json3_missing_duration_infers_end(self):
        payload = {
            "events": [
                {"tStartMs": 500, "segs": [{"utf8": "First line"}]},
                {"tStartMs": 2500, "segs": [{"utf8": "Second line", "tOffsetMs": 300}]},
            ]
        }
        segs = S.parse_timed_captions(json.dumps(payload), fmt="json3")
        self.assertEqual(len(segs), 2)
        self.assertEqual(segs[0]["start"], 0.5)
        self.assertEqual(segs[0]["end"], 2.5)
        self.assertEqual(segs[1]["start"], 2.5)
        self.assertGreater(segs[1]["end"], 2.5)

    def test_parse_youtube_json3_deduplicates_duplicate_events(self):
        payload = {
            "events": [
                {"tStartMs": 100, "dDurationMs": 1500, "segs": [{"utf8": "Stop scrolling right now"}]},
                {"tStartMs": 1600, "dDurationMs": 10, "segs": [{"utf8": "Stop scrolling right now"}]},
                {"tStartMs": 1610, "dDurationMs": 2000, "segs": [{"utf8": "Watch this demo"}]},
            ]
        }
        segs = S.parse_timed_captions(json.dumps(payload), fmt="json3")
        self.assertEqual([s["text"] for s in segs], ["Stop scrolling right now", "Watch this demo"])

    def test_parse_unsorted_cues_returned_sorted(self):
        srt = (
            "2\n00:00:05,000 --> 00:00:07,000\nSecond\n\n"
            "1\n00:00:01,000 --> 00:00:02,000\nFirst\n"
        )
        segs = S.parse_timed_captions(srt, fmt="srt")
        self.assertEqual([s["text"] for s in segs], ["First", "Second"])
        self.assertLess(segs[0]["start"], segs[1]["start"])

    def test_parse_empty_and_malformed_inputs_never_crash(self):
        for bad in ("", "   \n\n", None, "{not valid json", "WEBVTT\n\nno arrows here", "random text"):
            self.assertEqual(S.parse_timed_captions(bad), [])  # type: ignore[arg-type]

    def test_parse_unknown_format_returns_empty(self):
        self.assertEqual(S.parse_timed_captions("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhi", fmt="xml"), [])

    def test_parse_hour_timestamps_and_single_digit_ms(self):
        vtt = "WEBVTT\n\n01:02:03.5 --> 01:02:05.25\nLong form clip\n"
        segs = S.parse_timed_captions(vtt)
        self.assertEqual(segs[0]["start"], 3723.5)
        self.assertEqual(segs[0]["end"], 3725.25)


class TestComputeSpeechMetrics(unittest.TestCase):
    """Tests for deterministic spoken-delivery & hook-timing metrics."""

    def test_empty_segments_returns_safe_defaults(self):
        m = S.compute_speech_metrics([])
        self.assertFalse(m["has_transcript"])
        self.assertEqual(m["full_text"], "")
        self.assertEqual(m["hook_0_3s_text"], "")
        self.assertEqual(m["hook_0_5s_text"], "")
        self.assertEqual(m["closing_text"], "")
        self.assertIsNone(m["time_to_first_word_sec"])
        self.assertEqual(m["wpm_0_3s"], 0.0)
        self.assertEqual(m["wpm_body"], 0.0)
        self.assertEqual(m["wpm_hook_boost"], 0.0)
        self.assertEqual(m["pause_gaps_gt_350ms"], 0)
        self.assertEqual(m["max_pause_sec"], 0.0)
        self.assertFalse(m["has_concrete_number_0_5s"])
        self.assertFalse(m["has_question_or_contrarian_0_5s"])

    def test_hook_windows_wpm_and_closing_text(self):
        segs = [
            {"start": 0.2, "end": 2.8, "text": "Stop making these 3 editing mistakes right now"},  # 8 words -> 160 wpm
            {"start": 3.5, "end": 4.8, "text": "Here is why it matters"},  # in 0-5s and body (5 words)
            {"start": 6.0, "end": 10.0, "text": "First fix your pacing and cut dead air"},  # 8 words
            {"start": 11.0, "end": 15.0, "text": "Follow for more video tips"},  # closing (5 words)
        ]
        m = S.compute_speech_metrics(segs, duration_s=15.0)
        self.assertTrue(m["has_transcript"])
        self.assertEqual(m["time_to_first_word_sec"], 0.2)
        self.assertEqual(m["hook_0_3s_text"], "Stop making these 3 editing mistakes right now")
        self.assertEqual(m["hook_0_5s_text"], "Stop making these 3 editing mistakes right now Here is why it matters")
        self.assertEqual(m["closing_text"], "Follow for more video tips")
        self.assertEqual(m["wpm_0_3s"], 160.0)
        # Body words = 5 + 8 + 5 = 18 words over (15 - 3) = 12s -> 90.0 wpm
        self.assertEqual(m["wpm_body"], 90.0)
        self.assertEqual(m["wpm_hook_boost"], round(160.0 / 90.0, 3))
        self.assertTrue(m["has_concrete_number_0_5s"])
        self.assertTrue(m["has_question_or_contrarian_0_5s"])

    def test_pause_gap_boundary_350ms_and_overlaps(self):
        segs = [
            {"start": 0.0, "end": 1.0, "text": "one"},
            {"start": 1.35, "end": 2.0, "text": "two"},   # gap == 0.35 -> NOT > 0.35
            {"start": 1.8, "end": 2.5, "text": "three"},  # overlapping -> gap <= 0
            {"start": 2.86, "end": 3.5, "text": "four"},  # gap == 0.36 -> counted
            {"start": 4.7, "end": 5.2, "text": "five"},   # gap == 1.20 -> counted & max
        ]
        m = S.compute_speech_metrics(segs)
        self.assertEqual(m["pause_gaps_gt_350ms"], 2)
        self.assertEqual(m["max_pause_sec"], 1.2)

    def test_wpm_hook_boost_uses_60_wpm_floor_and_zero_when_no_body(self):
        # Slow body (e.g. 20 wpm) should use max(60.0, wpm_body) == 60.0
        segs_slow_body = [
            {"start": 0.0, "end": 2.5, "text": "Watch this fast hook now"},  # 5 words -> 100 wpm
            {"start": 4.0, "end": 33.0, "text": "Short ending words"},       # 3 words over 30s -> 6 wpm
        ]
        m1 = S.compute_speech_metrics(segs_slow_body, duration_s=33.0)
        self.assertEqual(m1["wpm_0_3s"], 100.0)
        self.assertEqual(m1["wpm_body"], 6.0)
        self.assertEqual(m1["wpm_hook_boost"], round(100.0 / 60.0, 3))

        # No body at all (all words < 3.0s)
        segs_hook_only = [{"start": 0.1, "end": 2.0, "text": "Only hook text"}]
        m2 = S.compute_speech_metrics(segs_hook_only, duration_s=2.0)
        self.assertEqual(m2["wpm_body"], 0.0)
        self.assertEqual(m2["wpm_hook_boost"], 0.0)

    def test_concrete_number_detection_digits_words_and_false_positives(self):
        # Digit in 0-5s
        m_digit = S.compute_speech_metrics([{"start": 0.0, "end": 2.0, "text": "I saved $500 fast"}])
        self.assertTrue(m_digit["has_concrete_number_0_5s"])

        # Number word in 0-5s
        m_word = S.compute_speech_metrics([{"start": 1.0, "end": 3.0, "text": "Three steps to grow"}])
        self.assertTrue(m_word["has_concrete_number_0_5s"])

        # False positive guard: "someone" contains "one", "often" contains "ten"
        m_fp = S.compute_speech_metrics([{"start": 0.0, "end": 2.0, "text": "Someone often listens carefully"}])
        self.assertFalse(m_fp["has_concrete_number_0_5s"])

        # Number only AFTER 5.0s should be False
        m_late = S.compute_speech_metrics([
            {"start": 0.0, "end": 2.0, "text": "Just a calm intro"},
            {"start": 5.5, "end": 8.0, "text": "Here are 10 ideas"},
        ])
        self.assertFalse(m_late["has_concrete_number_0_5s"])

    def test_question_or_contrarian_detection(self):
        for phrase in (
            "Did you know this?",
            "Stop filming like this",
            "Never publish without captions",
            "This mistake ruins views",
            "You are doing audio wrong",
            "Actually this takes less time",
            "The secret creators hide",
            "The truth about reach",
            "Try this instead",
            "Why pacing beats gear",
        ):
            m = S.compute_speech_metrics([{"start": 0.2, "end": 2.0, "text": phrase}])
            self.assertTrue(m["has_question_or_contrarian_0_5s"], f"Expected True for: {phrase}")

        m_neutral = S.compute_speech_metrics([{"start": 0.2, "end": 2.0, "text": "Good morning friends welcome back"}])
        self.assertFalse(m_neutral["has_question_or_contrarian_0_5s"])

    def test_duration_none_uses_last_segment_end(self):
        segs = [
            {"start": 0.0, "end": 2.0, "text": "one two three"},
            {"start": 3.0, "end": 9.0, "text": "a b c d e f"},  # 6 words over (9-3)=6s -> 60 wpm
        ]
        m = S.compute_speech_metrics(segs, duration_s=None)
        self.assertEqual(m["wpm_body"], 60.0)


class TestFetchSpokenTranscript(unittest.TestCase):
    """Tests for embedded provider captions, subtitleUrl, and yt-dlp fallback."""

    def test_embedded_raw_item_transcript_vtt(self):
        raw = {
            "duration": 10,
            "transcript": "WEBVTT\n\n00:00:00.100 --> 00:00:02.000\nNever skip the hook\n",
        }
        res = S.fetch_spoken_transcript("https://example.com/v", raw_item=raw)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source"], "raw_item:transcript")
        self.assertEqual(len(res["segments"]), 1)
        self.assertTrue(res["metrics"]["has_question_or_contrarian_0_5s"])

    def test_embedded_raw_item_transcript_plain_text(self):
        raw = {"transcript": "Stop wasting hours editing reels", "duration": 12}
        res = S.fetch_spoken_transcript("", raw_item=raw)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source"], "raw_item:transcript")
        self.assertEqual(res["metrics"]["full_text"], "Stop wasting hours editing reels")

    def test_embedded_raw_item_transcript_segment_list(self):
        raw = {
            "transcript": [
                {"start": 0.0, "end": 2.5, "text": "3 rules for hooks"},
                {"start": 3.0, "end": 6.0, "text": "Rule one is clarity"},
            ]
        }
        res = S.fetch_spoken_transcript("", raw_item=raw)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["segments"]), 2)
        self.assertTrue(res["metrics"]["has_concrete_number_0_5s"])

    def test_embedded_raw_item_subtitles_srt_and_dict(self):
        raw_srt = {"subtitles": "1\n00:00:00,000 --> 00:00:02,000\nSecret tip\n"}
        res1 = S.fetch_spoken_transcript("", raw_item=raw_srt)
        self.assertEqual(res1["status"], "ok")
        self.assertEqual(res1["source"], "raw_item:subtitles")

        raw_dict = {"subtitles": {"en": "WEBVTT\n\n00:00:00.200 --> 00:00:01.800\nWhy this works\n"}}
        res2 = S.fetch_spoken_transcript("", raw_item=raw_dict)
        self.assertEqual(res2["status"], "ok")
        self.assertEqual(res2["metrics"]["hook_0_3s_text"], "Why this works")

    def test_embedded_raw_item_extra_json_transcript(self):
        raw = {"extra": json.dumps({"transcript": "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nTruth bomb\n"})}
        res = S.fetch_spoken_transcript("", raw_item=raw)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["metrics"]["full_text"], "Truth bomb")

    def test_embedded_subtitle_url_fetch_success(self):
        vtt_bytes = b"WEBVTT\n\n00:00:00.300 --> 00:00:02.200\nWhy 5 creators quit\n"

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return vtt_bytes[:n] if n >= 0 else vtt_bytes

        with mock.patch("urllib.request.urlopen", return_value=_FakeResp()):
            res = S.fetch_spoken_transcript(
                "",
                raw_item={"subtitleUrl": "https://cdn.example.com/captions.vtt"},
            )
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source"], "raw_item:subtitleUrl")
        self.assertEqual(res["metrics"]["hook_0_3s_text"], "Why 5 creators quit")

    def test_ytdlp_fallback_prefers_json3_and_cleans_tempdir(self):
        created_dirs = []

        def fake_run(cmd, **kwargs):
            out_idx = cmd.index("-o") + 1
            out_dir = os.path.dirname(cmd[out_idx])
            created_dirs.append(out_dir)
            # Write both vtt and json3 to verify json3 priority
            with open(os.path.join(out_dir, "sub.en.vtt"), "w", encoding="utf-8") as fh:
                fh.write("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nFrom VTT\n")
            with open(os.path.join(out_dir, "sub.en.json3"), "w", encoding="utf-8") as fh:
                json.dump(
                    {"events": [{"tStartMs": 100, "dDurationMs": 1900, "segs": [{"utf8": "From json3 hook"}]}]},
                    fh,
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with (
            mock.patch.object(S, "_find_binary", return_value="/usr/local/bin/yt-dlp"),
            mock.patch("subprocess.run", side_effect=fake_run),
        ):
            res = S.fetch_spoken_transcript("https://www.youtube.com/watch?v=dQw4w9WgXcQ", timeout_s=8)

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source"], "yt-dlp:json3")
        self.assertEqual(res["metrics"]["full_text"], "From json3 hook")
        self.assertEqual(len(created_dirs), 1)
        self.assertFalse(os.path.exists(created_dirs[0]), "TemporaryDirectory must be deleted")

    def test_ytdlp_timeout_returns_error_and_cleans_tempdir(self):
        created_dirs = []

        def fake_timeout(cmd, **kwargs):
            out_idx = cmd.index("-o") + 1
            created_dirs.append(os.path.dirname(cmd[out_idx]))
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

        with (
            mock.patch.object(S, "_find_binary", return_value="/usr/local/bin/yt-dlp"),
            mock.patch("subprocess.run", side_effect=fake_timeout),
        ):
            res = S.fetch_spoken_transcript("https://www.youtube.com/watch?v=abc123", timeout_s=5)

        self.assertEqual(res["status"], "error")
        self.assertEqual(res["segments"], [])
        self.assertFalse(res["metrics"]["has_transcript"])
        self.assertEqual(len(created_dirs), 1)
        self.assertFalse(os.path.exists(created_dirs[0]))

    def test_ytdlp_missing_returns_unavailable(self):
        with mock.patch.object(S, "_find_binary", return_value=None):
            res = S.fetch_spoken_transcript("https://www.youtube.com/watch?v=abc123")
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["source"], "yt-dlp_missing")
        self.assertFalse(res["metrics"]["has_transcript"])

    def test_ytdlp_no_subtitles_exits_zero_returns_unavailable(self):
        def fake_empty(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with (
            mock.patch.object(S, "_find_binary", return_value="/usr/local/bin/yt-dlp"),
            mock.patch("subprocess.run", side_effect=fake_empty),
        ):
            res = S.fetch_spoken_transcript("https://www.youtube.com/watch?v=nosubs")
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["segments"], [])

    def test_non_http_url_without_raw_item_returns_unavailable(self):
        res = S.fetch_spoken_transcript("/local/file.mp4", raw_item=None)
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["source"], "none")


class TestVideoTelemetryParsingAndFrames(unittest.TestCase):
    """Unit tests for timestamp selection, stderr parsing, and fallback paths."""

    def test_select_frame_timestamps_20s_window(self):
        ts = S.select_frame_timestamps(20.0)
        self.assertEqual(ts, [0.1, 0.8, 1.6, 2.6, 9.0, 16.0])

    def test_select_frame_timestamps_4s_window(self):
        ts = S.select_frame_timestamps(4.0)
        self.assertEqual(len(ts), 6)
        self.assertEqual(ts, [0.1, 0.8, 1.6, 1.8, 2.6, 3.2])

    def test_select_frame_timestamps_short_and_zero_windows(self):
        self.assertEqual(S.select_frame_timestamps(0.0), [])
        self.assertEqual(S.select_frame_timestamps(-3.0), [])
        self.assertEqual(S.select_frame_timestamps(0.1), [0.0])
        ts_1s = S.select_frame_timestamps(1.0)
        self.assertTrue(all(0.0 <= t < 1.0 for t in ts_1s))
        self.assertGreaterEqual(len(ts_1s), 2)

    def test_parse_ffmpeg_telemetry_ydif_cuts_volume_and_unclosed_silence(self):
        fake_stderr = "\n".join([
            "[Parsed_metadata_3 @ 0x1] frame:0    pts:0       pts_time:0",
            "[Parsed_metadata_3 @ 0x1] lavfi.signalstats.YDIF=0",
            "[Parsed_metadata_3 @ 0x1] frame:1    pts:1       pts_time:0.5",
            "[Parsed_metadata_3 @ 0x1] lavfi.signalstats.YDIF=12.0",
            "[Parsed_metadata_3 @ 0x1] frame:2    pts:2       pts_time:1.5",
            "[Parsed_metadata_3 @ 0x1] lavfi.signalstats.YDIF=8.0",
            "[Parsed_showinfo_5 @ 0x2] n:   0 pts:      2 pts_time:1.5     fmt:yuv420p",
            "[Parsed_metadata_3 @ 0x1] frame:3    pts:3       pts_time:4.0",
            "[Parsed_metadata_3 @ 0x1] lavfi.signalstats.YDIF=4.0",
            "[Parsed_showinfo_5 @ 0x2] n:   1 pts:      3 pts_time:4.0     fmt:yuv420p",
            "[Parsed_silencedetect_7 @ 0x3] silence_start: 0",
            "[Parsed_silencedetect_7 @ 0x3] silence_end: 0.75 | silence_duration: 0.75",
            "[Parsed_silencedetect_7 @ 0x3] silence_start: 5.0",
            "[Parsed_volumedetect_6 @ 0x4] mean_volume: -18.5 dB",
            "[Parsed_volumedetect_6 @ 0x4] max_volume: -2.0 dB",
        ])
        parsed = S.parse_ffmpeg_telemetry(fake_stderr, sampled_duration_sec=6.0, has_audio=True)
        self.assertEqual(parsed["cuts_total"], 2)
        self.assertEqual(parsed["cuts_0_3s"], 1)
        self.assertEqual(parsed["first_cut_sec"], 1.5)
        self.assertEqual(parsed["cuts_per_min"], 20.0)
        # Hook YDIF excludes frame 0 -> mean(12.0, 8.0) = 10.0; Body YDIF -> 4.0
        self.assertEqual(parsed["motion_0_3s"], 10.0)
        self.assertEqual(parsed["motion_body"], 4.0)
        self.assertEqual(parsed["hook_motion_ratio"], 2.5)
        self.assertEqual(parsed["mean_volume_db"], -18.5)
        self.assertEqual(parsed["max_volume_db"], -2.0)
        self.assertEqual(parsed["dynamic_range_db"], 16.5)
        self.assertEqual(parsed["leading_silence_sec"], 0.75)
        # Silence: [0, 0.75] + [5.0, 6.0] = 1.75 / 6.0 = 0.292
        self.assertEqual(parsed["silence_ratio"], round(1.75 / 6.0, 3))

    def test_extract_telemetry_missing_ffmpeg_returns_unavailable(self):
        with mock.patch.object(S, "_find_binary", return_value=None):
            res = S.extract_scale_video_telemetry("/tmp/does_not_matter.mp4")
        self.assertEqual(res["status"], "unavailable")
        self.assertEqual(res["frames"], [])
        self.assertEqual(res["cuts_total"], 0)

    def test_extract_telemetry_nonexistent_local_file_and_invalid_input(self):
        res1 = S.extract_scale_video_telemetry("/nonexistent/path/video_12345.mp4")
        self.assertEqual(res1["status"], "error")
        self.assertEqual(res1["frames"], [])

        res2 = S.extract_scale_video_telemetry("")
        self.assertEqual(res2["status"], "error")
        self.assertEqual(res2["source_type"], "invalid")

        res3 = S.extract_scale_video_telemetry(None)  # type: ignore[arg-type]
        self.assertEqual(res3["status"], "error")

    def test_watch_url_classification(self):
        self.assertTrue(S._is_watch_page_url("https://www.youtube.com/watch?v=abc"))
        self.assertTrue(S._is_watch_page_url("https://youtu.be/abc"))
        self.assertTrue(S._is_watch_page_url("https://www.tiktok.com/@creator/video/123"))
        self.assertTrue(S._is_watch_page_url("https://www.instagram.com/reel/Cxyz123/"))
        self.assertFalse(S._is_watch_page_url("https://scontent.cdninstagram.com/v/t50/clip.mp4"))
        self.assertFalse(S._is_watch_page_url("https://cdn.example.com/media/12345.mp4?token=abc"))

    def test_watch_url_ytdlp_failure_cleans_tempdir(self):
        created_dirs = []

        def fake_run(cmd, **kwargs):
            if "yt-dlp" in cmd[0]:
                out_idx = cmd.index("-o") + 1
                created_dirs.append(os.path.dirname(cmd[out_idx]))
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=18)
            raise AssertionError("ffmpeg should not run after yt-dlp timeout")

        with (
            mock.patch.object(S, "_find_binary", side_effect=lambda name: f"/usr/bin/{name}"),
            mock.patch("subprocess.run", side_effect=fake_run),
        ):
            res = S.extract_scale_video_telemetry("https://www.youtube.com/shorts/abc123")

        self.assertEqual(res["status"], "error")
        self.assertEqual(res["source_type"], "yt-dlp")
        self.assertEqual(len(created_dirs), 1)
        self.assertFalse(os.path.exists(created_dirs[0]))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe required")
class TestRealFFmpegTelemetry(unittest.TestCase):
    """End-to-end tests on real synthetic MP4 videos generated via ffmpeg."""

    def test_real_mp4_motion_audio_leading_silence_6_frames_and_zero_temp_leak(self):
        with tempfile.TemporaryDirectory(prefix="test_scale_mp4_") as workdir:
            mp4_path = os.path.join(workdir, "synthetic_hook.mp4")
            _make_synthetic_mp4(mp4_path, duration=4.0, with_audio=True, leading_silence=1.0)

            tmp_root = tempfile.gettempdir()
            before_scale_dirs = {
                name for name in os.listdir(tmp_root) if name.startswith("scale_vid_")
            }

            res = S.extract_scale_video_telemetry(mp4_path, max_seconds=20.0, want_frames=True)

            after_scale_dirs = {
                name for name in os.listdir(tmp_root) if name.startswith("scale_vid_")
            }
            self.assertEqual(after_scale_dirs - before_scale_dirs, set(), "Temp dirs leaked on disk!")

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["source_type"], "local")
            self.assertGreater(res["motion_0_3s"], 0.0)
            self.assertGreater(res["motion_body"], 0.0)
            self.assertGreater(res["hook_motion_ratio"], 0.0)
            self.assertIsNotNone(res["mean_volume_db"])
            self.assertIsNotNone(res["max_volume_db"])
            self.assertIsNotNone(res["dynamic_range_db"])
            self.assertGreaterEqual(res["dynamic_range_db"], 0.0)
            self.assertGreaterEqual(res["leading_silence_sec"], 0.75)
            self.assertGreater(res["silence_ratio"], 0.15)
            self.assertEqual(len(res["frames"]), 6)
            self.assertEqual(len(res["frame_timestamps"]), 6)
            for frame_bytes in res["frames"]:
                self.assertIsInstance(frame_bytes, bytes)
                self.assertTrue(frame_bytes.startswith(b"\xff\xd8"), "Frame must be valid JPEG SOI")
                self.assertGreater(len(frame_bytes), 100)

    def test_real_mp4_detects_scene_cuts_in_first_3s(self):
        with tempfile.TemporaryDirectory(prefix="test_scale_cuts_") as workdir:
            mp4_path = os.path.join(workdir, "synthetic_cuts.mp4")
            _make_synthetic_mp4(mp4_path, duration=4.0, scene_cuts=True)

            res = S.extract_scale_video_telemetry(mp4_path, max_seconds=20.0, want_frames=True)

            self.assertEqual(res["status"], "ok")
            self.assertGreaterEqual(res["cuts_total"], 2)
            self.assertGreaterEqual(res["cuts_0_3s"], 2)
            self.assertIsNotNone(res["first_cut_sec"])
            self.assertAlmostEqual(res["first_cut_sec"], 1.5, delta=0.35)
            self.assertGreater(res["cuts_per_min"], 0.0)
            self.assertGreater(res["motion_0_3s"], 0.0)
            self.assertEqual(len(res["frames"]), 6)

    def test_real_mp4_video_only_and_want_frames_false(self):
        with tempfile.TemporaryDirectory(prefix="test_scale_vidonly_") as workdir:
            mp4_path = os.path.join(workdir, "video_only.mp4")
            _make_synthetic_mp4(mp4_path, duration=4.0, with_audio=False)

            res = S.extract_scale_video_telemetry(mp4_path, max_seconds=20.0, want_frames=False)

            self.assertEqual(res["status"], "ok")
            self.assertGreater(res["motion_0_3s"], 0.0)
            self.assertIsNone(res["mean_volume_db"])
            self.assertIsNone(res["max_volume_db"])
            self.assertIsNone(res["dynamic_range_db"])
            self.assertEqual(res["leading_silence_sec"], 0.0)
            self.assertEqual(res["silence_ratio"], 0.0)
            self.assertEqual(res["frames"], [])
            self.assertEqual(res["frame_timestamps"], [])

    def test_real_mp4_respects_max_seconds_bound(self):
        with tempfile.TemporaryDirectory(prefix="test_scale_bound_") as workdir:
            mp4_path = os.path.join(workdir, "bounded.mp4")
            _make_synthetic_mp4(mp4_path, duration=4.0, with_audio=True)

            res = S.extract_scale_video_telemetry(mp4_path, max_seconds=2.0, want_frames=True)

            self.assertEqual(res["status"], "ok")
            self.assertLessEqual(res["sampled_duration_sec"], 2.05)
            self.assertEqual(res["motion_body"], 0.0)  # no frames > 3.0s
            self.assertTrue(all(ts < 2.0 for ts in res["frame_timestamps"]))

    def test_watch_url_with_mocked_ytdlp_runs_real_ffmpeg_and_cleans_up(self):
        created_dirs = []
        real_run = subprocess.run

        with tempfile.TemporaryDirectory(prefix="test_scale_fixture_") as fixture_dir:
            fixture_mp4 = os.path.join(fixture_dir, "fixture.mp4")
            _make_synthetic_mp4(fixture_mp4, duration=4.0, with_audio=True)

            def smart_run(cmd, **kwargs):
                if os.path.basename(cmd[0]) == "yt-dlp":
                    out_idx = cmd.index("-o") + 1
                    out_dir = os.path.dirname(cmd[out_idx])
                    created_dirs.append(out_dir)
                    shutil.copyfile(fixture_mp4, os.path.join(out_dir, "clip.mp4"))
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                return real_run(cmd, **kwargs)

            with (
                mock.patch.object(
                    S,
                    "_find_binary",
                    side_effect=lambda name: "/fake/yt-dlp" if name == "yt-dlp" else shutil.which(name),
                ),
                mock.patch("subprocess.run", side_effect=smart_run),
            ):
                res = S.extract_scale_video_telemetry(
                    "https://www.youtube.com/shorts/synthetic123",
                    max_seconds=20.0,
                    want_frames=True,
                )

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["source_type"], "yt-dlp")
        self.assertEqual(len(res["frames"]), 6)
        self.assertEqual(len(created_dirs), 1)
        self.assertFalse(os.path.exists(created_dirs[0]), "Downloaded yt-dlp clip dir must be deleted!")


class TestSaveTranscriptToDb(unittest.TestCase):
    """Tests for DB transcript persistence using real researcher.db.SCHEMA."""

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(researcher_db.SCHEMA)

    def tearDown(self):
        self.conn.close()

    def test_insert_and_upsert_transcript_from_fetch_result(self):
        res1 = {
            "status": "ok",
            "source": "yt-dlp:json3",
            "segments": [{"start": 0.1, "end": 2.0, "text": "First version hook"}],
            "metrics": S.compute_speech_metrics([{"start": 0.1, "end": 2.0, "text": "First version hook"}]),
        }
        ok1 = S.save_transcript_to_db(self.conn, "yt:abc123", res1)
        self.assertTrue(ok1)

        row = self.conn.execute("SELECT item_id, text, fetched_at FROM transcripts WHERE item_id=?", ("yt:abc123",)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["text"], "First version hook")
        self.assertIsInstance(row["fetched_at"], int)
        self.assertGreater(row["fetched_at"], 0)

        # Upsert new version for same item_id
        res2 = {
            "status": "ok",
            "source": "raw_item:transcript",
            "segments": [{"start": 0.0, "end": 2.5, "text": "Updated hook text"}],
            "metrics": S.compute_speech_metrics([{"start": 0.0, "end": 2.5, "text": "Updated hook text"}]),
        }
        ok2 = S.save_transcript_to_db(self.conn, "yt:abc123", res2)
        self.assertTrue(ok2)

        rows = self.conn.execute("SELECT item_id, text FROM transcripts WHERE item_id=?", ("yt:abc123",)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "Updated hook text")

    def test_skip_unavailable_or_empty_without_overwriting_existing(self):
        self.assertTrue(S.save_transcript_to_db(self.conn, "ig:999", "Existing good transcript"))
        self.assertFalse(S.save_transcript_to_db(self.conn, "ig:999", {"status": "unavailable", "segments": [], "metrics": {}}))
        self.assertFalse(S.save_transcript_to_db(self.conn, "ig:999", {"status": "error", "segments": [], "metrics": {}}))
        self.assertFalse(S.save_transcript_to_db(self.conn, "ig:999", {"status": "ok", "segments": [], "metrics": {"full_text": ""}}))

        row = self.conn.execute("SELECT text FROM transcripts WHERE item_id=?", ("ig:999",)).fetchone()
        self.assertEqual(row["text"], "Existing good transcript")

    def test_save_transcript_fallback_to_segments_when_metrics_missing(self):
        res = {"status": "ok", "segments": [{"start": 0.0, "end": 1.0, "text": "Seg A"}, {"start": 1.0, "end": 2.0, "text": "Seg B"}]}
        self.assertTrue(S.save_transcript_to_db(self.conn, "tt:42", res))
        row = self.conn.execute("SELECT text FROM transcripts WHERE item_id=?", ("tt:42",)).fetchone()
        self.assertEqual(row["text"], "Seg A Seg B")

    def test_save_transcript_graceful_on_invalid_conn_or_missing_table(self):
        self.assertFalse(S.save_transcript_to_db(None, "yt:1", "hello"))
        self.assertFalse(S.save_transcript_to_db(self.conn, "", "hello"))

        empty_conn = sqlite3.connect(":memory:")
        try:
            self.assertFalse(S.save_transcript_to_db(empty_conn, "yt:1", "hello"))
        finally:
            empty_conn.close()


class TestConsumerScaleGuardrails(unittest.TestCase):
    def test_scale_profile_constants_exported(self):
        self.assertEqual(S.MAX_CONCURRENT_PROBES, 3)
        self.assertEqual(S.MAX_PROBE_TIMEOUT_SEC, 8.0)
        self.assertEqual(S.MAX_SUBTITLE_BYTES, 256 * 1024)
        self.assertIsInstance(S.SCALE_PROFILE, dict)
        self.assertEqual(S.SCALE_PROFILE["max_concurrent_probes"], 3)
        self.assertEqual(S.SCALE_PROFILE["max_probe_timeout_sec"], 8.0)
        self.assertEqual(S.SCALE_PROFILE["max_subtitle_bytes"], 256 * 1024)
        self.assertTrue(S.SCALE_PROFILE["consumer_scale_default"])
        self.assertTrue(S.SCALE_PROFILE["zero_gpu"])
        self.assertFalse(S.SCALE_PROFILE["allow_remote_video_download_default"])

    def test_runtime_capabilities_all_binaries_missing(self):
        with mock.patch("shutil.which", return_value=None):
            caps = S.runtime_capabilities()
        self.assertIsNone(caps["ffmpeg"])
        self.assertIsNone(caps["ffprobe"])
        self.assertIsNone(caps["yt_dlp"])
        self.assertFalse(caps["has_ffmpeg"])
        self.assertFalse(caps["has_ffprobe"])
        self.assertFalse(caps["has_yt_dlp"])
        self.assertFalse(caps["can_local_probe"])
        self.assertFalse(caps["can_remote_subtitles"])
        self.assertTrue(caps["zero_compute_ready"])
        self.assertEqual(caps["recommended_mode"], "zero_compute_metadata")
        self.assertEqual(caps["scale_profile"]["max_concurrent_probes"], 3)

    def test_runtime_capabilities_partial_and_full_binaries(self):
        def fake_which(name: str):
            return "/usr/bin/ffmpeg" if name == "ffmpeg" else None

        with mock.patch("shutil.which", side_effect=fake_which):
            caps = S.runtime_capabilities()
        self.assertEqual(caps["ffmpeg"], "/usr/bin/ffmpeg")
        self.assertIsNone(caps["ffprobe"])
        self.assertIsNone(caps["yt_dlp"])
        self.assertTrue(caps["has_ffmpeg"])
        self.assertTrue(caps["can_local_probe"])
        self.assertFalse(caps["can_remote_subtitles"])
        self.assertEqual(caps["recommended_mode"], "local_ffmpeg_probe")

    def test_subtitle_byte_cap_enforced(self):
        oversized = "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nStop wasting time\n\n" + ("A" * (S.MAX_SUBTITLE_BYTES + 40_000))
        capped = S._cap_subtitle_text(oversized)
        self.assertLessEqual(len(capped.encode("utf-8")), S.MAX_SUBTITLE_BYTES)


class TestZeroComputeSignalsAverageUserEnv(unittest.TestCase):
    """Simulates an average user's 8GB laptop or serverless worker with NO ffmpeg and NO yt-dlp."""

    def test_average_user_zero_binaries_no_crash_no_subprocess_under_5ms(self):
        items = [
            {
                "id": "ugc-1",
                "archetype": "ugc",
                "url": "https://www.tiktok.com/@creator/video/7412345678901234567",
                "title": "I tested 3 serums and this cleared my skin in 7 days instead of $200 creams",
                "duration": 24,
                "extra": {
                    "subtitles": (
                        "WEBVTT\n\n"
                        "00:00:00.100 --> 00:00:02.800\n"
                        "Stop buying $200 creams I tested this serum in 7 days\n\n"
                        "00:00:03.000 --> 00:00:08.500\n"
                        "It cleared my redness by day 3 without any irritation\n"
                    )
                },
            },
            {
                "id": "th-1",
                "archetype": "talking_head",
                "url": "https://www.youtube.com/shorts/abcdefghijk",
                "title": "Stop making these 3 pricing mistakes instead of raising retainers",
                "duration": 30,
                "transcript": (
                    "Stop making these 3 pricing mistakes right now. "
                    "Step 1 cut hourly billing instead of discounting. "
                    "We tested this on 12 clients and saved 10 hours per week."
                ),
            },
            {
                "id": "pd-1",
                "archetype": "product_demo",
                "url": "https://www.instagram.com/reel/CxYz12345/",
                "title": "How I automated invoicing in 30 seconds vs doing it manually",
                "duration": 20,
                "extra": json.dumps({
                    "subtitles": {
                        "events": [
                            {"tStartMs": 100, "dDurationMs": 2600, "segs": [{"utf8": "Step 1 click run and watch this workflow finish in 30 seconds"}]},
                            {"tStartMs": 3100, "dDurationMs": 4000, "segs": [{"utf8": "I saved 5 hours every week instead of manual copy paste"}]},
                        ]
                    }
                }),
            },
            {
                "id": "vc-1",
                "archetype": "viral_clip",
                "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                "title": "Founder vs VC debate on why 90% of startups fail in 90 days",
                "duration": 35,
            },
        ]

        with (
            mock.patch("shutil.which", return_value=None),
            mock.patch("subprocess.run", side_effect=AssertionError("Must never spawn subprocesses when binaries are absent or remote URLs in consumer_scale")),
        ):
            t0 = time.perf_counter()
            results = S.extract_scale_signals_batch(items, consumer_scale=True)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertEqual(len(results), 4)
        per_item_ms = elapsed_ms / len(results)
        self.assertLess(per_item_ms, 5.0, f"Zero-compute path exceeded 5ms/item budget: {per_item_ms:.2f}ms")

        by_arch = {r["archetype"]: r for r in results}
        self.assertEqual(set(by_arch.keys()), {"ugc", "talking_head", "product_demo", "viral_clip"})

        for arch, sig in by_arch.items():
            self.assertEqual(sig["status"], "ok")
            self.assertEqual(sig["signal_mode"], "zero_compute_metadata")
            self.assertTrue(sig["is_estimated"])
            self.assertIsNone(sig["video_telemetry"])
            self.assertEqual(sig["probe_skipped_reason"], "remote_url_consumer_scale")
            self.assertEqual(sig["cut_cadence_prior"], S.CUT_CADENCE_PRIORS[arch])
            self.assertGreater(sig["hook_word_count_est"], 0.0)
            self.assertGreaterEqual(sig["opening_claim_specificity"], 0.45)
            self.assertLessEqual(sig["opening_claim_specificity"], 1.0)
            self.assertIn("cut_cadence_prior", sig["estimated_fields"])

        # Archetype-specific cut cadence priors are properly differentiated
        self.assertLess(by_arch["talking_head"]["cut_cadence_prior"], by_arch["product_demo"]["cut_cadence_prior"])
        self.assertLess(by_arch["product_demo"]["cut_cadence_prior"], by_arch["ugc"]["cut_cadence_prior"])
        self.assertLess(by_arch["ugc"]["cut_cadence_prior"], by_arch["viral_clip"]["cut_cadence_prior"])

        # Timed VTT cues on UGC yield measured spoken_wpm_est and hook words
        self.assertTrue(by_arch["ugc"]["has_timed_cues"])
        self.assertEqual(by_arch["ugc"]["hook_word_count_est"], 11.0)
        self.assertGreater(by_arch["ugc"]["spoken_wpm_est"], 80.0)
        self.assertIn("hook_word_count_est", by_arch["ugc"]["measured_fields"])
        self.assertIn("spoken_wpm_est", by_arch["ugc"]["measured_fields"])

        # Timed json3 cues on product_demo
        self.assertTrue(by_arch["product_demo"]["has_timed_cues"])
        self.assertEqual(by_arch["product_demo"]["hook_word_count_est"], 12.0)
        self.assertGreater(by_arch["product_demo"]["spoken_wpm_est"], 100.0)

        # Plain transcript + duration on talking_head
        self.assertTrue(by_arch["talking_head"]["has_transcript"])
        self.assertFalse(by_arch["talking_head"]["has_timed_cues"])
        self.assertGreater(by_arch["talking_head"]["spoken_wpm_est"], 40.0)

        # Caption-only fallback on viral_clip still scores hook words & specificity cleanly
        self.assertFalse(by_arch["viral_clip"]["has_transcript"])
        self.assertEqual(by_arch["viral_clip"]["spoken_wpm_est"], 0.0)
        self.assertGreater(by_arch["viral_clip"]["hook_word_count_est"], 0.0)

    def test_opening_claim_specificity_contrasts_concrete_vs_generic(self):
        with mock.patch("shutil.which", return_value=None):
            generic = S.extract_zero_compute_signals(
                {"title": "Hey guys welcome back to my channel", "duration": 20, "archetype": "talking_head"},
                transcript_text="Hey guys welcome back to my channel today we are chatting about life",
            )
            concrete = S.extract_zero_compute_signals(
                {"title": "Skincare switch", "duration": 20, "archetype": "ugc"},
                transcript_text="Stop wasting $150 on cleansers. Step 1: I tested this in 3 days and it cleared my skin instead of breaking me out.",
            )

        self.assertLessEqual(generic["opening_claim_specificity"], 0.1)
        self.assertGreaterEqual(concrete["opening_claim_specificity"], 0.85)
        self.assertIn("concrete_number", concrete["specificity_signals"])
        self.assertIn("timeframe_or_step", concrete["specificity_signals"])
        self.assertIn("first_person_proof", concrete["specificity_signals"])
        self.assertIn("sharp_contrast", concrete["specificity_signals"])

    def test_local_file_degrades_cleanly_when_ffmpeg_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_mp4 = os.path.join(tmp, "clip.mp4")
            with open(fake_mp4, "wb") as fh:
                fh.write(b"\x00\x00\x00\x18ftypmp42")

            with (
                mock.patch("shutil.which", return_value=None),
                mock.patch("subprocess.run", side_effect=AssertionError("Must not invoke subprocess when ffmpeg is missing")),
            ):
                sig = S.extract_scale_signals(
                    {"title": "Step 1 workflow saved 4 hours", "duration": 18, "archetype": "product_demo"},
                    video_path=fake_mp4,
                    transcript_text="Step 1 run this workflow and I saved 4 hours in 2 days",
                    consumer_scale=True,
                )

        self.assertEqual(sig["status"], "ok")
        self.assertEqual(sig["signal_mode"], "zero_compute_metadata")
        self.assertEqual(sig["probe_skipped_reason"], "ffmpeg_missing")
        self.assertIsNone(sig["video_telemetry"])
        self.assertEqual(sig["cut_cadence_prior"], S.CUT_CADENCE_PRIORS["product_demo"])

    def test_extract_scale_video_telemetry_consumer_scale_skips_remote_download(self):
        with mock.patch("subprocess.run", side_effect=AssertionError("consumer_scale=True must never download remote URLs")):
            res = S.extract_scale_video_telemetry(
                "https://www.youtube.com/shorts/abcdefghijk",
                duration_hint_s=22.0,
                consumer_scale=True,
            )
        self.assertEqual(res["status"], "skipped_consumer_scale")
        self.assertEqual(res["source_type"], "remote_skipped")
        self.assertEqual(res["signal_mode"], "zero_compute_metadata")


class TestBoundedConcurrencyAndLocalProbeUpgrade(unittest.TestCase):
    def test_batch_concurrency_strictly_bounded_to_max_concurrent_probes(self):
        active = 0
        peak = 0
        lock = threading.Lock()

        def slow_probe(source, **kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                if active > peak:
                    peak = active
            time.sleep(0.03)
            with lock:
                active -= 1
            return {
                "status": "ok",
                "source_type": "local",
                "signal_mode": "local_ffmpeg_probe",
                "duration_sec": 10.0,
                "sampled_duration_sec": 10.0,
                "cuts_0_3s": 1,
                "cuts_total": 4,
                "cuts_per_min": 24.0,
                "first_cut_sec": 1.5,
                "cut_times": [1.5, 4.0, 7.0, 9.0],
                "motion_0_3s": 8.0,
                "motion_body": 5.0,
                "hook_motion_ratio": 1.6,
                "mean_volume_db": -16.0,
                "max_volume_db": -2.0,
                "dynamic_range_db": 14.0,
                "leading_silence_sec": 0.1,
                "silence_ratio": 0.05,
                "frames": [],
                "frame_timestamps": [],
            }

        with tempfile.TemporaryDirectory() as tmp:
            items = []
            for i in range(9):
                fpath = os.path.join(tmp, f"v{i}.mp4")
                with open(fpath, "wb") as fh:
                    fh.write(b"fake")
                items.append({
                    "id": f"local-{i}",
                    "archetype": "ugc",
                    "local_video_path": fpath,
                    "title": f"I tested step {i + 1} in 3 days",
                    "duration": 10,
                })

            with (
                mock.patch.object(S, "_find_binary", return_value="/usr/bin/ffmpeg"),
                mock.patch.object(S, "extract_scale_video_telemetry", side_effect=slow_probe),
            ):
                results = S.extract_scale_signals_batch(items, consumer_scale=True, max_workers=16)

        self.assertEqual(len(results), 9)
        self.assertLessEqual(peak, S.MAX_CONCURRENT_PROBES)
        self.assertGreaterEqual(peak, 2)
        for sig in results:
            self.assertEqual(sig["signal_mode"], "local_ffmpeg_probe")
            self.assertFalse(sig["is_estimated"])
            self.assertEqual(sig["cuts_per_min"], 24.0)
            self.assertEqual(sig["cut_cadence_prior"], S.CUT_CADENCE_PRIORS["ugc"])

    def test_semaphore_bounds_direct_parallel_video_telemetry_calls(self):
        active = 0
        peak = 0
        lock = threading.Lock()

        def fake_run(cmd, **kwargs):
            nonlocal active, peak
            if os.path.basename(cmd[0]) == "ffmpeg":
                with lock:
                    active += 1
                    if active > peak:
                        peak = active
                time.sleep(0.03)
                with lock:
                    active -= 1
                stderr = (
                    "frame:0 pts:0 pts_time:0.5\nlavfi.signalstats.YDIF=5.0\n"
                    "mean_volume: -14.0 dB\nmax_volume: -1.0 dB\n"
                )
                return mock.Mock(returncode=0, stdout="", stderr=stderr)
            return mock.Mock(
                returncode=0,
                stdout=json.dumps({"streams": [{"codec_type": "video"}, {"codec_type": "audio"}], "format": {"duration": "8.0"}}),
                stderr="",
            )

        with tempfile.TemporaryDirectory() as tmp:
            fpath = os.path.join(tmp, "sample.mp4")
            with open(fpath, "wb") as fh:
                fh.write(b"fake")

            with (
                mock.patch.object(S, "_find_binary", side_effect=lambda n: f"/usr/bin/{n}"),
                mock.patch.object(S.subprocess, "run", side_effect=fake_run),
            ):
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    futs = [
                        pool.submit(
                            S.extract_scale_video_telemetry,
                            fpath,
                            max_seconds=30.0,
                            want_frames=False,
                            consumer_scale=True,
                        )
                        for _ in range(8)
                    ]
                    outs = [f.result() for f in futs]

        self.assertEqual(len(outs), 8)
        self.assertTrue(all(o["status"] == "ok" and o["signal_mode"] == "local_ffmpeg_probe" for o in outs))
        self.assertLessEqual(peak, S.MAX_CONCURRENT_PROBES)

    @unittest.skipUnless(shutil.which("ffmpeg"), "local ffmpeg required for real probe upgrade test")
    def test_real_local_mp4_upgrades_signal_mode_to_local_ffmpeg_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            mp4_path = os.path.join(tmp, "real_probe.mp4")
            _make_synthetic_mp4(mp4_path, duration=4.0, with_audio=True, scene_cuts=True)

            t0 = time.perf_counter()
            sig = S.extract_scale_signals(
                {
                    "title": "I tested 3 cuts in 4 seconds instead of static frames",
                    "archetype": "ugc",
                    "duration": 4.0,
                },
                video_path=mp4_path,
                consumer_scale=True,
                want_frames=False,
            )
            elapsed = time.perf_counter() - t0

        self.assertLess(elapsed, S.MAX_PROBE_TIMEOUT_SEC)
        self.assertEqual(sig["status"], "ok")
        self.assertEqual(sig["signal_mode"], "local_ffmpeg_probe")
        self.assertFalse(sig["is_estimated"])
        self.assertIsNotNone(sig["video_telemetry"])
        self.assertGreaterEqual(sig["cuts_0_3s"], 1)
        self.assertGreater(sig["cuts_per_min"], 0.0)
        self.assertEqual(sig["cut_cadence_prior"], S.CUT_CADENCE_PRIORS["ugc"])


if __name__ == "__main__":
    unittest.main()
