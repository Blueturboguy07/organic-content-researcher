"""Equivalence and work-count checks for the research engine's hot paths."""

import json
import math
import statistics
import unittest
from datetime import datetime
from unittest.mock import patch

from researcher import account_diff, db, formats, measure, niche_page, viral_ranker


class _CountedInt(int):
    comparisons = 0

    def __lt__(self, other):
        type(self).comparisons += 1
        return super().__lt__(other)

    def __le__(self, other):
        type(self).comparisons += 1
        return super().__le__(other)

    def __ge__(self, other):
        type(self).comparisons += 1
        return super().__ge__(other)


class MicroOptimizationTests(unittest.TestCase):
    def test_percentile_matches_linear_count_with_ties_and_nonfinite_values(self):
        values = [math.nan, 8.0, 1.0, 1.0, 0.0, -math.inf, math.inf]
        pct = measure._pct(values)
        for value in (math.nan, -math.inf, -1, 0, 1, 3, 8, math.inf):
            with self.subTest(value=value):
                self.assertEqual(pct(value), sum(x <= value for x in values) / len(values))
        self.assertEqual(measure._pct([])(100), 0.0)

    def test_percentile_lookup_uses_logarithmic_comparisons(self):
        pct = measure._pct([_CountedInt(i // 2) for i in range(4096)])
        _CountedInt.comparisons = 0
        for value in range(0, 2048, 8):
            self.assertEqual(pct(_CountedInt(value)), (value + 1) / 2048)
        self.assertLessEqual(_CountedInt.comparisons, 13 * 256)

    def test_leave_one_out_median_matches_sorted_slice_for_every_position(self):
        for values in ([1, 2], [1, 3, 3, 8], [1, 3, 3, 8, 18], [1.5, 4.0, 5.0]):
            self.assertEqual(measure._median_without_index(values, None), statistics.median(values))
            for i in range(len(values)):
                with self.subTest(values=values, omitted=i):
                    self.assertEqual(
                        measure._median_without_index(values, i),
                        statistics.median(values[:i] + values[i + 1:]),
                    )

    def test_scoring_batches_velocity_queries_and_ignores_unrelated_classification(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        now = 1_798_038_715
        views = [100, 200, 200, 700, 900]
        for i, count in enumerate(views):
            iid = f"tt:{i}"
            conn.execute(
                "INSERT INTO items(id, kind, platform, author, published_at, extra) VALUES(?,?,?,?,?,?)",
                (iid, "video", "tiktok", "creator" if i < 4 else "unrelated", now - 3600, "{}"),
            )
            if i < 4:
                conn.executemany(
                    "INSERT INTO snapshots(item_id, run_id, fetched_at, views) VALUES(?,?,?,?)",
                    [(iid, 1, now - 3600, 50), (iid, 2, now - 1800, None), (iid, 3, now, count)],
                )
        # A dated peer from an older run belongs in the archetype baseline only.
        conn.execute(
            "INSERT INTO items(id, kind, platform, author, published_at) VALUES(?,?,?,?,?)",
            ("tt:peer", "video", "tiktok", "creator", now - 7200),
        )
        conn.execute("INSERT INTO snapshots(item_id, run_id, fetched_at, views) VALUES(?,?,?,?)",
                     ("tt:peer", 1, now - 3600, 1000))

        statements = []
        conn.set_trace_callback(statements.append)
        with patch.object(measure, "now", return_value=now), patch.dict("os.environ", {"RESEARCHER_IG_BASELINES": "0"}), patch.object(
            measure, "_detect_item_archetype", wraps=measure._detect_item_archetype
        ) as classify:
            self.assertEqual(measure.videos(conn, 3), 4)
        self.assertEqual({call.args[0]["id"] for call in classify.call_args_list},
                         {"tt:0", "tt:1", "tt:2", "tt:3", "tt:peer"})
        snapshot_selects = [sql for sql in statements if sql.lstrip().upper().startswith("SELECT") and "snapshots" in sql]
        self.assertEqual(len(snapshot_selects), 3)
        self.assertEqual(len([sql for sql in snapshot_selects if "previous_views" in sql]), 1)
        for item in conn.execute("SELECT item_id, parts FROM scores"):
            i = int(item["item_id"].split(":")[1])
            parts = json.loads(item["parts"])
            others = views[:i] + views[i + 1:4]
            self.assertEqual(parts["velocity"], views[i] - 50)
            self.assertEqual(parts["velocity_hours"], 1)
            self.assertEqual(parts["baseline_median"], statistics.median(others))
            self.assertEqual(parts["archetype_baseline_median"], statistics.median(others + [1000]))

    def test_stories_decodes_each_item_once_and_preserves_first_cluster_match(self):
        conn = db.connect(":memory:")
        self.addCleanup(conn.close)
        now = 1_798_038_715
        for iid, platform, title, extra in (
            ("g", "googlenews", "Warehouse automation expands", {"topic": "TOP", "search_term": "robotics"}),
            ("h", "hackernews", "Startups announce new releases", {"search_term": "robotics"}),
            ("t", "googletrends", "Winter market prices", {}),
        ):
            conn.execute(
                "INSERT INTO items(id, kind, platform, title, extra, published_at) VALUES(?,?,?,?,?,?)",
                (iid, "news", platform, title, json.dumps(extra), now),
            )
            conn.execute("INSERT INTO snapshots(item_id, run_id, rank, points, views) VALUES(?,?,?,?,?)",
                         (iid, 1, 1, 10, 1000))
        with patch.object(measure, "now", return_value=now), patch.object(json, "loads", wraps=json.loads) as loads:
            self.assertEqual(measure.stories(conn, 1), 2)
            self.assertEqual(loads.call_count, 3)

        results = {row["title"]: (json.loads(row["member_ids"]), row["heat"])
                   for row in conn.execute("SELECT * FROM stories")}
        self.assertEqual(results["Warehouse automation expands"], (["g", "h"], 0.9647))
        self.assertEqual(results["Winter market prices"], (["t"], 0.3643))

    def test_library_shortcut_agrees_with_full_fingerprints(self):
        now = 1_798_038_715
        rows = [
            ("read", "screen recording or app demo", "How to automate this app workflow", {"key": "workflow", "name": "Workflow"}, 1),
            ("stale", "talking head", "Five tips to finish the job", None, 16),
            ("edit", "edit or montage", "I built my own productivity workflow", None, 1),
            ("repost", "movie or tv clip", "Best scene from the movie", None, 1),
            ("unread", "talking head", "Five tips to get started", None, 1),
        ]
        items = [
            {"id": iid, "author": iid, "platform": "tiktok", "views": 100_000, "visual": visual,
             "title": title, "published_at": now - age * 86400, "structure": structure}
            for iid, visual, title, structure, age in rows
        ]
        cache = {}
        reference = formats.discover_formats(items, now_ts=now, fingerprints=cache)
        self.assertEqual(len(cache), len(items))
        with patch.object(formats, "extract_format_fingerprint", wraps=formats.extract_format_fingerprint) as extract:
            actual = formats.discover_formats(items, now_ts=now)
        self.assertEqual(actual, reference)
        self.assertEqual(extract.call_count, 1)
        self.assertEqual(actual["stats"]["rejected_slop"], 1)
        self.assertEqual(actual["stats"]["not_read"], 2)

    def test_account_partition_reuses_bucket_medians_without_changing_ties(self):
        items = [
            {"id": str(i), "views": views, "format_key": key, "title": title}
            for i, (views, key, title) in enumerate([
                (90_000, "series", "Build a tool: Accounts"),
                (50_000, "series", "Build a tool: Invoices"),
                (10_000, "control", "Something else"),
                (20_000, "control", "Another topic"),
            ])
        ]
        result = account_diff.partition_account_reels(items, target_format_key="series")
        self.assertEqual(
            [(bucket["format_key"], bucket["median_views"], bucket["hits_50k"])
             for bucket in result["bucket_contrasts"]],
            [("series", 70_000.0, 2), ("control", 15_000.0, 0)],
        )
        self.assertTrue(all(item["_features"]["has_series_marker"] for item in result["viral_format_reels"]))

    def test_script_payload_escaping_preserves_bytes_and_blocks_end_tag(self):
        data = {"payload": ["</script>&<>", "café — 🎞", "\\u003c", "line\nnext"]}
        reference = json.dumps(data, ensure_ascii=False)
        for char, replacement in (("<", r"\u003c"), (">", r"\u003e"), ("&", r"\u0026"), ("—", " - ")):
            reference = reference.replace(char, replacement)
        encoded = niche_page._safe_json_for_script(data)
        self.assertEqual(encoded, reference)
        self.assertNotIn("</script>", encoded)
        self.assertEqual(json.loads(encoded)["payload"][1], "café  -  🎞")

    def test_epoch_cache_reuses_iso_conversion_across_duplicate_references(self):
        niche_page._parse_epoch_text.cache_clear()
        self.addCleanup(niche_page._parse_epoch_text.cache_clear)
        epoch = 1_767_225_600
        with patch.object(niche_page, "datetime", wraps=datetime) as dates:
            for _ in range(40):
                self.assertEqual(niche_page._parse_epoch(" 2026-01-01T00:00:00Z "), epoch)
            self.assertEqual(dates.fromisoformat.call_count, 1)
        for value in (epoch, epoch * 1000, str(epoch * 1000), "2026-01-01", "2026-01-01T02:00:00+02:00"):
            self.assertEqual(niche_page._parse_epoch(value), epoch)
        for value in (None, "", 0, -1, "unparseable", "nan"):
            self.assertIsNone(niche_page._parse_epoch(value))

    def test_edit_style_counts_use_only_recent_references(self):
        now = 1_798_038_715
        edit_doc = {
            "footage_types": [{"key": "demo"}, {"key": []}, {"key": "unused"}],
            "references": [
                {"id": "recent", "published_at": now - 60, "footage": "demo"},
                {"id": "old", "published_at": now - 5 * 86400, "footage": "demo"},
                {"id": "legacy", "published_at": now - 60, "footage": []},
            ],
        }
        _, _, gated = niche_page.gate_recent([], None, edit_doc, now, 3)
        self.assertEqual([row["references"] for row in gated["footage_types"]], [1, 1, 0])
        self.assertEqual(len(edit_doc["references"]), 3)

    def test_slate_keeps_original_pair_order_with_ties_and_odd_count(self):
        calls = []
        videos = [{"id": i} for i in range(5)]

        def neutral_pair(a, b, archetype):
            calls.append((a["id"], b["id"]))
            return 0.5

        ranked = viral_ranker.rank_slate_soft_elo(videos, "ugc", neutral_pair, rounds=5)
        self.assertEqual(calls, [(0, 2), (1, 3), (4, 1), (1, 0), (2, 3), (1, 2), (0, 3), (2, 4)])
        self.assertEqual([row["id"] for row in ranked], [1, 2, 0, 3, 4])
        self.assertTrue(all(row["video"] is videos[row["id"]] and row["rating"] == 1500 for row in ranked))


if __name__ == "__main__":
    unittest.main()
