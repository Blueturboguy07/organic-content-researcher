"""End-to-end integration test across 5 diverse businesses (Instagram-first UGC discovery).

Covers the full pipeline without live network calls:
  website HTML -> business_brief.extract_business_brief
  -> formats.discover_formats (<=30d recency, >=50K views, consistency scoring)
  -> account_diff.analyze_account_format_diff (within-account X/Y vs 0/N contrast)
  -> business_brief.match_formats_for_business (Instagram-first, UGC-first, off-niche rejection)
"""
from __future__ import annotations

import time
import unittest

from researcher import account_diff, business_brief as BB, formats


NOW = 1_797_900_000  # Fixed Dec 2026 anchor


def _page(url: str, title: str, meta: str, h1: str, body: str) -> list[dict]:
    return [
        {
            "url": url,
            "title": title,
            "meta_description": meta,
            "headings": [h1],
            "body_text": body,
        }
    ]


FIVE_BUSINESS_PAGES = {
    "publikhq": (
        "https://publikhq.com",
        "software_marketplace",
        _page(
            "https://publikhq.com",
            "publik - free software for everyone",
            "Discover and install free replacements for paid software subscriptions with one balance.",
            "Free software alternatives instead of monthly software subscriptions",
            "Stop paying recurring software subscriptions. One balance works in every publik app. "
            "Open source alternatives and indie desktop apps starting at $2.99/mo.",
        ),
    ),
    "joininyo": (
        "https://www.joininyo.com",
        "dating_social",
        _page(
            "https://www.joininyo.com",
            "Inyo - Your personal matchmaker",
            "Inyo is your personal matchmaker inside iMessage. No feed, no swiping.",
            "Meet real matches without swipe fatigue",
            "Dating matchmaker over iMessage. No swiping, curated compatibility match cards, "
            "group intro thread, and IRL date booking in NYC, LA, SF, and Toronto.",
        ),
    ),
    "calai": (
        "https://www.calai.app",
        "health_nutrition_app",
        _page(
            "https://www.calai.app",
            "Cal AI - Track calories with just a picture",
            "Snap a photo to track calories and macros instantly without manual calorie tracking.",
            "Track your calories with just a picture",
            "AI food scanner for calorie deficit, protein macros, and nutrition tracking. "
            "Stop guessing portions or searching databases. 3-day free trial.",
        ),
    ),
    "cursor": (
        "https://www.cursor.com",
        "developer_ai_tool",
        _page(
            "https://www.cursor.com",
            "Cursor - AI Coding Agent for Building Ambitious Software",
            "AI coding agent and cloud agents that refactor codebases and eliminate boilerplate coding.",
            "Build software faster with AI coding agents",
            "AI code editor for software engineers and developers. Ship pull requests, debug large "
            "repositories, and automate multi-file TypeScript and Python refactors.",
        ),
    ),
    "ouraring": (
        "https://ouraring.com",
        "wearable_fitness",
        _page(
            "https://ouraring.com",
            "Oura Ring - Smart Ring for Fitness, Sleep & Recovery",
            "Track sleep score, HRV, readiness, and recovery to avoid poor recovery and overtraining.",
            "Know your readiness and sleep recovery every morning",
            "Screenless wearable fitness tracker measuring HRV, sleep stages, workout strain, "
            "and daily recovery metrics for athletes.",
        ),
    ),
}


def _fresh_items() -> list[dict]:
    """Synthetic multi-platform corpus mixing Instagram-native dating/software series + cross-platform fitness/dev."""
    def ep(iid, plat, author, fol, views, age_d, title, visual, dur=28):
        return {
            "id": iid,
            "platform": plat,
            "url": f"https://{plat}.example/{iid}",
            "author": author,
            "author_followers": fol,
            "views": views,
            "published_at": NOW - int(age_d * 86400),
            "duration": dur,
            "title": title,
            "text": title,
            "visual": visual,
            "desc": {"visual": visual, "_frames": 4, "is_original_creator": True, "speaker_on_camera": visual == "talking head"},
        }

    return [
        # Instagram-native software/app alternatives series (Publik + Cursor match)
        ep("ig:sw1", "instagram", "indieappsguy", 24000, 145000, 3, "I built a free open source alternative to $200/mo software subscriptions", "screen recording or app demo", 26),
        ep("ig:sw2", "instagram", "indieappsguy", 24000, 190000, 7, "We built a free app demo replacing 5 paid SaaS software subscriptions", "screen recording or app demo", 29),
        ep("ig:sw3", "instagram", "indieappsguy", 24000, 165000, 12, "I built this mac software workflow to replace recurring software subscriptions", "screen recording or app demo", 24),
        ep("ig:sw4", "instagram", "devtoolsbuilder", 19000, 120000, 5, "I built an AI coding workflow in Cursor replacing boilerplate code", "screen recording or app demo", 31),
        # Instagram-native dating IRL before/after & comparison series (Inyo match)
        ep("ig:dt1", "instagram", "nycdatingclub", 18000, 210000, 4, "Hinge swiping vs personal matchmaker iMessage first date comparison", "split screen or comparison", 30),
        ep("ig:dt2", "instagram", "nycdatingclub", 18000, 175000, 9, "Dating apps vs real matchmaker setup first date before and after", "split screen or comparison", 27),
        ep("ig:dt3", "instagram", "nycdatingclub", 18000, 240000, 14, "Tinder swipe fatigue vs curated dating matchmaker before after", "split screen or comparison", 32),
        # YouTube/TikTok guided workout & recovery routine (Cal AI + Oura match; rejected for Inyo/Cursor/Publik!)
        ep("tt:fit1", "tiktok", "coachrecovery", 42000, 130000, 5, "10 min morning workout routine for sleep recovery and calorie burn", "demonstration or workout", 35),
        ep("tt:fit2", "tiktok", "coachrecovery", 42000, 155000, 10, "15 min fat loss workout routine for better HRV recovery and macros", "demonstration or workout", 38),
        ep("tt:fit3", "tiktok", "coachrecovery", 42000, 118000, 15, "12 min home workout routine for daily readiness and calorie deficit", "demonstration or workout", 34),
        # Stale August clip that MUST be rejected by the 30-day recency gate
        ep("ig:old1", "instagram", "nycdatingclub", 18000, 950000, 130, "Dating app swipe fatigue vs matchmaker August clip", "split screen or comparison", 30),
    ]


class FiveBusinessesEndToEndTests(unittest.TestCase):
    def test_five_businesses_instagram_first_end_to_end(self):
        fdoc = formats.discover_formats(_fresh_items(), now_ts=NOW, max_age_days=30, min_views=50_000)
        self.assertEqual(fdoc["stats"]["rejected_stale"], 1)
        self.assertGreaterEqual(len(fdoc["formats"]), 3)

        # Verify multi-step account_diff separates winning IG series from non-viral account flops
        creator_catalog = [
            it for it in _fresh_items() if it["author"] == "nycdatingclub" and it["published_at"] >= NOW - 30 * 86400
        ] + [
            {
                "id": f"ig:flop{i}",
                "platform": "instagram",
                "url": f"https://instagram.example/flop{i}",
                "author": "nycdatingclub",
                "views": 4200 + i * 300,
                "published_at": NOW - (i + 2) * 86400,
                "duration": 68,
                "title": f"Just walking around NYC today vlog {i}",
                "text": f"Random coffee diary vlog {i}",
                "format_key": "other_account_format",
            }
            for i in range(5)
        ]
        diff = account_diff.analyze_account_format_diff(creator_catalog, now_ts=NOW)
        self.assertTrue(diff["summary"]["has_control_group"])
        self.assertGreater(diff["summary"]["format_lift_vs_account"], 20.0)
        self.assertGreaterEqual(len(diff["takeaways"]), 2)
        self.assertLessEqual(len(diff["takeaways"]), 3)

        # Run all 5 businesses through extract_business_brief + Instagram-first match_formats_for_business
        for slug, (url, expected_cat, pages) in FIVE_BUSINESS_PAGES.items():
            brief = BB.extract_business_brief(url, pages=pages)
            self.assertEqual(brief["category"], expected_cat, f"{slug} category mismatch")
            self.assertEqual(brief["platform_priority"][0], "instagram")

            matched = BB.match_formats_for_business(
                brief, fdoc, prefer_platform="instagram", ugc_first=True
            )
            self.assertGreaterEqual(
                len(matched["matched_formats"]),
                1,
                f"{slug} should match at least 1 relevant repeatable format",
            )
            top = matched["matched_formats"][0]
            rejected_labels = {r["format_label"] for r in matched["rejected_off_niche"]}

            if slug in ("publikhq", "cursor"):
                self.assertEqual(top["platform_source"], "instagram_native")
                self.assertIn("Guided Home Workout Routine (UGC)", rejected_labels)
            elif slug == "joininyo":
                self.assertEqual(top["platform_source"], "instagram_native")
                self.assertIn("Guided Home Workout Routine (UGC)", rejected_labels)
            elif slug in ("calai", "ouraring"):
                self.assertEqual(top["format_label"], "Guided Home Workout Routine (UGC)")
                self.assertEqual(top["platform_source"], "cross_platform_transfer")


if __name__ == "__main__":
    unittest.main()
