"""Comprehensive unit tests for `researcher.viral_ranker` and `tournament.algos`."""
from __future__ import annotations

import tests._safe_env  # noqa: F401: isolate environment before importing researcher

import json
import math
import os
import random
import re
import sys
import tempfile
import time
import unittest

# Ensure `tasks/1-research-engine` is on sys.path so `tournament.algos` imports cleanly
_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_ENGINE_ROOT = os.path.dirname(_TESTS_DIR)
_TASK_ROOT = os.path.dirname(_ENGINE_ROOT)
if _TASK_ROOT not in sys.path:
    sys.path.insert(0, _TASK_ROOT)

from researcher import viral_ranker as VR  # noqa: E402
try:
    from tournament import algos as ALGOS  # noqa: E402
except ImportError:
    ALGOS = None


def _spearman_rho(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n <= 1:
        return 1.0

    def _ranks(vals: list[float]) -> list[float]:
        indexed = sorted(enumerate(vals), key=lambda iv: iv[1])
        out = [0.0] * n
        for r, (idx, _) in enumerate(indexed):
            out[idx] = float(r)
        return out

    rx = _ranks(xs)
    ry = _ranks(ys)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((rx[i] - mx) * (ry[i] - my) for i in range(n))
    den = math.sqrt(sum((rx[i] - mx) ** 2 for i in range(n)) * sum((ry[i] - my) ** 2 for i in range(n)))
    return num / den if den > 0 else 0.0


def _make_synthetic_pairs(
    n_pairs: int = 80,
    seed: int = 42,
) -> tuple[list[dict[str, float]], list[dict[str, float]], list[str]]:
    """Generate separable synthetic hit/flop 28-feature dicts across all 4 archetypes."""
    rng = random.Random(seed)
    hits: list[dict[str, float]] = []
    flops: list[dict[str, float]] = []
    archs: list[str] = []

    pos_drivers = {
        "has_concrete_number",
        "contrarian_or_negation_hook",
        "fast_speech_start",
        "spoken_wpm_0_3s_norm",
        "duration_in_archetype_sweet_spot",
        "low_dead_air",
        "hook_motion_boost",
    }
    arch_specific = {
        "ugc": "ugc_pas_and_proof_score",
        "talking_head": "talking_head_thesis_density",
        "product_demo": "product_demo_use_case_clarity",
        "viral_clip": "viral_clip_cold_open_dialogue_score",
    }

    for i in range(n_pairs):
        arch = VR.TARGET_ARCHETYPES[i % len(VR.TARGET_ARCHETYPES)]
        h_feat: dict[str, float] = {}
        f_feat: dict[str, float] = {}
        for fname in VR.FEATURE_NAMES:
            if fname in pos_drivers or fname == arch_specific[arch]:
                h_feat[fname] = round(rng.uniform(0.65, 1.0), 4)
                f_feat[fname] = round(rng.uniform(0.0, 0.38), 4)
            elif fname == "generic_clickbait_penalty":
                h_feat[fname] = round(rng.uniform(0.0, 0.15), 4)
                f_feat[fname] = round(rng.uniform(0.55, 1.0), 4)
            else:
                h_feat[fname] = round(rng.uniform(0.2, 0.8), 4)
                f_feat[fname] = round(rng.uniform(0.2, 0.8), 4)
        hits.append(h_feat)
        flops.append(f_feat)
        archs.append(arch)
    return hits, flops, archs


class TestViralFeatureExtractor(unittest.TestCase):
    """Tests 1..14: 28-feature scale-safe multimodal extractor."""

    def test_01_exact_28_feature_names_and_order(self) -> None:
        self.assertEqual(len(VR.FEATURE_NAMES), 28)
        self.assertEqual(len(set(VR.FEATURE_NAMES)), 28)
        feats = VR.extract_viral_features({"title": "How I automated 3 workflows in 30 seconds"})
        self.assertEqual(tuple(feats.keys()), VR.FEATURE_NAMES)

    def test_02_empty_and_none_bundles_zero_nans_across_all_archetypes(self) -> None:
        for arch in VR.TARGET_ARCHETYPES:
            for bundle in ({}, None):
                feats = VR.extract_viral_features(bundle, archetype=arch)
                self.assertEqual(len(feats), 28)
                for k, v in feats.items():
                    self.assertIsInstance(v, float, msg=f"{arch}:{k}")
                    self.assertTrue(math.isfinite(v), msg=f"{arch}:{k} not finite")
                    self.assertGreaterEqual(v, 0.0, msg=f"{arch}:{k} < 0")
                    self.assertLessEqual(v, 1.0, msg=f"{arch}:{k} > 1")

    def test_03_hostile_nan_inf_bool_inputs_sanitized(self) -> None:
        hostile = {
            "title": None,
            "caption": 12345,
            "duration_s": float("nan"),
            "cuts_per_min": float("inf"),
            "hook_motion_ratio": float("-inf"),
            "time_to_first_word_sec": True,
            "wpm_0_3s": False,
            "pause_gaps_gt_350ms": "not_a_number",
            "signals": {"loudness_lufs": float("nan"), "silence_ratio": float("inf")},
        }
        for arch in VR.TARGET_ARCHETYPES:
            feats = VR.extract_viral_features(hostile, archetype=arch)
            for k, v in feats.items():
                self.assertTrue(math.isfinite(v), msg=f"NaN/Inf leaked in {k}")
                self.assertTrue(0.0 <= v <= 1.0, msg=f"Out of bounds in {k}: {v}")

    def test_04_partial_metadata_only_bundle(self) -> None:
        partial = {
            "title": "Why 90% of SaaS founders build the wrong onboarding flow",
            "duration_s": 34.0,
            "visual": "talking head",
        }
        feats = VR.extract_viral_features(partial, archetype="talking_head")
        self.assertEqual(feats["has_spoken_transcript"], 0.0)
        self.assertEqual(feats["title_optimal_len"], 1.0)
        self.assertEqual(feats["has_concrete_number"], 1.0)
        self.assertGreater(feats["contrarian_or_negation_hook"], 0.7)
        self.assertGreater(feats["curiosity_gap_marker"], 0.3)
        self.assertEqual(feats["duration_in_archetype_sweet_spot"], 1.0)

    def test_05_full_spoken_and_ffmpeg_multimodal_bundle(self) -> None:
        full = {
            "title": "Stop writing manual SQL migrations in production",
            "duration_s": 32.0,
            "visual": "screen recording or app demo",
            "words": [
                {"word": "Why", "start": 0.18, "end": 0.35},
                {"word": "do", "start": 0.36, "end": 0.48},
                {"word": "you", "start": 0.49, "end": 0.62},
                {"word": "still", "start": 0.64, "end": 0.88},
                {"word": "spend", "start": 0.90, "end": 1.15},
                {"word": "3", "start": 1.16, "end": 1.32},
                {"word": "hours", "start": 1.34, "end": 1.68},
                {"word": "fixing", "start": 1.70, "end": 2.05},
                {"word": "broken", "start": 2.08, "end": 2.45},
                {"word": "schemas?", "start": 2.46, "end": 2.88},
            ],
            "cuts_per_min": 28.0,
            "hook_motion_ratio": 1.42,
            "f0_std_semitones": 4.2,
            "rms_dynamic_range_db": 11.5,
            "leading_silence_sec": 0.12,
        }
        feats = VR.extract_viral_features(full, archetype="product_demo")
        self.assertEqual(feats["has_spoken_transcript"], 1.0)
        self.assertEqual(feats["fast_speech_start"], 1.0)
        self.assertGreater(feats["spoken_wpm_0_3s_norm"], 0.85)
        self.assertEqual(feats["spoken_number_0_5s"], 1.0)
        self.assertGreaterEqual(feats["spoken_question_or_tension_0_5s"], 0.8)
        self.assertEqual(feats["low_dead_air"], 1.0)
        self.assertEqual(feats["spoken_vs_title_complementarity"], 1.0)
        self.assertGreater(feats["hook_motion_boost"], 0.85)
        self.assertEqual(feats["zero_leading_silence"], 1.0)

    def test_06_lexical_experiential_use_case_and_comparison_markers(self) -> None:
        b = {
            "title": "I switched from Notion to automate my daily workflow in 30 seconds",
            "caption": "Better than manual spreadsheets when you setup automated sync",
        }
        feats = VR.extract_viral_features(b, archetype="product_demo")
        self.assertGreater(feats["first_person_experiential"], 0.7)
        self.assertGreater(feats["use_case_action_verb"], 0.7)
        self.assertGreater(feats["comparison_or_vs_marker"], 0.7)
        self.assertGreater(feats["second_person_you"], 0.4)

    def test_07_clickbait_penalty_distinguishes_spam_from_clean_acronyms(self) -> None:
        spam = {
            "title": "OMG THIS IS INSANE!!! WAIT FOR IT 😱🔥🚀💯 #fyp #viral #foryou #trending #crazy #blowup #omg",
        }
        clean = {
            "title": "How our B2B SaaS API cut LLM GPU latency by 42% on AWS",
        }
        f_spam = VR.extract_viral_features(spam, archetype="talking_head")
        f_clean = VR.extract_viral_features(clean, archetype="talking_head")
        self.assertGreater(f_spam["generic_clickbait_penalty"], 0.65)
        self.assertEqual(f_clean["generic_clickbait_penalty"], 0.0)

    def test_08_archetype_sweet_spot_boundaries(self) -> None:
        # ugc: 18-42s, viral_clip: 28-62s
        v_20s = {"title": "Quick test", "duration_s": 20.0}
        v_55s = {"title": "Deep moment", "duration_s": 55.0}
        self.assertEqual(VR.extract_viral_features(v_20s, "ugc")["duration_in_archetype_sweet_spot"], 1.0)
        self.assertLess(VR.extract_viral_features(v_20s, "viral_clip")["duration_in_archetype_sweet_spot"], 1.0)
        self.assertEqual(VR.extract_viral_features(v_55s, "viral_clip")["duration_in_archetype_sweet_spot"], 1.0)
        self.assertLess(VR.extract_viral_features(v_55s, "ugc")["duration_in_archetype_sweet_spot"], 0.6)

    def test_09_ugc_pas_and_proof_alignment(self) -> None:
        strong_ugc = {
            "title": "I struggled with afternoon burnout until I switched my $12 routine",
            "caption": "Honest results after 14 days finally fixed my energy problem",
            "visual": "vlog or day in the life",
            "duration_s": 28.0,
        }
        weak_ugc = {
            "title": "Hey guys welcome back to another corporate announcement!!!",
            "visual": "animation",
            "duration_s": 28.0,
        }
        self.assertGreater(
            VR.extract_viral_features(strong_ugc, "ugc")["ugc_pas_and_proof_score"],
            VR.extract_viral_features(weak_ugc, "ugc")["ugc_pas_and_proof_score"] + 0.45,
        )

    def test_10_talking_head_and_product_demo_structural_scores(self) -> None:
        th = {
            "title": "3 reasons most founders get pricing wrong in 2026",
            "caption": "Here's why you lose margin without a tiered framework",
            "visual": "talking head",
            "wpm_0_3s": 180.0,
            "transcript": "Three reasons you are underpricing your product right now.",
        }
        pd = {
            "title": "Automate invoice extraction in 30 seconds instead of 2 hours",
            "visual": "screen recording or app demo",
            "transcript": "Watch how we replace manual entry and build this workflow.",
        }
        self.assertGreater(VR.extract_viral_features(th, "talking_head")["talking_head_thesis_density"], 0.75)
        self.assertGreater(VR.extract_viral_features(pd, "product_demo")["product_demo_use_case_clarity"], 0.75)

    def test_11_viral_clip_cold_open_vs_preamble(self) -> None:
        cold_open = {
            "title": "Why nobody talks about the hidden trap in venture debt",
            "visual": "podcast or interview clip",
            "transcript": "\"And the crazy secret nobody tells founders is what happens in year three?\"",
            "f0_std_semitones": 4.8,
            "rms_dynamic_range_db": 12.0,
        }
        preamble = {
            "title": "Hey guys welcome back to episode one",
            "visual": "podcast or interview clip",
            "transcript": "Hey guys welcome back to the show today.",
        }
        self.assertGreater(
            VR.extract_viral_features(cold_open, "viral_clip")["viral_clip_cold_open_dialogue_score"],
            VR.extract_viral_features(preamble, "viral_clip")["viral_clip_cold_open_dialogue_score"] + 0.4,
        )

    def test_12_anti_leakage_redacts_social_proof_and_ignores_outcome_fields(self) -> None:
        leaked_a = {
            "title": "Thanks for 2.5M views! Part 3 went viral",
            "views": 9_999_999,
            "likes": 888_888,
            "outlier": 45.0,
        }
        clean_b = {
            "title": "!",
            "views": 10,
            "likes": 0,
            "outlier": 0.05,
        }
        fa = VR.extract_viral_features(leaked_a, "talking_head")
        self.assertEqual(fa["has_concrete_number"], 0.0)
        # Outcome fields must have zero effect when stripped/changed
        leaked_copy = dict(leaked_a, views=1, likes=0, outlier=0.01)
        self.assertEqual(fa, VR.extract_viral_features(leaked_copy, "talking_head"))
        _ = clean_b

    def test_13_spoken_verbatim_vs_complementary_hook(self) -> None:
        verbatim = {
            "title": "Stop making these three cold email mistakes today",
            "transcript": "Stop making these three cold email mistakes today",
        }
        complementary = {
            "title": "Stop making these three cold email mistakes today",
            "transcript": "Ninety percent of outbound replies die in the first sentence.",
        }
        self.assertLess(
            VR.extract_viral_features(verbatim)["spoken_vs_title_complementarity"],
            0.25,
        )
        self.assertGreater(
            VR.extract_viral_features(complementary)["spoken_vs_title_complementarity"],
            0.70,
        )

    def test_14_scale_latency_sub_millisecond_budget(self) -> None:
        sample = {
            "title": "How I automated 12 client reports in 45 seconds instead of 4 hours",
            "transcript": "Stop copying CSVs by hand every Monday morning.",
            "duration_s": 35.0,
            "time_to_first_word_sec": 0.25,
            "wpm_0_3s": 182.0,
            "cuts_per_min": 24.0,
            "hook_motion_ratio": 1.32,
        }
        t0 = time.perf_counter()
        for _ in range(100):
            VR.extract_viral_features(sample, "product_demo")
        elapsed_ms_per_call = ((time.perf_counter() - t0) * 1000.0) / 100.0
        self.assertLess(elapsed_ms_per_call, 2.0)


class TestPairwiseLinearAndStumpsRankers(unittest.TestCase):
    """Tests 15..26: PairwiseLinearRanker + GradientBoostedStumpsRanker + viral_weights.json."""

    def test_15_pairwise_linear_ranker_convergence_above_95_pct(self) -> None:
        hits, flops, archs = _make_synthetic_pairs(n_pairs=80, seed=7)
        ranker = VR.PairwiseLinearRanker()
        stats = ranker.fit_pairwise(hits, flops, archs, l2=1.0, lr=0.08, epochs=250)
        self.assertGreater(stats["train_accuracy"], 0.95)
        self.assertLess(stats["train_loss"], 0.20)

    def test_16_pairwise_linear_ranker_exact_antisymmetry(self) -> None:
        hits, flops, archs = _make_synthetic_pairs(n_pairs=40, seed=11)
        ranker = VR.PairwiseLinearRanker()
        ranker.fit_pairwise(hits, flops, archs, l2=1.0, lr=0.08, epochs=200)
        for i in range(20):
            arch = archs[i]
            p_ab = ranker.predict_pair_prob(hits[i], flops[i], arch)
            p_ba = ranker.predict_pair_prob(flops[i], hits[i], arch)
            self.assertAlmostEqual(p_ab + p_ba, 1.0, places=10)
            self.assertAlmostEqual(ranker.predict_pair_prob(hits[i], hits[i], arch), 0.5, places=10)

    def test_17_pairwise_linear_ranker_archetype_specific_deltas(self) -> None:
        rng = random.Random(99)
        hits, flops, archs = [], [], []
        # Make cuts_per_min_norm strongly positive in ugc, strongly negative in viral_clip
        for i in range(60):
            arch = "ugc" if i < 30 else "viral_clip"
            h = {k: rng.uniform(0.3, 0.5) for k in VR.FEATURE_NAMES}
            f = dict(h)
            if arch == "ugc":
                h["cuts_per_min_norm"] = 0.95
                f["cuts_per_min_norm"] = 0.05
            else:
                h["cuts_per_min_norm"] = 0.05
                f["cuts_per_min_norm"] = 0.95
            hits.append(h)
            flops.append(f)
            archs.append(arch)

        ranker = VR.PairwiseLinearRanker()
        stats = ranker.fit_pairwise(hits, flops, archs, l2=0.5, lr=0.12, epochs=250)
        self.assertGreater(stats["train_accuracy"], 0.95)
        self.assertGreater(ranker.feature_importances("ugc")["cuts_per_min_norm"], 0.5)
        self.assertLess(ranker.feature_importances("viral_clip")["cuts_per_min_norm"], -0.5)

    def test_18_pairwise_linear_feature_importances_signed_and_sorted(self) -> None:
        hits, flops, archs = _make_synthetic_pairs(n_pairs=60, seed=19)
        ranker = VR.PairwiseLinearRanker()
        ranker.fit_pairwise(hits, flops, archs)
        imps = ranker.feature_importances("talking_head")
        self.assertEqual(len(imps), 28)
        mags = [abs(v) for v in imps.values()]
        self.assertEqual(mags, sorted(mags, reverse=True))
        self.assertLess(imps["generic_clickbait_penalty"], 0.0)
        self.assertGreater(imps["fast_speech_start"], 0.0)

    def test_19_gradient_boosted_stumps_convergence_above_95_pct(self) -> None:
        hits, flops, archs = _make_synthetic_pairs(n_pairs=80, seed=23)
        stumps = VR.GradientBoostedStumpsRanker()
        stats = stumps.fit_pairwise(hits, flops, archs, l2=1.0, lr=0.08, epochs=150)
        self.assertGreater(stats["train_accuracy"], 0.95)
        self.assertGreater(len(stumps.trees), 5)

    def test_20_gradient_boosted_stumps_nonlinear_sweet_spot_capture(self) -> None:
        # Non-linear threshold: hit has cuts_per_min_norm > 0.62, flop <= 0.62 with noisy other features
        rng = random.Random(31)
        hits, flops = [], []
        for _ in range(60):
            base = {k: rng.uniform(0.2, 0.8) for k in VR.FEATURE_NAMES}
            h = dict(base, cuts_per_min_norm=rng.uniform(0.66, 0.98), fast_speech_start=rng.uniform(0.75, 1.0))
            f = dict(base, cuts_per_min_norm=rng.uniform(0.05, 0.58), fast_speech_start=rng.uniform(0.05, 0.45))
            hits.append(h)
            flops.append(f)
        stumps = VR.GradientBoostedStumpsRanker()
        stats = stumps.fit_pairwise(hits, flops, "ugc", l2=0.8, lr=0.10, epochs=120)
        self.assertGreater(stats["train_accuracy"], 0.96)

    def test_21_gradient_boosted_stumps_exact_antisymmetry(self) -> None:
        hits, flops, archs = _make_synthetic_pairs(n_pairs=40, seed=37)
        stumps = VR.GradientBoostedStumpsRanker()
        stumps.fit_pairwise(hits, flops, archs, l2=1.0, lr=0.08, epochs=100)
        for i in range(20):
            arch = archs[i]
            p_ab = stumps.predict_pair_prob(hits[i], flops[i], arch)
            p_ba = stumps.predict_pair_prob(flops[i], hits[i], arch)
            self.assertAlmostEqual(p_ab + p_ba, 1.0, places=10)
            self.assertAlmostEqual(stumps.predict_pair_prob(flops[i], flops[i], arch), 0.5, places=10)

    def test_22_gradient_boosted_stumps_feature_importances(self) -> None:
        hits, flops, archs = _make_synthetic_pairs(n_pairs=50, seed=41)
        stumps = VR.GradientBoostedStumpsRanker()
        stumps.fit_pairwise(hits, flops, archs, l2=1.0, lr=0.08, epochs=100)
        imps = stumps.feature_importances("product_demo")
        self.assertEqual(len(imps), 28)
        mags = [abs(v) for v in imps.values()]
        self.assertEqual(mags, sorted(mags, reverse=True))

    def test_23_weights_json_save_and_load_coexistence(self) -> None:
        hits, flops, archs = _make_synthetic_pairs(n_pairs=40, seed=53)
        lin = VR.PairwiseLinearRanker()
        lin.fit_pairwise(hits, flops, archs, epochs=120)
        stumps = VR.GradientBoostedStumpsRanker()
        stumps.fit_pairwise(hits, flops, archs, epochs=80)

        with tempfile.TemporaryDirectory() as tmpdir:
            wpath = os.path.join(tmpdir, "viral_weights.json")
            lin.save(wpath)
            stumps.save(wpath)

            lin_loaded = VR.PairwiseLinearRanker.load(wpath)
            stumps_loaded = VR.GradientBoostedStumpsRanker.load(wpath)

            self.assertAlmostEqual(
                lin.predict_pair_prob(hits[0], flops[0], archs[0]),
                lin_loaded.predict_pair_prob(hits[0], flops[0], archs[0]),
                places=4,
            )
            self.assertAlmostEqual(
                stumps.predict_pair_prob(hits[0], flops[0], archs[0]),
                stumps_loaded.predict_pair_prob(hits[0], flops[0], archs[0]),
                places=4,
            )

    def test_24_shipped_default_viral_weights_json_valid_and_calibrated(self) -> None:
        self.assertTrue(os.path.isfile(VR.DEFAULT_WEIGHTS_PATH))
        lin = VR.PairwiseLinearRanker.load(VR.DEFAULT_WEIGHTS_PATH)
        stumps = VR.GradientBoostedStumpsRanker.load(VR.DEFAULT_WEIGHTS_PATH)
        self.assertGreater(len(stumps.trees), 0)

        hit_bundle = {
            "title": "How I automated 14 hours of weekly bookkeeping in 45 seconds",
            "transcript": "Stop manually entering Stripe invoices every Friday afternoon.",
            "duration_s": 34.0,
            "time_to_first_word_sec": 0.2,
            "wpm_0_3s": 185.0,
            "pause_gaps_gt_350ms": 0,
            "cuts_per_min": 26.0,
            "hook_motion_ratio": 1.35,
            "visual": "screen recording or app demo",
        }
        flop_bundle = {
            "title": "INSANE NEW APP UPDATE!!! MUST WATCH 😱😱😱 #fyp #viral #foryou #tech #ai #app #wow",
            "transcript": "Hey guys welcome back to another video today.",
            "duration_s": 88.0,
            "time_to_first_word_sec": 2.6,
            "wpm_0_3s": 95.0,
            "pause_gaps_gt_350ms": 6,
            "cuts_per_min": 3.0,
            "hook_motion_ratio": 0.7,
        }
        for arch in VR.TARGET_ARCHETYPES:
            self.assertGreater(lin.predict_pair_prob(hit_bundle, flop_bundle, arch), 0.75)
            self.assertGreater(stumps.predict_pair_prob(hit_bundle, flop_bundle, arch), 0.60)

    def test_25_rankers_accept_raw_numeric_vectors_directly(self) -> None:
        v_hit = [0.8 if j != 9 else 0.0 for j in range(28)]
        v_flop = [0.2 if j != 9 else 0.9 for j in range(28)]
        lin = VR.PairwiseLinearRanker()
        lin.fit_pairwise([v_hit] * 12, [v_flop] * 12, "talking_head", epochs=80)
        self.assertGreater(lin.predict_pair_prob(v_hit, v_flop, "talking_head"), 0.90)

    def test_26_invalid_pair_lengths_raise_value_error(self) -> None:
        lin = VR.PairwiseLinearRanker()
        with self.assertRaises(ValueError):
            lin.fit_pairwise([], [])
        with self.assertRaises(ValueError):
            lin.fit_pairwise([{"title": "a"}], [{"title": "b"}, {"title": "c"}])


class TestSwapDebiasedVLMAndSoftElo(unittest.TestCase):
    """Tests 27..38: Dual-pass position-swap debiasing & Swiss Soft-Elo."""

    def test_27_pure_slot1_biased_llm_cancels_to_exact_0_50(self) -> None:
        # Biased judge ALWAYS declares VIDEO 1 winner with 0.84 confidence
        def always_slot1_llm(_prompt: str) -> str:
            return json.dumps({
                "winner": 1,
                "win_prob": 0.84,
                "decisive_dimension": "hook_tension",
                "why": "I always prefer whichever video is shown first",
            })

        va = {"title": "Video Alpha with 3 tactical tips", "duration_s": 30.0}
        vb = {"title": "Video Beta with 5 workflow steps", "duration_s": 32.0}

        res_dual = VR.compare_pair_vlm(va, vb, "talking_head", always_slot1_llm, dual_pass=True)
        self.assertAlmostEqual(res_dual["p_a_wins"], 0.50, places=12)
        self.assertFalse(res_dual["swap_consistent"])

        res_single = VR.compare_pair_vlm(va, vb, "talking_head", always_slot1_llm, dual_pass=False)
        self.assertAlmostEqual(res_single["p_a_wins"], 0.84, places=12)
        self.assertIsNone(res_single["swap_consistent"])

    def test_28_position_biased_quality_llm_satisfies_exact_swap_symmetry(self) -> None:
        # Mock LLM extracts latent score embedded in title `[Q=x.x]` PLUS +0.90 logit bias toward VIDEO 1!
        q_re = re.compile(r"=== VIDEO (\d) ===.*?\[Q=([+-]?\d+(?:\.\d+)?)\]", re.DOTALL)

        def biased_quality_llm(prompt: str) -> str:
            matches = {int(m.group(1)): float(m.group(2)) for m in q_re.finditer(prompt)}
            q1 = matches[1]
            q2 = matches[2]
            logit_1 = (q1 - q2) + 0.90  # heavy position-1 bias!
            p1 = VR._sigmoid(logit_1)
            winner = 1 if p1 >= 0.5 else 2
            wp = max(p1, 1.0 - p1)
            return json.dumps({
                "winner": winner,
                "win_prob": min(0.98, max(0.50, wp)),
                "decisive_dimension": "narrative_payoff",
                "why": "Quality plus slot bias",
            })

        va = {"title": "Candidate A [Q=2.2]", "duration_s": 30.0, "cuts_per_min": 22.0}
        vb = {"title": "Candidate B [Q=1.0]", "duration_s": 35.0, "cuts_per_min": 18.0}

        for include_telem in (False, True):
            res_ab = VR.compare_pair_vlm(
                va, vb, "product_demo", biased_quality_llm, include_telemetry=include_telem, dual_pass=True
            )
            res_ba = VR.compare_pair_vlm(
                vb, va, "product_demo", biased_quality_llm, include_telemetry=include_telem, dual_pass=True
            )
            self.assertAlmostEqual(res_ab["p_a_wins"], 1.0 - res_ba["p_a_wins"], places=12)
            self.assertEqual(res_ab["pred_winner"], "A")
            self.assertEqual(res_ba["pred_winner"], "B")

    def test_29_consistent_llm_marks_swap_consistent_true_for_winner_b(self) -> None:
        def prefer_beta_llm(prompt: str) -> str:
            idx_beta = prompt.find("SUPERIOR_BETA")
            idx_v2 = prompt.find("=== VIDEO 2 ===")
            beta_in_slot_1 = 0 <= idx_beta < idx_v2
            return json.dumps({
                "winner": 1 if beta_in_slot_1 else 2,
                "win_prob": 0.88,
                "decisive_dimension": "visual_proof",
                "why": "Beta shows immediate workflow proof",
            })

        va = {"title": "Weak Alpha"}
        vb = {"title": "SUPERIOR_BETA"}
        res = VR.compare_pair_vlm(va, vb, "ugc", prefer_beta_llm, dual_pass=True)
        self.assertTrue(res["swap_consistent"])
        self.assertEqual(res["pred_winner"], "B")
        self.assertAlmostEqual(res["p_a_wins"], 0.12, places=9)

    def test_30_submode_and_rubric_override_injected_into_prompt(self) -> None:
        seen_prompts: list[str] = []

        def spy_llm(prompt: str) -> dict:
            seen_prompts.append(prompt)
            return {"winner": 1, "win_prob": 0.70, "decisive_dimension": "visual_proof", "why": "ok"}

        VR.compare_pair_vlm(
            {"title": "A"},
            {"title": "B"},
            "product_demo",
            spy_llm,
            submode="before_after_pain_killer",
            include_telemetry=True,
            dual_pass=False,
            rubric_override="CUSTOM_AUTORESEARCH_SV6D_RUBRIC_V2",
        )
        self.assertEqual(len(seen_prompts), 1)
        self.assertIn("CUSTOM_AUTORESEARCH_SV6D_RUBRIC_V2", seen_prompts[0])
        self.assertIn("before_after_pain_killer", seen_prompts[0])
        self.assertIn("Objective Telemetry:", seen_prompts[0])
        self.assertIn("Algo 1 Tabular Prior:", seen_prompts[0])

    def test_31_malformed_llm_reply_graceful_tie_fallback(self) -> None:
        res = VR.compare_pair_vlm(
            {"title": "A"},
            {"title": "B"},
            "viral_clip",
            lambda _p: "NOT VALID JSON AT ALL",
            dual_pass=True,
        )
        self.assertAlmostEqual(res["p_a_wins"], 0.50, places=9)
        self.assertTrue(res["swap_consistent"])

    def test_32_soft_elo_recovers_12_item_latent_ranking_in_4_swiss_rounds(self) -> None:
        # Deterministic scrambled 12-video slate with true latent strengths -2.75 .. +2.75
        rng = random.Random(2026)
        latents = [-2.75 + 0.5 * k for k in range(12)]
        videos = [{"id": f"vid_{k:02d}", "latent": latents[k]} for k in range(12)]
        rng.shuffle(videos)

        call_counter = {"count": 0}

        def oracle_pair_prob(va: dict, vb: dict, _arch: str) -> float:
            call_counter["count"] += 1
            return VR._sigmoid(va["latent"] - vb["latent"])

        ranked = VR.rank_slate_soft_elo(videos, "talking_head", oracle_pair_prob, rounds=4)

        self.assertEqual(len(ranked), 12)
        # O(N * rounds / 2) = 12 * 4 / 2 = 24 calls (vs 66 all-pairs!)
        self.assertLessEqual(call_counter["count"], 24)
        self.assertGreaterEqual(call_counter["count"], 20)

        # Mean Elo centered at 1500.0
        mean_elo = sum(r["rating"] for r in ranked) / 12.0
        self.assertAlmostEqual(mean_elo, 1500.0, places=2)

        # Percentiles span 100.0 down to 0.0 monotonically
        self.assertAlmostEqual(ranked[0]["viral_percentile"], 100.0, places=2)
        self.assertAlmostEqual(ranked[-1]["viral_percentile"], 0.0, places=2)
        for idx in range(11):
            self.assertGreaterEqual(ranked[idx]["rating"], ranked[idx + 1]["rating"])
            self.assertGreater(ranked[idx]["viral_percentile"], ranked[idx + 1]["viral_percentile"])

        # Recover true latent ranking (Spearman rho >= 0.96, exact top & bottom)
        recovered_latents = [r["latent"] for r in ranked]
        rho = _spearman_rho(recovered_latents, sorted(latents, reverse=True))
        self.assertGreaterEqual(rho, 0.96)
        self.assertEqual(ranked[0]["id"], "vid_11")
        self.assertEqual(ranked[-1]["id"], "vid_00")

    def test_33_soft_elo_supports_2_arg_pair_fn_and_dict_returns(self) -> None:
        videos = [{"id": f"v{i}", "q": float(i)} for i in range(6)]
        ranked = VR.rank_slate_soft_elo(
            videos,
            "ugc",
            lambda a, b: {"p_a_wins": VR._sigmoid(a["q"] - b["q"])},
            rounds=3,
        )
        self.assertEqual(ranked[0]["id"], "v5")
        self.assertEqual(ranked[-1]["id"], "v0")

    def test_34_soft_elo_edge_cases_empty_single_and_odd_slate(self) -> None:
        self.assertEqual(VR.rank_slate_soft_elo([], "ugc", lambda a, b: 0.5), [])

        single = VR.rank_slate_soft_elo([{"id": "solo"}], "ugc", lambda a, b: 0.5)
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0]["rating"], 1500.0)
        self.assertEqual(single[0]["viral_percentile"], 100.0)

        odd_slate = [{"id": f"o{i}", "q": float(i)} for i in range(7)]
        odd_ranked = VR.rank_slate_soft_elo(
            odd_slate,
            "viral_clip",
            lambda a, b: VR._sigmoid(a["q"] - b["q"]),
            rounds=4,
        )
        self.assertEqual(len(odd_ranked), 7)
        self.assertAlmostEqual(sum(r["rating"] for r in odd_ranked) / 7.0, 1500.0, places=2)
        self.assertEqual(odd_ranked[0]["id"], "o6")


@unittest.skipIf(ALGOS is None, "standalone repo without external tournament harness")
class TestTournamentContenderAlgos(unittest.TestCase):
    """Tests 35..42: All 4 tournament contender wrappers in `tournament/algos.py`."""

    def setUp(self) -> None:
        self.hit_video = {
            "id": "vid_hit",
            "title": "Why 90% of AI agents fail in production (and the 3-step fix)",
            "transcript": "Stop shipping unconstrained tool loops without deterministic schema guards.",
            "duration_s": 36.0,
            "time_to_first_word_sec": 0.22,
            "wpm_0_3s": 182.0,
            "pause_gaps_gt_350ms": 0,
            "cuts_per_min": 24.0,
            "hook_motion_ratio": 1.38,
            "visual": "talking head",
        }
        self.flop_video = {
            "id": "vid_flop",
            "title": "INSANE AI UPDATE MUST WATCH!!! 😱🔥 #fyp #viral #ai #tech #crazy #wow #trending",
            "transcript": "Hey guys welcome back to my channel today we talk about AI.",
            "duration_s": 85.0,
            "time_to_first_word_sec": 2.4,
            "wpm_0_3s": 100.0,
            "pause_gaps_gt_350ms": 5,
            "cuts_per_min": 4.0,
            "hook_motion_ratio": 0.75,
            "visual": "talking head",
        }

    def test_35_uniform_interface_across_all_4_contenders(self) -> None:
        def mock_llm(prompt: str) -> str:
            if "20 standard 1-5 criteria" in prompt:
                return json.dumps({"total": 75 if "90% of AI agents" in prompt else 72})
            idx_hit = prompt.find("90% of AI agents")
            idx_v2 = prompt.find("=== VIDEO 2 ===")
            hit_first = 0 <= idx_hit < idx_v2
            return json.dumps({
                "winner": 1 if hit_first else 2,
                "win_prob": 0.82,
                "decisive_dimension": "hook_tension",
                "why": "Concrete contrarian hook beats generic hype",
            })

        contenders = [
            ALGOS.Algo0PointwiseBaseline(),
            ALGOS.Algo1ScaleFeatureRanker(),
            ALGOS.Algo2SwapDebiasedPairwiseVLM(),
            ALGOS.Algo3ArchetypeHybridSV6D(),
        ]
        pair = {"video_a": self.hit_video, "video_b": self.flop_video, "archetype": "talking_head"}

        for algo in contenders:
            out = algo.predict_pair(pair, llm_fn=mock_llm)
            self.assertIn("p_a_wins", out)
            self.assertIn("pred_winner", out)
            self.assertIn("swap_consistent", out)
            self.assertIn("why", out)
            self.assertTrue(0.0 <= out["p_a_wins"] <= 1.0)
            self.assertIn(out["pred_winner"], ("A", "B"))
            self.assertEqual(out["pred_winner"], "A", msg=f"{algo.name} failed clear hit")

            s_hit = algo.score_single(self.hit_video, "talking_head", llm_fn=mock_llm)
            s_flop = algo.score_single(self.flop_video, "talking_head", llm_fn=mock_llm)
            self.assertIsInstance(s_hit, float)
            self.assertGreater(s_hit, s_flop, msg=f"{algo.name} single score order")

    def test_36_algo0_demonstrates_pointwise_compression(self) -> None:
        # Typical LLM pointwise clustering around 75 vs 73 compresses win_prob near 0.54
        algo0 = ALGOS.Algo0PointwiseBaseline(temperature=10.0)
        res = algo0.predict_pair(
            {"a": {"title": "decent video alpha_marker"}, "b": {"title": "decent video beta_marker"}, "archetype": "ugc"},
            llm_fn=lambda p: {"total": 75 if "alpha_marker" in p else 73},
        )
        self.assertTrue(0.51 < res["p_a_wins"] < 0.57)
        self.assertTrue(res["swap_consistent"])

    def test_37_algo1_zero_llm_calls_and_exact_antisymmetry(self) -> None:
        def forbidden_llm(_p: str) -> str:
            raise AssertionError("Algo1 must make strictly $0 / 0 LLM calls!")

        algo1 = ALGOS.Algo1ScaleFeatureRanker()
        r_ab = algo1.predict_pair(
            {"slot_0": self.hit_video, "slot_1": self.flop_video, "archetype": "talking_head"},
            llm_fn=forbidden_llm,
        )
        r_ba = algo1.predict_pair(
            {"slot_0": self.flop_video, "slot_1": self.hit_video, "archetype": "talking_head"},
            llm_fn=forbidden_llm,
        )
        self.assertAlmostEqual(r_ab["p_a_wins"] + r_ba["p_a_wins"], 1.0, places=10)
        self.assertGreater(r_ab["p_a_wins"], 0.75)

    def test_38_algo1_trains_from_train_pairs_jsonl_and_saves_weights(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            jsonl_path = os.path.join(tmpdir, "train_pairs.jsonl")
            w_out = os.path.join(tmpdir, "trained_weights.json")
            with open(jsonl_path, "w", encoding="utf8") as f:
                for i in range(24):
                    arch = VR.TARGET_ARCHETYPES[i % 4]
                    row = {"hit": self.hit_video, "flop": self.flop_video, "archetype": arch}
                    f.write(json.dumps(row) + "\n")

            algo1 = ALGOS.Algo1ScaleFeatureRanker(train_pairs_path=jsonl_path)
            algo1.save_weights(w_out)
            self.assertTrue(os.path.isfile(w_out))

            reloaded = ALGOS.Algo1ScaleFeatureRanker(weights_path=w_out)
            res = reloaded.predict_pair({"video_a": self.hit_video, "video_b": self.flop_video, "archetype": "product_demo"})
            self.assertGreater(res["p_a_wins"], 0.90)

    def test_39_algo2_excludes_telemetry_from_prompt(self) -> None:
        prompts: list[str] = []

        def capture_llm(p: str) -> dict:
            prompts.append(p)
            return {"winner": 1, "win_prob": 0.65, "decisive_dimension": "hook_tension", "why": "test"}

        algo2 = ALGOS.Algo2SwapDebiasedPairwiseVLM()
        res = algo2.predict_pair({"video_a": self.hit_video, "video_b": self.flop_video, "archetype": "ugc"}, llm_fn=capture_llm)
        self.assertEqual(len(prompts), 2)
        for p in prompts:
            self.assertNotIn("Objective Telemetry:", p)
            self.assertNotIn("Algo 1 Tabular Prior:", p)
        # Position-biased constant winner=1 cancels to 0.50!
        self.assertAlmostEqual(res["p_a_wins"], 0.50, places=10)

    def test_40_algo3_hybrid_antisymmetry_and_rubric_config_mutation(self) -> None:
        def symmetric_vlm(prompt: str) -> dict:
            idx_hit = prompt.find("90% of AI agents")
            idx_v2 = prompt.find("=== VIDEO 2 ===")
            hit_first = 0 <= idx_hit < idx_v2
            return {
                "winner": 1 if hit_first else 2,
                "win_prob": 0.80,
                "decisive_dimension": "hook_tension",
                "why": "Strong contrarian hook",
            }

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "rubric_config.json")
            mutated_cfg = {
                "calibration": {"talking_head": {"alpha": 0.55, "beta": 0.85}},
                "rubric_overrides": {"talking_head": "MUTATED_SV6D_TALKING_HEAD_PROMPT"},
            }
            with open(cfg_path, "w", encoding="utf8") as f:
                json.dump(mutated_cfg, f)

            algo3 = ALGOS.Algo3ArchetypeHybridSV6D(rubric_config=cfg_path)
            r_ab = algo3.predict_pair(
                {"video_a": self.hit_video, "video_b": self.flop_video, "archetype": "talking_head"},
                llm_fn=symmetric_vlm,
            )
            r_ba = algo3.predict_pair(
                {"video_a": self.flop_video, "video_b": self.hit_video, "archetype": "talking_head"},
                llm_fn=symmetric_vlm,
            )
            self.assertAlmostEqual(r_ab["p_a_wins"] + r_ba["p_a_wins"], 1.0, places=10)
            self.assertGreater(r_ab["p_a_wins"], 0.80)
            self.assertTrue(r_ab["swap_consistent"])

    def test_41_algo3_fit_calibration_updates_per_archetype_weights(self) -> None:
        algo3 = ALGOS.Algo3ArchetypeHybridSV6D()
        p1 = [0.78, 0.82, 0.74, 0.85, 0.79, 0.81, 0.77, 0.84]
        pv = [0.84, 0.88, 0.79, 0.90, 0.83, 0.86, 0.80, 0.89]
        archs = ["ugc", "talking_head", "product_demo", "viral_clip"] * 2
        learned = algo3.fit_calibration(p1, pv, archs, epochs=120)
        for arch in VR.TARGET_ARCHETYPES:
            self.assertGreater(learned[arch]["alpha"], 0.0)
            self.assertGreater(learned[arch]["beta"], 0.0)

    def test_42_blind_pack_video_A_video_B_and_speech_metrics_compatibility(self) -> None:
        blind_pair = {
            "pair_id": "pair_001",
            "archetype": "product_demo",
            "winner": "A",
            "video_A": {
                "blind_id": "vid_aaa111",
                "archetype": "product_demo",
                "cleaned_title": "Automate 15 client reports in 30 seconds instead of 3 hours",
                "cleaned_caption": "Live workflow setup step by step",
                "duration_s": 34.0,
                "visual_desc": {"visual": "screen recording or app demo", "hook_quote": "Stop manual CSVs"},
                "has_transcript": True,
                "spoken_transcript": {
                    "hook_0_3s_text": "Why spend three hours copying spreadsheets every Monday?",
                    "hook_0_5s_text": "Why spend three hours copying spreadsheets every Monday morning?",
                },
                "speech_metrics": {"time_to_first_word_sec": 0.14, "wpm_0_3s": 185.0, "word_count_total": 105},
            },
            "video_B": {
                "blind_id": "vid_bbb222",
                "archetype": "product_demo",
                "cleaned_title": "INSANE UPDATE MUST WATCH!!!",
                "cleaned_caption": "Wait for it",
                "duration_s": 84.0,
                "visual_desc": None,
                "has_transcript": False,
                "spoken_transcript": None,
                "speech_metrics": None,
            },
        }
        feats_a = VR.extract_viral_features(blind_pair["video_A"], "product_demo")
        self.assertEqual(feats_a["has_spoken_transcript"], 1.0)
        self.assertEqual(feats_a["fast_speech_start"], 1.0)
        self.assertGreater(feats_a["product_demo_use_case_clarity"], 0.75)

        algo1 = ALGOS.Algo1ScaleFeatureRanker()
        algo1.fit_pairs([blind_pair] * 10, epochs=60)
        pred = algo1.predict_pair(blind_pair)
        self.assertEqual(pred["pred_winner"], "A")
        self.assertGreater(pred["p_a_wins"], 0.85)


if __name__ == "__main__":
    unittest.main()
