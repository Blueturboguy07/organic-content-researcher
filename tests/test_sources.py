"""Source collector, paid provider, and link check freshness tests for Rulings 18 to 20, 23, and 24."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import atexit
import calendar
import contextlib
import copy
import datetime
import email.message
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="sources_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "sources.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hypothesis import given, settings, strategies as st  # noqa: E402
from researcher import account, db as D, decide, describe, niche, spend  # noqa: E402
from researcher.collectors import social, video  # noqa: E402
from researcher.providers import SearchProvider, apify, get_provider  # noqa: E402
try:
    from tests.test_account_ceiling import answer_limits
except ImportError:
    from test_account_ceiling import answer_limits

HYP_FAST = settings(derandomize=True, deadline=None, max_examples=100)

_TITLE_ALPHA = st.characters(blacklist_categories=("Cs", "Cc"))
_TITLE_ST = st.one_of(
    st.text(alphabet=_TITLE_ALPHA, min_size=1, max_size=80),
    st.builds(
        lambda a, b: f'{a}, 5 million views, 12,345, "{b}"',
        st.text(alphabet=_TITLE_ALPHA, min_size=1, max_size=25),
        st.text(alphabet=_TITLE_ALPHA, min_size=0, max_size=25),
    ),
)


def _fresh_db(tmpdir, name="store.sqlite"):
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

        def _block_network(*args, **kwargs):
            raise AssertionError("network connection is forbidden in tests")

        patcher = mock.patch.object(socket.socket, "connect", side_effect=_block_network)
        patcher.start()
        self.addCleanup(patcher.stop)


class _FakeHTTPResp:
    def __init__(self, payload, status=200):
        if isinstance(payload, (bytes, bytearray)):
            self._raw = bytes(payload)
        else:
            self._raw = json.dumps(payload).encode("utf8")
        self.status = status
        self.code = status
        self.headers = email.message.Message()

    def getcode(self):
        return self.status

    def read(self, amt=None):
        if amt is None:
            return self._raw
        return self._raw[:amt]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _http_error(url, code, message="request failed"):
    raw = json.dumps({"error": {"message": message}}).encode("utf8")
    return urllib.error.HTTPError(url, code, message, email.message.Message(), io.BytesIO(raw))


def _shorts_lockup(vid, accessibility_text):
    return {
        "shortsLockupViewModel": {
            "entityId": f"shorts-shelf-item-{vid}",
            "accessibilityText": accessibility_text,
            "onTap": {
                "innertubeCommand": {
                    "commandMetadata": {
                        "webCommandMetadata": {
                            "url": f"/shorts/{vid}",
                            "webPageType": "WEB_PAGE_TYPE_SHORTS",
                        }
                    },
                    "reelWatchEndpoint": {"videoId": vid},
                }
            },
            "thumbnail": {
                "sources": [{"url": f"https://i.ytimg.com/vi/{vid}/oardefault.jpg"}]
            },
        }
    }


def _shorts_page_html(entries, ensure_ascii=False):
    items = [{"richItemRenderer": {"content": _shorts_lockup(vid, text)}} for vid, text in entries]
    data = {
        "contents": {
            "twoColumnBrowseResultsRenderer": {
                "tabs": [{
                    "tabRenderer": {
                        "content": {
                            "richGridRenderer": {"contents": items}
                        }
                    }
                }]
            }
        }
    }
    blob = json.dumps(data, ensure_ascii=ensure_ascii, separators=(",", ":"))
    return f"<!doctype html><html><head></head><body><script>var ytInitialData = {blob};</script></body></html>"


def _feed_xml(entries):
    """Build YouTube channel Atom feed XML matching upstream_reference/video.py."""
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" '
        'xmlns:media="http://search.yahoo.com/mrss/" '
        'xmlns="http://www.w3.org/2005/Atom">',
    ]
    for en in entries:
        vid = en["id"]
        pub = en.get("published", "")
        desc = en.get("description", "")
        views = en.get("views")
        likes = en.get("likes")
        parts.append("<entry>")
        parts.append(f"<yt:videoId>{vid}</yt:videoId>")
        if pub is not None:
            parts.append(f"<published>{pub}</published>")
        parts.append("<media:group>")
        parts.append(f"<media:description>{desc}</media:description>")
        parts.append("<media:community>")
        if likes is not None:
            parts.append(f'<media:starRating count="{likes}" average="5.00" min="1" max="5"/>')
        if views is not None:
            parts.append(f'<media:statistics views="{views}"/>')
        parts.append("</media:community>")
        parts.append("</media:group>")
        parts.append("</entry>")
    parts.append("</feed>")
    return "".join(parts).encode("utf8")


def _extract_video_id_from_args(args):
    for a in args:
        if not isinstance(a, str):
            continue
        m = re.search(r"/shorts/([A-Za-z0-9_-]+)", a)
        if m:
            return m.group(1)
        m = re.search(r"[?&]v=([A-Za-z0-9_-]+)", a)
        if m:
            return m.group(1)
        m = re.search(r"youtu\.be/([A-Za-z0-9_-]+)", a)
        if m:
            return m.group(1)
    return None


def _vid(
    vid="tt:1", platform="tiktok", url="https://tiktok.com/@alice/video/1",
    author="alice", text="Busy dad 15 min home workout", views=50_000,
    likes=1200, comments=40, shares=10, saves=20, outlier=8.0, baseline_n=12,
    age_days=5.0, published_at=1_759_500_000, fetched_at=1_760_000_000, perf=0.8,
):
    return {
        "id": vid, "platform": platform, "url": url, "author": author,
        "title": text[:120], "text": text, "published_at": published_at, "fetched_at": fetched_at,
        "views": views, "likes": likes, "comments": comments, "shares": shares, "saves": saves,
        "outlier": outlier, "baseline_n": baseline_n, "age_days": age_days, "perf": perf,
    }


def _j(relevance=5, sure=0.9, reason="fits busy dad fitness", source="strong"):
    return {"relevance": relevance, "sure": sure, "reason": reason, "source": source}


class ShortsPageViewsTests(_NoNetworkTestCase):
    def test_hand_computed_wordings(self):
        cases = [
            ("vidWord0001", "Comma thousands, 1,234 views - play Short", 1_234),
            ("vidWord0002", "Multi comma, 1,234,567 views - play Short", 1_234_567),
            ("vidWord0003", "K suffix, 12K views - play Short", 12_000),
            ("vidWord0004", "Decimal K, 1.5K views - play Short", 1_500),
            ("vidWord0005", "Whole million, 30 million views - play Short", 30_000_000),
            ("vidWord0006", "Decimal million, 1.2 million views - play Short", 1_200_000),
            ("vidWord0007", "Whole billion, 2 billion views - play Short", 2_000_000_000),
            ("vidWord0008", "Decimal billion, 1.5 billion views - play Short", 1_500_000_000),
            ("vidWord0009", "Singular view, 1 view - play Short", 1),
            ("vidWord0010", "Zero wording, No views - play Short", 0),
            ("vidWord0011", "Small count, 42 views - play Short", 42),
        ]
        html = _shorts_page_html([(vid, txt) for vid, txt, _ in cases])
        got = video.shorts_page_views(html)
        expected = {vid: count for vid, _, count in cases}
        self.assertEqual(got, expected)

    def test_escaped_json_text(self):
        cases = [
            ("vidEsc00001", 'He said "do 3 sets" \\ caf\u00e9 routine, 1,234 views - play Short', 1_234),
            ("vidEsc00002", 'Line with "quotes" & 5 million views inside, 12K views - play Short', 12_000),
            ("vidEsc00003", 'Backslash \\ and unicode \u2019 tip, No views - play Short', 0),
        ]
        # ensure_ascii=True forces \u00e9, \u2019, escaped quotes, and escaped backslashes inside JSON
        html = _shorts_page_html([(vid, txt) for vid, txt, _ in cases], ensure_ascii=True)
        # Also inject explicit \u0026 escape as YouTube emits in ytInitialData
        html = html.replace("&", r"\u0026")
        got = video.shorts_page_views(html)
        expected = {vid: count for vid, _, count in cases}
        self.assertEqual(got, expected)

    def test_titles_with_commas_digits_and_5_million_views(self):
        cases = [
            ("vidTrap0001", "How I got 5 million views, 10 tips, 2026, 1,234 views - play Short", 1_234),
            ("vidTrap0002", "5 million views, 999 reps, 2nd try, No views - play Short", 0),
            ("vidTrap0003", "Road to 5 million views, day 7, 1 view - play Short", 1),
            ("vidTrap0004", 'He said "5 million views", 42,000 likes, 12K views - play Short', 12_000),
            ("vidTrap0005", "Why 5 million views, 3 steps worked, 30 million views - play Short", 30_000_000),
            ("vidTrap0006", "5 million views, 1.2 million views, 77 views - play Short", 77),
        ]
        html = _shorts_page_html([(vid, txt) for vid, txt, _ in cases])
        got = video.shorts_page_views(html)
        expected = {vid: count for vid, _, count in cases}
        self.assertEqual(got, expected)

    def test_junk_bytes_empty_and_non_matching_text(self):
        self.assertEqual(video.shorts_page_views(""), {})
        self.assertEqual(video.shorts_page_views(b""), {})
        self.assertEqual(video.shorts_page_views("<html><body>no shorts here</body></html>"), {})
        self.assertEqual(video.shorts_page_views("plain text 1,234 views - play Short"), {})
        self.assertEqual(video.shorts_page_views(b"\xff\xfe random junk bytes \x80\x00"), {})

        # Valid UTF-8 bytes input works
        valid_bytes = _shorts_page_html([
            ("vidByte0001", "Caf\u00e9 stretch, 1.2 million views - play Short"),
            ("vidByte0002", "Quick mobility, No views - play Short"),
        ]).encode("utf8")
        self.assertEqual(video.shorts_page_views(valid_bytes), {"vidByte0001": 1_200_000, "vidByte0002": 0})

        # Non-matching accessibilityText gives no entry while valid neighbours still parse
        mixed = _shorts_page_html([
            ("vidBad00001", "Title with no view count - play Short"),
            ("vidBad00002", "Title, many views - play Short"),
            ("vidBad00003", "Title, 500 likes - play Short"),
            ("vidBad00004", ""),
            ("vidGood0001", "Valid Short, 850 views - play Short"),
        ])
        self.assertEqual(video.shorts_page_views(mixed), {"vidGood0001": 850})

    @HYP_FAST
    @given(title=_TITLE_ST, count=st.integers(min_value=0, max_value=999))
    def test_hypothesis_any_title_and_count_0_to_999(self, title, count):
        if count == 0:
            wording = "No views"
        elif count == 1:
            wording = "1 view"
        else:
            wording = f"{count} views"
        vid = "AbCdEf01234"
        html = _shorts_page_html([(vid, f"{title}, {wording} - play Short")])
        self.assertEqual(video.shorts_page_views(html), {vid: count})


class ChannelVideosAndYoutubeTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="video_r18_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_list_without_views_plus_page_rounded_counts_plus_good_feed(self):
        channel_url = "https://www.youtube.com/@dadfit"
        cid = "UCtestchan001"
        ts_5 = int(datetime.datetime(2026, 12, 10, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        ts_3 = int(datetime.datetime(2026, 12, 8, 9, 30, 0, tzinfo=datetime.timezone.utc).timestamp())

        # Flat playlist returns entries with NO view counts (missing key and None)
        playlist = {
            "channel": "Dad Fit",
            "channel_id": cid,
            "channel_follower_count": 25_000,
            "entries": [
                {"id": "vidCh000001", "title": "Short 1", "duration": 20},
                {"id": "vidCh000002", "title": "Short 2", "duration": 22, "view_count": None},
                {"id": "vidCh000003", "title": "Short 3", "duration": 25},
                {"id": "vidCh000004", "title": "Short 4", "duration": 18, "view_count": None},
                {"id": "vidCh000005", "title": "Short 5", "duration": 30},
            ],
        }
        # Rounded views on /shorts page: [2000, 4000, 10000, 12000, 50000] -> median 10000
        page_html = _shorts_page_html([
            ("vidCh000001", "Short 1, 2K views - play Short"),
            ("vidCh000002", "Short 2, 4K views - play Short"),
            ("vidCh000003", "Short 3, 10K views - play Short"),
            ("vidCh000004", "Short 4, 12K views - play Short"),
            ("vidCh000005", "Short 5, 50K views - play Short"),
        ]).encode("utf8")
        feed_bytes = _feed_xml([
            {
                "id": "vidCh000005",
                "published": "2026-12-10T12:00:00+00:00",
                "views": 51_234,
                "likes": 2_410,
                "description": "Exact feed description 5",
            },
            {
                "id": "vidCh000003",
                "published": "2026-12-08T09:30:00+00:00",
                "views": 10_456,
                "likes": 320,
                "description": "Exact feed description 3",
            },
        ])

        ytdlp_calls = []
        http_urls = []

        def fake_ytdlp(args, timeout=120):
            ytdlp_calls.append(list(args))
            if "--flat-playlist" in args:
                return playlist
            raise AssertionError(f"unexpected video page fetch when feed succeeded: {args}")

        def fake_http(url, *args, **kwargs):
            http_urls.append(url)
            if "feeds/videos.xml" in url:
                self.assertIn(cid, url)
                return 200, feed_bytes
            if "/shorts" in url:
                return 200, page_html
            raise AssertionError(f"unexpected http url: {url}")

        with (
            mock.patch.object(video, "ytdlp_json", side_effect=fake_ytdlp),
            mock.patch.object(video, "http", side_effect=fake_http),
        ):
            ch = video._channel_videos(channel_url)

        self.assertEqual(len(ytdlp_calls), 1)
        self.assertTrue(any("/shorts" in u for u in http_urls))
        self.assertTrue(any("feeds/videos.xml" in u for u in http_urls))
        self.assertEqual(ch["channel"], "Dad Fit")
        self.assertEqual(ch["channel_id"], cid)
        self.assertEqual(ch["followers"], 25_000)
        self.assertEqual(ch["median"], 10_000)
        self.assertEqual(ch["count"], 5)
        self.assertEqual(ch["feed"]["vidCh000005"]["views"], 51_234)
        self.assertEqual(ch["feed"]["vidCh000005"]["likes"], 2_410)
        self.assertEqual(ch["feed"]["vidCh000005"]["published_at"], ts_5)
        self.assertEqual(ch["feed"]["vidCh000003"]["views"], 10_456)
        self.assertEqual(ch["feed"]["vidCh000003"]["likes"], 320)
        self.assertEqual(ch["feed"]["vidCh000003"]["published_at"], ts_3)

    def test_feed_503_fetches_at_most_4_shorts_most_views_first(self):
        channel_url = "https://www.youtube.com/@dadfit503"
        cid = "UCtestchan503"
        # 13 entries in unsorted order.
        # Sorted rounded views: [1000, 2000, 2000, 3000, 4000, 5000, 5000, 9999, 10000, 15000, 20000, 40000, 80000]
        # Median (7th of 13) = 5000, 2 * median = 10000.
        # Eligible (>= 10000 and >= 1000): v13(80k), v12(40k), v11(20k), v10(15k), v09(10k) -> top 4 only!
        specs = [
            ("v0900000001", "10K views", 10_000),
            ("v0100000001", "1K views", 1_000),
            ("v1100000001", "20K views", 20_000),
            ("v0800000001", "9,999 views", 9_999),
            ("v0400000001", "3K views", 3_000),
            ("v1300000001", "80K views", 80_000),
            ("v0200000001", "2K views", 2_000),
            ("v0600000001", "5K views", 5_000),
            ("v1000000001", "15K views", 15_000),
            ("v0300000001", "2K views", 2_000),
            ("v1200000001", "40K views", 40_000),
            ("v0500000001", "4K views", 4_000),
            ("v0700000001", "5K views", 5_000),
        ]
        playlist = {
            "channel": "Dad Fit 503",
            "channel_id": cid,
            "channel_follower_count": 50_000,
            "entries": [{"id": vid, "title": f"Title {vid}", "duration": 21} for vid, _, _ in specs],
        }
        page_html = _shorts_page_html([(vid, f"Title {vid}, {wording} - play Short") for vid, wording, _ in specs]).encode("utf8")

        base_ts = int(datetime.datetime(2026, 12, 12, 14, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        exact_meta = {
            "v1300000001": {"timestamp": base_ts - 100, "view_count": 82_345, "like_count": 4_120, "comment_count": 115},
            "v1200000001": {"timestamp": base_ts - 200, "view_count": 41_890, "like_count": 2_050, "comment_count": 64},
            "v1100000001": {"timestamp": base_ts - 300, "view_count": 21_400, "like_count": 980, "comment_count": 33},
            "v1000000001": {"timestamp": base_ts - 400, "view_count": 15_678, "like_count": 610, "comment_count": 19},
        }
        video_page_calls = []

        def fake_ytdlp(args, timeout=120):
            if "--flat-playlist" in args:
                return playlist
            vid = _extract_video_id_from_args(args)
            video_page_calls.append(vid)
            m = exact_meta[vid]
            return {
                "id": vid,
                "title": f"Title {vid}",
                "description": f"Video page description for {vid}",
                "timestamp": m["timestamp"],
                "upload_date": "20261212",
                "view_count": m["view_count"],
                "like_count": m["like_count"],
                "comment_count": m["comment_count"],
                "duration": 21,
            }

        def fake_http(url, *args, **kwargs):
            if "feeds/videos.xml" in url:
                return 503, b"Service Unavailable"
            if "/shorts" in url:
                return 200, page_html
            raise AssertionError(f"unexpected http url: {url}")

        with (
            mock.patch.object(video, "ytdlp_json", side_effect=fake_ytdlp),
            mock.patch.object(video, "http", side_effect=fake_http),
        ):
            ch = video._channel_videos(channel_url)

        self.assertEqual(ch["median"], 5_000)
        self.assertEqual(ch["count"], 13)
        self.assertEqual(len(video_page_calls), 4)
        top4 = {"v1300000001", "v1200000001", "v1100000001", "v1000000001"}
        self.assertEqual(set(video_page_calls), top4)
        self.assertNotIn("v0900000001", video_page_calls)
        self.assertNotIn("v0800000001", video_page_calls)
        self.assertEqual(set(ch["feed"].keys()), top4)
        for vid, exp in exact_meta.items():
            f = ch["feed"][vid]
            self.assertEqual(f["published_at"], exp["timestamp"])
            self.assertEqual(f["views"], exp["view_count"])
            self.assertEqual(f["likes"], exp["like_count"])
            self.assertEqual(f["comments"], exp["comment_count"])

    def test_feed_503_enforces_1000_floor_and_exact_2x_median_boundary(self):
        ts = int(datetime.datetime(2026, 12, 11, 10, 0, 0, tzinfo=datetime.timezone.utc).timestamp())

        # Case A: low median = 200 (2 * median = 400). 500 and 999 are >= 400 but < 1000 -> only 1000 fetched.
        low_specs = [
            ("vLow0000001", "100 views"),
            ("vLow0000002", "100 views"),
            ("vLow0000003", "200 views"),
            ("vLow0000004", "200 views"),
            ("vLow0000005", "500 views"),
            ("vLow0000006", "999 views"),
            ("vLow0000007", "1,000 views"),
        ]
        low_pl = {
            "channel": "Small Chan",
            "channel_id": "UCsmallchan01",
            "channel_follower_count": 300,
            "entries": [{"id": vid, "title": vid, "duration": 15} for vid, _ in low_specs],
        }
        low_html = _shorts_page_html([(vid, f"{vid}, {w} - play Short") for vid, w in low_specs]).encode("utf8")
        low_calls = []

        def fake_ytdlp_low(args, timeout=120):
            if "--flat-playlist" in args:
                return low_pl
            vid = _extract_video_id_from_args(args)
            low_calls.append(vid)
            return {
                "id": vid, "timestamp": ts, "view_count": 1_042,
                "like_count": 55, "comment_count": 4, "description": "desc",
            }

        def fake_http_low(url, *args, **kwargs):
            if "feeds/videos.xml" in url:
                return 503, b"Service Unavailable"
            return 200, low_html

        with (
            mock.patch.object(video, "ytdlp_json", side_effect=fake_ytdlp_low),
            mock.patch.object(video, "http", side_effect=fake_http_low),
        ):
            ch_low = video._channel_videos("https://www.youtube.com/@smallchan")

        self.assertEqual(ch_low["median"], 200)
        self.assertEqual(low_calls, ["vLow0000007"])
        self.assertEqual(set(ch_low["feed"].keys()), {"vLow0000007"})

        # Case B: median = 600 (2 * median = 1200). 1199 < 1200 skipped; 1200 == 2 * median fetched.
        b_specs = [
            ("vBnd0000001", "500 views"),
            ("vBnd0000002", "500 views"),
            ("vBnd0000003", "600 views"),
            ("vBnd0000004", "1,199 views"),
            ("vBnd0000005", "1,200 views"),
        ]
        b_pl = {
            "channel": "Boundary Chan",
            "channel_id": "UCbndchan0001",
            "channel_follower_count": 900,
            "entries": [{"id": vid, "title": vid, "duration": 16} for vid, _ in b_specs],
        }
        b_html = _shorts_page_html([(vid, f"{vid}, {w} - play Short") for vid, w in b_specs]).encode("utf8")
        b_calls = []

        def fake_ytdlp_b(args, timeout=120):
            if "--flat-playlist" in args:
                return b_pl
            vid = _extract_video_id_from_args(args)
            b_calls.append(vid)
            return {
                "id": vid, "timestamp": ts, "view_count": 1_234,
                "like_count": 70, "comment_count": 8, "description": "desc",
            }

        def fake_http_b(url, *args, **kwargs):
            if "feeds/videos.xml" in url:
                return 503, b"Service Unavailable"
            return 200, b_html

        with (
            mock.patch.object(video, "ytdlp_json", side_effect=fake_ytdlp_b),
            mock.patch.object(video, "http", side_effect=fake_http_b),
        ):
            ch_b = video._channel_videos("https://www.youtube.com/@bndchan")

        self.assertEqual(ch_b["median"], 600)
        self.assertEqual(b_calls, ["vBnd0000005"])
        self.assertEqual(set(ch_b["feed"].keys()), {"vBnd0000005"})

    def test_neither_feed_nor_video_page_not_used_by_youtube(self):
        cfg = {
            "apps": {
                "fit": {
                    "youtube_channels": ["dadfit_chan"],
                    "youtube_hashtags": [],
                    "youtube_queries": [],
                }
            }
        }
        ts = int(datetime.datetime(2026, 12, 10, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        db = _fresh_db(self._tmp, "yt_neither.sqlite")
        try:
            # Subtest 1: Good feed covers only 1 dated Short (plus 1 undated entry);
            # Shorts missing from feed have neither feed nor video page and are NOT used by youtube().
            pl1 = {
                "channel": "Dad Fit",
                "channel_id": "UCytneither01",
                "channel_follower_count": 10_000,
                "entries": [
                    {"id": "vYtFeed0001", "title": "Dated in feed", "duration": 20},
                    {"id": "vYtNoPub001", "title": "Undated in feed", "duration": 20},
                    {"id": "vYtMiss0001", "title": "Missing from feed A", "duration": 20},
                    {"id": "vYtMiss0002", "title": "Missing from feed B", "duration": 20},
                    {"id": "vYtMiss0003", "title": "Missing from feed C", "duration": 20},
                ],
            }
            html1 = _shorts_page_html([
                ("vYtFeed0001", "Dated in feed, 50K views - play Short"),
                ("vYtNoPub001", "Undated in feed, 12K views - play Short"),
                ("vYtMiss0001", "Missing from feed A, 10K views - play Short"),
                ("vYtMiss0002", "Missing from feed B, 4K views - play Short"),
                ("vYtMiss0003", "Missing from feed C, 2K views - play Short"),
            ]).encode("utf8")
            feed1 = _feed_xml([
                {"id": "vYtFeed0001", "published": "2026-12-10T12:00:00+00:00", "views": 51_234, "likes": 1_800, "description": "real desc"},
                {"id": "vYtNoPub001", "published": "", "views": 12_345, "likes": 400, "description": "no time"},
            ])

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(video, "_cfg", return_value=cfg))
                if hasattr(video, "active_config"):
                    stack.enter_context(mock.patch.object(video, "active_config", return_value=cfg))
                stack.enter_context(mock.patch.object(video, "ytdlp_json", side_effect=lambda args, timeout=120: pl1))
                stack.enter_context(mock.patch.object(
                    video, "http",
                    side_effect=lambda url, *a, **kw: (200, feed1) if "feeds/videos.xml" in url else (200, html1),
                ))
                out1, _ = video.youtube(db)

            self.assertEqual([it["id"] for it in out1], ["yt:vYtFeed0001"])
            self.assertEqual(out1[0]["metrics"]["views"], 51_234)
            self.assertEqual(out1[0]["metrics"]["likes"], 1_800)
            self.assertEqual(out1[0]["published_at"], ts)
            self.assertEqual(out1[0]["extra"]["channel_median"], 10_000)
            self.assertEqual(out1[0]["extra"]["channel_count"], 5)

            # Subtest 2: Feed HTTP 503. One Short gets exact video page data, one gets timestamp=None,
            # and five are below 2x median (neither feed nor video page) -> only the one valid Short is used.
            pl2 = {
                "channel": "Dad Fit",
                "channel_id": "UCytneither02",
                "channel_follower_count": 10_000,
                "entries": [
                    {"id": "v503Ok00001", "title": "Good video page", "duration": 20},
                    {"id": "v503NoTs001", "title": "No timestamp page", "duration": 20},
                    {"id": "v503Lo00001", "title": "Low 1", "duration": 20},
                    {"id": "v503Lo00002", "title": "Low 2", "duration": 20},
                    {"id": "v503Lo00003", "title": "Low 3", "duration": 20},
                    {"id": "v503Lo00004", "title": "Low 4", "duration": 20},
                    {"id": "v503Lo00005", "title": "Low 5", "duration": 20},
                ],
            }
            html2 = _shorts_page_html([
                ("v503Ok00001", "Good video page, 20K views - play Short"),
                ("v503NoTs001", "No timestamp page, 10K views - play Short"),
                ("v503Lo00001", "Low 1, 5,999 views - play Short"),
                ("v503Lo00002", "Low 2, 3K views - play Short"),
                ("v503Lo00003", "Low 3, 3K views - play Short"),
                ("v503Lo00004", "Low 4, 2K views - play Short"),
                ("v503Lo00005", "Low 5, 1K views - play Short"),
            ]).encode("utf8")

            def fake_ytdlp2(args, timeout=120):
                if "--flat-playlist" in args:
                    return pl2
                vid = _extract_video_id_from_args(args)
                if vid == "v503Ok00001":
                    return {
                        "id": vid, "timestamp": ts, "view_count": 21_345,
                        "like_count": 890, "comment_count": 44, "description": "exact page",
                    }
                return {
                    "id": vid, "timestamp": None, "view_count": 10_200,
                    "like_count": 300, "comment_count": 12, "description": "missing time",
                }

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(video, "_cfg", return_value=cfg))
                if hasattr(video, "active_config"):
                    stack.enter_context(mock.patch.object(video, "active_config", return_value=cfg))
                stack.enter_context(mock.patch.object(video, "ytdlp_json", side_effect=fake_ytdlp2))
                stack.enter_context(mock.patch.object(
                    video, "http",
                    side_effect=lambda url, *a, **kw: (503, b"unavailable") if "feeds/videos.xml" in url else (200, html2),
                ))
                out2, _ = video.youtube(db)

            self.assertEqual([it["id"] for it in out2], ["yt:v503Ok00001"])
            self.assertEqual(out2[0]["published_at"], ts)
            self.assertEqual(out2[0]["metrics"]["views"], 21_345)
            self.assertEqual(out2[0]["metrics"]["likes"], 890)
            self.assertEqual(out2[0]["metrics"]["comments"], 44)

            # Subtest 3: Feed HTTP 503 AND every video page fails -> zero videos used by youtube().
            def fake_ytdlp3(args, timeout=120):
                if "--flat-playlist" in args:
                    return pl2
                raise RuntimeError("yt-dlp video page failed")

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(video, "_cfg", return_value=cfg))
                if hasattr(video, "active_config"):
                    stack.enter_context(mock.patch.object(video, "active_config", return_value=cfg))
                stack.enter_context(mock.patch.object(video, "ytdlp_json", side_effect=fake_ytdlp3))
                stack.enter_context(mock.patch.object(
                    video, "http",
                    side_effect=lambda url, *a, **kw: (503, b"unavailable") if "feeds/videos.xml" in url else (200, html2),
                ))
                try:
                    out3, _ = video.youtube(db)
                except RuntimeError:
                    pass
                else:
                    self.assertEqual(out3, [])
        finally:
            db.close()

    def test_ruling_24_feed_zero_likes_stored_as_none_and_nonzero_kept(self):
        channel_url = "https://www.youtube.com/@dadfitr24"
        cid = "UCtestchanr24"
        ts = int(datetime.datetime(2026, 12, 12, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())

        playlist = {
            "channel": "Dad Fit R24",
            "channel_id": cid,
            "channel_follower_count": 18_000,
            "entries": [
                {"id": "vR24Zero001", "title": "Zero feed likes", "duration": 20},
                {"id": "vR24Five001", "title": "Five feed likes", "duration": 22},
                {"id": "vR24Miss001", "title": "Missing starRating", "duration": 18},
                {"id": "vR24Base001", "title": "Baseline 1", "duration": 19},
                {"id": "vR24Base002", "title": "Baseline 2", "duration": 21},
            ],
        }
        page_html = _shorts_page_html([
            ("vR24Zero001", "Zero feed likes, 40K views - play Short"),
            ("vR24Five001", "Five feed likes, 25K views - play Short"),
            ("vR24Miss001", "Missing starRating, 15K views - play Short"),
            ("vR24Base001", "Baseline 1, 5K views - play Short"),
            ("vR24Base002", "Baseline 2, 4K views - play Short"),
        ]).encode("utf8")
        feed_bytes = _feed_xml([
            {
                "id": "vR24Zero001",
                "published": "2026-12-12T12:00:00+00:00",
                "views": 41_200,
                "likes": 0,
                "description": "Feed reports 0 likes",
            },
            {
                "id": "vR24Five001",
                "published": "2026-12-12T12:00:00+00:00",
                "views": 25_600,
                "likes": 5,
                "description": "Feed reports 5 likes",
            },
            {
                "id": "vR24Miss001",
                "published": "2026-12-12T12:00:00+00:00",
                "views": 15_300,
                "likes": None,
                "description": "Feed omits starRating",
            },
        ])

        def fake_http(url, *args, **kwargs):
            if "feeds/videos.xml" in url:
                return 200, feed_bytes
            if "/shorts" in url:
                return 200, page_html
            raise AssertionError(f"unexpected http url: {url}")

        # 1. Direct _channel_videos check: count="0" -> None, count="5" -> 5
        with (
            mock.patch.object(video, "ytdlp_json", side_effect=lambda args, timeout=120: playlist),
            mock.patch.object(video, "http", side_effect=fake_http),
        ):
            ch = video._channel_videos(channel_url)

        self.assertIsNone(ch["feed"]["vR24Zero001"]["likes"])
        self.assertEqual(ch["feed"]["vR24Five001"]["likes"], 5)
        self.assertIsNone(ch["feed"]["vR24Miss001"]["likes"])

        # 2. End-to-end video.youtube(db) and snapshot storage: 0 is stored as None, 5 as 5
        cfg = {
            "apps": {
                "fit": {
                    "youtube_channels": ["dadfitr24"],
                    "youtube_hashtags": [],
                    "youtube_queries": [],
                }
            }
        }
        db = _fresh_db(self._tmp, "yt_ruling24.sqlite")
        try:
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(video, "_cfg", return_value=cfg))
                if hasattr(video, "active_config"):
                    stack.enter_context(mock.patch.object(video, "active_config", return_value=cfg))
                stack.enter_context(mock.patch.object(video, "ytdlp_json", side_effect=lambda args, timeout=120: playlist))
                stack.enter_context(mock.patch.object(video, "http", side_effect=fake_http))
                out, _ = video.youtube(db)

            by_id = {it["id"]: it for it in out}
            self.assertEqual(set(by_id.keys()), {"yt:vR24Zero001", "yt:vR24Five001", "yt:vR24Miss001"})
            self.assertIsNone(by_id["yt:vR24Zero001"]["metrics"]["likes"])
            self.assertEqual(by_id["yt:vR24Five001"]["metrics"]["likes"], 5)
            self.assertIsNone(by_id["yt:vR24Miss001"]["metrics"]["likes"])

            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (ts,))
            for it in out:
                D.upsert_item(db, 1, it)
            db.commit()

            snap_zero = D.latest_snapshot(db, "yt:vR24Zero001", 1)
            snap_five = D.latest_snapshot(db, "yt:vR24Five001", 1)
            self.assertIsNone(snap_zero["likes"])
            self.assertEqual(snap_five["likes"], 5)
        finally:
            db.close()

    def test_ruling_23_youtube_wide_skips_read_channels_and_reads_more(self):
        cfg = {
            "apps": {
                "fit": {
                    "youtube_channels": ["seed_chan"],
                    "youtube_hashtags": ["dadfit"],
                    "youtube_queries": ["dad workout"],
                }
            }
        }
        ts = int(datetime.datetime(2026, 12, 12, 10, 0, 0, tzinfo=datetime.timezone.utc).timestamp())

        # Build 1 seed channel, 60 hashtag channels, and 40 search channels
        channels_by_url = {}
        channels_by_cid = {}
        oembed_map = {}

        def _register_channel(url, cid, name, prefix):
            vids = [f"{prefix}Vid{j:04d}" for j in range(1, 6)]
            playlist = {
                "channel": name,
                "channel_id": cid,
                "channel_follower_count": 20_000,
                "entries": [
                    {"id": v, "title": f"{name} Short {j}", "duration": 22, "view_count": 5_000 * j}
                    for j, v in enumerate(vids, start=1)
                ],
            }
            page_html = _shorts_page_html([
                (v, f"{name} Short {j}, {5 * j}K views - play Short")
                for j, v in enumerate(vids, start=1)
            ]).encode("utf8")
            feed_bytes = _feed_xml([
                {
                    "id": vids[-1],
                    "published": "2026-12-12T10:00:00+00:00",
                    "views": 26_000,
                    "likes": 600,
                    "description": f"Busy dad workout from {name}",
                }
            ])
            spec = {"url": url, "cid": cid, "playlist": playlist, "page_html": page_html, "feed_bytes": feed_bytes}
            channels_by_url[url] = spec
            channels_by_cid[cid] = spec

        _register_channel("https://www.youtube.com/@seed_chan", "UCseed000001", "Seed Chan", "sd01")

        ht_entries = []
        ht_page_pairs = []
        for i in range(1, 61):
            vid = f"htVid{i:06d}"
            url = f"https://www.youtube.com/@ht_chan_{i:02d}"
            cid = f"UChtchan{i:04d}"
            views = 120_000 - i * 1_000
            _register_channel(url, cid, f"HT Chan {i:02d}", f"ht{i:02d}")
            oembed_map[vid] = url
            ht_entries.append({"id": vid, "title": f"Hashtag Short {i}", "view_count": views})
            ht_page_pairs.append((vid, f"Hashtag Short {i}, {views:,} views - play Short"))
        ht_page_html = _shorts_page_html(ht_page_pairs).encode("utf8")

        sr_page_pairs = []
        for i in range(1, 41):
            cid = f"UCsrch{i:06d}"
            url = f"https://www.youtube.com/channel/{cid}"
            views = 95_000 - i * 1_000
            _register_channel(url, cid, f"Search Chan {i:02d}", f"sr{i:02d}")
            vid = f"srVid{i:06d}"
            oembed_map[vid] = url
            sr_page_pairs.append((vid, f"Search Short {i}, {views:,} views, {i % 14} days ago - play Short"))
        # Too old for the window (RC7). It has the most views, and its channel must not be read.
        _register_channel("https://www.youtube.com/channel/UCstale00001", "UCstale00001", "Stale Chan", "st01")
        oembed_map["srStale0001"] = "https://www.youtube.com/channel/UCstale00001"
        sr_page_pairs.insert(0, ("srStale0001", "Old hit, 9,000,000 views, 15 days ago - play Short"))
        sr_page_html = _shorts_page_html(sr_page_pairs).encode("utf8")

        def _playlist_end(args, default=60):
            for idx, a in enumerate(args):
                if a == "--playlist-end" and idx + 1 < len(args):
                    return int(args[idx + 1])
                if isinstance(a, str) and a.startswith("--playlist-end="):
                    return int(a.split("=", 1)[1])
            return default

        lock = threading.Lock()
        phase = ["normal"]
        read_normal = []
        read_wide = []
        ht_limits = {"normal": [], "wide": []}
        search_filters = []

        def fake_ytdlp(args, timeout=120):
            url = next((a for a in args if isinstance(a, str) and a.startswith("http")), "")
            end_n = _playlist_end(args)
            if "/hashtag/" in url:
                with lock:
                    ht_limits[phase[0]].append(end_n)
                return {"entries": ht_entries[:end_n]}
            base = url.rstrip("/")
            if base.endswith("/shorts"):
                base = base[:-len("/shorts")].rstrip("/")
            spec = channels_by_url[base]
            with lock:
                if phase[0] == "normal":
                    read_normal.append(base)
                else:
                    read_wide.append(base)
            return spec["playlist"]

        def fake_http(url, *args, **kwargs):
            if "oembed" in url:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                target = qs.get("url", [""])[0]
                vid = _extract_video_id_from_args([target])
                author_url = oembed_map.get(vid, "")
                return 200, json.dumps({"author_url": author_url}).encode("utf8")
            if "feeds/videos.xml" in url:
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                cid = qs.get("channel_id", [""])[0]
                return 200, channels_by_cid[cid]["feed_bytes"]
            if "/hashtag/" in url:
                return 200, ht_page_html
            if "/results?" in url:
                with lock:
                    search_filters.append(urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("sp"))
                return 200, sr_page_html
            base = url.rstrip("/")
            if base.endswith("/shorts"):
                base = base[:-len("/shorts")].rstrip("/")
            if base in channels_by_url:
                return 200, channels_by_url[base]["page_html"]
            raise AssertionError(f"unexpected http url: {url}")

        db = _fresh_db(self._tmp, "yt_ruling23_wide.sqlite")
        try:
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (ts,))
            db.commit()
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(video, "_cfg", return_value=cfg))
                if hasattr(video, "active_config"):
                    stack.enter_context(mock.patch.object(video, "active_config", return_value=cfg))
                stack.enter_context(mock.patch.object(video, "ytdlp_json", side_effect=fake_ytdlp))
                stack.enter_context(mock.patch.object(video, "http", side_effect=fake_http))

                out_normal, fails_normal = video.youtube(db)
                for it in out_normal:
                    D.upsert_item(db, 1, it)
                db.commit()

                phase[0] = "wide"
                out_wide, fails_wide = video.youtube(db, wide=True)

            self.assertEqual(fails_normal, [])
            self.assertEqual(fails_wide, [])
            self.assertTrue(out_normal)
            self.assertTrue(out_wide)

            # Normal round keeps the old behaviour (30 hashtag entries, 1 seed + 8 hashtag + 6 search = 15 channels)
            self.assertEqual(ht_limits["normal"], [30])
            self.assertEqual(len(read_normal), len(set(read_normal)))
            ht_normal = [u for u in read_normal if "/@ht_chan_" in u]
            sr_normal = [u for u in read_normal if "/channel/UCsrch" in u]
            self.assertIn("https://www.youtube.com/@seed_chan", read_normal)
            self.assertEqual(len(ht_normal), 8)
            self.assertEqual(len(sr_normal), 6)
            self.assertEqual(len(read_normal), 15)
            # The most viewed recent ones first, all from pages with the "type: Shorts" filter
            self.assertEqual(set(sr_normal), {f"https://www.youtube.com/channel/UCsrch{i:06d}" for i in range(1, 7)})
            self.assertTrue(search_filters)
            self.assertEqual({tuple(x or ()) for x in search_filters}, {("EgIQCQ==",)})
            self.assertNotIn("https://www.youtube.com/channel/UCstale00001", read_normal + read_wide)

            # Wide round uses 60 entries per hashtag page, skips every channel already read, and reads more channels
            self.assertEqual(ht_limits["wide"], [60])
            self.assertEqual(len(read_wide), len(set(read_wide)))
            self.assertEqual(set(read_normal) & set(read_wide), set())
            self.assertNotIn("https://www.youtube.com/@seed_chan", read_wide)
            self.assertGreater(len(read_wide), len(read_normal))

            ht_wide = [u for u in read_wide if "/@ht_chan_" in u]
            sr_wide = [u for u in read_wide if "/channel/UCsrch" in u]
            self.assertGreater(len(ht_wide), len(ht_normal))
            self.assertLessEqual(len(ht_wide), 24)
            self.assertGreater(len(sr_wide), len(sr_normal))
            self.assertLessEqual(len(sr_wide), 20)

            self.assertEqual({it["id"] for it in out_normal} & {it["id"] for it in out_wide}, set())
        finally:
            db.close()


class ShellOutputTests(unittest.TestCase):
    @staticmethod
    def _running(marker):
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True).stdout
        return [line for line in out.splitlines() if marker in line]

    def test_a_pipeline_over_its_time_ends_with_all_its_children(self):
        start = time.monotonic()
        self.assertEqual(describe._shell_output("sleep 30 | cat", 1), b"")
        self.assertLess(time.monotonic() - start, 6)

        # The same with a name in both commands, so that both can be found in the list of processes
        empty = os.path.join(tempfile.mkdtemp(prefix="shell_out_"), f"m{os.getpid()}x{time.time_ns()}")
        self.addCleanup(shutil.rmtree, os.path.dirname(empty), True)
        open(empty, "wb").close()
        seen = []
        watcher = threading.Timer(0.5, lambda: seen.extend(self._running(empty)))
        watcher.start()
        start = time.monotonic()
        self.assertEqual(describe._shell_output(f"tail -f '{empty}' | cat - '{empty}'", 1), b"")
        self.assertLess(time.monotonic() - start, 6)
        watcher.join()
        self.assertGreaterEqual(len(seen), 2, "the check itself must see both commands while they run")
        deadline = time.monotonic() + 2
        while self._running(empty) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self._running(empty), [])

    def test_a_pipeline_that_ends_in_time_gives_its_output(self):
        self.assertEqual(describe._shell_output("printf abc | cat", 5), b"abc")


class ApifyProviderTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="apify_r19_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _ledger_path(self, name):
        type(self)._seq += 1
        return os.path.join(self._tmp, f"{name}_{type(self)._seq}.jsonl")

    def test_cost_ceiling_instagram_and_tiktok(self):
        token = "apify_tok_cost_check_9911"
        prov = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": token})
        self.assertIsInstance(prov, SearchProvider)
        self.assertEqual(prov.name, "apify")
        self.assertNotIn(token, repr(prov))
        self.assertNotIn(token, str(prov))

        for limit in (1, 5, 10, 15, 25):
            self.assertEqual(prov.max_cost_micros("instagram", limit), limit * 2_600)
            self.assertEqual(prov.max_cost_micros("tiktok", limit), limit * 5_000)

    def test_instagram_request_mapping_hidden_likes_skip_and_cut(self):
        token = "apify_ig_secret_tok_7711"
        prov = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": token})
        expected_ts = calendar.timegm((2026, 12, 1, 10, 30, 0, 0, 0, 0))

        # 1. Full field mapping + hidden likes (-1 -> None, None -> None, 0 -> 0) + skipping items with no id or url
        payload = [
            {
                "shortCode": "CxAb123",
                "url": "https://www.instagram.com/reel/CxAb123/",
                "caption": "Quick 10 min routine for busy dads",
                "timestamp": "2026-12-01T10:30:00.000Z",
                "ownerUsername": "coach_ana",
                "videoDuration": 24.5,
                "videoPlayCount": 42_000,
                "likesCount": 1_350,
                "commentsCount": 33,
                "sharesCount": 19,
            },
            {
                "shortCode": "CxHid01",
                "url": "https://www.instagram.com/reel/CxHid01/",
                "caption": "Hidden likes reel",
                "timestamp": "2026-12-01T10:30:00.000Z",
                "ownerUsername": "coach_ben",
                "videoDuration": 18.0,
                "videoPlayCount": 30_000,
                "likesCount": -1,
                "commentsCount": 12,
                "sharesCount": 5,
            },
            {
                "shortCode": "CxZero0",
                "url": "https://www.instagram.com/reel/CxZero0/",
                "caption": "Zero likes reel",
                "timestamp": "2026-12-01T10:30:00.000Z",
                "ownerUsername": "coach_cal",
                "videoDuration": 15.0,
                "videoPlayCount": 1_500,
                "likesCount": 0,
                "commentsCount": 0,
                "sharesCount": 0,
            },
            # Missing shortCode -> skipped
            {
                "url": "https://www.instagram.com/reel/NoCode/",
                "caption": "Missing id",
                "videoPlayCount": 9_000,
            },
            # Missing url -> skipped
            {
                "shortCode": "CxNoUrl",
                "url": "",
                "caption": "Missing url",
                "videoPlayCount": 9_000,
            },
        ]
        captured = []

        def fake_open(req, *args, **kwargs):
            captured.append(req)
            return _FakeHTTPResp(payload)

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)):
            items, charge = prov.search("instagram", "dadfitness", 5)

        self.assertEqual(charge, 5 * 2_600)
        self.assertEqual(len(captured), 1)
        req = captured[0]
        full_url = req.full_url
        parsed = urllib.parse.urlparse(full_url)
        qs = urllib.parse.parse_qs(parsed.query)
        headers = {k.lower(): v for k, v in req.header_items()}
        body_text = (req.data or b"").decode("utf8", "replace")
        body_json = json.loads(body_text)

        self.assertIn("apify~instagram-hashtag-scraper", full_url)
        self.assertIn("run-sync-get-dataset-items", full_url)
        self.assertIn("maxTotalChargeUsd", qs)
        self.assertAlmostEqual(float(qs["maxTotalChargeUsd"][0]), 5 * 2_600 / 1_000_000, places=6)
        self.assertIn("maxItems", qs)
        self.assertEqual(int(qs["maxItems"][0]), 5)
        self.assertIn(token, headers.get("authorization", ""))
        for k, v in headers.items():
            if k != "authorization":
                self.assertNotIn(token, v)
        self.assertNotIn(token, full_url)
        self.assertNotIn(token, body_text)
        self.assertIn("dadfitness", json.dumps(body_json))

        self.assertEqual([it["id"] for it in items], ["ig:CxAb123", "ig:CxHid01", "ig:CxZero0"])
        it0 = items[0]
        self.assertEqual(it0["kind"], "video")
        self.assertEqual(it0["platform"], "instagram")
        self.assertEqual(it0["url"], "https://www.instagram.com/reel/CxAb123/")
        self.assertEqual(it0["text"], "Quick 10 min routine for busy dads")
        self.assertEqual(it0["title"], "Quick 10 min routine for busy dads")
        self.assertEqual(it0["author"], "coach_ana")
        self.assertEqual(it0["published_at"], expected_ts)
        self.assertEqual(it0["duration"], 24.5)
        self.assertEqual(it0["metrics"]["views"], 42_000)
        self.assertEqual(it0["metrics"]["likes"], 1_350)
        self.assertEqual(it0["metrics"]["comments"], 33)
        self.assertEqual(it0["metrics"]["shares"], 19)

        # Hidden likes (-1) mapped to None; explicit 0 preserved as 0
        self.assertIsNone(items[1]["metrics"]["likes"])
        self.assertEqual(items[2]["metrics"]["likes"], 0)

        # 2. Cut to limit when actor returns more than limit items
        many_ig = [
            {
                "shortCode": f"CxCut{i:02d}",
                "url": f"https://www.instagram.com/reel/CxCut{i:02d}/",
                "caption": f"Reel {i}",
                "timestamp": "2026-12-01T10:30:00.000Z",
                "ownerUsername": f"u{i}",
                "videoDuration": 20.0,
                "videoPlayCount": 10_000 + i,
                "likesCount": 100 + i,
                "commentsCount": 5,
                "sharesCount": 2,
            }
            for i in range(7)
        ]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(lambda req, *a, **kw: _FakeHTTPResp(many_ig))):
            cut_items, cut_charge = prov.search("instagram", "dadfitness", 3)

        self.assertEqual(cut_charge, 3 * 2_600)
        self.assertEqual([it["id"] for it in cut_items], ["ig:CxCut00", "ig:CxCut01", "ig:CxCut02"])

    def test_tiktok_request_mapping_skip_and_cut(self):
        token = "apify_tt_secret_tok_8822"
        prov = get_provider({"SEARCH_PROVIDER": "apify", "SEARCH_API_KEY": token})
        self.assertNotIn(token, repr(prov))
        self.assertNotIn(token, str(prov))
        expected_ts = calendar.timegm((2026, 12, 5, 15, 45, 30, 0, 0, 0))

        payload = [
            {
                "id": "712345678901",
                "webVideoUrl": "https://www.tiktok.com/@fitdad/video/712345678901",
                "text": "5 min dad core routine",
                "createTimeISO": "2026-12-05T15:45:30.000Z",
                "authorMeta": {"name": "fitdad"},
                "videoMeta": {"duration": 19},
                "playCount": 150_000,
                "diggCount": 8_500,
                "commentCount": 120,
                "shareCount": 90,
                "collectCount": 400,
            },
            # Missing id -> skipped
            {
                "webVideoUrl": "https://www.tiktok.com/@fitdad/video/999",
                "text": "no id",
                "playCount": 5_000,
            },
            # Missing webVideoUrl -> skipped
            {
                "id": "712345678902",
                "webVideoUrl": "",
                "text": "no url",
                "playCount": 5_000,
            },
        ]
        captured = []

        def fake_open(req, *args, **kwargs):
            captured.append(req)
            return _FakeHTTPResp(payload)

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)):
            items, charge = prov.search("tiktok", "dadcore", 4)

        self.assertEqual(charge, 4 * 5_000)
        self.assertEqual(len(captured), 1)
        req = captured[0]
        full_url = req.full_url
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(full_url).query)
        headers = {k.lower(): v for k, v in req.header_items()}
        body_text = (req.data or b"").decode("utf8", "replace")
        body_json = json.loads(body_text)

        self.assertIn("clockworks~tiktok-scraper", full_url)
        self.assertIn("run-sync-get-dataset-items", full_url)
        self.assertIn("maxTotalChargeUsd", qs)
        self.assertAlmostEqual(float(qs["maxTotalChargeUsd"][0]), 4 * 5_000 / 1_000_000, places=6)
        self.assertIn("maxItems", qs)
        self.assertEqual(int(qs["maxItems"][0]), 4)
        self.assertIn(token, headers.get("authorization", ""))
        for k, v in headers.items():
            if k != "authorization":
                self.assertNotIn(token, v)
        self.assertNotIn(token, full_url)
        self.assertNotIn(token, body_text)
        self.assertIn("dadcore", json.dumps(body_json))

        self.assertEqual([it["id"] for it in items], ["tt:712345678901"])
        it = items[0]
        self.assertEqual(it["kind"], "video")
        self.assertEqual(it["platform"], "tiktok")
        self.assertEqual(it["url"], "https://www.tiktok.com/@fitdad/video/712345678901")
        self.assertEqual(it["text"], "5 min dad core routine")
        self.assertEqual(it["title"], "5 min dad core routine")
        self.assertEqual(it["author"], "fitdad")
        self.assertEqual(it["published_at"], expected_ts)
        self.assertEqual(it["duration"], 19)
        self.assertEqual(it["metrics"]["views"], 150_000)
        self.assertEqual(it["metrics"]["likes"], 8_500)
        self.assertEqual(it["metrics"]["comments"], 120)
        self.assertEqual(it["metrics"]["shares"], 90)
        self.assertEqual(it["metrics"]["saves"], 400)

        # Cut to limit when actor returns more than limit valid items
        many_tt = [
            {
                "id": f"700000000{i}",
                "webVideoUrl": f"https://www.tiktok.com/@u{i}/video/700000000{i}",
                "text": f"Tip {i}",
                "createTimeISO": "2026-12-05T15:45:30.000Z",
                "authorMeta": {"name": f"u{i}"},
                "videoMeta": {"duration": 15},
                "playCount": 10_000 + i,
                "diggCount": 500,
                "commentCount": 10,
                "shareCount": 5,
                "collectCount": 20,
            }
            for i in range(6)
        ]
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(lambda req, *a, **kw: _FakeHTTPResp(many_tt))):
            cut_items, cut_charge = prov.search("tiktok", "dadcore", 2)

        self.assertEqual(cut_charge, 2 * 5_000)
        self.assertEqual([it["id"] for it in cut_items], ["tt:7000000000", "tt:7000000001"])

    def test_each_not_charged_status_and_token_secrecy(self):
        token = "apify_nc_secret_tok_3344"
        prov = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": token})
        db = _fresh_db(self._tmp, "apify_nc.sqlite")
        try:
            for code in (400, 401, 402, 403, 404, 429):
                lpath = self._ledger_path(f"apify_nc_{code}")
                ledger = spend.Ledger(lpath, total_cap_micros=500_000)

                def raise_http(req, *args, _code=code, **kwargs):
                    self.assertNotIn(token, req.full_url)
                    raise _http_error(req.full_url, _code, f"status {_code}")

                with (
                    mock.patch("urllib.request.urlopen", side_effect=answer_limits(raise_http)),
                    mock.patch("time.sleep", return_value=None),
                ):
                    with self.assertRaises(spend.NotCharged, msg=f"HTTP {code} must raise NotCharged") as cm:
                        social.search_one(db, prov, ledger, "instagram", f"nc{code}", 5, ["fit"], 3600)

                self.assertNotIsInstance(cm.exception, apify.AccountLimit, "the paid request must have been sent")
                self.assertNotIn(token, str(cm.exception))
                self.assertEqual(ledger.committed(), 0)
                self.assertEqual(ledger.spent(), 0)
                with open(lpath, encoding="utf8") as f:
                    self.assertNotIn(token, f.read())
        finally:
            db.close()

    def test_http_500_and_timeout_leave_money_reserved_in_ledger(self):
        token = "apify_res_secret_tok_5566"
        prov = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": token})
        db = _fresh_db(self._tmp, "apify_500_timeout.sqlite")
        try:
            # HTTP 500 leaves reservation open
            lpath_500 = self._ledger_path("apify_500")
            ledger_500 = spend.Ledger(lpath_500, total_cap_micros=500_000)

            def raise_500(req, *args, **kwargs):
                self.assertNotIn(token, req.full_url)
                raise _http_error(req.full_url, 500, "internal server error")

            with (
                mock.patch("urllib.request.urlopen", side_effect=answer_limits(raise_500)),
                mock.patch("time.sleep", return_value=None),
            ):
                with self.assertRaises(Exception) as cm_500:
                    social.search_one(db, prov, ledger_500, "instagram", "err500", 5, ["fit"], 3600)

            self.assertNotIsInstance(cm_500.exception, spend.NotCharged)
            self.assertNotIn(token, str(cm_500.exception))
            self.assertEqual(ledger_500.committed(), 5 * 2_600)
            self.assertEqual(ledger_500.spent(), 0)
            with open(lpath_500, encoding="utf8") as f:
                self.assertNotIn(token, f.read())

            # Timeout leaves reservation open
            lpath_to = self._ledger_path("apify_timeout")
            ledger_to = spend.Ledger(lpath_to, total_cap_micros=500_000)

            def raise_timeout(req, *args, **kwargs):
                self.assertNotIn(token, req.full_url)
                raise TimeoutError("timed out")

            with (
                mock.patch("urllib.request.urlopen", side_effect=answer_limits(raise_timeout)),
                mock.patch("time.sleep", return_value=None),
            ):
                with self.assertRaises(Exception) as cm_to:
                    social.search_one(db, prov, ledger_to, "tiktok", "errto", 4, ["fit"], 3600)

            self.assertNotIsInstance(cm_to.exception, spend.NotCharged)
            self.assertNotIn(token, str(cm_to.exception))
            self.assertEqual(ledger_to.committed(), 4 * 5_000)
            self.assertEqual(ledger_to.spent(), 0)
            with open(lpath_to, encoding="utf8") as f:
                self.assertNotIn(token, f.read())
        finally:
            db.close()

    def test_apify_400_charge_below_minimum_reserves_fifty_cents_first(self):
        """S8: 0.50 is sent only after 0.50 was reserved. The first reservation is given back in full."""
        token = "apify_retry_secret_tok_1122"
        prov = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": token})
        row = {
            "shortCode": "CxRetry01",
            "url": "https://www.instagram.com/reel/CxRetry01/",
            "caption": "Retry works",
            "timestamp": "2026-12-01T10:30:00.000Z",
            "ownerUsername": "coach",
            "videoDuration": 15.0,
            "videoPlayCount": 20_000,
            "likesCount": 500,
            "commentsCount": 10,
            "sharesCount": 5,
        }
        db = _fresh_db(self._tmp, "apify_floor.sqlite")
        self.addCleanup(db.close)

        def search(tag, cap, second):
            """(result or error, [(charge limit in micro-USD, committed at that time)], ledger)"""
            ledger, calls = spend.Ledger(self._ledger_path(f"floor_{tag}"), total_cap_micros=cap), []

            def paid(req, *args, **kwargs):
                usd = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)["maxTotalChargeUsd"]
                calls.append(([round(float(x) * 1_000_000) for x in usd], ledger.committed()))
                if len(calls) == 1:
                    raise _http_error(req.full_url, 400, "max-total-charge-usd-below-minimum: Minimum allowed value is 0.50")
                if second != 200:
                    raise _http_error(req.full_url, second, f"second answer for {token}")
                return _FakeHTTPResp([row])

            with (
                mock.patch("urllib.request.urlopen", side_effect=answer_limits(paid)),
                mock.patch("time.sleep", return_value=None),
            ):
                try:
                    out = social.search_one(db, prov, ledger, "instagram", tag, 15, ["fit"], 3600)
                except Exception as ex:
                    self.assertNotIn(token, str(ex))
                    out = ex
            return out, calls, ledger

        first, floor = ([15 * 2_600], 15 * 2_600), ([500_000], 500_000)

        # The cap has room for exactly 0.50
        (items, cached, charge), calls, ledger = search("fits", 500_000, 200)
        self.assertEqual(calls, [first, floor])
        self.assertEqual([it["id"] for it in items], ["ig:CxRetry01"])
        self.assertFalse(cached)
        self.assertEqual(charge, 15 * 2_600)
        self.assertEqual((ledger.committed(), ledger.spent()), (15 * 2_600, 15 * 2_600))

        # One micro less: nothing more is sent and nothing stays reserved
        ex, calls, ledger = search("toosmall", 499_999, 200)
        self.assertIsInstance(ex, spend.SpendLimit)
        self.assertEqual(calls, [first])
        self.assertEqual((ledger.committed(), ledger.spent()), (0, 0))

        # The second request is refused without a charge, or ends with an unknown bill
        for status, committed in ((400, 0), (401, 0), (500, 500_000)):
            with self.subTest(second=status):
                ex, calls, ledger = search(f"second{status}", 1_000_000, status)
                self.assertEqual(calls, [first, floor])
                self.assertIsInstance(ex, RuntimeError)
                self.assertEqual(isinstance(ex, spend.NotCharged), status != 500)
                self.assertEqual((ledger.committed(), ledger.spent()), (committed, 0))


class PublikProviderTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="publik_r19_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _ledger_path(self, name):
        type(self)._seq += 1
        return os.path.join(self._tmp, f"{name}_{type(self)._seq}.jsonl")

    def _make_provider(self, key):
        with mock.patch.object(account, "publik_key", return_value=key):
            return get_provider({"SEARCH_PROVIDER": "publik"})

    def test_cost_ceiling_instagram_and_tiktok(self):
        pub_key = "publik_cost_secret_1122"
        prov = self._make_provider(pub_key)
        self.assertIsInstance(prov, SearchProvider)
        self.assertEqual(prov.name, "publik")
        self.assertNotIn(pub_key, repr(prov))
        self.assertNotIn(pub_key, str(prov))

        for limit in (1, 5, 10, 15, 25):
            self.assertEqual(prov.max_cost_micros("instagram", limit), limit * 5_000)
            self.assertEqual(prov.max_cost_micros("tiktok", limit), limit * 10_000)

    def test_request_url_header_body_mapping_and_hidden_likes(self):
        pub_key = "publik_map_secret_3344"
        prov = self._make_provider(pub_key)
        expected_ts = calendar.timegm((2026, 12, 1, 12, 0, 0, 0, 0, 0))

        # 1. Instagram request, mapping, and hidden likes (None)
        ig_resp = {
            "charge_micros": 12_000,
            "results": [
                {
                    "id": "ig100",
                    "url": "https://www.instagram.com/reel/ig100/",
                    "caption": "Morning mobility for busy dads",
                    "author": "ana",
                    "published_at": "2026-12-01T12:00:00Z",
                    "duration_seconds": 28,
                    "thumbnail_url": "https://cdn.example/ig100.jpg",
                    "views": 64_000,
                    "likes": None,
                    "comments": 22,
                    "shares": 14,
                    "saves": 35,
                },
                {
                    "id": "ig101",
                    "url": "https://www.instagram.com/reel/ig101/",
                    "caption": "Second reel",
                    "author": "ben",
                    "published_at": "2026-12-01T12:00:00Z",
                    "duration_seconds": 19,
                    "views": 18_000,
                    "likes": 450,
                    "comments": 9,
                    "shares": 3,
                    "saves": 11,
                },
            ],
        }
        captured = []

        def fake_open_ig(req, *args, **kwargs):
            captured.append(req)
            return _FakeHTTPResp(ig_resp)

        with mock.patch("urllib.request.urlopen", side_effect=fake_open_ig):
            ig_items, ig_charge = prov.search("instagram", "dadfit", 2)

        self.assertEqual(ig_charge, 12_000)
        self.assertEqual(len(captured), 1)
        req = captured[0]
        full_url = req.full_url
        headers = {k.lower(): v for k, v in req.header_items()}
        body_text = (req.data or b"").decode("utf8", "replace")
        body = json.loads(body_text)

        self.assertTrue(full_url.endswith("/social"))
        self.assertTrue(any(pub_key in v for v in headers.values()))
        self.assertNotIn(pub_key, full_url)
        self.assertNotIn(pub_key, body_text)
        self.assertEqual(body["platform"], "instagram")
        self.assertEqual(body["mode"], "hashtag")
        self.assertEqual(body["query"], "dadfit")
        self.assertEqual(body["limit"], 2)

        self.assertEqual([it["id"] for it in ig_items], ["ig:ig100", "ig:ig101"])
        it0 = ig_items[0]
        self.assertEqual(it0["kind"], "video")
        self.assertEqual(it0["platform"], "instagram")
        self.assertEqual(it0["url"], "https://www.instagram.com/reel/ig100/")
        self.assertEqual(it0["text"], "Morning mobility for busy dads")
        self.assertEqual(it0["author"], "ana")
        self.assertEqual(it0["published_at"], expected_ts)
        self.assertEqual(it0["duration"], 28)
        self.assertEqual(it0["metrics"]["views"], 64_000)
        self.assertIsNone(it0["metrics"]["likes"])
        self.assertEqual(it0["metrics"]["comments"], 22)
        self.assertEqual(it0["metrics"]["shares"], 14)
        self.assertEqual(it0["metrics"]["saves"], 35)

        # 2. TikTok request sends recent=True and maps fields cleanly
        tt_resp = {
            "charge_micros": 18_500,
            "results": [
                {
                    "id": "555",
                    "url": "https://www.tiktok.com/@bob/video/555",
                    "caption": "Quick stretch for backs",
                    "author": "bob",
                    "published_at": "2026-12-01T12:00:00Z",
                    "duration_seconds": 30,
                    "thumbnail_url": "https://cdn.example/t.jpg",
                    "views": 88_000,
                    "likes": 3_100,
                    "comments": 45,
                    "shares": 12,
                    "saves": 60,
                }
            ],
        }
        captured.clear()
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, *a, **kw: (captured.append(req), _FakeHTTPResp(tt_resp))[1]):
            tt_items, tt_charge = prov.search("tiktok", "backpain", 3)

        self.assertEqual(tt_charge, 18_500)
        tt_req = captured[0]
        tt_headers = {k.lower(): v for k, v in tt_req.header_items()}
        tt_body_text = (tt_req.data or b"").decode("utf8", "replace")
        tt_body = json.loads(tt_body_text)
        self.assertTrue(tt_req.full_url.endswith("/social"))
        self.assertTrue(any(pub_key in v for v in tt_headers.values()))
        self.assertNotIn(pub_key, tt_req.full_url)
        self.assertNotIn(pub_key, tt_body_text)
        self.assertEqual(tt_body["platform"], "tiktok")
        self.assertEqual(tt_body["mode"], "hashtag")
        self.assertEqual(tt_body["query"], "backpain")
        self.assertEqual(tt_body["limit"], 3)
        self.assertIs(tt_body.get("recent"), True)

        self.assertEqual(len(tt_items), 1)
        self.assertEqual(tt_items[0]["id"], "tt:555")
        self.assertEqual(tt_items[0]["platform"], "tiktok")
        self.assertEqual(tt_items[0]["author"], "bob")
        self.assertEqual(tt_items[0]["published_at"], expected_ts)
        self.assertEqual(tt_items[0]["metrics"]["views"], 88_000)
        self.assertEqual(tt_items[0]["metrics"]["likes"], 3_100)
        self.assertEqual(tt_items[0]["metrics"]["comments"], 45)
        self.assertEqual(tt_items[0]["metrics"]["shares"], 12)
        self.assertEqual(tt_items[0]["metrics"]["saves"], 60)

    def test_each_not_charged_status_and_token_secrecy(self):
        pub_key = "publik_nc_secret_5566"
        prov = self._make_provider(pub_key)
        db = _fresh_db(self._tmp, "publik_nc.sqlite")
        try:
            for code in (401, 402, 403, 503):
                lpath = self._ledger_path(f"publik_nc_{code}")
                ledger = spend.Ledger(lpath, total_cap_micros=500_000)

                def raise_http(req, *args, _code=code, **kwargs):
                    self.assertNotIn(pub_key, req.full_url)
                    raise _http_error(req.full_url, _code, f"publik status {_code}")

                with (
                    mock.patch("urllib.request.urlopen", side_effect=raise_http),
                    mock.patch("time.sleep", return_value=None),
                ):
                    with self.assertRaises(spend.NotCharged, msg=f"HTTP {code} must raise NotCharged") as cm:
                        social.search_one(db, prov, ledger, "instagram", f"pubnc{code}", 5, ["fit"], 3600)

                self.assertNotIn(pub_key, str(cm.exception))
                self.assertEqual(ledger.committed(), 0)
                self.assertEqual(ledger.spent(), 0)
                with open(lpath, encoding="utf8") as f:
                    self.assertNotIn(pub_key, f.read())
        finally:
            db.close()

    def test_http_500_and_timeout_leave_money_reserved_in_ledger(self):
        pub_key = "publik_res_secret_7788"
        prov = self._make_provider(pub_key)
        db = _fresh_db(self._tmp, "publik_500_timeout.sqlite")
        try:
            # HTTP 500 leaves reservation open
            lpath_500 = self._ledger_path("publik_500")
            ledger_500 = spend.Ledger(lpath_500, total_cap_micros=500_000)

            def raise_500(req, *args, **kwargs):
                self.assertNotIn(pub_key, req.full_url)
                raise _http_error(req.full_url, 500, "publik internal error")

            with (
                mock.patch("urllib.request.urlopen", side_effect=raise_500),
                mock.patch("time.sleep", return_value=None),
            ):
                with self.assertRaises(Exception) as cm_500:
                    social.search_one(db, prov, ledger_500, "instagram", "pub500", 5, ["fit"], 3600)

            self.assertNotIsInstance(cm_500.exception, spend.NotCharged)
            self.assertNotIn(pub_key, str(cm_500.exception))
            self.assertEqual(ledger_500.committed(), 5 * 5_000)
            self.assertEqual(ledger_500.spent(), 0)
            with open(lpath_500, encoding="utf8") as f:
                self.assertNotIn(pub_key, f.read())

            # Timeout leaves reservation open
            lpath_to = self._ledger_path("publik_timeout")
            ledger_to = spend.Ledger(lpath_to, total_cap_micros=500_000)

            def raise_timeout(req, *args, **kwargs):
                self.assertNotIn(pub_key, req.full_url)
                raise TimeoutError("timed out")

            with (
                mock.patch("urllib.request.urlopen", side_effect=raise_timeout),
                mock.patch("time.sleep", return_value=None),
            ):
                with self.assertRaises(Exception) as cm_to:
                    social.search_one(db, prov, ledger_to, "tiktok", "pubto", 4, ["fit"], 3600)

            self.assertNotIsInstance(cm_to.exception, spend.NotCharged)
            self.assertNotIn(pub_key, str(cm_to.exception))
            self.assertEqual(ledger_to.committed(), 4 * 10_000)
            self.assertEqual(ledger_to.spent(), 0)
            with open(lpath_to, encoding="utf8") as f:
                self.assertNotIn(pub_key, f.read())
        finally:
            db.close()


class NicheCheckLinkFreshnessTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="ruling20_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _seed_result(self, db, run_id, started_at, checked_times, ok_map=None):
        run_now = started_at + 30
        videos = [
            _vid(
                "tt:1", author="alice", url="https://tiktok.com/@alice/video/1",
                text="Busy dad routine one", views=50_000, likes=1_500, comments=40,
                shares=10, saves=20, outlier=8.0, baseline_n=12, age_days=5.0,
                published_at=run_now - 5 * 86_400, fetched_at=run_now,
            ),
            _vid(
                "tt:2", author="bob", url="https://tiktok.com/@bob/video/2",
                text="Busy dad routine two", views=40_000, likes=1_200, comments=25,
                shares=8, saves=15, outlier=5.0, baseline_n=10, age_days=6.0,
                published_at=run_now - 6 * 86_400, fetched_at=run_now,
            ),
            _vid(
                "ig:3", platform="instagram", author="carol", url="https://instagram.com/reel/r3",
                text="Busy dad routine three", views=120_000, likes=4_000, comments=80,
                shares=30, saves=50, outlier=None, baseline_n=0, age_days=3.0,
                published_at=run_now - 3 * 86_400, fetched_at=run_now,
            ),
        ]
        js = {v["id"]: _j(5, 0.9, "fits busy dad fitness", "strong") for v in videos}
        links_ok = {v["id"]: True for v in videos}
        links_by_url = {v["url"]: True for v in videos}

        db.execute("INSERT INTO runs(id,started_at,status) VALUES(?,?,'running')", (run_id, started_at))
        db.execute("INSERT INTO source_status VALUES(?,'tiktok',1,2,NULL)", (run_id,))
        db.execute("INSERT INTO source_status VALUES(?,'instagram',1,1,NULL)", (run_id,))
        for v in videos:
            D.upsert_item(db, run_id, {
                "id": v["id"], "kind": "video", "platform": v["platform"], "url": v["url"],
                "title": v["title"], "text": v["text"], "author": v["author"],
                "published_at": v["published_at"], "duration": 20.0, "extra": {}, "niches": ["dads"],
                "metrics": {k: v[k] for k in ("views", "likes", "comments", "shares", "saves")},
            })
            db.execute("UPDATE snapshots SET fetched_at=? WHERE item_id=? AND run_id=?", (run_now, v["id"], run_id))
            parts = {
                "outlier": v["outlier"],
                "outlier_basis": "author" if v["outlier"] is not None else None,
                "baseline_n": v["baseline_n"],
                "age_days": v["age_days"],
                "pace": 1_000.0,
                "engagement": 0.04,
            }
            db.execute("INSERT OR REPLACE INTO scores VALUES(?,?,?,?)", (run_id, v["id"], v["perf"], json.dumps(parts)))
            db.execute(
                "INSERT OR REPLACE INTO descriptions VALUES(?,?,?,?,?)",
                (v["id"], json.dumps({
                    "hook_quote": v["title"], "hook_source": "caption", "hook_type": "statement",
                    "structure": ["hook"], "format_label": "demo", "format_visual": "home",
                    "what_happens": "workout demo",
                }), "m", 2, run_now),
            )
            checked_at = checked_times[v["url"]]
            ok = 1 if (ok_map is None or ok_map.get(v["url"], True)) else 0
            db.execute(
                "INSERT OR REPLACE INTO link_checks(url, ok, status, checked_at) VALUES(?,?,?,?)",
                (v["url"], ok, 200 if ok else 404, checked_at),
            )
        db.commit()

        rec = decide.recommend(videos, js, links_ok, k=3, min_refs=3, min_authors=2)
        spend_info = {
            "paid_search_micros_this_run": 0,
            "paid_search_micros_total": 0,
            "cap_micros": 25_000_000,
            "llm_calls": 3,
        }
        decisions = [{"action": "stop", "platform": None, "tag": None, "why": "enough"}]
        result = niche.build_result(
            db, run_id, "busy dad fitness", rec, js, links_by_url, spend_info, decisions, run_now
        )
        return videos, result

    def test_fresh_link_checks_pass_including_exact_started_at_boundary(self):
        t_start = 1_760_000_000
        db = _fresh_db(self._tmp, "r20_fresh.sqlite")
        try:
            checked = {
                "https://tiktok.com/@alice/video/1": t_start,
                "https://tiktok.com/@bob/video/2": t_start + 15,
                "https://instagram.com/reel/r3": t_start + 30,
            }
            _, result = self._seed_result(db, 1, t_start, checked)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(len(result["references"]), 3)
            for ref in result["references"]:
                self.assertEqual(ref["link_checked_at"], checked[ref["url"]])
            self.assertEqual(niche.check(db, result), [])
        finally:
            db.close()

    def test_check_finds_link_check_older_than_run(self):
        t_start = 1_760_000_000

        # 1. Single run: checked_at = started_at - 1 (even with ok=1 and matching link_checked_at)
        db1 = _fresh_db(self._tmp, "r20_stale_1s.sqlite")
        try:
            stale_url = "https://tiktok.com/@alice/video/1"
            checked = {
                stale_url: t_start - 1,
                "https://tiktok.com/@bob/video/2": t_start + 20,
                "https://instagram.com/reel/r3": t_start + 25,
            }
            _, result = self._seed_result(db1, 1, t_start, checked)
            self.assertTrue(niche.check(db1, result))

            # Also stale by 1 hour
            db1.execute("UPDATE link_checks SET checked_at=? WHERE url=?", (t_start - 3_600, stale_url))
            db1.commit()
            res_hr = copy.deepcopy(result)
            for ref in res_hr["references"]:
                if ref["url"] == stale_url:
                    ref["link_checked_at"] = t_start - 3_600
            self.assertTrue(niche.check(db1, res_hr))
        finally:
            db1.close()

        # 2. Second run reusing a passed link check from run 1 (checked_at < run 2 started_at)
        db2 = _fresh_db(self._tmp, "r20_stale_run2.sqlite")
        try:
            stale_url = "https://tiktok.com/@alice/video/1"
            db2.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'done')", (t_start,))
            db2.commit()

            t_run2 = t_start + 1_000
            checked_run2 = {
                stale_url: t_start + 30,  # from run 1, older than run 2's started_at
                "https://tiktok.com/@bob/video/2": t_run2 + 10,
                "https://instagram.com/reel/r3": t_run2 + 15,
            }
            _, res2 = self._seed_result(db2, 2, t_run2, checked_run2)
            self.assertTrue(niche.check(db2, res2))

            # Refreshing that link check to run 2's time makes niche.check pass
            db2.execute("UPDATE link_checks SET checked_at=? WHERE url=?", (t_run2 + 20, stale_url))
            db2.commit()
            for ref in res2["references"]:
                if ref["url"] == stale_url:
                    ref["link_checked_at"] = t_run2 + 20
            self.assertEqual(niche.check(db2, res2), [])
        finally:
            db2.close()

    def test_check_finds_failed_and_missing_link_check(self):
        t_start = 1_760_000_000
        db = _fresh_db(self._tmp, "r20_failed.sqlite")
        try:
            checked = {
                "https://tiktok.com/@alice/video/1": t_start + 10,
                "https://tiktok.com/@bob/video/2": t_start + 20,
                "https://instagram.com/reel/r3": t_start + 25,
            }
            _, result = self._seed_result(db, 1, t_start, checked)
            self.assertEqual(niche.check(db, result), [])

            # Failed link check (ok=0) even with fresh checked_at matching link_checked_at
            target_url = result["references"][0]["url"]
            db.execute("UPDATE link_checks SET ok=0, status=404 WHERE url=?", (target_url,))
            db.commit()
            self.assertTrue(niche.check(db, result))

            # Missing link check row entirely
            db.execute("DELETE FROM link_checks WHERE url=?", (target_url,))
            db.commit()
            self.assertTrue(niche.check(db, result))
        finally:
            db.close()

    def test_check_finds_changed_link_checked_at(self):
        t_start = 1_760_000_000
        db = _fresh_db(self._tmp, "r20_changed.sqlite")
        try:
            checked = {
                "https://tiktok.com/@alice/video/1": t_start + 10,
                "https://tiktok.com/@bob/video/2": t_start + 20,
                "https://instagram.com/reel/r3": t_start + 25,
            }
            _, result = self._seed_result(db, 1, t_start, checked)
            self.assertEqual(niche.check(db, result), [])

            orig_ts = result["references"][0]["link_checked_at"]
            for bad_ts in (orig_ts + 1, orig_ts - 1, t_start, None):
                tampered = copy.deepcopy(result)
                tampered["references"][0]["link_checked_at"] = bad_ts
                self.assertTrue(
                    niche.check(db, tampered),
                    msg=f"changing link_checked_at from {orig_ts} to {bad_ts!r} went undetected",
                )

            # Unmodified result still passes
            self.assertEqual(niche.check(db, result), [])
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
