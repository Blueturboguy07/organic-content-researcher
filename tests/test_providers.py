"""Tests for ApifyProvider, PublikProvider, and search_cache ttl=0 behaviour (Ruling 19)."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import atexit
import calendar
from decimal import Decimal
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
import urllib.request
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="providers_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "providers.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from researcher import db as D, publik, search_cache, spend  # noqa: E402
from researcher.providers import SearchProvider, apify  # noqa: E402
from researcher.providers.apify import ApifyProvider  # noqa: E402
from researcher.providers.publik import PublikProvider  # noqa: E402
try:
    from tests.test_account_ceiling import answer_limits
except ImportError:
    from test_account_ceiling import answer_limits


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
        self.headers = {}

    def getcode(self):
        return self.status

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(url, code, body="request failed", reason=None):
    hdrs = email.message.Message()
    raw = body if isinstance(body, (bytes, bytearray)) else str(body).encode("utf8")
    return urllib.error.HTTPError(url, code, reason or f"HTTP {code}", hdrs, io.BytesIO(raw))


def _ig_apify_item(code="Cx001", caption="Quick dad workout", ts="2026-12-01T10:30:00.000Z"):
    return {
        "shortCode": code,
        "url": f"https://www.instagram.com/reel/{code}/",
        "caption": caption,
        "timestamp": ts,
        "ownerUsername": f"user_{code}",
        "videoDuration": 24.5,
        "videoPlayCount": 42_000,
        "likesCount": 1_350,
        "commentsCount": 33,
        "sharesCount": 19,
    }


def _tt_apify_item(vid="70001", text="Quick dad core", ts="2026-12-05T15:45:30.000Z"):
    return {
        "id": vid,
        "webVideoUrl": f"https://www.tiktok.com/@user_{vid}/video/{vid}",
        "text": text,
        "createTimeISO": ts,
        "authorMeta": {"name": f"user_{vid}"},
        "videoMeta": {"duration": 19},
        "playCount": 150_000,
        "diggCount": 8_500,
        "commentCount": 120,
        "shareCount": 90,
        "collectCount": 400,
    }


def _publik_item(vid="p001", platform="instagram", caption="Morning mobility", ts="2026-12-01T12:00:00Z"):
    url = (
        f"https://www.instagram.com/reel/{vid}/"
        if platform == "instagram"
        else f"https://www.tiktok.com/@author_{vid}/video/{vid}"
    )
    return {
        "id": vid,
        "url": url,
        "caption": caption,
        "author": f"author_{vid}",
        "published_at": ts,
        "duration_seconds": 28,
        "thumbnail_url": f"https://cdn.example/{vid}.jpg",
        "views": 64_000,
        "likes": 1_200,
        "comments": 22,
        "shares": 14,
        "saves": 35,
    }


class ApifyProviderRequestTests(_NoNetworkTestCase):
    def test_exact_instagram_request_and_cost_ceiling_to_last_micro(self):
        token = "apify_ig_exact_tok_1111"
        prov = ApifyProvider(token)
        self.assertIsInstance(prov, SearchProvider)
        self.assertEqual(prov.name, "apify")
        self.assertIn("instagram", prov.platforms)
        self.assertIn("tiktok", prov.platforms)
        self.assertNotIn(token, repr(prov))
        self.assertNotIn(token, str(prov))

        for limit in (1, 7, 15, 1000):
            with self.subTest(limit=limit):
                expected_micros = limit * 2_600
                self.assertEqual(prov.max_cost_micros("instagram", limit), expected_micros)

                captured = []

                def fake_open(req, data=None, timeout=None, **kwargs):
                    captured.append((req, timeout))
                    return _FakeHTTPResp([_ig_apify_item("CxReq1")])

                with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)):
                    items, charge = prov.search("instagram", "dadfit", limit)

                self.assertEqual(charge, expected_micros)
                self.assertEqual(len(items), 1)
                self.assertEqual(len(captured), 1)

                req, timeout = captured[0]
                parsed = urllib.parse.urlparse(req.full_url)
                qs = urllib.parse.parse_qs(parsed.query)
                headers = {k.lower(): v for k, v in req.header_items()}
                body_text = (req.data or b"").decode("utf8")
                body = json.loads(body_text)

                self.assertEqual(req.get_method(), "POST")
                self.assertIn("apify~instagram-hashtag-scraper", parsed.path)
                self.assertIn("run-sync-get-dataset-items", parsed.path)
                self.assertIn("application/json", headers.get("content-type", "").lower())
                self.assertIn(token, headers.get("authorization", ""))
                for k, v in headers.items():
                    if k != "authorization":
                        self.assertNotIn(token, v)
                self.assertNotIn(token, req.full_url)
                self.assertNotIn(token, body_text)

                self.assertEqual(len(qs.get("maxTotalChargeUsd", [])), 1)
                self.assertEqual(
                    Decimal(qs["maxTotalChargeUsd"][0]) * Decimal(1_000_000),
                    Decimal(expected_micros),
                )
                self.assertEqual(qs.get("maxItems"), [str(limit)])

                self.assertEqual(
                    body,
                    {
                        "hashtags": ["dadfit"],
                        "resultsType": "reels",
                        "resultsLimit": limit,
                    },
                )

                self.assertIsNotNone(timeout, "urlopen must receive an explicit timeout")
                self.assertIsInstance(timeout, (int, float))
                self.assertNotIsInstance(timeout, bool)
                self.assertGreater(timeout, 0)
                self.assertLess(timeout, 300)

    def test_exact_tiktok_request_and_cost_ceiling_to_last_micro(self):
        token = "apify_tt_exact_tok_2222"
        prov = ApifyProvider(token)

        for limit in (1, 7, 15, 1000):
            with self.subTest(limit=limit):
                expected_micros = limit * 5_000
                self.assertEqual(prov.max_cost_micros("tiktok", limit), expected_micros)

                captured = []

                def fake_open(req, data=None, timeout=None, **kwargs):
                    captured.append((req, timeout))
                    return _FakeHTTPResp([_tt_apify_item("71001")])

                # 1000 items cost 5 USD, over the default account ceiling of 4.85 (S9), so it is raised here
                cfg = {"social": dict(apify.config()["social"], max_usd_account=50.0)}
                with (
                    mock.patch.object(apify, "config", return_value=cfg),
                    mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)),
                ):
                    items, charge = prov.search("tiktok", "dadcore", limit)

                self.assertEqual(charge, expected_micros)
                self.assertEqual(len(items), 1)
                self.assertEqual(len(captured), 1)

                req, timeout = captured[0]
                parsed = urllib.parse.urlparse(req.full_url)
                qs = urllib.parse.parse_qs(parsed.query)
                headers = {k.lower(): v for k, v in req.header_items()}
                body_text = (req.data or b"").decode("utf8")
                body = json.loads(body_text)

                self.assertEqual(req.get_method(), "POST")
                self.assertIn("clockworks~tiktok-scraper", parsed.path)
                self.assertIn("run-sync-get-dataset-items", parsed.path)
                self.assertIn("application/json", headers.get("content-type", "").lower())
                self.assertIn(token, headers.get("authorization", ""))
                for k, v in headers.items():
                    if k != "authorization":
                        self.assertNotIn(token, v)
                self.assertNotIn(token, req.full_url)
                self.assertNotIn(token, body_text)

                self.assertEqual(len(qs.get("maxTotalChargeUsd", [])), 1)
                self.assertEqual(
                    Decimal(qs["maxTotalChargeUsd"][0]) * Decimal(1_000_000),
                    Decimal(expected_micros),
                )
                self.assertEqual(qs.get("maxItems"), [str(limit)])

                self.assertEqual(
                    body,
                    {
                        "hashtags": ["dadcore"],
                        "resultsPerPage": limit,
                        "shouldDownloadVideos": False,
                        "shouldDownloadCovers": False,
                    },
                )
                self.assertIs(body["shouldDownloadVideos"], False)
                self.assertIs(body["shouldDownloadCovers"], False)

                self.assertIsNotNone(timeout, "urlopen must receive an explicit timeout")
                self.assertIsInstance(timeout, (int, float))
                self.assertNotIsInstance(timeout, bool)
                self.assertGreater(timeout, 0)
                self.assertLess(timeout, 300)


class PublikProviderRequestTests(_NoNetworkTestCase):
    def test_exact_instagram_and_tiktok_requests_query_hash_charge_and_fields(self):
        key = "publik_exact_key_3333"
        prov = PublikProvider(key)
        self.assertIsInstance(prov, SearchProvider)
        self.assertEqual(prov.name, "publik")
        self.assertIn("instagram", prov.platforms)
        self.assertIn("tiktok", prov.platforms)
        self.assertNotIn(key, repr(prov))
        self.assertNotIn(key, str(prov))

        for limit in (1, 7, 15, 1000):
            self.assertEqual(prov.max_cost_micros("instagram", limit), limit * 5_000)
            self.assertEqual(prov.max_cost_micros("tiktok", limit), limit * 10_000)

        expected_ts = calendar.timegm((2026, 12, 1, 12, 0, 0, 0, 0, 0))

        # 1. Instagram: strips leading "#", omits "recent", reads charge_micros and all result fields
        captured = []

        def fake_http_ig(method, url, body=None, key=None, timeout=20):
            captured.append((method, url, body, key, timeout))
            return 200, {
                "charge_micros": 17_500,
                "results": [_publik_item("ig10", "instagram", "Morning mobility", "2026-12-01T12:00:00Z")],
            }

        with mock.patch.object(publik, "_http", side_effect=fake_http_ig):
            items, charge = prov.search("instagram", "#dadfit", 5)

        self.assertEqual(charge, 17_500)
        self.assertEqual(len(captured), 1)
        method, url, body, sent_key, timeout = captured[0]
        self.assertEqual(method, "POST")
        self.assertTrue(urllib.parse.urlparse(url).path.rstrip("/").endswith("/social"))
        self.assertEqual(sent_key, key)
        self.assertNotIn(key, url)
        self.assertNotIn(key, json.dumps(body))
        self.assertEqual(
            body,
            {
                "platform": "instagram",
                "mode": "hashtag",
                "query": "dadfit",
                "limit": 5,
            },
        )
        self.assertNotIn("recent", body)
        self.assertGreater(timeout, 0)

        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["id"], "ig:ig10")
        self.assertEqual(it["kind"], "video")
        self.assertEqual(it["platform"], "instagram")
        self.assertEqual(it["url"], "https://www.instagram.com/reel/ig10/")
        self.assertEqual(it["title"], "Morning mobility")
        self.assertEqual(it["text"], "Morning mobility")
        self.assertEqual(it["author"], "author_ig10")
        self.assertEqual(it["published_at"], expected_ts)
        self.assertEqual(it["duration"], 28)
        self.assertEqual(it["extra"]["thumb"], "https://cdn.example/ig10.jpg")
        self.assertEqual(it["metrics"]["views"], 64_000)
        self.assertEqual(it["metrics"]["likes"], 1_200)
        self.assertEqual(it["metrics"]["comments"], 22)
        self.assertEqual(it["metrics"]["shares"], 14)
        self.assertEqual(it["metrics"]["saves"], 35)

        # 2. TikTok: strips leading "#", sends "recent": True, missing charge_micros gives 0
        captured.clear()

        def fake_http_tt(method, url, body=None, key=None, timeout=20):
            captured.append((method, url, body, key, timeout))
            return 200, {
                "results": [_publik_item("555", "tiktok", "Back stretch", "2026-12-01T12:00:00Z")],
            }

        with mock.patch.object(publik, "_http", side_effect=fake_http_tt):
            tt_items, tt_charge = prov.search("tiktok", "###backpain", 7)

        self.assertEqual(tt_charge, 0)
        self.assertEqual(len(captured), 1)
        method, url, body, sent_key, timeout = captured[0]
        self.assertEqual(method, "POST")
        self.assertTrue(urllib.parse.urlparse(url).path.rstrip("/").endswith("/social"))
        self.assertEqual(sent_key, key)
        self.assertNotIn(key, url)
        self.assertNotIn(key, json.dumps(body))
        self.assertEqual(
            body,
            {
                "platform": "tiktok",
                "mode": "hashtag",
                "query": "backpain",
                "limit": 7,
                "recent": True,
            },
        )
        self.assertIs(body["recent"], True)

        self.assertEqual(len(tt_items), 1)
        tit = tt_items[0]
        self.assertEqual(tit["id"], "tt:555")
        self.assertEqual(tit["kind"], "video")
        self.assertEqual(tit["platform"], "tiktok")
        self.assertEqual(tit["url"], "https://www.tiktok.com/@author_555/video/555")
        self.assertEqual(tit["title"], "Back stretch")
        self.assertEqual(tit["text"], "Back stretch")
        self.assertEqual(tit["author"], "author_555")
        self.assertEqual(tit["published_at"], expected_ts)
        self.assertEqual(tit["duration"], 28)
        self.assertEqual(tit["extra"]["thumb"], "https://cdn.example/555.jpg")
        self.assertEqual(tit["metrics"]["views"], 64_000)
        self.assertEqual(tit["metrics"]["likes"], 1_200)
        self.assertEqual(tit["metrics"]["comments"], 22)
        self.assertEqual(tit["metrics"]["shares"], 14)
        self.assertEqual(tit["metrics"]["saves"], 35)

        # 3. Clean tag without "#" stays unchanged and charge_micros=None gives 0
        captured.clear()

        def fake_http_clean(method, url, body=None, key=None, timeout=20):
            captured.append(body)
            return 200, {"charge_micros": None, "results": []}

        with mock.patch.object(publik, "_http", side_effect=fake_http_clean):
            clean_items, clean_charge = prov.search("instagram", "dadfit", 3)

        self.assertEqual(clean_items, [])
        self.assertEqual(clean_charge, 0)
        self.assertEqual(
            captured[0],
            {"platform": "instagram", "mode": "hashtag", "query": "dadfit", "limit": 3},
        )


class BadArgumentsTests(_NoNetworkTestCase):
    def test_empty_token_or_key_is_value_error(self):
        with self.assertRaises(ValueError):
            ApifyProvider("")
        with self.assertRaises(ValueError):
            PublikProvider("")

    def test_bad_platform_and_bad_limits_fail_before_any_request(self):
        apify_prov = ApifyProvider("apify_badarg_tok_1")
        publik_prov = PublikProvider("publik_badarg_key_1")

        bad_platforms = ("youtube", "twitter", "reddit", "")
        bad_limits = (-1, -100, True, False, 1.5, 1.0, 0.0, "5", "0", "ten", "")

        for prov in (apify_prov, publik_prov):
            for bad_plat in bad_platforms:
                with self.subTest(provider=prov.name, platform=bad_plat):
                    with self.assertRaises(ValueError):
                        prov.max_cost_micros(bad_plat, 5)

                    calls = []

                    def forbid_open(*args, **kwargs):
                        calls.append(("urlopen", args, kwargs))
                        raise AssertionError("request must not be made on bad platform")

                    def forbid_http(*args, **kwargs):
                        calls.append(("_http", args, kwargs))
                        raise AssertionError("request must not be made on bad platform")

                    with (
                        mock.patch("urllib.request.urlopen", side_effect=forbid_open),
                        mock.patch.object(publik, "_http", side_effect=forbid_http),
                    ):
                        with self.assertRaises(ValueError):
                            prov.search(bad_plat, "dadfit", 5)
                    self.assertEqual(calls, [])

            for platform in ("instagram", "tiktok"):
                for bad_lim in bad_limits:
                    with self.subTest(provider=prov.name, platform=platform, limit=bad_lim):
                        with self.assertRaises(ValueError):
                            prov.max_cost_micros(platform, bad_lim)

                        calls = []

                        def forbid_open(*args, **kwargs):
                            calls.append(("urlopen", args, kwargs))
                            raise AssertionError("request must not be made on bad limit")

                        def forbid_http(*args, **kwargs):
                            calls.append(("_http", args, kwargs))
                            raise AssertionError("request must not be made on bad limit")

                        with (
                            mock.patch("urllib.request.urlopen", side_effect=forbid_open),
                            mock.patch.object(publik, "_http", side_effect=forbid_http),
                        ):
                            with self.assertRaises(ValueError):
                                prov.search(platform, "dadfit", bad_lim)
                        self.assertEqual(calls, [])

    def test_limit_zero_makes_no_request_and_limit_one_makes_one(self):
        apify_prov = ApifyProvider("apify_lim01_tok")
        publik_prov = PublikProvider("publik_lim01_key")

        for platform in ("instagram", "tiktok"):
            with self.subTest(provider="apify", platform=platform):
                self.assertEqual(apify_prov.max_cost_micros(platform, 0), 0)
                calls = []

                def fake_open(req, data=None, timeout=None, **kwargs):
                    calls.append(req)
                    item = _ig_apify_item("CxLim1") if platform == "instagram" else _tt_apify_item("711")
                    return _FakeHTTPResp([item])

                with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)):
                    items0, charge0 = apify_prov.search(platform, "dadfit", 0)
                    self.assertEqual(items0, [])
                    self.assertEqual(charge0, 0)
                    self.assertEqual(len(calls), 0)

                    items1, charge1 = apify_prov.search(platform, "dadfit", 1)
                    self.assertEqual(len(items1), 1)
                    self.assertEqual(charge1, apify_prov.max_cost_micros(platform, 1))
                    self.assertEqual(len(calls), 1)

            with self.subTest(provider="publik", platform=platform):
                self.assertEqual(publik_prov.max_cost_micros(platform, 0), 0)
                calls = []

                def fake_http(method, url, body=None, key=None, timeout=20):
                    calls.append((method, url, body))
                    return 200, {
                        "charge_micros": 5_000,
                        "results": [_publik_item("p1", platform)],
                    }

                def forbid_open(*args, **kwargs):
                    raise AssertionError("urlopen must not be called when limit is 0")

                with (
                    mock.patch.object(publik, "_http", side_effect=fake_http),
                    mock.patch("urllib.request.urlopen", side_effect=forbid_open),
                ):
                    items0, charge0 = publik_prov.search(platform, "dadfit", 0)
                    self.assertEqual(items0, [])
                    self.assertEqual(charge0, 0)
                    self.assertEqual(len(calls), 0)

                    items1, charge1 = publik_prov.search(platform, "dadfit", 1)
                    self.assertEqual(len(items1), 1)
                    self.assertEqual(charge1, 5_000)
                    self.assertEqual(len(calls), 1)


class ProviderFailureTests(_NoNetworkTestCase):
    def _assert_charged_runtime_error(self, exc, platform, tag, secret):
        self.assertIsInstance(exc, RuntimeError)
        self.assertNotIsInstance(exc, spend.NotCharged)
        msg = str(exc)
        self.assertIn(platform, msg.lower())
        self.assertIn(tag, msg.lower())
        self.assertNotIn(secret, msg)
        return msg

    def test_apify_failures_statuses_bad_json_network_redaction_and_shortening(self):
        token = "apify_fail_secret_tok_98765"
        prov = ApifyProvider(token)

        cases = [
            ("status_500", "instagram", "tagfiveh", lambda req, *a, **kw: (_ for _ in ()).throw(_http_error(req.full_url, 500, "internal server boom"))),
            ("status_408", "tiktok", "tagfour08", lambda req, *a, **kw: (_ for _ in ()).throw(_http_error(req.full_url, 408, "actor request timeout"))),
            ("status_204", "instagram", "tagtwo04", lambda req, *a, **kw: _FakeHTTPResp(b"", status=204)),
            ("invalid_json", "tiktok", "tagbadjs", lambda req, *a, **kw: _FakeHTTPResp(b"{not valid json", status=200)),
            ("wrong_json_dict", "instagram", "tagdictjs", lambda req, *a, **kw: _FakeHTTPResp(b'{"unexpected": "object"}', status=200)),
            ("wrong_json_str", "tiktok", "tagstrjs", lambda req, *a, **kw: _FakeHTTPResp(b'"just a string"', status=200)),
            ("timeout", "instagram", "tagtimeo", lambda req, *a, **kw: (_ for _ in ()).throw(TimeoutError("read timed out"))),
            ("url_timeout", "tiktok", "tagurlto", lambda req, *a, **kw: (_ for _ in ()).throw(urllib.error.URLError(TimeoutError("timed out")))),
            ("conn_refused", "instagram", "tagrefus", lambda req, *a, **kw: (_ for _ in ()).throw(ConnectionRefusedError(61, "Connection refused"))),
            ("url_conn_refused", "tiktok", "tagurlref", lambda req, *a, **kw: (_ for _ in ()).throw(urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")))),
        ]

        for label, platform, tag, side_effect in cases:
            with self.subTest(case=label, platform=platform):
                with (
                    mock.patch("urllib.request.urlopen", side_effect=answer_limits(side_effect)),
                    mock.patch("time.sleep", return_value=None),
                ):
                    with self.assertRaises(RuntimeError) as cm:
                        prov.search(platform, tag, 3)
                self._assert_charged_runtime_error(cm.exception, platform, tag, token)

        # Server echoes token in HTTP 500 body -> replaced in error text
        echo_msg = f"upstream failure for credential {token} rejected"
        echo_json = json.dumps({"error": {"message": echo_msg}})
        with (
            mock.patch("urllib.request.urlopen", side_effect=answer_limits(lambda req, *a, **kw: (_ for _ in ()).throw(_http_error(req.full_url, 500, echo_json)))),
            mock.patch("time.sleep", return_value=None),
        ):
            with self.assertRaises(RuntimeError) as cm_echo:
                prov.search("instagram", "tagecho", 2)
        msg_echo = self._assert_charged_runtime_error(cm_echo.exception, "instagram", "tagecho", token)
        self.assertIn("upstream failure", msg_echo)

        # Plain-text echoed token in HTTP 500 body -> replaced in error text
        with (
            mock.patch("urllib.request.urlopen", side_effect=answer_limits(lambda req, *a, **kw: (_ for _ in ()).throw(_http_error(req.full_url, 500, echo_msg)))),
            mock.patch("time.sleep", return_value=None),
        ):
            with self.assertRaises(RuntimeError) as cm_echo_txt:
                prov.search("tiktok", "tagechotxt", 2)
        self._assert_charged_runtime_error(cm_echo_txt.exception, "tiktok", "tagechotxt", token)

        # Server echoes token in NotCharged status (401) -> still replaced
        with (
            mock.patch("urllib.request.urlopen", side_effect=answer_limits(lambda req, *a, **kw: (_ for _ in ()).throw(_http_error(req.full_url, 401, echo_json)))),
            mock.patch("time.sleep", return_value=None),
        ):
            with self.assertRaises(spend.NotCharged) as cm_nc:
                prov.search("instagram", "tagecho401", 2)
        self.assertNotIsInstance(cm_nc.exception, apify.AccountLimit)
        self.assertNotIn(token, str(cm_nc.exception))

        # Long server text is shortened
        long_body = json.dumps({"error": {"message": "BEGIN_APIFY_" + ("X" * 4000) + "_TAIL_CUT"}})
        with (
            mock.patch("urllib.request.urlopen", side_effect=answer_limits(lambda req, *a, **kw: (_ for _ in ()).throw(_http_error(req.full_url, 500, long_body)))),
            mock.patch("time.sleep", return_value=None),
        ):
            with self.assertRaises(RuntimeError) as cm_long:
                prov.search("tiktok", "taglong", 2)
        msg_long = self._assert_charged_runtime_error(cm_long.exception, "tiktok", "taglong", token)
        self.assertLess(len(msg_long), 600)
        self.assertNotIn("_TAIL_CUT", msg_long)
        self.assertIn("BEGIN_APIFY_", msg_long)

    def test_publik_failures_statuses_bad_json_network_redaction_and_shortening(self):
        key = "publik_fail_secret_key_54321"
        prov = PublikProvider(key)

        http_cases = [
            ("status_500", "instagram", "pubfiveh", lambda m, u, body=None, key=None, timeout=20: (500, {"error": {"message": "internal boom"}})),
            ("status_408", "tiktok", "pubfour08", lambda m, u, body=None, key=None, timeout=20: (408, {"error": {"message": "upstream timed out"}})),
            ("status_204", "instagram", "pubtwo04", lambda m, u, body=None, key=None, timeout=20: (204, {})),
            ("wrong_json_list", "tiktok", "publistjs", lambda m, u, body=None, key=None, timeout=20: (200, ["not", "an", "object"])),
            ("wrong_json_str", "instagram", "pubstrjs", lambda m, u, body=None, key=None, timeout=20: (200, "not a dict")),
            ("wrong_results_type", "tiktok", "pubbadres", lambda m, u, body=None, key=None, timeout=20: (200, {"results": "not a list"})),
            ("timeout", "instagram", "pubtimeo", lambda m, u, body=None, key=None, timeout=20: (_ for _ in ()).throw(TimeoutError("read timed out"))),
            ("conn_refused", "tiktok", "pubrefus", lambda m, u, body=None, key=None, timeout=20: (_ for _ in ()).throw(ConnectionRefusedError(61, "Connection refused"))),
            ("url_conn_refused", "instagram", "puburlref", lambda m, u, body=None, key=None, timeout=20: (_ for _ in ()).throw(urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")))),
        ]

        for label, platform, tag, side_effect in http_cases:
            with self.subTest(case=label, platform=platform):
                with (
                    mock.patch.object(publik, "_http", side_effect=side_effect),
                    mock.patch("time.sleep", return_value=None),
                ):
                    with self.assertRaises(RuntimeError) as cm:
                        prov.search(platform, tag, 3)
                self._assert_charged_runtime_error(cm.exception, platform, tag, key)

        # Invalid JSON and wrong JSON type through urllib.request.urlopen + real publik._http
        urlopen_cases = [
            ("urlopen_invalid_json", "instagram", "pubrawbad", lambda req, *a, **kw: _FakeHTTPResp(b"{not valid json", status=200)),
            ("urlopen_wrong_json_list", "tiktok", "pubrawlist", lambda req, *a, **kw: _FakeHTTPResp(b'["not", "a", "dict"]', status=200)),
            ("urlopen_status_204", "instagram", "pubraw204", lambda req, *a, **kw: _FakeHTTPResp(b"", status=204)),
        ]
        for label, platform, tag, side_effect in urlopen_cases:
            with self.subTest(case=label, platform=platform):
                with (
                    mock.patch("urllib.request.urlopen", side_effect=side_effect),
                    mock.patch("time.sleep", return_value=None),
                ):
                    with self.assertRaises(RuntimeError) as cm:
                        prov.search(platform, tag, 3)
                self._assert_charged_runtime_error(cm.exception, platform, tag, key)

        # Server echoes key in HTTP 500 error body -> replaced in error text
        echo_msg = f"server rejected key {key} during search"
        with (
            mock.patch.object(publik, "_http", return_value=(500, {"error": {"message": echo_msg}})),
            mock.patch("time.sleep", return_value=None),
        ):
            with self.assertRaises(RuntimeError) as cm_echo:
                prov.search("instagram", "pubecho", 2)
        msg_echo = self._assert_charged_runtime_error(cm_echo.exception, "instagram", "pubecho", key)
        self.assertIn("server rejected key", msg_echo)

        # Server echoes key in NotCharged status (401) -> still replaced
        with (
            mock.patch.object(publik, "_http", return_value=(401, {"error": {"message": echo_msg}})),
            mock.patch("time.sleep", return_value=None),
        ):
            with self.assertRaises(spend.NotCharged) as cm_nc:
                prov.search("instagram", "pubecho401", 2)
        self.assertNotIn(key, str(cm_nc.exception))

        # Long server text is shortened
        long_msg = "BEGIN_PUBLIK_" + ("Y" * 4000) + "_TAIL_CUT"
        with (
            mock.patch.object(publik, "_http", return_value=(500, {"error": {"message": long_msg}})),
            mock.patch("time.sleep", return_value=None),
        ):
            with self.assertRaises(RuntimeError) as cm_long:
                prov.search("tiktok", "publong", 2)
        msg_long = self._assert_charged_runtime_error(cm_long.exception, "tiktok", "publong", key)
        self.assertLess(len(msg_long), 600)
        self.assertNotIn("_TAIL_CUT", msg_long)
        self.assertIn("BEGIN_PUBLIK_", msg_long)


class ProviderResultsHandlingTests(_NoNetworkTestCase):
    def test_apify_instagram_skip_cut_caption_missing_numbers_and_bad_timestamps(self):
        prov = ApifyProvider("apify_res_ig_tok")
        long_caption = "Busy_dad_instagram_routine_" + ("A" * 200) + "_FULL_END"

        # Skip non-objects, missing/empty id, missing/empty url, then keep exactly limit=3 good items
        payload = [
            None,
            "not an object",
            123,
            ["list_entry"],
            {"url": "https://www.instagram.com/reel/NoId/", "caption": "no id"},
            {"shortCode": "", "url": "https://www.instagram.com/reel/EmptyId/"},
            {"shortCode": "NoUrl", "caption": "no url"},
            {"shortCode": "EmptyUrl", "url": ""},
            _ig_apify_item("Good1", caption=long_caption, ts="not-a-date"),
            {
                "shortCode": "Good2",
                "url": "https://www.instagram.com/reel/Good2/",
                "caption": "Missing numbers",
                "timestamp": "2026-13-45T25:99:99Z",
                "ownerUsername": "coach_min",
            },
            {
                "shortCode": "Good3",
                "url": "https://www.instagram.com/reel/Good3/",
                "caption": "Explicit None and zero",
                "timestamp": "",
                "ownerUsername": "coach_zero",
                "videoDuration": None,
                "videoPlayCount": 0,
                "likesCount": 0,
                "commentsCount": None,
                "sharesCount": None,
            },
            _ig_apify_item("Good4", caption="Should be cut by limit"),
            _ig_apify_item("Good5", caption="Also cut by limit"),
        ]

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(payload))):
            items, charge = prov.search("instagram", "dadfit", 3)

        self.assertEqual(charge, 3 * 2_600)
        self.assertEqual([it["id"] for it in items], ["ig:Good1", "ig:Good2", "ig:Good3"])

        # Long caption: title <= 120, text keeps full caption, bad timestamp -> None
        it1 = items[0]
        self.assertLessEqual(len(it1["title"]), 120)
        self.assertTrue(it1["title"].startswith("Busy_dad_instagram_routine_"))
        self.assertEqual(it1["text"], long_caption)
        self.assertIsNone(it1["published_at"])

        # Missing numbers stay None and are never 0; invalid calendar date -> None
        it2 = items[1]
        self.assertIsNone(it2["published_at"])
        self.assertIsNone(it2["duration"])
        self.assertIsNone(it2["metrics"]["views"])
        self.assertIsNone(it2["metrics"]["likes"])
        self.assertIsNone(it2["metrics"]["comments"])
        self.assertIsNone(it2["metrics"]["shares"])
        self.assertIsNone(it2["metrics"].get("saves"))

        # Explicit 0 preserved, explicit None stays None, empty timestamp -> None
        it3 = items[2]
        self.assertIsNone(it3["published_at"])
        self.assertIsNone(it3["duration"])
        self.assertEqual(it3["metrics"]["views"], 0)
        self.assertEqual(it3["metrics"]["likes"], 0)
        self.assertIsNone(it3["metrics"]["comments"])
        self.assertIsNone(it3["metrics"]["shares"])

    def test_apify_tiktok_skip_cut_caption_missing_numbers_and_bad_timestamps(self):
        prov = ApifyProvider("apify_res_tt_tok")
        long_caption = "Busy_dad_tiktok_routine_" + ("B" * 200) + "_FULL_END"

        payload = [
            None,
            "not an object",
            99,
            {"webVideoUrl": "https://www.tiktok.com/@a/video/1", "text": "no id"},
            {"id": "", "webVideoUrl": "https://www.tiktok.com/@a/video/2"},
            {"id": "NoUrl", "text": "no url"},
            {"id": "EmptyUrl", "webVideoUrl": ""},
            _tt_apify_item("T1", text=long_caption, ts="bad-timestamp"),
            {
                "id": "T2",
                "webVideoUrl": "https://www.tiktok.com/@min/video/T2",
                "text": "Missing numbers",
                "createTimeISO": "2026-02-30T10:00:00Z",
            },
            {
                "id": "T3",
                "webVideoUrl": "https://www.tiktok.com/@z/video/T3",
                "text": "Explicit None and zero",
                "createTimeISO": None,
                "authorMeta": None,
                "videoMeta": None,
                "playCount": 0,
                "diggCount": None,
                "commentCount": None,
                "shareCount": None,
                "collectCount": None,
            },
            _tt_apify_item("T4", text="Cut by limit"),
        ]

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(payload))):
            items, charge = prov.search("tiktok", "dadcore", 3)

        self.assertEqual(charge, 3 * 5_000)
        self.assertEqual([it["id"] for it in items], ["tt:T1", "tt:T2", "tt:T3"])

        it1 = items[0]
        self.assertLessEqual(len(it1["title"]), 120)
        self.assertTrue(it1["title"].startswith("Busy_dad_tiktok_routine_"))
        self.assertEqual(it1["text"], long_caption)
        self.assertIsNone(it1["published_at"])

        it2 = items[1]
        self.assertIsNone(it2["published_at"])
        self.assertIsNone(it2["duration"])
        self.assertIsNone(it2["metrics"]["views"])
        self.assertIsNone(it2["metrics"]["likes"])
        self.assertIsNone(it2["metrics"]["comments"])
        self.assertIsNone(it2["metrics"]["shares"])
        self.assertIsNone(it2["metrics"]["saves"])

        it3 = items[2]
        self.assertIsNone(it3["published_at"])
        self.assertIsNone(it3["duration"])
        self.assertEqual(it3["metrics"]["views"], 0)
        self.assertIsNone(it3["metrics"]["likes"])
        self.assertIsNone(it3["metrics"]["comments"])
        self.assertIsNone(it3["metrics"]["shares"])
        self.assertIsNone(it3["metrics"]["saves"])

    def test_publik_skip_cut_caption_missing_numbers_and_bad_timestamps(self):
        prov = PublikProvider("publik_res_key")
        long_caption = "Busy_dad_publik_routine_" + ("C" * 200) + "_FULL_END"

        for platform, prefix in (("instagram", "ig"), ("tiktok", "tt")):
            with self.subTest(platform=platform):
                good_url = (
                    "https://www.instagram.com/reel/{vid}/"
                    if platform == "instagram"
                    else "https://www.tiktok.com/@u/video/{vid}"
                )
                results = [
                    None,
                    "not a dict",
                    42,
                    ["list"],
                    {"url": good_url.format(vid="NoId"), "caption": "missing id"},
                    {"id": "", "url": good_url.format(vid="EmptyId")},
                    {"id": "NoUrl", "caption": "missing url"},
                    {"id": "EmptyUrl", "url": ""},
                    _publik_item("P1", platform, caption=long_caption, ts="not-a-timestamp"),
                    {
                        "id": "P2",
                        "url": good_url.format(vid="P2"),
                        "caption": "Missing numbers",
                        "published_at": "2026-13-45T25:99:99Z",
                    },
                    {
                        "id": "P3",
                        "url": good_url.format(vid="P3"),
                        "caption": "Explicit None and zero",
                        "published_at": "",
                        "duration_seconds": None,
                        "views": 0,
                        "likes": None,
                        "comments": None,
                        "shares": None,
                        "saves": None,
                    },
                    _publik_item("P4", platform, caption="Cut by limit"),
                    _publik_item("P5", platform, caption="Also cut"),
                ]

                with mock.patch.object(publik, "_http", return_value=(200, {"charge_micros": 9_000, "results": results})):
                    items, charge = prov.search(platform, "dadfit", 3)

                self.assertEqual(charge, 9_000)
                self.assertEqual([it["id"] for it in items], [f"{prefix}:P1", f"{prefix}:P2", f"{prefix}:P3"])

                it1 = items[0]
                self.assertLessEqual(len(it1["title"]), 120)
                self.assertTrue(it1["title"].startswith("Busy_dad_publik_routine_"))
                self.assertEqual(it1["text"], long_caption)
                self.assertIsNone(it1["published_at"])

                it2 = items[1]
                self.assertIsNone(it2["published_at"])
                self.assertIsNone(it2["duration"])
                self.assertIsNone(it2["metrics"]["views"])
                self.assertIsNone(it2["metrics"]["likes"])
                self.assertIsNone(it2["metrics"]["comments"])
                self.assertIsNone(it2["metrics"]["shares"])
                self.assertIsNone(it2["metrics"]["saves"])

                it3 = items[2]
                self.assertIsNone(it3["published_at"])
                self.assertIsNone(it3["duration"])
                self.assertEqual(it3["metrics"]["views"], 0)
                self.assertIsNone(it3["metrics"]["likes"])
                self.assertIsNone(it3["metrics"]["comments"])
                self.assertIsNone(it3["metrics"]["shares"])
                self.assertIsNone(it3["metrics"]["saves"])


class Ruling34StatusTests(_NoNetworkTestCase):
    """Ruling 34: what each provider answer status raises, and how charge_micros is read.

    Every case goes through the real urllib path (urllib.request.urlopen is patched),
    so publik._http and the provider code both run.
    """

    PLATFORMS = ("instagram", "tiktok")
    APIFY_NOT_CHARGED = (400, 401, 402, 403, 404, 429)
    APIFY_RUNTIME = (405, 408, 430, 500, 502, 503)
    PUBLIK_NOT_CHARGED = (401, 402, 403, 503)
    PUBLIK_RUNTIME = (400, 404, 429, 500, 504)

    @staticmethod
    def _fail_with(code, body="request failed"):
        def side(req, *args, **kwargs):
            raise _http_error(req.full_url, code, body)

        return side

    @staticmethod
    def _answer(status, payload=None, raw=None):
        def side(req, *args, **kwargs):
            if raw is not None:
                return _FakeHTTPResp(raw, status=status)
            return _FakeHTTPResp(payload, status=status)

        return side

    @staticmethod
    def _apify_item(platform, tag):
        if platform == "instagram":
            return _ig_apify_item(f"R34{tag}")
        return _tt_apify_item(f"R34{tag}")

    def test_apify_not_charged_statuses_for_both_platforms(self):
        prov = ApifyProvider("apify_r34_notcharged_tok")
        for platform in self.PLATFORMS:
            for status in self.APIFY_NOT_CHARGED:
                with self.subTest(platform=platform, status=status):
                    with (
                        mock.patch("urllib.request.urlopen", side_effect=answer_limits(self._fail_with(status))),
                        mock.patch("time.sleep", return_value=None),
                    ):
                        with self.assertRaises(spend.NotCharged) as cm:
                            prov.search(platform, "r34tag", 3)
                    self.assertNotIsInstance(cm.exception, apify.AccountLimit, "the paid request must have been sent")

    def test_apify_other_error_statuses_raise_runtime_error_not_not_charged(self):
        prov = ApifyProvider("apify_r34_runtime_tok")
        for platform in self.PLATFORMS:
            for status in self.APIFY_RUNTIME:
                with self.subTest(platform=platform, status=status):
                    with (
                        mock.patch("urllib.request.urlopen", side_effect=answer_limits(self._fail_with(status))),
                        mock.patch("time.sleep", return_value=None),
                    ):
                        with self.assertRaises(RuntimeError) as cm:
                            prov.search(platform, "r34tag", 3)
                    self.assertNotIsInstance(cm.exception, spend.NotCharged)

    def test_apify_200_and_201_with_json_list_are_success(self):
        prov = ApifyProvider("apify_r34_ok_tok")
        for platform in self.PLATFORMS:
            for status in (200, 201):
                with self.subTest(platform=platform, status=status):
                    payload = [self._apify_item(platform, str(status))]
                    with mock.patch("urllib.request.urlopen", side_effect=answer_limits(self._answer(status, payload))):
                        items, charge = prov.search(platform, "r34tag", 3)
                    self.assertEqual(len(items), 1)
                    self.assertEqual(charge, prov.max_cost_micros(platform, 3))

    def test_apify_202_and_204_raise_runtime_error_whatever_the_body(self):
        prov = ApifyProvider("apify_r34_2xx_tok")
        for platform in self.PLATFORMS:
            for status, body_label, raw in (
                (202, "json_list", json.dumps([self._apify_item(platform, "202")]).encode("utf8")),
                (202, "empty", b""),
                (204, "json_list", json.dumps([self._apify_item(platform, "204")]).encode("utf8")),
                (204, "empty", b""),
            ):
                with self.subTest(platform=platform, status=status, body=body_label):
                    with (
                        mock.patch("urllib.request.urlopen", side_effect=answer_limits(self._answer(status, raw=raw))),
                        mock.patch("time.sleep", return_value=None),
                    ):
                        with self.assertRaises(RuntimeError) as cm:
                            prov.search(platform, "r34tag", 3)
                    self.assertNotIsInstance(cm.exception, spend.NotCharged)

    def test_publik_not_charged_statuses_for_both_platforms(self):
        prov = PublikProvider("publik_r34_notcharged_key")
        body = json.dumps({"error": {"message": "r34 refused"}})
        for platform in self.PLATFORMS:
            for status in self.PUBLIK_NOT_CHARGED:
                with self.subTest(platform=platform, status=status):
                    with (
                        mock.patch("urllib.request.urlopen", side_effect=self._fail_with(status, body)),
                        mock.patch("time.sleep", return_value=None),
                    ):
                        with self.assertRaises(spend.NotCharged):
                            prov.search(platform, "r34tag", 3)

    def test_publik_other_error_statuses_raise_runtime_error_with_http_status(self):
        prov = PublikProvider("publik_r34_runtime_key")
        body = json.dumps({"error": {"message": "r34 other failure"}})
        for platform in self.PLATFORMS:
            for status in self.PUBLIK_RUNTIME:
                with self.subTest(platform=platform, status=status):
                    with (
                        mock.patch("urllib.request.urlopen", side_effect=self._fail_with(status, body)),
                        mock.patch("time.sleep", return_value=None),
                    ):
                        with self.assertRaises(RuntimeError) as cm:
                            prov.search(platform, "r34tag", 3)
                    self.assertNotIsInstance(cm.exception, spend.NotCharged)
                    self.assertIn(f"HTTP {status}", str(cm.exception))

    def test_publik_error_body_shapes_put_status_and_message_in_text(self):
        prov = PublikProvider("publik_r34_shape_key")
        msg = "r34 server message text"
        shapes = (
            ("nested_error_message", json.dumps({"error": {"message": msg}}).encode("utf8")),
            ("error_string", json.dumps({"error": msg}).encode("utf8")),
            ("json_string_body", json.dumps(msg).encode("utf8")),
        )
        for platform in self.PLATFORMS:
            for status in self.PUBLIK_RUNTIME:
                for label, raw in shapes:
                    with self.subTest(platform=platform, status=status, shape=label):
                        with (
                            mock.patch("urllib.request.urlopen", side_effect=self._fail_with(status, raw)),
                            mock.patch("time.sleep", return_value=None),
                        ):
                            with self.assertRaises(RuntimeError) as cm:
                                prov.search(platform, "r34tag", 3)
                        self.assertNotIsInstance(cm.exception, spend.NotCharged)
                        text = str(cm.exception)
                        self.assertIn(f"HTTP {status}", text)
                        self.assertIn(msg, text)

    def test_publik_raw_non_json_text_body_shows_only_status(self):
        # Ruling 34 (amended): a publik body that is not JSON shows only the status.
        prov = PublikProvider("publik_r34_raw_key")
        msg = "r34 server message text"
        for platform in self.PLATFORMS:
            for status in self.PUBLIK_RUNTIME:
                with self.subTest(platform=platform, status=status):
                    with (
                        mock.patch("urllib.request.urlopen", side_effect=self._fail_with(status, msg.encode("utf8"))),
                        mock.patch("time.sleep", return_value=None),
                    ):
                        with self.assertRaises(RuntimeError) as cm:
                            prov.search(platform, "r34tag", 3)
                    self.assertNotIsInstance(cm.exception, spend.NotCharged)
                    self.assertIn(f"HTTP {status}", str(cm.exception))

    def test_publik_200_with_truthy_error_raises_publik_error_with_message(self):
        prov = PublikProvider("publik_r34_200err_key")
        msg = "r34 quota message"
        payloads = (
            {"error": {"message": msg}},
            {"error": msg},
        )
        for platform in self.PLATFORMS:
            for payload in payloads:
                with self.subTest(platform=platform, payload=payload):
                    with mock.patch("urllib.request.urlopen", side_effect=self._answer(200, payload)):
                        with self.assertRaises(RuntimeError) as cm:
                            prov.search(platform, "r34tag", 3)
                    self.assertNotIsInstance(cm.exception, spend.NotCharged)
                    text = str(cm.exception)
                    self.assertIn("publik error", text.lower())
                    self.assertIn(msg, text)

    def test_publik_200_with_falsy_error_is_not_an_error(self):
        prov = PublikProvider("publik_r34_falsy_key")
        for platform in self.PLATFORMS:
            for falsy in (None, "", False, 0):
                with self.subTest(platform=platform, error=falsy):
                    payload = {"error": falsy, "charge_micros": 0, "results": [_publik_item("r34f", platform)]}
                    with mock.patch("urllib.request.urlopen", side_effect=self._answer(200, payload)):
                        items, charge = prov.search(platform, "r34tag", 3)
                    self.assertEqual(len(items), 1)
                    self.assertEqual(charge, 0)

    def test_publik_charge_micros_cases(self):
        prov = PublikProvider("publik_r34_charge_key")
        limit = 4
        MAX = "max"
        cases = (
            ("missing", {}, 0),
            ("zero", {"charge_micros": 0}, 0),
            ("whole", {"charge_micros": 17_500}, 17_500),
            ("large_whole", {"charge_micros": 10**12}, 10**12),
            ("negative", {"charge_micros": -1}, MAX),
            ("bool_true", {"charge_micros": True}, MAX),
            ("bool_false", {"charge_micros": False}, MAX),
            ("float_whole", {"charge_micros": 2.0}, MAX),
            ("float_fraction", {"charge_micros": 2.5}, MAX),
            ("string_digits", {"charge_micros": "123"}, MAX),
            ("string_zero", {"charge_micros": "0"}, MAX),
        )
        for platform in self.PLATFORMS:
            for label, fields, expected in cases:
                with self.subTest(platform=platform, case=label):
                    payload = {"results": [_publik_item("r34c", platform)]}
                    payload.update(fields)
                    with mock.patch("urllib.request.urlopen", side_effect=self._answer(200, payload)):
                        items, charge = prov.search(platform, "r34tag", limit)
                    self.assertEqual(len(items), 1)
                    want = prov.max_cost_micros(platform, limit) if expected == MAX else expected
                    self.assertEqual(charge, want)
                    self.assertIsInstance(charge, int)
                    self.assertNotIsInstance(charge, bool)


class SearchCacheZeroTTLTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="cache_ttl0_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_search_cache_get_with_ttl_zero_gives_none(self):
        db = _fresh_db(self._tmp, "ttl0.sqlite")
        try:
            t0 = 1_760_000_000
            items = [{"id": "ig:1", "url": "https://instagram.com/reel/1"}]
            for platform in ("instagram", "tiktok"):
                with self.subTest(platform=platform):
                    search_cache.put(db, platform, "dadfit", 10, items, t0)
                    # Sanity check: positive ttl returns the stored entry at now == t0
                    self.assertEqual(search_cache.get(db, platform, "dadfit", 10, 60, t0), (items, t0))
                    # ttl == 0 must always give None, even at exact storage time or smaller limit
                    self.assertIsNone(search_cache.get(db, platform, "dadfit", 10, 0, t0))
                    self.assertIsNone(search_cache.get(db, platform, "dadfit", 5, 0, t0))
                    self.assertIsNone(search_cache.get(db, platform, "dadfit", 10, 0, t0 + 1))
                    self.assertIsNone(search_cache.get(db, platform, "dadfit", 10, 0, t0 - 1))
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
