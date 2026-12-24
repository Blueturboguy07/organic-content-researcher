"""Tests for CLI subcommands (formats, account-diff, brief) and HTTP JSON API endpoints."""
from __future__ import annotations

import tests._safe_env  # noqa: F401

import ast
import contextlib
import http.client
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

from researcher import __main__ as cli_mod
from researcher import app as app_mod
from researcher import business_brief
from researcher import db as D
from researcher import edit_styles, format_reader, refresh
from researcher import formats as formats_mod
from tests import _page as P
from tests import test_evidence as pool

_NOW_TS = int(time.time())
_DAY = 86400

_MOCK_SITE_HTML = """<!doctype html>
<html>
<head>
  <title>Publik | One-Time Mac Software Marketplace</title>
  <meta name="description" content="Own indie Mac productivity apps from $2.99 one-time. Stop paying monthly software subscriptions.">
</head>
<body>
  <h1>Stop paying monthly rent for software subscriptions</h1>
  <h2>Own Mac productivity tools forever starting at $2.99</h2>
  <p>Tired of recurring SaaS bills, bloated monthly subscriptions, and overpriced creator tools?
  Switch to lightweight desktop apps you buy once and own forever.</p>
  <p>Built for indie hackers, founders, and macOS power users who want fast software without subscription fatigue.</p>
</body>
</html>
"""


def _seed_test_db(db_path: str) -> None:
    prev = D.DB_PATH
    D.DB_PATH = db_path
    try:
        conn = D.connect()
        try:
            conn.execute(
                "INSERT INTO runs(id, started_at, finished_at, status, stats) VALUES(1, ?, ?, 'pass', '{}')",
                (_NOW_TS - 3600, _NOW_TS - 3500),
            )
            # Creator @buildwithsam: 4 winning screen-UI walkthrough reels (>=50K)
            # + 5 dead talking-head control reels (<12K) for a clear 4/4 vs 0/5 contrast.
            viral_specs = [
                (
                    "ig:sam_v1",
                    "Stop paying monthly software subscriptions for Mac productivity tools",
                    "Screen recording walkthrough of an indie desktop Mac app you own forever.",
                    185_000,
                    3,
                    24.0,
                ),
                (
                    "ig:sam_v2",
                    "Stop paying monthly fees for overpriced Mac productivity tools",
                    "Screen recording walkthrough of a lightweight Mac menu bar app you buy once.",
                    142_000,
                    6,
                    26.0,
                ),
                (
                    "ig:sam_v3",
                    "Stop paying monthly subscriptions for bloated desktop software on Mac",
                    "Screen recording walkthrough of a fast offline macOS productivity utility.",
                    118_000,
                    9,
                    22.0,
                ),
                (
                    "ig:sam_v4",
                    "Stop paying monthly rent for creator desktop software on your Mac",
                    "Screen recording walkthrough of a clean one-time purchase Mac software setup.",
                    96_000,
                    12,
                    25.0,
                ),
            ]
            for iid, title, text, views, age_days, dur in viral_specs:
                pub_ts = _NOW_TS - age_days * _DAY
                D.upsert_item(
                    conn,
                    1,
                    {
                        "id": iid,
                        "kind": "video",
                        "platform": "instagram",
                        "url": f"https://www.instagram.com/reel/{iid.split(':')[1]}/",
                        "title": title,
                        "text": text,
                        "author": "@buildwithsam",
                        "author_followers": 9_400,
                        "published_at": pub_ts,
                        "duration": dur,
                        "extra": {"thumb": f"https://cdn.example.com/{iid.split(':')[1]}.jpg"},
                        "metrics": {"views": views, "likes": views // 20, "comments": 120},
                        "fetched_at": _NOW_TS - 600,
                    },
                )
                desc_payload = {
                    "visual": "screen recording or app demo",
                    "format_visual": "screen recording or app demo",
                    "hook_quote": title,
                    "what_happens": text,
                    "speaker_on_camera": False,
                    "has_screen_ui": True,
                    "hook_type": "contrarian callout",
                }
                conn.execute(
                    "INSERT OR REPLACE INTO descriptions(item_id, data, model, frames, created_at) VALUES(?,?,?,?,?)",
                    (iid, json.dumps(desc_payload), "test-vlm", 4, _NOW_TS - 600),
                )

            control_specs = [
                ("ig:sam_c1", "Morning coffee walk before opening my laptop", 6_200, 4, 62.0),
                ("ig:sam_c2", "Random thoughts on staying motivated this week", 4_800, 7, 58.0),
                ("ig:sam_c3", "Desk tour from my apartment window today", 7_100, 10, 64.0),
                ("ig:sam_c4", "Unpacking my weekend travel backpack slowly", 3_900, 13, 71.0),
                ("ig:sam_c5", "Late night reflection after finishing emails", 5_400, 16, 66.0),
            ]
            for iid, title, views, age_days, dur in control_specs:
                pub_ts = _NOW_TS - age_days * _DAY
                D.upsert_item(
                    conn,
                    1,
                    {
                        "id": iid,
                        "kind": "video",
                        "platform": "instagram",
                        "url": f"https://www.instagram.com/reel/{iid.split(':')[1]}/",
                        "title": title,
                        "text": title,
                        "author": "@buildwithsam",
                        "author_followers": 9_400,
                        "published_at": pub_ts,
                        "duration": dur,
                        "extra": {"thumb": f"https://cdn.example.com/{iid.split(':')[1]}.jpg"},
                        "metrics": {"views": views, "likes": views // 25, "comments": 15},
                        "fetched_at": _NOW_TS - 600,
                    },
                )
                desc_payload = {
                    "visual": "talking head",
                    "format_visual": "talking head",
                    "hook_quote": title,
                    "what_happens": title,
                    "speaker_on_camera": True,
                    "has_screen_ui": False,
                    "hook_type": "story start",
                }
                conn.execute(
                    "INSERT OR REPLACE INTO descriptions(item_id, data, model, frames, created_at) VALUES(?,?,?,?,?)",
                    (iid, json.dumps(desc_payload), "test-vlm", 4, _NOW_TS - 600),
                )

            conn.commit()
        finally:
            conn.close()
    finally:
        D.DB_PATH = prev


def _mock_fetch_pages(url: str, **kwargs) -> list[dict]:
    return [business_brief.parse_html_page(_MOCK_SITE_HTML, url)]


class PurityAndIsolationTests(unittest.TestCase):
    def test_owned_files_use_pure_python_stdlib_only(self):
        owned = (
            ("researcher", "__main__.py"),
            ("researcher", "app.py"),
            ("tests", "test_cli_and_api.py"),
        )
        allowed_local = {"researcher", "tests"}
        for rel in owned:
            path = os.path.join(tests._safe_env.ROOT, *rel)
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
                if rel[0] == "tests" and mod in allowed_local:
                    continue
                self.assertIn(
                    mod,
                    sys.stdlib_module_names,
                    f"Non-stdlib import {mod!r} found in {'/'.join(rel)}",
                )

    def test_owned_files_have_zero_banned_terms(self):
        banned = (
            "".join(("v", "y", "r", "a")),
            "".join(("editor", "_", "blue", "print")),
            "".join(("editor", "_", "con", "text")),
            "".join(("creator", "_", "coach", "ing")),
        )
        owned = (
            ("researcher", "__main__.py"),
            ("researcher", "app.py"),
            ("tests", "test_cli_and_api.py"),
        )
        for rel in owned:
            path = os.path.join(tests._safe_env.ROOT, *rel)
            with open(path, "r", encoding="utf-8") as fh:
                low = fh.read().lower()
            for term in banned:
                self.assertNotIn(term, low, f"Banned term found in {'/'.join(rel)}")


class CliCommandsTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._td.name, "store.sqlite")
        _seed_test_db(self.db_path)

    def tearDown(self):
        self._td.cleanup()

    def _run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with mock.patch.object(D, "DB_PATH", self.db_path), mock.patch.object(sys, "argv", ["researcher"] + argv):
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                rc = cli_mod.main()
        return rc, out_buf.getvalue(), err_buf.getvalue()

    def test_usage_string_lists_new_commands(self):
        rc, out, _ = self._run_main(["unknown-cmd"])
        self.assertEqual(rc, 2)
        listed = out[out.index("[") + 1:out.index("]")].split("|")
        self.assertEqual(len(listed), len(set(listed)))
        self.assertLessEqual({"formats", "account-diff", "brief", "discover", "edit-probe", "edit-styles", "match-edit", "refresh"}, set(listed))

    def test_every_new_command_explains_itself(self):
        for cmd in ("discover", "edit-probe", "edit-styles", "match-edit", "refresh", "formats"):
            rc, out, err = self._run_main([cmd, "--help"])
            self.assertEqual(rc, 0, cmd)
            self.assertIn(cmd, out)
            self.assertNotIn("[run|", out)  # its own help, not the list of commands
            rc, _, err = self._run_main([cmd, "--no-such-option"])
            self.assertEqual(rc, 2, cmd)
            self.assertIn("--no-such-option", err)

    def test_refresh_then_match_edit(self):
        """The two steps of the README: write everything, then ask for an edit for 90 seconds of raw footage."""
        now, out_dir = int(time.time()), os.path.join(self._td.name, "site")
        with mock.patch.object(D, "DB_PATH", self.db_path):
            db = D.connect()
            try:
                for i in range(3):
                    P.store_video(db, f"tt:new{i}", f"maker{i}", 1 + i, 90_000 + i, "3 mistakes killing your savings", now=now)
                P.store_video(db, "tt:old", "maker9", 22, 9_000_000, "3 mistakes killing your savings", now=now)
                db.commit()
            finally:
                db.close()
        with mock.patch.object(refresh.thumbs, "cache", return_value=0):
            rc, out, err = self._run_main(["refresh", "--days", "60", "--out-dir", out_dir])
            self.assertEqual(rc, 0, err)
            for days in ("0", "-3", "nan"):
                self.assertEqual(self._run_main(["refresh", "--days", days, "--out-dir", out_dir])[0], 2, days)
        self.assertIn("niche-research.html", out)
        for name in ("formats.json", "edit_styles.json", "recent_videos.json", "windows.json", "niche-research.html"):
            with open(os.path.join(out_dir, name), encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("tt:new0", text, name)
            self.assertNotIn("tt:old", text, name)
            if name in ("formats.json", "edit_styles.json", "recent_videos.json"):
                self.assertEqual(json.loads(text)["max_age_days"], 21, name)  # 60 was asked, 21 was used
        styles = os.path.join(out_dir, "edit_styles.json")
        rc, out, err = self._run_main(["match-edit", "--footage", "talking_head_selfie", "--seconds", "90", "--styles", styles, "--json"])
        self.assertEqual(rc, 0, err)
        got = json.loads(out)
        self.assertEqual({r["id"] for m in got["matches"] for r in m["references"]}, {"tt:new0", "tt:new1", "tt:new2"})
        self.assertEqual({m["plan"]["target_seconds"] for m in got["matches"]}, {30})

    def test_cli_formats_writes_json_and_prints_summary_table(self):
        out_json = os.path.join(self._td.name, "out", "formats.json")
        rc, out, err = self._run_main(["formats", "--days", "30", "--min-views", "50000", "--out", out_json])
        self.assertEqual(rc, 0, msg=err)
        self.assertTrue(os.path.isfile(out_json))
        with open(out_json, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(doc["schema"], formats_mod.SCHEMA)
        self.assertGreaterEqual(len(doc["formats"]), 1)
        first = doc["formats"][0]
        self.assertIn("account_diff", first)
        header, row = next(x for x in out.splitlines() if "RANK" in x), next(x for x in out.splitlines() if x.endswith(first["format_label"]))
        for column in ("RANK", "STEADY", "SATURATION", "HITS", "MEDIAN", "MODE", "PLATFORMS", "FORMAT"):
            self.assertIn(column, header)
        # One creator with four hits proves nothing, so there is no rank and no crowding number
        self.assertEqual((first["evidence"]["status"], first["opportunity_score"], first["saturation"]["level"]), ("unproven", None, "unproven"))
        self.assertEqual(row.split()[:4], ["-", f"{first['consistency_score']:.1f}", "unproven", f"{first['winning_episodes_50k']}/{first['episode_count']}"])
        self.assertIn(first["repeatability_mode"], row)

    def test_cli_formats_table_shows_a_rank_only_for_a_proven_format(self):
        """A store with a library: "a" hits and misses, "b" was only seen to hit, "c" never hits."""
        items = pool.group("a", [(3, 1)] * 6) + pool.group("b", [(3, 0)] * 6) + pool.group("c", [(0, 5)] * 12)
        for it in items:
            it["published_at"] += int(time.time()) - pool.NOW
        with mock.patch.object(D, "DB_PATH", os.path.join(self._td.name, "library.sqlite")):
            db = D.connect()
            try:
                pool.seed_store(db, items)
                format_reader.save(db, {it["id"]: pool.reading_of(it) for it in items}, "test")
                db.executemany("INSERT INTO format_library VALUES(?,?,?)", [(k, json.dumps(pool.structure(k)), _NOW_TS) for k in "abc"])
                db.executemany("INSERT INTO format_assignments VALUES(?,?,?)", [(it["id"], it["structure"]["key"], _NOW_TS) for it in items])
                db.commit()
            finally:
                db.close()
            self.db_path = D.DB_PATH
            out_json = os.path.join(self._td.name, "library.json")
            rc, out, err = self._run_main(["formats", "--no-diff", "--out", out_json])
        self.assertEqual(rc, 0, msg=err)
        with open(out_json, encoding="utf-8") as fh:
            a, b = json.load(fh)["formats"]
        self.assertEqual([(f["format_key"], f["evidence"]["status"]) for f in (a, b)], [("structure|a", "proven"), ("structure|b", "unproven")])
        rows = [x for x in out.splitlines() if x.endswith(("Format a", "Format b", "Format c"))]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].split()[:5], [f"{a['opportunity_score']:.1f}", f"{a['consistency_score']:.1f}", a["saturation"]["level"], f"{a['saturation']['score']:.0f}", "18/24"])
        self.assertEqual(rows[1].split()[:4], ["-", f"{b['consistency_score']:.1f}", "unproven", "18/18"])

    def test_cli_formats_no_diff_skips_account_diff(self):
        out_json = os.path.join(self._td.name, "formats_nodiff.json")
        rc, out, err = self._run_main(["formats", "--no-diff", "--out", out_json])
        self.assertEqual(rc, 0, msg=err)
        with open(out_json, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertGreaterEqual(len(doc["formats"]), 1)
        self.assertNotIn("account_diff", doc["formats"][0])
        self.assertIn("Discovered", out)

    def test_cli_account_diff_human_and_json_modes(self):
        rc, out, err = self._run_main(["account-diff", "instagram", "buildwithsam", "--min-views", "50000"])
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("Verdict:", out)
        self.assertIn("Bucket contrasts:", out)
        self.assertIn("4/4", out)
        self.assertIn("0/5", out)
        self.assertIn("Takeaways:", out)

        rc_auto, out_auto, err_auto = self._run_main(
            ["account-diff", "instagram", "buildwithsam", "--min-views", "50000", "--json"]
        )
        self.assertEqual(rc_auto, 0, msg=err_auto)
        auto_payload = json.loads(out_auto)
        detected_key = auto_payload["target_format_key"]
        self.assertTrue(detected_key)

        rc_j, out_j, err_j = self._run_main(
            [
                "account-diff",
                "instagram",
                "buildwithsam",
                "--format",
                detected_key,
                "--min-views",
                "50000",
                "--json",
            ]
        )
        self.assertEqual(rc_j, 0, msg=err_j)
        payload = json.loads(out_j)
        self.assertEqual(payload["schema"], "account_diff/1")
        self.assertEqual(payload["author"], "buildwithsam")
        self.assertEqual(payload["target_format_key"], detected_key)
        self.assertEqual(payload["summary"]["viral_count"], 4)
        self.assertEqual(payload["summary"]["other_count"], 5)
        self.assertTrue(payload["takeaways"])

    def test_cli_brief_with_mocked_fetch_writes_out_and_prints_sections(self):
        formats_json = os.path.join(self._td.name, "formats.json")
        rc_f, _, _ = self._run_main(["formats", "--no-diff", "--out", formats_json])
        self.assertEqual(rc_f, 0)

        brief_json = os.path.join(self._td.name, "brief.json")
        with mock.patch.object(business_brief, "fetch_website_pages", side_effect=_mock_fetch_pages) as m_fetch:
            rc, out, err = self._run_main(
                [
                    "brief",
                    "https://publikhq.com",
                    "--platform",
                    "instagram",
                    "--formats",
                    formats_json,
                    "--out",
                    brief_json,
                ]
            )
        self.assertEqual(rc, 0, msg=err)
        m_fetch.assert_called_once()
        self.assertTrue(os.path.isfile(brief_json))
        with open(brief_json, encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(saved["schema"], "business_format_matches/1")
        self.assertEqual(saved["brief"]["category"], "software_marketplace")
        self.assertGreaterEqual(len(saved["matched_formats"]), 1)

        self.assertIn("Category: software_marketplace", out)
        self.assertIn("Pain points:", out)
        self.assertIn("IG hashtags:", out)
        self.assertIn("UGC seed angles:", out)
        self.assertIn("Matched formats (", out)


class HttpApiTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.out_dir = os.path.join(self._td.name, "out")
        os.makedirs(self.out_dir, exist_ok=True)
        self.db_path = os.path.join(self._td.name, "store.sqlite")
        _seed_test_db(self.db_path)

        # Write a real formats/1 doc into out_dir for matching tests
        prev = D.DB_PATH
        D.DB_PATH = self.db_path
        try:
            conn = D.connect()
            try:
                fdoc = formats_mod.discover_formats_from_db(conn, max_age_days=30, min_views=50000)
            finally:
                conn.close()
        finally:
            D.DB_PATH = prev
        self.formats_path = os.path.join(self.out_dir, "formats.json")
        with open(self.formats_path, "w", encoding="utf-8") as fh:
            json.dump(fdoc, fh)

        self._db_patch = mock.patch.object(D, "DB_PATH", self.db_path)
        self._out_patch = mock.patch.object(app_mod, "OUT", self.out_dir)
        self._db_patch.start()
        self._out_patch.start()

        self.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            lambda *a, **kw: app_mod.Handler(*a, directory=self.out_dir, **kw),
        )
        self.port = self.server.server_address[1]
        self._prev_port = app_mod.Handler.port
        app_mod.Handler.port = self.port
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        app_mod.Handler.port = self._prev_port
        self.server.shutdown()
        self.server.server_close()
        self._out_patch.stop()
        self._db_patch.stop()
        self._td.cleanup()

    def _get_json(self, path: str) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_api_account_diff_200_and_400_validation(self):
        status, body = self._get_json("/api/account-diff?platform=instagram&author=buildwithsam")
        self.assertEqual(status, 200)
        self.assertEqual(body["schema"], "account_diff/1")
        self.assertEqual(body["author"], "buildwithsam")
        self.assertEqual(body["platform"], "instagram")
        self.assertEqual(body["summary"]["viral_count"], 4)
        self.assertEqual(body["summary"]["other_count"], 5)
        self.assertTrue(body["one_line_verdict"])
        self.assertTrue(body["bucket_contrasts"])
        self.assertTrue(body["takeaways"])

        detected_key = body["target_format_key"]
        self.assertTrue(detected_key)
        status_f, body_f = self._get_json(
            "/api/account-diff?platform=instagram&author=buildwithsam&format="
            + urllib.parse.quote(detected_key)
        )
        self.assertEqual(status_f, 200)
        self.assertEqual(body_f["target_format_key"], detected_key)
        self.assertEqual(body_f["summary"]["viral_count"], 4)

        for bad_path in (
            "/api/account-diff",
            "/api/account-diff?platform=instagram",
            "/api/account-diff?author=buildwithsam",
            "/api/account-diff?platform=&author=buildwithsam",
        ):
            code, err_body = self._get_json(bad_path)
            self.assertEqual(code, 400, msg=f"Expected 400 for {bad_path}")
            self.assertIn("error", err_body)

    def test_api_business_brief_200_mocked_and_400_invalid_url(self):
        q = urllib.parse.urlencode({"url": "https://publikhq.com", "platform": "instagram"})
        with mock.patch.object(business_brief, "fetch_website_pages", side_effect=_mock_fetch_pages) as m_fetch:
            status, body = self._get_json(f"/api/business-brief?{q}")
        self.assertEqual(status, 200)
        m_fetch.assert_called_once()
        self.assertEqual(body["schema"], "business_format_matches/1")
        self.assertEqual(body["brief"]["category"], "software_marketplace")
        self.assertGreaterEqual(len(body["matched_formats"]), 1)

        # Fallback to empty formats/1 when out/formats.json is absent
        os.remove(self.formats_path)
        with mock.patch.object(business_brief, "fetch_website_pages", side_effect=_mock_fetch_pages):
            status_empty, body_empty = self._get_json(f"/api/business-brief?{q}")
        self.assertEqual(status_empty, 200)
        self.assertEqual(body_empty["matched_formats"], [])
        self.assertEqual(body_empty["brief"]["category"], "software_marketplace")

        for bad_path in (
            "/api/business-brief",
            "/api/business-brief?url=",
            "/api/business-brief?url=ftp://example.com",
            "/api/business-brief?url=example.com",
            "/api/business-brief?url=http://",
        ):
            code, err_body = self._get_json(bad_path)
            self.assertEqual(code, 400, msg=f"Expected 400 for {bad_path}")
            self.assertIn("error", err_body)

    def test_existing_endpoints_preserved(self):
        status_fmt, body_fmt = self._get_json("/api/formats")
        self.assertEqual(status_fmt, 200)
        self.assertIn("summary", body_fmt)
        self.assertIn("formats", body_fmt)

        status_np, body_np = self._get_json("/api/niche-packs")
        self.assertEqual(status_np, 200)
        self.assertIn("packs", body_np)

        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/niche-research.html", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn("Organic Research", resp.read().decode("utf-8"))



class ResearchApiTests(unittest.TestCase):
    """The page and its API on the files that refresh wrote, over real HTTP."""

    TOPICS = ("3 mistakes killing your savings", "How to set up a home studio tutorial")

    @classmethod
    def setUpClass(cls):
        cls.now = int(time.time())
        cls._td = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._td.cleanup)
        for target, name, value in ((D, "DB_PATH", os.path.join(cls._td.name, "store.sqlite")), (app_mod, "OUT", os.path.join(cls._td.name, "out"))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            cls.addClassCleanup(patch.stop)
        db = D.connect()
        cls.addClassCleanup(db.close)
        for i in range(24):
            P.store_video(db, f"tt:{i}", f"maker{i % 7}", 0.4 + i * 0.95, 60_000 + 9_000 * i, cls.TOPICS[i % 2], now=cls.now,
                          visual="talking head" if i % 3 else "screen recording or app demo", captions="word_by_word" if i % 4 else "headline_only")
        db.commit()
        refresh.build(db, app_mod.OUT, now_ts=cls.now, copy_thumbs=False)
        cls.items = formats_mod.load_items_from_db(db)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **kw: app_mod.Handler(*a, directory=app_mod.OUT, **kw))
        cls.port = server.server_address[1]
        port = mock.patch.object(app_mod.Handler, "port", cls.port)
        port.start()
        cls.addClassCleanup(port.stop)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)

    def get(self, path, host=None):
        """(status, headers, body). JSON bodies must be strict JSON, because a browser reads them."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path, headers={"Host": host or f"127.0.0.1:{self.port}"})
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
        finally:
            conn.close()
        if "json" in resp.headers["content-type"]:
            def refuse(x):
                raise AssertionError(f"{path} answered {x}, which is not JSON")
            raw = json.loads(raw, parse_constant=refuse)
        return resp.status, resp.headers, raw

    @contextlib.contextmanager
    def files(self, change):
        """The same server on changed output files."""
        with tempfile.TemporaryDirectory() as out:
            for name in os.listdir(app_mod.OUT):
                with open(os.path.join(app_mod.OUT, name), encoding="utf-8") as fh:
                    text = fh.read()
                text = change(name, text)
                if text is not None:
                    with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
                        fh.write(text)
            with mock.patch.object(app_mod, "OUT", out):
                yield

    def ids(self, doc):
        return {r["id"] for r in doc["references"]}

    def test_each_window_is_the_answer_of_the_engines(self):
        sizes = set()
        for days in (3, 7, 14, 21):
            status, _, body = self.get(f"/api/formats?days={days}")
            want = formats_mod.discover_formats(self.items, now_ts=self.now, max_age_days=days)["formats"]
            self.assertEqual(status, 200)
            key = lambda f: (f["format_id"], f["median_views"], f["creator_count"], f["saturation"]["videos"], [e["id"] for e in f["examples"]])
            self.assertEqual([key(f) for f in body["formats"]], [key(f) for f in want])
            self.assertEqual(body["formats_doc"]["formats"], body["formats"])
            self.assertEqual((body["summary"]["format_count"], body["summary"]["max_age_days"]), (len(want), days))
            status, _, body = self.get(f"/api/edit-styles?days={days}")
            want = edit_styles.build(self.items, now_ts=self.now, max_age_days=days)
            self.assertEqual((status, body["schema"], body["max_age_days"]), (200, "edit_styles/1", days))
            self.assertEqual(self.ids(body), self.ids(want))
            self.assertEqual([(s["style_id"], s["creator_count"], s["mechanics"]) for s in body["styles"]], [(s["style_id"], s["creator_count"], s["mechanics"]) for s in want["styles"]])
            sizes.add(len(body["references"]))
        self.assertEqual(len(sizes), 4)

    def test_no_days_means_14(self):
        for path, parts in (("/api/formats", ("summary", "formats")), ("/api/edit-styles", ("max_age_days", "styles", "references"))):
            plain, fourteen = self.get(path)[2], self.get(path + "?days=14")[2]
            for part in parts:
                self.assertTrue(plain[part])
                self.assertEqual(plain[part], fourteen[part])

    def test_any_other_window_is_refused(self):
        for days in ("0", "-3", "1", "5", "15", "30", "60", "014", "14.0", "3.5", "nan", "inf", "abc", "14,21", "1e1", "%C2%B3"):
            for path in (f"/api/formats?days={days}", f"/api/edit-styles?days={days}", f"/api/edit-match?footage=interview&days={days}"):
                status, _, body = self.get(path)
                self.assertEqual(status, 400, path)
                self.assertIn("days", body["error"])

    def test_without_windows_json_a_preset_still_shows_nothing_older(self):
        by_id = {i["id"]: (self.now - i["published_at"]) / 86400 for i in self.items}
        with self.files(lambda name, text: None if name == "windows.json" else text):
            for days in (3, 7, 14, 21):
                fdoc, edoc = self.get(f"/api/formats?days={days}")[2], self.get(f"/api/edit-styles?days={days}")[2]
                shown = {e["id"] for f in fdoc["formats"] for e in f["examples"]} | self.ids(edoc)
                self.assertTrue(shown)
                self.assertLessEqual(max(by_id[i] for i in shown), days)
                self.assertEqual(self.ids(edoc), {i for i in self.ids(self.get("/api/edit-styles")[2]) if by_id[i] <= days})

    def test_old_files_never_show_old_videos(self):
        """Files of two weeks ago. Every date in them is 14 days older, so only the first week of them may still be shown."""
        def older(name, text):
            if not name.endswith(".json"):
                return text
            def walk(x):
                if isinstance(x, dict):
                    return {k: v - 14 * 86400 if k in ("published_at", "newest_published_at", "generated_at") else walk(v) for k, v in x.items()}
                return [walk(v) for v in x] if isinstance(x, list) else x
            return json.dumps(walk(json.loads(text)))
        real = {i["id"]: (self.now - i["published_at"]) / 86400 for i in self.items}
        with self.files(older):
            for days in (3, 7, 14, 21):
                left = {i for i, a in real.items() if a + 14 <= days}
                fdoc, edoc = self.get(f"/api/formats?days={days}")[2], self.get(f"/api/edit-styles?days={days}")[2]
                self.assertLessEqual({e["id"] for f in fdoc["formats"] for e in f["examples"]}, left)
                self.assertEqual(self.ids(edoc), left)
                match = self.get(f"/api/edit-match?footage=talking_head_selfie&days={days}")[2]
                for r in [r for m in match["matches"] for r in m["references"]]:
                    self.assertAlmostEqual(r["age_days"], real[r["id"]] + 14, delta=0.06)  # the age today, RC3
                self.assertLessEqual({r["id"] for m in match["matches"] for r in m["references"]}, left)
                self.assertEqual(bool(match["matches"]), days == 21)
            self.assertEqual(self.get("/api/niche-packs")[2]["packs"], [])
            self.assertEqual(self.get("/api/formats")[2]["formats"], [])

    def test_edit_match_answers_for_the_footage(self):
        q = urllib.parse.urlencode({"footage": "screen_demo", "seconds": 12, "about": "an app & my money", "speech": 0, "k": 1, "days": 7})
        status, _, body = self.get("/api/edit-match?" + q)
        self.assertEqual((status, body["schema"], body["status"], body["footage"], body["about"], body["seconds"]), (200, "edit_match/1", "ok", "screen_demo", "an app & my money", 12))
        self.assertEqual(len(body["matches"]), 1)
        self.assertEqual(body["matches"][0]["fit"], "exact")
        self.assertLessEqual(body["matches"][0]["plan"]["target_seconds"], 12)
        doc = self.get("/api/edit-styles?days=7")[2]
        self.assertLessEqual({r["id"] for r in body["matches"][0]["references"]}, {r["id"] for r in doc["references"] if r["footage"] == "screen_demo"})
        said = self.get("/api/edit-match?" + urllib.parse.urlencode({"about": "me talking to camera about budgeting"}))[2]
        self.assertEqual((said["status"], said["footage"], said["inferred"]), ("ok", "talking_head_selfie", True))
        for path in ("/api/edit-match", "/api/edit-match?about=something+nice"):
            status, _, ask = self.get(path)
            self.assertEqual((status, ask["status"], ask["matches"]), (200, "need_footage_type", []))

    def test_edit_match_speech_and_k_are_used(self):
        def match(**kw):
            return self.get("/api/edit-match?" + urllib.parse.urlencode({"footage": "talking_head_selfie", "days": 21, **kw}))[2]["matches"]
        doc = self.get("/api/edit-styles?days=21")[2]
        want = lambda speech, k: [(m["style_id"], m["fit"]) for m in edit_styles.match(doc, footage="talking_head_selfie", has_speech=speech, now_ts=time.time(), k=k)["matches"]]
        self.assertGreater(len(want(None, 10)), 1)
        self.assertNotEqual(match(speech=0, k=10)[0]["score"], match(speech=1, k=10)[0]["score"])
        for speech in (0, 1):
            self.assertEqual([(m["style_id"], m["fit"]) for m in match(speech=speech, k=10)], want(bool(speech), 10))
        self.assertEqual([len(match(k=k)) for k in (1, 2)], [1, 2])

    def test_edit_match_refuses_bad_values(self):
        for bad in ("footage=drone", "footage=Interview", "seconds=0", "seconds=-5", "seconds=abc", "seconds=nan", "seconds=inf", "seconds=1e999", "speech=2", "speech=yes", "speech=-1", "k=abc", "k=2.5", "days=5"):
            query = bad if bad.startswith("footage") else "footage=interview&" + bad
            status, _, body = self.get("/api/edit-match?" + query)
            self.assertEqual(status, 400, bad)
            self.assertTrue(body["error"])

    def test_a_foreign_page_cannot_read_the_api(self):
        paths = ("/api/formats", "/api/formats?days=14", "/api/edit-styles", "/api/edit-match?footage=interview", "/api/niche-packs", "/api/account-diff?platform=tiktok&author=maker1",
                 "/api/business-brief?url=https://example.com", "/api/state", "/api/log", "/api/nothing")
        for path in paths:
            for host in ("evil.example", f"evil.example:{self.port}", "127.0.0.1", f"127.0.0.1:{self.port}.evil.example", f"localhost.evil.example:{self.port}", f"127.0.0.1:{self.port + 1}"):
                status, _, body = self.get(path, host)
                self.assertEqual((status, set(body)), (403, {"error"}), (path, host))
        for path in paths[:5]:
            self.assertEqual(self.get(path, f"localhost:{self.port}")[0], 200)

    def test_pages(self):
        for path, word in (("/", "Organic Research"), ("/setup", "Organic content researcher"), ("/niche-research.html", "Organic Research")):
            status, headers, body = self.get(path)
            self.assertEqual((status, headers["content-type"], headers["cache-control"]), (200, "text/html; charset=utf-8", "no-store"))
            self.assertIn(word, body)
        import re  # UI20: the folder has windows.json. The page holds the time it was made, which may differ by a second.
        root, page = (re.sub(r"\b1[6-9]\d{8}(\.\d+)?\b", "TIME", self.get(p)[2]) for p in ("/", "/niche-research.html"))
        self.assertEqual(root, page)

    def test_nothing_refreshed_yet(self):
        with self.files(lambda name, text: None):
            for path in ("/api/formats", "/api/formats?days=7"):
                status, _, body = self.get(path)
                self.assertEqual((status, body["formats"], body["summary"]["format_count"]), (200, [], 0))
            for path in ("/api/edit-styles", "/api/edit-styles?days=7"):
                status, _, body = self.get(path)
                self.assertEqual((status, body["schema"], body["styles"], body["references"]), (200, "edit_styles/1", [], []))
            status, _, body = self.get("/api/edit-match?footage=interview")
            self.assertEqual((status, body["status"], body["matches"]), (200, "no_match", []))
            self.assertEqual(self.get("/api/niche-packs")[2]["packs"], [])
            self.assertEqual(self.get("/niche-research.html")[0], 200)

    @P.needs_node
    def test_the_page_and_the_server_together(self):
        """Open the served page, look at 7 days, describe the footage, open the first clip."""
        site = f"http://127.0.0.1:{self.port}"
        steps = [P.look(), P.click("view", "edit"), P.click("days", 7), {"do": "fill", "field": "q-about", "value": "me talking to camera about saving"}, {"do": "fill", "field": "q-sec", "value": "90"},
                 {"do": "submit"}, P.look(), {"do": "click", "sel": '#results [data-act="video"]'}, P.look(), P.click("close", sel='#drawer [data-act="close"]'),
                 {"do": "fill", "field": "q-about", "value": "a nice clip"}, {"do": "submit"}, P.look()]
        html = self.get("/niche-research.html")[2]
        film, match, clip, asked = P.open_page(html, *steps, url=site + "/niche-research.html", server=site, now=time.time())
        self.assertEqual([f["id"] for f in film["formats"]], [f["format_id"] for f in self.get("/api/formats?days=14")[2]["formats"]])
        for days in (3, 21):
            snap = P.open_page(html, P.click("days", days), P.look(), now=time.time())[0]
            self.assertEqual([f["id"] for f in snap["formats"]], [f["format_id"] for f in self.get(f"/api/formats?days={days}")[2]["formats"]])
        doc = self.get("/api/edit-styles?days=7")[2]
        talking = {r["id"]: r for r in doc["references"] if r["footage"] == "talking_head_selfie"}
        self.assertTrue(match["videos"])
        self.assertLessEqual(set(match["videos"]), set(talking))
        self.assertIn("from your 90 seconds", match["results"])
        self.assertEqual(clip["focus"]["href"], talking[match["videos"][0]]["url"])
        self.assertIn("Which kind of footage", asked["results"])
        self.assertIn("hot-now", film["hidden"])
        with self.files(lambda name, text: text):
            with open(os.path.join(app_mod.OUT, "hot-now.html"), "w", encoding="utf-8") as fh:
                fh.write("<!doctype html>")
            self.assertNotIn("hot-now", P.open_page(self.get("/niche-research.html")[2], P.look(), now=time.time())[0]["hidden"])  # UI11


if __name__ == "__main__":
    unittest.main()
