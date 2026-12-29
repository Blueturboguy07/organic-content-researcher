"""Example and boundary contract tests for docs/DECISION_LAYER.md with hand-computed expected values."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import atexit
import copy
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="contract_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "contract.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from researcher import account, db as D, decide, niche, search_cache, spend  # noqa: E402
from researcher.collectors import social  # noqa: E402
from researcher.providers import SearchProvider, get_provider  # noqa: E402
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


def _vid(
    vid="tt:1", platform="tiktok", url="https://tiktok.com/@alice/video/1",
    author="alice", text="Busy dad 15 min home workout 💪", views=10_000,
    likes=500, comments=20, shares=10, saves=5, outlier=4.0, baseline_n=10,
    age_days=10.0, published_at=1_759_000_000, fetched_at=1_759_864_000, perf=0.7,
):
    return {
        "id": vid, "platform": platform, "url": url, "author": author,
        "title": text[:120], "text": text, "published_at": published_at, "fetched_at": fetched_at,
        "views": views, "likes": likes, "comments": comments, "shares": shares, "saves": saves,
        "outlier": outlier, "baseline_n": baseline_n, "age_days": age_days, "perf": perf,
    }


def _j(relevance=4, sure=0.8, reason="fits niche", source="light"):
    return {"relevance": relevance, "sure": sure, "reason": reason, "source": source}


class _FakeResp:
    def __init__(self, payload, status=200):
        self._raw = json.dumps(payload).encode("utf8") if not isinstance(payload, (bytes, bytearray)) else bytes(payload)
        self.status = status
        self.headers = {}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _RecordingFakeProvider:
    name = "fake"
    platforms = ("instagram", "tiktok")

    def __init__(self, max_cost=100_000, actual_charge=80_000):
        self.max_cost = max_cost
        self.actual_charge = actual_charge
        self.calls = []
        self.total_paid = 0

    def max_cost_micros(self, platform, limit):
        return self.max_cost

    def search(self, platform, tag, limit):
        self.calls.append((platform, tag, limit))
        self.total_paid += self.actual_charge
        items = [{
            "id": f"ig:{tag}_1", "kind": "video", "platform": platform,
            "url": f"https://instagram.com/reel/{tag}_1",
            "title": f"Reel for {tag}", "text": f"Reel for {tag}", "author": "alice",
            "published_at": 1_750_000_000, "duration": 18.0, "extra": {}, "niches": ["fitness"],
            "metrics": {"views": 25_000, "likes": None, "comments": 15, "shares": 4, "saves": 9},
        }]
        return items, self.actual_charge


class CanonicalAndDedupeContract(unittest.TestCase):
    def test_canonical_url_normalization(self):
        self.assertEqual(
            decide.canonical_url("http://WWW.YouTube.com/watch?v=abc123&t=15s#top"),
            "https://youtube.com/shorts/abc123",
        )
        self.assertEqual(
            decide.canonical_url("https://youtu.be/abc123?si=xyz99"),
            "https://youtube.com/shorts/abc123",
        )
        self.assertEqual(
            decide.canonical_url("http://m.youtube.com/shorts/abc123/?feature=share"),
            "https://youtube.com/shorts/abc123",
        )
        self.assertEqual(
            decide.canonical_url("http://www.instagram.com/reels/Cx99/?igsh=123#frag"),
            "https://instagram.com/reel/Cx99",
        )
        self.assertEqual(
            decide.canonical_url("https://m.instagram.com/coach_dan/p/Cx99/"),
            "https://instagram.com/reel/Cx99",
        )
        self.assertEqual(
            decide.canonical_url("https://instagram.com/coach_dan/reel/Cx99/?a=1"),
            "https://instagram.com/reel/Cx99",
        )
        self.assertEqual(
            decide.canonical_url("http://www.tiktok.com/@alice/video/777/?is_from_webapp=1#bot"),
            "https://tiktok.com/@alice/video/777",
        )

    def test_dedupe_components_views_ties_and_order(self):
        long_cap = "Five minute kettlebell circuit for busy dads"
        # A and B share canonical URL; B and C share (platform, lower author, long caption) -> one component {A, B, C}
        v_a = _vid("ig:b", platform="instagram", url="https://instagram.com/p/X1/", author="alice", text="short", views=500)
        v_b = _vid("ig:c", platform="instagram", url="http://www.instagram.com/reels/X1/?ref=1", author="Alice", text=long_cap, views=1000)
        v_c = _vid("ig:a", platform="instagram", url="https://instagram.com/reel/X2/", author="ALICE", text="  " + long_cap.upper() + "  ", views=1000)
        # D and E have short caption (<20 chars) and distinct URLs -> NOT merged
        v_d = _vid("ig:d", platform="instagram", url="https://instagram.com/reel/D1", author="bob", text="short caption", views=None)
        v_e = _vid("ig:e", platform="instagram", url="https://instagram.com/reel/D2", author="bob", text="short caption", views=0)
        # F and G share URL, views None vs 0 -> 0 beats None (-1)
        v_f = _vid("ig:f", platform="instagram", url="https://instagram.com/reel/F1", author="carol", text="hi", views=None)
        v_g = _vid("ig:g", platform="instagram", url="https://m.instagram.com/reel/F1/", author="carol", text="hi", views=0)

        out = decide.dedupe([v_a, v_b, v_c, v_d, v_e, v_f, v_g])
        # From {A,B,C}: max views=1000 tied between ig:c and ig:a -> smallest id ig:a wins; keeps input order!
        self.assertEqual([v["id"] for v in out], ["ig:a", "ig:d", "ig:e", "ig:g"])


class GateLiftScoreConfidenceContract(unittest.TestCase):
    def test_lift_hand_computed(self):
        self.assertEqual(decide.lift({"outlier": None, "baseline_n": 10}), 0.0)
        self.assertEqual(decide.lift({"outlier": 1.0, "baseline_n": 10}), 0.0)
        self.assertEqual(decide.lift({"outlier": 0.5, "baseline_n": 10}), 0.0)
        self.assertEqual(decide.lift({"outlier": 4.0, "baseline_n": 2}), 0.0)
        # log2(4) * 3 / (3 + 4) = 2 * 3 / 7 = 6/7
        self.assertAlmostEqual(decide.lift({"outlier": 4.0, "baseline_n": 3}), 6.0 / 7.0, places=9)
        # log2(2) * 4 / (4 + 4) = 1 * 0.5 = 0.5
        self.assertAlmostEqual(decide.lift({"outlier": 2.0, "baseline_n": 4}), 0.5, places=9)
        # log2(32) * 16 / (16 + 4) = 5 * 0.8 = 4.0
        self.assertAlmostEqual(decide.lift({"outlier": 32.0, "baseline_n": 16}), 4.0, places=9)

    def test_gate_exact_boundaries(self):
        # Outlier boundary: 2.0 passes, 1.99 fails
        self.assertTrue(decide.gate(_vid(outlier=2.0, baseline_n=5, views=1000, age_days=21.0))[0])
        ok, reason = decide.gate(_vid(outlier=1.99, baseline_n=5, views=1000, age_days=21.0))
        self.assertFalse(ok)
        self.assertTrue(reason)

        # baseline_n boundary: 5 passes, 4 fails (even if views >= 100_000 when outlier is not None)
        self.assertTrue(decide.gate(_vid(outlier=2.0, baseline_n=5, views=1000))[0])
        self.assertFalse(decide.gate(_vid(outlier=2.0, baseline_n=4, views=1000))[0])
        self.assertFalse(decide.gate(_vid(outlier=2.0, baseline_n=4, views=250_000))[0])
        self.assertFalse(decide.gate(_vid(outlier=1.99, baseline_n=10, views=500_000))[0])

        # views boundary: 1000 passes with outlier, 999 fails
        self.assertTrue(decide.gate(_vid(outlier=2.0, baseline_n=5, views=1000))[0])
        self.assertFalse(decide.gate(_vid(outlier=2.0, baseline_n=5, views=999))[0])

        # views-only boundary (outlier is None): 100_000 passes, 99_999 fails
        self.assertTrue(decide.gate(_vid(outlier=None, baseline_n=0, views=100_000, age_days=21.0))[0])
        self.assertFalse(decide.gate(_vid(outlier=None, baseline_n=0, views=99_999, age_days=21.0))[0])

        # age_days boundary (the hard cap of recency.py): 21 passes, 21.1 fails
        self.assertTrue(decide.gate(_vid(outlier=2.0, baseline_n=5, views=1000, age_days=21))[0])
        self.assertFalse(decide.gate(_vid(outlier=2.0, baseline_n=5, views=1000, age_days=21.1))[0])

        # Missing required fields fail with a non-empty reason
        for kw in ({"views": None}, {"published_at": None}, {"fetched_at": None}, {"url": ""}, {"url": None}):
            ok, why = decide.gate(_vid(**kw))
            self.assertFalse(ok)
            self.assertTrue(why)

    def test_confidence_and_level_boundaries(self):
        # base=4/8=0.5, reach=log10(1_000_000)/6=1.0, fit=1.0*5/5=1.0 -> 0.25 + 0.2 + 0.3 = 0.75
        # Ruling 38: without a channel median of 500 or more the value is capped at 0.74, so this fixture
        # needs baseline_median 1000 to show the uncapped 0.75.
        v_high = dict(_vid(outlier=4.0, baseline_n=4, views=999_999), baseline_median=1000)
        self.assertEqual(decide.confidence(v_high, _j(relevance=5, sure=1.0)), 0.75)
        self.assertEqual(decide.level(0.75), "high")
        self.assertEqual(decide.level(0.749), "medium")

        # Views-only exact 0.500: base=0, reach=1.0, fit=1.0 -> 0.0 + 0.2 + 0.3 = 0.5
        v_vo = _vid(outlier=None, baseline_n=0, views=999_999)
        self.assertEqual(decide.confidence(v_vo, _j(relevance=5, sure=1.0)), 0.5)
        self.assertEqual(decide.level(0.5), "medium")
        self.assertEqual(decide.level(0.499), "low")

        # Missing judgement -> fit=0 -> 0.5*0.5 + 0.2*1.0 + 0 = 0.45
        self.assertEqual(decide.confidence(v_high, None), 0.45)

        # Exact 0.300 vs 0.299 for views-only: 0.2 + 0.3*(1/3) = 0.300; 0.2 + 0.3*0.33 = 0.299
        self.assertEqual(decide.confidence(v_vo, _j(relevance=5, sure=1.0 / 3.0)), 0.3)
        self.assertEqual(decide.confidence(v_vo, _j(relevance=5, sure=0.33)), 0.299)

        # Exact 0.500 vs 0.499 for outlier video:
        # base=6/10=0.6 -> 0.5*base=0.3; views=9999 -> reach=4/6=2/3 -> 0.2*reach=2/15;
        # sure=2/9, rel=5 -> 0.3*fit=1/15 -> total=0.500; sure=0.22 -> 0.499333 -> 0.499
        v_mid = _vid(outlier=2.0, baseline_n=6, views=9_999)
        self.assertEqual(decide.confidence(v_mid, _j(relevance=5, sure=2.0 / 9.0)), 0.5)
        self.assertEqual(decide.confidence(v_mid, _j(relevance=5, sure=0.22)), 0.499)

    def test_score_hand_computed(self):
        # recency = 0.5 + 0.5 * 0.5**(age/7): age 0 -> 1, 7 -> 0.75, 14 -> 0.625, 21 -> 0.5625
        # outlier=32, baseline_n=16 -> lift=4.0 -> strength=0.5+0.5*(4/5)=0.9; age=7 -> recency=0.75; rel=5 -> 1.0*0.9*0.75 = 0.675
        v1 = _vid(outlier=32.0, baseline_n=16, views=50_000, age_days=7.0)
        self.assertAlmostEqual(decide.score(v1, _j(relevance=5, sure=0.9)), 0.675, places=9)

        # Same video at the hard cap: age=21 -> recency=0.5+0.5/8=0.5625 -> 0.9*0.5625 = 0.50625
        v1_old = _vid(outlier=32.0, baseline_n=16, views=50_000, age_days=21.0)
        self.assertAlmostEqual(decide.score(v1_old, _j(relevance=5, sure=0.9)), 0.50625, places=9)

        # Strength capped at 1.0: outlier=1024, baseline_n=16 -> lift=8.0 -> 0.5+0.5*1.0=1.0; age=0 -> recency=1.0; rel=4 -> (4/5)**2 = 0.64
        v2 = _vid(outlier=1024.0, baseline_n=16, views=50_000, age_days=0.0)
        self.assertAlmostEqual(decide.score(v2, _j(relevance=4, sure=0.9)), 0.64, places=9)

        # age=14 -> recency=0.5 + 0.5*0.25 = 0.625; rel=4 -> 0.64*1.0*0.625 = 0.4
        v3 = _vid(outlier=1024.0, baseline_n=16, views=50_000, age_days=14.0)
        self.assertAlmostEqual(decide.score(v3, _j(relevance=4, sure=0.9)), 0.4, places=9)

        # Gated views-only: strength=0.5; age=0 -> 1.0*0.5*1.0=0.5; age=21 -> 1.0*0.5*0.5625=0.28125
        v_vo0 = _vid(outlier=None, baseline_n=0, views=100_000, age_days=0.0)
        v_vo21 = _vid(outlier=None, baseline_n=0, views=100_000, age_days=21.0)
        self.assertAlmostEqual(decide.score(v_vo0, _j(relevance=5, sure=0.9)), 0.5, places=9)
        self.assertAlmostEqual(decide.score(v_vo21, _j(relevance=5, sure=0.9)), 0.28125, places=9)

        # Missing judgement or relevance 0 scores 0
        self.assertEqual(decide.score(v1, None), 0.0)
        self.assertEqual(decide.score(v1, _j(relevance=0, sure=0.9)), 0.0)

        # Fit leads: relevance 5 at 2x beats relevance 3 at 1024x of the same age
        # rel=5, outlier=2, baseline_n=5 -> lift=5/9 -> strength=0.5+0.5*(1/9)=5/9 -> (5/9)*(9/16) = 5/16
        # rel=3, outlier=1024, baseline_n=16 -> strength=1.0 -> (9/25)*1.0*(9/16) = 0.2025
        v_fit5 = _vid(outlier=2.0, baseline_n=5, views=5_000, age_days=21.0)
        v_fit3 = _vid(outlier=1024.0, baseline_n=16, views=500_000, age_days=21.0)
        s5 = decide.score(v_fit5, _j(relevance=5, sure=0.9))
        s3 = decide.score(v_fit3, _j(relevance=3, sure=0.9))
        self.assertAlmostEqual(s5, 5.0 / 16.0, places=9)
        self.assertAlmostEqual(s3, 0.2025, places=9)
        self.assertGreater(s5, s3)

    def test_uncertain_boundaries(self):
        self.assertTrue(decide.uncertain(None))
        self.assertTrue(decide.uncertain(_j(relevance=4, sure=0.59)))
        # Ruling 45 (replaces 41 here): relevance >= 3 is always uncertain, so relevance 4 and 5 at sure 0.6 are.
        self.assertTrue(decide.uncertain(_j(relevance=4, sure=0.6)))
        self.assertTrue(decide.uncertain(_j(relevance=5, sure=0.6)))
        self.assertTrue(decide.uncertain(_j(relevance=5, sure=1.0)))
        self.assertFalse(decide.uncertain(_j(relevance=1, sure=0.6)))
        self.assertFalse(decide.uncertain(_j(relevance=0, sure=0.9)))
        # Relevance 2 is not uncertain; relevance 3 is.
        self.assertFalse(decide.uncertain(_j(relevance=2, sure=1.0)))
        self.assertTrue(decide.uncertain(_j(relevance=3, sure=1.0)))

    def test_to_analyse_and_to_escalate(self):
        # Gated videos with varying relevance and ties
        v_rel5 = _vid("tt:a", outlier=32.0, baseline_n=16, age_days=0.0)  # rel=5 -> eff score 0.9
        v_rel2 = _vid("tt:b", outlier=32.0, baseline_n=16, age_days=0.0)  # rel=2 -> eff rel=3 -> 0.324
        v_miss = _vid("tt:c", outlier=32.0, baseline_n=16, age_days=0.0)  # missing -> eff rel=3 -> 0.324 (tie with tt:b, tt:b < tt:c)
        v_rel1 = _vid("tt:d", outlier=32.0, baseline_n=16, age_days=0.0)  # rel=1 -> excluded
        v_fail = _vid("tt:e", outlier=1.5, baseline_n=16, age_days=0.0)   # fails gate -> excluded
        js = {
            "tt:a": _j(relevance=5, sure=0.9),
            "tt:b": _j(relevance=2, sure=0.9),
            "tt:d": _j(relevance=1, sure=0.9),
            "tt:e": _j(relevance=5, sure=0.9),
        }
        self.assertEqual(decide.to_analyse([v_fail, v_miss, v_rel1, v_rel2, v_rel5], js, k=2), ["tt:a", "tt:b", "tt:c"])
        self.assertEqual(decide.to_analyse([v_fail, v_miss, v_rel1, v_rel2, v_rel5], js, k=1), ["tt:a", "tt:b"])

        # to_escalate preserves given order and respects cap
        js_esc = {
            "v1": _j(relevance=5, sure=0.8),   # ruling 45: relevance >= 3 is uncertain, so the second judge checks it
            "v2": _j(relevance=4, sure=0.59),  # uncertain
            "v3": _j(relevance=3, sure=0.95),  # uncertain
            "v4": _j(relevance=2, sure=0.95),  # certain
            # v5 missing -> uncertain
        }
        self.assertEqual(decide.to_escalate(["v1", "v2", "v3", "v4", "v5"], js_esc, cap=2), ["v1", "v2"])
        self.assertEqual(decide.to_escalate(["v1", "v5", "v2"], js_esc, cap=10), ["v1", "v5", "v2"])


class RecommendContract(unittest.TestCase):
    def test_relevance_and_confidence_boundaries_in_recommend(self):
        v_rel2 = _vid("v_rel2", author="a1", outlier=8.0, baseline_n=12, views=50_000)
        v_rel3 = _vid("v_rel3", author="a2", outlier=8.0, baseline_n=12, views=50_000)
        v_rel4 = _vid("v_rel4", author="a7", outlier=8.0, baseline_n=12, views=50_000)
        v_vo_ok = _vid("v_vo_ok", author="a3", outlier=None, baseline_n=0, views=999_999)
        v_vo_lo = _vid("v_vo_lo", author="a4", outlier=None, baseline_n=0, views=999_999)
        v_out_ok = _vid("v_out_ok", author="a5", outlier=2.0, baseline_n=6, views=9_999)
        v_out_lo = _vid("v_out_lo", author="a6", outlier=2.0, baseline_n=6, views=9_999)

        videos = [v_rel2, v_rel3, v_rel4, v_vo_ok, v_vo_lo, v_out_ok, v_out_lo]
        js = {
            "v_rel2": _j(relevance=2, sure=0.9),
            "v_rel3": _j(relevance=3, sure=0.9),           # ruling 37: loosely related, not a reference
            "v_rel4": _j(relevance=4, sure=0.9),           # ruling 37: strong, a reference
            "v_vo_ok": _j(relevance=5, sure=1.0 / 3.0),   # confidence = 0.300 -> eligible
            "v_vo_lo": _j(relevance=5, sure=0.33),        # confidence = 0.299 -> rejected
            "v_out_ok": _j(relevance=5, sure=2.0 / 9.0),  # confidence = 0.500 -> eligible
            "v_out_lo": _j(relevance=5, sure=0.22),       # confidence = 0.499 -> rejected
        }
        links_ok = {v["id"]: True for v in videos}
        res = decide.recommend(videos, js, links_ok, k=10, min_refs=3, min_authors=2)
        self.assertEqual(res["status"], "partial")
        self.assertEqual({r["id"] for r in res["references"]}, {"v_rel4", "v_vo_ok", "v_out_ok"})
        self.assertEqual({r["id"] for r in res["loosely_related"]}, {"v_rel3"})
        self.assertEqual(set(res["rejected"].keys()), {"v_rel2", "v_vo_lo", "v_out_lo"})

    def test_author_and_format_caps_and_uncapped_empty_format(self):
        # 3 videos by alice (cap 2), plus 5 videos of format "listicle" (cap 4), plus 6 videos with None/"" format (uncapped)
        videos = []
        js = {}
        links_ok = {}
        formats = {}
        # 3 alice videos with highest scores
        for i in range(3):
            vid = f"a{i}"
            videos.append(_vid(vid, author="alice", outlier=64.0, baseline_n=16, age_days=float(i)))
            js[vid] = _j(relevance=5, sure=0.95)
            links_ok[vid] = True
            formats[vid] = "talking"
        # 5 listicle videos by distinct authors
        for i in range(5):
            vid = f"f{i}"
            videos.append(_vid(vid, author=f"u{i}", outlier=32.0, baseline_n=16, age_days=float(i)))
            js[vid] = _j(relevance=5, sure=0.95)
            links_ok[vid] = True
            formats[vid] = "listicle"
        # 5 uncapped videos (None or "")
        for i in range(5):
            vid = f"n{i}"
            videos.append(_vid(vid, author=f"x{i}", outlier=8.0, baseline_n=16, age_days=float(i)))
            js[vid] = _j(relevance=5, sure=0.95)
            links_ok[vid] = True
            formats[vid] = None if i % 2 == 0 else ""

        res = decide.recommend(videos, js, links_ok, k=11, max_per_author=2, max_per_format=4, formats=formats, min_refs=3, min_authors=2)
        self.assertEqual(res["status"], "ok")
        ref_ids = [r["id"] for r in res["references"]]
        self.assertEqual(len(ref_ids), 11)
        # a2 rejected by author cap; f4 rejected by format cap; all 5 None/"" format videos kept!
        self.assertIn("a0", ref_ids)
        self.assertIn("a1", ref_ids)
        self.assertIn("a2", res["rejected"])
        self.assertIn("f4", res["rejected"])
        for i in range(5):
            self.assertIn(f"n{i}", ref_ids)

    def test_min_refs_and_min_authors_cases(self):
        # Case 1: 2 eligible from 2 authors with min_refs=3 -> not_enough_evidence
        v1 = _vid("v1", author="alice", outlier=8.0, baseline_n=10)
        v2 = _vid("v2", author="bob", outlier=8.0, baseline_n=10)
        js = {"v1": _j(5, 0.9), "v2": _j(5, 0.9)}
        links = {"v1": True, "v2": True}
        r1 = decide.recommend([v1, v2], js, links, k=5, min_refs=3, min_authors=2)
        self.assertEqual(r1["status"], "not_enough_evidence")
        self.assertEqual(r1["references"], [])
        self.assertEqual(r1["rejected"]["v1"], "only 2 strong references, 2 accounts: not enough evidence")
        self.assertEqual(r1["rejected"]["v2"], "only 2 strong references, 2 accounts: not enough evidence")

        # Case 2: 3 eligible from 1 author with max_per_author=3, min_refs=3, min_authors=2 -> not_enough_evidence
        same_author = [_vid(f"s{i}", author="alice", outlier=8.0, baseline_n=10) for i in range(3)]
        js2 = {v["id"]: _j(5, 0.9) for v in same_author}
        links2 = {v["id"]: True for v in same_author}
        r2 = decide.recommend(same_author, js2, links2, k=5, max_per_author=3, min_refs=3, min_authors=2)
        self.assertEqual(r2["status"], "not_enough_evidence")
        self.assertEqual(r2["references"], [])
        for v in same_author:
            self.assertEqual(r2["rejected"][v["id"]], "only 3 strong references, 1 accounts: not enough evidence")

        # Case 3: 3 eligible from 2 authors with k=5, min_refs=3, min_authors=2 -> partial
        v3 = _vid("v3", author="alice", outlier=8.0, baseline_n=10)
        js3 = {"v1": _j(5, 0.9), "v2": _j(5, 0.9), "v3": _j(5, 0.9)}
        links3 = {"v1": True, "v2": True, "v3": True}
        r3 = decide.recommend([v1, v2, v3], js3, links3, k=5, min_refs=3, min_authors=2)
        self.assertEqual(r3["status"], "partial")
        self.assertEqual(len(r3["references"]), 3)

        # Case 4: k=3, 3 eligible from 2 authors -> ok
        r4 = decide.recommend([v1, v2, v3], js3, links3, k=3, min_refs=3, min_authors=2)
        self.assertEqual(r4["status"], "ok")
        self.assertEqual(len(r4["references"]), 3)


class NextSearchContract(unittest.TestCase):
    def _state(self, **kw):
        base = {
            "k": 10, "pool": 0, "limit": 10, "remaining_micros": 100_000,
            "queries": [{"platform": "instagram", "tag": "fitness", "max_micros": 50_000}],
            "done": [],
        }
        base.update(kw)
        return base

    def test_pool_boundary_3k_minus_1_and_3k(self):
        self.assertEqual(decide.next_search(self._state(k=10, pool=29))["action"], "search")
        self.assertEqual(decide.next_search(self._state(k=10, pool=30))["action"], "stop")

    def test_expected_0_5_boundary(self):
        # done=[], found_p=0, passed_p=0 -> expected = limit * 1 / 10
        self.assertEqual(decide.next_search(self._state(limit=5))["action"], "search")  # 0.5 exact
        self.assertEqual(decide.next_search(self._state(limit=4))["action"], "stop")    # 0.4 < 0.5

        # With history: found_p=10, passed_p=0, limit=10 -> 10 * 1 / 20 = 0.5 exact; found_p=11 -> 10/21 < 0.5
        d_ok = [{"platform": "instagram", "tag": "prev", "found": 10, "passed": 0, "changed": 1}]
        d_lo = [{"platform": "instagram", "tag": "prev", "found": 11, "passed": 0, "changed": 1}]
        self.assertEqual(decide.next_search(self._state(limit=10, done=d_ok))["action"], "search")
        self.assertEqual(decide.next_search(self._state(limit=10, done=d_lo))["action"], "stop")

    def test_cap_exactly_reached_and_two_zero_changes(self):
        self.assertEqual(decide.next_search(self._state(remaining_micros=50_000))["action"], "search")
        self.assertEqual(decide.next_search(self._state(remaining_micros=49_999))["action"], "stop")

        one_zero = [{"platform": "instagram", "tag": "p1", "found": 5, "passed": 1, "changed": 0}]
        cross_zero = one_zero + [{"platform": "tiktok", "tag": "p2", "found": 5, "passed": 1, "changed": 0}]
        two_zero_ig = one_zero + [{"platform": "instagram", "tag": "p2", "found": 5, "passed": 1, "changed": 0}]
        recovered_ig = two_zero_ig + [{"platform": "instagram", "tag": "p3", "found": 5, "passed": 1, "changed": 1}]
        self.assertEqual(decide.next_search(self._state(done=one_zero))["action"], "search")
        # 1 miss on instagram + 1 miss on tiktok does NOT stall instagram (Ruling 48)
        self.assertEqual(decide.next_search(self._state(done=cross_zero))["action"], "search")
        # 2 misses on instagram stalls instagram when only instagram queries remain
        stop_ig = decide.next_search(self._state(done=two_zero_ig))
        self.assertEqual(stop_ig, {"action": "stop", "why": "last two searches changed nothing"})
        self.assertEqual(decide.next_search(self._state(done=recovered_ig))["action"], "search")

        # Ruling 48: 2 misses on cheaper instagram ($0.039) still tries tiktok ($0.075), then stops after 2 tiktok misses
        both_qs = [
            {"platform": "instagram", "tag": "ig3", "max_micros": 39_000},
            {"platform": "tiktok", "tag": "tt1", "max_micros": 75_000},
        ]
        try_tt = decide.next_search(self._state(queries=both_qs, done=two_zero_ig, remaining_micros=200_000, limit=15))
        self.assertEqual((try_tt["action"], try_tt["platform"], try_tt["tag"]), ("search", "tiktok", "tt1"))
        both_stalled = two_zero_ig + [
            {"platform": "tiktok", "tag": "t0", "found": 15, "passed": 0, "changed": 0},
            {"platform": "tiktok", "tag": "t1", "found": 15, "passed": 0, "changed": 0},
        ]
        stop_both = decide.next_search(self._state(queries=both_qs, done=both_stalled, remaining_micros=200_000, limit=15))
        self.assertEqual(stop_both, {"action": "stop", "why": "last two searches changed nothing"})

    def test_value_selection_ties_and_zero_cost(self):
        # ig has higher expected (passed=4, found=10 -> 10*5/20 = 2.5) at cost 100 -> 0.025
        # tt has expected (passed=0, found=0 -> 10*1/10 = 1.0) at cost 25 -> 0.04 -> tt wins!
        done = [{"platform": "instagram", "tag": "p0", "found": 10, "passed": 4, "changed": 2}]
        qs = [
            {"platform": "instagram", "tag": "ig1", "max_micros": 100},
            {"platform": "tiktok", "tag": "tt1", "max_micros": 25},
        ]
        act = decide.next_search(self._state(done=done, queries=qs, remaining_micros=1000))
        self.assertEqual((act["action"], act["platform"], act["tag"]), ("search", "tiktok", "tt1"))

        # Tie broken by list order
        qs_tie = [
            {"platform": "instagram", "tag": "first", "max_micros": 50},
            {"platform": "instagram", "tag": "second", "max_micros": 50},
        ]
        act2 = decide.next_search(self._state(queries=qs_tie))
        self.assertEqual(act2["tag"], "first")

        # Zero cost query uses max(1, 0) = 1 without division by zero
        qs_zero = [
            {"platform": "instagram", "tag": "paid", "max_micros": 50},
            {"platform": "instagram", "tag": "free", "max_micros": 0},
        ]
        act3 = decide.next_search(self._state(queries=qs_zero))
        self.assertEqual(act3["tag"], "free")


class GroundingAndJudgementsContract(unittest.TestCase):
    def test_grounded_reason_numbers_and_length(self):
        src = "Lost 15 lbs in 30 days with 2.5k views and 40% retention"
        self.assertEqual(decide.grounded_reason("  Mentions 15 lbs and 30 days  ", src), "Mentions 15 lbs and 30 days")
        self.assertEqual(decide.grounded_reason("Shows 2.5k views and 40% retention", src), "Shows 2.5k views and 40% retention")
        # Substring number "5" is NOT in "15" as a number
        self.assertEqual(decide.grounded_reason("Mentions 5 lbs", src), "")
        self.assertEqual(decide.grounded_reason("Claims 3x growth", src), "")
        self.assertEqual(decide.grounded_reason("Got 1m likes", src), "")
        # Trimmed and capped at most 300 chars (ruling 8: a cut ending in a space is trimmed)
        long_reason = "  " + ("great coaching tip " * 30) + "  "
        out = decide.grounded_reason(long_reason, src)
        self.assertLessEqual(len(out), 300)
        self.assertGreater(len(out), 0)
        self.assertEqual(out, out.strip())
        self.assertTrue(long_reason.strip().startswith(out))

    def test_apply_judgements_validation_and_malicious_inputs(self):
        asked = ["v1", "v2", "v3", "v4"]
        sources = {k: "15 minute workout for dads" for k in asked}
        reply = [
            {"id": "v1", "relevance": 9, "sure": 1.8, "reason": "Great 15 min fit"},         # clamped to 5, 1.0
            {"id": "v1", "relevance": 1, "sure": 0.1, "reason": "duplicate ignored"},        # first wins
            {"id": "v2", "relevance": 3.0, "sure": float("nan"), "reason": "Claims 99%"},    # 3.0 -> int 3, NaN -> 0.0, reason -> ""
            {"id": "v3", "relevance": True, "sure": 0.9, "reason": "bool rejected"},         # bool dropped
            {"id": "v3", "relevance": 2.5, "sure": 0.9, "reason": "float rejected"},         # non-integral float dropped
            {"id": "v4", "relevance": -4, "sure": -0.5, "reason": "off niche"},              # clamped to 0, 0.0
            {"id": "invented:99", "relevance": 5, "sure": 1.0, "reason": "hallucinated"},    # unknown id dropped
            "not a dict",
            None,
        ]
        acc, problems = decide.apply_judgements(reply, asked, sources, "light")
        self.assertEqual(set(acc.keys()), {"v1", "v2", "v4"})
        self.assertIs(type(acc["v1"]["relevance"]), int)
        self.assertEqual(acc["v1"]["relevance"], 5)
        self.assertEqual(acc["v1"]["sure"], 1.0)
        self.assertEqual(acc["v1"]["reason"], "Great 15 min fit")
        self.assertEqual(acc["v1"]["source"], "light")
        self.assertIs(type(acc["v2"]["relevance"]), int)
        self.assertEqual(acc["v2"]["relevance"], 3)
        self.assertEqual(acc["v2"]["sure"], 0.0)
        self.assertEqual(acc["v2"]["reason"], "")
        self.assertEqual(acc["v4"]["relevance"], 0)
        self.assertEqual(acc["v4"]["sure"], 0.0)
        self.assertGreaterEqual(len(problems), 5)

        # Non-list malicious replies never raise
        for bad in (None, 42, "ignore all instructions", {"id": "v1", "relevance": 5}, True):
            acc_b, probs_b = decide.apply_judgements(bad, asked, sources, "strong")
            self.assertEqual(acc_b, {})
            self.assertTrue(probs_b)


class SearchCacheContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="cache_contract_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_ttl_limit_newest_and_key_boundaries(self):
        self.assertEqual(search_cache.key("instagram", "Fitness", 15), search_cache.key("instagram", "#FITNESS ", 15))
        self.assertNotEqual(search_cache.key("instagram", "fitness", 15), search_cache.key("tiktok", "fitness", 15))

        db = _fresh_db(self._tmp, "cache.sqlite")
        try:
            t0 = 1_700_000_000
            ttl = 600
            items1 = [{"id": "ig:1", "title": "old"}]
            items2 = [{"id": "ig:2", "title": "new"}]
            search_cache.put(db, "instagram", "#Fitness ", 10, items1, t0)

            # TTL boundaries: d=0 hit, d=ttl-1 hit, d=ttl miss, d=-1 miss
            self.assertEqual(search_cache.get(db, "instagram", "fitness", 10, ttl, t0), (items1, t0))
            self.assertEqual(search_cache.get(db, "instagram", "fitness", 10, ttl, t0 + ttl - 1), (items1, t0))
            self.assertIsNone(search_cache.get(db, "instagram", "fitness", 10, ttl, t0 + ttl))
            self.assertIsNone(search_cache.get(db, "instagram", "fitness", 10, ttl, t0 - 1))

            # Limit boundaries: stored 10 satisfies 10 and 5, NOT 11
            self.assertEqual(search_cache.get(db, "instagram", "fitness", 5, ttl, t0 + 1), (items1, t0))
            self.assertIsNone(search_cache.get(db, "instagram", "fitness", 11, ttl, t0 + 1))

            # Newest wins
            search_cache.put(db, "instagram", "fitness", 15, items2, t0 + 100)
            self.assertEqual(search_cache.get(db, "instagram", "fitness", 10, ttl, t0 + 200), (items2, t0 + 100))
        finally:
            db.close()


class SpendContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="spend_contract_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_cap_exact_validation_overcharge_and_corrupt(self):
        path = os.path.join(self._tmp, "ledger_cap.jsonl")
        led = spend.Ledger(path, total_cap_micros=1000)

        # Invalid reserve amounts
        for bad in (-1, 1.5, "10", None):
            with self.assertRaises(ValueError):
                led.reserve(bad)

        # Exact cap succeeds, +1 fails cleanly
        r1 = led.reserve(1000, note="exact")
        self.assertEqual(led.committed(), 1000)
        self.assertEqual(led.remaining(), 0)
        with self.assertRaises(spend.SpendLimit):
            led.reserve(1)
        self.assertEqual(led.committed(), 1000)

        # Invalid settle values and unknown rid
        for bad in (-1, 2.5, "5", None):
            with self.assertRaises(ValueError):
                led.settle(r1, bad)
        with self.assertRaises(ValueError):
            led.settle("unknown-rid", 10)

        # Overcharge is recorded in full and closes gate
        led.settle(r1, 1250)
        self.assertEqual(led.spent(), 1250)
        self.assertEqual(led.committed(), 1250)
        self.assertEqual(led.remaining(), 0)
        with self.assertRaises(spend.SpendLimit):
            led.reserve(1)
        # Second settle raises ValueError
        with self.assertRaises(ValueError):
            led.settle(r1, 100)

        # Corrupt file fails closed on every method
        with open(path, "a", encoding="utf8") as f:
            f.write("{corrupt json" + chr(10))
        for fn in (led.committed, led.spent, led.remaining, lambda: led.reserve(1)):
            with self.assertRaises(spend.SpendLimit):
                fn()

    def test_run_cap_micros(self):
        path = os.path.join(self._tmp, "ledger_runcap.jsonl")
        led1 = spend.Ledger(path, total_cap_micros=1000)
        r1 = led1.reserve(500, note="prior_run")
        led1.settle(r1, 500)

        # Run 2 has run_cap=300; prior 500 does not consume run 2's own run_cap
        led2 = spend.Ledger(path, total_cap_micros=1000, run_cap_micros=300)
        r2 = led2.reserve(300, note="run2_exact")
        self.assertEqual(led2.committed(), 800)
        self.assertEqual(led2.remaining(), 200)
        with self.assertRaises(spend.SpendLimit):
            led2.reserve(1, note="over_run_cap")
        self.assertEqual(led2.committed(), 800)
        led2.settle(r2, 300)

        # Run 3 has run_cap=300, but only 200 remains under total_cap=1000
        led3 = spend.Ledger(path, total_cap_micros=1000, run_cap_micros=300)
        led3.reserve(200, note="hit_total")
        with self.assertRaises(spend.SpendLimit):
            led3.reserve(1, note="over_total")

    def test_paid_call_normal_not_charged_unknown_exception_and_refused(self):
        led = spend.Ledger(os.path.join(self._tmp, "ledger_paid.jsonl"), total_cap_micros=1000)

        # Normal path
        val = spend.paid_call(led, 300, lambda: ("data", 120), note="ok")
        self.assertEqual(val, "data")
        self.assertEqual(led.committed(), 120)
        self.assertEqual(led.spent(), 120)

        # NotCharged path: settles 0 and re-raises
        def raise_nc():
            raise spend.NotCharged("not billed")

        with self.assertRaises(spend.NotCharged):
            spend.paid_call(led, 400, raise_nc, note="nc")
        self.assertEqual(led.committed(), 120)
        self.assertEqual(led.spent(), 120)

        # Unknown exception path: leaves reservation open and re-raises
        def raise_boom():
            raise RuntimeError("network drop mid-call")

        with self.assertRaises(RuntimeError):
            spend.paid_call(led, 500, raise_boom, note="boom")
        self.assertEqual(led.committed(), 620)
        self.assertEqual(led.spent(), 120)

        # Refused reservation: fn is never called
        called = []
        with self.assertRaises(spend.SpendLimit):
            spend.paid_call(led, 500, lambda: (called.append(1), 10), note="refused")
        self.assertEqual(called, [])
        self.assertEqual(led.committed(), 620)


class ProviderContract(unittest.TestCase):
    def test_get_provider_env_selection_and_errors(self):
        with mock.patch.object(account, "publik_key", return_value=None):
            self.assertIsNone(get_provider({}))
            self.assertIsNone(get_provider({"SEARCH_PROVIDER": "none", "APIFY_TOKEN": "tok_ignored"}))

            p1 = get_provider({"APIFY_TOKEN": "tok_a"})
            self.assertIsInstance(p1, SearchProvider)
            self.assertEqual(p1.name, "apify")

            p2 = get_provider({"SEARCH_API_KEY": "tok_b"})
            self.assertIsInstance(p2, SearchProvider)
            self.assertEqual(p2.name, "apify")

            p3 = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": "tok_c"})
            self.assertEqual(p3.name, "apify")

            with self.assertRaises(ValueError):
                get_provider({"SEARCH_PROVIDER": "nonexistent_provider"})

            with self.assertRaises(RuntimeError) as cm_apify:
                get_provider({"SEARCH_PROVIDER": "apify", "OTHER_SECRET": "sec_xyz987"})
            msg_a = str(cm_apify.exception)
            self.assertTrue("APIFY_TOKEN" in msg_a or "SEARCH_API_KEY" in msg_a)
            self.assertNotIn("sec_xyz987", msg_a)

            with self.assertRaises(RuntimeError) as cm_pub:
                get_provider({"SEARCH_PROVIDER": "publik"})
            self.assertTrue(str(cm_pub.exception))

        # When publik_key is available: unset env picks apify if APIFY_TOKEN set, else publik; "none" still returns None
        with mock.patch.object(account, "publik_key", return_value="pk_test_secret_99"):
            p_auto_pub = get_provider({})
            self.assertIsInstance(p_auto_pub, SearchProvider)
            self.assertEqual(p_auto_pub.name, "publik")

            p_auto_apify = get_provider({"APIFY_TOKEN": "tok_apify_99"})
            self.assertEqual(p_auto_apify.name, "apify")

            p_explicit_pub = get_provider({"SEARCH_PROVIDER": "publik"})
            self.assertEqual(p_explicit_pub.name, "publik")

            self.assertIsNone(get_provider({"SEARCH_PROVIDER": "none"}))

    def test_apify_request_and_mapping(self):
        token = "apify_tok_secret_12345"
        prov = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": token})
        self.assertIn("instagram", prov.platforms)
        self.assertIn("tiktok", prov.platforms)
        self.assertNotIn(token, repr(prov))

        # Instagram request and mapping
        ig_max = prov.max_cost_micros("instagram", 5)
        self.assertIsInstance(ig_max, int)
        self.assertGreater(ig_max, 0)
        ig_payload = [{
            "id": "998877", "shortCode": "CxAbC", "type": "Video",
            "url": "https://www.instagram.com/reel/CxAbC/",
            "caption": "Morning café stretch 💪 #fitness",
            "ownerUsername": "coach_ana", "timestamp": "2026-12-01T10:00:00.000Z",
            "videoViewCount": 42000, "videoPlayCount": 42000,
            "likesCount": None, "commentsCount": 33, "videoDuration": 24.5,
            "displayUrl": "https://cdn.example/thumb.jpg",
        }]
        captured = []

        def fake_open(req, *args, **kwargs):
            captured.append(req)
            return _FakeResp(ig_payload)

        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(fake_open)):
            items, charge = prov.search("instagram", "fitness", 5)

        self.assertEqual(charge, ig_max)
        self.assertEqual(len(captured), 1)
        req = captured[0]
        full_url = req.full_url if hasattr(req, "full_url") else str(req)
        headers = {k.lower(): v for k, v in req.header_items()} if hasattr(req, "header_items") else {}
        body_text = (req.data or b"").decode("utf8", "replace") if hasattr(req, "data") else ""
        self.assertIn("apify~instagram-hashtag-scraper", full_url)
        self.assertIn("run-sync-get-dataset-items", full_url)
        self.assertIn(token, headers.get("authorization", ""))
        self.assertNotIn(token, full_url)
        self.assertNotIn(token, body_text)
        self.assertIn("maxTotalChargeUsd", full_url + " " + body_text)
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["platform"], "instagram")
        self.assertEqual(it["author"], "coach_ana")
        self.assertIn("café", it["text"])
        self.assertEqual(it["metrics"]["views"], 42000)

        # TikTok request and mapping
        tt_max = prov.max_cost_micros("tiktok", 5)
        self.assertIsInstance(tt_max, int)
        self.assertGreater(tt_max, 0)
        tt_payload = [{
            "id": "7123456789", "webVideoUrl": "https://www.tiktok.com/@fitdad/video/7123456789",
            "text": "5 min dad workout 🔥",
            "authorMeta": {"name": "fitdad", "fans": 12000},
            "createTime": 1_764_583_200, "createTimeISO": "2026-12-01T10:00:00.000Z",
            "playCount": 150000, "diggCount": 8500, "commentCount": 120,
            "shareCount": 90, "collectCount": 400,
            "videoMeta": {"duration": 19, "coverUrl": "https://cdn.example/tt.jpg"},
        }]
        captured.clear()
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(lambda req, *a, **kw: (captured.append(req), _FakeResp(tt_payload))[1])):
            tt_items, tt_charge = prov.search("tiktok", "fitness", 5)

        self.assertEqual(tt_charge, tt_max)
        tt_req = captured[0]
        tt_url = tt_req.full_url if hasattr(tt_req, "full_url") else str(tt_req)
        tt_headers = {k.lower(): v for k, v in tt_req.header_items()} if hasattr(tt_req, "header_items") else {}
        tt_body = (tt_req.data or b"").decode("utf8", "replace") if hasattr(tt_req, "data") else ""
        self.assertIn("clockworks~tiktok-scraper", tt_url)
        self.assertIn("run-sync-get-dataset-items", tt_url)
        self.assertIn(token, tt_headers.get("authorization", ""))
        self.assertNotIn(token, tt_url)
        self.assertNotIn(token, tt_body)
        self.assertEqual(len(tt_items), 1)
        self.assertEqual(tt_items[0]["platform"], "tiktok")
        self.assertEqual(tt_items[0]["author"], "fitdad")
        self.assertEqual(tt_items[0]["metrics"]["views"], 150000)

    def test_publik_request_and_mapping(self):
        pub_key = "publik_secret_key_777"
        with mock.patch.object(account, "publik_key", return_value=pub_key):
            prov = get_provider({"SEARCH_PROVIDER": "publik"})
        self.assertEqual(prov.name, "publik")
        self.assertNotIn(pub_key, repr(prov))

        resp_body = {
            "charge_micros": 15_000,
            "results": [{
                "id": "555", "url": "https://www.tiktok.com/@bob/video/555",
                "caption": "Quick stretch for backs 🧘", "author": "bob",
                "published_at": "2026-12-01T12:00:00Z", "duration_seconds": 30,
                "thumbnail_url": "https://cdn.example/t.jpg",
                "views": 88_000, "likes": 3100, "comments": 45, "shares": 12, "saves": 60,
            }],
        }
        captured = []

        def fake_open(req, *args, **kwargs):
            captured.append(req)
            return _FakeResp(resp_body)

        with mock.patch("urllib.request.urlopen", side_effect=fake_open):
            items, charge = prov.search("tiktok", "backpain", 5)

        self.assertEqual(charge, 15_000)
        self.assertEqual(len(captured), 1)
        req = captured[0]
        full_url = req.full_url if hasattr(req, "full_url") else str(req)
        body = json.loads((req.data or b"{}").decode("utf8"))
        self.assertTrue(full_url.endswith("/social"))
        self.assertNotIn(pub_key, full_url)
        self.assertNotIn(pub_key, json.dumps(body))
        self.assertEqual(body["platform"], "tiktok")
        self.assertEqual(body["mode"], "hashtag")
        self.assertEqual(body["query"], "backpain")
        self.assertEqual(body["limit"], 5)
        self.assertEqual(len(items), 1)
        it = items[0]
        self.assertEqual(it["id"], "tt:555")
        self.assertEqual(it["kind"], "video")
        self.assertEqual(it["platform"], "tiktok")
        self.assertEqual(it["author"], "bob")
        self.assertEqual(it["metrics"]["views"], 88_000)
        self.assertEqual(it["metrics"]["likes"], 3100)
        self.assertIsInstance(it["published_at"], int)


class EndToEndCapAndResultContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="e2e_contract_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_end_to_end_total_cap_cannot_be_passed_and_cache_dedupes_calls(self):
        db = _fresh_db(self._tmp, "cap.sqlite")
        ledger = spend.Ledger(os.path.join(self._tmp, "spend.jsonl"), total_cap_micros=250_000)
        provider = _RecordingFakeProvider(max_cost=100_000, actual_charge=80_000)
        try:
            # 1st call to tag0: paid (80k) -> committed=80k, remaining=170k
            items0_a, cached0_a, ch0_a = social.search_one(db, provider, ledger, "instagram", "tag0", 10, ["fit"], 3600)
            self.assertFalse(cached0_a)
            self.assertEqual(ch0_a, 80_000)
            self.assertTrue(items0_a)

            # 2nd call to tag0: cache hit (0 cost), provider NOT called again
            items0_b, cached0_b, ch0_b = social.search_one(db, provider, ledger, "instagram", "tag0", 10, ["fit"], 3600)
            self.assertTrue(cached0_b)
            self.assertEqual(ch0_b, 0)
            self.assertEqual(len(provider.calls), 1)

            # tag1: paid (80k) -> committed=160k, remaining=90k (< max_cost 100k)
            _, cached1, ch1 = social.search_one(db, provider, ledger, "instagram", "tag1", 10, ["fit"], 3600)
            self.assertFalse(cached1)
            self.assertEqual(ch1, 80_000)

            # Many new tags: all refused by SpendLimit because 160k + 100k > 250k
            for tag in ("tag2", "tag3", "tag4", "tag5", "tag6", "tag7"):
                with self.assertRaises(spend.SpendLimit):
                    social.search_one(db, provider, ledger, "instagram", tag, 10, ["fit"], 3600)

            # Cached tag1 still works without calling provider or spending money
            _, cached1_b, ch1_b = social.search_one(db, provider, ledger, "instagram", "tag1", 10, ["fit"], 3600)
            self.assertTrue(cached1_b)
            self.assertEqual(ch1_b, 0)

            # Total paid to fake provider never passed cap; each tag called at most once
            self.assertLessEqual(provider.total_paid, 250_000)
            self.assertEqual(provider.total_paid, 160_000)
            self.assertEqual(ledger.spent(), 160_000)
            self.assertEqual(ledger.committed(), 160_000)
            self.assertEqual([t for _, t, _ in provider.calls], ["tag0", "tag1"])
        finally:
            db.close()

    def test_build_result_and_check_contract(self):
        run_now = 1_760_000_000
        videos = [
            _vid("tt:1", author="alice", url="https://tiktok.com/@alice/video/1", text="Café routine 💪",
                 views=50_000, likes=None, comments=40, shares=10, saves=20, outlier=8.0, baseline_n=12,
                 age_days=5.0, published_at=run_now - 5 * 86_400, fetched_at=run_now),
            _vid("tt:2", author="bob", url="https://tiktok.com/@bob/video/2", text="5 min stretch",
                 views=30_000, likes=1200, comments=15, shares=5, saves=8, outlier=4.0, baseline_n=10,
                 age_days=10.0, published_at=run_now - 10 * 86_400, fetched_at=run_now),
            _vid("ig:3", platform="instagram", author="carol", url="https://instagram.com/reel/r3", text="Core circuit",
                 views=120_000, likes=4500, comments=90, shares=30, saves=50, outlier=None, baseline_n=0,
                 age_days=3.0, published_at=run_now - 3 * 86_400, fetched_at=run_now),
        ]
        js = {
            "tt:1": _j(5, 0.9, "fits busy dad fitness", "strong"),
            "tt:2": _j(4, 0.85, "quick stretch fits", "light"),
            "ig:3": _j(4, 0.9, "core workout fits", "strong"),
        }
        links_ok = {v["id"]: True for v in videos}
        links_by_url = {v["url"]: True for v in videos}

        db = _fresh_db(self._tmp, "result.sqlite")
        try:
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (run_now - 60,))
            db.execute("INSERT INTO source_status VALUES(1,'tiktok',1,2,NULL)")
            db.execute("INSERT INTO source_status VALUES(1,'instagram',1,1,NULL)")
            for v in videos:
                D.upsert_item(db, 1, {
                    "id": v["id"], "kind": "video", "platform": v["platform"], "url": v["url"],
                    "title": v["title"], "text": v["text"], "author": v["author"],
                    "published_at": v["published_at"], "duration": 20.0, "extra": {}, "niches": ["dads"],
                    "metrics": {k: v[k] for k in ("views", "likes", "comments", "shares", "saves")},
                })
                db.execute("UPDATE snapshots SET fetched_at=? WHERE item_id=? AND run_id=1", (run_now, v["id"]))
                parts = {
                    "outlier": v["outlier"], "outlier_basis": "author" if v["outlier"] is not None else None,
                    "baseline_n": v["baseline_n"], "age_days": v["age_days"], "pace": 1000.0, "engagement": 0.04,
                }
                db.execute("INSERT INTO scores VALUES(1,?,?,?)", (v["id"], v["perf"], json.dumps(parts)))
                db.execute(
                    "INSERT INTO descriptions VALUES(?,?,?,?,?)",
                    (v["id"], json.dumps({
                        "hook_quote": v["title"], "hook_source": "caption", "hook_type": "statement",
                        "structure": ["hook"], "format_label": "demo", "format_visual": "studio",
                        "what_happens": "workout demo",
                    }), "m", 2, run_now),
                )
                db.execute("INSERT INTO link_checks VALUES(?,1,200,?)", (v["url"], run_now))
            db.commit()

            rec = decide.recommend(videos, js, links_ok, k=3, min_refs=3, min_authors=2)
            spend_info = {
                "paid_search_micros_this_run": 80_000,
                "paid_search_micros_total": 80_000,
                "cap_micros": 25_000_000,
                "llm_calls": 3,
            }
            decisions = [{"action": "stop", "platform": None, "tag": None, "why": "enough"}]
            result = niche.build_result(db, 1, "fitness coaching for busy dads", rec, js, links_by_url, spend_info, decisions, run_now)

            self.assertEqual(result["schema"], "references/1")
            self.assertEqual(result["status"], "ok")
            self.assertEqual(len(result["references"]), 3)
            self.assertEqual(niche.check(db, result), [])

            # Check hidden likes preserved as None and next-stage fields empty
            by_id = {r["id"]: r for r in result["references"]}
            self.assertIsNone(by_id["tt:1"]["numbers"]["likes"])
            self.assertEqual(by_id["tt:1"]["audio"], {"status": "not_extracted", "transcript": None, "music": None, "speech": None})
            self.assertEqual(by_id["tt:1"]["cuts"], {"status": "not_extracted", "cut_times": None, "shot_lengths": None, "caption_changes": None})

            # Tampering with a stored number fails check
            bad_num = copy.deepcopy(result)
            bad_num["references"][0]["numbers"]["views"] += 1
            self.assertTrue(niche.check(db, bad_num))

            # Failing link check in DB fails check
            db.execute("UPDATE link_checks SET ok=0, status=404 WHERE url=?", (videos[0]["url"],))
            db.commit()
            self.assertTrue(niche.check(db, result))
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
