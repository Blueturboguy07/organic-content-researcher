"""End-to-end integration tests for Built-for-Scale 4-Archetype v4 engine in niche.py and why_viral.py."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import atexit
import contextlib
import copy
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="content_type_int_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "default.sqlite")

try:
    from tests import test_rulings as R
except ImportError:
    import test_rulings as R

from researcher import (  # noqa: E402
    archetypes,
    db as D,
    describe,
    links,
    llm,
    measure,
    niche,
    providers,
    scale_signals,
    spend,
    util,
    why_viral,
)
from researcher.collectors import social as social_collectors, video as video_collectors  # noqa: E402
from researcher.providers.apify import ApifyProvider  # noqa: E402


def _sample_wv_reply(quote_word: str = "workflow") -> dict:
    criteria = {
        key: {"score": 4, "why": f"strong {key}"}
        for key, _, _, _ in why_viral.CRITERIA
    }
    return {
        "breakdown": {
            "concept": f"Demonstrates a {quote_word} setup from start to finish.",
            "format": "screen recording with facecam",
            "viral_driver": "Immediate outcome proof in the opening seconds",
            "share_trigger": "practical_save",
            "hook": {
                "visual": "editor terminal open on screen",
                "on_screen_text": "",
                "audio": f"Here is the exact {quote_word} setup.",
                "why": "Opens directly on the concrete problem and result.",
            },
            "beats": [
                {"t": 0.0, "what": "opens on concrete problem"},
                {"t": 4.0, "what": "shows step by step execution"},
                {"t": 12.0, "what": "reveals completed output"},
            ],
            "retention": ["open loop", "reveal"],
            "reward": {"type": "education", "what": "repeatable setup"},
            "ending": "shows final output cleanly",
            "sound_off": "works muted due to clear visual progression",
            "borrow": "open with concrete outcome then show three fast steps",
        },
        "scorecard": {
            "criteria": criteria,
            "compliance": {"score": 5, "why": "accurate and accessible"},
            "summary": "Clear tactical hook and fast payoff.",
            "fix_first": "tighten the transition into the final reveal",
        },
    }


def _make_niche_llm(quote_word: str = "workflow", profile_tags=None, profile_queries=None):
    tags = list(profile_tags or ["coding", "automation"])
    queries = list(profile_queries or ["coding automation"])
    desc_idx = [0]

    def _chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
        if stage == "profile":
            if isinstance(content, str) and "Videos that fit so far:" in content:
                return json.dumps({"youtube_queries": ["specific automation demo"]})
            return json.dumps({
                "what": f"short videos about {quote_word}",
                "audience": "creators and builders",
                "hashtags": tags,
                "search_queries": queries,
            })
        if stage in ("judge", "judge_strong"):
            out = []
            for bid, _chunk in R._parse_batch_sections(content):
                out.append({
                    "id": bid,
                    "relevance": 5,
                    "sure": 0.95,
                    "reason": f"teaches {quote_word} clearly",
                })
            return json.dumps(out)
        if stage == "describe":
            desc_idx[0] += 1
            return json.dumps({
                "hook_quote": "",
                "hook_source": "none",
                "hook_type": "demo",
                "structure": ["hook", "demo", "payoff"],
                "format_label": f"format_{desc_idx[0] % 3}",
                "format_visual": "screen recording with facecam",
                "what_happens": f"creator demonstrates {quote_word}",
                "onscreen_text": [],
                "language": "en",
                "cta": "",
            })
        if stage == "why_viral":
            return json.dumps(_sample_wv_reply(quote_word=quote_word))
        return "{}"

    return _chat


def _make_yt_items(word: str, count: int = 5):
    now_ts = util.now()
    items = []
    for i in range(1, count + 1):
        vid = f"yt_v4_{word[:4]}_{i}"
        title = (
            f"How I automate {word} in {10 + i} steps vs manual work"
            if i % 2 == 1
            else f"Honest {word} breakdown clip {i}"
        )
        it = R._yt_item(
            i,
            title,
            views=60_000 + i * 15_000,
            channel_median=8_000,
            channel_count=18,
        )
        it["published_at"] = now_ts - 5 * 86400
        it["id"] = f"yt:{vid}"
        it["url"] = f"https://youtube.com/shorts/{vid}"
        it["author"] = f"creator_{word[:4]}_{i}"
        it["duration"] = 28.0 + i * 3.0
        it["text"] = f"Full {word} walkthrough and setup notes #{word}"
        it.setdefault("extra", {})["platform_language"] = "en"
        items.append(it)
    return items


class ContentTypeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="v4_int_case_")
        self._old_db = D.DB_PATH
        self._old_ocr_db = os.environ.get("OCR_DB")
        self._old_ledger = social_collectors.LEDGER_PATH
        D.DB_PATH = os.path.join(self._tmp, "store.sqlite")
        os.environ["OCR_DB"] = D.DB_PATH
        social_collectors.LEDGER_PATH = os.path.join(self._tmp, "ledger.jsonl")

    def tearDown(self):
        D.DB_PATH = self._old_db
        if self._old_ocr_db is None:
            os.environ.pop("OCR_DB", None)
        else:
            os.environ["OCR_DB"] = self._old_ocr_db
        social_collectors.LEDGER_PATH = self._old_ledger
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _run_cli(self, argv):
        out_io, err_io = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_io), contextlib.redirect_stderr(err_io):
            try:
                rc = niche.cli(list(argv))
            except SystemExit as ex:
                rc = ex.code if isinstance(ex.code, int) else 2
        return rc, out_io.getvalue(), err_io.getvalue()

    def _run_wv_cli(self, argv):
        out_io, err_io = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_io), contextlib.redirect_stderr(err_io):
            try:
                rc = why_viral.cli(list(argv))
            except SystemExit as ex:
                rc = ex.code if isinstance(ex.code, int) else 2
        return rc, out_io.getvalue(), err_io.getvalue()

    # ---------- 1. CLI & Argument Validation Tests ----------

    def test_01_niche_cli_rejects_skit_pov_exit_2(self):
        rc, _out, err = self._run_cli(["funny office pov", "--content-type", "skit_pov", "--free-only"])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.lower())
        self.assertIn("skit_pov", err)

    def test_02_niche_cli_rejects_visual_montage_exit_2(self):
        rc, _out, err = self._run_cli(["cinematic coffee b-roll", "--content-type", "visual_montage", "--free-only"])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.lower())
        self.assertIn("visual_montage", err)

    def test_03_niche_cli_rejects_invalid_xyz_exit_2(self):
        rc, _out, err = self._run_cli(["startup tips", "--content-type", "invalid_xyz", "--free-only"])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.lower())

    def test_04_niche_cli_rejects_invalid_demo_submode_exit_2(self):
        rc, _out, err = self._run_cli([
            "cursor coding demo",
            "--content-type", "product_demo",
            "--demo-submode", "not_a_submode",
            "--free-only",
        ])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.lower())

    def test_05_niche_cli_rejects_demo_submode_on_non_product_demo_exit_2(self):
        rc, _out, err = self._run_cli([
            "skincare routine",
            "--content-type", "ugc",
            "--demo-submode", "workflow_automation",
            "--free-only",
        ])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.lower())

    def test_06_niche_run_direct_rejects_deferred_and_invalid_types(self):
        for bad in ("skit_pov", "visual_montage", "invalid_xyz"):
            err_io = io.StringIO()
            with contextlib.redirect_stderr(err_io):
                rc = niche.run("test niche", content_type=bad, free_only=True)
            self.assertEqual(rc, 2)
            self.assertTrue(err_io.getvalue().strip().startswith("error:"))

    def test_07_why_viral_cli_rejects_deferred_and_invalid_types_exit_2(self):
        for bad in ("skit_pov", "visual_montage", "invalid_xyz"):
            rc, _out, err = self._run_wv_cli(["nonexistent_item", "--content-type", bad])
            self.assertEqual(rc, 2)
            self.assertIn("error:", err.lower())

    def test_08_why_viral_cli_rejects_bad_submode_exit_2(self):
        rc, _out, err = self._run_wv_cli([
            "nonexistent_item",
            "--content-type", "product_demo",
            "--demo-submode", "wrong_sub",
        ])
        self.assertEqual(rc, 2)
        self.assertIn("error:", err.lower())

    # ---------- 2. End-to-End Niche + Why-Viral Runs for All 4 Archetypes + Submodes ----------

    def _execute_mocked_niche_e2e(
        self,
        label: str,
        content_type: str = "auto",
        demo_submode: str | None = None,
        why_viral_flag: bool = True,
        use_cli: bool = False,
    ) -> tuple[int, dict, list]:
        out_path = os.path.join(self._tmp, f"out_{content_type}_{demo_submode or 'none'}.json")
        yt_items = _make_yt_items("workflow", count=5)
        captured_profiles = []

        def _fake_yt(db, wide=False):
            ov = util.APPS_OVERRIDE or {}
            if ov:
                captured_profiles.append(copy.deepcopy(next(iter(ov.values()))))
            return copy.deepcopy(yt_items), []

        def _fake_check_many(db, urls, fresh=True):
            t_now = util.now()
            out = {}
            for u in urls:
                db.execute("INSERT OR REPLACE INTO link_checks VALUES(?,?,?,?)", (u, 1, 200, t_now))
                out[u] = True
            db.commit()
            return out

        with (
            mock.patch.object(video_collectors, "youtube", side_effect=_fake_yt),
            mock.patch.object(describe, "frames_for", return_value=([], "")),
            mock.patch.object(links, "check_many", side_effect=_fake_check_many),
            mock.patch.object(llm, "chat", side_effect=_make_niche_llm("workflow")),
        ):
            out_io, err_io = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out_io), contextlib.redirect_stderr(err_io):
                if use_cli:
                    argv = [label, "--k", "4", "--free-only", "--out", out_path]
                    if content_type != "auto":
                        argv.extend(["--content-type", content_type])
                    if demo_submode is not None:
                        argv.extend(["--demo-submode", demo_submode])
                    if why_viral_flag:
                        argv.append("--why-viral")
                    rc = niche.cli(argv)
                else:
                    rc = niche.run(
                        niche_arg=label,
                        k=4,
                        free_only=True,
                        out_path=out_path,
                        why_viral_flag=why_viral_flag,
                        content_type=content_type,
                        demo_submode=demo_submode,
                    )

        with open(out_path, encoding="utf8") as f:
            loaded = json.load(f)
        conn = D.connect()
        try:
            problems = niche.check(conn, loaded)
        finally:
            conn.close()
        self.assertEqual(problems, [])
        return rc, loaded, captured_profiles

    def test_09_e2e_ugc_archetype(self):
        rc, data, profs = self._execute_mocked_niche_e2e(
            "honest skincare workflow review",
            content_type="ugc",
            why_viral_flag=True,
            use_cli=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["content_type"]["requested"], "ugc")
        self.assertEqual(data["content_type"]["resolved"], "ugc")
        self.assertIsNone(data["content_type"]["submode"])
        self.assertEqual(len(data["references"]), 4)
        self.assertTrue(any("honest review" in q.lower() for q in profs[0]["youtube_queries"]))
        for ref in data["references"]:
            aa = ref["why_viral"]["archetype_analysis"]
            self.assertEqual(aa["archetype"], "ugc")
            self.assertIn("comparative_elo", aa)
            self.assertIn("predicted_viral_rank", aa)

    def test_10_e2e_talking_head_archetype(self):
        rc, data, profs = self._execute_mocked_niche_e2e(
            "startup founder workflow advice",
            content_type="talking_head",
            why_viral_flag=True,
            use_cli=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["content_type"]["resolved"], "talking_head")
        self.assertTrue(any("mistakes" in q.lower() or "stop doing" in q.lower() for q in profs[0]["youtube_queries"]))
        ranks = [r["why_viral"]["archetype_analysis"]["predicted_viral_rank"] for r in data["references"]]
        self.assertEqual(sorted(ranks), [1, 2, 3, 4])

    def test_11_e2e_product_demo_workflow_automation(self):
        rc, data, profs = self._execute_mocked_niche_e2e(
            "automating coding workflow with Cursor AI",
            content_type="product_demo",
            demo_submode="workflow_automation",
            why_viral_flag=True,
            use_cli=False,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["content_type"]["requested"], "product_demo")
        self.assertEqual(data["content_type"]["resolved"], "product_demo")
        self.assertEqual(data["content_type"]["submode"], "workflow_automation")
        self.assertTrue(any("automate" in q.lower() or "workflow" in q.lower() for q in profs[0]["youtube_queries"]))
        for ref in data["references"]:
            aa = ref["why_viral"]["archetype_analysis"]
            self.assertEqual(aa["archetype"], "product_demo")
            self.assertEqual(aa["submode"], "workflow_automation")
            self.assertAlmostEqual(sum(aa["rubric_weights"].values()), 1.0, places=5)
            self.assertIsInstance(aa["comparative_elo"], float)
            self.assertIn(aa["predicted_viral_rank"], {1, 2, 3, 4})

    def test_12_e2e_product_demo_before_after_pain_killer(self):
        rc, data, _ = self._execute_mocked_niche_e2e(
            "spreadsheet cleanup workflow",
            content_type="product_demo",
            demo_submode="before_after_pain_killer",
            why_viral_flag=True,
            use_cli=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["content_type"]["submode"], "before_after_pain_killer")
        self.assertEqual(data["references"][0]["why_viral"]["archetype_analysis"]["submode"], "before_after_pain_killer")

    def test_13_e2e_product_demo_founder_build_in_public(self):
        rc, data, _ = self._execute_mocked_niche_e2e(
            "shipping saas workflow feature",
            content_type="product_demo",
            demo_submode="founder_build_in_public",
            why_viral_flag=True,
            use_cli=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["content_type"]["submode"], "founder_build_in_public")
        self.assertEqual(data["references"][0]["why_viral"]["archetype_analysis"]["submode"], "founder_build_in_public")

    def test_14_e2e_product_demo_tactical_use_case(self):
        rc, data, _ = self._execute_mocked_niche_e2e(
            "cursor coding workflow",
            content_type="product_demo",
            demo_submode="tactical_use_case",
            why_viral_flag=True,
            use_cli=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["content_type"]["submode"], "tactical_use_case")
        self.assertEqual(data["references"][0]["why_viral"]["archetype_analysis"]["submode"], "tactical_use_case")

    def test_15_e2e_viral_clip_archetype(self):
        rc, data, profs = self._execute_mocked_niche_e2e(
            "startup podcast workflow clip",
            content_type="viral_clip",
            why_viral_flag=True,
            use_cli=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["content_type"]["resolved"], "viral_clip")
        self.assertTrue(any("podcast" in q.lower() or "interview" in q.lower() for q in profs[0]["youtube_queries"]))
        for ref in data["references"]:
            self.assertEqual(ref["why_viral"]["archetype_analysis"]["archetype"], "viral_clip")

    def test_16_e2e_auto_archetype_preserves_profile_queries_and_records_classification(self):
        rc, data, profs = self._execute_mocked_niche_e2e(
            "automating coding workflow with Cursor AI and Claude Code",
            content_type="auto",
            why_viral_flag=True,
            use_cli=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["content_type"]["requested"], "auto")
        self.assertEqual(data["content_type"]["resolved"], "product_demo")
        self.assertEqual(data["content_type"]["submode"], "workflow_automation")
        # In auto mode, deterministic profile queries from _build_profile remain untouched
        self.assertEqual(profs[0]["youtube_queries"], ["coding automation"])

    def test_17_recompute_preserves_stored_content_type_metadata(self):
        rc, _data, _ = self._execute_mocked_niche_e2e(
            "founder podcast workflow interview",
            content_type="viral_clip",
            why_viral_flag=False,
            use_cli=False,
        )
        self.assertEqual(rc, 0)
        recomp_out = os.path.join(self._tmp, "recomputed.json")
        conn = D.connect()
        try:
            run_id = conn.execute("SELECT MAX(id) FROM runs").fetchone()[0]
        finally:
            conn.close()
        with contextlib.redirect_stdout(io.StringIO()):
            rc2 = niche.recompute(run_id, k=4, out_path=recomp_out)
        self.assertEqual(rc2, 0)
        with open(recomp_out, encoding="utf8") as f:
            recomp_data = json.load(f)
        self.assertEqual(recomp_data["content_type"]["resolved"], "viral_clip")

    # ---------- 3. Profile Augmentation & Explicit Override Tests ----------

    def test_18_augment_profile_respects_explicit_tags_and_queries(self):
        base_prof = {
            "youtube_queries": ["custom_q1"],
            "youtube_hashtags": ["customtag"],
            "social_hashtags": ["customtag"],
        }
        aug_locked = niche._augment_profile_for_archetype(
            base_prof,
            "skincare routine",
            "ugc",
            None,
            explicit_tags=True,
            explicit_queries=True,
        )
        self.assertEqual(aug_locked["youtube_queries"], ["custom_q1"])
        self.assertEqual(aug_locked["social_hashtags"], ["customtag"])

        aug_open = niche._augment_profile_for_archetype(
            base_prof,
            "skincare routine",
            "ugc",
            None,
            explicit_tags=False,
            explicit_queries=False,
        )
        self.assertGreater(len(aug_open["youtube_queries"]), 1)
        self.assertIn("custom_q1", aug_open["youtube_queries"])
        self.assertGreater(len(aug_open["social_hashtags"]), 1)

    # ---------- 4. Route D Instagram Creator-Reel Baseline Backfill Tests ----------

    def test_19_route_d_apify_ig_creator_baseline_backfill_unlocks_outliers(self):
        now_ts = util.now()
        ig_hashtag_items = [
            {
                "id": "ig:hit_top1",
                "kind": "video",
                "platform": "instagram",
                "url": "https://www.instagram.com/reel/C9abcDEF123/",
                "title": "How I automate workflow in 3 steps",
                "text": "How I automate workflow in 3 steps #workflow",
                "author": "ig_founder_a",
                "published_at": now_ts - 3 * 86400,
                "fetched_at": now_ts,
                "duration": 30.0,
                "metrics": {"views": 120_000, "likes": 4_000, "comments": 120},
                "extra": {"video_url": "https://cdn.example.com/a.mp4"},
                "niches": ["workflow"],
            },
            {
                "id": "ig:hit_top2",
                "kind": "video",
                "platform": "instagram",
                "url": "https://www.instagram.com/reel/C9abcDEF124/",
                "title": "My daily workflow automation setup",
                "text": "My daily workflow automation setup #workflow",
                "author": "ig_founder_b",
                "published_at": now_ts - 4 * 86400,
                "fetched_at": now_ts,
                "duration": 28.0,
                "metrics": {"views": 85_000, "likes": 3_100, "comments": 90},
                "extra": {"video_url": "https://cdn.example.com/b.mp4"},
                "niches": ["workflow"],
            },
            {
                "id": "ig:hit_top3_skipped_cap2",
                "kind": "video",
                "platform": "instagram",
                "url": "https://www.instagram.com/reel/C9abcDEF125/",
                "title": "Third creator workflow tip",
                "text": "Third creator workflow tip #workflow",
                "author": "ig_founder_c",
                "published_at": now_ts - 4 * 86400,
                "fetched_at": now_ts,
                "duration": 25.0,
                "metrics": {"views": 40_000, "likes": 1_200, "comments": 30},
                "extra": {},
                "niches": ["workflow"],
            },
            {
                "id": "ig:low_views_skipped",
                "kind": "video",
                "platform": "instagram",
                "url": "https://www.instagram.com/reel/C9abcDEF126/",
                "title": "Tiny reel",
                "text": "Tiny reel",
                "author": "ig_tiny",
                "published_at": now_ts - 2 * 86400,
                "fetched_at": now_ts,
                "duration": 20.0,
                "metrics": {"views": 450, "likes": 10, "comments": 1},
                "extra": {},
                "niches": ["workflow"],
            },
        ]

        real_apify = ApifyProvider("fake-apify-token-not-real")
        baseline_calls = []

        def _fake_search(platform, tag, limit, **kwargs):
            if platform == "instagram":
                return copy.deepcopy(ig_hashtag_items), len(ig_hashtag_items) * spend.APIFY_COST_MICROS["instagram_per_item"]
            return [], 0

        def _fake_creator_reels(handle, limit=18, *, conn=None, run_id=None, ledger=None, ledger_path=None, token=None):
            baseline_calls.append((handle, limit, token))
            unit = spend.APIFY_COST_MICROS["instagram_reel_per_item"]

            def _op():
                reels = []
                for idx in range(1, 7):
                    reels.append({
                        "id": f"ig:{handle}_bl_{idx}",
                        "kind": "video",
                        "platform": "instagram",
                        "url": f"https://www.instagram.com/reel/BL{handle[:4]}{idx:04d}/",
                        "title": f"Older post {idx}",
                        "text": f"Older post {idx}",
                        "author": handle,
                        "published_at": now_ts - (10 + idx) * 86400,
                        "fetched_at": now_ts,
                        "duration": 22.0,
                        "metrics": {"views": 10_000, "likes": 300, "comments": 10},
                        "extra": {},
                    })
                return reels, len(reels) * unit

            return spend.paid_call(ledger, limit * unit, _op, note=f"test_bl:{handle}")

        conn = D.connect()
        try:
            run_id = conn.execute("INSERT INTO runs(started_at, status, stats) VALUES(?,?,?)", (now_ts, "running", "{}")).lastrowid
            conn.commit()
            prof = {"social_hashtags": ["workflow"]}
            cfg = copy.deepcopy(util.config())
            cfg["social"]["enabled"] = True
            cfg["social"]["limit"] = 10
            ledger_path = os.path.join(self._tmp, "route_d_ledger.jsonl")

            with (
                mock.patch.object(providers, "get_provider", return_value=real_apify),
                mock.patch.object(real_apify, "search", side_effect=_fake_search),
                mock.patch.object(providers.apify, "instagram_creator_reels", side_effect=_fake_creator_reels),
                mock.patch.object(llm, "chat", side_effect=_make_niche_llm("workflow")),
            ):
                videos, decisions, run_committed, total_committed, _cap = niche._paid_loop(
                    conn,
                    run_id,
                    "workflow",
                    "workflow automation",
                    prof,
                    [],
                    3,
                    cfg,
                    0.50,
                    False,
                    ledger_path,
                    {},
                    set(),
                    set(),
                    [0],
                )

            # Top 2 IG authors by views (ig_founder_a: 120k, ig_founder_b: 85k) backfilled with limit=12
            self.assertEqual([c[0] for c in baseline_calls], ["ig_founder_a", "ig_founder_b"])
            self.assertTrue(all(c[1] == 12 for c in baseline_calls))
            bl_decisions = [d for d in decisions if d.get("action") == "baseline"]
            self.assertEqual(len(bl_decisions), 2)
            self.assertEqual(bl_decisions[0], {
                "action": "baseline",
                "platform": "instagram",
                "tag": "@ig_founder_a",
                "why": "creator reel baseline",
            })
            # Verify channel-median outlier >= 2x was unlocked on ig:hit_top1 and ig:hit_top2!
            by_id = {v["id"]: v for v in videos}
            self.assertIsNotNone(by_id["ig:hit_top1"]["outlier"])
            self.assertGreater(by_id["ig:hit_top1"]["outlier"], 5.0)
            self.assertIsNotNone(by_id["ig:hit_top2"]["outlier"])
            self.assertGreater(by_id["ig:hit_top2"]["outlier"], 5.0)
            # Ledger reconciliation matches run_committed
            self.assertEqual(run_committed, total_committed)
            self.assertGreater(run_committed, 0)
        finally:
            conn.close()

    def test_20_route_d_not_triggered_for_mock_non_apify_provider(self):
        fake_prov = R._FakeSearchProvider()
        conn = D.connect()
        try:
            run_id = conn.execute("INSERT INTO runs(started_at, status, stats) VALUES(?,?,?)", (util.now(), "running", "{}")).lastrowid
            conn.commit()
            prof = {"social_hashtags": ["workflow"]}
            cfg = copy.deepcopy(util.config())
            cfg["social"]["enabled"] = True
            ledger_path = os.path.join(self._tmp, "non_apify_ledger.jsonl")
            with (
                mock.patch.object(providers, "get_provider", return_value=fake_prov),
                mock.patch.object(providers.apify, "instagram_creator_reels", side_effect=AssertionError("must not call")) as m_bl,
                mock.patch.object(llm, "chat", side_effect=_make_niche_llm("workflow")),
            ):
                _videos, decisions, *_ = niche._paid_loop(
                    conn, run_id, "workflow", "workflow", prof, [], 3, cfg, 0.20, False, ledger_path, {}, set(), set(), [0]
                )
            self.assertEqual(m_bl.call_count, 0)
            self.assertFalse(any(d.get("action") == "baseline" for d in decisions))
        finally:
            conn.close()

    # ---------- 5. Spoken Hook Enrichment, URL ID Guards & Soft-Elo Ranking ----------

    def test_21_real_watch_url_id_guard_distinguishes_fake_and_real_ids(self):
        # Fake unit-test URLs -> False (zero subprocess overhead)
        self.assertFalse(why_viral._is_real_watch_url_for_subs("https://youtube.com/shorts/yt_1"))
        self.assertFalse(why_viral._is_real_watch_url_for_subs("https://youtube.com/shorts/clause18k"))
        self.assertFalse(why_viral._is_real_watch_url_for_subs("https://youtube.com/shorts/db-proof-url"))
        self.assertFalse(why_viral._is_real_watch_url_for_subs("https://www.tiktok.com/@u/video/12345"))
        # Real platform watch URLs -> True
        self.assertTrue(why_viral._is_real_watch_url_for_subs("https://www.youtube.com/shorts/dQw4w9WgXcQ"))
        self.assertTrue(why_viral._is_real_watch_url_for_subs("https://www.youtube.com/watch?v=aqz-KE-bpKQ"))
        self.assertTrue(why_viral._is_real_watch_url_for_subs("https://www.tiktok.com/@creator/video/7412345678901234567"))
        self.assertTrue(why_viral._is_real_watch_url_for_subs("https://www.instagram.com/reel/C9xYzAbCdEf/"))

    def test_22_inline_spoken_vtt_populates_spoken_hook_and_persists_to_db(self):
        vtt_text = (
            "WEBVTT\n\n"
            "00:00:00.120 --> 00:00:02.400\n"
            "Stop writing boilerplate manually\u2014automate 3 workflows in Cursor.\n\n"
            "00:00:02.500 --> 00:00:06.200\n"
            "Here is the exact workflow setup I run before every pull request.\n"
        )
        conn = D.connect()
        try:
            item = {
                "id": "yt:vtt_inline_1",
                "kind": "video",
                "platform": "youtube",
                "url": "https://youtube.com/shorts/yt_short_1",
                "author": "dev_builder",
                "title": "Cursor automation tip",
                "text": "Cursor workflow tip",
                "duration": 24.0,
                "raw": {"vtt": vtt_text},
                "metrics": {"views": 95_000},
            }
            D.upsert_item(conn, 1, item)
            conn.commit()
            with (
                mock.patch.object(describe, "frames_for", return_value=([], "")),
                mock.patch.object(llm, "chat", return_value=json.dumps(_sample_wv_reply("workflow"))),
            ):
                res = why_viral.analyze_item(
                    conn,
                    1,
                    item,
                    niche_label="Cursor AI coding workflow",
                    content_type="product_demo",
                    demo_submode="workflow_automation",
                )

            aa = res["archetype_analysis"]
            self.assertEqual(aa["archetype"], "product_demo")
            self.assertEqual(aa["submode"], "workflow_automation")
            sh = aa["spoken_hook"]
            self.assertTrue(sh["has_transcript"])
            self.assertIn("automate 3 workflows", sh["hook_0_3s_text"])
            self.assertAlmostEqual(sh["time_to_first_word_sec"], 0.12, places=2)
            self.assertGreater(sh["wpm_0_3s"], 60.0)
            self.assertGreater(len(aa["top_drivers"]), 0)

            # Confirm saved into transcripts table
            trow = conn.execute("SELECT text FROM transcripts WHERE item_id='yt:vtt_inline_1'").fetchone()
            self.assertIsNotNone(trow)
            self.assertIn("automate 3 workflows", trow["text"])
        finally:
            conn.close()

    def test_23_live_sub_fetch_invoked_when_forced_on_real_11char_yt_url(self):
        conn = D.connect()
        try:
            item = {
                "id": "yt:dQw4w9WgXcQ",
                "kind": "video",
                "platform": "youtube",
                "url": "https://www.youtube.com/shorts/dQw4w9WgXcQ",
                "author": "founder_pod",
                "title": "Why most cofounders split in year one",
                "text": "Startup interview clip",
                "duration": 42.0,
            }
            fake_tr = {
                "status": "ok",
                "source": "ytdlp_sub",
                "language": "en",
                "segments": [
                    {"start": 0.05, "end": 2.6, "text": "Why do 65% of cofounders split in year one?"},
                    {"start": 2.7, "end": 7.0, "text": "Because they avoid hard equity conversations before launch."},
                ],
                "full_text": "Why do 65% of cofounders split in year one? Because they avoid hard equity conversations before launch.",
                "speech_metrics": scale_signals.compute_speech_metrics([
                    {"start": 0.05, "end": 2.6, "text": "Why do 65% of cofounders split in year one?"},
                    {"start": 2.7, "end": 7.0, "text": "Because they avoid hard equity conversations before launch."},
                ]),
            }
            with (
                mock.patch.dict(os.environ, {"RESEARCHER_ENABLE_SPOKEN_SUBS": "force"}, clear=False),
                mock.patch.object(shutil, "which", return_value="/usr/bin/yt-dlp"),
                mock.patch.object(scale_signals, "fetch_spoken_transcript", return_value=fake_tr) as m_fetch,
                mock.patch.object(describe, "frames_for", return_value=([], "")),
                mock.patch.object(llm, "chat", return_value=json.dumps(_sample_wv_reply("equity"))),
            ):
                res = why_viral.analyze_item(
                    conn,
                    1,
                    item,
                    niche_label="startup podcast clip",
                    content_type="viral_clip",
                )
            self.assertEqual(m_fetch.call_count, 1)
            self.assertTrue(res["archetype_analysis"]["spoken_hook"]["has_transcript"])
            self.assertEqual(res["archetype_analysis"]["archetype"], "viral_clip")
        finally:
            conn.close()

    def test_24_cached_viral_analysis_recomputes_archetype_without_extra_llm_call(self):
        conn = D.connect()
        try:
            item = {
                "id": "yt:cache_switch_1",
                "kind": "video",
                "platform": "youtube",
                "url": "https://youtube.com/shorts/yt_cache_1",
                "author": "creator_1",
                "title": "How I automate workflow in 3 steps",
                "text": "Workflow setup",
                "duration": 26.0,
            }
            with (
                mock.patch.object(describe, "frames_for", return_value=([], "")),
                mock.patch.object(llm, "chat", return_value=json.dumps(_sample_wv_reply("workflow"))) as m_llm,
            ):
                r1 = why_viral.analyze_item(conn, 1, item, niche_label="workflow", content_type="talking_head")
                r2 = why_viral.analyze_item(
                    conn,
                    1,
                    item,
                    niche_label="workflow",
                    content_type="product_demo",
                    demo_submode="workflow_automation",
                )
            self.assertEqual(m_llm.call_count, 1)
            self.assertEqual(r1["archetype_analysis"]["archetype"], "talking_head")
            self.assertEqual(r2["archetype_analysis"]["archetype"], "product_demo")
            self.assertEqual(r2["archetype_analysis"]["submode"], "workflow_automation")
        finally:
            conn.close()

    def test_25_soft_elo_comparative_ranking_orders_stronger_viral_bundle_higher(self):
        conn = D.connect()
        try:
            refs_doc = {
                "schema": "references/1",
                "niche": "automating coding workflows with Cursor AI",
                "references": [
                    {
                        "id": "yt:weak_generic",
                        "platform": "youtube",
                        "url": "https://youtube.com/shorts/weak_gen",
                        "author": "c1",
                        "title": "Wait till the end unbelievable vibes",
                        "text": "link in bio subscribe for more",
                        "duration_seconds": 140.0,
                        "numbers": {"views": 25_000, "outlier": 2.6, "baseline_n": 10},
                        "reason": {"why_it_works": "2.6x median"},
                    },
                    {
                        "id": "yt:strong_tactical",
                        "platform": "youtube",
                        "url": "https://youtube.com/shorts/strong_tac",
                        "author": "c2",
                        "title": "How I automate 5 Cursor workflows in 30 seconds instead of manual edits",
                        "text": "Stop doing manual edits\u2014here is how you build automated pipelines step by step",
                        "duration_seconds": 32.0,
                        "numbers": {"views": 210_000, "outlier": 9.4, "baseline_n": 15},
                        "reason": {"why_it_works": "9.4x median"},
                    },
                ],
            }
            with (
                mock.patch.object(describe, "frames_for", return_value=([], "")),
                mock.patch.object(llm, "chat", return_value=json.dumps(_sample_wv_reply("workflow"))),
            ):
                enriched = why_viral.enrich_references_result(
                    conn,
                    1,
                    refs_doc,
                    content_type="product_demo",
                    demo_submode="workflow_automation",
                )
            aa_weak = enriched["references"][0]["why_viral"]["archetype_analysis"]
            aa_strong = enriched["references"][1]["why_viral"]["archetype_analysis"]
            self.assertEqual(aa_strong["predicted_viral_rank"], 1)
            self.assertEqual(aa_weak["predicted_viral_rank"], 2)
            self.assertGreater(aa_strong["comparative_elo"], aa_weak["comparative_elo"])
        finally:
            conn.close()

    def test_26_why_viral_cli_enriches_references_json_with_content_type(self):
        refs_in = os.path.join(self._tmp, "refs_in.json")
        refs_out = os.path.join(self._tmp, "refs_out.json")
        doc = {
            "schema": "references/1",
            "niche": "honest skincare review",
            "references": [
                {
                    "id": "yt:u1",
                    "platform": "youtube",
                    "url": "https://youtube.com/shorts/u1",
                    "author": "skin_a",
                    "title": "I tried this $14 cleanser for 30 days\u2014honest review",
                    "text": "My acne cleared after switching from harsh scrubs",
                    "duration_seconds": 28.0,
                    "numbers": {"views": 80_000, "outlier": 4.2, "baseline_n": 12},
                    "reason": {"why_it_works": "4.2x median"},
                },
                {
                    "id": "yt:u2",
                    "platform": "youtube",
                    "url": "https://youtube.com/shorts/u2",
                    "author": "skin_b",
                    "title": "Morning skincare routine update",
                    "text": "Simple moisturizer test",
                    "duration_seconds": 24.0,
                    "numbers": {"views": 45_000, "outlier": 3.1, "baseline_n": 12},
                    "reason": {"why_it_works": "3.1x median"},
                },
            ],
        }
        with open(refs_in, "w", encoding="utf8") as f:
            json.dump(doc, f)

        with (
            mock.patch.object(describe, "frames_for", return_value=([], "")),
            mock.patch.object(llm, "chat", return_value=json.dumps(_sample_wv_reply("review"))),
        ):
            rc, _out, err = self._run_wv_cli([
                refs_in,
                "--content-type", "ugc",
                "--out", refs_out,
            ])
        self.assertEqual(rc, 0, err)
        with open(refs_out, encoding="utf8") as f:
            enriched = json.load(f)
        for ref in enriched["references"]:
            aa = ref["why_viral"]["archetype_analysis"]
            self.assertEqual(aa["archetype"], "ugc")
            self.assertIn("comparative_elo", aa)
            self.assertIn("predicted_viral_rank", aa)


if __name__ == "__main__":
    unittest.main()
