"""Unit tests for researcher.archetypes and docs/SCALE_AND_ARCHETYPES.md."""
import ast
import atexit
import math
import os
import shutil
import sys
import tempfile
import unittest

_ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

from tests import _safe_env  # noqa: F401

_MOD_TMP = tempfile.mkdtemp(prefix="archetypes_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ.setdefault("OCR_DB", os.path.join(_MOD_TMP, "archetypes.sqlite"))

from researcher import archetypes, describe  # noqa: E402


class BuiltForScalePurityTests(unittest.TestCase):
    def test_01_archetypes_uses_pure_python_stdlib_only(self):
        src_path = os.path.join(_safe_env.ROOT, "researcher", "archetypes.py")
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
        forbidden = {
            "torch", "whisperx", "cv2", "mediapipe", "insightface",
            "paddleocr", "paddle", "lightgbm", "catboost", "librosa",
            "opensmile", "scenedetect", "numpy", "scipy", "sklearn",
        }
        self.assertEqual(imported & forbidden, set())
        for mod in imported:
            self.assertIn(mod, sys.stdlib_module_names, f"Non-stdlib import found: {mod}")

    def test_02_scale_and_archetypes_doc_covers_owner_mandates(self):
        doc_path = os.path.join(_safe_env.ROOT, "docs", "SCALE_AND_ARCHETYPES.md")
        self.assertTrue(os.path.isfile(doc_path))
        with open(doc_path, "r", encoding="utf-8") as fh:
            doc = fh.read()
        for required_term in (
            "iPhone Mirroring",
            "burner phones",
            "Mac mini compute nodes",
            "PyTorch",
            "WhisperX",
            "OpenCV",
            "MediaPipe",
            "InsightFace",
            "PaddleOCR",
            "LightGBM",
            "ffmpeg",
            "ffprobe",
            "yt-dlp",
            "Apify",
            "publik",
            "Gemini Flash",
            "workflow_automation",
            "before_after_pain_killer",
            "founder_build_in_public",
            "tactical_use_case",
            "skit_pov",
            "visual_montage",
            "viral_clip",
        ):
            self.assertIn(required_term.lower(), doc.lower(), f"Missing doc term: {required_term}")


class ConstantsAndValidationTests(unittest.TestCase):
    def test_03_public_constants_exact_tuples(self):
        self.assertEqual(
            archetypes.SUPPORTED_ARCHETYPES,
            ("auto", "ugc", "talking_head", "product_demo", "viral_clip"),
        )
        self.assertEqual(
            archetypes.SUPPORTED_ARCHETYPES_ORDERED,
            ("ugc", "talking_head", "product_demo", "viral_clip"),
        )
        self.assertEqual(
            archetypes.SUPPORTED_CONTENT_TYPES,
            archetypes.SUPPORTED_ARCHETYPES,
        )
        self.assertEqual(
            archetypes.CONCRETE_ARCHETYPES,
            ("ugc", "talking_head", "product_demo", "viral_clip"),
        )
        self.assertEqual(
            archetypes.DEFERRED_ARCHETYPES,
            ("skit", "visual_montage"),
        )
        self.assertEqual(
            archetypes.PRODUCT_DEMO_SUBMODES,
            (
                "workflow_automation",
                "before_after_pain_killer",
                "founder_build_in_public",
                "tactical_use_case",
            ),
        )
        self.assertEqual(
            archetypes.DEMO_SUBMODES,
            archetypes.PRODUCT_DEMO_SUBMODES,
        )

    def test_04_validate_archetype_accepts_all_supported_and_none(self):
        self.assertEqual(archetypes.validate_archetype(None), "auto")
        self.assertEqual(archetypes.validate_archetype(""), "auto")
        self.assertEqual(archetypes.validate_archetype("   "), "auto")
        for val in archetypes.SUPPORTED_ARCHETYPES:
            self.assertEqual(archetypes.validate_archetype(val), val)

    def test_05_validate_archetype_normalizes_case_hyphens_and_spaces(self):
        self.assertEqual(archetypes.validate_archetype("UGC"), "ugc")
        self.assertEqual(archetypes.validate_archetype("Talking-Head"), "talking_head")
        self.assertEqual(archetypes.validate_archetype(" product demo "), "product_demo")
        self.assertEqual(archetypes.validate_archetype("VIRAL-CLIP"), "viral_clip")
        self.assertEqual(archetypes.validate_archetype("Auto"), "auto")

    def test_06_validate_archetype_rejects_skit_pov_with_v2_explanation(self):
        for variant in ("skit_pov", "skit-pov", "SKIT POV"):
            with self.subTest(variant=variant):
                with self.assertRaises(ValueError) as ctx:
                    archetypes.validate_archetype(variant)
                msg = str(ctx.exception)
                self.assertIn("v2", msg)
                self.assertIn("skit_pov", msg)
                self.assertIn("viral_clip", msg)

    def test_07_validate_archetype_rejects_visual_montage_with_v2_explanation(self):
        for variant in ("visual_montage", "visual-montage", "Visual Montage"):
            with self.subTest(variant=variant):
                with self.assertRaises(ValueError) as ctx:
                    archetypes.validate_archetype(variant)
                msg = str(ctx.exception)
                self.assertIn("v2", msg)
                self.assertIn("visual_montage", msg)
                self.assertIn("product_demo", msg)

    def test_08_validate_archetype_rejects_unknown_and_non_string_values(self):
        for bad in ("meme", "carousel", "documentary", "general", 123, 4.5, True, False, ["ugc"], {"a": 1}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as ctx:
                    archetypes.validate_archetype(bad)
                self.assertIn("v1", str(ctx.exception))


class ArchetypeSpecTests(unittest.TestCase):
    def test_09_all_concrete_weights_sum_strictly_to_one(self):
        for arch in archetypes.CONCRETE_ARCHETYPES:
            spec = archetypes.get_archetype_spec(arch)
            weights = spec["weights"]
            self.assertEqual(len(weights), 6, f"{arch} must have exactly 6 rubric dimensions")
            self.assertLess(abs(sum(weights.values()) - 1.0), 1e-9)
            for k, v in weights.items():
                self.assertIsInstance(k, str)
                self.assertGreater(v, 0.0)
                self.assertLess(v, 1.0)

    def test_10_all_platform_weights_sum_strictly_to_one(self):
        for arch in archetypes.CONCRETE_ARCHETYPES:
            spec = archetypes.get_archetype_spec(arch)
            pw = spec["platform_weights"]
            self.assertEqual(set(pw.keys()), {"tiktok", "instagram", "youtube"})
            self.assertLess(abs(sum(pw.values()) - 1.0), 1e-9)

    def test_11_all_allowed_visuals_belong_to_describe_visuals(self):
        known_visuals = set(describe.VISUALS)
        for arch in archetypes.CONCRETE_ARCHETYPES:
            spec = archetypes.get_archetype_spec(arch)
            self.assertTrue(len(spec["allowed_visuals"]) >= 2)
            for vis in spec["allowed_visuals"]:
                self.assertIn(vis, known_visuals, f"{arch} visual {vis!r} missing from describe.VISUALS")

    def test_12_ugc_gate_and_rubric_exact_values(self):
        spec = archetypes.get_archetype_spec("ugc")
        self.assertEqual(spec["min_duration_s"], 12)
        self.assertEqual(spec["max_duration_s"], 60)
        self.assertEqual(spec["sweet_spot_s"], (20, 40))
        self.assertEqual(
            spec["allowed_visuals"],
            ("talking head", "vlog or day in the life", "screen recording or app demo"),
        )
        self.assertEqual(spec["min_outlier"], 2.0)
        self.assertEqual(spec["platform_weights"], {"tiktok": 0.45, "instagram": 0.35, "youtube": 0.20})
        self.assertEqual(
            spec["weights"],
            {
                "hook_pattern_interrupt": 0.25,
                "early_visual_proof": 0.22,
                "anti_ad_authenticity": 0.18,
                "pas_specificity": 0.15,
                "pacing_and_captions": 0.12,
                "native_cta_bridge": 0.08,
            },
        )
        self.assertIsNone(spec["submode_detail"])

    def test_13_talking_head_gate_and_rubric_exact_values(self):
        spec = archetypes.get_archetype_spec("talking_head")
        self.assertEqual(spec["min_duration_s"], 15)
        self.assertEqual(spec["max_duration_s"], 75)
        self.assertEqual(spec["sweet_spot_s"], (25, 55))
        self.assertEqual(spec["allowed_visuals"], ("talking head", "vlog or day in the life"))
        self.assertEqual(spec["min_outlier"], 2.0)
        self.assertEqual(spec["platform_weights"], {"youtube": 0.40, "tiktok": 0.35, "instagram": 0.25})
        self.assertEqual(
            spec["weights"],
            {
                "contrarian_or_clear_thesis_0_3s": 0.26,
                "concrete_specificity_and_numbers": 0.20,
                "vocal_cadence_and_zero_filler": 0.18,
                "structured_payoff_arc": 0.16,
                "authority_proof_marker": 0.12,
                "save_or_comment_trigger": 0.08,
            },
        )

    def test_14_product_demo_gate_and_rubric_exact_values(self):
        spec = archetypes.get_archetype_spec("product_demo")
        self.assertEqual(spec["min_duration_s"], 15)
        self.assertEqual(spec["max_duration_s"], 75)
        self.assertEqual(spec["sweet_spot_s"], (22, 55))
        self.assertEqual(
            spec["allowed_visuals"],
            ("screen recording or app demo", "talking head", "edit or montage"),
        )
        self.assertEqual(spec["min_outlier"], 2.0)
        self.assertEqual(spec["platform_weights"], {"youtube": 0.40, "tiktok": 0.35, "instagram": 0.25})
        self.assertEqual(
            spec["weights"],
            {
                "concrete_use_case_hook_0_3s": 0.26,
                "live_screen_or_output_proof_by_6s": 0.24,
                "time_to_aha_compression": 0.18,
                "before_vs_after_contrast": 0.14,
                "zero_jargon_clarity": 0.10,
                "try_or_bookmark_trigger": 0.08,
            },
        )
        self.assertIsInstance(spec["submode_detail"], dict)
        self.assertEqual(
            tuple(spec["submode_detail"]["supported_submodes"]),
            archetypes.PRODUCT_DEMO_SUBMODES,
        )

    def test_15_product_demo_all_four_submodes_enrich_spec_and_directives(self):
        for submode in archetypes.PRODUCT_DEMO_SUBMODES:
            with self.subTest(submode=submode):
                spec = archetypes.get_archetype_spec("product_demo", submode=submode)
                self.assertEqual(spec["submode"], submode)
                self.assertEqual(spec["submode_detail"]["submode"], submode)
                self.assertIn(submode, spec["prompt_directives"])
                self.assertTrue(len(spec["submode_detail"]["query_templates"]) >= 4)
                self.assertLess(abs(sum(spec["weights"].values()) - 1.0), 1e-9)

    def test_16_viral_clip_gate_and_rubric_exact_values(self):
        spec = archetypes.get_archetype_spec("viral_clip")
        self.assertEqual(spec["min_duration_s"], 20)
        self.assertEqual(spec["max_duration_s"], 85)
        self.assertEqual(spec["sweet_spot_s"], (28, 60))
        self.assertEqual(
            spec["allowed_visuals"],
            ("podcast or interview clip", "street interview", "gameplay or stream clip", "talking head"),
        )
        self.assertEqual(spec["min_outlier"], 2.5)
        self.assertEqual(spec["platform_weights"], {"youtube": 0.50, "tiktok": 0.35, "instagram": 0.15})
        self.assertEqual(
            spec["weights"],
            {
                "mid_sentence_cold_open_0_3s": 0.28,
                "self_contained_story_arc": 0.22,
                "speaker_conviction_and_turn_taking": 0.18,
                "active_speaker_framing_and_cuts": 0.14,
                "synced_caption_readability": 0.10,
                "debate_or_quote_share_trigger": 0.08,
            },
        )
        self.assertIn("B-roll", spec["prompt_directives"])
        self.assertIn("product", spec["prompt_directives"])

    def test_17_get_archetype_spec_rejects_auto_deferred_and_bad_submodes(self):
        with self.assertRaises(ValueError):
            archetypes.get_archetype_spec("auto")
        with self.assertRaises(ValueError):
            archetypes.get_archetype_spec("skit_pov")
        with self.assertRaises(ValueError):
            archetypes.get_archetype_spec("visual_montage")
        with self.assertRaises(ValueError):
            archetypes.get_archetype_spec("product_demo", submode="feature_list_tour")
        with self.assertRaises(ValueError):
            archetypes.get_archetype_spec("ugc", submode="workflow_automation")

    def test_18_get_archetype_spec_returns_defensive_copies(self):
        s1 = archetypes.get_archetype_spec("ugc")
        s1["weights"]["hook_pattern_interrupt"] = 999.0
        s1["platform_weights"]["tiktok"] = 0.0
        s1["rubric_dimensions"][0]["weight"] = -1.0
        s2 = archetypes.get_archetype_spec("ugc")
        self.assertEqual(s2["weights"]["hook_pattern_interrupt"], 0.25)
        self.assertEqual(s2["platform_weights"]["tiktok"], 0.45)
        self.assertEqual(s2["rubric_dimensions"][0]["weight"], 0.25)


class ClassifyQueryArchetypeTests(unittest.TestCase):
    def test_19_maps_ugc_keywords(self):
        cases = [
            "skincare serum honest review and morning routine",
            "TikTok Shop unboxing consumer supplement UGC ads",
            "Meta Ad Library DTC testimonial creatives",
        ]
        for q in cases:
            with self.subTest(q=q):
                res = archetypes.classify_query_archetype(q)
                self.assertEqual(res["archetype"], "ugc")
                self.assertIsNone(res["submode"])
                self.assertGreaterEqual(res["confidence"], 0.60)
                self.assertIsNone(res["deferred_match"])

    def test_20_maps_viral_clip_keywords(self):
        cases = [
            "startup founder podcast clips and interviews",
            "publikclip street interview and hot take debate",
            "Twitch streamer reaction clips and panel debates",
        ]
        for q in cases:
            with self.subTest(q=q):
                res = archetypes.classify_query_archetype(q)
                self.assertEqual(res["archetype"], "viral_clip")
                self.assertIsNone(res["submode"])
                self.assertGreaterEqual(res["confidence"], 0.60)

    def test_21_maps_product_demo_workflow_automation_submode(self):
        res = archetypes.classify_query_archetype("Claude Code and Cursor AI coding workflow automation in 30s")
        self.assertEqual(res["archetype"], "product_demo")
        self.assertEqual(res["submode"], "workflow_automation")
        self.assertGreaterEqual(res["confidence"], 0.65)

    def test_22_maps_product_demo_before_after_pain_killer_submode(self):
        res = archetypes.classify_query_archetype("Premiere plugin app demo: manual way vs 1-click before and after")
        self.assertEqual(res["archetype"], "product_demo")
        self.assertEqual(res["submode"], "before_after_pain_killer")

    def test_23_maps_product_demo_founder_build_in_public_submode(self):
        res = archetypes.classify_query_archetype("Indie hacker SaaS founder launch: I built a tool in public")
        self.assertEqual(res["archetype"], "product_demo")
        self.assertEqual(res["submode"], "founder_build_in_public")

    def test_24_maps_product_demo_tactical_use_case_submode(self):
        res = archetypes.classify_query_archetype("Notion AI software demo: 3 ways to use it for client onboarding use cases")
        self.assertEqual(res["archetype"], "product_demo")
        self.assertEqual(res["submode"], "tactical_use_case")

    def test_25_maps_talking_head_authority_and_default_queries(self):
        for q in (
            "1099 freelance tax mistakes and CPA advice",
            "B2B enterprise sales contrarian framework and tips",
            "executive communication",
            "",
        ):
            with self.subTest(q=q):
                res = archetypes.classify_query_archetype(q)
                self.assertEqual(res["archetype"], "talking_head")
                self.assertIsNone(res["submode"])
                self.assertTrue(0.0 <= res["confidence"] <= 1.0)

    def test_26_detects_deferred_visual_montage_and_routes_gracefully(self):
        res = archetypes.classify_query_archetype("high protein meal prep silent recipe aesthetic b-roll montage")
        self.assertEqual(res["deferred_match"], "visual_montage")
        self.assertIn(res["archetype"], archetypes.CONCRETE_ARCHETYPES)
        self.assertEqual(res["archetype"], "ugc")
        self.assertIn("visual_montage", res["why"])

    def test_27_detects_deferred_skit_pov_and_routes_gracefully(self):
        res = archetypes.classify_query_archetype("POV: your product manager asks for one tiny change comedy skit roleplay")
        self.assertEqual(res["deferred_match"], "skit_pov")
        self.assertIn(res["archetype"], archetypes.CONCRETE_ARCHETYPES)
        self.assertEqual(res["archetype"], "talking_head")
        self.assertIn("skit_pov", res["why"])

    def test_28_explicit_requested_archetype_overrides_auto_and_validates(self):
        res = archetypes.classify_query_archetype("podcast interview with founder", requested="product_demo")
        self.assertEqual(res["archetype"], "product_demo")
        self.assertIn(res["submode"], archetypes.PRODUCT_DEMO_SUBMODES)
        self.assertEqual(res["confidence"], 1.0)

        with self.assertRaises(ValueError):
            archetypes.classify_query_archetype("anything", requested="skit_pov")
        with self.assertRaises(ValueError):
            archetypes.classify_query_archetype("anything", requested="visual_montage")


class ClassifyItemAndFitScoreTests(unittest.TestCase):
    def test_29_classify_item_podcast_street_stream_to_viral_clip(self):
        for vis in ("podcast or interview clip", "street interview", "gameplay or stream clip"):
            with self.subTest(visual=vis):
                res = archetypes.classify_item_archetype(
                    vis,
                    "Guest explains why 90% of startups fail in this podcast debate",
                    duration_s=42.0,
                )
                self.assertEqual(res["archetype"], "viral_clip")
                self.assertIsNone(res["submode"])
                self.assertEqual(res["compatible_with"], ["viral_clip"])

    def test_30_classify_item_screen_demo_to_product_demo_with_submode(self):
        res = archetypes.classify_item_archetype(
            "screen recording or app demo",
            "How I automate PR reviews in 30s with Claude Code workflow",
            duration_s=34.0,
        )
        self.assertEqual(res["archetype"], "product_demo")
        self.assertEqual(res["submode"], "workflow_automation")
        self.assertEqual(res["compatible_with"][0], "product_demo")

    def test_31_classify_item_talking_head_disambiguates_across_four_archetypes(self):
        th = archetypes.classify_item_archetype(
            "talking head",
            "3 tax mistakes costing S-corp founders $12,000 every April",
            duration_s=38.0,
        )
        self.assertEqual(th["archetype"], "talking_head")
        self.assertNotIn("viral_clip", th["compatible_with"])

        ugc = archetypes.classify_item_archetype(
            "talking head",
            "Honest review after I switched from retinol to this serum routine",
            duration_s=29.0,
        )
        self.assertEqual(ugc["archetype"], "ugc")

        demo = archetypes.classify_item_archetype(
            "talking head",
            "I built this SaaS app in public \u2014 live product demo of 1-click invoices",
            duration_s=40.0,
        )
        self.assertEqual(demo["archetype"], "product_demo")
        self.assertEqual(demo["submode"], "founder_build_in_public")

        clip = archetypes.classify_item_archetype(
            "talking head",
            "Podcast clip ep 88: Sam Altman interview debate on AI agents",
            duration_s=48.0,
        )
        self.assertEqual(clip["archetype"], "viral_clip")
        self.assertIn("viral_clip", clip["compatible_with"])

    def test_32_classify_item_disallowed_visuals_have_empty_compatible_with(self):
        for vis in ("photo or slide carousel", "skit with actors", "animation", "other"):
            with self.subTest(visual=vis):
                res = archetypes.classify_item_archetype(vis, "random caption text", duration_s=25.0)
                self.assertIn(res["archetype"], archetypes.CONCRETE_ARCHETYPES)
                self.assertEqual(res["compatible_with"], [])

    def test_33_compatible_with_matches_archetype_fit_score_invariant(self):
        samples = [
            ("podcast or interview clip", "Fireside interview clip on hiring", 44.0),
            ("screen recording or app demo", "Automate Stripe webhooks workflow", 30.0),
            ("vlog or day in the life", "Day in my life morning skincare routine", 26.0),
            ("talking head", "Stop doing cold outreach wrong: 3-step framework", 40.0),
            ("edit or montage", "Silent b-roll aesthetic coffee montage", 18.0),
            ("edit or montage", "Before and after 1-click Cursor UI refactor workflow", 28.0),
            ("photo or slide carousel", "10 tips for founders", 30.0),
        ]
        for vis, txt, dur in samples:
            cls = archetypes.classify_item_archetype(vis, txt, dur)
            expected = [
                a for a in archetypes.CONCRETE_ARCHETYPES
                if archetypes.archetype_fit_score(vis, txt, dur, a)["matches"]
            ]
            self.assertEqual(set(cls["compatible_with"]), set(expected))

    def test_34_viral_clip_rejects_silent_broll_montages(self):
        fit1 = archetypes.archetype_fit_score(
            "edit or montage",
            "aesthetic morning routine silent b-roll montage music only",
            35.0,
            "viral_clip",
        )
        self.assertFalse(fit1["matches"])
        self.assertFalse(fit1["visual_ok"])
        self.assertLess(fit1["fit_score"], 0.40)

        fit2 = archetypes.archetype_fit_score(
            "talking head",
            "silent b-roll montage no talking aesthetic edit",
            35.0,
            "viral_clip",
        )
        self.assertFalse(fit2["matches"])
        self.assertIn("silent B-roll", fit2["why"])

    def test_35_viral_clip_rejects_solo_product_ads_and_tiktok_shop(self):
        for ad_text in (
            "TikTok Shop unboxing! Use my code SAVE20 link in bio to buy #ad",
            "My honest skincare routine paid partnership promo code",
            "GRWM unboxing this viral Amazon bottle shop now",
        ):
            with self.subTest(ad_text=ad_text):
                fit = archetypes.archetype_fit_score("talking head", ad_text, 35.0, "viral_clip")
                self.assertFalse(fit["matches"])
                self.assertLess(fit["fit_score"], 0.40)
                self.assertIn("product ads", fit["why"])

    def test_36_viral_clip_rejects_generic_solo_talking_head_without_conversation_markers(self):
        fit = archetypes.archetype_fit_score(
            "talking head",
            "Here are 5 Python list comprehension tips every junior developer should memorize",
            42.0,
            "viral_clip",
        )
        self.assertFalse(fit["matches"])
        self.assertTrue(fit["visual_ok"])
        self.assertTrue(fit["duration_ok"])
        self.assertIn("never a generic catch-all", fit["why"])

    def test_37_duration_sweet_spot_beats_edge_beats_out_of_bounds(self):
        sweet = archetypes.archetype_fit_score(
            "podcast or interview clip", "Podcast interview debate clip", 40.0, "viral_clip"
        )
        edge = archetypes.archetype_fit_score(
            "podcast or interview clip", "Podcast interview debate clip", 20.0, "viral_clip"
        )
        too_short = archetypes.archetype_fit_score(
            "podcast or interview clip", "Podcast interview debate clip", 12.0, "viral_clip"
        )
        too_long = archetypes.archetype_fit_score(
            "podcast or interview clip", "Podcast interview debate clip", 110.0, "viral_clip"
        )
        self.assertTrue(sweet["matches"])
        self.assertTrue(edge["matches"])
        self.assertFalse(too_short["matches"])
        self.assertFalse(too_long["matches"])
        self.assertFalse(too_short["duration_ok"])
        self.assertFalse(too_long["duration_ok"])
        self.assertGreater(sweet["fit_score"], edge["fit_score"])
        self.assertGreater(edge["fit_score"], too_short["fit_score"])
        self.assertGreater(edge["fit_score"], too_long["fit_score"])

    def test_38_fit_score_handles_none_visual_none_duration_and_invalid_numbers(self):
        pre_desc = archetypes.archetype_fit_score(
            None,
            "Honest review switched from coffee to matcha routine",
            None,
            "ugc",
        )
        self.assertTrue(pre_desc["matches"])
        self.assertTrue(pre_desc["visual_ok"])
        self.assertTrue(pre_desc["duration_ok"])
        self.assertTrue(0.50 <= pre_desc["fit_score"] <= 1.0)

        for bad_dur in (0, -5.0, float("nan"), float("inf"), True, False):
            with self.subTest(bad_dur=bad_dur):
                res = archetypes.archetype_fit_score("talking head", "tax mistakes", bad_dur, "talking_head")
                self.assertFalse(res["duration_ok"])
                self.assertFalse(res["matches"])
                self.assertTrue(0.0 <= res["fit_score"] <= 1.0)

    def test_39_product_demo_rejects_non_product_cooking_montage_and_rewards_submode(self):
        cooking = archetypes.archetype_fit_score(
            "edit or montage",
            "easy Sunday garlic butter chicken and rice meal prep",
            30.0,
            "product_demo",
        )
        self.assertFalse(cooking["matches"])

        aligned = archetypes.archetype_fit_score(
            "screen recording or app demo",
            "Before and after: manual editing way vs 1-click plugin result",
            30.0,
            "product_demo",
            submode="before_after_pain_killer",
        )
        misaligned = archetypes.archetype_fit_score(
            "screen recording or app demo",
            "Before and after: manual editing way vs 1-click plugin result",
            30.0,
            "product_demo",
            submode="founder_build_in_public",
        )
        self.assertTrue(aligned["matches"])
        self.assertTrue(misaligned["matches"])
        self.assertGreater(aligned["fit_score"], misaligned["fit_score"])


class BuildArchetypeQueriesTests(unittest.TestCase):
    def test_40_ugc_queries_include_problem_switch_testimonial_routine_hooks(self):
        out = archetypes.build_archetype_queries(
            "mineral sunscreen",
            ["tinted spf", "sensitive skin"],
            ["#Sunscreen", "skincare"],
            "ugc",
        )
        yt = " | ".join(out["youtube_queries"]).lower()
        self.assertIn("honest review", yt)
        self.assertIn("switched from", yt)
        self.assertIn("how i fixed", yt)
        self.assertIn("day in my life", yt)
        self.assertIn("routine", yt)
        self.assertTrue(any(t.endswith("review") for t in out["tiktok_tags"]))
        self.assertTrue(all("#" not in t and t.isalnum() and t.islower() for t in out["tiktok_tags"]))

    def test_41_talking_head_queries_include_mistakes_stop_doing_framework_truth(self):
        out = archetypes.build_archetype_queries(
            "freelance taxes",
            ["1099 deductions"],
            ["1099taxes"],
            "talking_head",
        )
        yt = " | ".join(out["youtube_queries"]).lower()
        self.assertIn("mistakes", yt)
        self.assertIn("stop doing", yt)
        self.assertIn("framework", yt)
        self.assertIn("truth about", yt)
        self.assertIn("step by step", yt)

    def test_42_product_demo_queries_are_jtbd_use_cases_and_strip_dry_specs(self):
        for submode in archetypes.PRODUCT_DEMO_SUBMODES:
            with self.subTest(submode=submode):
                out = archetypes.build_archetype_queries(
                    "Cursor AI coding",
                    ["pricing tiers", "full feature list", "changelog", "refactor code"],
                    ["cursorai", "#ClaudeCode"],
                    "product_demo",
                    submode=submode,
                )
                joined = " | ".join(out["youtube_queries"] + out["creator_seed_queries"]).lower()
                self.assertNotIn("pricing tiers", joined)
                self.assertNotIn("feature list", joined)
                self.assertNotIn("changelog", joined)
                self.assertIn("workflow", joined)
                self.assertTrue(
                    "how i use" in joined or "automate" in joined or "before and after" in joined or "built" in joined
                )

    def test_43_viral_clip_queries_include_podcast_interview_debate_and_clipper_tags(self):
        out = archetypes.build_archetype_queries(
            "AI startups",
            ["venture capital"],
            ["#aistartups", "founders"],
            "viral_clip",
        )
        yt = " | ".join(out["youtube_queries"]).lower()
        self.assertIn("podcast clip", yt)
        self.assertIn("interview", yt)
        self.assertIn("hot take", yt)
        self.assertIn("debate", yt)
        self.assertIn("aistartupspodcast", out["tiktok_tags"])
        self.assertIn("aistartupsclips", out["tiktok_tags"])
        self.assertIn("aistartupsclips", out["instagram_tags"])

    def test_44_queries_are_deduped_clean_and_bounded(self):
        noisy_kws = ["cursor workflow", "CURSOR WORKFLOW", "cursor workflow", "", 123, "a " * 30]
        noisy_tags = ["#Cursor", "cursor", "CURSOR!", "x", "validtag"]
        out = archetypes.build_archetype_queries(
            "Cursor AI workflow automation",
            noisy_kws,
            noisy_tags,
            "auto",
        )
        self.assertLessEqual(len(out["youtube_queries"]), 8)
        self.assertLessEqual(len(out["tiktok_tags"]), 8)
        self.assertLessEqual(len(out["instagram_tags"]), 8)
        self.assertLessEqual(len(out["creator_seed_queries"]), 6)
        for key in ("youtube_queries", "creator_seed_queries"):
            lowered = [q.lower() for q in out[key]]
            self.assertEqual(len(lowered), len(set(lowered)))
            for q in out[key]:
                self.assertTrue(2 <= len(q.split()) <= 8, f"Word bound violated: {q!r}")
                self.assertLessEqual(len(q), 80)
        for key in ("tiktok_tags", "instagram_tags"):
            self.assertEqual(len(out[key]), len(set(out[key])))
            for t in out[key]:
                self.assertTrue(3 <= len(t) <= 40)
                self.assertTrue(t.isalnum() and t.islower())

    def test_45_build_queries_handles_empty_inputs_and_rejects_bad_archetypes(self):
        out = archetypes.build_archetype_queries("", [], [], "auto")
        self.assertTrue(len(out["youtube_queries"]) >= 4)
        self.assertTrue(len(out["tiktok_tags"]) >= 3)
        self.assertTrue(len(out["instagram_tags"]) >= 3)
        self.assertTrue(len(out["creator_seed_queries"]) >= 3)

        with self.assertRaises(ValueError):
            archetypes.build_archetype_queries("fitness", [], [], "visual_montage")
        with self.assertRaises(ValueError):
            archetypes.build_archetype_queries("comedy", [], [], "skit_pov")
        with self.assertRaises(ValueError):
            archetypes.build_archetype_queries("saas", [], [], "product_demo", submode="bad_submode")

    def test_46_fit_score_rejects_deferred_and_invalid_submode(self):
        with self.assertRaises(ValueError):
            archetypes.archetype_fit_score("talking head", "hello", 30.0, "skit_pov")
        with self.assertRaises(ValueError):
            archetypes.archetype_fit_score("talking head", "hello", 30.0, "visual_montage")
        with self.assertRaises(ValueError):
            archetypes.archetype_fit_score("talking head", "hello", 30.0, "product_demo", submode="not_a_mode")

    def test_47_fit_score_auto_target_resolves_deterministically(self):
        res1 = archetypes.archetype_fit_score(
            "podcast or interview clip",
            "Podcast debate on remote work",
            45.0,
            "auto",
        )
        res2 = archetypes.archetype_fit_score(
            "podcast or interview clip",
            "Podcast debate on remote work",
            45.0,
            "viral_clip",
        )
        self.assertEqual(res1, res2)

    def test_48_rubric_dimensions_match_weights_dictionary_one_to_one(self):
        for arch in archetypes.CONCRETE_ARCHETYPES:
            spec = archetypes.get_archetype_spec(arch)
            dim_map = {d["key"]: d["weight"] for d in spec["rubric_dimensions"]}
            self.assertEqual(dim_map, spec["weights"])
            for d in spec["rubric_dimensions"]:
                self.assertTrue(isinstance(d["description"], str) and len(d["description"]) > 15)

    def test_49_exact_duration_gate_boundaries_across_all_four_archetypes(self):
        sample_inputs = {
            "ugc": ("talking head", "honest review skincare routine"),
            "talking_head": ("talking head", "3 tax mistakes and framework"),
            "product_demo": ("screen recording or app demo", "Claude Code workflow automation"),
            "viral_clip": ("podcast or interview clip", "podcast interview debate clip"),
        }
        for arch, (vis, txt) in sample_inputs.items():
            spec = archetypes.get_archetype_spec(arch)
            lo, hi = spec["min_duration_s"], spec["max_duration_s"]
            at_lo = archetypes.archetype_fit_score(vis, txt, float(lo), arch)
            at_hi = archetypes.archetype_fit_score(vis, txt, float(hi), arch)
            below = archetypes.archetype_fit_score(vis, txt, float(lo) - 0.1, arch)
            above = archetypes.archetype_fit_score(vis, txt, float(hi) + 0.1, arch)
            self.assertTrue(at_lo["duration_ok"] and at_lo["matches"], arch)
            self.assertTrue(at_hi["duration_ok"] and at_hi["matches"], arch)
            self.assertFalse(below["duration_ok"] or below["matches"], arch)
            self.assertFalse(above["duration_ok"] or above["matches"], arch)

    def test_50_nested_gates_dict_matches_top_level_fields(self):
        for arch in archetypes.CONCRETE_ARCHETYPES:
            spec = archetypes.get_archetype_spec(arch)
            for key in ("min_duration_s", "max_duration_s", "sweet_spot_s", "allowed_visuals", "min_outlier", "platform_weights"):
                self.assertEqual(spec["gates"][key], spec[key])

    def test_51_pure_determinism_across_repeated_invocations(self):
        q1 = archetypes.classify_query_archetype("Cursor SaaS app workflow demo")
        q2 = archetypes.classify_query_archetype("Cursor SaaS app workflow demo")
        self.assertEqual(q1, q2)
        b1 = archetypes.build_archetype_queries("Cursor SaaS", ["refactor"], ["cursorai"], "product_demo")
        b2 = archetypes.build_archetype_queries("Cursor SaaS", ["refactor"], ["cursorai"], "product_demo")
        self.assertEqual(b1, b2)

    def test_52_malformed_non_string_text_and_visual_resilience(self):
        res_q = archetypes.classify_query_archetype(None)  # type: ignore[arg-type]
        self.assertEqual(res_q["archetype"], "talking_head")
        res_i = archetypes.classify_item_archetype(123, None, 30.0)  # type: ignore[arg-type]
        self.assertIn(res_i["archetype"], archetypes.CONCRETE_ARCHETYPES)
        self.assertEqual(res_i["compatible_with"], [])


class OwnerProductDirectiveTests(unittest.TestCase):
    def test_53_validate_archetype_rejects_skit_with_v2_explanation(self):
        for variant in ("skit", "SKIT", " skit "):
            with self.subTest(variant=variant):
                with self.assertRaises(ValueError) as ctx:
                    archetypes.validate_archetype(variant)
                msg = str(ctx.exception)
                self.assertIn("v2", msg)
                self.assertIn("skit", msg)

    def test_54_detect_excluded_format_skits_and_preserves_substantive_pov(self):
        skit_cases = [
            ("skit with actors", "Office scene banter", 25.0),
            ("talking head", "Acting as my boss at 5pm on Friday #skit #povskit", 22.0),
            ("talking head", "Lip-sync gag parody sketch #comedyskit", 18.0),
            ("talking head", "POV: when your friend cancels last minute", 15.0),
        ]
        for vis, txt, dur in skit_cases:
            with self.subTest(vis=vis, txt=txt):
                excluded, reason = archetypes.detect_excluded_format(vis, txt, dur)
                self.assertTrue(excluded)
                self.assertEqual(reason, "skit")

        # Product/educational POV hook with real substance must NOT be falsely flagged as a skit
        excluded, reason = archetypes.detect_excluded_format(
            "screen recording or app demo",
            "POV: when your Cursor workflow automates invoices in 30s",
            28.0,
        )
        self.assertFalse(excluded)
        self.assertEqual(reason, "")

    def test_55_detect_excluded_format_visual_montages_and_preserves_demo_montage(self):
        montage_cases = [
            ("edit or montage", "Silent b-roll aesthetic morning coffee #aestheticedit", 18.0),
            ("edit or montage", "Alps drone reel travel reel #cinematicmontage", 20.0),
            ("edit or montage", "Supercar phonk edit #velocityedit", 14.0),
            ("edit or montage", "Morning pour #brollonly no talking", 15.0),
        ]
        for vis, txt, dur in montage_cases:
            with self.subTest(vis=vis, txt=txt):
                excluded, reason = archetypes.detect_excluded_format(vis, txt, dur)
                self.assertTrue(excluded)
                self.assertEqual(reason, "visual_montage")

        # Legitimate before/after product demo montage must NOT be excluded
        excluded, reason = archetypes.detect_excluded_format(
            "edit or montage",
            "Before and after 1-click Cursor UI refactor workflow",
            28.0,
        )
        self.assertFalse(excluded)
        self.assertEqual(reason, "")

    def test_56_detect_excluded_format_generic_viral_junk_vs_genuine_podcast(self):
        junk_cases = [
            ("other", "Wild car crash #dashcam #caughtoncamera #viral", 20.0),
            ("talking head", "Try not to laugh #epicfail #funnyvideos #dankmemes", 25.0),
            ("other", "Insane stunt caught on security camera CCTV footage #viralclip", 19.0),
        ]
        for vis, txt, dur in junk_cases:
            with self.subTest(vis=vis, txt=txt):
                excluded, reason = archetypes.detect_excluded_format(vis, txt, dur)
                self.assertTrue(excluded)
                self.assertEqual(reason, "generic_viral_junk")

        # Genuine podcast/interview clip discussing dashcam channels must NOT be excluded
        excluded, reason = archetypes.detect_excluded_format(
            "podcast or interview clip",
            "Podcast ep 18 with guest discussing why dashcam footage channels grow fast",
            45.0,
        )
        self.assertFalse(excluded)
        self.assertEqual(reason, "")

    def test_57_all_archetype_hashtags_strictly_crisp_3_to_20_chars_alnum(self):
        long_niche = "automating customer onboarding workflows with Notion AI and Zapier for B2B agencies"
        noisy_tags = [
            "#thisisawaytoolongconcatenatedsentencetag",
            "#AutomatingCodingWorkflowsInThirtySeconds",
            "#NotionAI",
            "b2bsaas",
            "x",
        ]
        expected_community_hints = {
            "ugc": {"ugc", "honestreview", "ugccreator"},
            "talking_head": {"talkinghead", "founderstory"},
            "product_demo": {"productdemo", "usecase", "workflow", "techdemo"},
            "viral_clip": {"podcastclips", "interviewclips"},
        }
        for arch in archetypes.SUPPORTED_ARCHETYPES_ORDERED:
            submodes = archetypes.DEMO_SUBMODES if arch == "product_demo" else (None,)
            for sub in submodes:
                with self.subTest(arch=arch, submode=sub):
                    out = archetypes.build_archetype_queries(
                        long_niche,
                        ["client onboarding", "pricing tiers"],
                        noisy_tags,
                        arch,
                        submode=sub,
                    )
                    for key in ("tiktok_tags", "instagram_tags"):
                        tags = out[key]
                        self.assertTrue(len(tags) >= 3, f"{arch}/{sub}/{key} too sparse: {tags}")
                        self.assertEqual(len(tags), len(set(tags)))
                        for t in tags:
                            self.assertTrue(
                                3 <= len(t) <= 20,
                                f"Hashtag length out of 3..20 bounds ({len(t)}): {t!r} in {arch}/{sub}/{key}",
                            )
                            self.assertTrue(t.isalnum() and t.islower(), f"Bad hashtag chars: {t!r}")
                    combined_tags = set(out["tiktok_tags"]) | set(out["instagram_tags"])
                    self.assertTrue(
                        combined_tags & expected_community_hints[arch],
                        f"Missing real community tags for {arch}/{sub}: {combined_tags}",
                    )

    def test_58_product_demo_expanded_use_case_queries_and_infer_demo_submode(self):
        self.assertEqual(
            archetypes.infer_demo_submode("How I automate client onboarding workflow in 30s with Zapier"),
            "workflow_automation",
        )
        self.assertEqual(
            archetypes.infer_demo_submode("Before and after 1-click pain killer replacing manual editing"),
            "before_after_pain_killer",
        )
        self.assertEqual(
            archetypes.infer_demo_submode("Indie hacker build in public: I built a SaaS tool"),
            "founder_build_in_public",
        )
        self.assertEqual(
            archetypes.infer_demo_submode("3 ways to use Notion AI for tactical use cases"),
            "tactical_use_case",
        )

        out = archetypes.build_archetype_queries(
            "Cursor AI",
            ["code review"],
            ["#cursorai"],
            "product_demo",
            submode="tactical_use_case",
        )
        yt_joined = " | ".join(out["youtube_queries"]).lower()
        for expected_pattern in (
            "how i use cursor ai to",
            "cursor ai use case",
            "stop doing cursor ai manually",
            "cursor ai before and after",
            "3 ways to use cursor ai",
            "real workflow cursor ai",
            "problem cursor ai solves",
        ):
            self.assertIn(expected_pattern, yt_joined)

    def test_59_tightened_viral_clip_gate_rejects_generic_viral_tags_alone(self):
        generic_only_cases = [
            ("talking head", "Wait until the end #viral #fyp #trending #viralclip", 35.0),
            (None, "You won't believe this crazy moment #viral #fyp #trending #viralclip", 30.0),
            ("talking head", "This clip blew up #viral #trending", 40.0),
            ("other", "Wild dashcam crash #epicfail #viralclip #fyp", 22.0),
            ("talking head", "Office parody #skit #povskit #viralclip", 25.0),
            ("edit or montage", "Sunset drone #aestheticedit #velocityedit #viralclip", 20.0),
        ]
        for vis, txt, dur in generic_only_cases:
            with self.subTest(vis=vis, txt=txt):
                ok, reason = archetypes.passes_viral_clip_gate(vis, txt, dur)
                self.assertFalse(ok, f"Generic tag case unexpectedly passed viral_clip gate: {txt!r}")
                self.assertTrue(len(reason) > 10)
                fit = archetypes.archetype_fit_score(vis, txt, dur, "viral_clip")
                self.assertFalse(fit["matches"])
                cls = archetypes.classify_item_archetype(vis, txt, dur)
                self.assertNotEqual(cls["archetype"], "viral_clip")
                self.assertNotIn("viral_clip", cls["compatible_with"])

        genuine_cases = [
            ("talking head", "Podcast ep. 42 with our guest founder debating SaaS pricing", 48.0),
            ("talking head", "Host: why did you pivot? Guest: because churn hit 15% on the panel", 42.0),
            ("talking head", "Live stream conversation on AI agent reliability", 36.0),
            ("podcast or interview clip", "Interview episode with YC founder on hiring", 50.0),
        ]
        for vis, txt, dur in genuine_cases:
            with self.subTest(vis=vis, txt=txt):
                ok, _ = archetypes.passes_viral_clip_gate(vis, txt, dur)
                self.assertTrue(ok, f"Genuine conversational clip failed gate: {txt!r}")
                fit = archetypes.archetype_fit_score(vis, txt, dur, "viral_clip")
                self.assertTrue(fit["matches"])

    def test_60_archetype_creator_replicability_weight_exact_values_and_ordering(self):
        w_ugc = archetypes.archetype_creator_replicability_weight("ugc")
        w_th = archetypes.archetype_creator_replicability_weight("talking_head")
        w_demo_default = archetypes.archetype_creator_replicability_weight("product_demo")
        w_viral = archetypes.archetype_creator_replicability_weight("viral_clip")

        self.assertEqual(w_ugc, 1.00)
        self.assertEqual(w_th, 1.00)
        self.assertEqual(w_demo_default, 0.88)
        self.assertEqual(w_viral, 0.78)

        for sub in archetypes.DEMO_SUBMODES:
            w_demo_sub = archetypes.archetype_creator_replicability_weight("product_demo", sub)
            self.assertEqual(w_demo_sub, 0.95)
            self.assertGreater(w_ugc, w_demo_sub)
            self.assertGreater(w_demo_sub, w_demo_default)
            self.assertGreater(w_demo_default, w_viral)

        for bad in ("auto", "skit", "skit_pov", "visual_montage", "unknown"):
            with self.assertRaises(ValueError):
                archetypes.archetype_creator_replicability_weight(bad)
        with self.assertRaises(ValueError):
            archetypes.archetype_creator_replicability_weight("product_demo", "not_a_submode")

    def test_61_clipping_slop_and_animations_rejected_and_not_verified_talking_head(self):
        slop_cases = [
            (None, "The Funniest Jennifer Lawrence and Josh Moment", "ClipRush Studio"),
            (None, "Kai Cenat crashout at Avengers cast #kaicenat #avengersdoomsday", "TrollScrolls"),
            (None, "Can you spot the Geometry Dash reference? #fourierseries", "Visual Mathematics Lab"),
            ("edit or montage", "Power of Calisthenics | Calisthenics Skills Aura Edit", "Calisthenics Aura"),
            ("animation", "Motivation vs Discipline vs Obsession vs Madness", "Varkyn"),
            (None, "My wife plays GTA6 all wrong #gta6 #gamermom", "Daniel Shaw"),
            (None, "Power of photography #viral #shorts", "Apu Editz"),
        ]
        for vis, txt, auth in slop_cases:
            with self.subTest(author=auth, txt=txt):
                excl, reason = archetypes.detect_excluded_format(vis, txt, author=auth)
                self.assertTrue(excl, f"Expected excluded slop for {auth}: {txt}")
                self.assertIn(reason, ("clipping_repost_slop", "visual_montage"))
                cls = archetypes.classify_item_archetype(vis, txt, author=auth)
                self.assertFalse(cls["verified"], f"Slop should never be verified: {cls}")
                self.assertTrue(cls["excluded"])

        # Zero-evidence random caption with no VLM check must also NOT be verified as talking_head
        cls_blank = archetypes.classify_item_archetype(None, "Look at this cool random thing today", author="random_user")
        self.assertFalse(cls_blank["verified"])

    def test_62_real_multi_platform_creator_formats_verified_accurately(self):
        good_cases = [
            ("talking head", "every young founder knows this feeling #youngentrepreneur #founder", "joineoc", "talking_head"),
            ("screen recording or app demo", "The CapCut plugin is now available in ChatGPT!", "capcut", "product_demo"),
            (None, "$800,000 in 1 month because i built in public. rewatch this video 2x", "jun_yuh", "product_demo"),
            (None, "5 Exercises Before Bed to Support Weight Loss | Home Workout", "fit Motion", "ugc"),
            ("talking head", "Podcast ep. 42 with our guest founder debating SaaS retention", "colinandsamir", "viral_clip"),
        ]
        for vis, txt, auth, expected in good_cases:
            with self.subTest(author=auth, expected=expected):
                cls = archetypes.classify_item_archetype(vis, txt, author=auth)
                self.assertFalse(cls["excluded"], f"Real creator format wrongly excluded: {cls}")
                self.assertTrue(cls["verified"], f"Real creator format should verify: {cls}")
                self.assertEqual(cls["archetype"], expected)

    def test_63_apify_norm_ig_extracts_author_followers(self):
        from researcher.providers import apify
        item = apify._norm_ig({
            "shortCode": "ABC123xyz",
            "url": "https://www.instagram.com/reel/ABC123xyz/",
            "ownerUsername": "founder_creator",
            "ownerFollowersCount": 8400,
            "caption": "3 retention mistakes killing your startup reels",
            "videoPlayCount": 95000,
            "likesCount": 4200,
            "videoDuration": 32.0,
        })
        self.assertIsNotNone(item)
        self.assertEqual(item["author_followers"], 8400)


if __name__ == "__main__":
    unittest.main()
