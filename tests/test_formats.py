"""Unit tests for researcher.formats (Repeatable Viral Format Discovery & Consistency Engine)."""
import ast
import json
import os
import sqlite3
import sys
import unittest

_ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

from tests import _safe_env  # noqa: F401
from hypothesis import given, settings, strategies as st  # noqa: E402
from researcher import db as db_mod, describe, formats  # noqa: E402

# Fixed reference clock: 2026-12-21 12:00:00 UTC
NOW_TS = 1797854400
DAY = 86400


def _make_item(
    iid,
    *,
    author="creator_a",
    platform="tiktok",
    title="20 min home workout 4 rounds no equipment",
    text="Follow along 20 min full body home workout routine for busy mornings",
    visual="vlog or day in the life",
    views=120_000,
    followers=18_000,
    age_days=5,
    duration=35.0,
    published_at="AUTO",
    thumbnail_url=None,
    why_viral=None,
):
    pub = int(NOW_TS - age_days * DAY) if published_at == "AUTO" else published_at
    return {
        "id": iid,
        "platform": platform,
        "url": f"https://example.com/{platform}/{iid}",
        "author": author,
        "title": title,
        "text": text,
        "visual": visual,
        "views": views,
        "author_followers": followers,
        "published_at": pub,
        "duration": duration,
        "thumbnail_url": thumbnail_url or f"https://cdn.example.com/{iid}.jpg",
        "why_viral": why_viral,
    }


PURE = settings(derandomize=True, deadline=None, max_examples=150)

HANDS_ON_TITLES = {  # what a person films with the hands, with no hook in the words
    "food": ("Creamy chicken pasta tonight", "Baking cookies with grandma"),
    "beauty": ("Soft makeup for a wedding guest", "Glossy nails at home"),
    "home": ("Building furniture for the balcony", "Deep cleaning the oven"),
    "fitness": ("Squat form at the gym", "Slow pushup progress"),
    "family": ("Teaching my puppy to sit", "Bath time with a newborn"),
    "travel": ("Packing my luggage for Japan", "What fits in my airport bag"),
    "wellness": ("Fixing my posture against the wall", "This helps my headache"),
    "general": ("Wait for it", "So satisfying", "Look at this"),
}
# Pictures where nobody has a conversation. Talking head has its own test.
NO_CONVERSATION = ["demonstration or workout", "vlog or day in the life", "screen recording or app demo", "split screen or comparison",
                   "edit or montage", "animation", "text over background video", "photo or slide carousel", "other"]
CONVERSATION_TITLES = ("Podcast with my best friend", "Host and guest on founder burnout", "The debate about remote work", "My podcast guest on debt")
ANY_HOOK = ("3 mistakes killing your savings", "Stop doing crunches every day", "I built an app that makes $4k a month", "Kitchen before and after",
            "How to set up a home studio", "20 min home workout", "Podcast with my best friend", "A quiet day at my flower shop",
            "Creamy chicken pasta tonight", "Building furniture for the balcony")
# One person facing the camera. These words name a conversation that was recorded.
RECORDED_TITLES = (
    "Podcast clip: why most diets fail", "New podcast episode with my old boss", "My interview with a retired airline pilot",
    "Interview with a hiring manager about red flags", "We sat down for an interview with our grandma",
    "The debate about remote work got heated", "Our panel on founder burnout", "Stream clip from last night",
    "Best stream clip of the week", "This came up on the podcast yesterday",
)
# And these are about somebody's own interview, ahead of it or behind them.
OWN_INTERVIEW_TITLES = (
    "Get ready with me for my job interview", "I got ready for my interview", "Getting ready for my interview with Google",
    "Practising for my interview tomorrow", "Practicing interview answers out loud", "Practice my med school interview with me",
    "How I prepare for a panel interview", "I passed my interview!", "I finally passed the interview with Amazon",
    "What I wore to the interview I passed", "Rehearsing for a scholarship interview with my mom",
    "Nervous about my visa interview on Friday",
)
# Words of the cutting room. They belong to Edit Style.
EDIT_WORDS = (r"(?i)\b(cut|cuts|cutting|cutaways?|captions?|captioned|captioning|subtitles?|zoom|zooms|zoomed|zooming|punch[- ]in|"
              r"transitions?|splice|trim|timeline|crossfade)\b")


def _seen(iid, title, visual, *, frames=6, text="", creator_vertical=None, speaker_on_camera=None, hook_visual_type=None, **kw):
    """A video whose frames were read by the model. The caption is only the given title and text."""
    it = _make_item(iid, title=title, text=text, visual=visual, **kw)
    it["desc"] = {"visual": visual, "is_original_creator": True, "_frames": frames}
    for key, val in (("speaker_on_camera", speaker_on_camera), ("hook_visual_type", hook_visual_type)):
        if val is not None:
            it["desc"][key] = val
    if creator_vertical:
        it["creator_vertical"] = creator_vertical
    return it


class FormatsPurityAndIsolationTests(unittest.TestCase):
    def test_01_formats_uses_pure_python_stdlib_only(self):
        src_path = os.path.join(_safe_env.ROOT, "researcher", "formats.py")
        with open(src_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=src_path)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    imported.add(node.module.split(".")[0])
        for mod in imported:
            self.assertIn(mod, sys.stdlib_module_names, f"Non-stdlib import found: {mod}")

    def test_02_strict_pr_isolation_zero_banned_terms(self):
        # Construct banned tokens dynamically so neither production nor test files contain literals
        banned = (
            "".join(("v", "y", "r", "a")),
            "".join(("editor", "_", "blue", "print")),
            "".join(("editor", "_", "con", "text")),
            "".join(("creator", "_", "coach", "ing")),
        )
        for rel_path in (("researcher", "formats.py"), ("tests", "test_formats.py")):
            path = os.path.join(_safe_env.ROOT, *rel_path)
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read().lower()
            for term in banned:
                self.assertNotIn(term, content, f"Forbidden term detected in {'/'.join(rel_path)}")

    def test_03_required_constants_and_schema(self):
        self.assertEqual(formats.DEFAULT_MAX_AGE_DAYS, 14)
        self.assertEqual(formats.MAX_ALLOWED_AGE_DAYS, 21)
        self.assertEqual(formats.FORMAT_MIN_VIEWS, 50_000)
        self.assertEqual(formats.MIN_SINGLE_CREATOR_EPISODES, 3)
        self.assertEqual(formats.MIN_CROSS_CREATOR_ACCOUNTS, 2)
        self.assertEqual(formats.SCHEMA, "formats/1")


class FingerprintTests(unittest.TestCase):
    def test_hook_patterns_visual_styles_and_duration_buckets(self):
        cases = [
            (
                {
                    "title": "3 mistakes killing your short-form retention",
                    "visual": "talking head",
                    "duration": 38,
                },
                "talking_head",
                "numbered_list",
                "talking_head_cam",
                "mid_26_55s",
                True,
                False,
            ),
            (
                {
                    "title": "Stop doing crunches: truth about losing belly fat",
                    "visual": "talking head",
                    "duration": 22,
                },
                "talking_head",
                "contrarian_callout",
                "talking_head_cam",
                "short_<=25s",
                True,
                False,
            ),
            (
                {
                    "title": "I built an AI workflow app that hit $12k in 30 days",
                    "visual": "screen recording or app demo",
                    "duration": 45,
                },
                "product_demo",
                "build_in_public_proof",
                "screen_ui_demo",
                "mid_26_55s",
                True,
                False,
            ),
            (
                {
                    "title": "Gym or home workout? Before/after 30 days",
                    "visual": "vlog or day in the life",
                    "duration": 62,
                },
                "ugc",
                "before_after_versus",
                "vlog_handheld",
                "long_56s+",
                True,
                False,
            ),
            (
                {
                    "title": "Editing 101: how to cut captions step by step tutorial",
                    "visual": None,
                    "duration": None,
                },
                "product_demo",
                "step_by_step_tutorial",
                "screen_ui_demo",
                "unknown",
                True,
                True,
            ),
            (
                {
                    "title": "15 mins home workout 4 rounds full body routine",
                    "visual": None,
                    "duration": 30,
                },
                "ugc",
                "guided_routine",
                "demo_in_action",
                "mid_26_55s",
                True,
                True,
            ),
            (
                {
                    "title": "Podcast episode 42 with guest on founder burnout",
                    "visual": "podcast or interview clip",
                    "duration": 48,
                },
                "viral_clip",
                "dialogue_clip",
                "dialogue_split",
                "mid_26_55s",
                True,
                False,
            ),
            (
                {
                    "title": "Day in my life shooting client coffee spots",
                    "visual": "vlog or day in the life",
                    "duration": 29,
                },
                "ugc",
                "direct_story",
                "vlog_handheld",
                "mid_26_55s",
                True,
                False,
            ),
        ]
        for item, exp_arch, exp_hook, exp_vis, exp_dur, exp_ver, exp_unver_txt in cases:
            fp = formats.extract_format_fingerprint(item)
            self.assertEqual(fp["archetype"], exp_arch, item["title"])
            self.assertEqual(fp["hook_pattern"], exp_hook, item["title"])
            self.assertEqual(fp["visual_style"], exp_vis, item["title"])
            self.assertEqual(fp["duration_bucket"], exp_dur, item["title"])
            self.assertEqual(fp["format_key"], f"{exp_arch}|{exp_hook}")
            self.assertEqual(fp["verified"], exp_ver, item["title"])
            self.assertEqual(fp["unverified_text"], exp_unver_txt, item["title"])
            self.assertTrue(fp["format_label"])

    def test_direct_story_never_used_without_vlm_visual(self):
        fp = formats.extract_format_fingerprint(
            {"title": "My honest review of this new travel backpack", "visual": None, "duration": 30}
        )
        self.assertIsNone(fp["hook_pattern"])
        self.assertFalse(fp["vlm_verified"])
        self.assertTrue(fp["unverified_text"])
        self.assertFalse(fp["verified"])

    def test_unverified_talking_head_and_clipping_slop_flagged(self):
        unver_th = formats.extract_format_fingerprint(
            {"title": "3 mistakes founders make when pitching investors", "visual": None, "duration": 40}
        )
        self.assertEqual(unver_th["archetype"], "talking_head")
        self.assertFalse(unver_th["verified"])
        self.assertTrue(unver_th["unverified_text"])

        slop = formats.extract_format_fingerprint(
            {
                "author": "DailyMovieClips",
                "title": "Insane movie scene sigma edit #movieclips",
                "visual": "edit or montage",
                "duration": 25,
            }
        )
        self.assertTrue(slop["excluded"])
        self.assertFalse(slop["verified"])


class ConsistencyScoreTests(unittest.TestCase):
    def test_erratic_oneoff_spike_is_crushed_and_rejected(self):
        res = formats.compute_consistency_score(
            [2_000, 3_000, 35_000_000, 4_000],
            [15_000, 15_000, 15_000, 15_000],
            [4, 8, 12, 16],
            30,
        )
        self.assertFalse(res["is_consistent_format"])
        self.assertEqual(res["hit_rate_50k"], 0.25)
        self.assertLess(res["median_views"], 50_000)
        self.assertGreater(res["log10_iqr"], 1.0)
        self.assertLessEqual(res["stability_score"], 0.15)
        self.assertLess(res["consistency_score"], 40.0)

    def test_consistent_series_is_accepted_with_high_score(self):
        res = formats.compute_consistency_score(
            [90_000, 120_000, 150_000, 185_000],
            [22_000, 22_000, 22_000, 22_000],
            [3, 6, 9, 11],
            30,
        )
        self.assertTrue(res["is_consistent_format"])
        self.assertEqual(res["hit_rate_50k"], 1.0)
        self.assertGreaterEqual(res["consistency_score"], 75.0)
        self.assertLess(res["log10_iqr"], 0.3)
        self.assertGreater(res["stability_score"], 0.70)
        self.assertGreater(res["follower_lift_score"], 0.75)

    def test_hard_gate_rejects_low_hit_rate_or_sub_50k_median(self):
        # 50% hit rate (< 60%) fails hard check even if two videos are huge
        low_hr = formats.compute_consistency_score(
            [20_000, 30_000, 200_000, 300_000],
            None,
            [5, 6, 7, 8],
            30,
        )
        self.assertFalse(low_hr["is_consistent_format"])

        # Recency decay check: fresh <= 10d scores 1.0, at max_age_days scores 0.3
        fresh = formats.compute_consistency_score([90_000, 100_000, 110_000], None, [5, 7, 9], 30)
        edge = formats.compute_consistency_score([90_000, 100_000, 110_000], None, [30, 30, 30], 30)
        self.assertEqual(fresh["recency_score"], 1.0)
        self.assertAlmostEqual(edge["recency_score"], 0.3, places=2)


class DiscoverFormatsTests(unittest.TestCase):
    def test_hard_recency_gate_rejects_august_60d_and_missing_published_at(self):
        # August 15, 2026 (~128 days before Dec 21, 2026)
        aug_ts = NOW_TS - 128 * DAY
        items = [
            _make_item("aug1", published_at=aug_ts, views=250_000),
            _make_item("old60", age_days=60, views=300_000),
            _make_item("old15", age_days=15, views=180_000),
            _make_item("nopub", published_at=None, views=200_000),
        ]
        res = formats.discover_formats(items, now_ts=NOW_TS, max_age_days=14)
        self.assertEqual(res["schema"], "formats/1")
        self.assertEqual(res["stats"]["input_items"], 4)
        self.assertEqual(res["stats"]["rejected_stale"], 4)
        self.assertEqual(res["stats"]["formats_found"], 0)
        self.assertEqual(res["formats"], [])

        # Hard cap at 21 days even if caller asks for 90 days
        res_capped = formats.discover_formats(
            [_make_item("d22", age_days=22, views=200_000)],
            now_ts=NOW_TS,
            max_age_days=90,
        )
        self.assertEqual(res_capped["max_age_days"], 21)
        self.assertEqual(res_capped["stats"]["rejected_stale"], 1)

    def test_rejects_clipping_slop_and_unverified_talking_head_before_clustering(self):
        items = [
            # 3 clipping slop items (would otherwise cluster!)
            _make_item(
                "slop1",
                author="HollywoodMovieClips",
                title="Best movie clip sigma edit #movieclips",
                text="insane scene edit",
                visual="edit or montage",
                views=500_000,
                age_days=3,
            ),
            _make_item(
                "slop2",
                author="HollywoodMovieClips",
                title="Top cinema scene edit #movieclips",
                text="insane scene edit",
                visual="edit or montage",
                views=450_000,
                age_days=5,
            ),
            _make_item(
                "slop3",
                author="HollywoodMovieClips",
                title="Viral anime edit #animeedit",
                text="insane scene edit",
                visual="edit or montage",
                views=600_000,
                age_days=7,
            ),
            # 3 unverified talking_head items (no VLM visual!)
            _make_item(
                "th1",
                author="biz_guru",
                title="3 mistakes destroying your sales calls",
                text="here are 3 mistakes killing your close rate",
                visual=None,
                views=140_000,
                age_days=2,
            ),
            _make_item(
                "th2",
                author="biz_guru",
                title="5 mistakes destroying your outreach",
                text="here are 5 mistakes killing your outreach",
                visual=None,
                views=160_000,
                age_days=4,
            ),
            _make_item(
                "th3",
                author="biz_guru",
                title="4 mistakes destroying your landing page",
                text="here are 4 mistakes killing your landing page",
                visual=None,
                views=180_000,
                age_days=6,
            ),
        ]
        res = formats.discover_formats(items, now_ts=NOW_TS)
        self.assertEqual(res["stats"]["rejected_slop"], 3)
        self.assertEqual(res["stats"]["rejected_unverified"], 3)
        self.assertEqual(res["stats"]["formats_found"], 0)

    def test_single_creator_series_accepted_and_erratic_spike_rejected(self):
        # Consistent single creator series: [90k, 120k, 150k, 185k]
        consistent = [
            _make_item(
                f"fit{i}",
                author="maya_fitness",
                title=f"15 min home workout {i + 2} rounds routine",
                text="Follow along home workout routine no equipment",
                visual="vlog or day in the life",
                views=v,
                followers=20_000,
                age_days=age,
                why_viral={"schema": "why_viral/1", "score": 8.4},
            )
            for i, (v, age) in enumerate(
                [(90_000, 14), (120_000, 10), (150_000, 6), (185_000, 2)]
            )
        ]
        # Erratic creator running a different format: [2k, 3k, 35M, 4k]
        erratic = [
            _make_item(
                f"err{i}",
                author="fluke_founder",
                title=f"I built an app workflow demo part {i}",
                text="building in public SaaS workflow demo",
                visual="screen recording or app demo",
                views=v,
                followers=10_000,
                age_days=age,
            )
            for i, (v, age) in enumerate(
                [(2_000, 12), (3_000, 9), (35_000_000, 5), (4_000, 3)]
            )
        ]

        res = formats.discover_formats(consistent + erratic, now_ts=NOW_TS)
        self.assertEqual(res["stats"]["formats_found"], 1)
        self.assertEqual(res["stats"]["single_creator_series"], 1)
        self.assertEqual(res["stats"]["cross_creator_formats"], 0)
        self.assertEqual(res["stats"]["rejected_below_50k"], 3)
        self.assertEqual(res["stats"]["rejected_erratic_or_oneoff"], 1)

        fmt = res["formats"][0]
        self.assertEqual(fmt["repeatability_mode"], "single_creator_series")
        self.assertEqual(fmt["format_key"], "ugc|guided_routine")
        self.assertEqual(fmt["format_label"], "Guided Home Workout Routine (UGC)")
        self.assertEqual(fmt["archetype"], "ugc")
        self.assertEqual(fmt["hook_pattern"], "guided_routine")
        self.assertGreaterEqual(fmt["consistency_score"], 75.0)
        self.assertEqual(fmt["hit_rate_50k"], 1.0)
        self.assertEqual(fmt["episode_count"], 4)
        self.assertEqual(fmt["winning_episodes_50k"], 4)
        self.assertEqual(fmt["creator_count"], 1)
        self.assertEqual(fmt["creators"], ["maya_fitness"])
        self.assertEqual(fmt["vlm_verified_count"], 4)
        self.assertEqual(fmt["newest_age_days"], 2.0)

        # Blueprint completeness
        bp = fmt["blueprint"]
        self.assertTrue(bp["hook_template"])
        self.assertTrue(bp["visual_structure"])
        self.assertIn("4/4", bp["why_repeatable"])

        # Examples sorted newest-first and contain all required keys
        ex = fmt["examples"]
        self.assertEqual(len(ex), 4)
        self.assertEqual([e["id"] for e in ex], ["fit3", "fit2", "fit1", "fit0"])
        required_ex_keys = {
            "id", "platform", "url", "author", "title", "thumbnail_url",
            "published_at", "age_days", "views", "author_followers",
            "views_to_followers", "format_verified_by", "verification_reason",
            "content_type", "numbers", "why_viral",
        }
        for e in ex:
            self.assertTrue(required_ex_keys.issubset(e.keys()))
            self.assertEqual(e["format_verified_by"], "vlm")
            self.assertEqual(e["content_type"], "ugc")

    def test_cross_creator_format_mode_and_hybrid_mode(self):
        # Cross-creator ONLY: 2 creators with 2 winning episodes each (neither has 3 alone!)
        cross_items = [
            _make_item(
                "cc1",
                author="dev_alice",
                platform="youtube",
                title="I built an AI workflow that made $14k in 30 days",
                text="Live screen demo of my automated SaaS workflow",
                visual="screen recording or app demo",
                views=110_000,
                followers=14_000,
                age_days=3,
            ),
            _make_item(
                "cc2",
                author="dev_alice",
                platform="tiktok",
                title="We built an internal AI workflow for $8k MRR",
                text="Watch the live app demo automation run in 30 seconds",
                visual="screen recording or app demo",
                views=95_000,
                followers=14_000,
                age_days=8,
            ),
            _make_item(
                "cc3",
                author="dev_bob",
                platform="instagram",
                title="I built a coding workflow hitting $20k in 2 weeks",
                text="Real screen UI app demo build in public",
                visual="screen recording or app demo",
                views=140_000,
                followers=25_000,
                age_days=5,
            ),
            _make_item(
                "cc4",
                author="dev_bob",
                platform="youtube",
                title="I built a solo founder workflow saving 10 hours",
                text="Live screen recording product workflow demo",
                visual="screen recording or app demo",
                views=125_000,
                followers=25_000,
                age_days=11,
            ),
        ]
        res = formats.discover_formats(cross_items, now_ts=NOW_TS)
        self.assertEqual(res["stats"]["formats_found"], 1)
        self.assertEqual(res["stats"]["cross_creator_formats"], 1)
        self.assertEqual(res["stats"]["single_creator_series"], 0)
        fmt = res["formats"][0]
        self.assertEqual(fmt["repeatability_mode"], "cross_creator_format")
        self.assertEqual(fmt["format_key"], "product_demo|build_in_public_proof")
        self.assertEqual(fmt["format_label"], "Build-in-Public Revenue / App Proof (Product Demo)")
        self.assertEqual(fmt["creator_count"], 2)
        self.assertEqual(fmt["platforms"], ["instagram", "tiktok", "youtube"])
        self.assertEqual(fmt["winning_episodes_50k"], 4)

        # Adding a 3rd episode for dev_alice upgrades cluster to hybrid_series_and_niche
        cross_items.append(
            _make_item(
                "cc5",
                author="dev_alice",
                platform="youtube",
                title="I built a no-code workflow hitting $18k MRR",
                text="Live screen recording app demo",
                visual="screen recording or app demo",
                views=165_000,
                followers=14_000,
                age_days=1,
            )
        )
        res_hybrid = formats.discover_formats(cross_items, now_ts=NOW_TS)
        self.assertEqual(res_hybrid["formats"][0]["repeatability_mode"], "hybrid_series_and_niche")
        self.assertEqual(res_hybrid["stats"]["single_creator_series"], 1)
        self.assertEqual(res_hybrid["stats"]["cross_creator_formats"], 1)

    def test_allow_text_inferred_false_enforces_vlm_only(self):
        text_only = [
            _make_item(
                f"t{i}",
                author="coach_sam",
                title=f"15 min home workout {i + 2} rounds routine",
                text="Follow along home workout routine",
                visual=None,
                views=110_000 + i * 15_000,
                age_days=3 + i,
            )
            for i in range(3)
        ]
        res_allowed = formats.discover_formats(text_only, now_ts=NOW_TS, allow_text_inferred=True)
        self.assertEqual(res_allowed["stats"]["formats_found"], 1)
        self.assertEqual(res_allowed["formats"][0]["vlm_verified_count"], 0)
        self.assertEqual(res_allowed["formats"][0]["examples"][0]["format_verified_by"], "text")

        res_strict = formats.discover_formats(text_only, now_ts=NOW_TS, allow_text_inferred=False)
        self.assertEqual(res_strict["stats"]["formats_found"], 0)
        self.assertEqual(res_strict["stats"]["rejected_unverified"], 3)

    def test_examples_capped_at_six_and_sub_50k_excluded_from_examples(self):
        # 7 winning episodes + 1 sub-50k miss (hit rate 7/8 = 0.875 >= 0.60)
        items = [
            _make_item(
                f"w{i}",
                author="maya_fitness",
                title=f"20 min home workout {i + 2} rounds routine",
                visual="vlog or day in the life",
                views=80_000 + i * 15_000,
                age_days=10 - i,
            )
            for i in range(7)
        ]
        # Tie on published_at with w6 (age_days=4), higher views should sort first on tie
        items.append(
            _make_item(
                "w_tie_high",
                author="maya_fitness",
                title="20 min home workout 9 rounds routine",
                visual="vlog or day in the life",
                views=500_000,
                age_days=4,
            )
        )
        # Miss below 50K counted in denominator, excluded from winning examples
        items.append(
            _make_item(
                "miss1",
                author="maya_fitness",
                title="20 min home workout 2 rounds routine",
                visual="vlog or day in the life",
                views=25_000,
                age_days=1,
            )
        )
        res = formats.discover_formats(items, now_ts=NOW_TS)
        self.assertEqual(res["stats"]["formats_found"], 1)
        fmt = res["formats"][0]
        self.assertEqual(fmt["episode_count"], 9)
        self.assertEqual(fmt["winning_episodes_50k"], 8)
        self.assertAlmostEqual(fmt["hit_rate_50k"], 8 / 9, places=3)
        self.assertEqual(len(fmt["examples"]), 6)
        self.assertEqual(fmt["examples"][0]["id"], "w_tie_high")
        self.assertNotIn("miss1", [e["id"] for e in fmt["examples"]])
        for e in fmt["examples"]:
            self.assertGreaterEqual(e["views"], 50_000)


class FormatRules(unittest.TestCase):
    """F1 to F4 of docs/INVARIANTS.md. The titles are written and labelled by hand, not taken from the word lists."""

    @PURE
    @given(topic=st.sampled_from(sorted(HANDS_ON_TITLES)), pick=st.integers(0, 9), tail=st.sampled_from(("", " #fyp", " \U0001f60d", " part two")),
           frames=st.integers(1, 6), duration=st.floats(6, 60), vote=st.sampled_from((None, "food", "travel")))
    def test_F1_topic_formats(self, topic, pick, tail, frames, duration, vote):
        title = HANDS_ON_TITLES[topic][pick % len(HANDS_ON_TITLES[topic])]
        it = _seen("v", title + tail, "demonstration or workout", frames=frames, duration=duration, creator_vertical=vote)
        got = formats.extract_format_fingerprint(it)
        self.assertEqual(got["archetype"], "ugc")
        want = topic if topic != "general" else vote  # the own words first, then what the creator usually posts
        if want:
            self.assertEqual((got["hook_pattern"], got["format_key"]), (f"hands_on_{want}", f"ugc|hands_on_{want}"))
            self.assertTrue(got["verified"])
        else:
            self.assertIsNone(got["hook_pattern"])
            self.assertFalse(got["verified"])
        unseen = formats.extract_format_fingerprint({k: x for k, x in dict(it, visual=None).items() if k != "desc"})
        self.assertNotIn("hands_on", str(unseen["hook_pattern"]))

    def test_hands_on_videos_of_three_makers_become_one_format_for_each_topic(self):
        items = [_seen(f"{topic}{i}", HANDS_ON_TITLES[topic][i % 2], "demonstration or workout", author=f"{topic}{i}", age_days=1 + i)
                 for topic in ("food", "home", "general") for i in range(4)]
        found = formats.discover_formats(items, now_ts=NOW_TS)["formats"]
        self.assertEqual({f["format_key"]: f["episode_count"] for f in found}, {"ugc|hands_on_food": 4, "ugc|hands_on_home": 4})
        for f in found:
            self.assertTrue(all(x["id"].startswith(f["format_key"].rsplit("_", 1)[1]) for x in f["examples"]))

    def test_a_hook_in_the_words_wins_over_the_topic(self):
        for title, hook in (("3 mistakes with chicken pasta", "numbered_list"), ("How to bake cookies", "step_by_step_tutorial"),
                            ("Stop doing this to your pasta", "contrarian_callout"), ("Kitchen before and after", "before_after_versus"),
                            ("20 min glute workout", "guided_routine")):
            got = formats.extract_format_fingerprint(_seen("v", title, "demonstration or workout"))
            self.assertEqual(got["hook_pattern"], hook, title)

    @PURE
    @given(visual=st.sampled_from(NO_CONVERSATION), title=st.sampled_from(CONVERSATION_TITLES), frames=st.integers(1, 6),
           text=st.sampled_from(("", "Full podcast on my channel", "Q&A with the host and guest")), speaker=st.sampled_from((None, True, False)),
           duration=st.floats(6, 90))
    def test_F2_frames_beat_words(self, visual, title, frames, text, speaker, duration):
        it = _seen("v", title, visual, frames=frames, text=text, duration=duration, speaker_on_camera=speaker)
        self.assertNotEqual(formats.extract_format_fingerprint(it)["hook_pattern"], "dialogue_clip")

    def test_F2_one_person_talking_to_the_camera_is_no_conversation(self):
        it = _seen("v", "I got ready for my interview", "talking head", speaker_on_camera=True, hook_visual_type="direct_camera_thesis")
        self.assertNotEqual(formats.extract_format_fingerprint(it)["hook_pattern"], "dialogue_clip")

    @PURE
    @given(recorded=st.sampled_from(RECORDED_TITLES), own=st.sampled_from(OWN_INTERVIEW_TITLES), tail=st.sampled_from(("", " #fyp", " \U0001f62d", " (part 2)")),
           frames=st.integers(1, 6), speaker=st.sampled_from((None, True)), hook=st.sampled_from((None, "direct_camera_thesis")),
           clip_length=st.floats(20, 60), own_length=st.floats(6, 90))
    def test_F2_talking_head_recorded_conversation_or_own_interview(self, recorded, own, tail, frames, speaker, hook, clip_length, own_length):
        kw = {"frames": frames, "speaker_on_camera": speaker, "hook_visual_type": hook}
        clip = formats.extract_format_fingerprint(_seen("v", recorded + tail, "talking head", duration=clip_length, **kw))
        self.assertEqual(clip["archetype"], "viral_clip", recorded + tail)
        mine = formats.extract_format_fingerprint(_seen("v", own + tail, "talking head", duration=own_length, **kw))
        self.assertNotEqual(mine["hook_pattern"], "dialogue_clip", own + tail)
        self.assertNotEqual(mine["archetype"], "viral_clip", own + tail)

    def test_a_conversation_in_the_frames_is_still_a_dialogue_clip(self):
        for visual in ("podcast or interview clip", "street interview"):
            for title in CONVERSATION_TITLES:
                got = formats.extract_format_fingerprint(_seen("v", title, visual))
                self.assertEqual(got["hook_pattern"], "dialogue_clip", (visual, title))

    @PURE
    @given(length=st.sampled_from(("", "4 min ", "10 minute ", "5-minute ", "30 sec ", "15 mins ", "My 2 min ", "1 hour ")),
           subject=st.sampled_from(("mascara", "morning", "skincare", "pasta", "budget", "bedtime", "laundry", "Notion", "evening", "coffee")),
           word=st.sampled_from(("", " routine", " routines", " ROUTINE")), visual=st.sampled_from(describe.VISUALS + [None]),
           text=st.sampled_from(("", "Do this every day", "Takes 4 min")))
    def test_F3_routine_means_exercise(self, length, subject, word, visual, text):
        it = _seen("v", f"{length}{subject}{word}", visual, text=text)
        self.assertNotEqual(formats.extract_format_fingerprint(it)["hook_pattern"], "guided_routine")

    def test_exercise_is_a_guided_routine_with_or_without_the_word(self):
        for title in ("20 min home workout", "Full body HIIT, no equipment", "10 minute abs routine", "Pilates for beginners", "Leg circuit at home"):
            got = formats.extract_format_fingerprint(_seen("v", title, "demonstration or workout"))
            self.assertEqual(got["hook_pattern"], "guided_routine", title)

    @PURE
    @given(visual=st.sampled_from(describe.VISUALS), title=st.sampled_from(ANY_HOOK), duration=st.sampled_from((12, 40, 75, None)),
           makers=st.integers(1, 4), views=st.integers(50_000, 2_000_000))
    def test_F4_film_advice_only(self, visual, title, duration, makers, views):
        items = [_seen(f"v{i}", title, visual, author=f"m{i % makers}", age_days=1 + i, duration=duration, views=views) for i in range(4)]
        for f in formats.discover_formats(items, now_ts=NOW_TS)["formats"]:
            for key in ("hook_template", "visual_structure"):
                self.assertTrue(f["blueprint"][key].strip())
                self.assertNotRegex(f["blueprint"][key], EDIT_WORDS)

    def test_every_format_that_can_be_found_gives_film_advice(self):
        """All pictures with all hooks and lengths, so no template is missed by chance."""
        seen = {}
        for visual in describe.VISUALS:
            for title in ANY_HOOK:
                items = [_seen(f"v{i}", title, visual, author=f"m{i}", age_days=1 + i, duration=(12, 40, 75)[i]) for i in range(3)]
                for f in formats.discover_formats(items, now_ts=NOW_TS)["formats"]:
                    seen[(visual, f["format_key"])] = f["blueprint"]
        self.assertGreaterEqual(len({key for _, key in seen}), 25)
        self.assertGreaterEqual(len({visual for visual, _ in seen}), 8)
        for where, plan in seen.items():
            for key in ("hook_template", "visual_structure"):
                self.assertNotRegex(plan[key], EDIT_WORDS, where)


class DiscoverFormatsFromDbTests(unittest.TestCase):
    def test_discover_formats_from_in_memory_sqlite_fixture(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(db_mod.SCHEMA)

        def insert_video(
            iid,
            *,
            platform="youtube",
            author="coach_a",
            followers=15_000,
            title="",
            text="",
            age_days=5,
            duration=36.0,
            views_by_run=((1, 40_000, 100), (2, 120_000, 200)),
            score_parts=None,
            desc_data=None,
            frames=4,
            thumb="https://cdn.example.com/thumb.jpg",
        ):
            pub = int(NOW_TS - age_days * DAY)
            conn.execute(
                "INSERT INTO items(id,kind,platform,url,title,text,author,author_followers,published_at,duration,extra,niches,first_seen,last_seen,last_run,enriched_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    iid,
                    "video",
                    platform,
                    f"https://example.com/{platform}/{iid}",
                    title,
                    text,
                    author,
                    followers,
                    pub,
                    duration,
                    json.dumps({"thumb": thumb}),
                    json.dumps(["fitness"]),
                    NOW_TS - 1000,
                    NOW_TS,
                    2,
                    NOW_TS,
                ),
            )
            for run_id, views, fetched_at in views_by_run:
                conn.execute(
                    "INSERT INTO snapshots(item_id,run_id,fetched_at,views,likes,comments,shares,saves,points,rank) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (iid, run_id, fetched_at, views, int(views * 0.05), 120, 45, 300, None, None),
                )
            if score_parts is not None:
                conn.execute(
                    "INSERT INTO scores(run_id,item_id,perf,parts) VALUES(?,?,?,?)",
                    (2, iid, 8.5, json.dumps(score_parts)),
                )
            if desc_data is not None:
                conn.execute(
                    "INSERT INTO descriptions(item_id,data,model,frames,created_at) VALUES(?,?,?,?,?)",
                    (iid, json.dumps(desc_data), "gemini-flash", frames, NOW_TS),
                )

        # 1. Valid VLM-verified talking_head numbered_list across 2 creators (4 episodes)
        #    Note: run 1 had <50k views, run 2 has >100k views -> proves latest snapshot is read!
        for idx, (auth, v2, age) in enumerate(
            [
                ("speaker_one", 110_000, 3),
                ("speaker_one", 145_000, 7),
                ("speaker_two", 130_000, 4),
                ("speaker_two", 160_000, 9),
            ]
        ):
            insert_video(
                f"yt:vlmth00000{idx}",
                author=auth,
                followers=20_000,
                title=f"3 mistakes ruining your video hooks part {idx}",
                text="Fix these 3 mistakes right now",
                age_days=age,
                views_by_run=((1, 12_000, NOW_TS - 2 * DAY), (2, v2, NOW_TS - 100)),
                score_parts={"outlier": 5.4, "views_to_followers": round(v2 / 20_000, 2)},
                desc_data={"visual": "talking head", "what_happens": "Speaker breaks down 3 hook mistakes"},
                frames=4,
            )

        # 2. Stale August item -> must be rejected as stale
        insert_video(
            "yt:staleaug001",
            author="speaker_one",
            title="3 mistakes ruining your retention",
            age_days=125,
            views_by_run=((2, 400_000, NOW_TS),),
            desc_data={"visual": "talking head"},
            frames=4,
        )

        # 3. Talking head with frames == 0 (no VLM frames seen!) -> must be rejected as unverified
        insert_video(
            "yt:noframes001",
            author="speaker_three",
            title="5 mistakes killing your growth",
            age_days=3,
            views_by_run=((2, 220_000, NOW_TS),),
            desc_data={"visual": "talking head"},
            frames=0,
        )

        # 4. Clipping slop item -> must be rejected as slop
        insert_video(
            "yt:slopclip001",
            author="MovieClipCentral",
            title="Best movie clip sigma edit #movieclips",
            age_days=2,
            views_by_run=((2, 900_000, NOW_TS),),
            desc_data={"visual": "edit or montage"},
            frames=4,
        )

        conn.commit()
        res = formats.discover_formats_from_db(conn, now_ts=NOW_TS, max_age_days=30)
        conn.close()

        self.assertEqual(res["schema"], "formats/1")
        self.assertEqual(res["stats"]["input_items"], 7)
        self.assertEqual(res["stats"]["rejected_stale"], 1)
        self.assertEqual(res["stats"]["rejected_unverified"], 1)
        self.assertEqual(res["stats"]["rejected_slop"], 1)
        self.assertEqual(res["stats"]["formats_found"], 1)
        self.assertEqual(res["stats"]["cross_creator_formats"], 1)

        fmt = res["formats"][0]
        self.assertEqual(fmt["format_key"], "talking_head|numbered_list")
        self.assertEqual(fmt["format_label"], "Numbered Framework / Mistakes Breakdown (Talking Head)")
        self.assertEqual(fmt["repeatability_mode"], "cross_creator_format")
        self.assertEqual(fmt["winning_episodes_50k"], 4)
        self.assertEqual(fmt["creator_count"], 2)
        self.assertEqual(fmt["vlm_verified_count"], 4)
        self.assertGreaterEqual(fmt["consistency_score"], 75.0)
        self.assertEqual(fmt["examples"][0]["views"], 110_000)  # newest (age 3d)
        self.assertEqual(fmt["examples"][0]["numbers"]["outlier"], 5.4)


if __name__ == "__main__":
    unittest.main()
