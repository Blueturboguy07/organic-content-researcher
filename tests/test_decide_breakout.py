"""Unit tests for small-creator breakout and editor-anchor priority functions in researcher/decide.py."""
import os
import sys

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_ENGINE_ROOT = os.path.dirname(_TESTS_DIR)
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import copy
import unittest

from researcher import decide  # noqa: E402


def _video(
    vid="ig:1",
    author="nano_creator",
    views=24_000,
    author_followers=3_500,
    age_days=5.0,
    baseline_n=0,
    kind="video",
    **extra,
):
    d = {
        "id": vid,
        "platform": "instagram",
        "url": f"https://instagram.com/reel/{vid.split(':')[-1]}",
        "author": author,
        "views": views,
        "author_followers": author_followers,
        "age_days": age_days,
        "baseline_n": baseline_n,
        "kind": kind,
    }
    d.update(extra)
    return d


class CreatorBaselinePriorityTests(unittest.TestCase):
    def test_ineligible_inputs_return_zero_or_less(self):
        self.assertLessEqual(decide.creator_baseline_priority(None), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority("not-a-dict"), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(kind="photo")), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(kind="carousel")), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(views=999)), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(views=None)), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(views=True)), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(views=float("nan"))), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(age_days=60.1)), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(baseline_n=5)), 0.0)
        self.assertLessEqual(decide.creator_baseline_priority(_video(baseline_n=12)), 0.0)

    def test_eligible_boundaries_return_positive(self):
        v_min_views = _video(views=1000, age_days=21, baseline_n=4)
        self.assertGreater(decide.creator_baseline_priority(v_min_views), 0.0)
        # Just past the 21 day hard cap there is no reason to pay for a baseline
        self.assertLessEqual(decide.creator_baseline_priority(_video(views=1000, age_days=21.1, baseline_n=4)), 0.0)

        v_no_kind = _video()
        v_no_kind.pop("kind")
        self.assertGreater(decide.creator_baseline_priority(v_no_kind), 0.0)

        v_none_age = _video(age_days=None)
        self.assertGreater(decide.creator_baseline_priority(v_none_age), 0.0)

        # Raw provider shape with views nested inside metrics
        raw_provider_item = {
            "id": "ig:raw",
            "kind": "video",
            "author": "small_fit",
            "author_followers": 3_000,
            "metrics": {"views": 18_000},
        }
        self.assertGreater(decide.creator_baseline_priority(raw_provider_item), 0.0)

    def test_small_creator_breakout_crushes_macro_celebrity_coasting(self):
        # 3,500 followers getting 24,000 views = 6.86x breakout
        nano_breakout = _video(vid="ig:nano", author="fast_nano", views=24_000, author_followers=3_500)
        # 800k followers getting 90k views = 0.11x celebrity coasting flop
        macro_flop = _video(vid="ig:macro", author="big_celeb", views=90_000, author_followers=800_000)

        p_nano = decide.creator_baseline_priority(nano_breakout)
        p_macro = decide.creator_baseline_priority(macro_flop)
        self.assertGreater(p_nano, 0.0)
        self.assertGreater(p_macro, 0.0)
        self.assertGreater(p_nano, p_macro * 10.0)

    def test_micro_breakout_and_vtf_monotonicity(self):
        micro_2x = _video(views=40_000, author_followers=20_000)
        micro_8x = _video(views=160_000, author_followers=20_000)
        nano_6x = _video(views=24_000, author_followers=4_000)
        mid_flat = _video(views=150_000, author_followers=200_000)

        self.assertGreater(
            decide.creator_baseline_priority(micro_8x),
            decide.creator_baseline_priority(micro_2x),
        )
        self.assertGreater(
            decide.creator_baseline_priority(nano_6x),
            decide.creator_baseline_priority(mid_flat),
        )

    def test_macro_coasting_penalty_below_half_followers(self):
        # 800k followers: 350k views (0.4375x < 0.5) vs 450k views (0.5625x >= 0.5)
        coasting = _video(views=350_000, author_followers=800_000)
        healthy = _video(views=450_000, author_followers=800_000)

        p_coast = decide.creator_baseline_priority(coasting)
        p_healthy = decide.creator_baseline_priority(healthy)
        self.assertGreater(p_healthy, p_coast * 3.0)

    def test_judgement_relevance_multiplier_and_off_niche_cutoff(self):
        v = _video(views=24_000, author_followers=3_500)
        p_unjudged = decide.creator_baseline_priority(v, None)
        p_rel4 = decide.creator_baseline_priority(v, {"relevance": 4, "sure": 0.9})
        p_rel5 = decide.creator_baseline_priority(v, {"relevance": 5, "sure": 0.9})
        p_rel3 = decide.creator_baseline_priority(v, {"relevance": 3, "sure": 0.9})
        p_rel2 = decide.creator_baseline_priority(v, {"relevance": 2, "sure": 0.9})
        p_rel1 = decide.creator_baseline_priority(v, {"relevance": 1, "sure": 0.9})
        p_rel0 = decide.creator_baseline_priority(v, {"relevance": 0, "sure": 0.9})

        self.assertAlmostEqual(p_rel4, p_unjudged * 2.0, places=5)
        self.assertAlmostEqual(p_rel5, p_unjudged * 2.0, places=5)
        self.assertGreater(p_rel4, p_rel3)
        self.assertGreater(p_rel3, p_unjudged)
        self.assertGreater(p_unjudged, p_rel2)
        self.assertEqual(p_rel1, 0.0)
        self.assertEqual(p_rel0, 0.0)

    def test_unknown_followers_graceful_scoring(self):
        fresh_hi = _video(views=100_000, author_followers=None, age_days=2.0)
        fresh_lo = _video(views=5_000, author_followers=None, age_days=2.0)
        stale_hi = _video(views=100_000, author_followers=None, age_days=50.0)
        tiny_followers = _video(views=100_000, author_followers=50, age_days=2.0)
        macro_flop = _video(views=90_000, author_followers=800_000, age_days=2.0)
        nano_breakout = _video(views=24_000, author_followers=3_500, age_days=2.0)

        p_fresh_hi = decide.creator_baseline_priority(fresh_hi)
        p_fresh_lo = decide.creator_baseline_priority(fresh_lo)
        p_stale_hi = decide.creator_baseline_priority(stale_hi)
        p_tiny = decide.creator_baseline_priority(tiny_followers)

        self.assertGreater(p_fresh_hi, p_fresh_lo)
        self.assertGreater(p_fresh_hi, p_stale_hi)
        # Followers < 100 treated like unknown followers so tiny accounts don't blow up vtf
        self.assertEqual(p_tiny, p_fresh_hi)
        # Confirmed nano breakout beats unknown-follower, which beats macro celebrity flop
        self.assertGreater(decide.creator_baseline_priority(nano_breakout), p_fresh_hi)
        self.assertGreater(p_fresh_lo, decide.creator_baseline_priority(macro_flop))

    def test_pure_deterministic_no_mutation(self):
        v = _video(views=24_000, author_followers=3_500)
        j = {"relevance": 5, "sure": 0.9}
        v_copy, j_copy = copy.deepcopy(v), copy.deepcopy(j)
        p1 = decide.creator_baseline_priority(v, j)
        p2 = decide.creator_baseline_priority(v, j)
        self.assertEqual(p1, p2)
        self.assertEqual(v, v_copy)
        self.assertEqual(j, j_copy)


class SelectCreatorsForBaselineTests(unittest.TestCase):
    def test_nano_creator_beats_celebrity_and_off_topic_skipped(self):
        videos = [
            _video(vid="ig:celeb", author="@MegaCeleb", views=60_000, author_followers=800_000, age_days=3),
            _video(vid="ig:offtopic", author="@ViralOffTopic", views=50_000, author_followers=3_000, age_days=2),
            _video(vid="ig:nano", author="@BusyDadNano", views=22_000, author_followers=4_000, age_days=3),
            _video(vid="ig:micro", author="CoachMicro", views=75_000, author_followers=25_000, age_days=4),
        ]
        judgements = {
            "ig:celeb": {"relevance": 4, "sure": 0.9},
            "ig:offtopic": {"relevance": 1, "sure": 0.95},
            "ig:nano": {"relevance": 5, "sure": 0.9},
            "ig:micro": {"relevance": 4, "sure": 0.85},
        }
        chosen = decide.select_creators_for_baseline(videos, judgements=judgements, max_creators=3)
        self.assertEqual(chosen[0], "BusyDadNano")
        self.assertNotIn("ViralOffTopic", chosen)
        self.assertEqual(chosen, ["BusyDadNano", "CoachMicro", "MegaCeleb"])

    def test_groups_by_normalized_author_and_picks_best_video(self):
        videos = [
            # Same author with one off-topic video and one breakout video
            _video(vid="ig:a1", author="@AliceFit", views=5_000, author_followers=4_000),
            _video(vid="ig:a2", author="alicefit", views=30_000, author_followers=4_000),
            _video(vid="ig:b1", author="@BobFit", views=15_000, author_followers=4_000),
        ]
        judgements = {
            "ig:a1": {"relevance": 1, "sure": 0.9},
            "ig:a2": {"relevance": 5, "sure": 0.9},
            "ig:b1": {"relevance": 5, "sure": 0.9},
        }
        chosen = decide.select_creators_for_baseline(videos, judgements=judgements, max_creators=3)
        self.assertEqual(chosen, ["alicefit", "BobFit"])

    def test_excludes_already_baselined_and_baseline_n_ge_5(self):
        videos = [
            _video(vid="ig:1", author="@DoneAlready", views=40_000, author_followers=4_000),
            _video(vid="ig:2", author="@HasBaseline", views=50_000, author_followers=4_000, baseline_n=5),
            # Second video for HasBaseline has baseline_n=0, should still exclude the author!
            _video(vid="ig:2b", author="hasbaseline", views=60_000, author_followers=4_000, baseline_n=0),
            _video(vid="ig:3", author="@FreshNano", views=25_000, author_followers=4_000, baseline_n=2),
            _video(vid="ig:4", author="   @   ", views=90_000, author_followers=4_000),
        ]
        chosen = decide.select_creators_for_baseline(
            videos,
            already_baselined={"donealready"},
            max_creators=3,
        )
        self.assertEqual(chosen, ["FreshNano"])

    def test_deterministic_tie_breaking_and_max_creators_cap(self):
        v_z = _video(vid="ig:z", author="ZetaCreator", views=20_000, author_followers=4_000, age_days=5)
        v_a = _video(vid="ig:a", author="AlphaCreator", views=20_000, author_followers=4_000, age_days=5)
        v_m = _video(vid="ig:m", author="MidCreator", views=20_000, author_followers=4_000, age_days=5)

        chosen_1 = decide.select_creators_for_baseline([v_z, v_a, v_m], max_creators=2)
        chosen_2 = decide.select_creators_for_baseline([v_m, v_z, v_a], max_creators=2)
        self.assertEqual(chosen_1, ["AlphaCreator", "MidCreator"])
        self.assertEqual(chosen_1, chosen_2)
        self.assertEqual(decide.select_creators_for_baseline([v_a], max_creators=0), [])
        self.assertEqual(decide.select_creators_for_baseline([], max_creators=3), [])


class ReferenceEditorPriorityTests(unittest.TestCase):
    def _ref(
        self,
        *,
        views=75_000,
        author_followers=6_000,
        outlier=5.0,
        archetype_outlier=None,
        views_to_followers=None,
        small_creator_breakout=None,
        relevance=5,
        archetype="ugc",
    ):
        nums = {
            "views": views,
            "author_followers": author_followers,
            "outlier": outlier,
        }
        if archetype_outlier is not None:
            nums["archetype_outlier"] = archetype_outlier
        if views_to_followers is not None:
            nums["views_to_followers"] = views_to_followers
        if small_creator_breakout is not None:
            nums["small_creator_breakout"] = small_creator_breakout
        return {
            "id": "ig:ref1",
            "platform": "instagram",
            "content_type": archetype,
            "numbers": nums,
            "reason": {"relevance": relevance},
        }

    def test_small_creator_breakout_beats_macro_celebrity(self):
        nano_ref = self._ref(
            views=85_000,
            author_followers=7_500,
            outlier=5.5,
            archetype_outlier=6.0,
            small_creator_breakout=True,
            relevance=5,
            archetype="talking_head",
        )
        tiny_views_ref = self._ref(
            views=6_000,
            author_followers=800,
            outlier=8.0,
            archetype_outlier=8.0,
            small_creator_breakout=True,
            relevance=5,
            archetype="talking_head",
        )
        macro_ref = self._ref(
            views=600_000,
            author_followers=1_200_000,
            outlier=3.0,
            small_creator_breakout=False,
            relevance=5,
            archetype="talking_head",
        )
        macro_viral = self._ref(
            views=3_000_000,
            author_followers=1_000_000,
            outlier=5.0,
            small_creator_breakout=False,
            relevance=5,
            archetype="talking_head",
        )

        p_nano = decide.reference_editor_priority(nano_ref)
        p_tiny = decide.reference_editor_priority(tiny_views_ref)
        p_macro = decide.reference_editor_priority(macro_ref)
        p_macro_viral = decide.reference_editor_priority(macro_viral)
        self.assertGreater(p_nano, p_macro * 5.0)
        self.assertGreater(p_nano, p_macro_viral * 2.0)
        self.assertGreater(p_nano, p_tiny * 3.0)

    def test_archetype_weights_ordering_and_ratios(self):
        p_ugc = decide.reference_editor_priority(self._ref(archetype="ugc"))
        p_th = decide.reference_editor_priority(self._ref(archetype="talking_head"))
        p_demo = decide.reference_editor_priority(self._ref(archetype="product_demo"))
        p_clip = decide.reference_editor_priority(self._ref(archetype="viral_clip"))

        self.assertAlmostEqual(p_ugc, p_th, places=6)
        self.assertAlmostEqual(p_demo / p_ugc, 0.95, places=5)
        self.assertAlmostEqual(p_clip / p_ugc, 0.80, places=5)
        self.assertGreater(p_ugc, p_demo)
        self.assertGreater(p_demo, p_clip)

    def test_relevance_multiplier_scaling(self):
        p_rel5 = decide.reference_editor_priority(self._ref(relevance=5))
        p_rel4 = decide.reference_editor_priority(self._ref(relevance=4))
        p_rel3 = decide.reference_editor_priority(self._ref(relevance=3))
        p_rel0 = decide.reference_editor_priority(self._ref(relevance=0))

        self.assertAlmostEqual(p_rel4 / p_rel5, 4.0 / 5.0, places=5)
        self.assertGreater(p_rel5, p_rel4)
        self.assertGreater(p_rel4, p_rel3)
        self.assertEqual(p_rel0, 0.0)

    def test_archetype_outlier_and_explicit_breakout_boost(self):
        base = self._ref(outlier=4.0, archetype_outlier=None, small_creator_breakout=False)
        with_breakout = self._ref(outlier=4.0, archetype_outlier=None, small_creator_breakout=True)
        with_arch_out = self._ref(outlier=4.0, archetype_outlier=6.0, small_creator_breakout=True)

        p_base = decide.reference_editor_priority(base)
        p_break = decide.reference_editor_priority(with_breakout)
        p_arch = decide.reference_editor_priority(with_arch_out)
        self.assertGreater(p_break, p_base)
        self.assertGreater(p_arch, p_break)

    def test_supports_flat_video_dict_and_invalid_inputs(self):
        flat_video = {
            "id": "tt:42",
            "views": 85_000,
            "author_followers": 8_000,
            "views_to_followers": 10.625,
            "outlier": 5.2,
            "archetype_outlier": 6.4,
            "small_creator_breakout": True,
            "relevance": 5,
            "archetype": "ugc",
        }
        p_flat = decide.reference_editor_priority(flat_video)
        self.assertGreater(p_flat, 5.0)
        self.assertEqual(decide.reference_editor_priority(None), 0.0)
        self.assertEqual(decide.reference_editor_priority("bad"), 0.0)


if __name__ == "__main__":
    unittest.main()
