"""Unit tests for Lane 1: clean_social_hashtags, tiktok_creator_videos, and small-creator breakout scoring."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    try:
        from engine.tests import _safe_env  # noqa: F401
    except ImportError:
        import _safe_env  # noqa: F401

import atexit
import email.message
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="small_creator_breakout_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "default.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from researcher import account, db as D, llm, measure, spend  # noqa: E402
from researcher.providers import apify  # noqa: E402
try:
    from tests.test_account_ceiling import answer_limits
except ImportError:
    from test_account_ceiling import answer_limits


def _fresh_db(tmpdir: str, name: str = "store.sqlite"):
    path = os.path.join(tmpdir, name)
    old = D.DB_PATH
    D.DB_PATH = path
    try:
        return D.connect()
    finally:
        D.DB_PATH = old


class _NoNetworkTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()

        def _block(*args, **kwargs):
            raise AssertionError("network connection is forbidden in tests")

        p = mock.patch.object(socket.socket, "connect", side_effect=_block)
        p.start()
        self.addCleanup(p.stop)


class _FakeHTTPResp:
    def __init__(self, payload, status: int = 200):
        if isinstance(payload, (bytes, bytearray)):
            self._raw = bytes(payload)
        else:
            self._raw = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers = {}

    def getcode(self):
        return self.status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(url: str, code: int, body: str = "request failed") -> urllib.error.HTTPError:
    hdrs = email.message.Message()
    return urllib.error.HTTPError(url, code, f"HTTP {code}", hdrs, io.BytesIO(body.encode("utf-8")))


class CleanSocialHashtagsTests(_NoNetworkTestCase):
    def test_rejects_34_char_concatenated_sentences_and_synthesizes_crisp_tags(self):
        junk = [
            "honestskincareroutineproductreview",
            "honestskincareroutineproductroutine",
            "#Honest-Skincare-Routine-Product-Review",
        ]
        out = account.clean_social_hashtags(junk, label="honest skincare routine acne review")
        self.assertGreaterEqual(len(out), 4)
        for tag in out:
            self.assertRegex(tag, r"^[a-z0-9]{3,20}$")
            self.assertNotIn("honest", tag)
            self.assertNotIn("product", tag)
        self.assertNotIn("honestskincareroutineproductreview", out)
        self.assertNotIn("honestskincareroutineproductroutine", out)
        self.assertTrue(
            {"skincareroutine", "skincarereview", "acneroutine", "skincare", "acne"} & set(out),
            msg=f"expected crisp skincare tags, got {out}",
        )

    def test_fallback_synthesis_b2b_saas_filters_filler_words(self):
        out = account.clean_social_hashtags([], label="how to get first paying customers for b2b saas")
        self.assertGreaterEqual(len(out), 3)
        for tag in out:
            self.assertRegex(tag, r"^[a-z0-9]{3,20}$")
        self.assertIn("b2bsaas", out)
        self.assertIn("saas", out)
        self.assertIn("firstcustomers", out)
        self.assertIn("startup", out)
        for filler in ("how", "get", "for", "paying"):
            self.assertNotIn(filler, out)

    def test_fallback_synthesis_ai_coding_workflow_emits_crisp_tags(self):
        out = account.clean_social_hashtags([], label="ai coding workflow automation demo")
        self.assertIn("aicoding", out)
        self.assertIn("workflow", out)
        self.assertIn("automation", out)
        self.assertIn("aitools", out)
        for tag in out:
            self.assertRegex(tag, r"^[a-z0-9]{3,20}$")

    def test_cleans_valid_tags_drops_overlong_and_too_short_and_numeric_only(self):
        raw = [
            "#Skincare",
            "ACNE_Tips",
            "ai",
            "123456",
            "a" * 20,
            "c" * 22,
            "d" * 23,
            "b" * 34,
            "retinol",
            "cerave",
            "skincare",
        ]
        out = account.clean_social_hashtags(raw)
        self.assertEqual(out, ["skincare", "acnetips", "a" * 20, "c" * 22, "retinol", "cerave"])
        # Explicit caller override preserves >22 char tag when requested
        out_explicit = account.clean_social_hashtags(["d" * 25, "skincare"], preserve_long=True)
        self.assertEqual(out_explicit, ["d" * 25, "skincare"])

    def test_make_profile_sanitizes_llm_junk_hashtags_with_label_fallback(self):
        bad_llm_reply = json.dumps({
            "audience": "People dealing with acne who want honest product reviews.",
            "what": "Short skincare routine and acne review videos.",
            "hashtags": [
                "honestskincareroutineproductreview",
                "honestskincareroutineproductroutine",
            ],
            "search_queries": ["acne skincare routine", "skincare product review"],
            "news_queries": ["skincare routine trends"],
        })
        with mock.patch.object(llm, "chat", return_value=bad_llm_reply):
            prof = account.make_profile(
                name="honest skincare routine acne review",
                line="honest skincare routine acne review",
                readme="",
            )
        tags = prof["youtube_hashtags"]
        self.assertGreaterEqual(len(tags), 3)
        self.assertEqual(prof["social_hashtags"], tags)
        for tag in tags:
            self.assertRegex(tag, r"^[a-z0-9]{3,20}$")
            self.assertNotIn("honest", tag)
        self.assertIn("skincare", tags)


class TikTokCreatorVideosTests(_NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="tt_creator_test_")
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def _raw_tt_video(
        self,
        vid: str,
        *,
        author: str = "indie_builder",
        fans: int | None = 4_200,
        top_fans: int | None = None,
        views: int = 28_500,
        text: str = "How I automated my coding workflow in 30 seconds",
        ts: str = "2026-12-10T14:00:00.000Z",
        include_url: bool = True,
    ) -> dict:
        author_meta = {"name": author} if author else {}
        if fans is not None:
            author_meta["fans"] = fans
        row = {
            "id": vid,
            "text": text,
            "createTimeISO": ts,
            "authorMeta": author_meta,
            "videoMeta": {
                "duration": 29,
                "coverUrl": f"https://cdn.example/cover_{vid}.jpg",
                "subtitleLinks": [{"language": "eng-US", "downloadLink": f"https://cdn.example/{vid}.vtt"}],
            },
            "playCount": views,
            "diggCount": 1_800,
            "commentCount": 95,
            "shareCount": 210,
            "collectCount": 340,
        }
        if include_url:
            row["webVideoUrl"] = f"https://www.tiktok.com/@{author or 'user'}/video/{vid}"
        if top_fans is not None:
            row["fans"] = top_fans
        return row

    def test_username_validation_rejects_empty_and_invalid_values(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "bad_user.jsonl"), 1_000_000)
        for bad in ("", "   ", "@", "@@@", "bad user", "user/path", "user?x=1", None, 123):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    apify.tiktok_creator_videos(bad, limit=5, ledger=ledger, token="tok")
        self.assertEqual(ledger.committed(), 0)

    def test_zero_limit_makes_no_http_call_and_spends_nothing(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "zero.jsonl"), 1_000_000)
        with mock.patch("urllib.request.urlopen") as m_open:
            items = apify.tiktok_creator_videos("@indie_builder", limit=0, ledger=ledger, token="tok")
        self.assertEqual(items, [])
        m_open.assert_not_called()
        self.assertEqual(ledger.committed(), 0)

    def test_payload_normalization_follower_extraction_and_partial_spend_reconciliation(self):
        ledger_path = os.path.join(self._tmp, "partial.jsonl")
        ledger = spend.Ledger(ledger_path, 5_000_000)
        token = "secret_tt_tok_98765"
        captured = []

        payload = [
            {"error": "no_more_items"},
            self._raw_tt_video("71001", author="indie_builder", fans=4_200, views=42_000),
            self._raw_tt_video("71002", author="", fans=None, top_fans=6_800, views=19_500, include_url=False),
            self._raw_tt_video("71003", author="indie_builder", fans=4_200, views=8_100),
        ]

        def fake_open(req, timeout=None, **kwargs):
            captured.append(req)
            return _FakeHTTPResp(payload)

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)):
            items = apify.tiktok_creator_videos("  @indie_builder ", limit=12, ledger=ledger, token=token)

        self.assertEqual(len(captured), 1)
        req = captured[0]
        parsed = urllib.parse.urlparse(req.full_url)
        qs = urllib.parse.parse_qs(parsed.query)
        body = json.loads((req.data or b"").decode("utf-8"))

        self.assertIn("clockworks~tiktok-scraper", parsed.path)
        self.assertEqual(qs.get("maxItems"), ["12"])
        self.assertEqual(
            body,
            {
                "profiles": ["indie_builder"],
                "resultsPerPage": 12,
                "shouldDownloadVideos": False,
                "shouldDownloadCovers": False,
                "shouldDownloadSubtitles": False,
                "shouldDownloadSlideshowImages": False,
            },
        )
        self.assertNotIn(token, req.full_url)

        self.assertEqual(len(items), 3)
        self.assertEqual(items[0]["id"], "tt:71001")
        self.assertEqual(items[0]["author"], "indie_builder")
        self.assertEqual(items[0]["author_followers"], 4_200)
        self.assertEqual(items[0]["views"], 42_000)
        self.assertEqual(items[0]["duration"], 29)
        self.assertIsNotNone(items[0]["published_at"])
        self.assertEqual(items[0]["extra"]["cover_url"], "https://cdn.example/cover_71001.jpg")
        self.assertEqual(items[0]["extra"]["thumb"], "https://cdn.example/cover_71001.jpg")
        self.assertTrue(items[0]["extra"]["subtitles"])

        # Fallback author + top-level fans + default URL when webVideoUrl omitted
        self.assertEqual(items[1]["author"], "indie_builder")
        self.assertEqual(items[1]["author_followers"], 6_800)
        self.assertEqual(items[1]["url"], "https://www.tiktok.com/@indie_builder/video/71002")

        # Partial spend settled for 3 billed rows out of 12 requested: 3 * 5_000 = 15_000 micros
        self.assertEqual(ledger.committed(), 3 * apify.PRICE_MICROS["tiktok"])

    def test_not_charged_http_status_settles_zero_and_scrubs_token(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "not_charged.jsonl"), 5_000_000)
        token = "apify_secret_404_xyz"
        err = _http_error(
            "https://api.apify.com/v2/actors/clockworks~tiktok-scraper/run-sync-get-dataset-items",
            404,
            body=f"profile not found with token {token}",
        )
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(err)):
            with self.assertRaises(spend.NotCharged) as ctx:
                apify.tiktok_creator_videos("missing_user", limit=10, ledger=ledger, token=token)
        self.assertNotIsInstance(ctx.exception, apify.AccountLimit, "the paid request must have been sent")
        self.assertNotIn(token, str(ctx.exception))
        self.assertEqual(ledger.committed(), 0)

    def test_server_500_keeps_reservation_committed_and_scrubs_token(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "err500.jsonl"), 5_000_000)
        token = "apify_secret_500_xyz"
        err = _http_error(
            "https://api.apify.com/v2/actors/clockworks~tiktok-scraper/run-sync-get-dataset-items",
            500,
            body=f"internal error echoing {token}",
        )
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(err)):
            with self.assertRaises(RuntimeError) as ctx:
                apify.tiktok_creator_videos("indie_builder", limit=6, ledger=ledger, token=token)
        self.assertNotIn(token, str(ctx.exception))
        # Fail-closed: full estimated reservation remains committed
        self.assertEqual(ledger.committed(), 6 * apify.PRICE_MICROS["tiktok"])

    def test_spend_limit_blocks_before_http_call(self):
        # Cap smaller than limit * 5_000 (10 * 5_000 = 50_000)
        ledger = spend.Ledger(os.path.join(self._tmp, "cap.jsonl"), 20_000)
        with mock.patch("urllib.request.urlopen") as m_open:
            with self.assertRaises(spend.SpendLimit):
                apify.tiktok_creator_videos("indie_builder", limit=10, ledger=ledger, token="tok")
        m_open.assert_not_called()
        self.assertEqual(ledger.committed(), 0)

    def test_persists_normalized_tiktok_items_and_followers_to_sqlite(self):
        db = _fresh_db(self._tmp, "persist_tt.sqlite")
        ledger = spend.Ledger(os.path.join(self._tmp, "persist.jsonl"), 5_000_000)
        try:
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,1765500000,'ok')")
            payload = [self._raw_tt_video("72001", author="small_dev", fans=3_500, views=21_000)]
            with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(payload))):
                items = apify.tiktok_creator_videos(
                    "@small_dev", limit=4, conn=db, run_id=1, ledger=ledger, token="tok",
                )
            self.assertEqual(len(items), 1)
            row = db.execute("SELECT author, author_followers FROM items WHERE id='tt:72001'").fetchone()
            self.assertEqual(row["author"], "small_dev")
            self.assertEqual(row["author_followers"], 3_500)
        finally:
            db.close()


class MeasureSmallCreatorBreakoutTests(_NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="measure_breakout_")
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def _seed_video(
        self,
        db,
        run_id: int,
        item_id: str,
        *,
        platform: str = "tiktok",
        author: str = "creator_a",
        followers: int | None = 5_000,
        views: int = 10_000,
        title: str = "Founder advice on pricing strategy",
        text: str = "Here is my honest breakdown on SaaS pricing mistakes",
        duration: float = 35.0,
        age_days: float = 3.0,
        now_ts: int = 1_765_500_000,
        extra: dict | None = None,
        visual: str | None = None,
    ):
        db.execute("INSERT OR IGNORE INTO runs(id,started_at,status) VALUES(?,?,'ok')", (run_id, now_ts))
        url = (
            f"https://www.tiktok.com/@{author}/video/{item_id}"
            if platform == "tiktok"
            else f"https://www.instagram.com/reel/{item_id}/"
            if platform == "instagram"
            else f"https://www.youtube.com/shorts/{item_id}"
        )
        ex = dict(extra or {})
        if visual is not None:
            ex["format_visual"] = visual
        D.upsert_item(
            db,
            run_id,
            {
                "id": item_id,
                "kind": "video",
                "platform": platform,
                "url": url,
                "title": title,
                "text": text,
                "author": author,
                "author_followers": followers,
                "published_at": int(now_ts - age_days * 86_400),
                "fetched_at": now_ts,
                "duration": duration,
                "extra": ex,
                "niches": ["saas"],
                "metrics": {"views": views, "likes": 400, "comments": 30, "shares": 25, "saves": 40},
            },
        )

    def test_creator_size_tiers_and_views_to_followers_boundaries(self):
        db = _fresh_db(self._tmp, "tiers.sqlite")
        now_ts = 1_765_500_000
        try:
            cases = [
                ("tt:unk_none", None, 5_000, "unknown", None, None),
                ("tt:unk_zero", 0, 5_000, "unknown", None, None),
                ("tt:nano_tiny", 50, 5_000, "nano", 50, None),        # < 100 followers -> vtf is None
                ("tt:nano_edge", 9_999, 20_000, "nano", 9_999, round(20_000 / 9_999, 4)),
                ("tt:micro_lo", 10_000, 35_000, "micro", 10_000, 3.5),
                ("tt:micro_hi", 99_999, 50_000, "micro", 99_999, round(50_000 / 99_999, 4)),
                ("tt:mid_lo", 100_000, 300_000, "mid", 100_000, 3.0),
                ("tt:mid_hi", 499_999, 600_000, "mid", 499_999, round(600_000 / 499_999, 4)),
                ("tt:macro_lo", 500_000, 600_000, "macro", 500_000, 1.2),
            ]
            for idx, (iid, fol, views, _, _, _) in enumerate(cases):
                self._seed_video(db, 1, iid, author=f"u_{idx}", followers=fol, views=views, now_ts=now_ts)
            db.commit()

            with mock.patch("time.time", return_value=float(now_ts)):
                measure.videos(db, 1)

            for iid, _, _, exp_tier, exp_fol, exp_vtf in cases:
                with self.subTest(iid=iid):
                    parts = json.loads(
                        db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id=?", (iid,)).fetchone()["parts"]
                    )
                    self.assertEqual(parts["creator_size_tier"], exp_tier)
                    self.assertEqual(parts["author_followers"], exp_fol)
                    self.assertEqual(parts["views_to_followers"], exp_vtf)
                    # Existing keys preserved
                    self.assertIn("age_days", parts)
                    self.assertIn("pace", parts)
                    self.assertIn("engagement", parts)
        finally:
            db.close()

    def test_archetype_outlier_separates_talking_head_from_product_demo_for_same_creator(self):
        db = _fresh_db(self._tmp, "arch_sep.sqlite")
        now_ts = 1_765_500_000
        try:
            # Creator posts BOTH talking_head (usual ~10,000 views, breakout 60,000 -> 6.0x within talking_head, 4.0x followers)
            # AND product_demo (usual ~30,000 views, normal 33,000 -> 1.1x within product_demo).
            th_views = [9_000, 10_000, 11_000, 60_000]
            for i, v in enumerate(th_views):
                self._seed_video(
                    db,
                    1,
                    f"tt:th_{i}",
                    platform="tiktok",
                    author="mixed_founder",
                    followers=15_000,
                    views=v,
                    title="Founder advice: 3 mistakes killing your retention",
                    text="Talking to camera breakdown of retention psychology and storytelling",
                    visual="talking head",
                    duration=38.0,
                    now_ts=now_ts,
                )

            pd_views = [28_000, 30_000, 32_000, 33_000]
            for i, v in enumerate(pd_views):
                self._seed_video(
                    db,
                    1,
                    f"tt:pd_{i}",
                    platform="tiktok",
                    author="mixed_founder",
                    followers=15_000,
                    views=v,
                    title="How I automate my AI coding workflow in 30 seconds",
                    text="Live screen recording product demo of automated SaaS dashboard workflow",
                    visual="screen recording or app demo",
                    duration=28.0,
                    now_ts=now_ts,
                )
            db.commit()

            with mock.patch("time.time", return_value=float(now_ts)):
                measure.videos(db, 1)

            th_hit = json.loads(
                db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='tt:th_3'").fetchone()["parts"]
            )
            pd_norm = json.loads(
                db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='tt:pd_3'").fetchone()["parts"]
            )

            self.assertEqual(th_hit["detected_archetype"], "talking_head")
            self.assertEqual(th_hit["archetype_baseline_n"], 3)
            self.assertEqual(th_hit["archetype_baseline_median"], 10_000.0)
            self.assertAlmostEqual(th_hit["archetype_outlier"], 6.0, places=4)
            # Clears >=50,000 view floor + linked to 15k followers (4.0x vtf) -> small_creator_breakout is True
            self.assertTrue(th_hit["small_creator_breakout"])

            self.assertEqual(pd_norm["detected_archetype"], "product_demo")
            self.assertEqual(pd_norm["archetype_baseline_n"], 3)
            self.assertEqual(pd_norm["archetype_baseline_median"], 30_000.0)
            self.assertAlmostEqual(pd_norm["archetype_outlier"], 1.1, places=4)
            self.assertFalse(pd_norm["small_creator_breakout"])
        finally:
            db.close()

    def test_archetype_baseline_requires_three_other_videos_and_median_at_least_50(self):
        db = _fresh_db(self._tmp, "arch_min.sqlite")
        now_ts = 1_765_500_000
        try:
            # Only 3 total videos (2 other videos) -> archetype_outlier must be None
            for i, v in enumerate([1_000, 1_200, 8_000]):
                self._seed_video(
                    db, 1, f"tt:few_{i}", author="few_vid_user", followers=2_000, views=v,
                    visual="talking head", now_ts=now_ts,
                )
            # 4 videos but median of 3 others is 30 (< 50) -> archetype_outlier must be None
            for i, v in enumerate([20, 30, 40, 2_000]):
                self._seed_video(
                    db, 1, f"tt:low_{i}", author="low_med_user", followers=2_000, views=v,
                    visual="talking head", now_ts=now_ts,
                )
            db.commit()

            with mock.patch("time.time", return_value=float(now_ts)):
                measure.videos(db, 1)

            few = json.loads(db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='tt:few_2'").fetchone()["parts"])
            low = json.loads(db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='tt:low_3'").fetchone()["parts"])
            self.assertIsNone(few["archetype_outlier"])
            self.assertIsNone(few["archetype_baseline_n"])
            self.assertIsNone(low["archetype_outlier"])
            self.assertIsNone(low["archetype_baseline_median"])
        finally:
            db.close()

    def test_nano_and_micro_breakouts_outrank_macro_celebrity_coasting_on_breakout_score(self):
        db = _fresh_db(self._tmp, "breakout_rank.sqlite")
        now_ts = 1_765_500_000
        try:
            # Nano creator: 6,000 followers, usual 3,000 views, breakout 85,000 views (14.2x followers)
            for i, v in enumerate([2_500, 3_000, 3_500, 85_000]):
                self._seed_video(
                    db, 1, f"tt:nano_{i}", author="nano_creator", followers=6_000, views=v,
                    visual="talking head", now_ts=now_ts,
                )
            # Micro creator: 25,000 followers, usual 10,000 views, breakout 120,000 views (4.8x followers)
            for i, v in enumerate([8_000, 10_000, 12_000, 120_000]):
                self._seed_video(
                    db, 1, f"tt:micro_{i}", author="micro_creator", followers=25_000, views=v,
                    visual="talking head", now_ts=now_ts,
                )
            # Macro celebrity: 2,000,000 followers, usual 500,000 views, routine post 550,000 views (0.275x followers)
            for i, v in enumerate([480_000, 500_000, 520_000, 550_000]):
                self._seed_video(
                    db, 1, f"tt:macro_{i}", author="macro_celeb", followers=2_000_000, views=v,
                    visual="talking head", now_ts=now_ts,
                )
            # Mid creator: 200,000 followers, 600,000 views -> NOT small_creator_breakout even with 3x vtf
            for i, v in enumerate([100_000, 120_000, 140_000, 600_000]):
                self._seed_video(
                    db, 1, f"tt:mid_{i}", author="mid_creator", followers=200_000, views=v,
                    visual="talking head", now_ts=now_ts,
                )
            # Sub-50k views (9,000 views on 1,000 followers = 9x ratio) -> NOT small_creator_breakout!
            for i, v in enumerate([400, 500, 600, 9_000]):
                self._seed_video(
                    db, 1, f"tt:nano_low_{i}", author="tiny_views", followers=1_000, views=v,
                    visual="talking head", now_ts=now_ts,
                )
            # Missing followers (80,000 views, followers=None) -> NOT small_creator_breakout without follower link!
            for i, v in enumerate([5_000, 6_000, 7_000, 80_000]):
                self._seed_video(
                    db, 1, f"tt:no_fol_{i}", author="no_followers", followers=None, views=v,
                    visual="talking head", now_ts=now_ts,
                )
            db.commit()

            with mock.patch("time.time", return_value=float(now_ts)):
                measure.videos(db, 1)

            def _parts(iid: str) -> dict:
                return json.loads(db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id=?", (iid,)).fetchone()["parts"])

            nano = _parts("tt:nano_3")
            micro = _parts("tt:micro_3")
            macro = _parts("tt:macro_3")
            mid = _parts("tt:mid_3")
            nano_low = _parts("tt:nano_low_3")
            no_fol = _parts("tt:no_fol_3")

            self.assertTrue(nano["small_creator_breakout"])
            self.assertTrue(micro["small_creator_breakout"])
            self.assertFalse(macro["small_creator_breakout"])
            self.assertFalse(mid["small_creator_breakout"])
            self.assertFalse(nano_low["small_creator_breakout"])
            self.assertFalse(no_fol["small_creator_breakout"])
            self.assertLessEqual(nano_low["breakout_score"], 1.0)

            for p in (nano, micro, macro, mid, nano_low, no_fol):
                self.assertGreaterEqual(p["breakout_score"], 0.0)
                self.assertLessEqual(p["breakout_score"], 10.0)

            self.assertGreater(nano["breakout_score"], macro["breakout_score"])
            self.assertGreater(micro["breakout_score"], macro["breakout_score"])
            self.assertGreater(nano["breakout_score"], nano_low["breakout_score"] * 4.0)
            self.assertEqual(macro["breakout_score"], 0.0)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
