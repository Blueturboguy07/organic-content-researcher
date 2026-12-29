"""Unit tests for Route D Instagram creator-reel ingestion, Instagram outlier math, and multi-frame IG extraction."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import atexit
import email.message
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="ig_creator_outliers_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "default.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from researcher import db as D, decide, describe, links, llm, measure, niche, spend  # noqa: E402
from researcher.providers import apify  # noqa: E402
from researcher.providers.apify import ApifyProvider  # noqa: E402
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
    raw = body.encode("utf-8")
    return urllib.error.HTTPError(url, code, f"HTTP {code}", hdrs, io.BytesIO(raw))


def _raw_reel(
    code: str = "Reel01",
    owner: str = "coach_ana",
    caption: str = "3 kettlebell mistakes busy dads make",
    ts: str = "2026-12-10T14:00:00.000Z",
    play_count=54_000,
    ig_play_count=None,
    view_count=None,
    likes=1_800,
    comments=42,
    shares=95,
    duration=22.5,
    video_url: str | None = "https://cdn.example/reels/Reel01.mp4",
    display_url: str | None = "https://cdn.example/thumbs/Reel01.jpg",
    transcript: str | None = "Stop swinging from your lower back.",
    item_type: str = "Video",
) -> dict:
    d = {
        "shortCode": code,
        "type": item_type,
        "url": f"https://www.instagram.com/reel/{code}/",
        "caption": caption,
        "timestamp": ts,
        "ownerUsername": owner,
        "videoDuration": duration,
        "likesCount": likes,
        "commentsCount": comments,
        "sharesCount": shares,
        "displayUrl": display_url,
    }
    if play_count is not None:
        d["videoPlayCount"] = play_count
    if ig_play_count is not None:
        d["igPlayCount"] = ig_play_count
    if view_count is not None:
        d["videoViewCount"] = view_count
    if video_url is not None:
        d["videoUrl"] = video_url
    if transcript is not None:
        d["transcript"] = transcript
    return d


class _NoNetworkCase(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="ig_test_")
        self.addCleanup(shutil.rmtree, self._tmp, True)

        def _forbid_socket(*args, **kwargs):
            raise AssertionError("unexpected real network socket connection in unit test")

        p = mock.patch.object(socket.socket, "connect", side_effect=_forbid_socket)
        p.start()
        self.addCleanup(p.stop)


class ApifyCreatorReelsAndNormalizationTests(_NoNetworkCase):
    """Tests 1..14: Apify creator-reel scraping, spend reconciliation, reels_only, and video_url/transcript."""

    def test_01_spend_apify_cost_constants_preserved(self):
        self.assertEqual(spend.APIFY_COST_MICROS["instagram_per_item"], 2_600)
        self.assertEqual(spend.APIFY_COST_MICROS["instagram_reel_per_item"], 2_600)
        self.assertEqual(spend.APIFY_COST_MICROS["tiktok_per_item"], 5_000)

    def test_02_creator_reels_request_payload_actor_and_handle_sanitization(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "led.jsonl"), total_cap_micros=500_000)
        captured = []

        def fake_open(req, timeout=None):
            captured.append((req, timeout))
            return _FakeHTTPResp([_raw_reel("Cr01", owner="coach_ana")])

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)):
            items = apify.instagram_creator_reels(
                "  @@coach_ana  ",
                limit=18,
                ledger=ledger,
                token="secret_tok_999",
            )

        self.assertEqual(len(items), 1)
        self.assertEqual(len(captured), 1)
        req, timeout = captured[0]
        self.assertEqual(timeout, 260)
        self.assertIn("apify~instagram-reel-scraper/run-sync-get-dataset-items", req.full_url)
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)
        self.assertEqual(qs["maxItems"], ["18"])
        # 18 * 2600 = 46,800 micro-USD = $0.0468
        self.assertEqual(qs["maxTotalChargeUsd"], ["0.0468"])
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(
            body,
            {"username": ["coach_ana"], "resultsLimit": 18, "skipPinnedPosts": True},
        )
        headers = {k.lower(): v for k, v in req.header_items()}
        self.assertEqual(headers.get("authorization"), "Bearer secret_tok_999")
        self.assertNotIn("secret_tok_999", req.full_url)

    def test_03_creator_reels_full_schema_normalization_and_views_precedence(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "led.jsonl"), total_cap_micros=500_000)
        payload = [
            # 1: videoPlayCount present
            _raw_reel("R1", play_count=42_000, ig_play_count=41_000, view_count=39_000, likes=1200, shares=55),
            # 2: videoPlayCount None, igPlayCount present, hidden likes (-1 -> None)
            _raw_reel("R2", play_count=None, ig_play_count=88_500, view_count=10_000, likes=-1, shares=12),
            # 3: only videoViewCount present
            _raw_reel("R3", play_count=None, ig_play_count=None, view_count=19_200, likes=0, shares=0),
            # 4: videoPlayCount=0 while igPlayCount has real count -> positive igPlayCount wins
            _raw_reel("R4", play_count=0, ig_play_count=15_400, view_count=None),
        ]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(payload))):
            items = apify.instagram_creator_reels("coach_ana", limit=10, ledger=ledger, token="tok")

        self.assertEqual([it["id"] for it in items], ["ig:R1", "ig:R2", "ig:R3", "ig:R4"])
        r1 = items[0]
        self.assertEqual(r1["platform"], "instagram")
        self.assertEqual(r1["url"], "https://www.instagram.com/reel/R1/")
        self.assertEqual(r1["author"], "coach_ana")
        self.assertEqual(r1["title"], "3 kettlebell mistakes busy dads make")
        self.assertEqual(r1["views"], 42_000)
        self.assertEqual(r1["metrics"]["views"], 42_000)
        self.assertEqual(r1["likes"], 1200)
        self.assertEqual(r1["comments"], 42)
        self.assertEqual(r1["shares"], 55)
        self.assertEqual(r1["duration_s"], 22.5)
        self.assertEqual(r1["duration"], 22.5)
        self.assertIsInstance(r1["published_at"], int)
        self.assertEqual(r1["thumbnail_url"], "https://cdn.example/thumbs/Reel01.jpg")
        self.assertEqual(r1["video_url"], "https://cdn.example/reels/Reel01.mp4")
        self.assertEqual(r1["transcript"], "Stop swinging from your lower back.")
        self.assertEqual(r1["extra"]["video_url"], "https://cdn.example/reels/Reel01.mp4")
        self.assertEqual(r1["extra"]["transcript"], "Stop swinging from your lower back.")
        self.assertEqual(r1["raw"]["shortCode"], "R1")

        self.assertEqual(items[1]["views"], 88_500)
        self.assertIsNone(items[1]["likes"])
        self.assertEqual(items[2]["views"], 19_200)
        self.assertEqual(items[2]["likes"], 0)
        self.assertEqual(items[3]["views"], 15_400)

    def test_04_spend_reconciliation_zero_items_and_no_items_stub(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "zero.jsonl"), total_cap_micros=100_000)
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp([]))):
            out1 = apify.instagram_creator_reels("empty_user", limit=18, ledger=ledger, token="tok")
        self.assertEqual(out1, [])
        self.assertEqual(ledger.committed(), 0)
        self.assertEqual(ledger.spent(), 0)

        # Apify private/empty account stub object without shortCode also settles 0
        stub = [{"error": "no_items", "errorDescription": "Empty or private data"}]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(stub))):
            out2 = apify.instagram_creator_reels("private_user", limit=18, ledger=ledger, token="tok")
        self.assertEqual(out2, [])
        self.assertEqual(ledger.committed(), 0)
        self.assertEqual(ledger.spent(), 0)

    def test_05_spend_reconciliation_partial_items_and_truncation_to_limit(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "partial.jsonl"), total_cap_micros=200_000)
        five_reels = [_raw_reel(f"P{i}") for i in range(5)]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(five_reels))):
            items = apify.instagram_creator_reels("coach_ana", limit=18, ledger=ledger, token="tok")
        self.assertEqual(len(items), 5)
        # Reserved 18 * 2,600 = 46,800, reconciled to actual 5 * 2,600 = 13,000
        self.assertEqual(ledger.spent(), 5 * 2_600)
        self.assertEqual(ledger.committed(), 5 * 2_600)

        # Actor returning more than limit items is capped at limit and never overcharges reservation
        ten_reels = [_raw_reel(f"C{i}") for i in range(10)]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(ten_reels))):
            capped = apify.instagram_creator_reels("coach_ana", limit=4, ledger=ledger, token="tok")
        self.assertEqual(len(capped), 4)
        self.assertEqual(ledger.spent(), (5 + 4) * 2_600)
        self.assertEqual(ledger.committed(), (5 + 4) * 2_600)

    def test_06_spend_not_charged_http_errors_settle_zero_and_scrub_token(self):
        tok = "apify_secret_reel_token_77"
        ledger = spend.Ledger(os.path.join(self._tmp, "nc.jsonl"), total_cap_micros=200_000)
        for status in (400, 401, 402, 403, 404, 429):
            def fail_http(req, timeout=None, _code=status):
                raise _http_error(req.full_url, _code, f"bad request for {tok}")

            with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fail_http)):
                with self.assertRaises(spend.NotCharged) as cm:
                    apify.instagram_creator_reels("coach_ana", limit=10, ledger=ledger, token=tok)
            self.assertNotIsInstance(cm.exception, apify.AccountLimit, "the paid request must have been sent")
            self.assertNotIn(tok, str(cm.exception))
            self.assertEqual(ledger.committed(), 0)
            self.assertEqual(ledger.spent(), 0)

    def test_07_spend_http_500_leaves_reservation_committed_fail_closed(self):
        tok = "apify_secret_500_tok"
        ledger = spend.Ledger(os.path.join(self._tmp, "err500.jsonl"), total_cap_micros=200_000)

        def fail_500(req, timeout=None):
            raise _http_error(req.full_url, 500, f"internal failure {tok}")

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fail_500)):
            with self.assertRaises(RuntimeError) as cm:
                apify.instagram_creator_reels("coach_ana", limit=6, ledger=ledger, token=tok)
        self.assertNotIsInstance(cm.exception, spend.NotCharged)
        self.assertNotIn(tok, str(cm.exception))
        self.assertEqual(ledger.committed(), 6 * 2_600)
        self.assertEqual(ledger.spent(), 0)

    def test_08_spend_cap_refuses_before_any_http_call(self):
        # Cap of 10,000 micros cannot afford limit=5 (13,000 micros)
        ledger = spend.Ledger(os.path.join(self._tmp, "cap.jsonl"), total_cap_micros=10_000)
        calls = []

        def forbid_http(req, timeout=None):
            calls.append(req)
            return _FakeHTTPResp([])

        with mock.patch("urllib.request.urlopen", side_effect=forbid_http):
            with self.assertRaises(spend.SpendLimit):
                apify.instagram_creator_reels("coach_ana", limit=5, ledger=ledger, token="tok")
        self.assertEqual(calls, [])
        self.assertEqual(ledger.committed(), 0)

    def test_09_limit_zero_and_blank_handle_make_zero_requests_and_validate_bad_limits(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "zero_arg.jsonl"), total_cap_micros=100_000)
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not call HTTP")):
            self.assertEqual(apify.instagram_creator_reels("coach_ana", limit=0, ledger=ledger, token="tok"), [])
            self.assertEqual(apify.instagram_creator_reels(" @@@  ", limit=10, ledger=ledger, token="tok"), [])
            for bad in (-1, True, False, 1.5, "10"):
                with self.assertRaises(ValueError):
                    apify.instagram_creator_reels("coach_ana", limit=bad, ledger=ledger, token="tok")

    def test_10_creator_reels_persists_items_snapshots_and_transcripts_when_conn_given(self):
        db = _fresh_db(self._tmp, "persist.sqlite")
        try:
            payload = [
                _raw_reel("DbR1", owner="coach_ana", play_count=31_000, transcript="Hook transcript one"),
                _raw_reel("DbR2", owner="coach_ana", play_count=12_000, transcript=None),
            ]
            with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(payload))):
                items = apify.instagram_creator_reels("coach_ana", limit=5, conn=db, run_id=7, token="tok")
            self.assertEqual(len(items), 2)
            irow = db.execute("SELECT * FROM items WHERE id='ig:DbR1'").fetchone()
            self.assertIsNotNone(irow)
            self.assertEqual(irow["author"], "coach_ana")
            extra = json.loads(irow["extra"])
            self.assertEqual(extra["video_url"], "https://cdn.example/reels/Reel01.mp4")
            srow = db.execute("SELECT * FROM snapshots WHERE item_id='ig:DbR1' AND run_id=7").fetchone()
            self.assertEqual(srow["views"], 31_000)
            trow = db.execute("SELECT text FROM transcripts WHERE item_id='ig:DbR1'").fetchone()
            self.assertEqual(trow["text"], "Hook transcript one")
        finally:
            db.close()

    def test_11_instagram_hashtag_reels_only_false_default_vs_true_filtering(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "ht.jsonl"), total_cap_micros=500_000)
        mixed_payload = [
            {
                "shortCode": "Img1",
                "type": "Image",
                "url": "https://www.instagram.com/p/Img1/",
                "caption": "Static gym selfie",
                "ownerUsername": "u1",
                "likesCount": 90,
            },
            {
                "shortCode": "Side1",
                "type": "Sidecar",
                "url": "https://www.instagram.com/p/Side1/",
                "caption": "Carousel meal plan",
                "ownerUsername": "u2",
                "likesCount": 210,
                "videoPlayCount": 0,
            },
            {
                "shortCode": "NoVidMeta",
                "url": "https://www.instagram.com/p/NoVidMeta/",
                "caption": "Untyped photo post without views or videoUrl",
                "ownerUsername": "u3",
                "likesCount": 40,
            },
            _raw_reel("Vid1", owner="u4", play_count=65_000, video_url="https://cdn.example/v1.mp4"),
            _raw_reel("Vid2", owner="u5", play_count=None, ig_play_count=None, view_count=None, video_url="https://cdn.example/v2.mp4"),
            _raw_reel("Vid3", owner="u6", play_count=14_000, video_url=None),
        ]

        # Default reels_only=False keeps all 6 valid shortCode+url rows for 100% backwards-compatibility
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(mixed_payload))):
            all_rows = apify.instagram_hashtag("#dadfitness", limit=10, ledger=ledger, token="tok")
        self.assertEqual([r["id"] for r in all_rows], ["ig:Img1", "ig:Side1", "ig:NoVidMeta", "ig:Vid1", "ig:Vid2", "ig:Vid3"])

        # reels_only=True filters out Image, non-video Sidecar, and untyped viewless/url-less static items
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(mixed_payload))):
            only_reels = apify.instagram_hashtag("#dadfitness", limit=10, reels_only=True, ledger=ledger, token="tok")
        self.assertEqual([r["id"] for r in only_reels], ["ig:Vid1", "ig:Vid2", "ig:Vid3"])

    def test_12_apify_provider_search_preserves_video_url_transcript_and_signature(self):
        prov = ApifyProvider("prov_tok_123")
        payload = [
            _raw_reel(
                "Prov1",
                play_count=77_000,
                video_url="https://cdn.example/prov1.mp4",
                transcript="Here is the exact 3-step mobility drill",
            )
        ]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(payload))):
            items, charge = prov.search("instagram", "mobility", 5)
        self.assertEqual(charge, 5 * 2_600)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["video_url"], "https://cdn.example/prov1.mp4")
        self.assertEqual(items[0]["transcript"], "Here is the exact 3-step mobility drill")
        self.assertEqual(items[0]["extra"]["video_url"], "https://cdn.example/prov1.mp4")
        self.assertEqual(items[0]["raw"]["videoUrl"], "https://cdn.example/prov1.mp4")

    def test_13_norm_ig_handles_missing_url_default_and_invalid_inputs(self):
        self.assertIsNone(apify._norm_ig(None, "src"))
        self.assertIsNone(apify._norm_ig("bad", "src"))
        self.assertIsNone(apify._norm_ig({"shortCode": "NoUrl"}, "src", allow_default_url=False))
        defaulted = apify._norm_ig({"shortCode": "AutoUrl", "videoPlayCount": 5000}, "src", allow_default_url=True)
        self.assertIsNotNone(defaulted)
        self.assertEqual(defaulted["url"], "https://www.instagram.com/reel/AutoUrl/")

    def test_14_tiktok_hashtag_function_reconciles_partial_spend(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "tt.jsonl"), total_cap_micros=500_000)
        tt_rows = [
            {
                "id": "9001",
                "webVideoUrl": "https://www.tiktok.com/@fit/video/9001",
                "text": "Kettlebell flow",
                "createTimeISO": "2026-12-10T10:00:00.000Z",
                "authorMeta": {"name": "fit"},
                "videoMeta": {"duration": 16, "coverUrl": "https://cdn.example/tt.jpg"},
                "playCount": 95_000,
            }
        ]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(tt_rows))):
            out = apify.tiktok_hashtag("#kettlebell", limit=8, ledger=ledger, token="tok")
        self.assertEqual(len(out), 1)
        self.assertEqual(ledger.spent(), 1 * 5_000)
        self.assertEqual(ledger.committed(), 1 * 5_000)


class MeasureInstagramOutlierTests(_NoNetworkCase):
    """Tests 15..23: Instagram channel-median outlier math, <5 guard, cross-run reuse, opt-in fetch, and L2."""

    def _seed_ig_video(self, db, run_id: int, code: str, author: str, views: int, age_days: float = 4.0, now_ts: int = 1_765_500_000):
        D.upsert_item(
            db,
            run_id,
            {
                "id": f"ig:{code}",
                "kind": "video",
                "platform": "instagram",
                "url": f"https://www.instagram.com/reel/{code}/",
                "title": f"Reel {code}",
                "text": f"Reel {code} workout tips",
                "author": author,
                "published_at": int(now_ts - age_days * 86_400),
                "fetched_at": now_ts,
                "duration": 20.0,
                "extra": {"thumb": f"https://cdn.example/{code}.jpg"},
                "niches": ["fitness"],
                "metrics": {"views": views, "likes": 200, "comments": 15, "shares": 10, "saves": None},
            },
        )

    def test_15_exact_outlier_and_median_with_five_stored_reels(self):
        db = _fresh_db(self._tmp, "ig5.sqlite")
        now_ts = 1_765_500_000
        try:
            # 5 reels for @coach_ana: [8_000, 10_000, 10_000, 12_000, 50_000] -> median = 10_000
            for idx, v in enumerate([8_000, 10_000, 10_000, 12_000, 50_000]):
                self._seed_ig_video(db, 1, f"A{idx}", "coach_ana", v, now_ts=now_ts)
            db.commit()

            with mock.patch("time.time", return_value=float(now_ts)):
                n_scored = measure.videos(db, 1)
            self.assertEqual(n_scored, 5)

            hit_row = db.execute("SELECT perf, parts FROM scores WHERE run_id=1 AND item_id='ig:A4'").fetchone()
            parts = json.loads(hit_row["parts"])
            self.assertEqual(parts["baseline_n"], 5)
            self.assertEqual(parts["baseline_median"], 10_000)
            self.assertAlmostEqual(parts["outlier"], 5.0, places=4)
            self.assertIn("last 5 Reels (10000)", parts["outlier_basis"])

            # Verify it passes decide.gate cleanly!
            ok, reason = decide.gate({
                "id": "ig:A4",
                "url": "https://www.instagram.com/reel/A4/",
                "views": 50_000,
                "published_at": now_ts - 86_400,
                "fetched_at": now_ts,
                "age_days": parts["age_days"],
                "outlier": parts["outlier"],
                "baseline_n": parts["baseline_n"],
            })
            self.assertTrue(ok, msg=reason)
        finally:
            db.close()

    def test_16_even_count_median_and_case_insensitive_at_handle_matching(self):
        db = _fresh_db(self._tmp, "ig6_case.sqlite")
        now_ts = 1_765_500_000
        try:
            # 6 reels across mixed "@Coach_Ana" / "coach_ana" / "COACH_ANA":
            # sorted: [5_000, 10_000, 14_000, 16_000, 20_000, 90_000] -> median = (14_000 + 16_000)/2 = 15_000
            handles = ["@Coach_Ana", "coach_ana", "COACH_ANA", " @coach_ana ", "Coach_Ana", "coach_ana"]
            views_list = [5_000, 10_000, 14_000, 16_000, 20_000, 90_000]
            for idx, (h, v) in enumerate(zip(handles, views_list)):
                self._seed_ig_video(db, 1, f"E{idx}", h, v, now_ts=now_ts)
            db.commit()

            with mock.patch("time.time", return_value=float(now_ts)):
                measure.videos(db, 1)

            parts = json.loads(db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='ig:E5'").fetchone()["parts"])
            self.assertEqual(parts["baseline_n"], 6)
            self.assertEqual(parts["baseline_median"], 15_000.0)
            self.assertAlmostEqual(parts["outlier"], 90_000 / 15_000, places=4)
        finally:
            db.close()

    def test_17_fewer_than_five_stored_reels_returns_outlier_none_safely(self):
        db = _fresh_db(self._tmp, "ig_lt5.sqlite")
        now_ts = 1_765_500_000
        try:
            for count in (1, 2, 3, 4):
                author = f"creator_{count}"
                for j in range(count):
                    self._seed_ig_video(db, 1, f"C{count}_{j}", author, 10_000 * (j + 1), now_ts=now_ts)
            db.commit()

            with mock.patch("time.time", return_value=float(now_ts)):
                measure.videos(db, 1)

            for count in (1, 2, 3, 4):
                row = db.execute(
                    "SELECT parts FROM scores WHERE run_id=1 AND item_id=?",
                    (f"ig:C{count}_{count - 1}",),
                ).fetchone()
                parts = json.loads(row["parts"])
                self.assertIsNone(parts.get("outlier"), msg=f"count={count} must keep outlier=None")
                self.assertNotIn("baseline_n", parts)
                self.assertNotIn("baseline_median", parts)
        finally:
            db.close()

    def test_18_low_median_below_100_uses_100_floor_and_basis_wording(self):
        db = _fresh_db(self._tmp, "ig_floor.sqlite")
        now_ts = 1_765_500_000
        try:
            for idx, v in enumerate([20, 35, 40, 50, 2_500]):
                self._seed_ig_video(db, 1, f"F{idx}", "tiny_acc", v, now_ts=now_ts)
            db.commit()

            with mock.patch("time.time", return_value=float(now_ts)):
                measure.videos(db, 1)

            parts = json.loads(db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='ig:F4'").fetchone()["parts"])
            self.assertEqual(parts["baseline_median"], 40)
            self.assertEqual(parts["baseline_n"], 5)
            self.assertAlmostEqual(parts["outlier"], 2_500 / 100, places=4)
            self.assertIn("views / 100", parts["outlier_basis"])
            self.assertIn("is only 40", parts["outlier_basis"])
        finally:
            db.close()

    def test_19_cross_run_stored_creator_reels_supply_baseline_without_network(self):
        db = _fresh_db(self._tmp, "ig_crossrun.sqlite")
        now_ts = 1_765_500_000
        try:
            # Run 1 already stored 4 baseline reels for coach_ana
            for idx, v in enumerate([9_000, 10_000, 10_000, 11_000]):
                self._seed_ig_video(db, 1, f"Old{idx}", "coach_ana", v, age_days=15 + idx, now_ts=now_ts)
            # Run 2 discovers 1 viral hashtag hit for coach_ana (total stored in DB = 5!)
            self._seed_ig_video(db, 2, "NewHit", "coach_ana", 60_000, age_days=2, now_ts=now_ts)
            db.commit()

            with (
                mock.patch("time.time", return_value=float(now_ts)),
                mock.patch.object(apify, "instagram_creator_reels", side_effect=AssertionError("must not fetch")),
            ):
                measure.videos(db, 2)

            parts = json.loads(db.execute("SELECT parts FROM scores WHERE run_id=2 AND item_id='ig:NewHit'").fetchone()["parts"])
            self.assertEqual(parts["baseline_n"], 5)
            self.assertEqual(parts["baseline_median"], 10_000)
            self.assertAlmostEqual(parts["outlier"], 6.0, places=4)
        finally:
            db.close()

    def test_20_opt_in_fetch_ig_baselines_backfills_missing_creator_and_computes_outlier(self):
        db = _fresh_db(self._tmp, "ig_backfill.sqlite")
        now_ts = 1_765_500_000
        try:
            # Only 1 hashtag hit stored initially for @coach_ana
            self._seed_ig_video(db, 1, "Hit1", "coach_ana", 80_000, age_days=2, now_ts=now_ts)
            db.commit()

            scraped = [
                apify._norm_ig(_raw_reel("Hit1", owner="coach_ana", play_count=80_000), fetched_at=now_ts),
                apify._norm_ig(_raw_reel("B1", owner="coach_ana", play_count=10_000), fetched_at=now_ts),
                apify._norm_ig(_raw_reel("B2", owner="coach_ana", play_count=10_000), fetched_at=now_ts),
                apify._norm_ig(_raw_reel("B3", owner="coach_ana", play_count=8_000), fetched_at=now_ts),
                apify._norm_ig(_raw_reel("B4", owner="coach_ana", play_count=12_000), fetched_at=now_ts),
            ]
            # Fix published_at within MAX_AGE_DAYS
            for s in scraped:
                s["published_at"] = now_ts - 5 * 86_400

            with (
                mock.patch("time.time", return_value=float(now_ts)),
                mock.patch.object(apify, "instagram_creator_reels", return_value=scraped) as m_fetch,
            ):
                measure.videos(db, 1, fetch_ig_baselines=True, ig_baseline_limit=12)

            m_fetch.assert_called_once_with("coach_ana", limit=12, conn=db, run_id=1)
            parts = json.loads(db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='ig:Hit1'").fetchone()["parts"])
            self.assertEqual(parts["baseline_n"], 5)
            self.assertEqual(parts["baseline_median"], 10_000)
            self.assertAlmostEqual(parts["outlier"], 8.0, places=4)
        finally:
            db.close()

    def test_21_env_var_enables_ig_baselines_and_skips_creators_already_at_five(self):
        db = _fresh_db(self._tmp, "ig_env.sqlite")
        now_ts = 1_765_500_000
        try:
            for j in range(5):
                self._seed_ig_video(db, 1, f"Full{j}", "already_five", 10_000, now_ts=now_ts)
            self._seed_ig_video(db, 1, "Solo1", "needs_reels", 45_000, now_ts=now_ts)
            db.commit()

            with (
                mock.patch.dict(os.environ, {"RESEARCHER_IG_BASELINES": "1"}),
                mock.patch("time.time", return_value=float(now_ts)),
                mock.patch.object(apify, "instagram_creator_reels", side_effect=spend.SpendLimit("cap hit")) as m_fetch,
            ):
                # Graceful degradation even when SpendLimit is raised for needs_reels
                measure.videos(db, 1)

            # Called ONLY for needs_reels, NEVER for already_five
            m_fetch.assert_called_once_with("needs_reels", limit=18, conn=db, run_id=1)
            full_parts = json.loads(db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='ig:Full0'").fetchone()["parts"])
            self.assertEqual(full_parts["outlier"], 1.0)
            solo_parts = json.loads(db.execute("SELECT parts FROM scores WHERE run_id=1 AND item_id='ig:Solo1'").fetchone()["parts"])
            self.assertIsNone(solo_parts.get("outlier"))
        finally:
            db.close()

    def test_22_default_measure_and_recompute_make_zero_network_calls_invariant_l2(self):
        db_path = os.path.join(self._tmp, "recompute_l2.sqlite")
        out_path = os.path.join(self._tmp, "refs.json")
        now_ts = 1_765_500_000
        old = D.DB_PATH
        D.DB_PATH = db_path
        try:
            db = D.connect()
            try:
                db.execute(
                    "INSERT INTO runs(id, started_at, finished_at, status, stats) VALUES(1, ?, ?, 'ok', ?)",
                    (now_ts - 60, now_ts - 10, json.dumps({"kind": "niche", "niche": "kettlebell dads", "k": 3})),
                )
                # Store 3 strong Instagram creators: 1 creator with 5 reels + 2 high-view creators, plus link checks & judgements
                for j, v in enumerate([10_000, 10_000, 9_000, 11_000, 55_000]):
                    self._seed_ig_video(db, 1, f"Ana{j}", "coach_ana", v, now_ts=now_ts)
                self._seed_ig_video(db, 1, "BigB", "coach_ben", 180_000, now_ts=now_ts)
                self._seed_ig_video(db, 1, "BigC", "coach_cam", 210_000, now_ts=now_ts)
                for iid, url in (
                    ("ig:Ana4", "https://www.instagram.com/reel/Ana4/"),
                    ("ig:BigB", "https://www.instagram.com/reel/BigB/"),
                    ("ig:BigC", "https://www.instagram.com/reel/BigC/"),
                ):
                    db.execute(
                        "INSERT INTO judgements VALUES(1, ?, 5, 0.9, 'Kettlebell workout', 'title')",
                        (iid,),
                    )
                    db.execute(
                        "INSERT INTO link_checks VALUES(?, 1, 200, ?)",
                        (url, now_ts),
                    )
                db.commit()

                with (
                    mock.patch("time.time", return_value=float(now_ts)),
                    mock.patch.object(apify, "instagram_creator_reels", side_effect=AssertionError("L2 violation")),
                    mock.patch("urllib.request.urlopen", side_effect=AssertionError("L2 violation")),
                    mock.patch.object(llm, "chat", side_effect=AssertionError("L2 violation")),
                    mock.patch.object(links, "check_many", side_effect=AssertionError("L2 violation")),
                ):
                    measure.videos(db, 1)
                    rc = niche.recompute(1, k=3, out_path=out_path)
                self.assertEqual(rc, 0)
                with open(out_path, encoding="utf-8") as f:
                    res = json.load(f)
                self.assertEqual(niche.check(db, res), [])
                ref_by_id = {r["id"]: r for r in res["references"]}
                self.assertIn("ig:Ana4", ref_by_id)
                self.assertEqual(ref_by_id["ig:Ana4"]["numbers"]["outlier"], 5.5)
                self.assertEqual(ref_by_id["ig:Ana4"]["numbers"]["baseline_median"], 10_000)
                self.assertEqual(ref_by_id["ig:Ana4"]["numbers"]["baseline_n"], 5)
            finally:
                db.close()
        finally:
            D.DB_PATH = old

    def test_23_niche_helpers_parse_new_instagram_outlier_basis_cleanly(self):
        parts = {
            "outlier": 4.2,
            "outlier_basis": "views / median views of the account's last 14 Reels (12500)",
        }
        self.assertEqual(niche._baseline_n("instagram", {}, parts), 14)
        self.assertEqual(niche._baseline_median(parts), 12_500)


class DescribeMultiFrameInstagramTests(_NoNetworkCase):
    """Tests 24..31: Multi-frame IG Reel extraction via FFmpeg and clean cover-thumbnail fallbacks."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._clip_dir = tempfile.mkdtemp(prefix="ig_mp4_fixture_")
        atexit.register(shutil.rmtree, cls._clip_dir, True)
        cls._mp4_path = os.path.join(cls._clip_dir, "tiny_reel.mp4")
        cls._has_ffmpeg = shutil.which("ffmpeg") is not None
        if cls._has_ffmpeg:
            subprocess.run(
                [
                    shutil.which("ffmpeg"),
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel", "error",
                    "-y",
                    "-f", "lavfi",
                    "-i", "testsrc=duration=2.4:size=320x240:rate=10",
                    "-c:v", "libx264",
                    "-pix_fmt", "yuv420p",
                    cls._mp4_path,
                ],
                check=True,
                timeout=120,  # only the set-up, on a machine that may be busy
            )

    def test_24_real_local_mp4_extracts_multiple_jpeg_frames_from_item_dict(self):
        if not self._has_ffmpeg:
            self.skipTest("ffmpeg not installed")
        item = {
            "id": "ig:Local1",
            "platform": "instagram",
            "duration_s": 2.4,
            "raw": {"videoUrl": self._mp4_path, "videoDuration": 2.4},
            "thumbnail_url": "https://cdn.example/unused_thumb.jpg",
        }
        frames, note = describe.frames_for(item)
        self.assertGreaterEqual(len(frames), 2)
        self.assertLessEqual(len(frames), 6)
        for fb in frames:
            self.assertTrue(fb.startswith(b"\xff\xd8"))
            self.assertIn(b"\xff\xd9", fb)
        self.assertIn("evenly-spaced frames", note)

    def test_25_real_local_mp4_works_with_sqlite_row_and_extra_json(self):
        if not self._has_ffmpeg:
            self.skipTest("ffmpeg not installed")
        db = _fresh_db(self._tmp, "desc_row.sqlite")
        try:
            D.upsert_item(
                db,
                1,
                {
                    "id": "ig:RowMp4",
                    "kind": "video",
                    "platform": "instagram",
                    "url": "https://www.instagram.com/reel/RowMp4/",
                    "title": "Row test",
                    "text": "Row test",
                    "author": "coach_ana",
                    "published_at": 1_765_500_000,
                    "duration": 2.4,
                    "extra": {"thumb": "https://cdn.example/thumb.jpg", "video_url": self._mp4_path},
                    "niches": [],
                    "metrics": {"views": 10_000},
                },
            )
            db.commit()
            row = db.execute("SELECT * FROM items WHERE id='ig:RowMp4'").fetchone()
            frames, note = describe.frames_for(row)
            self.assertGreaterEqual(len(frames), 2)
            self.assertLessEqual(len(frames), 6)
            self.assertIn("Reel", note)
        finally:
            db.close()

    def test_26_ffmpeg_goes_through_tied_output_with_exact_cli_flags_and_a_limit_of_45s(self):
        fake_jpegs = b"".join(b"\xff\xd8" + (bytes([i]) * 120) + b"\xff\xd9" for i in range(1, 9))
        seen_cmds = []

        def fake_tied(cmd, timeout, data=b""):
            seen_cmds.append((cmd, timeout, data))
            return 0, fake_jpegs

        item = {
            "id": "ig:MockCmd",
            "platform": "instagram",
            "duration": 24.0,
            "raw": {"videoUrl": "https://scontent.cdninstagram.com/v/reel.mp4"},
        }
        with (
            mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"),
            mock.patch.object(describe, "tied_output", side_effect=fake_tied),
            mock.patch("subprocess.run", side_effect=AssertionError("FR9: every ffmpeg call goes through tied_output")),
            mock.patch("subprocess.Popen", side_effect=AssertionError("FR9: every ffmpeg call goes through tied_output")),
        ):
            frames, note = describe.frames_for(item)

        self.assertEqual(len(frames), 6)
        self.assertEqual(b"".join(frames), fake_jpegs[:6 * 124], "the first six of eight, unchanged")
        self.assertEqual(len(seen_cmds), 1)
        cmd, timeout, data = seen_cmds[0]
        self.assertEqual(timeout, 45)
        self.assertEqual(data, b"")
        self.assertEqual(cmd[0], "/usr/bin/ffmpeg")
        self.assertIn("-nostdin", cmd)
        self.assertIn("-y", cmd)
        self.assertIn("-t", cmd)
        self.assertEqual(cmd[cmd.index("-t") + 1], "35")
        self.assertEqual(cmd[cmd.index("-i") + 1], "https://scontent.cdninstagram.com/v/reel.mp4")
        self.assertEqual(cmd[cmd.index("-vf") + 1], "fps=6/24,scale=360:-2")
        self.assertEqual(cmd[cmd.index("-frames:v") + 1], "6")
        self.assertEqual(cmd[cmd.index("-f") + 1], "image2pipe")
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "mjpeg")
        self.assertEqual(cmd[-1], "pipe:1")
        self.assertLess(cmd.index("-t"), cmd.index("-i"), "only 35 seconds are read")

    def test_27_fallback_to_thumbnail_when_video_url_absent(self):
        cover = b"\xff\xd8" + (b"COVER_IMAGE_BYTES_" * 120) + b"\xff\xd9"
        item = {
            "id": "ig:NoVidUrl",
            "platform": "instagram",
            "thumbnail_url": "https://cdn.example/cover1.jpg",
            "extra": json.dumps({"thumb": "https://cdn.example/cover1.jpg"}),
        }
        with mock.patch.object(describe, "http", return_value=(200, cover)) as m_http:
            frames, note = describe.frames_for(item)
        m_http.assert_called_once()
        self.assertEqual(frames, [cover])
        self.assertEqual(note, "The image is the cover of the video.")

    def test_28_fallback_to_thumbnail_when_ffmpeg_fails_or_times_out(self):
        cover = b"\xff\xd8" + (b"FALLBACK_THUMB_" * 120) + b"\xff\xd9"
        bad_mp4 = os.path.join(self._tmp, "corrupt.mp4")
        with open(bad_mp4, "wb") as f:
            f.write(b"not a valid mp4 container")

        item = {
            "id": "ig:CorruptVid",
            "platform": "instagram",
            "video_url": bad_mp4,
            "thumbnail_url": "https://cdn.example/fallback.jpg",
        }
        with mock.patch.object(describe, "fetch_bytes", return_value=cover) as m_fb:
            frames, note = describe.frames_for(item)
        m_fb.assert_called_once_with("https://cdn.example/fallback.jpg")
        self.assertEqual(frames, [cover])
        self.assertEqual(note, "The image is the cover of the video.")

        # The time limit, a program that fails, one that gives no picture, and one that cannot be started
        good = {**item, "video_url": self._mp4_path}
        for name, result in (("time limit", {"return_value": (None, b"")}), ("fails", {"return_value": (1, b"")}), ("no picture", {"return_value": (0, b"no picture here" * 20)}),
                             ("not started", {"side_effect": OSError("cannot start")})):
            with (
                self.subTest(name),
                mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"),
                mock.patch.object(describe, "tied_output", **result) as m_tied,
                mock.patch.object(describe, "fetch_bytes", return_value=cover),
            ):
                self.assertEqual(describe._extract_ig_video_frames(self._mp4_path, 2.4), [])
                m_tied.assert_called_once()
                frames_to, note_to = describe.frames_for(good)
                self.assertEqual(m_tied.call_count, 2)
                self.assertEqual(frames_to, [cover])
                self.assertEqual(note_to, "The image is the cover of the video.")

    def test_29_fallback_to_thumbnail_when_ffmpeg_missing_or_remote_socket_blocked(self):
        cover = b"\xff\xd8" + (b"SAFE_OFFLINE_COVER_" * 100) + b"\xff\xd9"
        remote_item = {
            "id": "ig:RemoteBlocked",
            "platform": "instagram",
            "raw": {"videoUrl": "https://scontent.cdninstagram.com/live_reel.mp4"},
            "thumbnail_url": "https://cdn.example/cover.jpg",
        }
        # Because _NoNetworkCase mocks socket.socket.connect and tied_output is not a mock,
        # frames_for must NOT start a real ffmpeg over the network and must fall back cleanly to fetch_bytes!
        started = []

        def noted(cmd, timeout, data=b""):  # a plain function, not a mock
            started.append(cmd)
            return None, b""

        with (
            mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"),
            mock.patch.object(describe, "tied_output", noted),
            mock.patch.object(describe, "fetch_bytes", return_value=cover) as m_fb,
        ):
            frames, note = describe.frames_for(remote_item)
            for url in ("HTTP://cdn.example/a.mp4", "https://cdn.example/a.mp4"):
                self.assertEqual(describe._extract_ig_video_frames(url, 9), [])
        self.assertEqual(started, [])
        m_fb.assert_called_once_with("https://cdn.example/cover.jpg")
        self.assertEqual(frames, [cover])
        self.assertEqual(note, "The image is the cover of the video.")

        # And when shutil.which("ffmpeg") is None even on a local file
        local_item = {
            "id": "ig:NoFfmpegBin",
            "platform": "instagram",
            "video_url": self._mp4_path,
            "thumbnail_url": "https://cdn.example/cover2.jpg",
        }
        with (
            mock.patch("shutil.which", return_value=None),
            mock.patch.object(describe, "tied_output", noted),
            mock.patch.object(describe, "fetch_bytes", return_value=cover),
        ):
            frames2, note2 = describe.frames_for(local_item)
        self.assertEqual(started, [])
        self.assertEqual(frames2, [cover])
        self.assertEqual(note2, "The image is the cover of the video.")

    def test_30_returns_empty_when_both_video_and_thumbnail_absent_or_fail(self):
        item = {"id": "ig:EmptyAll", "platform": "instagram", "extra": "{}"}
        frames, note = describe.frames_for(item)
        self.assertEqual(frames, [])
        self.assertEqual(note, "")

    def test_31_six_frames_are_spread_over_the_part_that_is_read(self):
        """Six frames over the length of the video, and over the 35 seconds that are read when it is longer. No length raises."""
        spread = []

        def noted(cmd, timeout, data=b""):
            spread.append(cmd[cmd.index("-vf") + 1])
            return 0, b""

        def over(hint):
            del spread[:]
            self.assertEqual(describe._extract_ig_video_frames("/no/such/clip.mp4", hint), [])
            rate, scale = spread[0].split(",")
            self.assertEqual((len(spread), scale, rate[:6]), (1, "scale=360:-2", "fps=6/"))
            return float(rate[6:])

        with mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"), mock.patch.object(describe, "tied_output", noted):
            for hint, want in ((24, 24), (24.5, 24.5), ("12.5", 12.5), (1, 1), (35, 35), (36, 35), (600, 35)):
                self.assertEqual(over(hint), want, hint)
            unknown = over(None)
            self.assertTrue(0 < unknown <= 35)
            for hint in (0, -3, float("nan"), float("inf"), float("-inf"), "", "soon", True, False, [], {}):
                self.assertEqual(over(hint), unknown, f"{hint!r} is no length")
            self.assertTrue(0 < over(0.001) <= 1)

    def test_32_a_local_video_of_unknown_length_is_measured(self):
        if not self._has_ffmpeg or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg not installed")
        for path in (self._mp4_path, "file://" + self._mp4_path):
            frames = describe._extract_ig_video_frames(path, None)
            self.assertEqual(len(frames), 6, path)
            self.assertEqual(len(set(frames)), 6, "six different moments")


if __name__ == "__main__":
    unittest.main()
