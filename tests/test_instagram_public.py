"""Unit tests for researcher.providers.instagram_public (zero-key public Instagram Reel ingestor)."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import ast
import datetime
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from researcher import db as D  # noqa: E402
from researcher.providers import instagram_public as igp  # noqa: E402


def _make_memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(D.SCHEMA)
    return conn


class _NoNetworkTestCase(unittest.TestCase):
    def setUp(self):
        self._sock_patch = mock.patch.object(
            socket,
            "create_connection",
            side_effect=AssertionError("network access is forbidden in unit tests"),
        )
        self._sock_patch.start()

    def tearDown(self):
        self._sock_patch.stop()


class PurityAndIsolationTests(unittest.TestCase):
    def test_pure_python_stdlib_only_ast_check(self):
        src_path = os.path.join(ROOT, "researcher", "providers", "instagram_public.py")
        with open(src_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=src_path)

        imported_top_level: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_top_level.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    imported_top_level.add(node.module.split(".")[0])

        self.assertTrue(imported_top_level, "Expected stdlib imports in instagram_public.py")
        for mod in imported_top_level:
            self.assertIn(
                mod,
                sys.stdlib_module_names,
                f"Non-stdlib import detected in instagram_public.py: {mod!r}",
            )

    def test_zero_banned_terms_and_em_dashes(self):
        banned = (
            "".join(("v", "y", "r", "a")),
            "".join(("editor", "_", "blue", "print")),
            "".join(("editor", "_", "con", "text")),
            "".join(("creator", "_", "coach", "ing")),
        )
        owned_files = (
            os.path.join("researcher", "providers", "instagram_public.py"),
            os.path.join("tests", "test_instagram_public.py"),
        )
        for rel in owned_files:
            full = os.path.join(ROOT, rel)
            with open(full, "r", encoding="utf-8") as fh:
                content = fh.read()
            low = content.lower()
            for term in banned:
                self.assertNotIn(term, low, f"Forbidden term {term!r} found in {rel}")
            self.assertNotIn("\u2014", content, f"Em dash found in {rel}")


class ShortcodeAndBinaryDiscoveryTests(_NoNetworkTestCase):
    def test_extract_shortcode_variants(self):
        cases = [
            ("https://www.instagram.com/reel/DDx123AbC_/", "DDx123AbC_"),
            ("https://instagram.com/reel/C9-abc123", "C9-abc123"),
            ("https://m.instagram.com/reels/XyZ_987654/?igsh=abc&utm_source=ig", "XyZ_987654"),
            ("https://www.instagram.com/p/PostCode_42/", "PostCode_42"),
            ("https://www.instagram.com/founder_sara/reel/UserReel99/?hl=en", "UserReel99"),
            ("instagram.com/reel/NoScheme77/", "NoScheme77"),
            ("/reel/BarePath11/", "BarePath11"),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(igp.extract_shortcode(url), expected)

    def test_extract_shortcode_rejects_invalid_and_non_instagram_urls(self):
        bad_urls = [
            "",
            "   ",
            "not-a-url",
            "https://www.instagram.com/founder_sara/",
            "https://www.instagram.com/explore/tags/saas/",
            "https://example.com/reel/FakeCode123/",
            "https://www.tiktok.com/@creator/video/7400000000000",
            "https://youtube.com/shorts/abc123xyz",
            "ftp://instagram.com/reel/BadScheme1/",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                self.assertIsNone(igp.extract_shortcode(url))

    def test_find_ytdlp_prefers_which_then_executable_sibling(self):
        with mock.patch.object(shutil, "which", return_value="/usr/local/bin/yt-dlp"):
            self.assertEqual(igp.find_ytdlp(), "/usr/local/bin/yt-dlp")

        tmp = tempfile.mkdtemp(prefix="igp_bin_")
        try:
            fake_py = os.path.join(tmp, "python")
            fake_ytdlp = os.path.join(tmp, "yt-dlp")
            with open(fake_py, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            with open(fake_ytdlp, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(fake_ytdlp, 0o755)

            with (
                mock.patch.object(shutil, "which", return_value=None),
                mock.patch.object(sys, "executable", fake_py),
            ):
                self.assertEqual(igp.find_ytdlp(), fake_ytdlp)

            os.remove(fake_ytdlp)
            with (
                mock.patch.object(shutil, "which", return_value=None),
                mock.patch.object(sys, "executable", fake_py),
            ):
                self.assertIsNone(igp.find_ytdlp())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class NormalizeYtdlpReelTests(_NoNetworkTestCase):
    def test_normalize_timestamp_views_and_author_followers_preservation(self):
        ts = int(datetime.datetime(2026, 12, 18, 15, 30, 0, tzinfo=datetime.timezone.utc).timestamp())
        raw = {
            "id": "DDxFresh01",
            "webpage_url": "https://www.instagram.com/reel/DDxFresh01/",
            "url": "https://scontent.cdninstagram.com/v/direct_stream.mp4?token=abc",
            "title": "Video by founder_sara",
            "description": "3 hooks that doubled our organic trial signups this week #growth",
            "channel": "@founder_sara",
            "uploader": "Sara Founder",
            "timestamp": ts,
            "duration": 29.4,
            "thumbnail": "https://scontent.cdninstagram.com/thumb_fresh01.jpg",
            "view_count": 148500,
            "like_count": 6420,
            "comment_count": 194,
        }

        item = igp.normalize_ytdlp_reel(raw, author_followers=18_200)
        self.assertIsNotNone(item)
        self.assertEqual(item["id"], "ig:DDxFresh01")
        self.assertEqual(item["kind"], "video")
        self.assertEqual(item["platform"], "instagram")
        self.assertEqual(item["url"], "https://www.instagram.com/reel/DDxFresh01/")
        self.assertEqual(item["title"], raw["description"][:120])
        self.assertEqual(item["text"], raw["description"])
        self.assertEqual(item["author"], "founder_sara")
        self.assertEqual(item["author_followers"], 18_200)
        self.assertEqual(item["published_at"], ts)
        self.assertEqual(item["duration"], 29.4)
        self.assertEqual(
            item["extra"],
            {
                "thumb": "https://scontent.cdninstagram.com/thumb_fresh01.jpg",
                "found_by": "instagram_public:yt-dlp",
            },
        )
        self.assertEqual(
            item["metrics"],
            {
                "views": 148500,
                "likes": 6420,
                "comments": 194,
                "shares": None,
                "saves": None,
            },
        )

    def test_normalize_upload_date_fallback_and_fallback_url(self):
        raw = {
            "title": "Why 90% of B2B demos lose buyers in 5 seconds",
            "description": "",
            "uploader_id": "b2b_builder",
            "upload_date": "20261210",
            "duration": 42,
            "thumbnails": [
                {"url": "https://cdn.example/small.jpg"},
                {"url": "https://cdn.example/large.jpg"},
            ],
            "play_count": 41200,
            "like_count": 1200,
            "comment_count": 55,
            "channel_follower_count": 9500,
        }
        expected_ts = int(datetime.datetime(2026, 12, 10, 0, 0, 0, tzinfo=datetime.timezone.utc).timestamp())

        item = igp.normalize_ytdlp_reel(
            raw,
            fallback_url="https://www.instagram.com/p/FallbackCode88/",
        )
        self.assertIsNotNone(item)
        self.assertEqual(item["id"], "ig:FallbackCode88")
        self.assertEqual(item["url"], "https://www.instagram.com/p/FallbackCode88/")
        self.assertEqual(item["published_at"], expected_ts)
        self.assertEqual(item["author"], "b2b_builder")
        self.assertEqual(item["author_followers"], 9500)
        self.assertEqual(item["metrics"]["views"], 41200)
        self.assertEqual(item["extra"]["thumb"], "https://cdn.example/large.jpg")
        self.assertEqual(item["extra"]["found_by"], "instagram_public:yt-dlp")

    def test_normalize_rejects_non_dict_or_missing_shortcode(self):
        self.assertIsNone(igp.normalize_ytdlp_reel("not-a-dict"))  # type: ignore[arg-type]
        self.assertIsNone(igp.normalize_ytdlp_reel({"title": "Missing ID"}))


class FetchAndIngestTests(_NoNetworkTestCase):
    def test_fetch_instagram_reel_url_invokes_ytdlp_safely_without_shell(self):
        ts = int(datetime.datetime(2026, 12, 20, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        payload = {
            "id": "SafeSubproc1",
            "webpage_url": "https://www.instagram.com/reel/SafeSubproc1/",
            "description": "Ship daily demos",
            "channel": "demo_maker",
            "timestamp": ts,
            "duration": 18,
            "thumbnail": "https://cdn.example/t1.jpg",
            "view_count": 77000,
            "like_count": 3100,
            "comment_count": 88,
        }
        completed = subprocess.CompletedProcess(
            args=["yt-dlp"],
            returncode=0,
            stdout=json.dumps(payload),
            stderr="",
        )

        with mock.patch.object(subprocess, "run", return_value=completed) as run_mock:
            item = igp.fetch_instagram_reel_url(
                "https://www.instagram.com/reel/SafeSubproc1/",
                ytdlp_bin="/opt/bin/yt-dlp",
                timeout=15,
                author_followers=5400,
            )

        self.assertIsNotNone(item)
        self.assertEqual(item["id"], "ig:SafeSubproc1")
        self.assertEqual(item["author_followers"], 5400)
        self.assertEqual(item["metrics"]["views"], 77000)

        run_mock.assert_called_once()
        cmd = run_mock.call_args.args[0]
        kwargs = run_mock.call_args.kwargs
        self.assertEqual(
            cmd,
            [
                "/opt/bin/yt-dlp",
                "--no-warnings",
                "--dump-single-json",
                "--skip-download",
                "https://www.instagram.com/reel/SafeSubproc1/",
            ],
        )
        self.assertIs(kwargs.get("shell"), False)
        self.assertEqual(kwargs.get("timeout"), 15)

    def test_fetch_returns_none_on_error_timeout_missing_binary_or_bad_url(self):
        with mock.patch.object(subprocess, "run") as run_mock:
            self.assertIsNone(igp.fetch_instagram_reel_url("https://example.com/reel/Bad1/"))
            run_mock.assert_not_called()

        with mock.patch.object(igp, "find_ytdlp", return_value=None):
            self.assertIsNone(igp.fetch_instagram_reel_url("https://www.instagram.com/reel/NoBin1/"))

        with mock.patch.object(
            subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["yt-dlp"], timeout=5),
        ):
            self.assertIsNone(
                igp.fetch_instagram_reel_url(
                    "https://www.instagram.com/reel/TimedOut1/",
                    ytdlp_bin="/opt/bin/yt-dlp",
                    timeout=5,
                )
            )

        bad_proc = subprocess.CompletedProcess(args=["yt-dlp"], returncode=1, stdout="", stderr="404")
        with mock.patch.object(subprocess, "run", return_value=bad_proc):
            self.assertIsNone(
                igp.fetch_instagram_reel_url(
                    "https://www.instagram.com/reel/Failed1/",
                    ytdlp_bin="/opt/bin/yt-dlp",
                )
            )

    def test_ingest_deduplicates_filters_recency_and_persists_to_sqlite(self):
        now_ts = int(datetime.datetime(2026, 12, 22, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        aug_ts = int(datetime.datetime(2026, 8, 24, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())  # 120d old

        fresh_5d_raw = {
            "id": "FreshFive5",
            "webpage_url": "https://www.instagram.com/reel/FreshFive5/",
            "description": "Fresh 5-day reel",
            "channel": "creator_fresh",
            "timestamp": now_ts - 5 * 86400,
            "duration": 22.0,
            "thumbnail": "https://cdn.example/fresh5.jpg",
            "view_count": 120000,
            "like_count": 4800,
            "comment_count": 130,
        }
        boundary_30d_raw = {
            "id": "Bound30d",
            "webpage_url": "https://www.instagram.com/reel/Bound30d/",
            "description": "Exact 30-day boundary reel",
            "channel": "creator_bound",
            "timestamp": now_ts - 30 * 86400,
            "duration": 15.0,
            "thumbnail": "https://cdn.example/bound30.jpg",
            "view_count": 55000,
            "like_count": 2100,
            "comment_count": 40,
        }
        stale_august_120d_raw = {
            "id": "AugStale120",
            "webpage_url": "https://www.instagram.com/reel/AugStale120/",
            "description": "Stale August reel (120 days old)",
            "channel": "creator_old",
            "timestamp": aug_ts,
            "duration": 31.0,
            "thumbnail": "https://cdn.example/aug120.jpg",
            "view_count": 890000,
            "like_count": 42000,
            "comment_count": 900,
        }

        raw_by_code = {
            "FreshFive5": fresh_5d_raw,
            "Bound30d": boundary_30d_raw,
            "AugStale120": stale_august_120d_raw,
        }
        fetch_calls: list[str] = []

        def fake_fetcher(url: str, author_followers: int | None = None):
            fetch_calls.append(url)
            sc = igp.extract_shortcode(url)
            raw = raw_by_code.get(sc or "")
            if raw is None:
                return None
            return igp.normalize_ytdlp_reel(raw, fallback_url=url, author_followers=author_followers)

        urls = [
            "https://www.instagram.com/reel/FreshFive5/",
            "https://instagram.com/reel/FreshFive5/?igsh=duplicate_param",  # duplicate shortcode
            "https://www.instagram.com/reel/Bound30d/",
            "https://www.instagram.com/reel/AugStale120/",
            "https://www.instagram.com/reel/Broken404/",
        ]

        conn = _make_memory_db()
        try:
            report = igp.ingest_instagram_reel_urls(
                conn,
                urls,
                run_id=7,
                max_age_days=30,
                now_ts=now_ts,
                author_followers_map={
                    "@creator_fresh": 11_400,
                    "Bound30d": 6_200,
                },
                fetcher=fake_fetcher,
            )

            # Duplicate URL for FreshFive5 must only be fetched once
            self.assertEqual(len(fetch_calls), 4)
            self.assertEqual(report["ingested"], 2)
            self.assertEqual(report["rejected_stale"], 1)
            self.assertEqual(report["failed"], 1)
            self.assertEqual([it["id"] for it in report["items"]], ["ig:FreshFive5", "ig:Bound30d"])

            # Verify SQLite persistence in items and snapshots tables
            rows = conn.execute("SELECT * FROM items ORDER BY id").fetchall()
            self.assertEqual(len(rows), 2)
            by_id = {r["id"]: r for r in rows}

            self.assertIn("ig:FreshFive5", by_id)
            self.assertIn("ig:Bound30d", by_id)
            self.assertNotIn("ig:AugStale120", by_id)

            fresh_row = by_id["ig:FreshFive5"]
            self.assertEqual(fresh_row["platform"], "instagram")
            self.assertEqual(fresh_row["kind"], "video")
            self.assertEqual(fresh_row["author"], "creator_fresh")
            self.assertEqual(fresh_row["author_followers"], 11_400)
            self.assertEqual(fresh_row["last_run"], 7)
            self.assertEqual(json.loads(fresh_row["extra"])["found_by"], "instagram_public:yt-dlp")

            bound_row = by_id["ig:Bound30d"]
            self.assertEqual(bound_row["author_followers"], 6_200)

            snap = conn.execute(
                "SELECT views, likes, comments, shares, saves FROM snapshots WHERE item_id=? AND run_id=?",
                ("ig:FreshFive5", 7),
            ).fetchone()
            self.assertIsNotNone(snap)
            self.assertEqual(snap["views"], 120000)
            self.assertEqual(snap["likes"], 4800)
            self.assertEqual(snap["comments"], 130)
            self.assertIsNone(snap["shares"])
            self.assertIsNone(snap["saves"])
        finally:
            conn.close()

    def test_ingest_accepts_simple_one_arg_fetcher_and_disabling_max_age(self):
        now_ts = int(datetime.datetime(2026, 12, 22, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        aug_ts = int(datetime.datetime(2026, 8, 24, 12, 0, 0, tzinfo=datetime.timezone.utc).timestamp())
        old_item = igp.normalize_ytdlp_reel(
            {
                "id": "OldKept1",
                "webpage_url": "https://www.instagram.com/reel/OldKept1/",
                "description": "Kept when max_age_days=None",
                "channel": "archive_creator",
                "timestamp": aug_ts,
                "view_count": 30000,
            }
        )

        conn = _make_memory_db()
        try:
            report = igp.ingest_instagram_reel_urls(
                conn,
                ["https://www.instagram.com/reel/OldKept1/"],
                run_id=1,
                max_age_days=None,
                now_ts=now_ts,
                author_followers_map={"archive_creator": 2500},
                fetcher=lambda _url: old_item,
            )
            self.assertEqual(report["ingested"], 1)
            self.assertEqual(report["rejected_stale"], 0)
            self.assertEqual(report["failed"], 0)
            self.assertEqual(report["items"][0]["author_followers"], 2500)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
