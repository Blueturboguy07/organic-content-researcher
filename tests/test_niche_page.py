"""Unit tests for researcher.niche_page and researcher.app format discovery routes."""
from __future__ import annotations

import tests._safe_env  # noqa: F401

import datetime
import http.server
import json
import os
import re
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

from researcher import app as app_mod
from researcher import niche_page
from tests import _page as P


def _iso(now: float, age_days: float) -> str:
    """Upload time as the files hold it, age_days before now."""
    return datetime.datetime.fromtimestamp(now - age_days * 86400, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sample_pack(now: float = P.NOW) -> dict:
    return {
        "schema": "references/1",
        "niche": "startup founders building in public",
        "status": "ok",
        "why": "1 strong 50K+ breakout reference",
        "rejected": {"excluded_format:skit": 4, "below_relevance": 6},
        "references": [
            {
                "id": "yt:abc12345678",
                "rank": 1,
                "platform": "youtube",
                "url": "https://www.youtube.com/shorts/abc12345678",
                "author": "@micro_builder",
                "title": "How I automated weekly founder updates in 20 seconds",
                "published_at": _iso(now, 5),
                "age_days": 5,
                "duration_seconds": 28,
                "content_type": "product_demo",
                "demo_submode": "workflow_automation",
                "format_verified_by": "vlm",
                "verification_reason": "VLM visual CLI workflow demo",
                "numbers": {
                    "views": 128000,
                    "outlier": 9.6,
                    "author_followers": 7800,
                    "views_to_followers": 16.41,
                    "creator_size_tier": "nano",
                    "small_creator_breakout": True,
                    "breakout_score": 9.1,
                },
                "confidence": {"value": 0.84, "level": "high", "limited_by": ""},
                "reason": {"why_it_works": "128,000 views from a 7,800-follower nano creator (16.4x followers)."},
                "why_viral": {
                    "schema": "why_viral/1",
                    "archetype_analysis": {
                        "archetype": "product_demo",
                        "submode": "workflow_automation",
                        "scale_ranker_score": 0.782,
                        "predicted_viral_rank": 1,
                        "small_creator_breakout": True,
                        "top_drivers": [{"feature": "has_visual_proof_cue", "contribution": 0.142}],
                    },
                    "hook_score": {"score": 82.0, "spoken_seconds": 2.4},
                    "scorecard": {"total": 88, "fix_first": "Tighten outro by 2s"},
                    "breakdown": {
                        "concept": "Live CLI workflow automation proof",
                        "viral_driver": "Immediate finished-output flash in first 0.5s",
                        "hook": {
                            "audio": "I replaced 3 hours of updates with one script.",
                            "visual": "Finished dashboard output shown at 0.4s",
                            "on_screen_text": "3 hrs -> 20 sec",
                        },
                        "beats": [{"t": 0, "what": "Flash finished output"}],
                        "borrow": "Open directly on finished artifact before setup",
                    },
                },
            }
        ],
    }


def _sample_formats_doc(now: float = P.NOW) -> dict:
    return {
        "schema": "formats/1",
        "generated_at": _iso(now, 0),
        "max_age_days": 21,
        "min_views": 50000,
        "formats": [
            {
                "id": "fmt_series_01",
                "evidence": P.evidence_of(hits=5, checked=6, creators=1, hit_creators=1),  # one creator never proves a format (EV4)
                "format_label": "Finished Artifact in 0.4s -> 3-Step Terminal Build",
                "mode": "single_creator_series",
                "archetype": "product_demo",
                "platforms": ["youtube", "tiktok"],
                "consistency": {
                    "score": 88,
                    "hit_rate": 0.833,
                    "hits_over_50k": 5,
                    "total_episodes": 6,
                    "median_views": 185000,
                    "p25_views": 110000,
                    "p75_views": 290000,
                    "creator_count": 1,
                    "newest_age_days": 4,
                },
                "blueprint": {
                    "hook_template": "Show finished output at 0.4s, then 'Here is how I automated X in 20 seconds'",
                    "visual_structure": "0-2s final artifact -> 2-12s live screen recording -> 12-24s time-saved proof",
                    "beats": ["Flash the finished dashboard", "Run the script live", "Say how long it took before"],
                    "payoff": "The dashboard fills itself",
                    "why_it_repeats": "Zero-fluff visual proof converts cold feeds without relying on creator fame.",
                },
                "episodes": [
                    {
                        "id": "yt:ep100000001",
                        "platform": "youtube",
                        "url": "https://www.youtube.com/shorts/ep100000001",
                        "author": "@micro_builder",
                        "title": "Day 14 automating investor updates in 20 seconds",
                        "published_at": _iso(now, 4),
                        "age_days": 4,
                        "views": 215000,
                        "author_followers": 12400,
                        "views_to_followers": 17.34,
                        "format_verified_by": "vlm",
                        "verification_reason": "VLM visual screen proof",
                    },
                    {
                        "id": "tt:ep100000002",
                        "platform": "tiktok",
                        "url": "https://www.tiktok.com/@micro_builder/video/100000002",
                        "author": "@micro_builder",
                        "title": "Day 11 automating release notes in 15 seconds",
                        "published_at": _iso(now, 8),
                        "age_days": 8,
                        "views": 185000,
                        "author_followers": 12100,
                        "views_to_followers": 15.29,
                        "format_verified_by": "vlm",
                        "verification_reason": "VLM visual screen proof",
                    },
                    {
                        "id": "yt:ep100000003",
                        "platform": "youtube",
                        "url": "https://www.youtube.com/shorts/ep100000003",
                        "author": "@micro_builder",
                        "title": "Day 8 automating CRM cleanup in 25 seconds",
                        "published_at": _iso(now, 11),
                        "age_days": 11,
                        "views": 112000,
                        "author_followers": 11500,
                        "views_to_followers": 9.74,
                        "format_verified_by": "text",
                        "verification_reason": "Text workflow cue match",
                    },
                ],
            },
            {
                "id": "fmt_cross_02",
                "format_label": "Desk-Walk Contrarian Founder Myth Bust",
                "creator_count": 4,
                "mode": "cross_creator_format",
                "archetype": "talking_head",
                "platforms": ["instagram", "tiktok"],
                "consistency": {
                    "score": 82,
                    "hit_rate": 0.8,
                    "hits_over_50k": 4,
                    "total_episodes": 5,
                    "median_views": 142000,
                    "p25_views": 92000,
                    "p75_views": 220000,
                    "creator_count": 4,
                    "newest_age_days": 6,
                },
                "blueprint": {
                    "hook_template": "Stop doing [popular habit] if you have under 10K users.",
                    "visual_structure": "0-3s walking direct-to-camera thesis -> 3-20s concrete numbers -> 20-35s one actionable swap",
                    "why_it_repeats": "Multiple unrelated small founders hit 90K-220K with identical pacing and direct-camera framing.",
                },
                "episodes": [
                    {
                        "id": "ig:ep200000001",
                        "platform": "instagram",
                        "url": "https://www.instagram.com/reel/ep200000001/",
                        "author": "@ship_daily",
                        "title": "Stop running paid ads before 50 organic posts",
                        "published_at": _iso(now, 6),
                        "age_days": 6,
                        "views": 168000,
                        "author_followers": 8900,
                        "views_to_followers": 18.88,
                        "format_verified_by": "vlm",
                        "verification_reason": "VLM visual talking head",
                    },
                    {
                        "id": "tt:ep200000002",
                        "platform": "tiktok",
                        "url": "https://www.tiktok.com/@indie_ops/video/200000002",
                        "author": "@indie_ops",
                        "title": "Stop rewriting your landing page every week",
                        "published_at": _iso(now, 10),
                        "age_days": 10,
                        "views": 142000,
                        "author_followers": 6400,
                        "views_to_followers": 22.19,
                        "format_verified_by": "vlm",
                        "verification_reason": "VLM visual talking head",
                    },
                    {
                        "id": "ig:ep200000003",
                        "platform": "instagram",
                        "url": "https://www.instagram.com/reel/ep200000003/",
                        "author": "@solo_saas",
                        "title": "Stop building features nobody asked for",
                        "published_at": _iso(now, 13),
                        "age_days": 13,
                        "views": 96000,
                        "author_followers": 5100,
                        "views_to_followers": 18.82,
                        "format_verified_by": "vlm",
                        "verification_reason": "VLM visual talking head",
                    },
                ],
            },
        ],
    }


def _assert_deslopifier_compliant(tc: unittest.TestCase, html: str) -> None:
    # Deslopifier Rule 10: zero em dashes
    tc.assertNotIn("\u2014", html)
    # Deslopifier Rule 5: zero !important and zero inline style= attributes
    tc.assertNotIn("!important", html)
    tc.assertIsNone(re.search(r'\sstyle="', html))
    tc.assertIsNone(re.search(r"\sstyle='", html))
    # Deslopifier Rule 1: square button radius token + 2px max chip radius
    tc.assertIn("--btn-radius:0px", html)
    tc.assertIn("--chip-radius:0px", html)
    # Deslopifier Rule 2: prefers-reduced-motion defined
    tc.assertIn("prefers-reduced-motion", html)
    # Deslopifier Rule 3: 3-tier gel button classes + zero CDN + zero emojis
    for cls in (".btn-pri", ".btn-sec", ".btn-ghost"):
        tc.assertIn(cls, html)
    tc.assertNotIn("<script src=", html)
    tc.assertNotIn('<link rel="stylesheet"', html)
    tc.assertIsNone(re.search(r"https?://(?:cdn\.|fonts\.googleapis|unpkg\.com|cdn\.jsdelivr)", html))
    tc.assertIsNone(re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", html))
    # Extract CSS block and verify tokens-only + no viewport height units + interaction rules
    style_match = re.search(r"<style>(.*?)</style>", html, re.S)
    tc.assertIsNotNone(style_match)
    css = style_match.group(1)
    tc.assertNotIn("100vh", css)
    tc.assertIsNone(re.search(r"\b\d+vh\b", css))
    for rpx in re.findall(r"border-radius\s*:\s*(\d+)px", css):
        tc.assertLessEqual(int(rpx), 2)
    css_without_roots = re.sub(r":root(?:\[data-theme=\"dark\"\])?\{[^}]*\}", "", css)
    tc.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", css_without_roots))
    # Interaction rules: scale(1.02) + edge trace, :active scale(0.99), :focus-visible, zero color change
    tc.assertIn("transform:scale(1.02)", css)
    tc.assertIn("outline:1px solid var(--line-strong)", css)
    tc.assertIn("transform:scale(0.99)", css)
    tc.assertIn(":focus-visible", css)
    for state_block in re.findall(r":(?:hover|active|focus(?:-visible)?)[^{]*\{([^}]*)\}", css):
        tc.assertIsNone(re.search(r"\b(?:color|background|background-color)\s*:", state_block))
    # Verify every static and JS-rendered button/btn link contains an inline SVG glyph
    for m in re.finditer(r"<(?:button|a\s+class=\"btn[^\"]*\")[^>]*>(.*?)</(?:button|a)>", html, re.S):
        tc.assertIn("<svg", m.group(1))


def _assert_page_compliant(tc: unittest.TestCase, html: str) -> None:
    """Every visual rule on the source of the page, its script included.

    The script takes its icons from a table (ICON.film), so a button in the script source has no "<svg" next to it. The
    icon rule for those buttons is checked on the buttons that the script really draws, in test_every_screen_follows_the_visual_rules.
    """
    head, script, tail = re.fullmatch(r"(?s)(.*<script>)(.*)(</script>.*)", html).groups()
    script = script.replace("<button", "<drawn-button").replace('<a class="btn', '<drawn-a class="btn')
    _assert_deslopifier_compliant(tc, head + script + tail)


class TestNichePage(unittest.TestCase):
    def test_summarize_packs_counts_50k_breakouts_archetypes_and_excluded(self):
        summary = niche_page.summarize_packs([_sample_pack()])
        self.assertEqual(summary["pack_count"], 1)
        self.assertEqual(summary["total_references"], 1)
        self.assertEqual(summary["over_50k_views"], 1)
        self.assertEqual(summary["over_100k_views"], 1)
        self.assertEqual(summary["small_creator_breakouts"], 1)
        self.assertEqual(summary["median_vtf"], 16.4)
        self.assertEqual(summary["median_followers"], 7800)
        self.assertEqual(summary["excluded_filtered"], 4)
        self.assertEqual(summary["archetype_counts"]["product_demo"], 1)

    def test_summarize_formats_counts_modes_consistency_and_freshness(self):
        summary = niche_page.summarize_formats(_sample_formats_doc())
        self.assertEqual(summary["format_count"], 2)
        self.assertEqual(summary["single_creator_series_count"], 1)
        self.assertEqual(summary["cross_creator_format_count"], 1)
        self.assertEqual(summary["total_episodes"], 6)
        self.assertEqual(summary["avg_consistency_score"], 85.0)
        self.assertAlmostEqual(summary["avg_hit_rate"], 81.7, places=1)
        self.assertEqual(summary["freshest_age_days"], 4.0)
        self.assertEqual(summary["max_age_days"], 21)
        self.assertEqual(summary["archetype_counts"]["product_demo"], 1)
        self.assertEqual(summary["archetype_counts"]["talking_head"], 1)
        # Backwards-compatible when formats_doc is None
        empty = niche_page.summarize_formats(None)
        self.assertEqual(empty["format_count"], 0)
        self.assertIsNone(empty["avg_consistency_score"])

    def test_build_and_write_niche_html_backwards_compatible_without_formats(self):
        pack = _sample_pack()
        pack["references"][0]["title"] = "</script><script>alert(1)</script>"
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "niche-research.html")
            written = niche_page.write_niche_page([pack], out_path)
            self.assertEqual(written, out_path)
            with open(out_path, encoding="utf8") as fh:
                html = fh.read()
            self.assertIn("Organic Research", html)
            self.assertNotIn("</script><script>alert(1)</script>", html)
            self.assertIn("\\u003c/script\\u003e", html)
            _assert_page_compliant(self, html)

    def test_build_niche_html_with_formats_doc_is_safe_and_passes_deslopifier(self):
        formats_doc = _sample_formats_doc()
        formats_doc["formats"][0]["format_label"] = "Safe Label </script><script>x()</script>"
        html = niche_page.build_niche_html([_sample_pack()], formats_doc=formats_doc)
        self.assertNotIn("</script><script>x()</script>", html)
        self.assertIn("\\u003c/script\\u003e", html)
        _assert_page_compliant(self, html)

    @P.needs_node
    def test_workspace_shows_formats_windows_and_modes(self):
        """The page as a person sees it: jobs, window buttons, format cards with their numbers, and the two mode filters."""
        html = niche_page.build_niche_html([_sample_pack()], formats_doc=_sample_formats_doc())
        mode = lambda v: {"do": "choose", "key": "mode", "value": v}
        film, series, cross, all_21, drawer, videos = P.open_page(
            html, P.look(), mode("series"), P.look(), mode("cross"), P.look(), mode("all"), P.click("days", 21), P.look(),
            P.click("format", nth=0), P.look(), P.click("view", "videos"), P.look())
        self.assertEqual([v["text"].split(" ")[0:2] for v in film["views"]], [["Film", "Format"], ["Edit", "Style"], ["Recent", "Videos"]])
        self.assertEqual([(d["days"], d["on"]) for d in film["days"]], [("3", False), ("7", False), ("14", True), ("21", False)])
        self.assertEqual(film["count"], ["2 formats"])
        first, second = film["formats"]
        # One creator is no proof, and nobody checked the misses of the other one.
        self.assertEqual([(s["heading"], len(s["formats"])) for s in film["sections"] if s["formats"]], [("Not proven yet", 2)])
        self.assertIn("only 6 videos were checked", first["text"])
        self.assertIn("the misses were not checked", second["text"])
        self.assertIn("Product Demo", first["text"])
        self.assertIn("Finished Artifact in 0.4s", first["text"])
        self.assertIn("Show finished output at 0.4s, then", first["text"])
        self.assertIn("185K", first["terms"].values())  # the median of its hits
        self.assertIn("Talking Head", second["text"])
        self.assertIn("Stop doing [popular habit]", second["text"])
        self.assertIn("142K", second["terms"].values())
        self.assertIn("4", second["terms"].values())  # creators
        # Creator Series and Cross-Creator
        self.assertIn("Creator Series", film["bar"])
        self.assertIn("Cross-Creator", film["bar"])
        self.assertEqual([[f["id"] for f in x["formats"]] for x in (series, cross)], [[first["id"]], [second["id"]]])
        # All six videos, the newest age included, and the structure to shoot
        self.assertEqual({i for f in all_21["formats"] for i in f["videos"]},
                         {"yt:ep100000001", "tt:ep100000002", "yt:ep100000003", "ig:ep200000001", "tt:ep200000002", "ig:ep200000003"})
        self.assertIn("4d ago", all_21["formats"][0]["text"])
        self.assertIn("0-2s final artifact", drawer["drawer"]["text"])
        self.assertEqual(drawer["drawer"]["numbered"], [["Flash the finished dashboard", "Run the script live", "Say how long it took before"]])
        self.assertIn("The dashboard fills itself", drawer["drawer"]["text"])
        self.assertEqual([a["source"] for a in drawer["drawer"]["links"]], ["yt:ep100000001", "tt:ep100000002", "yt:ep100000003"])
        # The breakout of the pack is a recent video with its views
        self.assertIn("yt:abc12345678", videos["videos"])
        self.assertIn("128K", videos["results"])
        self.assertEqual(videos["count"], ["7 videos"])

    @P.needs_node
    def test_every_screen_follows_the_visual_rules(self):
        """The same rules on what the script draws. Each kind of control must have been on one of the screens."""
        doc, vids = _sample_formats_doc(), [P.video("tt:a"), P.video("tt:b", url="javascript:x"), P.video("yt:c", platform="youtube", title="Plan \u2014 then film", footage="desk_vlog")]
        doc["formats"].append(P.film_format("mine", vids))
        styles = [P.edit_style("one", "talking_head_selfie", vids[:2]), P.edit_style("two", "desk_vlog", vids[2:])]
        html = niche_page.build_niche_html([_sample_pack()], formats_doc=doc, edit_doc=P.edit_doc(styles, vids))
        steps = [P.look(True), P.click("search-more"), P.look(True), P.click("close"), P.click("format", "fmt_cross_02"), P.look(True), P.click("close"), P.click("format", "mine"), P.look(True), P.click("video", "tt:a", **{"in": "#drawer"}), P.look(True), P.click("view", "videos"), P.look(True),
                 P.click("video", "tt:b"), P.look(True), P.click("view", "edit"), P.look(True), P.click("footage", "talking_head_selfie"), P.look(True),
                 P.click("footage", "interview"), P.look(True), P.click("footage", "screen_demo"), P.look(True), P.click("theme"), P.look(True)]
        empty = P.open_page(niche_page.build_niche_html([]), *[s for v in P.VIEWS for s in (P.click("view", v), P.look(True))])
        drawn = set()
        for snap in P.open_page(html, *steps) + empty:
            screen = re.sub(r"(?s)<script>.*?</script>", "", snap["html"])
            _assert_deslopifier_compliant(self, screen)
            drawn |= set(re.findall(r'data-act="([\w-]+)"', screen))
        self.assertEqual(drawn, {"view", "topic", "days", "footage", "format", "video", "search-more", "apply-refine", "back", "close", "reset", "go-edit", "go-style", "theme", "copy"})

    def test_load_packs_and_formats_from_dir(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "founder.json"), "w", encoding="utf8") as fh:
                json.dump(_sample_pack(), fh)
            with open(os.path.join(td, "formats.json"), "w", encoding="utf8") as fh:
                json.dump(_sample_formats_doc(), fh)
            with open(os.path.join(td, "ignored.json"), "w", encoding="utf8") as fh:
                json.dump({"schema": "other/1"}, fh)
            packs = niche_page.load_packs_from_dir(td)
            self.assertEqual(len(packs), 1)
            self.assertEqual(packs[0]["niche"], "startup founders building in public")
            loaded_formats = niche_page.load_formats_from_dir(td)
            self.assertIsNotNone(loaded_formats)
            self.assertEqual(loaded_formats["schema"], "formats/1")
            self.assertEqual(len(loaded_formats["formats"]), 2)

    def test_load_formats_from_dir_returns_none_when_absent(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(niche_page.load_formats_from_dir(td))

    def test_app_exposes_api_formats_and_autoloads_formats_in_niche_research_html(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "founder.json"), "w", encoding="utf8") as fh:
                json.dump(_sample_pack(now), fh)
            with open(os.path.join(td, "formats.json"), "w", encoding="utf8") as fh:
                json.dump(_sample_formats_doc(now), fh)

            with mock.patch.object(app_mod, "OUT", td):
                server = http.server.ThreadingHTTPServer(
                    ("127.0.0.1", 0),
                    lambda *a, **kw: app_mod.Handler(*a, directory=td, **kw),
                )
                port = server.server_address[1]
                prev_port = app_mod.Handler.port
                app_mod.Handler.port = port
                t = threading.Thread(target=server.serve_forever, daemon=True)
                t.start()
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/formats", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        body = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(body["summary"]["format_count"], 2)
                        self.assertEqual(len(body["formats"]), 2)
                        self.assertEqual(body["formats_doc"]["schema"], "formats/1")

                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/niche-research.html", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        html = resp.read().decode("utf-8")
                        self.assertIn("fmt_series_01", html)
                        self.assertIn("fmt_cross_02", html)
                        _assert_page_compliant(self, html)
                    if P.NODE:
                        film = P.open_page(html, P.look(), now=time.time())[0]
                        self.assertEqual(film["count"], ["2 formats"])
                finally:
                    app_mod.Handler.port = prev_port
                    server.shutdown()
                    server.server_close()


if __name__ == "__main__":
    unittest.main()
