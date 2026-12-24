"""Edge-case contract tests for researcher/decide.py, written from docs/DECISION_LAYER.md only.

Expected values are hand-calculated from the spec text. Where the spec does not
support a behaviour, the test is left out (see the report for the list).
"""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import sys
import unittest

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from researcher import decide  # noqa: E402


def _vid(
    vid="tt:1", platform="tiktok", url="https://tiktok.com/@alice/video/1",
    author="alice", text="Busy dad 15 min home workout", views=10_000,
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


def _eligible(i, author, formats_label=None):
    """A video that passes the gate (outlier 4, baseline 10, 50k views, 10 days old)."""
    v = _vid(
        vid=f"tt:{i}", url=f"https://tiktok.com/@{author}/video/{i}",
        author=author, text=f"Unique caption number {i} for busy dads",
        views=50_000, outlier=4.0, baseline_n=10, age_days=10.0,
    )
    return v


class ConfidenceExactValues(unittest.TestCase):
    # confidence = 0.5*base + 0.2*reach + 0.3*fit
    # base = n/(n+4) with n = baseline_n when outlier is known, else 0
    # reach = min(1, log10(1+views)/6); fit = clamp(sure) * relevance/5; round 3

    def test_no_outlier_zero_views_no_judgement_is_zero(self):
        v = _vid(outlier=None, baseline_n=0, views=0)
        self.assertEqual(decide.confidence(v, None), 0.0)

    def test_no_outlier_a_million_views_no_judgement_is_0_2(self):
        # reach = log10(1000000)/6 = 1 -> 0.2 * 1 = 0.2; fit 0
        v = _vid(outlier=None, baseline_n=0, views=999_999)
        self.assertEqual(decide.confidence(v, None), 0.2)

    def test_outlier_5_base_4_views_0_sure_1_rel_5_is_0_55(self):
        # base = 4/8 = 0.5 -> 0.25; reach = log10(1)/6 = 0; fit = 1*5/5 = 1 -> 0.3; total 0.55
        v = _vid(outlier=5.0, baseline_n=4, views=0)
        self.assertEqual(decide.confidence(v, _j(relevance=5, sure=1)), 0.55)

    def test_sure_above_one_is_clamped_to_one(self):
        # sure 7 clamps to 1, same as sure 1 -> 0.55
        v = _vid(outlier=5.0, baseline_n=4, views=0)
        self.assertEqual(decide.confidence(v, _j(relevance=5, sure=7)), 0.55)

    def test_sure_below_zero_is_clamped_to_zero(self):
        # sure -3 clamps to 0 -> fit 0 -> 0.25
        v = _vid(outlier=5.0, baseline_n=4, views=0)
        self.assertEqual(decide.confidence(v, _j(relevance=5, sure=-3)), 0.25)

    def test_reach_is_capped_at_one(self):
        # base 0.5 -> 0.25; reach capped at 1 -> 0.2; fit 1 -> 0.3; total 0.75
        # (the spec formula gives 0.75 here, not 1.0)
        # Ruling 38: the channel median must be 500 or more for the uncapped 0.75 (here 1000).
        v = dict(_vid(outlier=5.0, baseline_n=4, views=10 ** 9), baseline_median=1000)
        self.assertEqual(decide.confidence(v, _j(relevance=5, sure=1)), 0.75)


class RecommendDefaults(unittest.TestCase):
    """recommend(videos, judgements, links_ok) with every default: k=10, max_per_author=2,
    max_per_format=4, formats=None, min_refs=3, min_authors=2."""

    def _run(self, videos, formats=None):
        js = {v["id"]: _j(relevance=5, sure=0.9) for v in videos}
        links_ok = {v["id"]: True for v in videos}
        if formats is None:
            return decide.recommend(videos, js, links_ok)
        return decide.recommend(videos, js, links_ok, formats=formats)

    def test_twelve_authors_give_ten_refs_ok(self):
        videos = [_eligible(i, f"author{i}") for i in range(12)]
        res = self._run(videos)
        self.assertEqual(len(res["references"]), 10)
        self.assertEqual(res["status"], "ok")

    def test_author_cap_keeps_two_of_three_same_author(self):
        same = [_eligible(i, "alice") for i in range(3)]
        others = [_eligible(10 + i, f"other{i}") for i in range(2)]
        videos = same + others
        res = self._run(videos)
        alice_ids = {v["id"] for v in same}
        refs_alice = [r["id"] for r in res["references"] if r["id"] in alice_ids]
        self.assertEqual(len(refs_alice), 2)
        self.assertEqual(len(res["references"]), 4)
        self.assertEqual(res["status"], "partial")
        self.assertEqual(len(res["rejected"]), 1)
        self.assertIn(next(iter(res["rejected"])), alice_ids)

    def test_format_cap_keeps_four_of_five_same_label(self):
        videos = [_eligible(i, f"author{i}") for i in range(5)]
        formats = {v["id"]: "talk" for v in videos}
        res = self._run(videos, formats=formats)
        labelled = [r["id"] for r in res["references"] if formats[r["id"]] == "talk"]
        self.assertEqual(len(labelled), 4)
        self.assertEqual(res["status"], "partial")
        self.assertEqual(len(res["rejected"]), 1)

    def test_two_eligible_from_two_authors_not_enough_evidence(self):
        videos = [_eligible(1, "alice"), _eligible(2, "bob")]
        res = self._run(videos)
        self.assertEqual(res["status"], "not_enough_evidence")
        self.assertEqual(res["references"], [])
        self.assertEqual(
            res["rejected"],
            {
                "tt:1": "only 2 strong references, 2 accounts: not enough evidence",
                "tt:2": "only 2 strong references, 2 accounts: not enough evidence",
            },
        )

    def test_three_eligible_from_three_authors_partial(self):
        videos = [_eligible(i, f"author{i}") for i in range(3)]
        res = self._run(videos)
        self.assertEqual(res["status"], "partial")
        self.assertEqual(len(res["references"]), 3)
        self.assertEqual(res["rejected"], {})


class CanonicalUrlSpec(unittest.TestCase):
    def test_instagram_reel_after_user_name(self):
        self.assertEqual(
            decide.canonical_url("https://www.instagram.com/someuser/reel/ABC/"),
            "https://instagram.com/reel/ABC",
        )

    def test_youtube_shorts_strips_m_and_query(self):
        self.assertEqual(
            decide.canonical_url("https://m.youtube.com/shorts/XYZ/?feature=share"),
            "https://youtube.com/shorts/XYZ",
        )

    def test_http_uppercase_host_becomes_https_lowercase(self):
        # Spec: scheme https, lower-case host, no trailing slash. Port cases are not in the spec and are skipped.
        self.assertEqual(
            decide.canonical_url("http://Example.com/a/"),
            "https://example.com/a",
        )


class CountCapsAndEscalation(unittest.TestCase):
    def test_to_analyse_k_zero_is_empty(self):
        v = _eligible(1, "alice")
        js = {v["id"]: _j(relevance=5, sure=0.9)}
        self.assertEqual(decide.to_analyse([v], js, 0), [])

    def test_to_escalate_cap_zero_is_empty(self):
        js = {"v1": _j(relevance=4, sure=0.5)}
        self.assertEqual(decide.to_escalate(["v1"], js, cap=0), [])

    def test_to_escalate_default_cap_gives_ten_of_twelve(self):
        ids = [f"v{i}" for i in range(12)]
        # sure 0.5 < 0.6 -> uncertain
        js = {i: _j(relevance=4, sure=0.5) for i in ids}
        out = decide.to_escalate(ids, js)
        self.assertEqual(len(out), 10)
        self.assertEqual(out, ids[:10])


class NextSearchPool(unittest.TestCase):
    def _state(self, pool, k=10):
        return {
            "k": k, "pool": pool, "limit": 10, "remaining_micros": 100_000,
            "queries": [{"platform": "instagram", "tag": "fitness", "max_micros": 50_000}],
            "done": [],
        }

    def test_pool_equal_to_3k_stops(self):
        out = decide.next_search(self._state(pool=30, k=10))
        self.assertEqual(out["action"], "stop")
        self.assertTrue(out["why"])

    def test_pool_3k_minus_1_still_searches(self):
        # With no history: expected = 10 * 1 / 10 = 1.0 >= 0.5, cost 50000 <= 100000
        out = decide.next_search(self._state(pool=29, k=10))
        self.assertEqual(out["action"], "search")
        self.assertEqual((out["platform"], out["tag"]), ("instagram", "fitness"))

    def test_ruling_48_interleaved_misses_and_affordability_order(self):
        qs = [
            {"platform": "instagram", "tag": "ig_cheap", "max_micros": 39_000},
            {"platform": "tiktok", "tag": "tt_fresh", "max_micros": 75_000},
        ]
        # Interleaved: ig miss, tt hit, ig miss (changed=None) -> ig is stalled, tt is explored
        done = [
            {"platform": "instagram", "tag": "ig1", "found": 15, "passed": 0, "changed": 0},
            {"platform": "tiktok", "tag": "tt0", "found": 15, "passed": 2, "changed": 1},
            {"platform": "instagram", "tag": "ig2", "found": 15, "passed": 0, "changed": None},
        ]
        out = decide.next_search({
            "k": 5, "pool": 1, "limit": 15, "remaining_micros": 100_000,
            "queries": qs, "done": done,
        })
        self.assertEqual((out["action"], out["platform"], out["tag"]), ("search", "tiktok", "tt_fresh"))

        # When remaining_micros can afford ig_cheap (39k) but NOT tt_fresh (75k), and ig is stalled:
        # affordable=[ig_cheap], active=[] -> "last two searches changed nothing"
        out_stalled_only = decide.next_search({
            "k": 5, "pool": 1, "limit": 15, "remaining_micros": 50_000,
            "queries": qs, "done": done,
        })
        self.assertEqual(out_stalled_only, {"action": "stop", "why": "last two searches changed nothing"})

        # When remaining_micros cannot afford any undone query at all: "no affordable undone queries"
        out_unaffordable = decide.next_search({
            "k": 5, "pool": 1, "limit": 15, "remaining_micros": 10_000,
            "queries": qs, "done": done,
        })
        self.assertEqual(out_unaffordable, {"action": "stop", "why": "no affordable undone queries"})


class ApplyJudgementsRelevance(unittest.TestCase):
    def test_relevance_clamp_and_integral_floats(self):
        asked = ["a", "b", "c", "d", "e"]
        sources = {k: "" for k in asked}
        reply = [
            {"id": "a", "relevance": -2, "sure": 0.5, "reason": "fits"},
            {"id": "b", "relevance": 0, "sure": 0.5, "reason": "fits"},
            {"id": "c", "relevance": 9, "sure": 0.5, "reason": "fits"},
            {"id": "d", "relevance": 5.0, "sure": 0.5, "reason": "fits"},
            {"id": "e", "relevance": 0.0, "sure": 0.5, "reason": "fits"},
        ]
        acc, _problems = decide.apply_judgements(reply, asked, sources, "light")
        self.assertEqual(acc["a"]["relevance"], 0)
        self.assertEqual(acc["b"]["relevance"], 0)
        self.assertEqual(acc["c"]["relevance"], 5)
        self.assertEqual(acc["d"]["relevance"], 5)
        self.assertIs(type(acc["d"]["relevance"]), int)
        self.assertEqual(acc["e"]["relevance"], 0)
        self.assertIs(type(acc["e"]["relevance"]), int)


class GateLinksAndFormsEdges(unittest.TestCase):
    """Gate without age_days, escalation cap, recommend without link checks,
    canonical URL shapes, and the dedupe caption length boundary.
    Reuses _vid, _j and _eligible from this module."""

    # (1) gate: age_days missing or None. The spec lists age_days > 60 as a failure;
    # it does not say what a missing age_days does. These tests follow the brief.
    def test_gate_without_age_days_key_fails_with_reason(self):
        v = _eligible(1, "alice")
        del v["age_days"]
        ok, reason = decide.gate(v)
        self.assertIs(ok, False)
        self.assertIsInstance(reason, str)
        self.assertTrue(reason.strip())

    def test_gate_with_age_days_none_fails_with_reason(self):
        v = _eligible(1, "alice")
        v["age_days"] = None
        ok, reason = decide.gate(v)
        self.assertIs(ok, False)
        self.assertIsInstance(reason, str)
        self.assertTrue(reason.strip())

    # (2) to_escalate with cap 1 and three uncertain judgements returns exactly the first id.
    def test_to_escalate_cap_one_of_three_uncertain_gives_first_id(self):
        ids = ["v0", "v1", "v2"]
        # sure 0.5 < 0.6 -> every judgement is uncertain
        js = {i: _j(relevance=4, sure=0.5) for i in ids}
        self.assertEqual(decide.to_escalate(ids, js, cap=1), ["v0"])

    # (3) recommend with no link results: twelve otherwise eligible videos, none checked.
    def _twelve_eligible_judged(self):
        videos = [_eligible(i, f"author{i}") for i in range(12)]
        js = {v["id"]: _j(relevance=5, sure=0.9) for v in videos}
        return videos, js

    def test_recommend_links_ok_none_gives_not_enough_evidence(self):
        videos, js = self._twelve_eligible_judged()
        res = decide.recommend(videos, js, None)
        self.assertEqual(res["status"], "not_enough_evidence")
        self.assertEqual(res["references"], [])

    def test_recommend_links_ok_empty_dict_gives_not_enough_evidence(self):
        videos, js = self._twelve_eligible_judged()
        res = decide.recommend(videos, js, {})
        self.assertEqual(res["status"], "not_enough_evidence")
        self.assertEqual(res["references"], [])

    # (4) canonical_url shapes from the brief.
    def test_canonical_instagram_photo_path_keeps_path_drops_www_and_slash(self):
        self.assertEqual(
            decide.canonical_url("https://www.instagram.com/someuser/photo/ABC/"),
            "https://instagram.com/someuser/photo/ABC",
        )

    def test_canonical_youtube_shorts_with_extra_segment_is_cut_to_id(self):
        self.assertEqual(
            decide.canonical_url("https://youtube.com/shorts/XYZ/extra"),
            "https://youtube.com/shorts/XYZ",
        )

    # (5) dedupe caption boundary. The spec names 20 characters as the minimum
    # caption length for the (platform, author, caption) relation. The captions
    # are identical strings, so normalisation cannot change the length.
    def _same_author_pair(self, caption):
        a = _vid(vid="tt:1", url="https://tiktok.com/@alice/video/1",
                 author="alice", text=caption, views=5_000)
        b = _vid(vid="tt:2", url="https://tiktok.com/@alice/video/2",
                 author="alice", text=caption, views=4_000)
        return [a, b]

    def test_dedupe_caption_of_exactly_20_chars_merges_same_author(self):
        caption = "abcdefghij0123456789"
        self.assertEqual(len(caption), 20)
        out = decide.dedupe(self._same_author_pair(caption))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["id"], "tt:1")  # more views kept

    def test_dedupe_caption_of_19_chars_does_not_merge_same_author(self):
        caption = "abcdefghij012345678"
        self.assertEqual(len(caption), 19)
        out = decide.dedupe(self._same_author_pair(caption))
        self.assertEqual(len(out), 2)


if __name__ == "__main__":
    unittest.main()
