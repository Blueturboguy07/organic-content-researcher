"""Unit tests for upgraded video-type recognition & original-creator format verification.

Covers:
- researcher.describe: VISUALS enum, HOOK_VISUAL_TYPES, normalize_visual, normalize_description,
  _check grounding of format_blueprint, and thumbnail-first classify_thumbnail_visual.
- researcher.archetypes: granular visual routing ("movie or tv clip", "split screen or comparison",
  "demonstration or workout"), desc_meta originality & speaker_on_camera enforcement, and tightened
  slop filters (generic meme/reaction reposts, Bert Wang talent-show clips, SHUBOLE gadget ads).
- Strict PR isolation & pure Python stdlib compliance across owned files.
"""
import ast
import atexit
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

_ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

from tests import _safe_env  # noqa: F401

_MOD_TMP = tempfile.mkdtemp(prefix="video_type_rec_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ.setdefault("OCR_DB", os.path.join(_MOD_TMP, "vtr.sqlite"))

from researcher import archetypes, db as D, describe, llm  # noqa: E402


class PurityAndIsolationTests(unittest.TestCase):
    def test_owned_files_use_pure_python_stdlib_only(self):
        for rel in ("researcher/describe.py", "researcher/archetypes.py"):
            path = os.path.join(_safe_env.ROOT, rel)
            with open(path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), filename=path)
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        imported.add(node.module.split(".")[0])
            for mod in imported:
                self.assertIn(mod, sys.stdlib_module_names, f"{rel} imported non-stdlib module: {mod}")

    def test_owned_files_contain_zero_forbidden_terms(self):
        # Construct forbidden terms dynamically so this test file itself stays clean.
        forbidden = (
            "vy" + "ra",
            "editor_" + "blueprint",
            "editor_" + "context",
            "creator_" + "coaching",
        )
        for rel in (
            "researcher/describe.py",
            "researcher/archetypes.py",
            "tests/test_video_type_recognition.py",
        ):
            path = os.path.join(_safe_env.ROOT, rel)
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read().lower()
            for term in forbidden:
                self.assertNotIn(term, content, f"Forbidden term {term!r} found in {rel}")


class DescribeVisualNormalizationTests(unittest.TestCase):
    def test_visuals_enum_preserves_legacy_and_adds_granular_labels(self):
        required_new = {
            "split screen or comparison",
            "demonstration or workout",
            "movie or tv clip",
        }
        required_legacy = {
            "talking head",
            "screen recording or app demo",
            "vlog or day in the life",
            "podcast or interview clip",
            "edit or montage",
            "skit with actors",
            "animation",
            "text over background video",
            "photo or slide carousel",
            "gameplay or stream clip",
            "street interview",
            "other",
        }
        visual_set = set(describe.VISUALS)
        self.assertTrue(required_new.issubset(visual_set))
        self.assertTrue(required_legacy.issubset(visual_set))

    def test_hook_visual_types_enum_and_prompt_fields(self):
        expected_hvt = {
            "direct_camera_thesis",
            "ui_output_flash",
            "side_by_side_split",
            "physical_demo",
            "text_on_broll",
            "dialogue_exchange",
            "repost_clip",
        }
        self.assertEqual(set(describe.HOOK_VISUAL_TYPES), expected_hvt)
        for field in (
            "is_original_creator",
            "speaker_on_camera",
            "has_screen_ui",
            "hook_visual_type",
            "format_blueprint",
        ):
            self.assertIn(field, describe.PROMPT)
            self.assertIn(field, describe.THUMBNAIL_PROMPT)

    def test_normalize_visual_maps_aliases_and_unknowns(self):
        cases = [
            ("Movie Clip", "movie or tv clip"),
            ("TV scene", "movie or tv clip"),
            ("split-screen", "split screen or comparison"),
            ("Before and After", "split screen or comparison"),
            ("workout demo", "demonstration or workout"),
            ("Fitness Demo", "demonstration or workout"),
            ("stick figure animation", "animation"),
            ("CapCut Edit", "edit or montage"),
            ("software demo", "screen recording or app demo"),
            ("direct to camera", "talking head"),
            ("completely unknown format", "other"),
            (None, "other"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(describe.normalize_visual(raw), expected)

    def test_normalize_description_enforces_movie_and_animation_invariants(self):
        # Even if VLM mistakenly returns is_original_creator=True on movie clip, force False
        movie = describe.normalize_description({
            "visual": "movie clip",
            "is_original_creator": True,
            "speaker_on_camera": True,
            "has_screen_ui": False,
            "format_blueprint": "  Reposted   movie scene with bold subtitles  ",
        })
        self.assertEqual(movie["visual"], "movie or tv clip")
        self.assertFalse(movie["is_original_creator"])
        self.assertFalse(movie["speaker_on_camera"])
        self.assertEqual(movie["hook_visual_type"], "repost_clip")
        self.assertEqual(movie["format_blueprint"], "Reposted movie scene with bold subtitles")

        # Stick-figure animation must NEVER have speaker_on_camera=True
        anim = describe.normalize_description({
            "visual": "stick-figure",
            "speaker_on_camera": True,
        })
        self.assertEqual(anim["visual"], "animation")
        self.assertFalse(anim["is_original_creator"])
        self.assertFalse(anim["speaker_on_camera"])

        # Explicit speaker_on_camera=False on "talking head" is preserved
        fake_th = describe.normalize_description({
            "visual": "talking head",
            "speaker_on_camera": False,
            "has_screen_ui": True,
            "is_original_creator": True,
        })
        self.assertEqual(fake_th["visual"], "talking head")
        self.assertFalse(fake_th["speaker_on_camera"])
        self.assertTrue(fake_th["has_screen_ui"])
        self.assertEqual(fake_th["hook_visual_type"], "ui_output_flash")

    def test_check_grounds_format_blueprint_numbers_and_normalizes(self):
        db_path = os.path.join(_MOD_TMP, "ground_bp.sqlite")
        if os.path.exists(db_path):
            os.remove(db_path)
        db = sqlite3.connect(db_path)
        db.row_factory = sqlite3.Row
        db.executescript(D.SCHEMA)
        try:
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,0,'running')")
            D.upsert_item(db, 1, {
                "id": "tt:bp1",
                "kind": "video",
                "platform": "tiktok",
                "url": "https://tiktok.com/@coach/video/1",
                "title": "Gym vs home pushup split comparison",
                "text": "Gym vs home pushup split comparison",
                "author": "coach_alex",
                "published_at": 1_759_000_000,
                "niches": ["fitness"],
                "metrics": {"views": 25_000},
            })
            db.commit()
            item = db.execute("SELECT * FROM items WHERE id='tt:bp1'").fetchone()

            d_ok = {
                "visual": "split-screen",
                "is_original_creator": True,
                "speaker_on_camera": False,
                "has_screen_ui": False,
                "hook_visual_type": "side_by_side_split",
                "format_blueprint": "Split-screen gym vs home comparison with text callouts at top",
                "what_happens": "Side-by-side comparison of gym and home pushups.",
                "structure": ["Opens on split screen", "Shows gym version", "Shows home version"],
                "_frames": 4,
            }
            fixed = describe._check(db, 1, item, d_ok)
            self.assertEqual(fixed, 0)
            self.assertEqual(d_ok["visual"], "split screen or comparison")
            self.assertEqual(
                d_ok["format_blueprint"],
                "Split-screen gym vs home comparison with text callouts at top",
            )

            d_bad = {
                "visual": "split screen or comparison",
                "format_blueprint": "Burns 850 calories in 120 seconds with split screen",
                "what_happens": "Simple split screen.",
                "structure": [],
                "_frames": 0,
            }
            fixed_bad = describe._check(db, 1, item, d_bad)
            self.assertGreaterEqual(fixed_bad, 1)
            self.assertEqual(d_bad["format_blueprint"], "")
        finally:
            db.close()


class ThumbnailFirstVLMClassifierTests(unittest.TestCase):
    def test_classify_thumbnail_visual_gracefully_noops_without_llm_key(self):
        saved_env = {k: os.environ.get(k) for k in ("LLM_API_KEY", "LLM_COMMAND", "PUBLIK_KEY")}
        try:
            for k in saved_env:
                os.environ.pop(k, None)
            with mock.patch.object(llm, "chat", describe._DEFAULT_LLM_CHAT):
                with mock.patch("researcher.account.publik_key", return_value=""):
                    with mock.patch.object(describe, "fetch_bytes") as mock_fetch:
                        res = describe.classify_thumbnail_visual(
                            "https://example.com/thumb.jpg",
                            caption="3 morning habits",
                            platform="tiktok",
                        )
            self.assertIsNone(res)
            mock_fetch.assert_not_called()
        finally:
            for k, v in saved_env.items():
                if v is not None:
                    os.environ[k] = v

    def test_classify_thumbnail_visual_normalizes_mocked_vlm_reply(self):
        fake_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
        reply = json.dumps({
            "visual": "split-screen",
            "is_original_creator": True,
            "speaker_on_camera": False,
            "has_screen_ui": False,
            "hook_visual_type": "side_by_side_split",
            "format_blueprint": "Split-screen gym vs home comparison with text callouts at top",
        })
        item = {
            "id": "tt:999",
            "platform": "tiktok",
            "author": "fitcreator",
            "title": "Gym vs home workout comparison",
            "text": "Gym vs home workout comparison #workout",
        }
        with mock.patch.object(llm, "chat", return_value=reply) as mock_chat:
            res = describe.classify_thumbnail_visual(item, image_bytes=fake_jpeg)

        self.assertIsNotNone(res)
        mock_chat.assert_called_once()
        self.assertEqual(res["visual"], "split screen or comparison")
        self.assertTrue(res["is_original_creator"])
        self.assertFalse(res["speaker_on_camera"])
        self.assertFalse(res["has_screen_ui"])
        self.assertEqual(res["hook_visual_type"], "side_by_side_split")
        self.assertEqual(res["_frames"], 1)
        self.assertEqual(res["_source"], "thumbnail")

    def test_classify_thumbnail_visual_handles_local_file_and_errors_gracefully(self):
        png_path = os.path.join(_MOD_TMP, "cover.png")
        with open(png_path, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * 24)

        reply = json.dumps({
            "visual": "movie clip",
            "is_original_creator": True,
            "speaker_on_camera": True,
        })
        with mock.patch.object(llm, "chat", return_value=reply):
            res = describe.classify_thumbnail_visual(png_path, caption="Iconic cinema moment")
        self.assertIsNotNone(res)
        self.assertEqual(res["visual"], "movie or tv clip")
        self.assertFalse(res["is_original_creator"])
        self.assertFalse(res["speaker_on_camera"])

        # Bad JSON or exception gracefully returns None
        with mock.patch.object(llm, "chat", return_value="not json"):
            self.assertIsNone(describe.classify_thumbnail_visual(png_path))
        with mock.patch.object(llm, "chat", side_effect=RuntimeError("boom")):
            self.assertIsNone(describe.classify_thumbnail_visual(png_path))
        with mock.patch.object(llm, "chat", return_value=reply):
            self.assertIsNone(describe.classify_thumbnail_visual({"id": "tt:no_thumb", "platform": "tiktok"}))


class ArchetypeVideoTypeRecognitionTests(unittest.TestCase):
    def test_movie_or_tv_clip_hard_excluded_as_clipping_repost_slop(self):
        excl, reason = archetypes.detect_excluded_format(
            "movie or tv clip",
            "Founder advice that changed my life",
            duration_s=35.0,
        )
        self.assertTrue(excl)
        self.assertEqual(reason, "clipping_repost_slop")

        cls = archetypes.classify_item_archetype(
            "movie or tv clip",
            "Founder advice that changed my life",
            duration_s=35.0,
        )
        self.assertTrue(cls["excluded"])
        self.assertEqual(cls["excluded_reason"], "clipping_repost_slop")
        self.assertFalse(cls["verified"])
        self.assertEqual(cls["compatible_with"], [])

        for arch in archetypes.CONCRETE_ARCHETYPES:
            fit = archetypes.archetype_fit_score("movie or tv clip", "Iconic dialogue scene", 35.0, arch)
            self.assertFalse(fit["matches"], f"movie or tv clip must never match {arch}")

    def test_demonstration_or_workout_routes_to_verified_ugc_not_talking_head(self):
        cls = archetypes.classify_item_archetype(
            "demonstration or workout",
            "3 core exercises you can do at home with zero equipment",
            duration_s=32.0,
            desc_meta={
                "is_original_creator": True,
                "speaker_on_camera": False,
                "has_screen_ui": False,
                "hook_visual_type": "physical_demo",
            },
        )
        self.assertEqual(cls["archetype"], "ugc")
        self.assertTrue(cls["verified"])
        self.assertFalse(cls["excluded"])
        self.assertIn("ugc", cls["compatible_with"])
        self.assertNotIn("talking_head", cls["compatible_with"])

    def test_split_screen_or_comparison_routes_to_ugc_or_product_demo_verified(self):
        ugc_split = archetypes.classify_item_archetype(
            "split screen or comparison",
            "Gym vs home chest workout comparison routine",
            duration_s=28.0,
            desc_meta={
                "is_original_creator": True,
                "speaker_on_camera": False,
                "has_screen_ui": False,
                "hook_visual_type": "side_by_side_split",
            },
        )
        self.assertEqual(ugc_split["archetype"], "ugc")
        self.assertTrue(ugc_split["verified"])
        self.assertFalse(ugc_split["excluded"])
        self.assertIn("ugc", ugc_split["compatible_with"])

        demo_split = archetypes.classify_item_archetype(
            "split screen or comparison",
            "Manual spreadsheet vs Cursor AI workflow before and after",
            duration_s=34.0,
            desc_meta={
                "is_original_creator": True,
                "speaker_on_camera": False,
                "has_screen_ui": True,
                "hook_visual_type": "side_by_side_split",
            },
        )
        self.assertEqual(demo_split["archetype"], "product_demo")
        self.assertTrue(demo_split["verified"])
        self.assertFalse(demo_split["excluded"])
        self.assertIn("product_demo", demo_split["compatible_with"])

    def test_desc_meta_is_original_creator_false_immediately_excluded(self):
        cls = archetypes.classify_item_archetype(
            "talking head",
            "3 habits that made me a better founder #startup #advice",
            duration_s=40.0,
            desc_meta={
                "is_original_creator": False,
                "speaker_on_camera": True,
                "hook_visual_type": "repost_clip",
            },
        )
        self.assertTrue(cls["excluded"])
        self.assertEqual(cls["excluded_reason"], "clipping_repost_slop")
        self.assertFalse(cls["verified"])
        self.assertEqual(cls["compatible_with"], [])

    def test_desc_meta_speaker_on_camera_false_blocks_talking_head_verification(self):
        # Even if visual says "talking head", speaker_on_camera=False must NEVER verify talking_head
        cls = archetypes.classify_item_archetype(
            "talking head",
            "3 mindset mistakes founders make every week #founder #advice",
            duration_s=38.0,
            desc_meta={
                "is_original_creator": True,
                "speaker_on_camera": False,
                "has_screen_ui": False,
            },
        )
        self.assertFalse(cls["verified"] and cls["archetype"] == "talking_head")
        self.assertFalse(cls["verified"])
        self.assertNotIn("talking_head", cls["compatible_with"])

        # Real talking head with confirmed speaker_on_camera=True DOES verify
        real_th = archetypes.classify_item_archetype(
            "talking head",
            "3 mindset mistakes founders make every week #founder #advice",
            duration_s=38.0,
            desc_meta={
                "is_original_creator": True,
                "speaker_on_camera": True,
                "has_screen_ui": False,
            },
        )
        self.assertEqual(real_th["archetype"], "talking_head")
        self.assertTrue(real_th["verified"])
        self.assertFalse(real_th["excluded"])

        # Un-VLM'd (visual=None) advice caption still never verifies talking_head
        unvlmed = archetypes.classify_item_archetype(
            None,
            "3 mindset mistakes founders make every week #founder #advice",
            duration_s=38.0,
        )
        self.assertEqual(unvlmed["archetype"], "talking_head")
        self.assertFalse(unvlmed["verified"])

    def test_tightened_slop_filters_reject_memes_bert_wang_and_shubole(self):
        slop_cases = [
            (None, "Wait for it 😂 #viral #trending #meme #funny", None, "generic_viral_junk"),
            ("other", "Bro really did that #meme #funny #viral #trending #fyp", None, "generic_viral_junk"),
            (None, "Reaction clip when Monday hits #reaction #funny #viral", None, "generic_viral_junk"),
            (None, "Bert Wang stuns the judges with his performance on America's Got Talent", "talent_daily", "clipping_repost_slop"),
            ("talking head", "Unbelievable audition golden buzzer moment", "Bert Wang", "clipping_repost_slop"),
            (None, "SHUBOLE portable mini gadget 50% off link in bio", "shubole_store", "clipping_repost_slop"),
            ("other", "SHUBOLE magnetic neck light gadget deal", "deals_hub", "clipping_repost_slop"),
        ]
        for vis, txt, auth, expected_reason in slop_cases:
            with self.subTest(txt=txt, auth=auth):
                excl, reason = archetypes.detect_excluded_format(vis, txt, duration_s=24.0, author=auth)
                self.assertTrue(excl, f"Expected exclusion for {txt!r} (author={auth!r})")
                self.assertIn(reason, ("clipping_repost_slop", "generic_viral_junk"))
                cls = archetypes.classify_item_archetype(vis, txt, duration_s=24.0, author=auth)
                self.assertTrue(cls["excluded"])
                self.assertFalse(cls["verified"])

    def test_substantive_creator_content_with_viral_tags_not_falsely_excluded(self):
        legit_cases = [
            ("screen recording or app demo", "How I automate invoices in Cursor in 30s #viral #trending", "dev_maya", "product_demo"),
            ("podcast or interview clip", "Podcast ep 18 funny moment with guest on startup pricing #viral #funny #podcast", "founder_pod", "viral_clip"),
            ("talking head", "3 skincare routine mistakes dermatologists hate #viral #trending #skincare", "dr_skin", "ugc"),
        ]
        for vis, txt, auth, expected_arch in legit_cases:
            with self.subTest(txt=txt):
                excl, reason = archetypes.detect_excluded_format(vis, txt, duration_s=35.0, author=auth)
                self.assertFalse(excl, f"Unexpected exclusion ({reason}) for {txt!r}")
                cls = archetypes.classify_item_archetype(vis, txt, duration_s=35.0, author=auth)
                self.assertFalse(cls["excluded"])
                self.assertTrue(cls["verified"])
                self.assertEqual(cls["archetype"], expected_arch)

    def test_thumbnail_vlm_output_feeds_directly_into_classify_item_archetype(self):
        fake_jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 24
        stick_fig_reply = json.dumps({
            "visual": "stick figure animation",
            "is_original_creator": False,
            "speaker_on_camera": False,
            "has_screen_ui": False,
            "hook_visual_type": "repost_clip",
            "format_blueprint": "Stick-figure cartoon explaining productivity tip",
        })
        with mock.patch.object(llm, "chat", return_value=stick_fig_reply):
            thumb_meta = describe.classify_thumbnail_visual(
                {"id": "tt:stick1", "platform": "tiktok", "title": "3 habits to fix your focus"},
                image_bytes=fake_jpeg,
            )
        cls = archetypes.classify_item_archetype(
            None,
            "3 habits to fix your focus",
            duration_s=26.0,
            desc_meta=thumb_meta,
        )
        self.assertTrue(cls["excluded"])
        self.assertEqual(cls["excluded_reason"], "clipping_repost_slop")
        self.assertFalse(cls["verified"])
        self.assertEqual(cls["compatible_with"], [])


if __name__ == "__main__":
    unittest.main()
