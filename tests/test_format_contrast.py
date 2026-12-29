"""Unit tests for researcher.format_contrast (Launchpoint 6-layer + matched Fisher contrast)."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest

import tests._safe_env  # noqa: F401
from researcher import format_contrast as FC


class TestFisherAndFDR(unittest.TestCase):
    def test_fisher_exact_matches_launchpoint_paper_table2_worked_examples(self):
        # Launchpoint Table 2 exact worked examples (n=10 vs n=10):
        # 1) "9/10 outliers vs 9/10 ordinary -> p = 1.00" (False lead!)
        self.assertAlmostEqual(FC.fisher_exact_two_sided(9, 1, 9, 1), 1.0, places=4)
        # 2) "8/10 outliers vs 2/10 ordinary -> p = 0.023"
        self.assertAlmostEqual(FC.fisher_exact_two_sided(8, 2, 2, 8), 0.02301, places=4)
        # 3) "9/10 outliers vs 3/10 ordinary -> p = 0.020"
        self.assertAlmostEqual(FC.fisher_exact_two_sided(9, 1, 3, 7), 0.01978, places=4)
        # 4) "8/10 outliers vs 3/10 ordinary -> p = 0.070"
        self.assertAlmostEqual(FC.fisher_exact_two_sided(8, 2, 3, 7), 0.06978, places=4)
        # 5) "7/10 outliers vs 4/10 ordinary -> p = 0.37"
        self.assertAlmostEqual(FC.fisher_exact_two_sided(7, 3, 4, 6), 0.36985, places=4)

    def test_benjamini_hochberg_monotonicity_and_bounds(self):
        ps = [0.001, 0.02, 0.50, 0.01, 1.0]
        qs = FC.benjamini_hochberg(ps)
        self.assertEqual(len(qs), len(ps))
        for q, p in zip(qs, ps):
            self.assertGreaterEqual(q, p - 1e-12)
            self.assertLessEqual(q, 1.0)
        # Lowest p gets lowest q
        self.assertAlmostEqual(qs[0], 0.005, places=6)
        self.assertAlmostEqual(qs[3], 0.025, places=6)


class TestMatchedCohortsAndContrast(unittest.TestCase):
    def test_select_matched_cohorts_pairs_1_to_1_from_same_account(self):
        items = []
        # Creator A: median 1000, 3 outliers >= 5000, 7 ordinary ~1000 -> yields 3 matched pairs
        for i, v in enumerate([800, 900, 950, 1000, 1050, 1100, 1200, 6000, 9000, 15000]):
            items.append({
                "id": f"a_{i}", "platform": "tiktok", "author": "CreatorA",
                "views": v, "published_at": 1700000000 + i * 86400, "title": f"Post {i}",
            })
        # Creator B: no outliers >= 5x median -> excluded
        for i, v in enumerate([1000, 1100, 1200, 1300, 1400, 1500]):
            items.append({
                "id": f"b_{i}", "platform": "tiktok", "author": "CreatorB",
                "views": v, "published_at": 1700000000 + i * 86400, "title": f"Flat {i}",
            })
        res = FC.select_matched_cohorts(items, outlier_mult=5.0, min_posts_per_account=6)
        self.assertEqual(res["accounts_matched"], 1)
        self.assertEqual(res["pairs_count"], 3)
        self.assertEqual(len(res["outliers"]), 3)
        self.assertEqual(len(res["ordinary"]), 3)
        # Every outlier is >= 5x median; no overlap with ordinary controls
        out_ids = {x["id"] for x in res["outliers"]}
        ord_ids = {x["id"] for x in res["ordinary"]}
        self.assertTrue(out_ids.isdisjoint(ord_ids))
        for o in res["outliers"]:
            self.assertGreaterEqual(o["views_vs_median"], 5.0)

    def test_teardown_prompt_blinds_views_and_account_name(self):
        prompt = FC.teardown_prompt([{
            "id": "yt:xyz", "platform": "youtube", "author": "SecretCreatorName99",
            "views": 9876543, "title": "How I shipped in 10 minutes", "duration": 25,
        }])
        self.assertNotIn("SecretCreatorName99", prompt)
        self.assertNotIn("9876543", prompt)
        self.assertIn("How I shipped in 10 minutes", prompt)
        self.assertIn("none_found", prompt)

    def test_parse_six_layer_enforces_seen_vs_none_found_and_meta_features(self):
        items = [{"id": "yt:1", "title": "Can this app save 5 hours?", "text": "", "duration": 22}]
        raw = json.dumps([{
            "v": 1,
            "layers": {
                "hook": {"status": "seen", "seen": "Opens on stopwatch showing 5 hours", "inferred": "Creates urgency"},
                "promise": {"status": "none_found", "seen": "", "inferred": "Should be wiped"},
                "sequence": {"status": "seen", "seen": "1. Problem 2. Demo 3. Result", "inferred": ""},
                "proof": {"status": "seen", "seen": "Live screen capture of app", "inferred": ""},
                "turn": {"status": "none_found", "seen": "none found", "inferred": ""},
                "response": {"status": "seen", "seen": "Comment LINK", "inferred": ""},
            },
            "features": {"proof_visual_demo_or_screen": True, "hook_explicit_question": True},
        }])
        parsed = FC.parse_six_layer(raw, items)
        rec = parsed["yt:1"]
        self.assertTrue(rec["parsed_ok"])
        self.assertEqual(rec["seen_layers_count"], 4)
        self.assertEqual(rec["layers"]["promise"], {"status": "none_found", "seen": "none found", "inferred": ""})
        self.assertEqual(rec["layers"]["turn"]["seen"], "none found")
        self.assertTrue(rec["features"]["proof_visual_demo_or_screen"])
        self.assertTrue(rec["features"]["short_under_35s"])
        self.assertTrue(rec["features"]["caption_has_question"])
        self.assertTrue(rec["features"]["caption_has_number"])

    def test_compare_cohorts_identifies_fixed_and_catches_false_leads(self):
        def _td(i, **feats):
            return {
                "id": f"v_{i}",
                "layers": {l: {"status": "seen", "seen": "ok", "inferred": ""} for l in FC.LAYERS},
                "features": {k: bool(feats.get(k, False)) for k in FC.ALL_FEATURES},
            }
        # 12 outliers vs 12 ordinary:
        # - proof_visual_demo_or_screen: 11/12 vs 2/12 -> FIXED!
        # - hook_explicit_question: 10/12 vs 10/12 -> FALSE_LEAD!
        outliers = [_td(i, proof_visual_demo_or_screen=(i < 11), hook_explicit_question=(i < 10)) for i in range(12)]
        ordinary = [_td(100 + i, proof_visual_demo_or_screen=(i < 2), hook_explicit_question=(i < 10)) for i in range(12)]
        res = FC.compare_cohorts(outliers, ordinary)
        by_f = {r["feature"]: r for r in res["features"]}
        self.assertEqual(by_f["proof_visual_demo_or_screen"]["epistemic_label"], "FIXED")
        self.assertLess(by_f["proof_visual_demo_or_screen"]["fisher_p"], 0.002)
        self.assertEqual(by_f["hook_explicit_question"]["epistemic_label"], "FALSE_LEAD")
        self.assertAlmostEqual(by_f["hook_explicit_question"]["fisher_p"], 1.0, places=4)

        spec = FC.build_format_spec(res, outliers, ordinary, name="Demo Format")
        self.assertEqual([x["feature"] for x in spec["FIXED"]], ["proof_visual_demo_or_screen"])
        self.assertIn("hook_explicit_question", [x["feature"] for x in spec["VARIABLE"]])
        self.assertTrue(spec["FIXED"][0]["citations"])

    def test_load_items_from_sqlite_reads_latest_views_and_readings(self):
        with tempfile.TemporaryDirectory() as td:
            dbp = os.path.join(td, "test.sqlite")
            con = sqlite3.connect(dbp)
            con.executescript("""
                CREATE TABLE items(id TEXT PRIMARY KEY, platform TEXT, url TEXT, title TEXT, text TEXT, author TEXT, author_followers INT, published_at TEXT, duration REAL);
                CREATE TABLE snapshots(item_id TEXT, views INT);
                CREATE TABLE format_readings(item_id TEXT PRIMARY KEY, data TEXT);
                INSERT INTO items VALUES('yt:1','youtube','https://y/1','Demo 1','cap','alice',1000,'2026-12-20T00:00:00Z',24);
                INSERT INTO snapshots VALUES('yt:1', 500), ('yt:1', 12000);
                INSERT INTO format_readings VALUES('yt:1', '{"visual":"screen demo"}');
            """)
            con.commit()
            con.close()
            rows = FC.load_items_from_sqlite(dbp)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["views"], 12000)
            self.assertEqual(rows[0]["reading"]["visual"], "screen demo")


if __name__ == "__main__":
    unittest.main()
