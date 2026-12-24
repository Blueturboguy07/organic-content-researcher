"""Unit tests for researcher.business_brief (Website Business Ingestion & Instagram-First UGC Format Matcher)."""
import ast
import gzip
import io
import os
import sys
import unittest
from unittest import mock
import urllib.error

_ENGINE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ENGINE_ROOT not in sys.path:
    sys.path.insert(0, _ENGINE_ROOT)

from tests import _safe_env  # noqa: F401
from researcher import business_brief, formats  # noqa: E402

# Fixed reference clock matching test_formats.py: 2026-12-21 12:00:00 UTC
NOW_TS = 1797854400
DAY = 86400


# ---------------------------------------------------------------------------
# Realistic offline HTML fixtures for all 5 showcase verticals (zero network)
# ---------------------------------------------------------------------------

PUBLIK_HOME_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>Publik | Own the software you use \u2014 No Subscriptions</title>
  <meta name="description" content="Publik is the software marketplace where indie apps cost $2.99 to $19 one-time purchase. Pay once, own forever, ditch software subscriptions." />
  <style>body { color: #111; } .hidden { display: none; }</style>
  <script>window.__BOOT__ = { secretNoise: "do_not_extract_script" };</script>
</head>
<body>
  <header>
    <nav>
      <a href="/pricing">Pricing</a>
      <a href="/about">About</a>
      <a href="/features">Features</a>
      <a href="https://external-tracker.example.com/pricing">External</a>
      <a href="/assets/logo.png">Logo</a>
      <a href="#top">Top</a>
      <a href="mailto:hello@publikhq.com">Email</a>
    </nav>
  </header>
  <main>
    <h1>Stop paying monthly rent for software subscriptions</h1>
    <h2>Buy indie desktop apps once and own them forever starting at $2.99</h2>
    <p>Discover curated Mac apps and productivity tools in one clean app marketplace with no subscription fees and instant downloads.</p>
    <noscript>Please enable JavaScript \u2014 noscript should be stripped</noscript>
  </main>
</body>
</html>"""

PUBLIK_PRICING_HTML = """<!doctype html>
<html>
<head>
  <title>Pricing \u2014 Publik</title>
  <meta name="description" content="Simple one-time purchase pricing starting at $2.99 with a free tier for creators." />
</head>
<body>
  <h1>Transparent one-time purchase pricing</h1>
  <p>Apps start at $2.99. Browse for free, pay once, zero recurring software subscriptions.</p>
</body>
</html>"""

PUBLIK_ABOUT_HTML = """<!doctype html>
<html>
<head><title>About \u2014 Publik</title></head>
<body>
  <h1>Built for indie software makers and users</h1>
  <p>We built Publik to end subscription fatigue and overpriced bloated software.</p>
</body>
</html>"""

INYO_HOME_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>Inyo \u2014 Real-life dating without swipe fatigue</title>
  <meta name="description" content="Meet verified singles in person for curated real-life dates. Free to join, skip endless swiping and ghosting." />
</head>
<body>
  <nav>
    <a href="/how-it-works">How it works</a>
    <a href="/safety">Safety</a>
  </nav>
  <h1>End swipe fatigue and go on real-life dates</h1>
  <h2>Curated IRL matchmaking for intentional dating with verified profiles</h2>
  <p>Tired of endless swiping, ghosting, and pen pals on Hinge or Tinder? Inyo sets up safe in-person first dates with verified singles near you. Join for free.</p>
</body>
</html>"""

INYO_SAFETY_HTML = """<!doctype html>
<html>
<head><title>Safety \u2014 Inyo</title></head>
<body>
  <h1>ID-verified profiles for safe first dates</h1>
  <p>Every member completes identity verification so you avoid fake profiles and unsafe dates.</p>
</body>
</html>"""

CALAI_HOME_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>Cal AI \u2014 Snap a photo, track calories and macros</title>
  <meta name="description" content="AI calorie tracker and food scanner. Snap a photo of your meal to log calories, protein, carbs, and macros automatically." />
</head>
<body>
  <nav><a href="/pricing">Pricing</a><a href="/features">Features</a></nav>
  <h1>Track calories and macros with just a photo</h1>
  <h2>Ditch manual calorie tracking and tedious food logging forever</h2>
  <p>Cal AI turns any meal photo into instant calorie and macro breakdowns so you stay in a calorie deficit for fat loss and weight loss without searching databases.</p>
  <p>Start with a 3-day free trial, then $9.99/mo or $29.99/yr.</p>
</body>
</html>"""

CURSOR_HOME_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>Cursor \u2014 The AI Code Editor</title>
  <meta name="description" content="Built to make software engineers extraordinarily productive. Cursor is the AI code editor with full codebase autocomplete and multi-file refactoring." />
</head>
<body>
  <nav><a href="/pricing">Pricing</a><a href="/features">Features</a></nav>
  <h1>The AI Code Editor built for software engineering</h1>
  <h2>Eliminate boilerplate coding and ship production code 3x faster</h2>
  <p>Refactor across your entire TypeScript and Python codebase, predict edits with tab completion, and fix bugs without context switching in your IDE.</p>
  <p>Free tier available. Pro plan is $20/mo per developer.</p>
</body>
</html>"""

WHOOP_HOME_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>WHOOP \u2014 Unlock Human Performance</title>
  <meta name="description" content="24/7 screenless fitness wearable tracking sleep performance, HRV, strain, and daily recovery score for athletes." />
</head>
<body>
  <nav><a href="/how-it-works">How it works</a><a href="/pricing">Membership</a></nav>
  <h1>Optimize recovery, sleep, and daily workout strain</h1>
  <h2>Stop guessing about poor recovery and overtraining</h2>
  <p>Track heart rate variability (HRV), resting heart rate, VO2 max, and sleep coach insights with a lightweight wrist strap built for athletes and runners.</p>
  <p>Try free for 30 days with a 30-day free trial, then $239/yr annual membership.</p>
</body>
</html>"""


class _FakeHTTPResponse:
    def __init__(self, body: bytes, final_url: str, status: int = 200, headers: dict | None = None):
        self._buf = io.BytesIO(body)
        self._final_url = final_url
        self.status = status
        self.code = status
        self.headers = _FakeHeaders(headers or {"Content-Type": "text/html; charset=utf-8"})

    def read(self, amt: int = -1) -> bytes:
        return self._buf.read(amt)

    def geturl(self) -> str:
        return self._final_url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeHeaders(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == key.lower():
                return v
        return default

    def get_content_charset(self):
        ct = self.get("Content-Type", "")
        if "charset=" in ct:
            return ct.split("charset=")[-1].split(";")[0].strip()
        return "utf-8"


def _make_item(
    iid: str,
    *,
    author: str,
    platform: str,
    title: str,
    text: str,
    visual: str,
    views: int = 130_000,
    followers: int = 15_000,
    age_days: int = 4,
    duration: float = 34.0,
) -> dict:
    return {
        "id": iid,
        "platform": platform,
        "url": f"https://example.com/{platform}/{iid}",
        "author": author,
        "title": title,
        "text": text,
        "visual": visual,
        "views": views,
        "author_followers": followers,
        "published_at": int(NOW_TS - age_days * DAY),
        "duration": duration,
        "thumbnail_url": f"https://cdn.example.com/{iid}.jpg",
    }


def _build_multi_niche_formats_doc() -> dict:
    """Create real formats/1 clusters via researcher.formats.discover_formats across multiple niches."""
    items = [
        # 1) Fitness home workout UGC routine (Instagram native)
        _make_item("fit1", author="maya_moves", platform="instagram",
                   title="20 min home workout 4 rounds no equipment abs and cardio",
                   text="Follow along 20 min full body home workout routine for fat loss and fitness",
                   visual="vlog or day in the life", views=180_000, age_days=2),
        _make_item("fit2", author="maya_moves", platform="instagram",
                   title="15 min morning home workout 3 rounds no equipment",
                   text="Guided HIIT workout routine for recovery cardio and athletic strength",
                   visual="vlog or day in the life", views=155_000, age_days=6),
        _make_item("fit3", author="coach_leo_fit", platform="instagram",
                   title="25 min full body workout 4 rounds dumbbell routine",
                   text="Follow along gym and home workout routine for stamina and abs",
                   visual="vlog or day in the life", views=140_000, age_days=9),
        # 2) Dating swipe-fatigue callout (Instagram native, VLM talking head)
        _make_item("dat1", author="claire_irl", platform="instagram",
                   title="Stop using swipe dating apps: truth about swipe fatigue for singles",
                   text="Why Hinge and Tinder cause ghosting and why meeting singles IRL fixes modern dating",
                   visual="talking head", views=165_000, age_days=3),
        _make_item("dat2", author="claire_irl", platform="instagram",
                   title="Stop wasting nights on dating apps: biggest myth about first date chemistry",
                   text="Real-life dates with verified singles beat endless texting and situationships",
                   visual="talking head", views=142_000, age_days=7),
        _make_item("dat3", author="alex_dates", platform="instagram",
                   title="Stop doing small talk on Hinge: hard truth about modern dating",
                   text="Ditch swipe fatigue and go on intentional IRL first dates",
                   visual="talking head", views=135_000, age_days=11),
        # 3) AI coding IDE step-by-step product demo (Instagram + YouTube)
        _make_item("dev1", author="dev_sam", platform="instagram",
                   title="How to refactor a TypeScript codebase in 30 seconds with AI code editor",
                   text="Step-by-step IDE autocomplete tutorial eliminating boilerplate coding for developers",
                   visual="screen recording or app demo", views=175_000, age_days=2),
        _make_item("dev2", author="dev_sam", platform="instagram",
                   title="How to debug a Python repo faster in your AI IDE walkthrough",
                   text="Software engineering guide with codebase context and tab completion",
                   visual="screen recording or app demo", views=150_000, age_days=5),
        _make_item("dev3", author="code_nina", platform="youtube",
                   title="Step-by-step tutorial: ship pull requests faster with AI coding",
                   text="Developer guide fixing bugs across multiple files without boilerplate",
                   visual="screen recording or app demo", views=160_000, age_days=8),
        # 4) Software marketplace no-subscriptions before/after UGC (Instagram native)
        _make_item("sw1", author="mac_tessa", platform="instagram",
                   title="Old way vs new way: replacing monthly software subscriptions with one-time apps",
                   text="Side-by-side comparison of recurring SaaS bills vs indie desktop apps you buy once",
                   visual="vlog or day in the life", views=150_000, age_days=3),
        _make_item("sw2", author="mac_tessa", platform="instagram",
                   title="Manual SaaS billing vs indie app marketplace one-time purchase",
                   text="Switched from recurring software subscriptions to Mac productivity tools I own",
                   visual="vlog or day in the life", views=132_000, age_days=6),
        _make_item("sw3", author="tool_omar", platform="instagram",
                   title="Cheap vs overpriced software: pay once apps replacing monthly tools",
                   text="Side-by-side comparison saving money on creator tools and desktop apps",
                   visual="vlog or day in the life", views=128_000, age_days=10),
    ]
    return formats.discover_formats(items, now_ts=NOW_TS)


class PurityAndIsolationTests(unittest.TestCase):
    def test_01_business_brief_uses_pure_python_stdlib_only(self):
        src_path = os.path.join(_safe_env.ROOT, "researcher", "business_brief.py")
        with open(src_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=src_path)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module:
                    imported.add(node.module.split(".")[0])
        self.assertTrue(imported, "Expected at least one stdlib import")
        for mod in imported:
            self.assertIn(mod, sys.stdlib_module_names, f"Non-stdlib import detected: {mod}")

    def test_02_strict_pr_isolation_zero_banned_terms(self):
        # Construct banned terms dynamically so neither production nor test files contain literals
        banned = (
            "".join(("v", "y", "r", "a")),
            "".join(("editor", "_", "blue", "print")),
            "".join(("editor", "_", "con", "text")),
            "".join(("creator", "_", "coach", "ing")),
        )
        for rel_path in (("researcher", "business_brief.py"), ("tests", "test_business_brief.py")):
            path = os.path.join(_safe_env.ROOT, *rel_path)
            with open(path, "r", encoding="utf-8") as fh:
                content = fh.read().lower()
            for term in banned:
                self.assertNotIn(term, content, f"Forbidden term found in {'/'.join(rel_path)}")


class WebsiteIngestionTests(unittest.TestCase):
    def test_parse_html_page_strips_scripts_styles_noscript_and_extracts_metadata(self):
        page = business_brief.parse_html_page(PUBLIK_HOME_HTML, "https://publikhq.com/")
        self.assertEqual(page["url"], "https://publikhq.com/")
        self.assertIn("Publik", page["title"])
        self.assertIn("$2.99", page["meta_description"])
        self.assertIn("Stop paying monthly rent for software subscriptions", page["headings"])
        self.assertNotIn("do_not_extract_script", page["body_text"])
        self.assertNotIn("display: none", page["body_text"])
        self.assertNotIn("noscript should be stripped", page["body_text"])

    def test_fetch_website_pages_handles_gzip_redirects_subpages_and_errors_offline(self):
        seen_urls = []
        seen_user_agents = []

        def fake_urlopen(req, timeout=12):
            url = req.full_url
            seen_urls.append(url)
            seen_user_agents.append(req.get_header("User-agent"))
            if url in ("https://publikhq.com/", "https://publikhq.com"):
                gz = gzip.compress(PUBLIK_HOME_HTML.encode("utf-8"))
                return _FakeHTTPResponse(
                    gz,
                    final_url="https://publikhq.com/",
                    headers={"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "gzip"},
                )
            if url.endswith("/pricing"):
                return _FakeHTTPResponse(PUBLIK_PRICING_HTML.encode("utf-8"), final_url=url)
            if url.endswith("/about"):
                return _FakeHTTPResponse(PUBLIK_ABOUT_HTML.encode("utf-8"), final_url=url)
            if url.endswith("/features"):
                raise TimeoutError("simulated timeout")
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            pages = business_brief.fetch_website_pages("publikhq.com", max_pages=4, timeout=5)

        self.assertEqual(len(pages), 3)  # home + pricing + about (features timed out gracefully)
        self.assertEqual(pages[0]["url"], "https://publikhq.com/")
        self.assertTrue(any(p["url"].endswith("/pricing") for p in pages))
        self.assertTrue(any(p["url"].endswith("/about") for p in pages))
        # Must NOT fetch external domain or png asset
        self.assertFalse(any("external-tracker" in u for u in seen_urls))
        self.assertFalse(any(u.endswith(".png") for u in seen_urls))
        self.assertTrue(all(ua and "Mozilla" in ua for ua in seen_user_agents))

    def test_fetch_website_pages_returns_empty_list_on_homepage_network_failure(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            pages = business_brief.fetch_website_pages("https://unreachable.example.com", max_pages=3, timeout=2)
        self.assertEqual(pages, [])


class BusinessBriefExtractionTests(unittest.TestCase):
    def _assert_valid_brief_contract(self, brief: dict):
        self.assertEqual(brief["schema"], "business_brief/1")
        self.assertEqual(brief["platform_priority"], ["instagram", "tiktok", "youtube"])
        self.assertIn(brief["category"], business_brief.VALID_CATEGORIES)
        self.assertTrue(brief["brand_name"])
        self.assertTrue(brief["tagline"])
        self.assertTrue(brief["target_audience"])
        self.assertGreaterEqual(len(brief["value_props"]), 2)
        self.assertLessEqual(len(brief["value_props"]), 5)
        self.assertGreaterEqual(len(brief["pain_points"]), 2)
        self.assertGreaterEqual(len(brief["instagram_hashtags"]), 6)
        self.assertLessEqual(len(brief["instagram_hashtags"]), 10)
        spam_tags = {"#fyp", "#viral", "#foryou", "#explore", "#trending", "#reels"}
        for tag in brief["instagram_hashtags"]:
            self.assertTrue(tag.startswith("#"), f"Hashtag missing #: {tag}")
            self.assertNotIn(tag.lower(), spam_tags, f"Spam hashtag leaked: {tag}")
        self.assertGreaterEqual(len(brief["ugc_seed_angles"]), 4)
        self.assertLessEqual(len(brief["ugc_seed_angles"]), 5)
        for angle in brief["ugc_seed_angles"]:
            self.assertIn("angle_name", angle)
            self.assertIn("hook_template", angle)
            self.assertIn("visual_format", angle)
            self.assertIn(angle["target_archetype"], business_brief.VALID_ARCHETYPES)
        self.assertIsInstance(brief["relevance_keywords"], dict)
        self.assertIsInstance(brief["negative_keywords"], dict)
        self.assertTrue(brief["relevance_keywords"])

    def test_extract_all_five_verticals_from_offline_html_fixtures(self):
        cases = [
            (
                "https://publikhq.com",
                [
                    business_brief.parse_html_page(PUBLIK_HOME_HTML, "https://publikhq.com/"),
                    business_brief.parse_html_page(PUBLIK_PRICING_HTML, "https://publikhq.com/pricing"),
                ],
                "Publik",
                "software_marketplace",
                "$2.99",
                "software subscriptions",
            ),
            (
                "https://www.joininyo.com",
                [
                    business_brief.parse_html_page(INYO_HOME_HTML, "https://www.joininyo.com/"),
                    business_brief.parse_html_page(INYO_SAFETY_HTML, "https://www.joininyo.com/safety"),
                ],
                "Inyo",
                "dating_social",
                "free",
                "swipe fatigue",
            ),
            (
                "https://www.calai.app",
                [business_brief.parse_html_page(CALAI_HOME_HTML, "https://www.calai.app/")],
                "Cal AI",
                "health_nutrition_app",
                "$9.99/mo",
                "manual calorie tracking",
            ),
            (
                "https://www.cursor.com",
                [business_brief.parse_html_page(CURSOR_HOME_HTML, "https://www.cursor.com/")],
                "Cursor",
                "developer_ai_tool",
                "$20/mo",
                "boilerplate coding",
            ),
            (
                "https://www.whoop.com",
                [business_brief.parse_html_page(WHOOP_HOME_HTML, "https://www.whoop.com/")],
                "WHOOP",
                "wearable_fitness",
                "$239/yr",
                "poor recovery",
            ),
        ]

        for url, pages, exp_brand, exp_cat, exp_price, exp_pain in cases:
            with self.subTest(url=url):
                brief = business_brief.extract_business_brief(url, pages=pages)
                self._assert_valid_brief_contract(brief)
                self.assertEqual(brief["brand_name"], exp_brand)
                self.assertEqual(brief["category"], exp_cat)
                self.assertTrue(
                    any(exp_price.lower() in s.lower() for s in brief["pricing_signals"]),
                    f"Expected pricing signal '{exp_price}' in {brief['pricing_signals']}",
                )
                self.assertTrue(
                    any(exp_pain.lower() in p.lower() for p in brief["pain_points"]),
                    f"Expected pain point '{exp_pain}' in {brief['pain_points']}",
                )

    def test_extract_overrides_and_empty_pages_fallback(self):
        brief = business_brief.extract_business_brief(
            "https://obscure-new-startup.example.com",
            pages=[],
            overrides={
                "brand_name": "AcmeNova",
                "instagram_hashtags": ["#fyp", "#viral", "#acmenova", "smarttools"],
            },
        )
        self.assertEqual(brief["schema"], "business_brief/1")
        self.assertEqual(brief["brand_name"], "AcmeNova")
        self.assertEqual(brief["category"], "general")
        # Spam hashtags stripped even from overrides
        self.assertNotIn("#fyp", brief["instagram_hashtags"])
        self.assertNotIn("#viral", brief["instagram_hashtags"])
        self.assertIn("#acmenova", brief["instagram_hashtags"])


class FormatMatchingAndCrossNicheTests(unittest.TestCase):
    def setUp(self):
        self.formats_doc = _build_multi_niche_formats_doc()
        self.assertEqual(self.formats_doc["schema"], "formats/1")
        self.assertGreaterEqual(len(self.formats_doc["formats"]), 4)

        self.brief_whoop = business_brief.extract_business_brief(
            "https://www.whoop.com",
            pages=[business_brief.parse_html_page(WHOOP_HOME_HTML, "https://www.whoop.com/")],
        )
        self.brief_calai = business_brief.extract_business_brief(
            "https://www.calai.app",
            pages=[business_brief.parse_html_page(CALAI_HOME_HTML, "https://www.calai.app/")],
        )
        self.brief_inyo = business_brief.extract_business_brief(
            "https://www.joininyo.com",
            pages=[business_brief.parse_html_page(INYO_HOME_HTML, "https://www.joininyo.com/")],
        )
        self.brief_cursor = business_brief.extract_business_brief(
            "https://www.cursor.com",
            pages=[business_brief.parse_html_page(CURSOR_HOME_HTML, "https://www.cursor.com/")],
        )
        self.brief_publik = business_brief.extract_business_brief(
            "https://publikhq.com",
            pages=[business_brief.parse_html_page(PUBLIK_HOME_HTML, "https://publikhq.com/")],
        )

    def _find_by_hook(self, items: list[dict], hook_pattern: str) -> dict | None:
        for item in items:
            if item.get("hook_pattern") == hook_pattern:
                return item
        return None

    def test_fitness_workout_high_fit_for_whoop_and_calai_but_strictly_rejected_for_dating_and_coding(self):
        # WHOOP & Cal AI -> fitness guided_routine MUST be high_fit
        for label, brief in (("whoop.com", self.brief_whoop), ("calai.app", self.brief_calai)):
            res = business_brief.match_formats_for_business(brief, self.formats_doc)
            self.assertEqual(res["schema"], "business_format_matches/1")
            fit_match = self._find_by_hook(res["matched_formats"], "guided_routine")
            self.assertIsNotNone(fit_match, f"Expected fitness workout to match for {label}")
            self.assertEqual(fit_match["accuracy_tier"], "high_fit", f"Expected high_fit for {label}, got {fit_match}")
            self.assertEqual(fit_match["brand_adaptation"]["accuracy_tier"], "high_fit")
            self.assertGreaterEqual(fit_match["niche_relevance_score"], 55.0)

        # Inyo (dating) & Cursor (coding) -> fitness guided_routine MUST be strictly rejected
        for label, brief in (("joininyo.com", self.brief_inyo), ("cursor.com", self.brief_cursor)):
            res = business_brief.match_formats_for_business(brief, self.formats_doc)
            self.assertIsNone(
                self._find_by_hook(res["matched_formats"], "guided_routine"),
                f"Fitness workout MUST NOT leak into matched_formats for {label}",
            )
            rejected_fit = self._find_by_hook(res["rejected_off_niche"], "guided_routine")
            self.assertIsNotNone(rejected_fit, f"Expected fitness workout in rejected_off_niche for {label}")
            self.assertEqual(rejected_fit["accuracy_tier"], "off_niche_rejected")
            self.assertEqual(rejected_fit["brand_adaptation"]["accuracy_tier"], "off_niche_rejected")
            self.assertLess(rejected_fit["niche_relevance_score"], 20.0)
            self.assertTrue(rejected_fit.get("rejection_reason"))
            self.assertGreater(res["accuracy_diagnostics"]["off_niche_rejected_count"], 0)

    def test_each_business_matches_its_own_vertical_at_rank_one(self):
        expectations = [
            (self.brief_inyo, "contrarian_callout", "Inyo"),
            (self.brief_cursor, "step_by_step_tutorial", "Cursor"),
            (self.brief_publik, "before_after_versus", "Publik"),
            (self.brief_whoop, "guided_routine", "WHOOP"),
        ]
        for brief, expected_hook, brand in expectations:
            res = business_brief.match_formats_for_business(brief, self.formats_doc)
            self.assertTrue(res["matched_formats"], f"Expected at least one matched format for {brand}")
            top = res["matched_formats"][0]
            self.assertEqual(top["hook_pattern"], expected_hook, f"Wrong top format for {brand}: {top['format_label']}")
            self.assertEqual(top["accuracy_tier"], "high_fit")
            self.assertIn(brand, top["brand_adaptation"]["adapted_hook"])
            self.assertIn(brand, top["brand_adaptation"]["how_to_film_for_brand"])

    def test_instagram_first_beats_youtube_on_tie_and_flags_cross_platform_transfer_honestly(self):
        base_cluster = {
            "format_key": "ugc|contrarian_callout|talking_head_cam|mid_26_55s",
            "format_label": "Contrarian Creator Callout (UGC)",
            "archetype": "ugc",
            "hook_pattern": "contrarian_callout",
            "repeatability_mode": "cross_creator_format",
            "consistency_score": 82.0,
            "creators": ["claire_irl", "alex_dates"],
            "vlm_verified_count": 3,
            "median_followers": 18_000,
            "blueprint": {
                "hook_template": "Stop swiping on dating apps",
                "visual_structure": "Handheld vertical walking shot",
                "why_repeatable": "Consistent 50K+ views across creators",
            },
        }
        ig_cluster = dict(
            base_cluster,
            format_id="fmt_ig_001",
            platforms=["instagram"],
            examples=[
                {"id": "e1", "platform": "instagram", "author": "claire_irl",
                 "title": "Stop swiping on dating apps: swipe fatigue truth for singles"},
                {"id": "e2", "platform": "instagram", "author": "alex_dates",
                 "title": "Real-life first date vs Hinge texting"},
            ],
        )
        yt_cluster = dict(
            base_cluster,
            format_id="fmt_yt_001",
            platforms=["youtube"],
            examples=[
                {"id": "e3", "platform": "youtube", "author": "claire_irl",
                 "title": "Stop swiping on dating apps: swipe fatigue truth for singles"},
                {"id": "e4", "platform": "youtube", "author": "alex_dates",
                 "title": "Real-life first date vs Hinge texting"},
            ],
        )

        # Head-to-head: Instagram native must beat YouTube-only on identical niche & consistency
        res = business_brief.match_formats_for_business(
            self.brief_inyo,
            {"schema": "formats/1", "formats": [yt_cluster, ig_cluster]},
            prefer_platform="instagram",
            ugc_first=True,
        )
        self.assertEqual(len(res["matched_formats"]), 2)
        self.assertEqual(res["matched_formats"][0]["format_id"], "fmt_ig_001")
        self.assertEqual(res["matched_formats"][0]["platform_source"], "instagram_native")
        self.assertEqual(res["matched_formats"][1]["format_id"], "fmt_yt_001")
        self.assertEqual(res["matched_formats"][1]["platform_source"], "cross_platform_transfer")
        self.assertGreater(
            res["matched_formats"][0]["brand_fit_score"],
            res["matched_formats"][1]["brand_fit_score"],
        )
        diag = res["accuracy_diagnostics"]
        self.assertEqual(diag["instagram_native_count"], 1)
        self.assertEqual(diag["cross_platform_count"], 1)

        # YouTube-only pool: must NEVER pretend it is Instagram-proven and must emit a clear warning
        yt_only = business_brief.match_formats_for_business(
            self.brief_inyo,
            {"schema": "formats/1", "formats": [yt_cluster]},
            prefer_platform="instagram",
            ugc_first=True,
        )
        self.assertEqual(yt_only["matched_formats"][0]["platform_source"], "cross_platform_transfer")
        self.assertEqual(yt_only["accuracy_diagnostics"]["instagram_native_count"], 0)
        self.assertEqual(yt_only["accuracy_diagnostics"]["cross_platform_count"], 1)
        self.assertTrue(
            any("instagram" in w.lower() and "cross_platform_transfer" in w.lower()
                for w in yt_only["accuracy_diagnostics"]["warnings"]),
            f"Expected missing IG coverage warning, got: {yt_only['accuracy_diagnostics']['warnings']}",
        )

    def test_ugc_first_favors_ugc_and_product_demo_over_viral_clip_and_exact_score_blend(self):
        shared = {
            "hook_pattern": "step_by_step_tutorial",
            "repeatability_mode": "cross_creator_format",
            "consistency_score": 80.0,
            "platforms": ["instagram"],
            "creators": ["dev_sam", "code_nina"],
            "vlm_verified_count": 2,
            "median_followers": 22_000,
            "examples": [
                {"id": "x1", "platform": "instagram", "author": "dev_sam",
                 "title": "How to refactor a TypeScript codebase in your AI code editor IDE"},
                {"id": "x2", "platform": "instagram", "author": "code_nina",
                 "title": "Eliminate boilerplate coding with AI autocomplete"},
            ],
        }
        ugc_c = dict(shared, format_id="fmt_ugc", format_label="Creator Coding Demo (UGC)", archetype="ugc")
        demo_c = dict(shared, format_id="fmt_demo", format_label="IDE Coding Demo (Product Demo)", archetype="product_demo")
        th_c = dict(shared, format_id="fmt_th", format_label="Coding Breakdown (Talking Head)", archetype="talking_head")
        clip_c = dict(shared, format_id="fmt_clip", format_label="Podcast Coding Clip (Viral Clip)", archetype="viral_clip")

        res = business_brief.match_formats_for_business(
            self.brief_cursor,
            {"schema": "formats/1", "formats": [clip_c, th_c, demo_c, ugc_c]},
            prefer_platform="instagram",
            ugc_first=True,
        )
        by_id = {f["format_id"]: f for f in res["matched_formats"]}
        self.assertGreater(by_id["fmt_ugc"]["ugc_replicability_score"], by_id["fmt_clip"]["ugc_replicability_score"])
        self.assertGreater(by_id["fmt_demo"]["ugc_replicability_score"], by_id["fmt_clip"]["ugc_replicability_score"])
        self.assertGreater(by_id["fmt_th"]["ugc_replicability_score"], by_id["fmt_clip"]["ugc_replicability_score"])
        self.assertEqual(res["matched_formats"][-1]["format_id"], "fmt_clip")

        # Verify exact weighted formula: 45% niche + 30% consistency + 15% ugc_rep + 10% platform_bonus
        for f in res["matched_formats"]:
            expected_blend = round(
                0.45 * f["niche_relevance_score"]
                + 0.30 * f["consistency_score"]
                + 0.15 * f["ugc_replicability_score"]
                + 0.10 * f["platform_match_bonus"],
                2,
            )
            self.assertAlmostEqual(f["brand_fit_score"], expected_blend, places=2)

        # ugc_first=False narrows the gap between ugc and viral_clip
        balanced = business_brief.match_formats_for_business(
            self.brief_cursor,
            {"schema": "formats/1", "formats": [clip_c, ugc_c]},
            prefer_platform="instagram",
            ugc_first=False,
        )
        bal_by_id = {f["format_id"]: f for f in balanced["matched_formats"]}
        self.assertGreater(bal_by_id["fmt_clip"]["ugc_replicability_score"], by_id["fmt_clip"]["ugc_replicability_score"])

    def test_transferable_blueprint_tier_and_empty_formats_diagnostics(self):
        # Moderate overlap (single mild keyword) -> transferable_blueprint (not rejected, not high_fit)
        mild_cluster = {
            "format_id": "fmt_mild_001",
            "format_key": "ugc|direct_story",
            "format_label": "Direct-to-Camera Creator Story (UGC)",
            "archetype": "ugc",
            "hook_pattern": "direct_story",
            "repeatability_mode": "single_creator_series",
            "consistency_score": 60.0,
            "platforms": ["tiktok"],
            "creators": ["everyday_creator"],
            "examples": [
                {"id": "m1", "platform": "tiktok", "author": "everyday_creator",
                 "title": "My simple morning routine upgrade that actually stuck"},
            ],
        }
        res = business_brief.match_formats_for_business(
            self.brief_whoop,
            {"schema": "formats/1", "formats": [mild_cluster]},
            prefer_platform="instagram",
            ugc_first=True,
        )
        self.assertEqual(len(res["matched_formats"]), 1)
        self.assertEqual(res["matched_formats"][0]["accuracy_tier"], "transferable_blueprint")
        self.assertEqual(res["matched_formats"][0]["platform_source"], "cross_platform_transfer")
        self.assertEqual(res["accuracy_diagnostics"]["high_fit_count"], 0)
        self.assertEqual(res["accuracy_diagnostics"]["transferable_count"], 1)
        self.assertTrue(any("transferable_blueprint" in w for w in res["accuracy_diagnostics"]["warnings"]))

        # Empty formats_doc returns clean diagnostics warning
        empty_res = business_brief.match_formats_for_business(
            self.brief_publik,
            {"schema": "formats/1", "formats": []},
        )
        self.assertEqual(empty_res["matched_formats"], [])
        self.assertEqual(empty_res["rejected_off_niche"], [])
        self.assertEqual(empty_res["accuracy_diagnostics"]["total_evaluated"], 0)
        self.assertTrue(empty_res["accuracy_diagnostics"]["warnings"])

    def test_ecommerce_and_saas_category_inference(self):
        ecom_page = business_brief.parse_html_page(
            """<html><head><title>GlowLab \u2014 Everyday Skincare Essentials</title>
            <meta name="description" content="Shop our dermatologist-tested skincare bestsellers. Free shipping over $40, bundle and save, add to cart today." />
            </head><body><h1>Bestsellers for your daily skincare routine</h1><p>Order now with 30-day returns and free shipping.</p></body></html>""",
            "https://glowlab.example.com/",
        )
        saas_page = business_brief.parse_html_page(
            """<html><head><title>FlowOps \u2014 Team Workspace & Workflow Automation</title>
            <meta name="description" content="B2B project management and CRM dashboard with SOC 2 security and 50+ integrations for remote teams." />
            </head><body><h1>Automate team collaboration and cut manual busywork</h1><p>Book a demo or start on our free tier ($15/seat).</p></body></html>""",
            "https://flowops.example.com/",
        )
        ecom_brief = business_brief.extract_business_brief("https://glowlab.example.com", pages=[ecom_page])
        saas_brief = business_brief.extract_business_brief("https://flowops.example.com", pages=[saas_page])
        self.assertEqual(ecom_brief["category"], "ecommerce_consumer")
        self.assertEqual(saas_brief["category"], "saas_productivity")


if __name__ == "__main__":
    unittest.main()
