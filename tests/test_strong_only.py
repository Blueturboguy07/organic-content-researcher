"""Strong-only rules (docs/DECISION_LAYER.md rulings 37 to 42) and the amended invariants R2, R4, R5, R12, R13, N6.

Written by the test author from the rules only. Property tests are derandomized so every run repeats.
The generated worlds are built so that most videos pass the gate and the interesting borders (relevance 3 and 4,
median 499, 500, 501, sure 0.59 and 0.6) are hit often.
"""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import atexit
import math
import os
import shutil
import sys
import tempfile
import unittest

# Keep the store of the researcher package out of the repo: the import below may open it.
_MOD_TMP = tempfile.mkdtemp(prefix="strong_only_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "strong_only.sqlite")
if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import given, settings, strategies as st  # noqa: E402

from researcher import decide, niche  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=150)

ACCOUNTS = ("ann", "ben", "cy", "dee", "Ann", "eve", "fox")
LABELS = (None, "", "talk", "demo", "listicle")
MEDIANS = (None, 0, 100, 199, 499, 500, 501, 1000, 5000)
SURES = (0.0, 0.3, 0.59, 0.6, 0.9, 1.0)
CAP = 0.74


# ----- generators -----

@st.composite
def strong_video(draw, vid_id):
    outlier = draw(st.one_of(
        st.none(),
        st.sampled_from((1.5, 2.0, 2.0, 2.5, 6.0, 12.0)),
        st.floats(min_value=0.0, max_value=15.0, allow_nan=False, allow_infinity=False),
    ))
    views = draw(st.one_of(
        st.sampled_from((999, 1000, 1500, 60_000, 99_999, 100_000, 300_000)),
        st.integers(min_value=0, max_value=400_000),
    ))
    baseline_n = draw(st.sampled_from((0, 3, 4, 5, 5, 8, 15, 30)))
    age_days = draw(st.sampled_from((0.0, 3.0, 21.0, 60.0, 60.0, 60.5)))
    median = draw(st.one_of(st.sampled_from(MEDIANS), st.integers(min_value=0, max_value=3000)))
    return {
        "id": vid_id,
        "platform": "youtube",
        "url": f"https://youtube.com/shorts/{vid_id.replace(':', '_')}",
        "author": draw(st.sampled_from(ACCOUNTS)),
        "title": "caption",
        "text": "caption",
        "published_at": 1_770_000_000 - int(age_days * 86_400),
        "fetched_at": 1_770_000_000,
        "views": views,
        "likes": 10,
        "comments": 2,
        "shares": 1,
        "saves": 1,
        "outlier": outlier,
        "baseline_n": baseline_n,
        "age_days": age_days,
        "perf": 0.5,
        "baseline_median": median,
    }


@st.composite
def judgement(draw):
    if draw(st.integers(min_value=0, max_value=4)) == 0:
        return None
    return {
        "relevance": draw(st.integers(min_value=0, max_value=5)),
        "sure": draw(st.one_of(
            st.sampled_from(SURES),
            st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
        )),
        "reason": "fits niche",
        "source": draw(st.sampled_from(("light", "strong"))),
    }


@st.composite
def strong_world(draw, max_videos=16):
    n = draw(st.integers(min_value=0, max_value=max_videos))
    videos = [draw(strong_video(f"yt:{i:02d}")) for i in range(n)]
    judgements = {}
    links_ok = {}
    formats = {}
    for v in videos:
        vid = v["id"]
        j = draw(judgement())
        if j is not None:
            judgements[vid] = j
        if draw(st.integers(min_value=0, max_value=9)) > 0:
            links_ok[vid] = draw(st.booleans())
        formats[vid] = draw(st.sampled_from(LABELS))
    return videos, judgements, links_ok, formats


def _plain_confidence(v, j):
    """Confidence before any cap, from ruling text: 0.5*base + 0.2*reach + 0.3*fit, rounded to 3 places."""
    outlier = v["outlier"]
    n = v["baseline_n"] if outlier is not None else 0
    base = n / (n + 4) if n > 0 else 0.0
    reach = min(1.0, math.log10(1 + v["views"]) / 6)
    fit = 0.0 if j is None else min(1.0, max(0.0, j["sure"])) * j["relevance"] / 5
    return round(0.5 * base + 0.2 * reach + 0.3 * fit, 3)


def _cap_reasons(v, j):
    """The reasons of ruling 38 that cap confidence at 0.74."""
    reasons = []
    if j is None:
        reasons.append("no judgement")
    elif j["relevance"] <= 3:
        reasons.append("relevance")
    if v["outlier"] is not None:
        m = v.get("baseline_median")
        if m is None or m < 500:
            reasons.append("median")
    return reasons


def _authors_of(videos):
    return {v["id"]: (v["author"] or "").lower() for v in videos}


class StrongOnlyProperties(unittest.TestCase):
    @PURE
    @given(world=strong_world(), k=st.integers(min_value=1, max_value=12))
    def test_R2_gates_hold_for_strong_references_only(self, world, k):
        videos, judgements, links_ok, formats = world
        by_id = {v["id"]: v for v in videos}
        res = decide.recommend(videos, judgements, links_ok, k=k, formats=formats)
        for r in res["references"]:
            v = by_id[r["id"]]
            ok, _ = decide.gate(v)
            self.assertTrue(ok)
            self.assertIs(links_ok.get(r["id"]), True)
            self.assertIn(r["id"], judgements)
            self.assertIn(judgements[r["id"]]["relevance"], (4, 5))
            min_conf = 0.3 if v["outlier"] is None else 0.5
            self.assertGreaterEqual(r["confidence"], min_conf)

    @PURE
    @given(
        world=strong_world(),
        min_refs=st.integers(min_value=1, max_value=5),
        extra_k=st.integers(min_value=0, max_value=6),
        min_authors=st.integers(min_value=1, max_value=4),
    )
    def test_R4_honesty_and_relevance_3_never_changes_references(self, world, min_refs, extra_k, min_authors):
        videos, judgements, links_ok, formats = world
        k = min_refs + extra_k
        by_id = {v["id"]: v for v in videos}
        res = decide.recommend(
            videos, judgements, links_ok, k=k, formats=formats,
            min_refs=min_refs, min_authors=min_authors,
        )
        refs = res["references"]
        status = res["status"]
        self.assertEqual(status == "not_enough_evidence", len(refs) == 0)
        if refs:
            self.assertGreaterEqual(len(refs), min_refs)
            authors = {(by_id[r["id"]]["author"] or "").lower() for r in refs}
            self.assertGreaterEqual(len(authors), min_authors)
        self.assertEqual(status == "ok", len(refs) == k)
        if refs and len(refs) < k:
            self.assertEqual(status, "partial")

        # Remove every video whose judgement is relevance 3 and the result must not move.
        kept = [v for v in videos if judgements.get(v["id"], {}).get("relevance") != 3]
        kept_ids = {v["id"] for v in kept}
        res2 = decide.recommend(
            kept,
            {i: j for i, j in judgements.items() if i in kept_ids},
            {i: ok for i, ok in links_ok.items() if i in kept_ids},
            k=k, formats={i: f for i, f in formats.items() if i in kept_ids},
            min_refs=min_refs, min_authors=min_authors,
        )
        self.assertEqual([r["id"] for r in res2["references"]], [r["id"] for r in refs])
        self.assertEqual(res2["status"], status)
        self.assertEqual(res["why"].split(";")[0], res2["why"].split(";")[0])

    @PURE
    @given(world=strong_world(), k=st.integers(min_value=1, max_value=12))
    def test_R5_partition_references_loose_rejected(self, world, k):
        videos, judgements, links_ok, formats = world
        res = decide.recommend(videos, judgements, links_ok, k=k, formats=formats)
        ref_ids = [r["id"] for r in res["references"]]
        loose_ids = [r["id"] for r in res["loosely_related"]]
        rej_ids = list(res["rejected"].keys())
        all_ids = ref_ids + loose_ids + rej_ids
        self.assertEqual(len(all_ids), len(set(all_ids)), msg="an id is in two lists")
        self.assertEqual(set(all_ids), {v["id"] for v in videos})

    @PURE
    @given(world=strong_world(), k=st.integers(min_value=1, max_value=12))
    def test_R12_loose_list_is_strong_only_capped_and_sorted(self, world, k):
        videos, judgements, links_ok, formats = world
        by_id = {v["id"]: v for v in videos}
        res = decide.recommend(videos, judgements, links_ok, k=k, formats=formats)
        loose = res["loosely_related"]
        self.assertLessEqual(len(loose), k)
        authors = {}
        labels = {}
        for e in loose:
            v = by_id[e["id"]]
            self.assertEqual(judgements[e["id"]]["relevance"], 3)
            ok, _ = decide.gate(v)
            self.assertTrue(ok)
            self.assertIs(links_ok.get(e["id"]), True)
            min_conf = 0.3 if v["outlier"] is None else 0.5
            self.assertGreaterEqual(e["confidence"], min_conf)
            a = (v["author"] or "").lower()
            authors[a] = authors.get(a, 0) + 1
            f = formats.get(e["id"])
            if f:
                labels[f] = labels.get(f, 0) + 1
        for cnt in authors.values():
            self.assertLessEqual(cnt, 2)
        for cnt in labels.values():
            self.assertLessEqual(cnt, 4)
        scores = [e["score"] for e in loose]
        self.assertEqual(scores, sorted(scores, reverse=True))

    @PURE
    @given(
        v=strong_video("yt:13"),
        j=judgement(),
        m1=st.integers(min_value=0, max_value=3000),
        m2=st.integers(min_value=0, max_value=3000),
    )
    def test_R13_high_is_earned_capped_exactly_and_monotone_in_median(self, v, j, m1, m2):
        conf = decide.confidence(v, j)
        level = decide.level(conf)
        reasons = _cap_reasons(v, j)
        capped = bool(reasons)
        plain = _plain_confidence(v, j)

        self.assertEqual(decide.confidence_limits(v, j) == [], not capped)
        if capped:
            self.assertLessEqual(conf, CAP)
        else:
            self.assertAlmostEqual(conf, plain, places=9)
        self.assertEqual(conf <= CAP, capped or plain <= CAP)

        if level == "high":
            self.assertIsNotNone(j)
            self.assertGreaterEqual(j["relevance"], 4)
            self.assertIsNotNone(v["outlier"])
            self.assertIsNotNone(v["baseline_median"])
            self.assertGreaterEqual(v["baseline_median"], 500)

        if v["outlier"] is not None:
            lo, hi = sorted((m1, m2))
            conf_lo = decide.confidence(dict(v, baseline_median=lo), j)
            conf_hi = decide.confidence(dict(v, baseline_median=hi), j)
            self.assertLessEqual(conf_lo, conf_hi)

    @PURE
    @given(x=st.recursive(
        st.one_of(
            st.none(),
            st.booleans(),
            st.integers(min_value=-5, max_value=50),
            st.floats(allow_nan=True, allow_infinity=True),
            st.text(max_size=120),
        ),
        lambda children: st.lists(children, max_size=8) | st.dictionaries(st.text(max_size=10), children, max_size=5),
        max_leaves=30,
    ) | st.lists(st.text(alphabet=st.sampled_from("ab AB\t\n1!"), max_size=90), max_size=10))
    def test_N6_clean_queries_bounded_distinct_idempotent_never_raises(self, x):
        q = niche.clean_queries(x)
        self.assertIsInstance(q, list)
        self.assertLessEqual(len(q), 6)
        for p in q:
            self.assertIsInstance(p, str)
            words = p.split()
            self.assertGreaterEqual(len(words), 2)
            self.assertLessEqual(len(words), 8)
            self.assertLessEqual(len(p), 80)
            self.assertEqual(p, p.strip())
            self.assertNotIn("  ", p)
            self.assertTrue(p.isprintable(), msg=f"control character in {p!r}")
        self.assertEqual(len({p.lower() for p in q}), len(q))
        self.assertEqual(niche.clean_queries(q), q)


class StrongOnlyExamples(unittest.TestCase):
    """Hand-calculated examples for rulings 37 to 42."""

    def _video(self, vid="yt:1", author="ann", views=50_000, outlier=5.0, baseline_n=8, median=1000, age_days=10.0):
        return {
            "id": vid, "platform": "youtube", "url": f"https://youtube.com/shorts/{vid.replace(':', '_')}",
            "author": author, "title": "caption", "text": "caption",
            "published_at": 1_770_000_000 - int(age_days * 86_400), "fetched_at": 1_770_000_000,
            "views": views, "likes": 10, "comments": 2, "shares": 1, "saves": 1,
            "outlier": outlier, "baseline_n": baseline_n, "age_days": age_days, "perf": 0.5,
            "baseline_median": median,
        }

    def _j(self, relevance=5, sure=0.9, source="light"):
        return {"relevance": relevance, "sure": sure, "reason": "fits niche", "source": source}

    def _strong_video(self, i, author=None):
        return self._video(vid=f"yt:{i}", author=author or f"acc{i}")

    def _loose_video(self, i, author=None):
        return self._video(vid=f"yt:{i}", author=author or f"acc{i}")

    def test_constants(self):
        self.assertEqual(decide.STRONG_RELEVANCE, 4)
        self.assertEqual(decide.MIN_HIGH_MEDIAN, 500)

    def test_relevance_3_best_numbers_is_capped_at_074_and_medium(self):
        v = self._video(views=10 ** 9, outlier=10 ** 6, baseline_n=10 ** 6, median=10 ** 7)
        j = self._j(relevance=3, sure=1.0)
        self.assertEqual(decide.confidence(v, j), 0.74)
        self.assertEqual(decide.level(decide.confidence(v, j)), "medium")
        self.assertEqual(decide.confidence_limits(v, j), ["relevance 3 is only loosely related"])

    def test_relevance_5_median_499_is_capped_and_500_is_the_formula(self):
        # base = 30/34, reach = log10(100001)/6, fit = 1. Plain value 0.908.
        j = self._j(relevance=5, sure=1.0)
        v499 = self._video(views=100_000, outlier=10.0, baseline_n=30, median=499)
        self.assertEqual(decide.confidence(v499, j), 0.74)
        self.assertEqual(decide.level(decide.confidence(v499, j)), "medium")
        self.assertEqual(decide.confidence_limits(v499, j), ["channel median 499 is below 500 views"])

        v500 = self._video(views=100_000, outlier=10.0, baseline_n=30, median=500)
        self.assertEqual(decide.confidence(v500, j), 0.908)
        self.assertEqual(decide.level(0.908), "high")
        self.assertEqual(decide.confidence_limits(v500, j), [])

    def test_exact_confidence_limits_texts(self):
        j5 = self._j(relevance=5, sure=1.0)
        self.assertEqual(
            decide.confidence_limits(self._video(median=1000), self._j(relevance=3)),
            ["relevance 3 is only loosely related"],
        )
        self.assertEqual(
            decide.confidence_limits(self._video(median=1000), self._j(relevance=2)),
            ["relevance 2 is only loosely related"],
        )
        self.assertEqual(decide.confidence_limits(self._video(median=1000), None), ["no judgement"])
        self.assertEqual(
            decide.confidence_limits(self._video(median=199), j5),
            ["channel median 199 is below 500 views"],
        )
        self.assertEqual(
            decide.confidence_limits(self._video(median=None), j5),
            ["channel median unknown"],
        )
        self.assertEqual(decide.confidence_limits(self._video(median=1000), j5), [])
        self.assertEqual(decide.confidence_limits(self._video(median=500), j5), [])
        # Two at once: relevance 3 and a median of 199.
        self.assertCountEqual(
            decide.confidence_limits(self._video(median=199), self._j(relevance=3)),
            ["relevance 3 is only loosely related", "channel median 199 is below 500 views"],
        )
        self.assertCountEqual(
            decide.confidence_limits(self._video(median=None), None),
            ["no judgement", "channel median unknown"],
        )
        # A video without any outlier (views only) has no median reason.
        self.assertEqual(
            decide.confidence_limits(self._video(outlier=None, baseline_n=0, median=199), j5),
            [],
        )

    def test_why_texts_for_ok_partial_and_not_enough(self):
        videos = [self._strong_video(i) for i in range(10)]
        js = {v["id"]: self._j(relevance=5, sure=0.9) for v in videos}
        links = {v["id"]: True for v in videos}
        res = decide.recommend(videos, js, links)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["why"], "10 strong references from 10 accounts")

        strong4 = [self._strong_video(i) for i in range(4)]
        loose8 = [self._loose_video(10 + i) for i in range(8)]
        videos = strong4 + loose8
        js = {v["id"]: self._j(relevance=5, sure=0.9) for v in strong4}
        js.update({v["id"]: self._j(relevance=3, sure=0.5) for v in loose8})
        links = {v["id"]: True for v in videos}
        res = decide.recommend(videos, js, links)
        self.assertEqual(res["status"], "partial")
        self.assertEqual(res["why"], "4 of 10 strong references from 4 accounts; 8 loosely related listed apart")
        self.assertEqual(len(res["loosely_related"]), 8)

        res_no_loose = decide.recommend(strong4, {v["id"]: js[v["id"]] for v in strong4}, links)
        self.assertEqual(res_no_loose["why"], "4 of 10 strong references from 4 accounts")

        two = [self._strong_video(i) for i in range(2)]
        res_two = decide.recommend(two, {v["id"]: self._j(relevance=5, sure=0.9) for v in two}, {v["id"]: True for v in two})
        self.assertEqual(res_two["status"], "not_enough_evidence")
        self.assertEqual(res_two["why"], "only 2 strong references, 2 accounts: not enough evidence")

    def test_ten_loose_and_two_strong_is_not_enough_with_loose_list_kept(self):
        strong = [self._strong_video(i) for i in range(2)]
        loose = [self._loose_video(10 + i) for i in range(10)]
        videos = strong + loose
        js = {v["id"]: self._j(relevance=5, sure=0.9) for v in strong}
        js.update({v["id"]: self._j(relevance=3, sure=0.5) for v in loose})
        links = {v["id"]: True for v in videos}
        res = decide.recommend(videos, js, links)
        self.assertEqual(res["status"], "not_enough_evidence")
        self.assertEqual(res["references"], [])
        self.assertEqual(len(res["loosely_related"]), 10)
        self.assertEqual(
            res["why"],
            "only 2 strong references, 2 accounts: not enough evidence; 10 loosely related listed apart",
        )

    def test_twelve_loose_videos_of_one_author_give_two_in_the_list(self):
        videos = [self._video(vid=f"yt:{i}", author="solo") for i in range(12)]
        js = {v["id"]: self._j(relevance=3, sure=0.5) for v in videos}
        links = {v["id"]: True for v in videos}
        res = decide.recommend(videos, js, links)
        self.assertEqual(len(res["loosely_related"]), 2)
        self.assertEqual(len(res["rejected"]), 10)

    def test_uncertain_for_every_relevance_with_sure_09(self):
        # Ruling 45: uncertain is no judgement, sure < 0.6, or relevance >= 3 (a light 5 is checked again too).
        for rel in range(6):
            with self.subTest(relevance=rel):
                self.assertEqual(decide.uncertain({"relevance": rel, "sure": 0.9}), rel in (3, 4, 5))

    def test_uncertain_at_the_sure_border(self):
        self.assertTrue(decide.uncertain({"relevance": 5, "sure": 0.59}))
        self.assertTrue(decide.uncertain({"relevance": 0, "sure": 0.59}))
        self.assertTrue(decide.uncertain({"relevance": 5, "sure": 0.6}))
        self.assertFalse(decide.uncertain({"relevance": 2, "sure": 0.6}))
        self.assertFalse(decide.uncertain({"relevance": 1, "sure": 0.6}))
        self.assertTrue(decide.uncertain({"relevance": 4, "sure": 0.6}))
        self.assertTrue(decide.uncertain({"relevance": 3, "sure": 0.6}))

    def test_clean_queries_hand_examples(self):
        self.assertEqual(
            niche.clean_queries(["  dad   workout ", "Dad Workout", "a", "x y", "one two three"]),
            ["dad workout", "x y", "one two three"],
        )
        self.assertEqual(niche.clean_queries(None), [])
        self.assertEqual(niche.clean_queries("not a list"), [])


if __name__ == "__main__":
    unittest.main()
