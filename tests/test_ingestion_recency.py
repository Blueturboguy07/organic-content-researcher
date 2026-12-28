"""Unit tests for hard 30-day recency, multi-shape IG/TT normalization, YouTube noise/recency, and creator series backfill."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    try:
        import _safe_env  # noqa: F401
    except ImportError:
        pass

import copy
import datetime
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from researcher import db as D, llm, niche, providers, spend, util  # noqa: E402
from researcher.collectors import video  # noqa: E402
from researcher.providers import apify  # noqa: E402
from researcher.providers.apify import ApifyProvider  # noqa: E402
try:
    from tests.test_account_ceiling import answer_limits
except ImportError:
    from test_account_ceiling import answer_limits


class _FakeHTTPResp:
    def __init__(self, payload, status=200):
        self.status = status
        raw = payload if isinstance(payload, (bytes, bytearray)) else json.dumps(payload).encode("utf-8")
        self._buf = io.BytesIO(raw)

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _NoNetworkCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="recency_test_")
        self._orig_db = D.DB_PATH
        D.DB_PATH = os.path.join(self._tmp, "test.db")
        self._sock_p = mock.patch.object(
            socket, "create_connection", side_effect=AssertionError("network blocked in unit tests")
        )
        self._sock_p.start()

    def tearDown(self):
        self._sock_p.stop()
        D.DB_PATH = self._orig_db
        shutil.rmtree(self._tmp, ignore_errors=True)


class FilterRecentItemsTests(_NoNetworkCase):
    def test_drops_stale_august_and_90d_videos_and_keeps_fresh(self):
        now_ts = int(datetime.datetime(2026, 12, 21, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        aug_ts = int(datetime.datetime(2026, 8, 15, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        items = [
            {"id": "ig:fresh_5d", "published_at": now_ts - 5 * 86400},
            {"id": "tt:boundary_30d", "published_at": now_ts - 30 * 86400},
            {"id": "ig:just_stale_31d", "published_at": now_ts - 31 * 86400},
            {"id": "tt:stale_90d", "published_at": now_ts - 90 * 86400},
            {"id": "yt:stale_august", "published_at": aug_ts},
            {"id": "ig:age_days_stale", "published_at": None, "age_days": 45.0},
            {"id": "tt:age_days_fresh", "published_at": None, "age_days": 12.0},
        ]

        fresh, dropped = apify.filter_recent_items(items, max_age_days=30, now_ts=now_ts)
        self.assertEqual([it["id"] for it in fresh], ["ig:fresh_5d", "tt:boundary_30d", "tt:age_days_fresh"])
        self.assertEqual(dropped, 4)

    def test_configurable_window_and_disabled_none(self):
        now_ts = 1_797_854_400
        items = [
            {"id": "a", "published_at": now_ts - 10 * 86400},
            {"id": "b", "published_at": now_ts - 20 * 86400},
        ]
        fresh_14, drop_14 = apify.filter_recent_items(items, max_age_days=14, now_ts=now_ts)
        self.assertEqual([x["id"] for x in fresh_14], ["a"])
        self.assertEqual(drop_14, 1)

        fresh_none, drop_none = apify.filter_recent_items(items, max_age_days=None, now_ts=now_ts)
        self.assertEqual(len(fresh_none), 2)
        self.assertEqual(drop_none, 0)

        for bad in (-1, True, "30"):
            with self.assertRaises(ValueError):
                apify.filter_recent_items(items, max_age_days=bad, now_ts=now_ts)


class MultiShapeNormalizationTests(_NoNetworkCase):
    def test_norm_ig_extracts_fields_across_hashtag_and_creator_shapes(self):
        now_ts = 1_797_854_400
        # Shape 1: hashtag actor with ownerFollowersCount & displayUrl & ISO Z
        row_hashtag = {
            "shortCode": "IgHash01",
            "url": "https://www.instagram.com/reel/IgHash01/",
            "caption": "Morning workflow demo",
            "ownerUsername": "founder_sara",
            "ownerFollowersCount": "14,200",
            "timestamp": "2026-12-15T10:00:00.000Z",
            "displayUrl": "https://cdn.example/ig_hash_01.jpg",
            "videoDuration": 27.5,
            "videoPlayCount": 92_000,
            "likesCount": 3_100,
            "commentsCount": 88,
        }
        it1 = apify._norm_ig(row_hashtag, "#workflow (apify)", fetched_at=now_ts)
        self.assertIsNotNone(it1)
        self.assertEqual(it1["author"], "founder_sara")
        self.assertEqual(it1["author_followers"], 14_200)
        self.assertEqual(it1["extra"]["author_followers"], 14_200)
        self.assertIsNotNone(it1["published_at"])
        self.assertEqual(it1["thumbnail_url"], "https://cdn.example/ig_hash_01.jpg")
        self.assertEqual(it1["extra"]["thumb"], "https://cdn.example/ig_hash_01.jpg")
        self.assertEqual(it1["duration"], 27.5)
        self.assertEqual(it1["views"], 92_000)

        # Shape 2: creator-reel / GraphQL-like nested owner & epoch ms & images dict
        row_nested = {
            "code": "IgNested02",
            "owner": {"username": "@coach_dan", "edge_followed_by": {"count": 6_850}},
            "taken_at_timestamp": (now_ts - 4 * 86400) * 1000,
            "images": [{"url": "https://cdn.example/nested_thumb.jpg"}],
            "durationSeconds": "34",
            "igPlayCount": 64_500,
            "caption": "Repeatable series episode 4",
        }
        it2 = apify._norm_ig(row_nested, "@coach_dan (apify-reels)", fetched_at=now_ts, allow_default_url=True)
        self.assertIsNotNone(it2)
        self.assertEqual(it2["id"], "ig:IgNested02")
        self.assertEqual(it2["url"], "https://www.instagram.com/reel/IgNested02/")
        self.assertEqual(it2["author"], "coach_dan")
        self.assertEqual(it2["author_followers"], 6_850)
        self.assertEqual(it2["published_at"], now_ts - 4 * 86400)
        self.assertEqual(it2["thumbnail_url"], "https://cdn.example/nested_thumb.jpg")
        self.assertEqual(it2["extra"]["thumb"], "https://cdn.example/nested_thumb.jpg")
        self.assertEqual(it2["duration"], 34)
        self.assertEqual(it2["views"], 64_500)

    def test_norm_tt_extracts_fields_across_hashtag_and_profile_shapes(self):
        now_ts = 1_797_854_400
        # Shape 1: clockworks standard authorMeta + videoMeta + createTimeISO
        row_std = {
            "id": "77001",
            "webVideoUrl": "https://www.tiktok.com/@builder_leo/video/77001",
            "text": "Day 12 building in public",
            "createTimeISO": "2026-12-18T08:30:00+00:00",
            "authorMeta": {"name": "builder_leo", "fans": 8_400},
            "videoMeta": {"duration": 31, "coverUrl": "https://cdn.example/tt_77001.jpg"},
            "playCount": 115_000,
            "diggCount": 4_200,
            "commentCount": 130,
        }
        it1 = apify._norm_tt(row_std, "#buildinpublic (apify)", fetched_at=now_ts)
        self.assertIsNotNone(it1)
        self.assertEqual(it1["author"], "builder_leo")
        self.assertEqual(it1["author_followers"], 8_400)
        self.assertEqual(it1["extra"]["author_followers"], 8_400)
        self.assertIsNotNone(it1["published_at"])
        self.assertEqual(it1["thumbnail_url"], "https://cdn.example/tt_77001.jpg")
        self.assertEqual(it1["extra"]["thumb"], "https://cdn.example/tt_77001.jpg")
        self.assertEqual(it1["duration"], 31)
        self.assertEqual(it1["views"], 115_000)

        # Shape 2: creator profile payload with numeric createTime, authorStats, nested stats, fallback URL
        row_alt = {
            "aweme_id": "77002",
            "desc": "Part 2 of the daily teardown",
            "createTime": now_ts - 6 * 86400,
            "author": {"uniqueId": "teardown_kai"},
            "authorStats": {"followerCount": "22,500"},
            "cover": "https://cdn.example/tt_77002.jpg",
            "duration": 24,
            "stats": {"playCount": 78_000, "diggCount": 2_900, "commentCount": 75, "shareCount": 40, "collectCount": 310},
        }
        it2 = apify._norm_tt(row_alt, "@teardown_kai (apify-profile)", fetched_at=now_ts, allow_default_url=True)
        self.assertIsNotNone(it2)
        self.assertEqual(it2["id"], "tt:77002")
        self.assertEqual(it2["url"], "https://www.tiktok.com/@teardown_kai/video/77002")
        self.assertEqual(it2["author"], "teardown_kai")
        self.assertEqual(it2["author_followers"], 22_500)
        self.assertEqual(it2["published_at"], now_ts - 6 * 86400)
        self.assertEqual(it2["thumbnail_url"], "https://cdn.example/tt_77002.jpg")
        self.assertEqual(it2["extra"]["thumb"], "https://cdn.example/tt_77002.jpg")
        self.assertEqual(it2["duration"], 24)
        self.assertEqual(it2["views"], 78_000)
        self.assertEqual(it2["saves"], 310)


class ApifyCreatorFeedAndRecencySearchTests(_NoNetworkCase):
    def test_fetch_creator_feed_propagates_ig_profile_followers_onto_every_reel(self):
        ledger = spend.Ledger(os.path.join(self._tmp, "ig_feed.jsonl"), 5_000_000)
        now_ts = 1_797_854_400
        payload = [
            {
                "shortCode": "R01",
                "url": "https://www.instagram.com/reel/R01/",
                "caption": "Series ep 1",
                "ownerUsername": "coach_maya",
                "ownerFollowersCount": 19_400,
                "timestamp": "2026-12-16T12:00:00Z",
                "displayUrl": "https://cdn.example/r01.jpg",
                "videoDuration": 22,
                "videoPlayCount": 88_000,
            },
            {
                "shortCode": "R02",
                "url": "https://www.instagram.com/reel/R02/",
                "caption": "Series ep 2 (missing ownerFollowersCount on row)",
                "ownerUsername": "coach_maya",
                "timestamp": "2026-12-14T12:00:00Z",
                "displayUrl": "https://cdn.example/r02.jpg",
                "videoDuration": 25,
                "videoPlayCount": 14_000,
            },
            {
                "shortCode": "R03_OLD",
                "url": "https://www.instagram.com/reel/R03_OLD/",
                "caption": "August clip",
                "ownerUsername": "coach_maya",
                "timestamp": "2026-08-10T12:00:00Z",
                "displayUrl": "https://cdn.example/r03.jpg",
                "videoDuration": 20,
                "videoPlayCount": 500_000,
            },
        ]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(payload))):
            items = apify.fetch_creator_feed(
                "instagram", "@coach_maya", limit=12, ledger=ledger, token="tok_ig", max_age_days=30, now_ts=now_ts
            )

        self.assertEqual([it["id"] for it in items], ["ig:R01", "ig:R02"])
        self.assertTrue(all(it["author_followers"] == 19_400 for it in items))

    def test_tiktok_search_sends_recent_sorting_and_filters_stale_items(self):
        prov = ApifyProvider("tok_tt", default_recent_days=30, default_max_age_days=30)
        now_ts = int(datetime.datetime(2026, 12, 21, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        payload = [
            {
                "id": "old_aug",
                "webVideoUrl": "https://www.tiktok.com/@stale_u/video/old_aug",
                "text": "Stale August video",
                "createTimeISO": "2026-08-20T12:00:00Z",
                "authorMeta": {"name": "stale_u", "fans": 5_000},
                "videoMeta": {"duration": 20, "coverUrl": "https://cdn.example/old.jpg"},
                "playCount": 900_000,
            },
            {
                "id": "fresh_dec",
                "webVideoUrl": "https://www.tiktok.com/@fresh_u/video/fresh_dec",
                "text": "Fresh December video",
                "createTimeISO": "2026-12-18T12:00:00Z",
                "authorMeta": {"name": "fresh_u", "fans": 7_500},
                "videoMeta": {"duration": 26, "coverUrl": "https://cdn.example/fresh.jpg"},
                "playCount": 82_000,
            },
        ]
        captured = []

        def fake_open(req, *args, **kwargs):
            captured.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResp(payload)

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)):
            items, _ = prov.search("tiktok", "indieapp", 10, now_ts=now_ts)

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["searchSection"], "/video")
        self.assertEqual(captured[0]["oldestPostDateUnified"], "30 days")
        self.assertEqual(captured[0]["resultsPerPage"], 10)
        self.assertEqual([it["id"] for it in items], ["tt:fresh_dec"])


class YouTubeRecencyAndNoiseTests(_NoNetworkCase):
    def test_is_repost_noise_channel_distinguishes_clip_farms_from_real_creators(self):
        for noisy in (
            "Podcast Clips Daily",
            "Viral Shorts Compilation",
            "Clips Central",
            "Best of TikTok",
            "Motivation Clips Hub",
            "Hormozi Reposts",
        ):
            with self.subTest(noisy=noisy):
                self.assertTrue(video.is_repost_noise_channel(noisy))

        for real in (
            "Coach Ana",
            "BusyDadFitness",
            "Indie Founder Lab",
            "Alex Builds Apps",
            "ch1",
        ):
            with self.subTest(real=real):
                self.assertFalse(video.is_repost_noise_channel(real))

    def test_youtube_drops_stale_shorts_and_discovered_repost_noise_channels(self):
        now_ts = int(datetime.datetime(2026, 12, 21, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        fresh_ts = now_ts - 6 * 86400
        stale_ts = now_ts - 110 * 86400

        conn = D.connect()
        try:
            prev_override = util.APPS_OVERRIDE
            util.APPS_OVERRIDE = {
                "demo": {
                    "youtube_hashtags": [],
                    "youtube_queries": ["demo app"],
                    "youtube_channels": [],
                }
            }
            fake_search_res = (
                {
                    "https://www.youtube.com/channel/UCreal01": {"niches": {"demo"}, "tags": {"search: demo app"}, "views": 90_000},
                    "https://www.youtube.com/channel/UCnoise1": {"niches": {"demo"}, "tags": {"search: demo app"}, "views": 500_000},
                },
                [],
            )

            def fake_ch_videos(url):
                if "UCnoise1" in url:
                    return {
                        "channel": "Podcast Clips Daily",
                        "channel_id": "UCnoise1",
                        "followers": 250_000,
                        "median": 40_000,
                        "count": 10,
                        "median_rounded": False,
                        "entries": [{"id": "noiseVid1", "title": "Clipped pod", "duration": 25}],
                        "feed": {"noiseVid1": {"published_at": fresh_ts, "views": 500_000, "likes": 10_000, "text": ""}},
                        "fallback": None,
                    }
                return {
                    "channel": "Indie Founder Lab",
                    "channel_id": "UCreal01",
                    "followers": 12_000,
                    "median": 8_000,
                    "count": 10,
                    "median_rounded": False,
                    "entries": [
                        {"id": "freshVid1", "title": "Fresh workflow", "duration": 28},
                        {"id": "staleAug1", "title": "August clip", "duration": 24},
                    ],
                    "feed": {
                        "freshVid1": {"published_at": fresh_ts, "views": 75_000, "likes": 2_200, "text": "fresh"},
                        "staleAug1": {"published_at": stale_ts, "views": 400_000, "likes": 9_000, "text": "stale"},
                    },
                    "fallback": None,
                }

            try:
                with (
                    mock.patch.object(video, "_hashtag_lists", return_value=({}, [])),
                    mock.patch.object(video, "_search_channels", return_value=fake_search_res),
                    mock.patch.object(video, "_channel_videos", side_effect=fake_ch_videos),
                ):
                    items, _fails = video.youtube(conn, max_age_days=30, now_ts=now_ts)
            finally:
                util.APPS_OVERRIDE = prev_override

            self.assertEqual([it["id"] for it in items], ["yt:freshVid1"])
        finally:
            conn.close()


class NicheRecencyAndBackfillTests(_NoNetworkCase):
    def _insert_video(self, conn, run_id, vid, platform, author, views, age_days, now_ts, outlier=5.0, baseline_n=10):
        pub = int(now_ts - age_days * 86400)
        url = (
            f"https://www.instagram.com/reel/{vid}/"
            if platform == "instagram"
            else f"https://www.tiktok.com/@{author}/video/{vid}"
        )
        D.upsert_item(
            conn,
            run_id,
            {
                "id": f"{platform[:2]}:{vid}",
                "kind": "video",
                "platform": platform,
                "url": url,
                "title": f"Clip {vid}",
                "text": f"Clip {vid}",
                "author": author,
                "published_at": pub,
                "fetched_at": now_ts,
                "duration": 25.0,
                "extra": {"thumb": f"https://cdn.example/{vid}.jpg"},
                "niches": ["saas"],
                "metrics": {"views": views, "likes": 2_000, "comments": 80, "shares": 25, "saves": 50},
            },
        )
        parts = {
            "age_days": float(age_days),
            "outlier": outlier,
            "baseline_n": baseline_n,
            "baseline_median": views / outlier if outlier else None,
            "pace": 0.8,
            "engagement": 0.05,
        }
        conn.execute(
            "INSERT OR REPLACE INTO scores(run_id, item_id, perf, parts) VALUES(?,?,?,?)",
            (run_id, f"{platform[:2]}:{vid}", 0.85, json.dumps(parts)),
        )
        conn.execute(
            "INSERT OR REPLACE INTO link_checks(url, ok, status, checked_at) VALUES(?,?,?,?)",
            (url, 1, 200, now_ts),
        )
        return {
            "id": f"{platform[:2]}:{vid}",
            "platform": platform,
            "url": url,
            "author": author,
            "title": f"Clip {vid}",
            "text": f"Clip {vid}",
            "published_at": pub,
            "fetched_at": now_ts,
            "duration": 25.0,
            "views": views,
            "likes": 2_000,
            "comments": 80,
            "shares": 25,
            "saves": 50,
            "age_days": float(age_days),
            "outlier": outlier,
            "baseline_n": baseline_n,
            "baseline_median": views / outlier if outlier else None,
            "perf": 0.85,
        }

    def test_finish_rejects_stale_videos_with_explicit_reason_and_keeps_fresh(self):
        now_ts = int(datetime.datetime(2026, 12, 21, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        conn = D.connect()
        try:
            run_id = conn.execute(
                "INSERT INTO runs(started_at, status, stats) VALUES(?,?,?)", (now_ts, "running", "{}")
            ).lastrowid
            videos = [
                self._insert_video(conn, run_id, "Fresh1", "instagram", "auth_a", 120_000, 4.0, now_ts),
                self._insert_video(conn, run_id, "Fresh2", "tiktok", "auth_b", 95_000, 12.0, now_ts),
                self._insert_video(conn, run_id, "Fresh3", "instagram", "auth_c", 80_000, 20.0, now_ts),
                self._insert_video(conn, run_id, "Stale22", "tiktok", "auth_old0", 700_000, 22.0, now_ts),
                self._insert_video(conn, run_id, "Stale45", "tiktok", "auth_old1", 900_000, 45.0, now_ts),
                self._insert_video(conn, run_id, "StaleAug", "instagram", "auth_old2", 1_500_000, 125.0, now_ts),
            ]
            conn.commit()
            judgements = {
                v["id"]: {"relevance": 5, "sure": 0.9, "reason": "Strong niche fit", "source": "strong"}
                for v in videos
            }
            url_links = {v["url"]: True for v in videos}
            out_path = os.path.join(self._tmp, "refs.json")
            spend_info = {
                "paid_search_micros_this_run": 0,
                "paid_search_micros_total": 0,
                "cap_micros": 0,
                "llm_calls": 0,
            }
            result, problems = niche._finish(
                conn, run_id, "saas demo", 3, videos, judgements, url_links, [], spend_info,
                out_path, 0, persist=True, max_age_days=21,
            )

            self.assertEqual(problems, [])
            self.assertEqual(result["status"], "ok")
            ref_ids = [r["id"] for r in result["references"]]
            loose_ids = [r["id"] for r in result["loosely_related"]]
            self.assertEqual(set(ref_ids), {"in:Fresh1", "ti:Fresh2", "in:Fresh3"})
            self.assertNotIn("ti:Stale22", ref_ids + loose_ids)
            self.assertNotIn("ti:Stale45", ref_ids + loose_ids)
            self.assertNotIn("in:StaleAug", ref_ids + loose_ids)
            self.assertEqual(result["rejected"].get("stale_older_than_21d"), 3)
        finally:
            conn.close()

    def test_paid_loop_respects_ledger_budget_cap_during_series_backfill(self):
        now_ts = util.now()
        ig_items = [
            {
                "id": f"ig:hi_{idx}",
                "kind": "video",
                "platform": "instagram",
                "url": f"https://www.instagram.com/reel/HI{idx:04d}/",
                "title": f"Workflow demo {idx}",
                "text": f"Workflow demo {idx} #workflow",
                "author": f"ig_creator_{idx}",
                "published_at": now_ts - idx * 86400,
                "fetched_at": now_ts,
                "duration": 25.0,
                "metrics": {"views": 100_000 - idx * 10_000, "likes": 3_000, "comments": 90},
                "extra": {},
                "niches": ["workflow"],
            }
            for idx in range(1, 5)
        ]
        real_apify = ApifyProvider("fake-apify-token")
        backfill_calls = []

        def fake_search(platform, tag, limit, **kwargs):
            if platform == "instagram":
                return copy.deepcopy(ig_items), limit * spend.APIFY_COST_MICROS["instagram_per_item"]
            return [], 0

        def fake_ig_creator(handle, limit=18, *, conn=None, run_id=None, ledger=None, ledger_path=None, token=None):
            backfill_calls.append(handle)
            unit = spend.APIFY_COST_MICROS["instagram_per_item"]
            return spend.paid_call(ledger, limit * unit, lambda: ([], limit * unit), note=f"cap_test:{handle}")

        conn = D.connect()
        try:
            run_id = conn.execute(
                "INSERT INTO runs(started_at, status, stats) VALUES(?,?,?)", (now_ts, "running", "{}")
            ).lastrowid
            conn.commit()
            prof = {"social_hashtags": ["workflow"]}
            cfg = copy.deepcopy(util.config())
            cfg["social"]["enabled"] = True
            cfg["social"]["limit"] = 10  # 10 * $0.0026 = $0.026
            ledger_path = os.path.join(self._tmp, "cap_ledger.jsonl")
            # Budget allows 1 hashtag search ($0.026) + exactly 1 creator backfill (12 * $0.0026 = $0.0312) = $0.0572 < $0.065
            with (
                mock.patch.object(providers, "get_provider", return_value=real_apify),
                mock.patch.object(real_apify, "search", side_effect=fake_search),
                mock.patch.object(providers.apify, "instagram_creator_reels", side_effect=fake_ig_creator),
                mock.patch.object(llm, "chat", return_value="[]"),
            ):
                _v, _dec, run_committed, _tot, _cap = niche._paid_loop(
                    conn, run_id, "workflow", "workflow", prof, [], 3, cfg, 0.065,
                    False, ledger_path, {}, set(), set(), [0], max_age_days=30,
                )

            self.assertEqual(backfill_calls, ["ig_creator_1"])
            self.assertLessEqual(run_committed, 65_000)
        finally:
            conn.close()

    def test_paid_loop_prioritizes_50k_fresh_tiktok_and_ig_backfill_and_propagates_followers(self):
        now_ts = util.now()
        tt_items = [
            {
                "id": "tt:stale_mega",
                "kind": "video",
                "platform": "tiktok",
                "url": "https://www.tiktok.com/@stale_aug/video/stale_mega",
                "title": "Old August viral clip",
                "text": "Old August viral clip #workflow",
                "author": "stale_aug",
                "published_at": now_ts - 120 * 86400,
                "fetched_at": now_ts,
                "duration": 25.0,
                "metrics": {"views": 2_000_000, "likes": 80_000, "comments": 900},
                "extra": {},
                "niches": ["workflow"],
            },
            {
                "id": "tt:fresh_hi_1",
                "kind": "video",
                "platform": "tiktok",
                "url": "https://www.tiktok.com/@tk_series_1/video/fresh_hi_1",
                "title": "Day 5 automating workflow",
                "text": "Day 5 automating workflow #workflow",
                "author": "tk_series_1",
                "published_at": now_ts - 3 * 86400,
                "fetched_at": now_ts,
                "duration": 26.0,
                "metrics": {"views": 130_000, "likes": 5_000, "comments": 140},
                "extra": {},
                "niches": ["workflow"],
            },
            {
                "id": "tt:fresh_hi_2",
                "kind": "video",
                "platform": "tiktok",
                "url": "https://www.tiktok.com/@tk_series_2/video/fresh_hi_2",
                "title": "Automate client intake in 30s",
                "text": "Automate client intake in 30s #workflow",
                "author": "tk_series_2",
                "published_at": now_ts - 5 * 86400,
                "fetched_at": now_ts,
                "duration": 28.0,
                "metrics": {"views": 75_000, "likes": 2_800, "comments": 65},
                "extra": {},
                "niches": ["workflow"],
            },
            {
                "id": "tt:fresh_hi_3",
                "kind": "video",
                "platform": "tiktok",
                "url": "https://www.tiktok.com/@tk_series_3/video/fresh_hi_3",
                "title": "Weekly ops demo part 3",
                "text": "Weekly ops demo part 3 #workflow",
                "author": "tk_series_3",
                "published_at": now_ts - 7 * 86400,
                "fetched_at": now_ts,
                "duration": 24.0,
                "metrics": {"views": 55_000, "likes": 1_900, "comments": 45},
                "extra": {},
                "niches": ["workflow"],
            },
        ]

        real_apify = ApifyProvider("fake-apify-token")
        backfill_calls = []

        def fake_search(platform, tag, limit, **kwargs):
            if platform == "tiktok":
                self.assertEqual(real_apify._recent_days, 30)
                return copy.deepcopy(tt_items), len(tt_items) * spend.APIFY_COST_MICROS["tiktok_per_item"]
            return [], 0

        def fake_tiktok_creator(handle, limit=12, *, conn=None, run_id=None, ledger=None, ledger_path=None, token=None):
            backfill_calls.append((handle, limit))
            unit = spend.APIFY_COST_MICROS["tiktok_per_item"]

            def _op():
                vids = [
                    {
                        "id": f"tt:{handle}_s{i}",
                        "kind": "video",
                        "platform": "tiktok",
                        "url": f"https://www.tiktok.com/@{handle}/video/{handle}_s{i}",
                        "title": f"Series ep {i}",
                        "text": f"Series ep {i}",
                        "author": handle,
                        "author_followers": 9_500,
                        "published_at": now_ts - (8 + i) * 86400,
                        "fetched_at": now_ts,
                        "duration": 25.0,
                        "metrics": {"views": 8_000, "likes": 250, "comments": 12},
                        "extra": {"author_followers": 9_500},
                    }
                    for i in range(1, 7)
                ]
                return vids, len(vids) * unit

            return spend.paid_call(ledger, limit * unit, _op, note=f"test_tk:{handle}")

        def fake_llm_chat(role, prompt, **kwargs):
            import re
            ids = re.findall(r"\b(V\d{2})\b", prompt)
            return json.dumps([{"id": i, "relevance": 4, "sure": 0.8, "reason": "workflow"} for i in sorted(set(ids))])

        conn = D.connect()
        try:
            run_id = conn.execute(
                "INSERT INTO runs(started_at, status, stats) VALUES(?,?,?)", (now_ts, "running", "{}")
            ).lastrowid
            conn.commit()
            prof = {"social_hashtags": ["workflow"]}
            cfg = copy.deepcopy(util.config())
            cfg["social"]["enabled"] = True
            cfg["social"]["limit"] = 10
            ledger_path = os.path.join(self._tmp, "tk_series_ledger.jsonl")

            with (
                mock.patch.object(providers, "get_provider", return_value=real_apify),
                mock.patch.object(real_apify, "search", side_effect=fake_search),
                mock.patch.object(providers.apify, "tiktok_creator_videos", side_effect=fake_tiktok_creator),
                mock.patch.object(llm, "chat", side_effect=fake_llm_chat),
            ):
                videos, _decisions, _rc, _tc, _cap = niche._paid_loop(
                    conn, run_id, "workflow", "workflow automation", prof, [], 3, cfg, 1.50,
                    False, ledger_path, {}, set(), set(), [0], max_age_days=30,
                )

            called_handles = [h for h, _ in backfill_calls]
            # Stale August 2M-view creator must NOT be backfilled; all 3 fresh >=50k creators ARE backfilled with limit=12
            self.assertNotIn("stale_aug", called_handles)
            self.assertEqual(called_handles, ["tk_series_1", "tk_series_2", "tk_series_3"])
            self.assertTrue(all(lim == 12 for _, lim in backfill_calls))

            # Verify follower backfill propagated onto the original hashtag hit row in SQLite
            row = conn.execute("SELECT author_followers FROM items WHERE id='tt:fresh_hi_1'").fetchone()
            self.assertEqual(row["author_followers"], 9_500)
            by_id = {v["id"]: v for v in videos}
            self.assertEqual(by_id["tt:fresh_hi_1"]["author_followers"], 9_500)
            self.assertIsNotNone(by_id["tt:fresh_hi_1"]["outlier"])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
