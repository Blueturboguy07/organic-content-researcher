"""Spec-only contract tests for docs/WHY_VIRAL.md."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import atexit
import contextlib
import copy
import inspect
import io
import json
import math
import os
import random
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="why_viral_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "why_viral.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hypothesis import given, settings, strategies as st  # noqa: E402
from researcher import db as D, describe, llm, pack, why_viral  # noqa: E402

_REAL_LLM_CHAT = llm.chat

NL = chr(10)
TAB = chr(9)


def _fresh_db(tmpdir, name="store.sqlite"):
    path = os.path.join(tmpdir, name)
    old = D.DB_PATH
    D.DB_PATH = path
    try:
        conn = D.connect()
    finally:
        D.DB_PATH = old
    return conn, path


def _seed_item(conn, item):
    """Insert an item into the sqlite store using db.upsert_item."""
    if hasattr(D, "upsert_item"):
        sig = inspect.signature(D.upsert_item)
        required = [
            p for p in sig.parameters.values()
            if p.default is inspect.Parameter.empty
            and p.kind in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        if len(required) == 2:
            D.upsert_item(conn, item)
        elif len(required) == 3:
            if required[1].name in ("run_id", "rid"):
                D.upsert_item(conn, 1, item)
            else:
                D.upsert_item(conn, item, item.get("fetched_at", 1_760_000_000))
        else:
            D.upsert_item(conn, item)
        conn.commit()


def _make_llm_stub(tmpdir, reply_obj, counter_file=None, exit_code=0, name="llm_stub.py"):
    """Write an executable local LLM_COMMAND script that prints reply_obj JSON."""
    script_path = os.path.join(tmpdir, name)
    payload_text = reply_obj if isinstance(reply_obj, str) else json.dumps(reply_obj)
    lines = [
        "#!/usr/bin/env python3",
        "import sys",
        "sys.stdin.read()",
    ]
    if counter_file:
        lines.append(
            f"with open({counter_file!r}, 'a', encoding='utf-8') as f: f.write('1' + chr(10))"
        )
    if exit_code != 0:
        lines.append("sys.stderr.write('simulated llm failure' + chr(10))")
        lines.append(f"sys.exit({int(exit_code)})")
    else:
        lines.append(f"sys.stdout.write({payload_text!r})")
    with open(script_path, "w", encoding="utf-8") as fh:
        fh.write(NL.join(lines) + NL)
    os.chmod(
        script_path,
        os.stat(script_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH,
    )
    return f"{shlex.quote(sys.executable)} {shlex.quote(script_path)}"


def _sample_breakdown(
    concept="Explains losing $18,000 because of one missing freelance contract clause.",
    ending="Tells freelancers to check section four before signing.",
    on_screen_text="$18,000 is what one missing clause cost me.",
):
    return {
        "concept": concept,
        "format": "direct-to-camera storytime",
        "viral_driver": "Opening with the $18,000 loss creates instant stakes.",
        "share_trigger": "practical_save",
        "hook": {
            "visual": "Close-up of creator holding a printed contract",
            "on_screen_text": on_screen_text,
            "audio": "$18,000 is what one missing clause cost me.",
            "why": "Combines a concrete dollar loss with an avoidable mistake.",
        },
        "beats": [
            {"t": 0.0, "what": "States the $18,000 loss from a missing clause."},
            {"t": 3.5, "what": "Highlights the exact clause to add before signing."},
        ],
        "retention": [
            "Open loop on which clause caused the $18,000 loss",
            "Fast visual cut to highlighted contract page",
        ],
        "reward": {
            "type": "education",
            "what": "Exact contract protection freelancers can copy.",
        },
        "ending": ending,
        "sound_off": "Large captions carry the $18,000 hook and checklist.",
        "borrow": "Lead with the specific dollar cost of a common mistake.",
    }


def _sample_scorecard_input(score=4):
    criteria = {
        key: {"score": score, "note": f"solid {key}"}
        for key, _, _, _ in why_viral.CRITERIA
    }
    return {
        "criteria": criteria,
        "compliance": {"score": score, "note": "compliant"},
    }


def _sample_llm_reply(breakdown=None, scorecard=None):
    b = breakdown if breakdown is not None else _sample_breakdown()
    sc = scorecard if scorecard is not None else _sample_scorecard_input(4)
    # Provide both flat and nested keys so any spec-compliant parser succeeds.
    reply = dict(b)
    reply["breakdown"] = b
    reply["scorecard"] = sc
    reply["criteria"] = sc["criteria"]
    reply["compliance"] = sc["compliance"]
    return reply


def _sample_item(
    item_id="yt:clause18k",
    text="$18,000 is what one missing clause cost me. Never sign a freelance deal without reading section four.",
):
    return {
        "id": item_id,
        "kind": "video",
        "platform": "youtube",
        "url": f"https://youtube.com/shorts/{item_id.split(':')[-1]}",
        "author": "contract_coach",
        "title": "$18,000 is what one missing clause cost me.",
        "text": text,
        "published_at": 1_759_000_000,
        "fetched_at": 1_759_864_000,
        "duration": 26.0,
        "duration_seconds": 26.0,
        "views": 185_000,
        "likes": 9_200,
        "comments": 310,
        "shares": 640,
        "saves": 1_450,
        "outlier": 9.2,
        "baseline_n": 18,
        "baseline_median": 20_000,
        "age_days": 10.0,
        "extra": {},
        "niches": ["freelance"],
        "metrics": {
            "views": 185_000,
            "likes": 9_200,
            "comments": 310,
            "shares": 640,
            "saves": 1_450,
        },
    }


def _sample_references_result(item_id="yt:clause18k"):
    return {
        "schema": "references/1",
        "niche": "freelance contracts",
        "generated_at": 1_760_000_000,
        "status": "ok",
        "why": "1 strong reference",
        "k": 3,
        "spend": {
            "paid_search_micros_this_run": 0,
            "paid_search_micros_total": 0,
            "cap_micros": 2_000_000,
            "llm_calls": 2,
        },
        "decisions": [],
        "sources": [],
        "rejected": {},
        "grounding": [],
        "loosely_related": [],
        "references": [
            {
                "rank": 1,
                "id": item_id,
                "platform": "youtube",
                "url": f"https://youtube.com/shorts/{item_id.split(':')[-1]}",
                "link_checked_at": 1_760_000_000,
                "author": "contract_coach",
                "title": "$18,000 is what one missing clause cost me.",
                "text": "$18,000 is what one missing clause cost me. Never sign a freelance deal without reading section four.",
                "published_at": 1_759_000_000,
                "fetched_at": 1_759_864_000,
                "duration_seconds": 26.0,
                "language": "en",
                "language_mark": None,
                "numbers": {
                    "views": 185_000,
                    "likes": 9_200,
                    "comments": 310,
                    "shares": 640,
                    "saves": 1_450,
                    "age_days": 10.0,
                    "outlier": 9.2,
                    "outlier_basis": "median of last 18 Shorts",
                    "baseline_n": 18,
                    "baseline_median": 20_000,
                    "pace": 18_500.0,
                    "engagement": 0.062,
                },
                "hook": {
                    "quote": "$18,000 is what one missing clause cost me.",
                    "source": "caption",
                    "type": "cost_confession",
                },
                "beats": ["States the $18,000 loss", "Shows section four"],
                "format": {"label": "talking_head", "visual": "direct to camera"},
                "what_happens": "Creator explains the $18,000 mistake.",
                "reason": {
                    "why_it_works": "9.2x channel median",
                    "fit": "Directly teaches freelance contract clauses",
                    "relevance": 5,
                    "judged_by": "strong",
                },
                "confidence": {"value": 0.88, "level": "high", "limited_by": []},
                "audio": {
                    "status": "not_extracted",
                    "transcript": None,
                    "music": None,
                    "speech": None,
                },
                "cuts": {
                    "status": "not_extracted",
                    "cut_times": None,
                    "shot_lengths": None,
                    "caption_changes": None,
                },
            }
        ],
    }


def _probe_json(width=1080, height=1920, duration=20.0, tags=None, side_data=None, has_audio=True):
    vstream = {
        "codec_type": "video",
        "width": width,
        "height": height,
        "duration": str(duration),
    }
    if tags is not None:
        vstream["tags"] = tags
    if side_data is not None:
        vstream["side_data_list"] = side_data
    streams = [vstream]
    if has_audio:
        streams.append({"codec_type": "audio", "codec_name": "aac"})
    return {
        "streams": streams,
        "format": {"duration": str(duration)},
    }


class TestConstantsContract(unittest.TestCase):
    def test_schema_and_enum_constants(self):
        self.assertEqual(why_viral.SCHEMA, "why_viral/1")
        self.assertEqual(
            tuple(why_viral.SHARE_TRIGGERS),
            (
                "practical_save",
                "identity_share",
                "high_arousal_emotion",
                "social_currency",
                "story_turn",
                "other",
            ),
        )
        self.assertEqual(
            tuple(why_viral.REWARD_TYPES),
            ("education", "entertainment", "inspiration", "other"),
        )

    def test_criteria_and_groups_constants(self):
        expected_criteria = {
            "hook",
            "first_frame",
            "audience",
            "engagement",
            "retention",
            "watch_time",
            "pacing",
            "storytelling",
            "pattern_interrupts",
            "clarity",
            "value",
            "emotion",
            "credibility",
            "authenticity",
            "cta",
            "conversion",
            "visual",
            "audio",
            "platform_fit",
            "shareability",
        }
        expected_groups = {
            "hook": 15,
            "audience": 15,
            "retention": 15,
            "clarity": 15,
            "proof": 10,
            "cta": 10,
            "production": 10,
            "platform": 5,
            "compliance": 5,
        }

        self.assertEqual(len(why_viral.CRITERIA), 20)
        self.assertEqual(len(why_viral.GROUPS), 9)

        group_map = {}
        for item in why_viral.GROUPS:
            self.assertEqual(len(item), 3)
            gkey, label, max_pts = item
            self.assertIsInstance(gkey, str)
            self.assertIsInstance(label, str)
            self.assertTrue(label.strip())
            self.assertIsInstance(max_pts, int)
            group_map[gkey] = max_pts

        self.assertEqual(group_map, expected_groups)
        self.assertEqual(sum(group_map.values()), 100)

        seen_keys = set()
        for item in why_viral.CRITERIA:
            self.assertEqual(len(item), 4)
            ckey, label, desc, gkey = item
            self.assertIsInstance(ckey, str)
            self.assertIsInstance(label, str)
            self.assertIsInstance(desc, str)
            self.assertTrue(label.strip())
            self.assertTrue(desc.strip())
            self.assertIn(gkey, group_map)
            seen_keys.add(ckey)

        self.assertEqual(seen_keys, expected_criteria)


class TestScoreHookTextContract(unittest.TestCase):
    def _expected_score(self, res):
        c = res["checks"]
        raw = (
            0.20 * c["length"]
            + 0.25 * c["specificity"]
            + 0.25 * c["stakes"]
            + 0.20 * c["front_load"]
            + 0.10 * c["viewer_target"]
            - 20.0 * len(res["dealbreakers"])
        )
        return round(max(0.0, min(100.0, raw)), 1)

    def test_empty_whitespace_and_non_string(self):
        expected = {
            "score": 0.0,
            "word_count": 0,
            "spoken_seconds": 0.0,
            "checks": {
                "length": 0.0,
                "specificity": 0.0,
                "stakes": 0.0,
                "front_load": 0.0,
                "viewer_target": 0.0,
            },
            "dealbreakers": [],
            "formula_id": None,
            "formula_name": None,
        }
        for bad in ("", "   " + TAB + NL + "  ", None, 123):
            with self.subTest(bad=bad):
                self.assertEqual(why_viral.score_hook_text(bad), expected)

    def test_comma_dollar_amount_and_cost_confession(self):
        text = "$18,000 is what one missing clause cost me."
        res = why_viral.score_hook_text(text)

        self.assertEqual(res["word_count"], 8)
        self.assertEqual(res["spoken_seconds"], round(8 / 2.75, 1))
        self.assertEqual(res["dealbreakers"], [])
        self.assertEqual(res["formula_id"], 1)
        self.assertEqual(res["formula_name"], "Cost Confession")

        c = res["checks"]
        self.assertEqual(c["length"], 100.0)
        self.assertGreaterEqual(c["specificity"], 65.0)
        self.assertGreaterEqual(c["stakes"], 70.0)
        self.assertEqual(c["front_load"], 90.0)
        self.assertEqual(c["viewer_target"], 55.0)
        self.assertEqual(res["score"], self._expected_score(res))

    def test_spoken_numbers_and_proper_nouns_boost_specificity(self):
        base = why_viral.score_hook_text("this simple habit changes everything fast")
        spoken_twenty = why_viral.score_hook_text("twenty simple habits change everything fast")
        spoken_thousand = why_viral.score_hook_text("a thousand simple habits change everything fast")
        proper_noun = why_viral.score_hook_text("how Notion makes every simple habit work")
        both = why_viral.score_hook_text("twenty creators switched to Notion this week")

        self.assertEqual(base["checks"]["specificity"], 20.0)
        self.assertGreaterEqual(spoken_twenty["checks"]["specificity"], 65.0)
        self.assertGreaterEqual(spoken_thousand["checks"]["specificity"], 65.0)
        self.assertGreaterEqual(proper_noun["checks"]["specificity"], 45.0)
        self.assertEqual(both["checks"]["specificity"], 100.0)
        self.assertGreater(spoken_twenty["checks"]["specificity"], base["checks"]["specificity"])
        self.assertGreater(spoken_thousand["checks"]["specificity"], base["checks"]["specificity"])
        self.assertGreater(proper_noun["checks"]["specificity"], base["checks"]["specificity"])

    def test_imperative_opener_and_negative_command_formula(self):
        text = "Stop posting three times a day. Do this instead."
        res = why_viral.score_hook_text(text)

        self.assertEqual(res["checks"]["front_load"], 100.0)
        self.assertEqual(res["checks"]["stakes"], 90.0)
        self.assertEqual(res["formula_id"], 2)
        self.assertEqual(res["formula_name"], "Negative Command")
        self.assertEqual(res["dealbreakers"], [])
        self.assertEqual(res["score"], self._expected_score(res))

        weak = why_viral.score_hook_text("So today we look at simple lighting tricks.")
        self.assertEqual(weak["checks"]["front_load"], 35.0)

    def test_length_and_viewer_target_checks(self):
        short_res = why_viral.score_hook_text("Try this")
        self.assertEqual(short_res["word_count"], 2)
        self.assertEqual(short_res["checks"]["length"], 40.0)

        long_chars = why_viral.score_hook_text(
            "Extraordinary cinematography transforms documentary storytelling immediately everywhere"
        )
        self.assertEqual(long_chars["word_count"], 7)
        self.assertEqual(long_chars["checks"]["length"], 88.0)

        many_words = why_viral.score_hook_text(
            "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
        )
        self.assertEqual(many_words["word_count"], 16)
        self.assertEqual(many_words["checks"]["length"], 44.0)

        you_res = why_viral.score_hook_text("Your camera settings ruin outdoor shots.")
        self.assertEqual(you_res["checks"]["viewer_target"], 90.0)

        audience_res = why_viral.score_hook_text("Founders skip this simple contract review.")
        self.assertEqual(audience_res["checks"]["viewer_target"], 90.0)

        neutral_res = why_viral.score_hook_text("The lens captures bright studio light.")
        self.assertEqual(neutral_res["checks"]["viewer_target"], 25.0)

    def test_all_five_dealbreakers_and_clamping(self):
        cases = [
            ("stop_scrolling", "Stop scrolling and watch this editing trick."),
            ("in_this_video", "In this video I'm going to show you my editing trick."),
            ("greeting", "Hey guys try this simple editing trick."),
            ("hashtag", "Try this three step editing hack #fyp"),
            ("emoji", "Try this three step editing hack 🔥"),
        ]
        for label, text in cases:
            with self.subTest(dealbreaker=label):
                res = why_viral.score_hook_text(text)
                self.assertGreaterEqual(len(res["dealbreakers"]), 1)
                self.assertEqual(res["score"], self._expected_score(res))
                self.assertGreaterEqual(res["score"], 0.0)
                self.assertLessEqual(res["score"], 100.0)

        # Identical checks except for a single dealbreaker -> exact -20.0 penalty
        clean = why_viral.score_hook_text("Use this simple camera trick right now")
        with_tag = why_viral.score_hook_text("Use this simple camera trick right now #fyp")
        self.assertEqual(clean["dealbreakers"], [])
        self.assertEqual(len(with_tag["dealbreakers"]), 1)
        self.assertEqual(with_tag["checks"], clean["checks"])
        self.assertAlmostEqual(clean["score"] - with_tag["score"], 20.0, places=1)
        self.assertEqual(with_tag["score"], self._expected_score(with_tag))

        # Stacked dealbreakers clamp cleanly to 0.0
        stacked = why_viral.score_hook_text(
            "Hey guys stop scrolling in this video I'm going to show you #fyp 🔥"
        )
        self.assertGreaterEqual(len(stacked["dealbreakers"]), 4)
        self.assertEqual(stacked["score"], 0.0)
        for val in stacked["checks"].values():
            self.assertIsInstance(val, float)
            self.assertGreaterEqual(val, 0.0)
            self.assertLessEqual(val, 100.0)


class TestFfmpegSignalsContract(unittest.TestCase):
    def test_orientation_and_rotation(self):
        vert = why_viral.parse_ffmpeg_signals(_probe_json(1080, 1920, 25.0))
        self.assertTrue(vert["is_vertical"])
        self.assertEqual(vert["status"], "extracted")

        horiz = why_viral.parse_ffmpeg_signals(_probe_json(1920, 1080, 25.0))
        self.assertFalse(horiz["is_vertical"])

        rot_tag = why_viral.parse_ffmpeg_signals(
            _probe_json(1920, 1080, 25.0, tags={"rotate": "-90"})
        )
        self.assertTrue(rot_tag["is_vertical"])

        rot_tag_270 = why_viral.parse_ffmpeg_signals(
            _probe_json(1920, 1080, 25.0, tags={"rotate": "270"})
        )
        self.assertTrue(rot_tag_270["is_vertical"])

        rot_side = why_viral.parse_ffmpeg_signals(
            _probe_json(
                1920,
                1080,
                25.0,
                side_data=[{"side_data_type": "Display Matrix", "rotation": -90}],
            )
        )
        self.assertTrue(rot_side["is_vertical"])

        rot_vert_to_horiz = why_viral.parse_ffmpeg_signals(
            _probe_json(1080, 1920, 25.0, tags={"rotate": "90"})
        )
        self.assertFalse(rot_vert_to_horiz["is_vertical"])

    def test_scene_cuts_pacing_and_shot_lengths(self):
        scene_stderr = NL.join(
            [
                "[Parsed_showinfo_1 @ 0x1] n:0 pts:0 pts_time:0.0 pos:1",
                "[Parsed_showinfo_1 @ 0x1] n:1 pts:1 pts_time:8.5 pos:2",
                "[Parsed_showinfo_1 @ 0x1] n:2 pts:2 pts_time:1.256 pos:3",
                "[Parsed_showinfo_1 @ 0x1] n:3 pts:3 pts_time:3.0 pos:4",
                "[Parsed_showinfo_1 @ 0x1] n:4 pts:4 pts_time:1.256 pos:5",
                "[Parsed_showinfo_1 @ 0x1] n:5 pts:5 pts_time:2.1 pos:6",
                "[Parsed_showinfo_1 @ 0x1] n:6 pts:6 pts_time:20.0 pos:7",
                "[Parsed_showinfo_1 @ 0x1] n:7 pts:7 pts_time:24.5 pos:8",
                "[Parsed_showinfo_1 @ 0x1] n:8 pts:8 pts_time:-0.4 pos:9",
            ]
        )
        sig = why_viral.parse_ffmpeg_signals(
            _probe_json(1080, 1920, 20.0), scene_stderr=scene_stderr
        )

        self.assertEqual(sig["duration_seconds"], 20.0)
        self.assertEqual(sig["cut_times"], [1.26, 2.1, 3.0, 8.5])
        self.assertEqual(sig["cut_count"], 4)
        self.assertEqual(sig["cuts_in_first_3s"], 3)
        self.assertEqual(sig["cuts_per_minute"], 12.0)
        self.assertEqual(sig["cuts_per_10s"], 2.0)
        self.assertEqual(sig["shot_lengths"], [1.26, 0.84, 0.9, 5.5, 11.5])
        self.assertAlmostEqual(sum(sig["shot_lengths"]), 20.0, places=2)
        self.assertEqual(sig["avg_shot_seconds"], 4.0)

        no_cuts = why_viral.parse_ffmpeg_signals(_probe_json(1080, 1920, 30.0))
        self.assertEqual(no_cuts["cut_times"], [])
        self.assertEqual(no_cuts["cut_count"], 0)
        self.assertEqual(no_cuts["cuts_in_first_3s"], 0)
        self.assertEqual(no_cuts["shot_lengths"], [30.0])
        self.assertEqual(no_cuts["avg_shot_seconds"], 30.0)

    def test_audio_loudness_and_silences(self):
        audio_stderr = NL.join(
            [
                "[silencedetect @ 0x1] silence_start: 1.5",
                "[silencedetect @ 0x1] silence_end: 3.0 | silence_duration: 1.5",
                "[silencedetect @ 0x1] silence_start: 5.0",
                "[silencedetect @ 0x1] silence_end: 5.0 | silence_duration: 0.0",
                "[silencedetect @ 0x1] silence_start: 18.5",
                "[silencedetect @ 0x1] silence_end: 22.0 | silence_duration: 3.5",
                "[Parsed_ebur128_0 @ 0x1] t: 5.0 M: -15.0 S: -15.0 I: -16.1 LUFS",
                "  Summary:",
                "    Integrated loudness:",
                "      I:         -14.3 LUFS",
            ]
        )
        sig = why_viral.parse_ffmpeg_signals(
            _probe_json(1080, 1920, 20.0, has_audio=True),
            audio_stderr=audio_stderr,
        )
        self.assertEqual(sig["loudness_lufs"], -14.3)
        self.assertEqual(len(sig["silences"]), 2)
        self.assertAlmostEqual(sig["silences"][0]["start"], 1.5, places=2)
        self.assertAlmostEqual(sig["silences"][0]["end"], 3.0, places=2)
        self.assertAlmostEqual(sig["silences"][0]["duration"], 1.5, places=2)
        self.assertAlmostEqual(sig["silences"][1]["start"], 18.5, places=2)
        self.assertAlmostEqual(sig["silences"][1]["end"], 20.0, places=2)
        self.assertAlmostEqual(sig["silences"][1]["duration"], 1.5, places=2)
        self.assertEqual(sig["silence_ratio"], 0.15)

        no_audio = why_viral.parse_ffmpeg_signals(
            _probe_json(1080, 1920, 20.0, has_audio=False),
            audio_stderr=audio_stderr,
        )
        self.assertIsNone(no_audio["loudness_lufs"])

    def test_duration_fit_boundaries(self):
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=14.9))["duration_fit"], "short"
        )
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=15.0))["duration_fit"], "optimal"
        )
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=45.0))["duration_fit"], "optimal"
        )
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=60.0))["duration_fit"], "optimal"
        )
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=60.1))["duration_fit"], "long"
        )

    def test_extract_ffmpeg_signals_missing_file_raises(self):
        with self.assertRaises(FileNotFoundError):
            why_viral.extract_ffmpeg_signals("/nonexistent/path/to/missing_reel_999.mp4")

    def test_extract_ffmpeg_signals_shell_false_and_no_mutation(self):
        with tempfile.TemporaryDirectory(prefix="wv_vid_") as td:
            video_name = 'my "quoted" ' + "'reel' 1.mp4"
            video_path = os.path.join(td, video_name)
            original_bytes = bytes([0, 0, 0, 24]) + b"ftypmp42dummy-video-bytes"
            with open(video_path, "wb") as fh:
                fh.write(original_bytes)

            probe = _probe_json(1920, 1080, 20.0, tags={"rotate": "-90"}, has_audio=True)
            scene_out = NL.join(
                [
                    "[Parsed_showinfo_1 @ 0x1] pts_time:1.5",
                    "[Parsed_showinfo_1 @ 0x1] pts_time:6.0",
                ]
            ) + NL
            audio_out = NL.join(
                [
                    "[silencedetect @ 0x1] silence_start: 2.0",
                    "[silencedetect @ 0x1] silence_end: 3.0 | silence_duration: 1.0",
                    "  I: -14.3 LUFS",
                ]
            ) + NL

            recorded_calls = []

            def fake_run(cmd, *args, **kwargs):
                recorded_calls.append((cmd, kwargs))
                self.assertIsInstance(cmd, (list, tuple))
                self.assertFalse(kwargs.get("shell", False))
                self.assertIn(video_path, cmd)
                joined = " ".join(str(x) for x in cmd)
                exe = os.path.basename(str(cmd[0]))
                if "ffprobe" in exe:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps(probe), stderr=""
                    )
                has_scene = "showinfo" in joined or "scene" in joined
                has_audio = "ebur128" in joined or "silencedetect" in joined
                if has_scene and has_audio:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="", stderr=scene_out + NL + audio_out
                    )
                if has_audio:
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=audio_out)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr=scene_out)

            with mock.patch("subprocess.run", side_effect=fake_run):
                sig = why_viral.extract_ffmpeg_signals(video_path)

            self.assertGreaterEqual(len(recorded_calls), 2)
            self.assertEqual(sig["status"], "extracted")
            self.assertTrue(sig["is_vertical"])
            self.assertEqual(sig["cut_times"], [1.5, 6.0])
            self.assertEqual(sig["loudness_lufs"], -14.3)
            self.assertEqual(sig["silence_ratio"], 0.05)

            with open(video_path, "rb") as fh:
                self.assertEqual(fh.read(), original_bytes)


class TestComputeScorecardContract(unittest.TestCase):
    def _card_by_group_scores(self, group_scores):
        criteria = {}
        for ckey, _, _, gkey in why_viral.CRITERIA:
            if gkey in group_scores:
                criteria[ckey] = {"score": group_scores[gkey], "note": f"{ckey} note"}
        card = {"criteria": criteria}
        if "compliance" in group_scores:
            card["compliance"] = {"score": group_scores["compliance"], "note": "ok"}
        return card

    def test_rejects_unknown_criterion_key(self):
        with self.assertRaises(ValueError):
            why_viral.compute_scorecard({"criteria": {"made_up_metric": {"score": 4}}})

    def test_rejects_bool_non_numeric_and_out_of_range_scores(self):
        bad_scores = [True, False, 0, -1, 6, 5.5, 0.5, "4", float("nan"), float("inf")]
        for bad in bad_scores:
            with self.subTest(where="criteria", bad=bad):
                with self.assertRaises(ValueError):
                    why_viral.compute_scorecard({"criteria": {"hook": {"score": bad}}})
            with self.subTest(where="compliance", bad=bad):
                with self.assertRaises(ValueError):
                    why_viral.compute_scorecard({"criteria": {}, "compliance": {"score": bad}})

    def test_does_not_mutate_caller_input(self):
        card = self._card_by_group_scores({"hook": 4, "proof": 5, "compliance": 5})
        snapshot = copy.deepcopy(card)
        res = why_viral.compute_scorecard(card)
        self.assertEqual(card, snapshot)
        res["criteria"]["hook"]["score"] = 1
        res["compliance"]["score"] = 1
        self.assertEqual(card, snapshot)

    def test_exact_verdict_thresholds_and_group_points(self):
        # 15-pt groups: hook, audience, retention, clarity (3 pts per rating step)
        # 10-pt groups: proof, cta, production (2 pts per rating step)
        # 5-pt groups: platform, compliance (1 pt per rating step)
        cases = [
            (
                85,
                "Excellent",
                {
                    "hook": 5, "audience": 4, "retention": 4, "clarity": 4,
                    "proof": 5, "cta": 4, "production": 4,
                    "platform": 4, "compliance": 4,
                },
            ),
            (
                84,
                "Strong",
                {
                    "hook": 5, "audience": 4, "retention": 4, "clarity": 4,
                    "proof": 5, "cta": 4, "production": 4,
                    "platform": 4, "compliance": 3,
                },
            ),
            (
                70,
                "Strong",
                {
                    "hook": 4, "audience": 4, "retention": 3, "clarity": 3,
                    "proof": 4, "cta": 3, "production": 3,
                    "platform": 4, "compliance": 4,
                },
            ),
            (
                69,
                "Promising, needs improvement",
                {
                    "hook": 4, "audience": 4, "retention": 3, "clarity": 3,
                    "proof": 4, "cta": 3, "production": 3,
                    "platform": 4, "compliance": 3,
                },
            ),
            (
                55,
                "Promising, needs improvement",
                {
                    "hook": 3, "audience": 3, "retention": 3, "clarity": 2,
                    "proof": 3, "cta": 3, "production": 2,
                    "platform": 3, "compliance": 3,
                },
            ),
            (
                54,
                "Needs work",
                {
                    "hook": 3, "audience": 3, "retention": 3, "clarity": 2,
                    "proof": 3, "cta": 3, "production": 2,
                    "platform": 3, "compliance": 2,
                },
            ),
            (
                40,
                "Needs work",
                {
                    "hook": 2, "audience": 2, "retention": 2, "clarity": 2,
                    "proof": 2, "cta": 2, "production": 2,
                    "platform": 2, "compliance": 2,
                },
            ),
            (
                39,
                "Weak",
                {
                    "hook": 2, "audience": 2, "retention": 2, "clarity": 2,
                    "proof": 2, "cta": 2, "production": 2,
                    "platform": 2, "compliance": 1,
                },
            ),
        ]
        for expected_total, expected_verdict, gscores in cases:
            with self.subTest(total=expected_total):
                res = why_viral.compute_scorecard(self._card_by_group_scores(gscores))
                self.assertEqual(res["total"], expected_total)
                self.assertIsInstance(res["total"], int)
                self.assertEqual(res["verdict"], expected_verdict)
                self.assertEqual(len(res["groups"]), 9)
                for gkey, label, max_pts in why_viral.GROUPS:
                    g = res["groups"][gkey]
                    self.assertEqual(g["label"], label)
                    self.assertEqual(g["max"], max_pts)
                    self.assertAlmostEqual(g["rating"], float(gscores[gkey]), places=2)
                    self.assertAlmostEqual(
                        g["points"], gscores[gkey] / 5.0 * max_pts, places=2
                    )

    def test_partial_criteria_subset_scales_by_possible_and_empty_card(self):
        # hook (max 15) at 5 -> 15 pts; proof (max 10) at 3 -> 6 pts; total = round(21/25 * 100) = 84
        partial = self._card_by_group_scores({"hook": 5, "proof": 3})
        res = why_viral.compute_scorecard(partial)
        self.assertEqual(res["total"], 84)
        self.assertEqual(res["verdict"], "Strong")
        self.assertAlmostEqual(res["groups"]["hook"]["points"], 15.0, places=2)
        self.assertAlmostEqual(res["groups"]["proof"]["points"], 6.0, places=2)

        empty = why_viral.compute_scorecard({"criteria": {}})
        self.assertIsNone(empty["total"])
        self.assertEqual(empty["verdict"], "")


class TestGroundBreakdownContract(unittest.TestCase):
    def test_normalizes_share_trigger_and_reward_type(self):
        for trig in why_viral.SHARE_TRIGGERS:
            raw = _sample_breakdown()
            raw["share_trigger"] = trig
            cleaned, _ = why_viral.ground_breakdown(
                raw,
                source_text="$18,000 is what one missing clause cost me.",
                has_frames=False,
            )
            self.assertEqual(cleaned["share_trigger"], trig)

        for rtype in why_viral.REWARD_TYPES:
            raw = _sample_breakdown()
            raw["reward"]["type"] = rtype
            cleaned, _ = why_viral.ground_breakdown(
                raw,
                source_text="$18,000 is what one missing clause cost me.",
                has_frames=False,
            )
            self.assertEqual(cleaned["reward"]["type"], rtype)

        raw = _sample_breakdown()
        raw["share_trigger"] = "not_a_trigger"
        raw["reward"]["type"] = "not_a_reward"
        cleaned, _ = why_viral.ground_breakdown(
            raw,
            source_text="$18,000 is what one missing clause cost me.",
            has_frames=False,
        )
        self.assertEqual(cleaned["share_trigger"], "other")
        self.assertEqual(cleaned["reward"]["type"], "other")

    def test_ruling_9_frame_texts_only_count_when_has_frames_true(self):
        raw = {
            "concept": "Explains losing $18,000 from one missing clause.",
            "format": "talking head",
            "viral_driver": "The $18,000 number creates immediate stakes.",
            "share_trigger": "practical_save",
            "hook": {
                "visual": "Close-up of contract",
                "on_screen_text": "Lost $18,000 from one clause",
                "audio": "This contract mistake cost me.",
                "why": "Clear financial stakes.",
            },
            "beats": [{"t": 0.0, "what": "Reveals the $18,000 mistake."}],
            "retention": ["Holds back why $18,000 was lost"],
            "reward": {"type": "education", "what": "How to avoid losing $18,000."},
            "ending": "Direct call to review contracts.",
            "sound_off": "Readable on-screen text.",
            "borrow": "Lead with the cost of the mistake.",
        }
        source_text = "How I fixed my freelance contract before signing."
        frame_texts = ["Lost $18,000 from one clause"]

        cleaned_no_frames, problems_no_frames = why_viral.ground_breakdown(
            raw, source_text=source_text, frame_texts=frame_texts, has_frames=False
        )
        self.assertEqual(cleaned_no_frames["concept"], "")
        self.assertEqual(cleaned_no_frames["viral_driver"], "")
        self.assertEqual(cleaned_no_frames["hook"]["on_screen_text"], "")
        self.assertEqual(cleaned_no_frames["beats"], [])
        self.assertEqual(cleaned_no_frames["retention"], [])
        self.assertEqual(cleaned_no_frames["reward"]["what"], "")
        self.assertGreaterEqual(len(problems_no_frames), 5)

        cleaned_with_frames, problems_with_frames = why_viral.ground_breakdown(
            raw, source_text=source_text, frame_texts=frame_texts, has_frames=True
        )
        self.assertEqual(cleaned_with_frames["concept"], raw["concept"])
        self.assertEqual(cleaned_with_frames["viral_driver"], raw["viral_driver"])
        self.assertEqual(
            cleaned_with_frames["hook"]["on_screen_text"],
            raw["hook"]["on_screen_text"],
        )
        self.assertEqual(len(cleaned_with_frames["beats"]), 1)
        self.assertEqual(len(cleaned_with_frames["retention"]), 1)
        self.assertEqual(cleaned_with_frames["reward"]["what"], raw["reward"]["what"])
        self.assertEqual(problems_with_frames, [])

    def test_ungrounded_numbers_cleared_across_all_prose_and_lists(self):
        source = "Freelance contract checklist for creative agencies."
        raw = {
            "concept": "Saves agencies 47% on legal fees.",
            "format": "350k view talking head style",
            "viral_driver": "Claims $9,500 saved per client.",
            "share_trigger": "practical_save",
            "hook": {
                "visual": "Shows a $4,200 invoice on screen.",
                "on_screen_text": "NEVER SIGN WITHOUT THIS",
                "audio": "Lost 82% of retainers last year.",
                "why": "Uses a 99% stat for urgency.",
            },
            "beats": [
                {"t": 0.5, "what": "Grounded intro about freelance contracts."},
                {"t": 2.0, "what": "Claims 650% growth in one week."},
            ],
            "retention": [
                "Grounded curiosity loop about contract clauses",
                "Promises $12,000 bonus in thirty seconds",
            ],
            "reward": {"type": "education", "what": "Recovers $7,500 in unpaid invoices."},
            "ending": "Follow for 120 more templates.",
            "sound_off": "Captions highlight the 88% failure rate.",
            "borrow": "Put a 450% claim in the opener.",
        }

        cleaned, problems = why_viral.ground_breakdown(
            raw, source_text=source, has_frames=False
        )

        self.assertEqual(cleaned["concept"], "")
        self.assertEqual(cleaned["format"], "")
        self.assertEqual(cleaned["viral_driver"], "")
        self.assertEqual(cleaned["hook"]["visual"], "")
        self.assertEqual(cleaned["hook"]["on_screen_text"], "")
        self.assertEqual(cleaned["hook"]["audio"], "")
        self.assertEqual(cleaned["hook"]["why"], "")
        self.assertEqual(cleaned["reward"]["what"], "")
        self.assertEqual(cleaned["ending"], "")
        self.assertEqual(cleaned["sound_off"], "")
        self.assertEqual(cleaned["borrow"], "")
        self.assertEqual(
            cleaned["beats"],
            [{"t": 0.5, "what": "Grounded intro about freelance contracts."}],
        )
        self.assertEqual(
            cleaned["retention"], ["Grounded curiosity loop about contract clauses"]
        )
        self.assertIn("ungrounded on_screen_text", problems)
        self.assertGreaterEqual(len(problems), 13)

    def test_on_screen_text_kept_when_in_source_without_frames(self):
        raw = _sample_breakdown(on_screen_text="one missing clause cost me")
        cleaned, problems = why_viral.ground_breakdown(
            raw,
            source_text="$18,000 is what one missing clause cost me.",
            has_frames=False,
        )
        self.assertEqual(cleaned["hook"]["on_screen_text"], "one missing clause cost me")
        self.assertEqual(problems, [])

    def test_beats_validation_rounding_and_caps(self):
        source = "Simple lighting setup for creators."
        raw = {
            "concept": "Simple lighting setup.",
            "format": "tutorial",
            "viral_driver": "Before and after visual contrast.",
            "share_trigger": "practical_save",
            "hook": {
                "visual": "Dark room",
                "on_screen_text": "",
                "audio": "Fix your lighting.",
                "why": "Fast payoff.",
            },
            "beats": [
                {"t": True, "what": "bool true timestamp"},
                {"t": False, "what": "bool false timestamp"},
                {"t": -1.5, "what": "negative timestamp"},
                {"t": "2.0", "what": "string timestamp"},
                {"t": float("nan"), "what": "nan timestamp"},
                {"t": float("inf"), "what": "inf timestamp"},
                {"t": 0.04, "what": "Beat zero"},
                {"t": 1.26, "what": "Beat one"},
                {"t": 2.44, "what": "Beat two"},
                {"t": 3.55, "what": "Beat three"},
                {"t": 4.0, "what": "Beat four"},
                {"t": 5.0, "what": "Beat five"},
                {"t": 6.0, "what": "Beat six"},
                {"t": 7.0, "what": "Beat seven"},
                {"t": 8.0, "what": "Beat eight overflow"},
                {"t": 9.0, "what": "Beat nine overflow"},
            ],
            "retention": [
                f"Device {name}" for name in ("a", "b", "c", "d", "e", "f", "g")
            ],
            "reward": {"type": "education", "what": "Cleaner studio look."},
            "ending": "Save for next shoot.",
            "sound_off": "Visual demo works muted.",
            "borrow": "Show before and after immediately.",
        }

        cleaned, problems = why_viral.ground_breakdown(
            raw, source_text=source, has_frames=False
        )
        self.assertEqual(len(cleaned["beats"]), 8)
        self.assertEqual(cleaned["beats"][0], {"t": 0.0, "what": "Beat zero"})
        self.assertEqual(cleaned["beats"][1], {"t": 1.3, "what": "Beat one"})
        self.assertEqual(cleaned["beats"][2], {"t": 2.4, "what": "Beat two"})
        self.assertEqual(len(cleaned["retention"]), 5)
        self.assertGreaterEqual(len(problems), 6)

    def test_prose_trimmed_to_400_chars_and_non_strings_cleared(self):
        raw = _sample_breakdown()
        raw["concept"] = "a" * 520
        raw["ending"] = 12345
        raw["borrow"] = None
        cleaned, _ = why_viral.ground_breakdown(
            raw,
            source_text="$18,000 is what one missing clause cost me.",
            has_frames=False,
        )
        self.assertLessEqual(len(cleaned["concept"]), 400)
        self.assertEqual(cleaned["ending"], "")
        self.assertEqual(cleaned["borrow"], "")


class TestStorageAnalyzeEnrichAndCliContract(unittest.TestCase):
    def setUp(self):
        super().setUp()
        p_chat = mock.patch.object(llm, "chat", _REAL_LLM_CHAT)
        p_chat.start()
        self.addCleanup(p_chat.stop)
        p_frames = mock.patch.object(describe, "frames_for", return_value=([], ""))
        p_frames.start()
        self.addCleanup(p_frames.stop)

    def test_ensure_table_is_idempotent_and_preserves_existing_tables(self):
        with tempfile.TemporaryDirectory(prefix="wv_tbl_") as td:
            conn, _ = _fresh_db(td)
            self.addCleanup(conn.close)

            before_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            why_viral.ensure_table(conn)
            cols = [
                r[1]
                for r in conn.execute("PRAGMA table_info(viral_analyses)").fetchall()
            ]
            self.assertEqual(cols, ["item_id", "run_id", "analyzed_at", "payload"])

            conn.execute(
                "INSERT INTO viral_analyses(item_id, run_id, analyzed_at, payload) VALUES (?,?,?,?)",
                ("yt:keep", 1, 1_760_000_000, '{"schema":"why_viral/1"}'),
            )
            conn.commit()

            # Second call must not fail or drop data
            why_viral.ensure_table(conn)
            row = conn.execute(
                "SELECT item_id, payload FROM viral_analyses WHERE item_id='yt:keep'"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[0], "yt:keep")

            after_tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            self.assertTrue(before_tables.issubset(after_tables))

    def test_analyze_item_caches_and_logs_grounding_drops(self):
        with tempfile.TemporaryDirectory(prefix="wv_analyze_") as td:
            conn, _ = _fresh_db(td)
            self.addCleanup(conn.close)

            counter = os.path.join(td, "calls.txt")
            breakdown = _sample_breakdown(
                ending="Grew views by 940% in one afternoon.",  # ungrounded number
            )
            reply = _sample_llm_reply(
                breakdown=breakdown, scorecard=_sample_scorecard_input(4)
            )
            stub = _make_llm_stub(td, reply, counter_file=counter)
            item = _sample_item()

            env = {"LLM_COMMAND": stub}
            with mock.patch.dict(os.environ, env, clear=False):
                first = why_viral.analyze_item(
                    conn,
                    run_id=7,
                    item=item,
                    video_path=None,
                    niche_label="freelance contracts",
                )
                second = why_viral.analyze_item(
                    conn,
                    run_id=7,
                    item=item,
                    video_path=None,
                    niche_label="freelance contracts",
                )

            with open(counter, "r", encoding="utf-8") as fh:
                calls_after_cache = len(fh.read().splitlines())
            self.assertEqual(calls_after_cache, 1)

            self.assertEqual(first["schema"], "why_viral/1")
            self.assertIn("provenance", first)
            self.assertTrue(first["provenance"])
            self.assertIn("performance_proof", first)
            self.assertIn("hook_score", first)
            self.assertEqual(first["hook_score"]["formula_id"], 1)
            self.assertEqual(first["signals"]["status"], "not_extracted")
            self.assertEqual(first["breakdown"]["concept"], breakdown["concept"])
            # Ungrounded ending cleared and logged to grounding_log
            self.assertEqual(first["breakdown"]["ending"], "")
            self.assertEqual(first["scorecard"]["total"], 80)
            self.assertEqual(first["scorecard"]["verdict"], "Strong")
            self.assertEqual(second["breakdown"], first["breakdown"])
            self.assertEqual(second["scorecard"], first["scorecard"])

            cached = conn.execute(
                "SELECT payload FROM viral_analyses WHERE item_id=?", (item["id"],)
            ).fetchone()
            self.assertIsNotNone(cached)
            self.assertEqual(json.loads(cached[0])["schema"], "why_viral/1")

            grows = conn.execute(
                "SELECT * FROM grounding_log WHERE run_id=?", (7,)
            ).fetchall()
            self.assertGreaterEqual(len(grows), 1)
            self.assertTrue(
                any("ending" in str(tuple(r)) or "why_viral" in str(tuple(r)) for r in grows)
            )

            # force=True bypasses cache
            with mock.patch.dict(os.environ, env, clear=False):
                why_viral.analyze_item(
                    conn,
                    run_id=7,
                    item=item,
                    video_path=None,
                    niche_label="freelance contracts",
                    force=True,
                )
            with open(counter, "r", encoding="utf-8") as fh:
                calls_after_force = len(fh.read().splitlines())
            self.assertEqual(calls_after_force, 2)

    def test_analyze_item_survives_llm_failure(self):
        with tempfile.TemporaryDirectory(prefix="wv_fail_") as td:
            conn, _ = _fresh_db(td)
            self.addCleanup(conn.close)

            bad_stub = _make_llm_stub(td, "", exit_code=1, name="bad_llm.py")
            item = _sample_item(item_id="yt:failcase")
            with mock.patch.dict(os.environ, {"LLM_COMMAND": bad_stub}, clear=False):
                res = why_viral.analyze_item(
                    conn, run_id=8, item=item, niche_label="freelance"
                )

            self.assertEqual(res["schema"], "why_viral/1")
            self.assertEqual(res["hook_score"]["formula_id"], 1)
            self.assertEqual(res["signals"]["status"], "not_extracted")
            self.assertIn("breakdown", res)
            self.assertIn("scorecard", res)

    def test_enrich_references_result_preserves_schema_and_updates_cuts(self):
        with tempfile.TemporaryDirectory(prefix="wv_enrich_") as td:
            conn, _ = _fresh_db(td)
            self.addCleanup(conn.close)

            _seed_item(conn, _sample_item())
            stub = _make_llm_stub(td, _sample_llm_reply())
            refs = _sample_references_result()

            with mock.patch.dict(os.environ, {"LLM_COMMAND": stub}, clear=False):
                enriched = why_viral.enrich_references_result(
                    conn, run_id=9, result=refs
                )

            self.assertEqual(enriched["schema"], "references/1")
            self.assertEqual(len(enriched["references"]), 1)
            ref0 = enriched["references"][0]
            self.assertIn("why_viral", ref0)
            self.assertEqual(ref0["why_viral"]["schema"], "why_viral/1")
            self.assertEqual(ref0["cuts"]["status"], "not_extracted")

            # When signals["status"] == "extracted", cuts must be populated
            refs_with_cuts = _sample_references_result(item_id="yt:withcuts")
            extracted_payload = {
                "schema": "why_viral/1",
                "provenance": ["viral-scout", "reels-analyzer"],
                "performance_proof": {"views": 185_000, "outlier": 9.2},
                "hook_score": why_viral.score_hook_text(
                    "$18,000 is what one missing clause cost me."
                ),
                "signals": {
                    "status": "extracted",
                    "duration_seconds": 20.0,
                    "is_vertical": True,
                    "cut_times": [1.5, 4.2, 9.8],
                    "cut_count": 3,
                    "cuts_per_minute": 9.0,
                    "cuts_per_10s": 1.5,
                    "cuts_in_first_3s": 1,
                    "shot_lengths": [1.5, 2.7, 5.6, 10.2],
                    "avg_shot_seconds": 5.0,
                    "loudness_lufs": -14.3,
                    "silences": [],
                    "silence_ratio": 0.0,
                    "duration_fit": "optimal",
                },
                "breakdown": _sample_breakdown(),
                "scorecard": why_viral.compute_scorecard(_sample_scorecard_input(4)),
            }
            with mock.patch.object(
                why_viral, "analyze_item", return_value=extracted_payload
            ):
                enriched_cuts = why_viral.enrich_references_result(
                    conn, run_id=10, result=refs_with_cuts
                )

            self.assertEqual(enriched_cuts["schema"], "references/1")
            cuts = enriched_cuts["references"][0]["cuts"]
            self.assertEqual(cuts["status"], "extracted")
            self.assertEqual(cuts["cut_times"], [1.5, 4.2, 9.8])
            self.assertEqual(cuts["shot_lengths"], [1.5, 2.7, 5.6, 10.2])

    def test_cli_unknown_target_stored_item_and_references_file(self):
        with tempfile.TemporaryDirectory(prefix="wv_cli_") as td:
            conn, db_path = _fresh_db(td, "cli.sqlite")
            item = _sample_item(item_id="yt:cli_item_1")
            _seed_item(conn, item)
            conn.close()

            stub = _make_llm_stub(td, _sample_llm_reply())
            env = dict(os.environ)
            env["HOME"] = td
            env["OCR_DB"] = db_path
            env["LLM_COMMAND"] = stub
            env.pop("LLM_API_KEY", None)

            # 1. Unknown target -> exit 1
            proc_bad = subprocess.run(
                [sys.executable, "-m", "researcher", "why-viral", "yt:does_not_exist_999"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_bad.returncode, 1)
            self.assertNotIn("Traceback", proc_bad.stderr)

            # 2. Stored item_id -> exit 0, valid why_viral/1 JSON written to --out
            out_item = os.path.join(td, "item_out.json")
            proc_item = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "researcher",
                    "why-viral",
                    item["id"],
                    "--niche",
                    "freelance contracts",
                    "--out",
                    out_item,
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_item.returncode, 0, msg=proc_item.stderr)
            with open(out_item, "r", encoding="utf-8") as fh:
                item_data = json.load(fh)
            self.assertEqual(item_data["schema"], "why_viral/1")
            self.assertIn("hook_score", item_data)
            self.assertIn("breakdown", item_data)
            self.assertIn("scorecard", item_data)

            # 2b. Stored item_id without --out -> prints valid why_viral/1 JSON to stdout
            proc_stdout = subprocess.run(
                [sys.executable, "-m", "researcher", "why-viral", item["id"]],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_stdout.returncode, 0, msg=proc_stdout.stderr)
            stdout_data = json.loads(proc_stdout.stdout)
            self.assertEqual(stdout_data["schema"], "why_viral/1")

            # 3. references/1 JSON file -> exit 0, schema preserved, why_viral attached
            refs_in = os.path.join(td, "refs.json")
            refs_out = os.path.join(td, "refs_enriched.json")
            with open(refs_in, "w", encoding="utf-8") as fh:
                json.dump(_sample_references_result(item_id=item["id"]), fh)

            proc_refs = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "researcher",
                    "why-viral",
                    refs_in,
                    "--out",
                    refs_out,
                ],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc_refs.returncode, 0, msg=proc_refs.stderr)
            with open(refs_out, "r", encoding="utf-8") as fh:
                refs_data = json.load(fh)
            self.assertEqual(refs_data["schema"], "references/1")
            self.assertEqual(len(refs_data["references"]), 1)
            self.assertEqual(
                refs_data["references"][0]["why_viral"]["schema"], "why_viral/1"
            )


_OFFICIAL_HOOK_EXAMPLES = (
    (1, "Cost Confession", "$18,000 is what one missing clause cost me."),
    (2, "Negative Command", "Stop posting three times a day. Post twice and reply to every comment for an hour."),
    (3, "Nobody Tells You", "Nobody tells you that your first 30 reels are supposed to flop."),
    (4, "The Replacement", "This $12 tool replaced the editor I was paying $2,000 a month."),
    (5, "Time Collapse", "Proposals used to take me five hours. They take twenty minutes now."),
    (6, "The Receipt", "I posted one reel a day for 60 days. Here is what it did to my DMs."),
    (7, "Wrong Way, Right Way", "You are writing captions wrong, and it is not your fault. Instagram hides everything after line one."),
    (8, "Insider Leak", "I spent six years selling agency retainers. Here is what we never put in the proposal."),
    (9, "The Steal", "Steal this four-line follow-up. It took me two years and a lot of dead leads."),
    (10, "If This, Then Watch", "If your reels get views and no followers, the next 40 seconds fix it."),
    (11, "Numbered With A Favourite", "Five caption edits that double saves. Number four is the one nobody does."),
    (12, "The Objection", '"I don\'t want to be on camera." Fine. Here is the faceless version that still sells.'),
    (13, "Before And After, On Screen", "This was my profile in March. This is it now. I changed the name field, nothing else."),
    (14, "The Callout", "Photographers charging under $2,000: this is the pricing page you have been avoiding."),
    (15, "The Flop Record", "My first 47 reels averaged 300 views. Number 48 did 400,000. One thing was different."),
    (16, "The Verbatim Question", '"How do I post consistently without hating it?" I get this one every week.'),
    (17, "Head To Head", "Carousels versus reels. I ran both for 90 days and it was not close."),
    (18, "Cold Open Demo", "Watch what happens when I paste a competitor's caption into this."),
    (19, "The Deadline", "Your top nine grid crops change the second you post a reel. Fix the covers first."),
    (20, "Permission", "You do not need a niche. You need one person you can name."),
    (21, "Mid-Sentence Start", "...and that is when the client asked for the money back. Three days after approving it."),
    (22, "Contrarian Flip", "Nice guys finish first."),
    (23, "The Statistic", "33% of high school graduates never read another book."),
    (24, "The Reveal", "This is the new Sony point and shoot, and it fixes the one thing I hated."),
    (25, "Someone Else's Result", "There was one creator who grew a million subscribers in a single month."),
    (26, "The Superlative", "The fastest way to get confident is to build evidence you cannot argue with."),
)


class TestHookFormulasAndScoreBoundaries(unittest.TestCase):
    def _reset_hooks(self, path=None):
        orig_path = why_viral._VENDOR_HOOKS_PATH
        orig_compiled = why_viral._COMPILED_HOOKS
        if path is not None:
            why_viral._VENDOR_HOOKS_PATH = path
        why_viral._COMPILED_HOOKS = None

        def _restore():
            why_viral._VENDOR_HOOKS_PATH = orig_path
            why_viral._COMPILED_HOOKS = orig_compiled

        self.addCleanup(_restore)

    def test_all_26_hooks_json_official_examples_and_fallback_path(self):
        # 1. If vendor hooks.json is present on disk, load it directly and verify all 26 examples.
        if os.path.isfile(why_viral._VENDOR_HOOKS_PATH):
            with open(why_viral._VENDOR_HOOKS_PATH, encoding="utf-8") as fh:
                vendor_data = json.load(fh)
            hooks = vendor_data["hooks"]
            self.assertEqual(len(hooks), 26)
            self._reset_hooks(why_viral._VENDOR_HOOKS_PATH)
            for h in hooks:
                with self.subTest(source="vendor", id=h["id"], name=h["name"]):
                    res = why_viral.score_hook_text(h["example"])
                    self.assertIsNotNone(res["formula_id"])
                    self.assertEqual(res["formula_id"], h["id"])
                    self.assertEqual(res["formula_name"], h["name"])

        # 2. Force _FALLBACK_HOOKS / _FALLBACK_CLASSIFY_ORDER path via missing vendor path.
        self._reset_hooks("/nonexistent/hooks.json")
        compiled = why_viral._load_hook_formulas()
        self.assertEqual(len(compiled), 26)
        for fid, fname, example in _OFFICIAL_HOOK_EXAMPLES:
            with self.subTest(source="fallback", id=fid, name=fname):
                res = why_viral.score_hook_text(example)
                self.assertIsNotNone(res["formula_id"])
                self.assertEqual(res["formula_id"], fid)
                self.assertEqual(res["formula_name"], fname)

        # 3. Verify classify_order precedence across overlapping hooks.
        precedence_cases = [
            ("50% of deals cost me $500", 1),
            ("Stop worrying about views and never post late", 20),
            ("If you want growth, you don't need ads", 20),
            ("Nobody tells you my first 10 reels flopped", 3),
            ("I sold $500 templates for 30 days", 8),
            ("What is the biggest mistake creators make?", 7),
            ("This $12 tool replaced a $500 editor and used to take 3 hours", 5),
            ("Steal the fastest way to write hooks", 9),
            ("This is the new tool and ads are dead", 24),
            ("I spent 5 years testing reels versus carousels", 17),
            ('"If you hate camera work." Fine. Do this.', 12),
            ("Before and after changes on Monday", 13),
            ("...and that is when ads are dead", 21),
            ("Every creator knows number 4 works", 11),
        ]
        for text, expected_id in precedence_cases:
            with self.subTest(precedence=text):
                self.assertEqual(why_viral.score_hook_text(text)["formula_id"], expected_id)

    def test_load_hook_formulas_custom_json_classify_order_dedup_and_patches(self):
        with tempfile.TemporaryDirectory(prefix="wv_hooks_") as td:
            # Custom vendor JSON with duplicate classify_order, missing order entry, bad regex, malformed entry, and all 7 patched IDs
            custom = {
                "hooks": [
                    "not-a-dict",
                    {"id": 998},  # missing name & match
                    {"id": 1, "name": "Cost Confession", "match": r"\bcustom_cost_tok\b"},
                    {"id": 7, "name": "Wrong Way, Right Way", "match": r"^$NEVER_MATCHES$"},
                    {"id": 8, "name": "Insider Leak", "match": r"^$NEVER_MATCHES$"},
                    {"id": 11, "name": "Numbered With A Favourite", "match": r"^$NEVER_MATCHES$"},
                    {"id": 12, "name": "The Objection", "match": r"^$NEVER_MATCHES$"},
                    {"id": 14, "name": "The Callout", "match": r"^$NEVER_MATCHES$"},
                    {"id": 16, "name": "The Verbatim Question", "match": r"^$NEVER_MATCHES$"},
                    {"id": 19, "name": "The Deadline", "match": r"^$NEVER_MATCHES$"},
                    {"id": 99, "name": "Bad Regex", "match": r"[unclosed"},
                    {"id": 50, "name": "Trailing Extra", "match": r"\btrailing_token\b"},
                ],
                "classify_order": [12, 12, 999, 7, 8, 11, 14, 16, 19, 1],
            }
            p_custom = os.path.join(td, "custom.json")
            with open(p_custom, "w", encoding="utf-8") as fh:
                json.dump(custom, fh)

            self._reset_hooks(p_custom)
            loaded = why_viral._load_hook_formulas()
            ids = [fid for fid, _, _ in loaded]
            self.assertEqual(ids, [12, 7, 8, 11, 14, 16, 19, 1, 50])
            # Non-patched ID 1 keeps its custom vendor regex instead of being overwritten by fallback
            self.assertEqual(why_viral.score_hook_text("This custom_cost_tok works")["formula_id"], 1)
            # All 7 patched IDs still match their official examples via fallback_by_id
            ex_by_id = {fid: ex for fid, _, ex in _OFFICIAL_HOOK_EXAMPLES}
            for pid in (7, 8, 11, 12, 14, 16, 19):
                with self.subTest(patched_id=pid):
                    self.assertEqual(why_viral.score_hook_text(ex_by_id[pid])["formula_id"], pid)
            self.assertEqual(
                why_viral.score_hook_text("Check this trailing_token now")["formula_id"],
                50,
            )

            # Without classify_order -> uses hooks list order
            no_order = {
                "hooks": [
                    {"id": 50, "name": "First", "match": r"\balpha_tok\b"},
                    {"id": 51, "name": "Second", "match": r"\balpha_tok\b"},
                ]
            }
            p_no_order = os.path.join(td, "no_order.json")
            with open(p_no_order, "w", encoding="utf-8") as fh:
                json.dump(no_order, fh)
            self._reset_hooks(p_no_order)
            self.assertEqual([fid for fid, _, _ in why_viral._load_hook_formulas()], [50, 51])

            # Malformed JSON or empty hooks list -> falls back to all 26 _FALLBACK_HOOKS
            p_bad = os.path.join(td, "bad.json")
            with open(p_bad, "w", encoding="utf-8") as fh:
                fh.write("{not valid json")
            self._reset_hooks(p_bad)
            self.assertEqual(len(why_viral._load_hook_formulas()), 26)

            p_empty = os.path.join(td, "empty.json")
            with open(p_empty, "w", encoding="utf-8") as fh:
                json.dump({"hooks": []}, fh)
            self._reset_hooks(p_empty)
            self.assertEqual(len(why_viral._load_hook_formulas()), 26)

    def test_score_hook_text_exact_word_and_char_boundaries(self):
        # Word count boundaries: 0, 1, 4, 5, 12, 13, 22
        r0 = why_viral.score_hook_text("---")
        self.assertEqual(r0["word_count"], 0)
        self.assertEqual(r0["spoken_seconds"], 0.0)
        self.assertEqual(r0["checks"]["length"], 0.0)

        r1 = why_viral.score_hook_text("alpha")
        self.assertEqual(r1["word_count"], 1)
        self.assertEqual(r1["checks"]["length"], 20.0)

        r4 = why_viral.score_hook_text("alpha beta gamma delta")
        self.assertEqual(r4["word_count"], 4)
        self.assertEqual(r4["checks"]["length"], 80.0)

        r5 = why_viral.score_hook_text("alpha beta gamma delta epsilon")
        self.assertEqual(r5["word_count"], 5)
        self.assertEqual(r5["checks"]["length"], 100.0)

        r12 = why_viral.score_hook_text("a b c d e f g h i j k l")
        self.assertEqual(r12["word_count"], 12)
        self.assertEqual(r12["checks"]["length"], 100.0)

        r13 = why_viral.score_hook_text("a b c d e f g h i j k l m")
        self.assertEqual(r13["word_count"], 13)
        self.assertEqual(r13["checks"]["length"], 89.0)

        r22 = why_viral.score_hook_text(" ".join(["a"] * 22))
        self.assertEqual(r22["word_count"], 22)
        self.assertEqual(r22["checks"]["length"], 0.0)

        # Character length exact boundary: 60 (no penalty) vs 61 (-12.0 penalty)
        s60 = "abcdefghij " * 5 + "abcde"
        s61 = "abcdefghij " * 5 + "abcdef"
        self.assertEqual(len(s60), 60)
        self.assertEqual(len(s61), 61)
        self.assertEqual(why_viral.score_hook_text(s60)["checks"]["length"], 100.0)
        self.assertEqual(why_viral.score_hook_text(s61)["checks"]["length"], 88.0)

        # Tokenization & emoji regressions
        dec = why_viral.score_hook_text("$1.2M in 2.5x")
        self.assertEqual(dec["word_count"], 3)
        self.assertEqual(dec["spoken_seconds"], round(3 / 2.75, 1))

        star = why_viral.score_hook_text("Use this simple trick ⭐")
        self.assertIn("Contains emoji in hook.", star["dealbreakers"])

        flag = why_viral.score_hook_text("Use this simple trick 🇺🇸")
        self.assertIn("Contains emoji in hook.", flag["dealbreakers"])

    def test_score_hook_text_exact_subscores_and_weighted_sum(self):
        # Specificity branches: 20, 45 (proper only), 45 (marker only), 65 (num/spoken/money), 100 (both)
        self.assertEqual(
            why_viral.score_hook_text("simple habit changes everything fast")["checks"]["specificity"],
            20.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("simple habit from Paris works")["checks"]["specificity"],
            45.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("simple habit using ffmpeg works")["checks"]["specificity"],
            45.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("simple 42 habit changes everything")["checks"]["specificity"],
            65.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("twenty simple habits change everything")["checks"]["specificity"],
            65.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("simple salary habit changes everything")["checks"]["specificity"],
            65.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("twenty habits from Paris work")["checks"]["specificity"],
            100.0,
        )

        # Stakes branches: 20 (0 hits), 70 (1 hit), 90 (2+ hits)
        self.assertEqual(
            why_viral.score_hook_text("simple habit changes everything fast")["checks"]["stakes"],
            20.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("never skip this simple habit")["checks"]["stakes"],
            70.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("never make this common mistake")["checks"]["stakes"],
            90.0,
        )

        # Front load branches: 35 (1-word weak, 2-word weak), 90 (normal), 100 (imperative)
        self.assertEqual(
            why_viral.score_hook_text("hello simple habit changes everything")["checks"]["front_load"],
            35.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("have you seen this simple habit")["checks"]["front_load"],
            35.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("in this")["checks"]["front_load"],
            35.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("simple habit changes everything fast")["checks"]["front_load"],
            90.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("steal this simple habit fast")["checks"]["front_load"],
            100.0,
        )

        # Viewer target branches: 25, 55 (1st+num only, 1st+1 stake only), 90 (2nd, audience)
        self.assertEqual(
            why_viral.score_hook_text("i enjoy simple habits fast")["checks"]["viewer_target"],
            25.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("42 mistakes ruined everything fast")["checks"]["viewer_target"],
            25.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("i tested 42 simple habits")["checks"]["viewer_target"],
            55.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("i made a mistake fast")["checks"]["viewer_target"],
            55.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("your simple habit works fast")["checks"]["viewer_target"],
            90.0,
        )
        self.assertEqual(
            why_viral.score_hook_text("creators love simple habits fast")["checks"]["viewer_target"],
            90.0,
        )

        # Exact weighted sum verification + -20 per dealbreaker + clamping
        # L=100, Sp=100, St=20, F=90, V=55 -> 20 + 25 + 5 + 18 + 5.5 = 73.5
        base = why_viral.score_hook_text("i tested 42 habits from Paris")
        self.assertEqual(
            base["checks"],
            {
                "length": 100.0,
                "specificity": 100.0,
                "stakes": 20.0,
                "front_load": 90.0,
                "viewer_target": 55.0,
            },
        )
        self.assertEqual(base["score"], 73.5)

        one_db = why_viral.score_hook_text("i tested 42 habits from Paris ⭐")
        self.assertEqual(len(one_db["dealbreakers"]), 1)
        self.assertEqual(one_db["score"], 53.5)

        two_db = why_viral.score_hook_text("i tested 42 habits from Paris #tips ⭐")
        self.assertEqual(len(two_db["dealbreakers"]), 2)
        self.assertEqual(two_db["score"], 33.5)


class TestFfmpegBoundariesAndFrames(unittest.TestCase):
    def test_parse_fps_and_stream_rotation_edge_cases(self):
        self.assertAlmostEqual(why_viral._parse_fps("30000/1001"), 29.97, places=2)
        self.assertEqual(why_viral._parse_fps("0/0"), 0.0)
        self.assertEqual(why_viral._parse_fps("30/0"), 0.0)
        self.assertEqual(why_viral._parse_fps("30/-1"), 0.0)
        self.assertEqual(why_viral._parse_fps("nan/1"), 0.0)
        self.assertEqual(why_viral._parse_fps("1/inf"), 0.0)
        self.assertEqual(why_viral._parse_fps("abc/def"), 0.0)
        self.assertEqual(why_viral._parse_fps("24"), 24.0)
        self.assertEqual(why_viral._parse_fps("0.5"), 0.5)
        self.assertEqual(why_viral._parse_fps("0"), 0.0)
        self.assertEqual(why_viral._parse_fps("-24"), 0.0)
        self.assertEqual(why_viral._parse_fps("inf"), 0.0)
        self.assertEqual(why_viral._parse_fps("bad"), 0.0)
        self.assertEqual(why_viral._parse_fps(""), 0.0)
        self.assertEqual(why_viral._parse_fps(None), 0.0)
        self.assertEqual(why_viral._parse_fps(30), 0.0)

        self.assertEqual(why_viral._stream_rotation(None), 0)
        self.assertEqual(
            why_viral._stream_rotation({"side_data_list": ["not-a-dict", {"rotation": "-90"}]}), -90
        )
        self.assertEqual(
            why_viral._stream_rotation({"side_data_list": [{"rotation": "bad"}, {"rotation": 270}]}),
            270,
        )
        self.assertEqual(
            why_viral._stream_rotation({"side_data_list": [{"rotation": True}, {"rotation": float("nan")}]}),
            0,
        )
        self.assertEqual(why_viral._stream_rotation({"tags": {"rotate": True}}), 0)
        self.assertEqual(why_viral._stream_rotation({"tags": {"rotate": "bad"}}), 0)
        self.assertEqual(why_viral._stream_rotation({"tags": {"rotate": "180"}}), 180)

    def test_parse_ffmpeg_signals_exact_boundaries_rotation_silences_and_fps(self):
        # Duration fit exact boundaries: 14.99, 15.0, 60.0, 60.01
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=14.99))["duration_fit"], "short"
        )
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=15.0))["duration_fit"], "optimal"
        )
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=60.0))["duration_fit"], "optimal"
        )
        self.assertEqual(
            why_viral.parse_ffmpeg_signals(_probe_json(duration=60.01))["duration_fit"], "long"
        )

        # cuts_in_first_3s: 2.99 and 3.00 counted, 3.01 NOT counted; exact cuts_per_10s & shot_lengths
        scene = NL.join(
            [
                "pts_time:2.99",
                "pts_time:3.00",
                "pts_time:3.01",
            ]
        )
        sig_cuts = why_viral.parse_ffmpeg_signals(_probe_json(duration=20.0), scene_stderr=scene)
        self.assertEqual(sig_cuts["cut_times"], [2.99, 3.0, 3.01])
        self.assertEqual(sig_cuts["cut_count"], 3)
        self.assertEqual(sig_cuts["cuts_in_first_3s"], 2)
        self.assertEqual(sig_cuts["cuts_per_10s"], 1.5)
        self.assertEqual(sig_cuts["cuts_per_minute"], 9.0)
        self.assertEqual(sig_cuts["shot_lengths"], [2.99, 0.01, 0.01, 16.99])
        self.assertEqual(sig_cuts["avg_shot_seconds"], 5.0)

        # Unpaired trailing silence_start closes at raw_dur; paired silence does not duplicate
        trailing_silence = "[silencedetect @ 0x1] silence_start: 8.5"
        sig_sil = why_viral.parse_ffmpeg_signals(
            _probe_json(duration=10.0, has_audio=True), audio_stderr=trailing_silence
        )
        self.assertEqual(sig_sil["silences"], [{"start": 8.5, "end": 10.0, "duration": 1.5}])
        self.assertEqual(sig_sil["silence_ratio"], 0.15)

        paired_silence = NL.join(
            [
                "[silencedetect @ 0x1] silence_start: 1.0",
                "[silencedetect @ 0x1] silence_end: 2.333 | silence_duration: 1.333",
            ]
        )
        sig_pair = why_viral.parse_ffmpeg_signals(
            _probe_json(duration=10.0, has_audio=True),
            scene_stderr="pts_time:0.5\n",
            audio_stderr=paired_silence,
        )
        self.assertEqual(sig_pair["cut_times"], [0.5])
        self.assertEqual(sig_pair["shot_lengths"], [0.5, 9.5])
        self.assertEqual(sig_pair["silences"], [{"start": 1.0, "end": 2.33, "duration": 1.33}])
        self.assertEqual(sig_pair["silence_ratio"], 0.133)

        # Format duration wins over video stream duration; format duration "0" falls back to stream duration
        p_fmt_wins = _probe_json(duration=15.0)
        p_fmt_wins["streams"][0]["duration"] = "30.0"
        self.assertEqual(why_viral.parse_ffmpeg_signals(p_fmt_wins)["duration_seconds"], 15.0)
        p_fmt_zero = _probe_json(duration=0.0)
        p_fmt_zero["streams"][0]["duration"] = "18.0"
        self.assertEqual(why_viral.parse_ffmpeg_signals(p_fmt_zero)["duration_seconds"], 18.0)

        # Rotation 90, -90, 270 swap 1920x1080 -> 1080x1920 (is_vertical=True); 180 and 0 do NOT swap
        for rot in (90, -90, 270):
            s = why_viral.parse_ffmpeg_signals(
                _probe_json(1920, 1080, 20.0, side_data=[{"rotation": rot}])
            )
            with self.subTest(rotation=rot):
                self.assertEqual((s["width"], s["height"]), (1080, 1920))
                self.assertTrue(s["is_vertical"])

        for rot in (0, 180):
            s = why_viral.parse_ffmpeg_signals(
                _probe_json(1920, 1080, 20.0, side_data=[{"rotation": rot}])
            )
            with self.subTest(rotation=rot):
                self.assertEqual((s["width"], s["height"]), (1920, 1080))
                self.assertFalse(s["is_vertical"])

        # r_frame_rate fallback when avg_frame_rate is 0/0, plus stream duration fallback
        probe_fps = {
            "streams": [
                {
                    "codec_type": "video",
                    "width": 1080,
                    "height": 1920,
                    "duration": "25.0",
                    "avg_frame_rate": "0/0",
                    "r_frame_rate": "30000/1001",
                }
            ],
            "format": {"duration": "N/A"},
        }
        sig_fps = why_viral.parse_ffmpeg_signals(probe_fps)
        self.assertEqual(sig_fps["duration_seconds"], 25.0)
        self.assertEqual(sig_fps["fps"], 29.97)
        self.assertTrue(sig_fps["has_video"])
        self.assertFalse(sig_fps["has_audio"])

        # Empty / non-dict probe -> zero duration defaults
        sig_empty = why_viral.parse_ffmpeg_signals(None)
        self.assertEqual(sig_empty["duration_seconds"], 0.0)
        self.assertEqual(sig_empty["shot_lengths"], [])
        self.assertEqual(sig_empty["avg_shot_seconds"], 0.0)
        self.assertEqual(sig_empty["cuts_per_10s"], 0.0)
        self.assertEqual(sig_empty["silence_ratio"], 0.0)
        self.assertFalse(sig_empty["has_video"])
        self.assertFalse(sig_empty["has_audio"])
        self.assertFalse(sig_empty["is_vertical"])

        # Audio-only stream
        sig_ao = why_viral.parse_ffmpeg_signals(
            {"streams": [{"codec_type": "audio"}], "format": {"duration": "12.0"}}
        )
        self.assertFalse(sig_ao["has_video"])
        self.assertTrue(sig_ao["has_audio"])
        self.assertEqual((sig_ao["width"], sig_ao["height"]), (0, 0))

    def test_extract_ffmpeg_signals_error_and_stream_branches(self):
        with self.assertRaises(FileNotFoundError):
            why_viral.extract_ffmpeg_signals("")

        with tempfile.TemporaryDirectory(prefix="wv_ff_err_") as td:
            vp = os.path.join(td, "sample.mp4")
            with open(vp, "wb") as fh:
                fh.write(b"fake")

            # ffprobe non-zero exit -> raises RuntimeError
            with mock.patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["ffprobe"], 1, stdout="", stderr="moov atom not found"),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    why_viral.extract_ffmpeg_signals(vp)
                self.assertIn("moov atom not found", str(ctx.exception))

            # Video without audio -> calls ffprobe + scene ffmpeg only (2 calls)
            calls = []

            def fake_no_audio(cmd, *a, **kw):
                calls.append(cmd)
                if os.path.basename(cmd[0]) == "ffprobe":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps(_probe_json(has_audio=False, duration=15.0)), stderr=""
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="pts_time:2.0\n")

            with mock.patch("subprocess.run", side_effect=fake_no_audio):
                sig = why_viral.extract_ffmpeg_signals(vp)
            self.assertEqual(len(calls), 2)
            self.assertFalse(sig["has_audio"])
            self.assertEqual(sig["cut_times"], [2.0])

            # Audio-only -> calls ffprobe + audio ffmpeg only (2 calls)
            calls.clear()

            def fake_audio_only(cmd, *a, **kw):
                calls.append(cmd)
                if os.path.basename(cmd[0]) == "ffprobe":
                    p = {"streams": [{"codec_type": "audio"}], "format": {"duration": "10.0"}}
                    return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(p), stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="  I: -15.2 LUFS\n")

            with mock.patch("subprocess.run", side_effect=fake_audio_only):
                sig_a = why_viral.extract_ffmpeg_signals(vp)
            self.assertEqual(len(calls), 2)
            self.assertFalse(sig_a["has_video"])
            self.assertEqual(sig_a["loudness_lufs"], -15.2)

    def test_extract_video_frames_sampling_caps_and_error_handling(self):
        # Missing file or duration <= 0 -> returns [] without invoking subprocess
        with mock.patch("subprocess.run") as m_run:
            self.assertEqual(why_viral._extract_video_frames("/no/such/file.mp4", 10.0), [])
            m_run.assert_not_called()

        with tempfile.TemporaryDirectory(prefix="wv_frames_") as td:
            vp = os.path.join(td, "clip.mp4")
            with open(vp, "wb") as fh:
                fh.write(b"fake")

            with mock.patch("subprocess.run") as m_run:
                self.assertEqual(why_viral._extract_video_frames(vp, 0.0), [])
                self.assertEqual(why_viral._extract_video_frames(vp, -5.0), [])
                m_run.assert_not_called()

            # Very short clip (0.04s) -> single 0.0s sample
            seen_ts = []

            def fake_ok(cmd, *a, **kw):
                self.assertIs(kw.get("shell"), False)
                idx = cmd.index("-ss")
                seen_ts.append(float(cmd[idx + 1]))
                return subprocess.CompletedProcess(cmd, 0, stdout=b"\xff\xd8" + b"x" * 600, stderr=b"")

            with mock.patch("subprocess.run", side_effect=fake_ok):
                frames = why_viral._extract_video_frames(vp, 0.04)
            self.assertEqual(seen_ts, [0.0])
            self.assertEqual([t for t, _ in frames], [0.0])

            # 3.0s exact boundary -> dense 0.5s hook window (0.0..2.5), NO body keyframes
            seen_ts.clear()
            with mock.patch("subprocess.run", side_effect=fake_ok):
                frames = why_viral._extract_video_frames(vp, 3.0)
            self.assertEqual(seen_ts, [0.0, 0.5, 1.0, 1.5, 2.0, 2.5])
            self.assertEqual(len(frames), 6)

            # 3.5s -> includes body keyframes at 3.0 and 3.3 (duration - 0.2)
            seen_ts.clear()
            with mock.patch("subprocess.run", side_effect=fake_ok):
                why_viral._extract_video_frames(vp, 3.5)
            self.assertEqual(seen_ts, [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.3])

            # 10.0s with no cuts -> exact hook (6) + 3 evenly spaced body keyframes (3.0, 6.4, 9.8)
            seen_ts.clear()
            with mock.patch("subprocess.run", side_effect=fake_ok):
                why_viral._extract_video_frames(vp, 10.0)
            self.assertEqual(seen_ts, [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 6.4, 9.8])

            # 10.0s with cut_times including near-end cut -> clamped to duration - 0.05 and capped at 12
            seen_ts.clear()
            with mock.patch("subprocess.run", side_effect=fake_ok):
                why_viral._extract_video_frames(vp, 10.0, cut_times=[1.0, 4.5, 7.5, 8.5, 9.98])
            self.assertEqual(len(seen_ts), 12)
            self.assertEqual(seen_ts, sorted(set(seen_ts)))
            self.assertIn(4.7, seen_ts)
            self.assertIn(7.7, seen_ts)
            self.assertIn(8.7, seen_ts)

            seen_ts.clear()
            with mock.patch("subprocess.run", side_effect=fake_ok):
                why_viral._extract_video_frames(vp, 3.0, cut_times=[2.95])
            self.assertIn(2.95, seen_ts)  # clamped to duration - 0.05

            # 60.0s clip with many cuts -> strictly capped at 12 frames
            seen_ts.clear()
            with mock.patch("subprocess.run", side_effect=fake_ok):
                frames = why_viral._extract_video_frames(
                    vp, 60.0, cut_times=[3.5, 5.0, 7.0, 9.0, 11.0, 13.0, 15.0, 20.0]
                )
            self.assertEqual(len(seen_ts), 12)
            self.assertEqual(seen_ts, sorted(set(seen_ts)))

            # Filters out small buffers (<= 500 bytes), non-zero exit, TimeoutExpired, OSError
            outcomes = [
                subprocess.CompletedProcess([], 0, stdout=b"x" * 500, stderr=b""),  # too small
                subprocess.CompletedProcess([], 0, stdout=b"x" * 501, stderr=b""),  # exact boundary -> kept
                subprocess.CompletedProcess([], 1, stdout=b"x" * 600, stderr=b""),  # error rc
                subprocess.TimeoutExpired(["ffmpeg"], 20),
                OSError("ffmpeg missing"),
                subprocess.CompletedProcess([], 0, stdout=b"y" * 700, stderr=b""),  # kept
            ]
            it = iter(outcomes)

            def fake_mixed(cmd, *a, **kw):
                nxt = next(it)
                if isinstance(nxt, BaseException):
                    raise nxt
                return nxt

            with mock.patch("subprocess.run", side_effect=fake_mixed):
                mixed_frames = why_viral._extract_video_frames(vp, 2.8)
            self.assertEqual(len(mixed_frames), 2)
            self.assertEqual(mixed_frames[0][0], 0.5)
            self.assertEqual(len(mixed_frames[0][1]), 501)
            self.assertEqual(mixed_frames[1][0], 2.5)


class TestGroundingAndScorecardBoundaries(unittest.TestCase):
    def test_ground_breakdown_small_currency_pre_truncation_single_char_and_beat_sorting(self):
        # Small currency hallucinations stripped when absent from source_text
        source = "Quick creator editing tip without any money claims."
        for curr in ("$5", "$15", "€9", "£12"):
            raw = _sample_breakdown(
                concept=f"Only costs {curr} per month.",
                ending="Try this tip in 2 seconds on step 1.",
                on_screen_text="",
            )
            raw["viral_driver"] = "Clean editing."
            raw["hook"]["audio"] = "Quick tip."
            raw["beats"] = [{"t": 0.0, "what": f"Mentions {curr} fee."}]
            raw["retention"] = [f"Saves {curr} fast"]
            raw["sound_off"] = "Captions are clear."
            raw["borrow"] = "Keep step 1 tight."

            cleaned, problems = why_viral.ground_breakdown(raw, source_text=source, has_frames=False)
            with self.subTest(currency=curr):
                self.assertEqual(cleaned["concept"], "")
                self.assertEqual(cleaned["beats"], [])
                self.assertEqual(cleaned["retention"], [])
                self.assertTrue(any("concept" in p for p in problems))
                # Small non-currency prose numbers ("2 seconds", "step 1") are still allowed!
                self.assertEqual(cleaned["ending"], "Try this tip in 2 seconds on step 1.")
                self.assertEqual(cleaned["borrow"], "Keep step 1 tight.")

        # Small currency KEPT when present in source_text
        raw_ok = _sample_breakdown(concept="Only costs $15 per month.", on_screen_text="")
        raw_ok["viral_driver"] = "Simple pricing."
        raw_ok["hook"]["audio"] = "Only $15."
        raw_ok["beats"] = [{"t": 0.0, "what": "States $15 price."}]
        raw_ok["retention"] = ["Shows $15 comparison"]
        raw_ok["sound_off"] = "Shows $15 clearly."
        raw_ok["borrow"] = "Lead with $15."
        cleaned_ok, problems_ok = why_viral.ground_breakdown(
            raw_ok, source_text="My tool only costs $15 a month.", has_frames=False
        )
        self.assertEqual(cleaned_ok["concept"], "Only costs $15 per month.")
        self.assertEqual(len(cleaned_ok["beats"]), 1)
        self.assertEqual(len(cleaned_ok["retention"]), 1)
        self.assertEqual(problems_ok, [])

        # Pre-truncation number at char ~402 stripped rather than silently sliced
        long_hallucination = ("x " * 200) + "9999"
        raw_trunc = {
            "concept": long_hallucination,
            "beats": [{"t": 0.5, "what": long_hallucination}],
            "retention": [long_hallucination],
        }
        cleaned_trunc, problems_trunc = why_viral.ground_breakdown(
            raw_trunc, source_text="Clean tutorial with no numbers.", has_frames=False
        )
        self.assertEqual(cleaned_trunc["concept"], "")
        self.assertEqual(cleaned_trunc["beats"], [])
        self.assertEqual(cleaned_trunc["retention"], [])
        self.assertIn("ungrounded number in concept", problems_trunc)
        self.assertIn("ungrounded number in beats[0].what", problems_trunc)
        self.assertIn("ungrounded number in retention[0]", problems_trunc)

        # Single-char on_screen_text rejected when has_frames=False even if present in source_text
        raw_single = {"hook": {"on_screen_text": "a"}}
        cleaned_single, problems_single = why_viral.ground_breakdown(
            raw_single, source_text="a simple creator video", has_frames=False
        )
        self.assertEqual(cleaned_single["hook"]["on_screen_text"], "")
        self.assertIn("ungrounded on_screen_text", problems_single)

        # has_frames=True with frame_texts: 2-char match, stripped match, source-only match, empty frame_texts, and non-str entry
        raw_ft_bad = {"hook": {"on_screen_text": "Win $5000 today"}}
        cleaned_ft_bad, problems_ft_bad = why_viral.ground_breakdown(
            raw_ft_bad,
            source_text="Simple creator video",
            frame_texts=[123, "Big Reveal"],
            has_frames=True,
        )
        self.assertEqual(cleaned_ft_bad["hook"]["on_screen_text"], "")
        self.assertIn("ungrounded on_screen_text", problems_ft_bad)

        # 2-char on_screen_text in frame_texts & stripped punctuation match & source-only match
        c_2ch, p_2ch = why_viral.ground_breakdown(
            {"hook": {"on_screen_text": "ok"}}, source_text="none", frame_texts=["ok"], has_frames=True
        )
        self.assertEqual(c_2ch["hook"]["on_screen_text"], "ok")
        self.assertEqual(p_2ch, [])

        c_strp, _ = why_viral.ground_breakdown(
            {"hook": {"on_screen_text": "Big Reveal!"}},
            source_text="none",
            frame_texts=["big reveal"],
            has_frames=True,
        )
        self.assertEqual(c_strp["hook"]["on_screen_text"], "Big Reveal!")

        c_src_only, _ = why_viral.ground_breakdown(
            {"hook": {"on_screen_text": "In source only"}},
            source_text="In source only",
            frame_texts=["Other frame"],
            has_frames=True,
        )
        self.assertEqual(c_src_only["hook"]["on_screen_text"], "In source only")

        c_empty_ft, _ = why_viral.ground_breakdown(
            {"hook": {"on_screen_text": "Seen in video 99"}},
            source_text="Plain caption",
            frame_texts=[],
            has_frames=True,
        )
        self.assertEqual(c_empty_ft["hook"]["on_screen_text"], "Seen in video 99")

        # Beat what trimmed to exact 400 chars
        c_trim, _ = why_viral.ground_breakdown(
            {"beats": [{"t": 0.0, "what": "b" * 450}]}, source_text="Plain", has_frames=False
        )
        self.assertEqual(len(c_trim["beats"][0]["what"]), 400)

        # Out-of-order beats sorted chronologically, -0.0 normalized to +0.0, bad entries rejected
        raw_beats = {
            "beats": [
                "not a dict",
                {"t": -0.5, "what": "negative"},
                {"t": float("nan"), "what": "nan"},
                {"t": float("inf"), "what": "inf"},
                {"t": True, "what": "bool"},
                {"t": 2.0, "what": "   "},
                {"t": 5.0, "what": "Third beat"},
                {"t": 1.2, "what": "Second beat"},
                {"t": -0.0, "what": "First beat"},
            ],
            "retention": [123, "   ", "Hook loop", "Cut", "Reveal", "Twist", "Payoff", "Extra"],
        }
        cleaned_b, problems_b = why_viral.ground_breakdown(
            raw_beats, source_text="Simple video.", has_frames=False
        )
        self.assertEqual(
            cleaned_b["beats"],
            [
                {"t": 0.0, "what": "First beat"},
                {"t": 1.2, "what": "Second beat"},
                {"t": 5.0, "what": "Third beat"},
            ],
        )
        self.assertEqual(math.copysign(1.0, cleaned_b["beats"][0]["t"]), 1.0)
        self.assertEqual(len(cleaned_b["retention"]), 5)
        self.assertEqual(len(problems_b), 6)

    def test_compute_scorecard_and_sanitize_scorecard_boundaries(self):
        # Non-dict card and non-dict criteria raise ValueError
        with self.assertRaises(ValueError):
            why_viral.compute_scorecard(None)
        with self.assertRaises(ValueError):
            why_viral.compute_scorecard({"criteria": []})

        # Exact boundary scores 1 and 5 valid, scalar shorthand valid, "why" preserved & truncated to 300
        long_why = "w" * 350
        card_ok = why_viral.compute_scorecard(
            {
                "criteria": {
                    "hook": {"score": 5, "why": long_why},
                    "first_frame": 1,
                },
                "compliance": {"score": 5, "why": long_why},
            }
        )
        self.assertEqual(card_ok["criteria"]["hook"]["score"], 5.0)
        self.assertEqual(len(card_ok["criteria"]["hook"]["why"]), 300)
        self.assertEqual(card_ok["criteria"]["first_frame"], {"score": 1.0, "why": ""})
        self.assertEqual(card_ok["compliance"]["score"], 5.0)
        self.assertEqual(len(card_ok["compliance"]["why"]), 300)
        self.assertEqual(card_ok["total"], 70)
        self.assertEqual(card_ok["verdict"], "Strong")

        # 1-decimal group score precision check (hook=4.3, first_frame=3 -> 7.3/10*15 = 10.95 -> round(..., 1) == 10.9)
        card_dec = why_viral.compute_scorecard({"criteria": {"hook": 4.3, "first_frame": 3}})
        self.assertEqual(card_dec["groups"]["hook"]["points"], 10.9)

        # _sanitize_scorecard: non-dict, empty, and all-invalid return None
        self.assertIsNone(why_viral._sanitize_scorecard(None))
        self.assertIsNone(why_viral._sanitize_scorecard("bad"))
        self.assertIsNone(why_viral._sanitize_scorecard({"criteria": {}}))
        self.assertIsNone(
            why_viral._sanitize_scorecard({"criteria": {"bogus": 4, "hook": True, "clarity": float("nan")}})
        )

        # _sanitize_scorecard: gracefully clamps out-of-range LLM scores & drops invalid entries
        messy = {
            "summary": "  " + "s" * 320 + "  ",
            "fix_first": "  Tighten opening frame  ",
            "criteria": {
                "bogus_key": {"score": 5, "why": "drop"},
                "hook": {"score": 9, "why": "clamped to 5"},
                "first_frame": {"score": 0, "why": "clamped to 1"},
                "clarity": {"score": -3, "why": "clamped to 1"},
                "audio": {"score": True, "why": "drop bool"},
                "visual": {"score": float("nan"), "why": "drop nan"},
                "pacing": 3,
            },
            "compliance": {"score": 6, "why": "clamped to 5"},
        }
        san = why_viral._sanitize_scorecard(messy)
        self.assertIsNotNone(san)
        self.assertEqual(len(san["summary"]), 300)
        self.assertEqual(san["fix_first"], "Tighten opening frame")
        self.assertNotIn("bogus_key", san["criteria"])
        self.assertNotIn("audio", san["criteria"])
        self.assertNotIn("visual", san["criteria"])
        self.assertEqual(san["criteria"]["hook"]["score"], 5.0)
        self.assertEqual(san["criteria"]["hook"]["why"], "clamped to 5")
        self.assertEqual(san["criteria"]["first_frame"]["score"], 1.0)
        self.assertEqual(san["criteria"]["clarity"]["score"], 1.0)
        self.assertEqual(san["criteria"]["pacing"]["score"], 3.0)
        self.assertEqual(san["compliance"]["score"], 5.0)
        self.assertEqual(san["compliance"]["why"], "clamped to 5")

        # Scalar compliance fallback and compliance-only card in _sanitize_scorecard
        san_scalar = why_viral._sanitize_scorecard({"criteria": {"hook": 9}, "compliance": 0})
        self.assertEqual(san_scalar["criteria"]["hook"]["score"], 5.0)
        self.assertEqual(san_scalar["compliance"], {"score": 1.0, "why": ""})

        san_comp_only = why_viral._sanitize_scorecard({"compliance": {"score": 1, "why": "low"}})
        self.assertIsNotNone(san_comp_only)
        self.assertEqual(san_comp_only["compliance"], {"score": 1.0, "why": "low"})
        self.assertEqual(san_comp_only["total"], 20)

        # Verdict boundaries verified directly
        for score_val, verdict in (
            (None, ""),
            (85, "Excellent"),
            (84, "Strong"),
            (70, "Strong"),
            (69, "Promising, needs improvement"),
            (55, "Promising, needs improvement"),
            (54, "Needs work"),
            (40, "Needs work"),
            (39, "Weak"),
        ):
            self.assertEqual(why_viral._scorecard_verdict(score_val), verdict)


class TestAnalyzeEnrichPickHookAndCliRegressions(unittest.TestCase):
    def setUp(self):
        super().setUp()
        p_frames = mock.patch.object(describe, "frames_for", return_value=([], ""))
        p_frames.start()
        self.addCleanup(p_frames.stop)

    def test_pick_hook_text_precedence_and_caption_noise_stripping(self):
        # 1. hook.quote > desc.hook_quote > desc.onscreen_text[0] > title > text
        self.assertEqual(
            why_viral._pick_hook_text(
                {"hook": {"quote": "  From hook quote  "}, "title": "Title", "text": "Text"},
                {"hook_quote": "From desc", "onscreen_text": ["From ost"]},
            ),
            "From hook quote",
        )
        self.assertEqual(
            why_viral._pick_hook_text(
                {"hook": {"quote": ""}, "title": "Title", "text": "Text"},
                {"hook_quote": "  From desc  ", "onscreen_text": ["From ost"]},
            ),
            "From desc",
        )
        self.assertEqual(
            why_viral._pick_hook_text(
                {"hook": {"quote": ""}, "title": "Title", "text": "Text"},
                {"hook_quote": "", "onscreen_text": ["  ", "From ost"]},
            ),
            "From ost",
        )

        # 2. Title with hashtags & emojis stripped -> scores without dealbreakers!
        item_noisy_title = {
            "hook": {"quote": ""},
            "title": "Stop overpaying taxes in 10 minutes #tax #shorts 🔥",
            "text": "Fallback line",
        }
        picked = why_viral._pick_hook_text(item_noisy_title, {})
        self.assertEqual(picked, "Stop overpaying taxes in 10 minutes")
        hs = why_viral.score_hook_text(picked)
        self.assertEqual(hs["dealbreakers"], [])

        # 3. Empty/noise-only title falls back to first non-empty cleaned line of text
        item_text_fallback = {
            "hook": {"quote": ""},
            "title": "#shorts 🔥",
            "text": "#fyp 🔥\nNever sign without reading clause four #legal ⭐\nSecond line",
        }
        picked_line = why_viral._pick_hook_text(item_text_fallback, {})
        self.assertEqual(picked_line, "Never sign without reading clause four")
        self.assertEqual(why_viral.score_hook_text(picked_line)["dealbreakers"], [])

        # 4. Completely empty -> ""
        self.assertEqual(why_viral._pick_hook_text({}, {}), "")

    def test_helpers_safe_wrap_desc_frames_and_db_lookups(self):
        self.assertEqual(why_viral._safe_wrap("hello FENCEworld\n12345", "FENCE", limit=10), "hello worl")
        self.assertEqual(why_viral._describe_item_for_frames({"id": "1", "extra": {"a": 1}})["extra"], '{"a": 1}')
        self.assertEqual(why_viral._describe_item_for_frames({"id": "1", "extra": '{"b":2}'})["extra"], '{"b":2}')
        self.assertEqual(why_viral._describe_item_for_frames({"id": "1", "extra": None})["extra"], "{}")
        self.assertEqual(why_viral._load_existing_desc(None, "yt:1"), ({}, 0))

        with tempfile.TemporaryDirectory(prefix="wv_helpers_") as td:
            conn, _ = _fresh_db(td)
            self.addCleanup(conn.close)

            self.assertEqual(why_viral._latest_run_id(conn), 0)
            conn.execute("INSERT INTO runs(id, started_at) VALUES (42, 1760000000)")
            conn.commit()
            self.assertEqual(why_viral._latest_run_id(conn), 42)

            item = _sample_item(item_id="yt:lookup1")
            item["url"] = "https://www.youtube.com/shorts/lookup1?feature=share"
            _seed_item(conn, item)
            conn.execute(
                "INSERT INTO descriptions(item_id, frames, data) VALUES (?, ?, ?)",
                ("yt:lookup1", 3, json.dumps({"hook_quote": "Loaded hook", "onscreen_text": ["BIG TEXT"]})),
            )
            conn.commit()

            desc_dict, frame_cnt = why_viral._load_existing_desc(conn, "yt:lookup1")
            self.assertEqual(frame_cnt, 3)
            self.assertEqual(desc_dict["hook_quote"], "Loaded hook")

            self.assertEqual(why_viral._find_stored_item(conn, "yt:lookup1")["id"], "yt:lookup1")
            self.assertEqual(
                why_viral._find_stored_item(conn, "https://www.youtube.com/shorts/lookup1?feature=share")["id"],
                "yt:lookup1",
            )
            self.assertEqual(
                why_viral._find_stored_item(conn, "https://youtube.com/shorts/lookup1")["id"],
                "yt:lookup1",
            )
            self.assertIsNone(why_viral._find_stored_item(conn, "yt:missing"))

    def test_analyze_item_has_frames_gating_multimodal_flat_and_proof(self):
        with tempfile.TemporaryDirectory(prefix="wv_hf_") as td:
            conn, _ = _fresh_db(td)
            self.addCleanup(conn.close)

            # 1. With frame_bytes == [] (has_frames=False), ungrounded on_screen_text MUST be stripped!
            item = _sample_item(item_id="yt:noframes1")
            item["numbers"] = {"views": 250_000, "outlier": 11.4, "baseline_n": 22}
            item["reason"] = {"why_it_works": "11.4x median"}
            item["text"] = "Full contract breakdown for freelance designers."  # distinct from title -> multiline caption
            reply_ungrounded_ost = _sample_llm_reply(
                breakdown=_sample_breakdown(on_screen_text="SECRET 99% FORMULA")
            )
            captured_content = []

            def fake_chat_no_frames(purpose, content, **kw):
                captured_content.append(content)
                return json.dumps(reply_ungrounded_ost)

            with mock.patch.object(llm, "chat", side_effect=fake_chat_no_frames):
                res = why_viral.analyze_item(conn, 1, item, niche_label="freelance")

            self.assertEqual(res["frames_analyzed"], 0)
            self.assertIsInstance(captured_content[0], str)
            self.assertIn(item["title"] + " " + item["text"], captured_content[0])
            self.assertEqual(res["breakdown"]["hook"]["on_screen_text"], "")
            self.assertIn("ungrounded on_screen_text", res["grounding_problems"])
            self.assertEqual(
                res["performance_proof"],
                {
                    "views": 250_000,
                    "outlier": 11.4,
                    "baseline_n": 22,
                    "why_it_works": "11.4x median",
                },
            )

            # 2. With frames + descriptions row (frames=1), multimodal content is sent and ost is grounded!
            item2 = _sample_item(item_id="yt:withframes2")
            conn.execute(
                "INSERT INTO descriptions(item_id, frames, data) VALUES (?, ?, ?)",
                ("yt:withframes2", 1, json.dumps({"onscreen_text": ["SECRET 99% FORMULA"]})),
            )
            conn.commit()
            captured_mm = []

            def fake_chat_mm(purpose, content, **kw):
                captured_mm.append(content)
                # Return flat breakdown (no "breakdown" wrapper)
                flat = _sample_breakdown(on_screen_text="SECRET 99% FORMULA")
                flat["scorecard"] = _sample_scorecard_input(4)
                return json.dumps(flat)

            with (
                mock.patch.object(describe, "frames_for", return_value=([b"fake-jpeg-bytes"], "1 frame")),
                mock.patch.object(llm, "chat", side_effect=fake_chat_mm),
            ):
                res2 = why_viral.analyze_item(conn, 2, item2, niche_label="freelance")

            self.assertEqual(res2["frames_analyzed"], 1)
            self.assertIsInstance(captured_mm[0], list)
            self.assertEqual(captured_mm[0][1]["type"], "image_url")
            self.assertEqual(res2["breakdown"]["hook"]["on_screen_text"], "SECRET 99% FORMULA")
            self.assertEqual(res2["grounding_problems"], [])

            # 3. Empty initial hook falls back to breakdown.hook.audio for hook_score; concept-only reply succeeds
            item_no_hook = {
                "id": "yt:nohook3",
                "platform": "youtube",
                "title": "",
                "text": "",
                "description": {"hook_quote": "Stop posting daily right now."},
            }
            conn.execute(
                "INSERT INTO snapshots(item_id, run_id, views, likes, comments, shares, saves, fetched_at) "
                "VALUES (?, ?, ?, 0, 0, 0, 0, 1760000000)",
                ("yt:nohook3", 3, 77_777),
            )
            conn.commit()
            with mock.patch.object(
                llm, "chat", return_value=json.dumps({"breakdown": {"concept": "Only concept set."}})
            ):
                res3 = why_viral.analyze_item(conn, 3, item_no_hook)
            self.assertNotIn("error", res3)
            self.assertEqual(res3["hook_score"]["formula_id"], 2)
            self.assertEqual(res3["performance_proof"]["views"], 77_777)

            # 4. descriptions row with frames=0 does NOT supply frame_texts even when frames_for returns images;
            #    also text.startswith(title) does not duplicate title in prompt
            item4 = _sample_item(item_id="yt:desc0frames")
            item4["title"] = "Opening line"
            item4["text"] = "Opening line with extra details."
            conn.execute(
                "INSERT INTO descriptions(item_id, frames, data) VALUES (?, ?, ?)",
                ("yt:desc0frames", 0, json.dumps({"onscreen_text": ["UNSEEN 888%"]})),
            )
            conn.commit()
            cap4 = []

            def fake_chat4(purpose, content, **kw):
                cap4.append(content)
                return json.dumps(
                    _sample_llm_reply(breakdown=_sample_breakdown(on_screen_text="UNSEEN 888%"))
                )

            with (
                mock.patch.object(describe, "frames_for", return_value=([b"fake-jpg"], "1 frame")),
                mock.patch.object(llm, "chat", side_effect=fake_chat4),
            ):
                res4 = why_viral.analyze_item(conn, 4, item4)
            prompt_text4 = cap4[0][0]["text"]
            self.assertEqual(prompt_text4.count("Opening line"), 1)
            self.assertEqual(res4["breakdown"]["hook"]["on_screen_text"], "UNSEEN 888%")
            # Verify frame_texts stayed empty because desc_frames == 0 (if desc_frames >= 0 were used,
            # frame_texts would contain "UNSEEN 888%" and a DIFFERENT ungrounded ost "FAKE 777%" would be dropped!)
            item5 = _sample_item(item_id="yt:desc0check")
            conn.execute(
                "INSERT INTO descriptions(item_id, frames, data) VALUES (?, ?, ?)",
                ("yt:desc0check", 0, json.dumps({"onscreen_text": ["REAL TEXT"]})),
            )
            conn.commit()
            with (
                mock.patch.object(describe, "frames_for", return_value=([b"fake-jpg"], "1 frame")),
                mock.patch.object(
                    llm,
                    "chat",
                    return_value=json.dumps(
                        _sample_llm_reply(breakdown=_sample_breakdown(on_screen_text="FAKE 777%"))
                    ),
                ),
            ):
                res5 = why_viral.analyze_item(conn, 5, item5)
            self.assertEqual(res5["breakdown"]["hook"]["on_screen_text"], "FAKE 777%")

    def test_analyze_item_corrupt_mp4_missing_path_and_non_cached_errors(self):
        with tempfile.TemporaryDirectory(prefix="wv_err_") as td:
            conn, _ = _fresh_db(td)
            self.addCleanup(conn.close)

            # 1. Missing video_path raises FileNotFoundError
            item = _sample_item(item_id="yt:missingvid")
            with self.assertRaises(FileNotFoundError):
                why_viral.analyze_item(conn, 1, item, video_path="/no/such/file.mp4")

            # 2. Corrupt 0-byte .mp4: analyze_item does NOT raise and sets signals.status == "error"
            zero_mp4 = os.path.join(td, "zero.mp4")
            with open(zero_mp4, "wb") as fh:
                pass
            with mock.patch.object(llm, "chat", return_value=json.dumps(_sample_llm_reply())):
                res_zero = why_viral.analyze_item(conn, 1, item, video_path=zero_mp4)
            self.assertEqual(res_zero["signals"]["status"], "error")
            self.assertTrue(res_zero["signals"].get("error"))

            # 3. Non-JSON reply sets payload["error"] and is NOT cached -> subsequent valid call succeeds without force=True
            item_retry = _sample_item(item_id="yt:retry_nonjson")
            with mock.patch.object(llm, "chat", return_value="not valid json at all"):
                bad1 = why_viral.analyze_item(conn, 2, item_retry)
            self.assertIn("error", bad1)
            row1 = conn.execute(
                "SELECT payload FROM viral_analyses WHERE item_id=?", (item_retry["id"],)
            ).fetchone()
            self.assertIsNone(row1)

            with mock.patch.object(llm, "chat", return_value=json.dumps(_sample_llm_reply())):
                good1 = why_viral.analyze_item(conn, 2, item_retry)
            self.assertNotIn("error", good1)
            self.assertEqual(good1["scorecard"]["total"], 80)

            # 4. Empty JSON reply "{}" sets payload["error"] and is NOT cached -> subsequent valid call succeeds without force=True
            item_empty = _sample_item(item_id="yt:retry_empty")
            with mock.patch.object(llm, "chat", return_value="{}"):
                bad2 = why_viral.analyze_item(conn, 3, item_empty)
            self.assertIn("error", bad2)
            row2 = conn.execute(
                "SELECT payload FROM viral_analyses WHERE item_id=?", (item_empty["id"],)
            ).fetchone()
            self.assertIsNone(row2)

            with mock.patch.object(llm, "chat", return_value=json.dumps(_sample_llm_reply())):
                good2 = why_viral.analyze_item(conn, 3, item_empty)
            self.assertNotIn("error", good2)
            self.assertEqual(good2["scorecard"]["total"], 80)

    def test_enrich_references_result_preserves_performance_proof_with_db_row(self):
        with tempfile.TemporaryDirectory(prefix="wv_enrich_proof_") as td:
            conn, _ = _fresh_db(td)
            self.addCleanup(conn.close)

            # Seed DB row with distinct author/url (which has NO numbers/reason columns)
            db_item = _sample_item(item_id="yt:proof1")
            db_item["author"] = "db_author"
            db_item["url"] = "https://youtube.com/shorts/db-proof-url"
            _seed_item(conn, db_item)
            refs = _sample_references_result(item_id="yt:proof1")
            refs["references"][0]["cuts"]["caption_changes"] = [1.0, 4.0]
            refs["references"].append("not-a-dict")

            with mock.patch.object(llm, "chat", return_value=json.dumps(_sample_llm_reply())):
                enriched = why_viral.enrich_references_result(conn, 1, refs)

            proof = enriched["references"][0]["why_viral"]["performance_proof"]
            self.assertEqual(proof["views"], 185_000)
            self.assertEqual(proof["outlier"], 9.2)
            self.assertEqual(proof["baseline_n"], 18)
            self.assertEqual(proof["why_it_works"], "9.2x channel median")
            self.assertEqual(enriched["references"][0]["why_viral"]["url"], db_item["url"])

            # Verify caption_changes preserved when analyze_item returns extracted signals
            refs_sig = _sample_references_result(item_id="yt:proof_sig")
            refs_sig["references"][0]["cuts"] = {"caption_changes": [1.5, 4.5]}
            fake_analysis = {
                "schema": why_viral.SCHEMA,
                "signals": {
                    "status": "extracted",
                    "cut_times": [2.0, 5.0],
                    "shot_lengths": [2.0, 3.0, 5.0],
                    "avg_shot_seconds": 3.33,
                    "cuts_per_minute": 12.0,
                },
            }
            with mock.patch.object(why_viral, "analyze_item", return_value=fake_analysis):
                enriched_sig = why_viral.enrich_references_result(None, 1, refs_sig)
            self.assertEqual(enriched_sig["references"][0]["cuts"]["caption_changes"], [1.5, 4.5])
            self.assertEqual(enriched_sig["references"][0]["cuts"]["cut_times"], [2.0, 5.0])

            # Also works with db=None and non-dict inputs
            refs_nodb = _sample_references_result(item_id="yt:proof_nodb")
            with mock.patch.object(llm, "chat", return_value=json.dumps(_sample_llm_reply())):
                enriched_nodb = why_viral.enrich_references_result(None, 1, refs_nodb)
            self.assertEqual(
                enriched_nodb["references"][0]["why_viral"]["performance_proof"]["views"],
                185_000,
            )
            self.assertEqual(why_viral.enrich_references_result(None, 1, "not-a-dict"), {})

    def test_cli_in_process_video_corrupt_mp4_bad_json_and_parser_errors(self):
        with tempfile.TemporaryDirectory(prefix="wv_cli_inproc_") as td:
            db_path = os.path.join(td, "cli.sqlite")
            old_db_path = D.DB_PATH
            D.DB_PATH = db_path
            self.addCleanup(setattr, D, "DB_PATH", old_db_path)

            # 1. Corrupt 0-byte .mp4 -> cli returns exit code 1
            zero_mp4 = os.path.join(td, "zero.mp4")
            with open(zero_mp4, "wb") as fh:
                pass
            err_buf = io.StringIO()
            with (
                mock.patch.object(llm, "chat", return_value=json.dumps(_sample_llm_reply())),
                contextlib.redirect_stderr(err_buf),
            ):
                rc_zero = why_viral.cli([zero_mp4])
            self.assertEqual(rc_zero, 1)
            self.assertIn("Failed to analyze video file", err_buf.getvalue())

            # 2. Valid video file (mocked ffmpeg & frames) -> exit code 0 & writes --out JSON
            good_mp4 = os.path.join(td, "good.mp4")
            with open(good_mp4, "wb") as fh:
                fh.write(b"fake-mp4")
            out_vid = os.path.join(td, "vid_out.json")
            fake_sig = why_viral.parse_ffmpeg_signals(_probe_json(1080, 1920, 20.0))
            with (
                mock.patch.object(why_viral, "extract_ffmpeg_signals", return_value=fake_sig),
                mock.patch.object(why_viral, "_extract_video_frames", return_value=[(0.0, b"x" * 600)]),
                mock.patch.object(llm, "chat", return_value=json.dumps(_sample_llm_reply())),
            ):
                rc_vid = why_viral.cli([good_mp4, "--niche", "freelance", "--out", out_vid])
            self.assertEqual(rc_vid, 0)
            with open(out_vid, encoding="utf-8") as fh:
                vid_data = json.load(fh)
            self.assertEqual(vid_data["schema"], "why_viral/1")
            self.assertEqual(vid_data["signals"]["status"], "extracted")
            self.assertEqual(vid_data["frames_analyzed"], 1)

            # 3. Invalid JSON & wrong-schema JSON -> exit code 1
            bad_json = os.path.join(td, "bad.json")
            with open(bad_json, "w", encoding="utf-8") as fh:
                fh.write("{bad")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(why_viral.cli([bad_json]), 1)

            wrong_schema = os.path.join(td, "wrong.json")
            with open(wrong_schema, "w", encoding="utf-8") as fh:
                json.dump({"schema": "other/1"}, fh)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(why_viral.cli([wrong_schema]), 1)

            # 4. Parser error (missing target / unknown flag) -> exit code 2
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(why_viral.cli([]), 2)
                self.assertEqual(why_viral.cli(["--unknown-flag"]), 2)



TYPED_IN = {"caption_style": "bold_center", "caption_y_zone": "lower_third", "max_simultaneous_graphics": 2}


def _keys_in(x):
    if isinstance(x, dict):
        return set(x) | {k for v in x.values() for k in _keys_in(v)}
    return {k for v in x for k in _keys_in(v)} if isinstance(x, list) else set()


class TestCraftSignalsAreMeasured(unittest.TestCase):
    @settings(derandomize=True, deadline=None, max_examples=120)
    @given(seed=st.integers(0, 10**6), frames=st.integers(0, 8))
    def test_CS1_measured_or_absent(self, seed, frames):
        """Random picture measurements go in, then an old file that still holds the three typed-in values goes through the pack."""
        rnd = random.Random(seed)
        lines = []
        for _ in range(frames):
            for band in ("upper", "middle", "lower"):
                lines += [f"lavfi.signalstats.{k}={rnd.uniform(0, 255):.3f}" for k in ("YAVG", "YLOW", "YHIGH", "YDIF", "SATAVG") if rnd.random() < 0.9]
                lines.append(f"craft_band={band}")
        sig = why_viral.parse_ffmpeg_signals(_probe_json(has_audio=False), craft_stdout=NL.join(lines))
        craft = sig["craft_signals"]
        self.assertIsInstance(craft, dict)
        self.assertEqual(_keys_in(sig) & set(TYPED_IN), set())

        old = {k: v for k, v in TYPED_IN.items() if rnd.random() < 0.8}
        luminance = round(rnd.uniform(0.01, 0.99), 3)
        item = _sample_item()
        stored = {"schema": "why_viral/1", "id": item["id"], "item_id": item["id"], "url": item["url"], "platform": "youtube", "status": "ok",
                  "signals": {**sig, "status": "extracted", "craft_signals": {**craft, "dominant_bg_luminance": luminance, **old}},
                  "scorecard": why_viral.compute_scorecard(_sample_scorecard_input()), "breakdown": _sample_breakdown()}
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "old.json")
            with open(src, "w", encoding="utf-8") as fh:
                json.dump(stored, fh)
            pack.build_pack("freelance", [{"source": src, "id": item["id"], "url": item["url"], "author": "coach", "title": "One clause", "likes": 5, "views": 90_000}], td)
            with open(os.path.join(td, "references.json"), encoding="utf-8") as fh:
                ref, = json.load(fh)["references"]
        kept = ref["why_viral"]["signals"]["craft_signals"]
        self.assertEqual(_keys_in(ref) & set(TYPED_IN), set())
        self.assertEqual(kept["dominant_bg_luminance"], luminance)  # what was measured stays


if __name__ == "__main__":
    unittest.main()
