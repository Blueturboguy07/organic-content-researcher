"""Unit tests for researcher.account_diff (Within-Account Differential Format Analyzer)."""
from __future__ import annotations

import tests._safe_env  # noqa: F401

import ast
import json
import os
import random
import sqlite3
import sys
import unittest
from collections import Counter

from hypothesis import given, settings, strategies as st
from researcher import account_diff, db as researcher_db


BASE_TS = 1_797_000_000  # deterministic reference timestamp


def _make_realistic_creator_catalog() -> list[dict]:
    """5 viral screen-UI numbered proof reels (180K-320K, ~26s) + 6 non-viral diary reels (6K-18K, ~65s)."""
    viral_reels = [
        {
            "id": "v1",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/v1",
            "title": "3 AI workflows that saved $14,000/mo in live app demo",
            "text": "Watch this screen recording walkthrough showing all 3 automated steps.",
            "views": 320_000,
            "duration": 25.0,
            "published_at": BASE_TS - 4 * 86400,
            "visual": "screen recording or app demo",
            "archetype": "product_demo",
            "format_key": "screen_ui_numbered_proof",
            "desc_meta": {
                "visual": "screen recording or app demo",
                "speaker_on_camera": False,
                "has_screen_ui": True,
                "hook_type": "result first",
            },
        },
        {
            "id": "v2",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/v2",
            "title": "5 dashboard automations that grew MRR to $28k in 30 days",
            "text": "Full UI demo of the exact workflow setup running live.",
            "views": 280_000,
            "duration": 27.0,
            "published_at": BASE_TS - 9 * 86400,
            "visual": "screen_ui",
            "archetype": "product_demo",
            "format_key": "screen_ui_numbered_proof",
            "desc_meta": {
                "visual": "screen recording or app demo",
                "speaker_on_camera": False,
                "has_screen_ui": True,
                "hook_type": "list or steps",
            },
        },
        {
            "id": "v3",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/v3",
            "title": "4 terminal shortcuts that ship 3x faster in live build",
            "text": "Stop clicking menus and watch this screen demo step by step.",
            "views": 240_000,
            "duration": 26.0,
            "published_at": BASE_TS - 14 * 86400,
            "visual": "screen_ui",
            "archetype": "product_demo",
            "format_key": "screen_ui_numbered_proof",
            "desc_meta": {
                "visual": "screen recording or app demo",
                "speaker_on_camera": False,
                "has_screen_ui": True,
                "hook_type": "list or steps",
            },
        },
        {
            "id": "v4",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/v4",
            "title": "2 pricing tweaks that added $9,500 revenue on our dashboard",
            "text": "Real dashboard metrics before and after switching plans.",
            "views": 210_000,
            "duration": 28.0,
            "published_at": BASE_TS - 19 * 86400,
            "visual": "screen_ui",
            "archetype": "product_demo",
            "format_key": "screen_ui_numbered_proof",
            "desc_meta": {
                "visual": "screen recording or app demo",
                "speaker_on_camera": False,
                "has_screen_ui": True,
                "hook_type": "result first",
            },
        },
        {
            "id": "v5",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/v5",
            "title": "6 onboarding screens that doubled signups in 14 days",
            "text": "Screen recording walkthrough of the live product UI flow.",
            "views": 180_000,
            "duration": 24.0,
            "published_at": BASE_TS - 24 * 86400,
            "visual": "screen_ui",
            "archetype": "product_demo",
            "format_key": "screen_ui_numbered_proof",
            "desc_meta": {
                "visual": "screen recording or app demo",
                "speaker_on_camera": False,
                "has_screen_ui": True,
                "hook_type": "result first",
            },
        },
    ]

    other_reels = [
        {
            "id": "o1",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/o1",
            "title": "My quiet Sunday coffee reflection about founder patience and creative energy",
            "text": "Just sharing some thoughts from the balcony after a long week.",
            "views": 18_000,
            "duration": 68.0,
            "published_at": BASE_TS - 6 * 86400,
            "visual": "talking head",
            "archetype": "talking_head",
            "format_key": "founder_diary_vlog",
            "desc_meta": {
                "visual": "talking head",
                "speaker_on_camera": True,
                "has_screen_ui": False,
                "hook_type": "story start",
            },
        },
        {
            "id": "o2",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/o2",
            "title": "Walking around downtown after a long client meeting today",
            "text": "Thinking out loud about staying consistent when things feel slow.",
            "views": 15_000,
            "duration": 64.0,
            "published_at": BASE_TS - 11 * 86400,
            "visual": "talking head",
            "archetype": "talking_head",
            "format_key": "founder_diary_vlog",
            "desc_meta": {
                "visual": "talking head",
                "speaker_on_camera": True,
                "has_screen_ui": False,
                "hook_type": "story start",
            },
        },
        {
            "id": "o3",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/o3",
            "title": "Late night thoughts from the office desk before heading home",
            "text": "Grateful for the small moments along this startup journey.",
            "views": 12_000,
            "duration": 66.0,
            "published_at": BASE_TS - 16 * 86400,
            "visual": "talking head",
            "archetype": "talking_head",
            "format_key": "founder_diary_vlog",
            "desc_meta": {
                "visual": "talking head",
                "speaker_on_camera": True,
                "has_screen_ui": False,
                "hook_type": "story start",
            },
        },
        {
            "id": "o4",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/o4",
            "title": "Weekend hike recap and resetting my headspace for Monday",
            "text": "Fresh air always helps clear my mind after shipping.",
            "views": 10_000,
            "duration": 62.0,
            "published_at": BASE_TS - 21 * 86400,
            "visual": "vlog or day in the life",
            "archetype": "lifestyle_vlog",
            "format_key": "founder_diary_vlog",
            "desc_meta": {
                "visual": "talking head",
                "speaker_on_camera": True,
                "has_screen_ui": False,
                "hook_type": "story start",
            },
        },
        {
            "id": "o5",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/o5",
            "title": "Packing my backpack before flying out for a quick conference trip",
            "text": "Always love meeting builders in person on the road.",
            "views": 8_000,
            "duration": 65.0,
            "published_at": BASE_TS - 28 * 86400,
            "visual": "talking head",
            "archetype": "talking_head",
            "format_key": "founder_diary_vlog",
            "desc_meta": {
                "visual": "talking head",
                "speaker_on_camera": True,
                "has_screen_ui": False,
                "hook_type": "story start",
            },
        },
        {
            "id": "o6",
            "platform": "instagram",
            "author": "@buildwithsam",
            "author_followers": 42_000,
            "url": "https://instagram.com/reel/o6",
            "title": "Morning espresso chat about why patience matters in business",
            "text": "Sometimes slowing down is the best move of the week.",
            "views": 6_000,
            "duration": 70.0,
            "published_at": BASE_TS - 35 * 86400,
            "visual": "talking head",
            "archetype": "talking_head",
            "format_key": "founder_diary_vlog",
            "desc_meta": {
                "visual": "talking head",
                "speaker_on_camera": True,
                "has_screen_ui": False,
                "hook_type": "story start",
            },
        },
    ]

    return viral_reels + other_reels


class AccountDiffPurityTests(unittest.TestCase):
    def test_pure_python_stdlib_only(self):
        src_path = os.path.join(tests._safe_env.ROOT, "researcher", "account_diff.py")
        with open(src_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=src_path)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "account_diff.py must not use relative non-stdlib imports")
                if node.module:
                    imported.add(node.module.split(".")[0])
        for mod in imported:
            self.assertIn(mod, sys.stdlib_module_names, f"Non-stdlib import found: {mod}")

    def test_zero_banned_terminology_and_em_dashes_in_source(self):
        banned = (
            "vy" + "ra",
            "editor_" + "blueprint",
            "editor_" + "context",
            "creator_" + "coaching",
        )
        for rel in (
            os.path.join("researcher", "account_diff.py"),
            os.path.join("tests", "test_account_diff.py"),
        ):
            path = os.path.join(tests._safe_env.ROOT, rel)
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read()
            low = content.lower()
            for term in banned:
                self.assertNotIn(term, low, f"Forbidden term {term!r} found in {rel}")
            self.assertNotIn("\u2014", content, f"Em dash found in {rel}")


class AccountDiffCoreTests(unittest.TestCase):
    def test_realistic_creator_differential_analysis(self):
        catalog = _make_realistic_creator_catalog()
        res = account_diff.analyze_account_format_diff(catalog, now_ts=BASE_TS)

        self.assertEqual(res["schema"], "account_diff/1")
        self.assertEqual(res["author"], "buildwithsam")
        self.assertEqual(res["platform"], "instagram")
        self.assertEqual(res["target_format_key"], "screen_ui_numbered_proof")

        summary = res["summary"]
        self.assertTrue(summary["has_control_group"])
        self.assertEqual(summary["viral_count"], 5)
        self.assertEqual(summary["other_count"], 6)
        self.assertEqual(summary["viral_median_views"], 240_000.0)
        self.assertEqual(summary["other_median_views"], 11_000.0)
        self.assertGreaterEqual(summary["format_lift_vs_account"], 10.0)
        self.assertAlmostEqual(summary["format_lift_vs_account"], 21.82, places=2)

        # Takeaways constraints: 2 to 3 crisp sentences, zero em dashes
        takeaways = res["takeaways"]
        self.assertGreaterEqual(len(takeaways), 2)
        self.assertLessEqual(len(takeaways), 3)
        serialized = json.dumps(res, ensure_ascii=False)
        self.assertNotIn("\u2014", serialized)
        self.assertTrue(res["one_line_verdict"])
        self.assertIn("240K", res["one_line_verdict"])
        self.assertIn("11K", res["one_line_verdict"])

        # Clear separation across hook + duration + visual format
        deltas = res["steps"]["contrastive_factors"]["deltas"]
        delta_keys = {d["factor_key"] for d in deltas}
        self.assertIn("duration_s", delta_keys)
        self.assertIn("visual_style", delta_keys)
        self.assertIn("has_number_in_first_8_words", delta_keys)
        self.assertIn("has_concrete_proof_or_demo", delta_keys)
        self.assertIn("vlm_has_screen_ui", delta_keys)

        selected_factors = set(res["steps"]["distilled_takeaways"]["selected_factors"])
        self.assertIn("duration_s", selected_factors)
        self.assertIn("visual_style", selected_factors)
        self.assertTrue(
            bool(selected_factors & {"has_number_in_first_8_words", "hook_type", "has_you_or_stop_hook"}),
            f"Expected a hook factor in selected_factors, got {selected_factors}",
        )

        # Check runtime numbers and visual separation appear in takeaways
        joined = " ".join(takeaways).lower()
        self.assertIn("26s", joined)
        self.assertIn("66s", joined)
        self.assertIn("screen-ui", joined)
        self.assertIn("first 8 words", joined)

        # Examples capped at top 4 each
        self.assertEqual(len(res["viral_examples"]), 4)
        self.assertEqual(len(res["other_examples"]), 4)
        self.assertEqual(res["viral_examples"][0]["views"], 320_000)
        self.assertEqual(res["other_examples"][0]["views"], 18_000)

        # Structured 3-step trace
        self.assertIn("catalog_partition", res["steps"])
        self.assertIn("contrastive_factors", res["steps"])
        self.assertIn("distilled_takeaways", res["steps"])

    def test_only_viral_reels_degrades_gracefully_without_fake_contrast(self):
        only_viral = _make_realistic_creator_catalog()[:5]
        res = account_diff.analyze_account_format_diff(only_viral, now_ts=BASE_TS)

        self.assertEqual(res["schema"], "account_diff/1")
        self.assertFalse(res["summary"]["has_control_group"])
        self.assertEqual(res["summary"]["viral_count"], 5)
        self.assertEqual(res["summary"]["other_count"], 0)
        self.assertIsNone(res["summary"]["other_median_views"])
        self.assertIsNone(res["summary"]["format_lift_vs_account"])
        self.assertEqual(res["steps"]["contrastive_factors"]["deltas"], [])
        self.assertEqual(res["other_examples"], [])
        self.assertEqual(len(res["viral_examples"]), 4)

        self.assertGreaterEqual(len(res["takeaways"]), 2)
        self.assertLessEqual(len(res["takeaways"]), 3)
        self.assertNotIn("\u2014", json.dumps(res, ensure_ascii=False))
        joined = " ".join(res["takeaways"]).lower()
        self.assertIn("no non-viral control", joined)
        self.assertNotIn("x lift", res["one_line_verdict"].lower())

    def test_empty_and_no_viral_catalog_degrade_gracefully(self):
        empty_res = account_diff.analyze_account_format_diff([])
        self.assertEqual(empty_res["schema"], "account_diff/1")
        self.assertFalse(empty_res["summary"]["has_control_group"])
        self.assertEqual(empty_res["summary"]["viral_count"], 0)
        self.assertGreaterEqual(len(empty_res["takeaways"]), 1)

        low_only = _make_realistic_creator_catalog()[5:]
        low_res = account_diff.analyze_account_format_diff(low_only, min_viral_views=50_000, now_ts=BASE_TS)
        self.assertEqual(low_res["summary"]["viral_count"], 0)
        self.assertIsNone(low_res["summary"]["format_lift_vs_account"])
        self.assertNotIn("\u2014", json.dumps(low_res, ensure_ascii=False))

    def test_baseline_window_filters_stale_reels(self):
        catalog = _make_realistic_creator_catalog()
        stale_flop = dict(catalog[-1], id="stale_old", views=1_000, published_at=BASE_TS - 200 * 86400)
        part = account_diff.partition_account_reels(
            catalog + [stale_flop],
            now_ts=BASE_TS,
            baseline_window_days=90,
        )
        self.assertEqual(part["filtered_out_old_reels"], 1)
        self.assertEqual(part["total_reels"], len(catalog))

    def test_series_marker_and_consistently_strong_creator(self):
        strong_catalog = [
            {
                "id": f"s{i}",
                "platform": "tiktok",
                "author": "strongdev",
                "url": f"https://tiktok.com/@strongdev/video/{i}",
                "title": f"Day {i} building a $50k app with live dashboard demo",
                "text": "Screen demo walkthrough.",
                "views": 400_000 + i * 40_000,
                "duration": 22.0,
                "published_at": BASE_TS - i * 86400,
                "visual": "screen_ui",
                "format_key": "day_series_demo",
            }
            for i in range(1, 5)
        ] + [
            {
                "id": f"b{i}",
                "platform": "tiktok",
                "author": "strongdev",
                "url": f"https://tiktok.com/@strongdev/video/10{i}",
                "title": "Casual update talking about my week at the coffee shop",
                "text": "Just checking in with everyone.",
                "views": 70_000 + i * 5_000,
                "duration": 55.0,
                "published_at": BASE_TS - (i + 10) * 86400,
                "visual": "talking_head",
                "format_key": "casual_update",
            }
            for i in range(1, 7)
        ]

        res = account_diff.analyze_account_format_diff(
            strong_catalog,
            min_viral_views=50_000,
            now_ts=BASE_TS,
        )
        self.assertTrue(res["summary"]["has_control_group"])
        self.assertEqual(res["summary"]["viral_count"], 4)
        self.assertEqual(res["summary"]["other_count"], 6)
        self.assertGreater(res["summary"]["format_lift_vs_account"], 5.0)
        delta_keys = {d["factor_key"] for d in res["steps"]["contrastive_factors"]["deltas"]}
        self.assertIn("has_series_marker", delta_keys)

    def test_optional_llm_fn_refinement_and_fallback(self):
        catalog = _make_realistic_creator_catalog()

        def fake_llm(prompt: str) -> str:
            self.assertIn("240K", prompt)
            return json.dumps(
                {
                    "one_line_verdict": "Screen-UI proof reels hit 240K median views \u2014 21.8x their 11K baseline.",
                    "takeaways": [
                        "Leads with a number in the first 8 words \u2014 100% vs 0% on other reels.",
                        "Cuts runtime to 26s vs 66s on their non-viral diary clips.",
                        "Shows live product UI instead of talking-head vlogs.",
                        "Extra fourth bullet that must be trimmed by max_points=3.",
                    ],
                }
            )

        res = account_diff.analyze_account_format_diff(catalog, now_ts=BASE_TS, llm_fn=fake_llm)
        self.assertTrue(res["steps"]["distilled_takeaways"]["refined_by_llm"])
        self.assertEqual(len(res["takeaways"]), 3)
        self.assertNotIn("\u2014", res["one_line_verdict"])
        for t in res["takeaways"]:
            self.assertNotIn("\u2014", t)

        def broken_llm(_prompt: str) -> str:
            raise RuntimeError("simulated network timeout")

        fallback = account_diff.analyze_account_format_diff(catalog, now_ts=BASE_TS, llm_fn=broken_llm)
        self.assertFalse(fallback["steps"]["distilled_takeaways"]["refined_by_llm"])
        self.assertGreaterEqual(len(fallback["takeaways"]), 2)
        self.assertLessEqual(len(fallback["takeaways"]), 3)

    def test_analyze_account_from_db_in_memory_sqlite(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript(researcher_db.SCHEMA)

        catalog = _make_realistic_creator_catalog()
        for idx, it in enumerate(catalog):
            extra = {
                "format_key": it["format_key"],
                "archetype": it["archetype"],
                "visual": it["visual"],
            }
            conn.execute(
                """INSERT INTO items(id, kind, platform, url, title, text, author, author_followers,
                   published_at, duration, extra, niches, first_seen, last_seen, last_run, enriched_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    it["id"],
                    "video",
                    it["platform"],
                    it["url"],
                    it["title"],
                    it["text"],
                    "buildwithsam",  # stored without @ to verify @ normalization
                    it["author_followers"],
                    it["published_at"],
                    it["duration"],
                    json.dumps(extra),
                    "[]",
                    BASE_TS,
                    BASE_TS,
                    1,
                    BASE_TS,
                ),
            )
            # Older stale snapshot with smaller view count
            conn.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
                (it["id"], 1, BASE_TS - 3600, max(100, it["views"] // 10), 10, 2, 1, 1, None, None),
            )
            # Latest snapshot should win
            conn.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
                (it["id"], 2, BASE_TS, it["views"], 500, 30, 20, 15, None, None),
            )
            conn.execute(
                "INSERT INTO descriptions VALUES(?,?,?,?,?)",
                (it["id"], json.dumps(it["desc_meta"]), "vlm-test", 4, BASE_TS),
            )
            conn.execute(
                "INSERT INTO transcripts VALUES(?,?,?)",
                (it["id"], it["text"], BASE_TS),
            )

        # Add distractor items from another creator and another platform
        conn.execute(
            """INSERT INTO items(id, kind, platform, url, title, text, author, author_followers,
               published_at, duration, extra, niches, first_seen, last_seen, last_run, enriched_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "other_author_1",
                "video",
                "instagram",
                "https://instagram.com/reel/other1",
                "Unrelated creator video",
                "",
                "someone_else",
                1000,
                BASE_TS - 86400,
                30.0,
                "{}",
                "[]",
                BASE_TS,
                BASE_TS,
                2,
                BASE_TS,
            ),
        )
        conn.execute(
            "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("other_author_1", 2, BASE_TS, 9_000_000, 0, 0, 0, 0, None, None),
        )
        conn.execute(
            """INSERT INTO items(id, kind, platform, url, title, text, author, author_followers,
               published_at, duration, extra, niches, first_seen, last_seen, last_run, enriched_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "other_platform_1",
                "video",
                "youtube",
                "https://youtube.com/shorts/otherplat",
                "Same handle different platform",
                "",
                "buildwithsam",
                1000,
                BASE_TS - 86400,
                90.0,
                "{}",
                "[]",
                BASE_TS,
                BASE_TS,
                2,
                BASE_TS,
            ),
        )
        conn.execute(
            "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("other_platform_1", 2, BASE_TS, 5_000_000, 0, 0, 0, 0, None, None),
        )
        conn.commit()

        res = account_diff.analyze_account_from_db(
            conn,
            "instagram",
            "@buildwithsam",
            now_ts=BASE_TS,
        )
        conn.close()

        self.assertEqual(res["schema"], "account_diff/1")
        self.assertEqual(res["author"], "buildwithsam")
        self.assertEqual(res["platform"], "instagram")
        self.assertTrue(res["summary"]["has_control_group"])
        self.assertEqual(res["summary"]["total_reels"], 11)
        self.assertEqual(res["summary"]["viral_count"], 5)
        self.assertEqual(res["summary"]["other_count"], 6)
        self.assertEqual(res["summary"]["viral_median_views"], 240_000.0)
        self.assertEqual(res["summary"]["other_median_views"], 11_000.0)
        self.assertGreaterEqual(res["summary"]["format_lift_vs_account"], 10.0)
        self.assertGreaterEqual(len(res["takeaways"]), 2)
        self.assertLessEqual(len(res["takeaways"]), 3)
        self.assertNotIn("\u2014", json.dumps(res, ensure_ascii=False))


SCREEN, FACE = "screen recording or app demo", "talking head"


def reel(i, views, *, number, series, screen, speaker, seconds, described=True):
    """One reel of an account. Every feature that a difference can be about is set by hand."""
    start = f"Day {'12' if number else 'twelve'} of" if series else "A slow morning with"
    title = f"{start} {'7' if number else 'some'} birds near the {'lake' if i % 2 else 'river'}"
    it = {"id": f"r{i}", "platform": "instagram", "author": "@nia", "author_followers": 42_000, "url": f"https://instagram.com/reel/r{i}", "title": title,
          "text": "", "views": views, "duration": seconds, "published_at": BASE_TS - (1 + i % 60) * 86400, "visual": SCREEN if screen else FACE,
          "format_key": "birds" if views >= 50_000 else "other"}
    if described:
        it["desc_meta"] = {"visual": it["visual"], "speaker_on_camera": speaker, "has_screen_ui": screen}
    return it


class NoCauseFromOneVideo(unittest.TestCase):
    SHOWN_BY = {  # difference -> the hits that show it, per direction
        "has_number_in_first_8_words": lambda x, d: x["number"] == (d == "higher"),
        "vlm_has_screen_ui": lambda x, d: x.get("described", True) and x["screen"] == (d == "higher"),
        "vlm_speaker_on_camera": lambda x, d: x.get("described", True) and x["speaker"] == (d == "higher"),
    }

    def deltas(self, hits, others, **kw):
        catalog = [reel(i, 200_000 + i, **x) for i, x in enumerate(hits)] + [reel(100 + i, 9_000 + i, **x) for i, x in enumerate(others)]
        res = account_diff.analyze_account_format_diff(catalog, now_ts=BASE_TS, target_format_key="birds", **kw)
        self.assertEqual(res["summary"]["viral_count"], len(hits))
        return res, res["steps"]["contrastive_factors"]["deltas"]

    def test_AD1_no_cause_from_one_video(self):
        """h hits, k of them with each feature, and other reels that mostly lack it. Counts come from the labels above."""
        met = Counter()

        @settings(derandomize=True, deadline=None, max_examples=300)
        @given(seed=st.integers(0, 10**6), h=st.sampled_from((1, 2, 2, 3, 3, 4, 5, 6, 7, 9)))
        def check(seed, h):
            rnd = random.Random(seed)
            flags = ("number", "series", "screen", "speaker")
            many = {f: rnd.choice((0, 1, 2, 3, h // 2, (h + 1) // 2, h - 1, h, h)) for f in flags}  # how many hits have it
            usual = {f: rnd.choice((0, 0, 8, 2)) for f in flags}  # and how many of the eight other reels
            hits = [{**{f: i < many[f] for f in flags}, "seconds": rnd.choice((18, 20, 24, None))} for i in range(h)]
            others = [{**{f: i < usual[f] for f in flags}, "seconds": rnd.choice((60, 64, 70))} for i in range(8)]
            res, deltas = self.deltas(hits, others)
            self.assertNotIn("driven by", res["one_line_verdict"].lower())
            for d in deltas:
                key = d["factor_key"]
                if key in ("duration_s", "opening_word_count"):
                    self.assertGreaterEqual(sum(x["seconds"] is not None for x in hits) if key == "duration_s" else h, 3, d)
                    met["median"] += 1
                    continue
                if key in self.SHOWN_BY:
                    shown = sum(self.SHOWN_BY[key](x, d["direction"]) for x in hits)
                elif key == "visual_style":
                    self.assertIn(d["viral_value"]["style"], ("screen_ui", "talking_head"))
                    shown = sum(x["screen"] == (d["viral_value"]["style"] == "screen_ui") for x in hits)
                else:  # hook type and the other word tests: the share is the one the entry reports
                    val = d["viral_value"]["rate"] if isinstance(d["viral_value"], dict) else d["viral_value"]
                    shown = round((1 - val if d["direction"] == "lower" else val) * h)
                self.assertGreaterEqual(shown, 3, (h, d))
                self.assertGreaterEqual(2 * shown, h, (h, d))
                met["edge" if shown == 3 or 2 * shown == h else "share"] += 1
                met[d["direction"]] += 1
            found = {(d["factor_key"], d["direction"]) for d in deltas}
            for flag, key in (("number", "has_number_in_first_8_words"), ("screen", "vlm_has_screen_ui")):
                if h >= 3 and many[flag] >= h and usual[flag] == 0:  # all against none is still found
                    self.assertIn((key, "higher"), found)
                    met["clear"] += 1
            met["short"] += h < 3

        check()
        for kind in ("median", "edge", "share", "lower", "higher", "clear", "short"):
            self.assertGreaterEqual(met[kind], 10, met)

    def test_AD1_a_hit_that_nobody_looked_at_shows_nothing(self):
        """Six hits, and only two of them have a description from frames. Two of six is no difference that the hits share."""
        same = {"number": False, "series": False, "speaker": False}
        hits = [{**same, "screen": True, "seconds": 20, "described": i < 2} for i in range(6)]
        others = [{**same, "screen": False, "speaker": True, "seconds": 20} for _ in range(8)]
        found = {d["factor_key"] for d in self.deltas(hits, others)[1]}
        self.assertEqual(found & {"vlm_has_screen_ui", "vlm_speaker_on_camera"}, set())

    def test_AD1_a_median_needs_three_hits_that_have_the_value(self):
        """Up to seven hits, of which only some have a known length or any opening words. The others count for nothing."""
        same = {"number": False, "series": False, "speaker": False, "screen": False}
        for h in range(1, 8):
            for known in range(h + 1):
                for value, key in (("seconds", "duration_s"), ("title", "opening_word_count")):
                    hits = [{**same, "seconds": 20} for _ in range(h)]
                    catalog = [reel(i, 200_000 + i, **x) for i, x in enumerate(hits)]
                    catalog += [reel(100 + i, 9_000 + i, **same, seconds=66) for i in range(8)]
                    for i, it in enumerate(catalog):
                        hit = i < h
                        it["title"] = "Birds again" if hit else "A slow and quiet morning with my friends near the old lake"
                        if hit and i >= known:
                            it["title" if value == "title" else "duration"] = "" if value == "title" else None
                    res = account_diff.analyze_account_format_diff(catalog, now_ts=BASE_TS, target_format_key="birds")
                    self.assertEqual(res["summary"]["viral_count"], h)
                    found = {d["factor_key"] for d in res["steps"]["contrastive_factors"]["deltas"]}
                    self.assertEqual(key in found, known >= 3, (key, h, known))

    def test_AD1_half_of_the_hits_is_enough_and_less_is_not(self):
        """Six hits with three that show it: found. Seven with three, or four with two: not found, and the verdict says so."""
        plain = {"number": False, "series": False, "speaker": False, "screen": False, "seconds": 30}
        for h, k, shown in ((6, 3, True), (7, 3, False), (4, 2, False), (3, 3, True), (8, 4, True), (9, 4, False)):
            hits = [{**plain, "screen": i < k} for i in range(h)]
            res, deltas = self.deltas(hits, [dict(plain)] * 8)
            self.assertEqual("vlm_has_screen_ui" in {d["factor_key"] for d in deltas}, shown, (h, k))
        res, deltas = self.deltas([{**plain, "screen": True, "number": True}] * 2, [dict(plain)] * 8)
        self.assertEqual(deltas, [])
        self.assertIn("No single difference", res["one_line_verdict"])
        res, deltas = self.deltas([{**plain, "screen": True, "number": True}] * 5, [dict(plain)] * 8)
        self.assertTrue(deltas)
        self.assertNotIn("No single difference", res["one_line_verdict"])
        self.assertIn("share", res["one_line_verdict"])

    def test_an_account_without_other_reels_has_only_zero_counts_for_them(self):
        res, deltas = self.deltas([{"number": True, "series": False, "speaker": True, "screen": True, "seconds": 20}] * 4, [])
        counts = {k: v for k, v in res["steps"]["contrastive_factors"]["other_profile"].items() if k.endswith(("count", "_known")) and k != "median_opening_word_count"}
        self.assertGreaterEqual(len(counts), 3)
        self.assertEqual((set(counts.values()), deltas), ({0}, []))

    def test_a_model_text_needs_two_takeaways(self):
        """The prompt asks for two or three. Two are used, one is not."""
        same = {"number": True, "series": False, "speaker": False, "screen": True, "seconds": 20}
        others = [{"number": False, "series": False, "speaker": True, "screen": False, "seconds": 60}] * 8
        for n, used in ((1, False), (2, True), (3, True)):
            points = ["Opens with a number.", "Shows the screen.", "Stays short."][:n]
            res, _ = self.deltas([same] * 5, others, llm_fn=lambda prompt: json.dumps({"one_line_verdict": "A number comes first.", "takeaways": points}))
            self.assertEqual((res["one_line_verdict"] == "A number comes first.", res["takeaways"] == points), (used, used), n)

    def test_AD1_a_model_text_that_names_a_cause_is_not_used(self):
        same = {"number": True, "series": False, "speaker": False, "screen": True}
        hits, others = [{**same, "seconds": 20}] * 5, [{"number": False, "series": False, "speaker": True, "screen": False, "seconds": 60}] * 8
        clean = {"one_line_verdict": "The hits open with a number more often.", "takeaways": ["Opens with a number.", "Shows the screen.", "Stays short."]}
        prompts = []

        def ask(reply):
            return self.deltas(hits, others, llm_fn=lambda prompt: prompts.append(prompt) or json.dumps(reply))[0]
        good = ask(clean)  # a text without a cause is used
        self.assertEqual((good["one_line_verdict"], good["takeaways"]), (clean["one_line_verdict"], clean["takeaways"]))
        for words in ("driven by", "Driven by", "DRIVEN BY", "is mostly driven by"):
            bad = f"The reach {words} numbers in the hook."
            for reply in [{**clean, "one_line_verdict": bad}] + [{**clean, "takeaways": [bad if i == at else t for i, t in enumerate(clean["takeaways"])]} for at in range(3)]:
                res = ask(reply)
                self.assertNotIn("driven by", " ".join([res["one_line_verdict"], *res["takeaways"]]).lower(), reply)
                self.assertTrue(res["one_line_verdict"].strip())
                self.assertTrue(2 <= len(res["takeaways"]) <= 3)
        self.assertEqual(len(prompts), 17)


if __name__ == "__main__":
    unittest.main()
