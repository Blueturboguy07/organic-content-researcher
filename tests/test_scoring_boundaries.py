import tests._safe_env  # noqa: F401

import json
import statistics
import unittest
from copy import deepcopy
from unittest.mock import patch

from researcher import db, formats, measure, niche_page

NOW = 1_798_038_715
DAY = 86_400
FLOOR = 50_000


class ArchetypeBaselineBoundaries(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.enterContext(patch.dict("os.environ", {"RESEARCHER_IG_BASELINES": "0"}))
        self.enterContext(patch("time.time", return_value=NOW))

    def add_video(
        self, item_id, views, *, author="kitchen_notes", platform="tiktok",
        visual="talking head", run=2, free_views=None,
    ):
        if visual == "talking head":
            title = "Founder advice: 3 mistakes killing your retention"
        else:
            title = "How I automate my coding workflow with a live app demo"
        extra = {} if free_views is None else {"free_views": free_views}
        self.conn.execute(
            "INSERT INTO items(id, kind, platform, author, title, duration, published_at, extra)"
            " VALUES(?, 'video', ?, ?, ?, ?, ?, ?)",
            (item_id, platform, author, title, 38, NOW - (3 - run) * DAY, json.dumps(extra)),
        )
        self.conn.execute(
            "INSERT INTO descriptions(item_id, data, frames) VALUES(?, ?, 3)",
            (item_id, json.dumps({"visual": visual})),
        )
        self.conn.execute(
            "INSERT INTO snapshots(item_id, run_id, fetched_at, views) VALUES(?, ?, ?, ?)",
            (item_id, run, NOW - (2 - run) * DAY, views),
        )

    def score_current_run(self):
        measure.videos(self.conn, 2)
        return {
            row["item_id"]: json.loads(row["parts"])
            for row in self.conn.execute("SELECT item_id, parts FROM scores WHERE run_id=2")
        }

    def assert_baseline(self, parts, count, median):
        self.assertEqual(parts["archetype_baseline_n"], count)
        self.assertEqual(parts["archetype_baseline_median"], median)

    def test_archetype_baseline_starts_at_three_other_videos(self):
        counts = [1_300, 4_100, 9_800, 74_000, 220_000]
        for total in (3, 4, 5):
            for index, views in enumerate(counts[:total]):
                self.add_video(f"tt:{total}-{index}", views, author=f"founder{total}")

        # Each distractor shares two of the three baseline dimensions.
        for total in (3, 4, 5):
            self.add_video(f"tt:other-{total}", 360_000, author="other_founder")
            self.add_video(f"yt:{total}", 370_000, author=f"founder{total}", platform="youtube")
            self.add_video(
                f"tt:demo-{total}", 380_000, author=f"founder{total}",
                visual="screen recording or app demo",
            )

        scores = self.score_current_run()
        for total in (3, 4, 5):
            for index in range(total):
                with self.subTest(total=total, index=index):
                    parts = scores[f"tt:{total}-{index}"]
                    self.assertEqual(parts["detected_archetype"], "talking_head")
                    if total == 3:
                        self.assertIsNone(parts["archetype_baseline_median"])
                        self.assertIsNone(parts["archetype_baseline_n"])
                        self.assertIsNone(parts["archetype_outlier"])
                    else:
                        others = counts[:index] + counts[index + 1:total]
                        self.assert_baseline(parts, total - 1, statistics.median(others))

    def test_instagram_separates_free_and_paid_counts_across_runs(self):
        free_peers = [1_500, 3_000, 9_100]
        paid_peers = [51_000, 63_000, 74_000]
        for i, views in enumerate(free_peers):
            self.add_video(f"ig:free{i}", views, platform="instagram", run=1, free_views=views)
        for i, views in enumerate(paid_peers):
            # A newer paid count can differ from the previously stored free count.
            self.add_video(f"ig:paid{i}", views, platform="instagram", run=1, free_views=views // 2)
        self.add_video("ig:free-now", 23_000, platform="instagram", free_views=23_000)
        self.add_video("ig:paid-now", 190_000, platform="instagram", free_views=27_000)

        scores = self.score_current_run()
        self.assertEqual(set(scores), {"ig:free-now", "ig:paid-now"})
        for item_id, peers in (("ig:free-now", free_peers), ("ig:paid-now", paid_peers)):
            with self.subTest(item_id=item_id):
                self.assert_baseline(scores[item_id], 3, statistics.median(peers))

    def test_literal_free_suffix_matches_legacy_baseline(self):
        for stem, author, is_free, counts in (
            ("ordinary", "kitchen_notes", False, [51_000, 63_000, 74_000, 190_000]),
            ("free", "kitchen_notes", True, [1_500, 3_000, 9_100, 23_000]),
            ("suffix", "kitchen_notes (free)", False, [36_000, 42_000, 49_000, 83_000]),
        ):
            for i, views in enumerate(counts):
                self.add_video(
                    f"ig:{stem}{i}", views, author=author, platform="instagram",
                    run=2 if i == 3 else 1, free_views=views if is_free else None,
                )

        scores = self.score_current_run()
        # Compatibility for a stored literal suffix, verified on the pre-change scorer.
        for item_id, count, median in (
            ("ig:ordinary3", 3, 63_000), ("ig:free3", 7, 36_000), ("ig:suffix3", 7, 23_000),
        ):
            with self.subTest(item_id=item_id):
                self.assert_baseline(scores[item_id], count, median)


class FormatScoringBoundaries(unittest.TestCase):
    def test_consistency_counts_both_ties_at_the_requested_floor(self):
        # Use a custom floor to detect accidental use of the default.
        floor = 75_000
        for floor_ties, expected_hits in ((floor - 1, 1), (floor, 3), (floor + 1, 3)):
            with self.subTest(floor_ties=floor_ties):
                result = formats.compute_consistency_score(
                    [floor - 1, floor_ties, floor_ties, floor + 1],
                    ages_days=[2, 3, 4, 5], min_views=floor,
                )
                self.assertEqual(result["winning_episodes_50k"], expected_hits)
                self.assertEqual(result["hit_rate_50k"], expected_hits / 4)

    def test_steady_creator_cohort_counts_each_leftover_video_as_rejected(self):
        base = {
            "maya": [FLOOR, 56_000, 58_000, 46_000, 48_000],
            "inez": [FLOOR, 54_000, 57_000, 59_000, 47_000],
            "lena": [FLOOR, 62_000, FLOOR - 1, 28_000, 24_000],
            "rosa": [31_000, 27_000, 25_000],
        }
        for steady_count in (1, 2, 3):
            with self.subTest(steady_creators=steady_count):
                creators = deepcopy(base)
                if steady_count == 1:
                    creators["maya"][0] = FLOOR - 1
                if steady_count == 3:
                    creators["lena"][2] = FLOOR

                items = [
                    {
                        "id": f"tt:{author}{i}",
                        "url": f"https://www.tiktok.com/@{author}/video/{index * 10 + i}",
                        "author": author,
                        "platform": "tiktok",
                        "title": f"15 min home workout {i + 2} rounds routine",
                        "text": "Follow along home workout routine no equipment",
                        "visual": "vlog or day in the life",
                        "views": views,
                        "author_followers": 20_000,
                        "duration": 35,
                        "published_at": NOW - (i + 2) * DAY,
                    }
                    for index, (author, counts) in enumerate(creators.items(), start=100)
                    for i, views in enumerate(counts)
                ]
                # The full group is below 60% in all three cases: 8, 9 or 10 hits in 18.
                report = formats.discover_formats(items, now_ts=NOW, min_views=FLOOR)
                stats = report["stats"]
                self.assertEqual(stats["cross_creator_formats"], int(steady_count >= 2))
                if steady_count < 2:
                    continue

                self.assertEqual(len(report["formats"]), 1)
                result = report["formats"][0]
                self.assertEqual(result["creator_count"], steady_count)
                self.assertEqual(result["episode_count"], 5 * steady_count)
                self.assertEqual(result["winning_episodes_50k"], 7 if steady_count == 2 else 10)

                with self.subTest(kind="below floor"):
                    self.assertEqual(stats["rejected_below_50k"], 6 if steady_count == 2 else 3)
                with self.subTest(kind="one-off hits"):
                    self.assertEqual(stats["rejected_erratic_or_oneoff"], 2 if steady_count == 2 else 0)
                for key in ("rejected_stale", "rejected_slop", "rejected_unverified"):
                    self.assertEqual(stats[key], 0, key)


class RecentFootageBoundaries(unittest.TestCase):
    def test_recounts_text_footage_at_the_recency_boundary_without_mutation(self):
        cutoff = NOW - 3 * DAY
        document = {
            "footage_types": [
                {"key": "demo", "references": 9},
                {"key": "talking_head", "references": 8},
                {"key": "unused", "references": 7},
            ],
            "references": [
                {"id": "inside", "published_at": cutoff + 1, "footage": "demo"},
                {"id": "edge", "published_at": cutoff, "footage": "demo"},
                {"id": "outside", "published_at": cutoff - 1, "footage": "demo"},
                {"id": "talk", "published_at": NOW - DAY, "footage": "talking_head"},
                {"id": "old-unused", "published_at": cutoff - 1, "footage": "unused"},
                {"id": "missing", "published_at": cutoff + 1},
                {"id": "list", "published_at": cutoff + 1, "footage": ["demo"]},
                {"id": "number", "published_at": cutoff + 1, "footage": 42},
            ],
        }
        original = deepcopy(document)

        _, _, gated = niche_page.gate_recent([], None, document, NOW, max_age_days=3)

        self.assertEqual(document, original)
        self.assertEqual(
            {row["key"]: row["references"] for row in gated["footage_types"]},
            {"demo": 2, "talking_head": 1, "unused": 0},
        )
        kept_ids = {row["id"] for row in gated["references"]}
        self.assertTrue({"inside", "edge", "talk"} <= kept_ids)
        self.assertTrue({"outside", "old-unused"}.isdisjoint(kept_ids))
