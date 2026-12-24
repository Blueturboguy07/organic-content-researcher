"""Tests for Ruling 47 (platform language mark) and Invariants L1, L2, O5, O6.

Written from docs/DECISION_LAYER.md (rulings 37 to 47) and docs/INVARIANTS.md (L1, L2, O5, O6) only.
Reuses the fakes and run helpers of tests/test_rulings.py, tests/test_niche_strong.py, and
tests/test_niche_behaviour.py. Expected values are worked out by hand in comments.
"""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import contextlib
import copy
import json
import math
import re
import sqlite3
import threading
import unittest
from unittest import mock

try:
    from tests import test_rulings as R
    from tests import test_niche_strong as S
    from tests import test_niche_behaviour as B
except ImportError:
    import test_rulings as R
    import test_niche_strong as S
    import test_niche_behaviour as B

from hypothesis import given, settings, strategies as st  # noqa: E402

from researcher import decide, niche, util  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=150)

# Hand-calculated confidence constants for standard test Shorts:
# views = 50,000, channel_median = 10,000, channel_count = 20 (baseline_n = 20), age_days = 5.
# base = 20 / 24 = 0.8333333...
# reach = min(1, log10(50_001) / 6) = 4.69897869... / 6 = 0.78316311...
# relevance = 5, sure = 0.9: fit = 0.9 * 5/5 = 0.9
# confidence = 0.5 * 0.83333333 + 0.2 * 0.78316311 + 0.3 * 0.9 = 0.843299 -> 0.843 (high)
CONF_STD_5 = 0.843
CONF_CAP = 0.74


def _video_with_mark(mark, present=True, **extra):
    """Build a minimal video dict for decide.foreign_mark (and decide helpers).

    Ruling 47 names items.extra.platform_language and result language_mark, without naming the
    key on the in-memory video dict passed to decide.foreign_mark. Setting both keys to the same
    value when present (and omitting both when absent) matches either choice.
    """
    v = dict(extra)
    if present:
        v["language_mark"] = mark
        v["platform_language"] = mark
    return v


def _full_video(
    vid="yt:1",
    author="acc_1",
    views=100_000,
    outlier=10.0,
    baseline_n=20,
    baseline_median=10_000,
    age_days=0.0,
    mark=None,
    mark_present=True,
):
    v = {
        "id": vid,
        "platform": "youtube",
        "url": f"https://youtube.com/shorts/{vid.replace(':', '_')}",
        "author": author,
        "title": "Busy dad routine",
        "text": "Busy dad routine",
        "published_at": 1_770_000_000 - int(age_days * 86_400),
        "fetched_at": 1_770_000_000,
        "views": views,
        "likes": 100,
        "comments": 10,
        "shares": 5,
        "saves": 5,
        "outlier": outlier,
        "baseline_n": baseline_n,
        "baseline_median": baseline_median,
        "age_days": age_days,
        "perf": 0.7,
    }
    if mark_present:
        v["language_mark"] = mark
        v["platform_language"] = mark
    return v


def _yt_short(idx, marker, views=50_000, median=10_000, channel_count=20, age_days=5):
    text = f"Busy dad routine {marker} clip {idx}"
    return R._yt_item(
        idx,
        text,
        views=views,
        channel_median=median,
        channel_count=channel_count,
        age_days=age_days,
    )


def _make_ytdlp_fake(responses, calls=None, events=None):
    """Thread-safe fake for researcher.util.ytdlp_json.

    `responses` maps url -> dict (returned as a copy) or BaseException instance/class (raised).
    A URL absent from `responses` defaults to {"language": "en"}.
    Every call is appended to `calls` as (list(args), timeout, url) under a lock.
    """
    lock = threading.Lock()

    def fake_ytdlp_json(args, timeout=60, *rest, **kwargs):
        arg_list = list(args)
        url = next((a for a in arg_list if isinstance(a, str) and "://" in a), arg_list[-1] if arg_list else "")
        with lock:
            if calls is not None:
                calls.append((arg_list, timeout, url))
            if events is not None:
                events.append(("ytdlp_json", url))
        if url in responses:
            val = responses[url]
            if isinstance(val, BaseException):
                raise val
            if isinstance(val, type) and issubclass(val, BaseException):
                raise val("ytdlp failed")
            return copy.deepcopy(val)
        return {"language": "en"}

    return fake_ytdlp_json


def _lang_sources(data):
    return [s for s in data.get("sources", []) if s.get("source") == "youtube language"]


def _extra_of(db_path, item_id):
    con = sqlite3.connect(db_path)
    try:
        row = con.execute("SELECT extra FROM items WHERE id=?", (item_id,)).fetchone()
        if row is None:
            return None
        return json.loads(row[0] or "{}")
    finally:
        con.close()


def _main_subtag(text):
    """Lowercase main part before the first '-' or '_' after stripping outer spaces (L1)."""
    return re.split(r"[-_]", text.strip().lower(), maxsplit=1)[0]


# Strategy for L1 property: non-strings, empty string, English variants (with/without outer spaces),
# near-English foreign codes, region-tagged foreign codes, and arbitrary non-blank text.
_OUTER_SPACES = st.sampled_from(("", " ", "  ", "\t"))
_SEP = st.sampled_from(("-", "_"))
_EN_VARIANTS = st.builds(
    lambda pre, en, tail, post: f"{pre}{en}{tail}{post}",
    _OUTER_SPACES,
    st.sampled_from(("en", "EN", "En", "eN")),
    st.one_of(
        st.just(""),
        st.builds(
            lambda sep, reg: f"{sep}{reg}",
            _SEP,
            st.sampled_from(("US", "GB", "au", "419", "US-x-twain", "GB_oxendict", "")),
        ),
    ),
    _OUTER_SPACES,
)
_FOREIGN_CODES = st.builds(
    lambda pre, code, post: f"{pre}{code}{post}",
    _OUTER_SPACES,
    st.sampled_from((
        "hi", "HI", "pt-BR", "es_MX", "fr", "de-DE", "zh_Hans", "ja",
        "eng", "english", "en2", "enUS", "e", "e-US", "x-en",
    )),
    _OUTER_SPACES,
)
_NON_BLANK_TEXT = st.text(min_size=1, max_size=24).filter(lambda s: bool(s.strip()))
_NON_STRINGS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-10, max_value=50),
    st.floats(allow_nan=False, allow_infinity=False),
    st.lists(st.text(max_size=5), max_size=3),
    st.dictionaries(st.text(max_size=5), st.text(max_size=5), max_size=2),
)
_L1_VALUES = st.one_of(
    _NON_STRINGS,
    st.just(""),
    _EN_VARIANTS,
    _FOREIGN_CODES,
    _NON_BLANK_TEXT,
)


class _LangBase(B._Base):
    """Base for full-run language mark tests, reusing tests/test_niche_behaviour._Base."""

    def _run_with_marks(self, d, *, ytdlp_fn, **kwargs):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(util, "ytdlp_json", side_effect=ytdlp_fn))
            if hasattr(niche, "ytdlp_json"):
                stack.enter_context(mock.patch.object(niche, "ytdlp_json", side_effect=ytdlp_fn))
            return self._run(d, **kwargs)

    def _run_yt_items(self, d, items, *, ytdlp_fn, k=4, chat=None, links_ok_fn=None):
        yt = S.make_yt(items, precise=[], wide_original=[])
        return self._run_with_marks(
            d,
            ytdlp_fn=ytdlp_fn,
            yt_fn=yt,
            chat_fn=chat or B._chat(),
            k=k,
            links_ok_fn=links_ok_fn,
            yt_wide_items=[],
        )

    def _recompute(self, d, extra_argv=(), out_name="recomputed.json"):
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(util, "ytdlp_json", side_effect=S._forbidden("util.ytdlp_json"))
            )
            if hasattr(niche, "ytdlp_json"):
                stack.enter_context(
                    mock.patch.object(niche, "ytdlp_json", side_effect=S._forbidden("niche.ytdlp_json"))
                )
            return super()._recompute(d, extra_argv=extra_argv, out_name=out_name)


# ----- 1: foreign_mark examples, L1 property, and pure decide behaviour -----


class ForeignMarkTests(unittest.TestCase):
    """Ruling 47 Decision and Invariant L1: decide.foreign_mark examples, property, and pure decisions."""

    def test_1a_foreign_mark_examples_return_mark(self):
        for mark in ("hi", "HI", "pt-BR", "es_MX"):
            with self.subTest(mark=mark):
                self.assertEqual(decide.foreign_mark(_video_with_mark(mark)), mark)
        # Outer spaces around a foreign mark: both the stored string and the stripped string are valid
        # readings of Ruling 47 / L1; it must be non-None and equal "hi" after stripping.
        got_spaced = decide.foreign_mark(_video_with_mark(" hi "))
        self.assertIn(got_spaced, ("hi", " hi "))

    def test_1b_foreign_mark_examples_return_none(self):
        for val in ("en", "EN", "en-US", "en_GB", " en ", None, "", 5, True):
            with self.subTest(val=val):
                self.assertIsNone(decide.foreign_mark(_video_with_mark(val)))
        with self.subTest(val="missing_key"):
            self.assertIsNone(decide.foreign_mark(_video_with_mark(None, present=False)))

    @PURE
    @given(val=_L1_VALUES)
    def test_1c_L1_property_foreign_mark_over_generated_values(self, val):
        got = decide.foreign_mark(_video_with_mark(val))
        if not isinstance(val, str) or val == "":
            self.assertIsNone(got)
            return
        if _main_subtag(val) == "en":
            self.assertIsNone(got)
        else:
            self.assertIsNotNone(got)
            self.assertIn(got, (val, val.strip()))

    def test_1d_L1_pure_decide_caps_relevance_score_confidence_and_recommend(self):
        # Video with views 100,000, outlier 10, baseline_n 20, median 10,000, age_days 0.
        # lift = log2(10) * 20/24 = 2.7682734...
        # strength = 0.5 + 0.5 * (2.7682734 / 5) = 0.77682734...
        # recency(0) = 1.0
        # For EN (rel 5): score = 1.0 * 0.77682734 = 0.77682734
        # For HI (eff rel min(5, 3) = 3): score = (3/5)**2 * 0.77682734 = 0.36 * 0.77682734 = 0.27965784
        j5 = R._j(relevance=5, sure=0.95, source="strong")
        j3 = R._j(relevance=3, sure=0.95, source="strong")
        v_en = _full_video(vid="yt:en", author="a_en", mark="en-US")
        v_hi = _full_video(vid="yt:hi", author="a_hi", mark="hi")

        expected_hi_score = (3 / 5) ** 2 * (0.5 + 0.5 * (math.log2(10.0) * 20 / 24) / 5) * 1.0
        self.assertAlmostEqual(decide.score(v_hi, j5), expected_hi_score, places=9)
        self.assertAlmostEqual(decide.score(v_hi, j5), decide.score(v_en, j3), places=9)

        # Confidence for v_hi with j5:
        # plain with eff rel 3 = 0.5 * 20/24 + 0.2 * log10(100_001)/6 + 0.3 * 0.95 * 3/5 = 0.754 -> capped 0.74
        self.assertEqual(decide.confidence(v_hi, j5), CONF_CAP)
        self.assertEqual(decide.level(decide.confidence(v_hi, j5)), "medium")
        self.assertEqual(
            decide.confidence_limits(v_hi, j5),
            ["relevance 3 is only loosely related", "the platform marks the language as hi"],
        )

        # With low median too, the language mark line still comes after the relevance reason.
        v_hi_low_med = _full_video(vid="yt:hilm", author="a_hilm", baseline_median=199, mark="pt-BR")
        limits = decide.confidence_limits(v_hi_low_med, j5)
        self.assertEqual(limits[0], "relevance 3 is only loosely related")
        self.assertIn("the platform marks the language as pt-BR", limits)
        self.assertIn("channel median 199 is below 500 views", limits)
        self.assertLess(
            limits.index("relevance 3 is only loosely related"),
            limits.index("the platform marks the language as pt-BR"),
        )

        # In recommend: 3 EN strong + 1 HI strong with k = 4 -> partial (3 refs), HI in loosely_related.
        en_vids = [_full_video(vid=f"yt:e{i}", author=f"ae{i}", mark="en") for i in range(3)]
        all_vids = en_vids + [v_hi]
        js = {v["id"]: copy.deepcopy(j5) for v in all_vids}
        links_ok = {v["id"]: True for v in all_vids}
        res = decide.recommend(all_vids, js, links_ok, k=4)
        self.assertEqual(res["status"], "partial")
        self.assertEqual(sorted(r["id"] for r in res["references"]), ["yt:e0", "yt:e1", "yt:e2"])
        self.assertEqual([r["id"] for r in res["loosely_related"]], ["yt:hi"])
        self.assertEqual(res["why"], "3 of 4 strong references from 3 accounts; 1 loosely related listed apart")
        # Original judgement dict is untouched.
        self.assertEqual(js["yt:hi"]["relevance"], 5)


# ----- 2: full run where a light and strong 5 video has mark "hi" -----


class FullRunForeignMarkTests(_LangBase):
    """Ruling 47 and Invariant L1: a light and strong 5 video marked 'hi' in a full niche run."""

    LIGHT = {"enfive": (5, 0.9), "hifive": (5, 0.95)}
    STRONG = {"enfive": (5, 0.9), "hifive": (5, 0.95)}

    def test_2a_hindi_light_and_strong_five_is_loose_capped_uncounted_and_stored_five(self):
        d = self._run_dir("hi_five_partial")
        en_items = [_yt_short(f"en{i}", "enfive", views=50_000) for i in range(3)]
        # Higher views so yt:hi1 would be rank 1 if not capped by the language mark.
        hi_item = _yt_short("hi1", "hifive", views=100_000)
        items = en_items + [hi_item]

        responses = {v["url"]: {"language": "en"} for v in en_items}
        responses[hi_item["url"]] = {"language": "hi"}
        calls = []
        chat = S.make_judge_chat(self.LIGHT, self.STRONG)

        # k = 4 with 3 EN + 1 HI: HI is not counted, so status is "partial" (3 of 4), not "ok".
        rc, data = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake(responses, calls=calls), k=4, chat=chat
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "partial")
        self.assertEqual(
            data["why"],
            "3 of 4 strong references from 3 accounts; 1 loosely related listed apart",
        )
        self.assertEqual(sorted(r["id"] for r in data["references"]), ["yt:en0", "yt:en1", "yt:en2"])
        for ref in data["references"]:
            self.assertEqual(ref["language_mark"], "en")
            self.assertEqual(ref["reason"]["relevance"], 5)
            self.assertNotIn("model_relevance", ref["reason"])
            self.assertEqual(ref["confidence"]["value"], CONF_STD_5)
            self.assertEqual(ref["confidence"]["level"], "high")
            self.assertEqual(ref["confidence"]["limited_by"], [])

        self.assertEqual([r["id"] for r in data["loosely_related"]], ["yt:hi1"])
        hi_entry = data["loosely_related"][0]
        self.assertEqual(hi_entry["reason"]["relevance"], 3)
        self.assertEqual(hi_entry["reason"]["model_relevance"], 5)
        self.assertEqual(hi_entry["reason"]["judged_by"], "strong")
        self.assertEqual(hi_entry["language_mark"], "hi")
        self.assertLessEqual(hi_entry["confidence"]["value"], CONF_CAP)
        # Hand value: 0.5 * 20/24 + 0.2 * log10(100_001)/6 + 0.3 * 0.95 * 3/5 = 0.754 -> capped 0.74.
        self.assertEqual(hi_entry["confidence"]["value"], CONF_CAP)
        self.assertEqual(hi_entry["confidence"]["level"], "medium")
        self.assertEqual(
            hi_entry["confidence"]["limited_by"],
            ["relevance 3 is only loosely related", "the platform marks the language as hi"],
        )

        # Stored judgement in both judgements and evals still holds the model's 5.
        run_id = self._run_id(d)
        con = self._con(d)
        try:
            j_row = con.execute(
                "SELECT relevance, source FROM judgements WHERE run_id=? AND item_id=?",
                (run_id, "yt:hi1"),
            ).fetchone()
            self.assertEqual(j_row, (5, "strong"))

            cur = con.execute("SELECT * FROM evals WHERE run_id=?", (run_id,))
            cols = [c[0] for c in cur.description]
            id_col = next(c for c in ("target_id", "item_id", "video_id", "item", "video", "id") if c in cols)
            eval_by_id = {row[cols.index(id_col)]: row for row in cur.fetchall()}
            self.assertIn("yt:hi1", eval_by_id)
            self.assertEqual(eval_by_id["yt:hi1"][cols.index("relevance")], 5)
            self.assertEqual(eval_by_id["yt:hi1"][cols.index("angle")], "strong")
        finally:
            con.close()

        self.assertEqual(self._check(d, data), [])

    def test_2b_two_english_and_one_hindi_five_is_not_enough_evidence(self):
        d = self._run_dir("hi_five_not_enough")
        en_items = [_yt_short(f"en{i}", "enfive", views=50_000) for i in range(2)]
        hi_item = _yt_short("hi1", "hifive", views=100_000)
        items = en_items + [hi_item]

        responses = {v["url"]: {"language": "en"} for v in en_items}
        responses[hi_item["url"]] = {"language": "hi"}
        chat = S.make_judge_chat(self.LIGHT, self.STRONG)

        # Only 2 strong EN references (< min_refs = 3): HI cannot lift status to "partial".
        rc, data = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake(responses), k=4, chat=chat
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "not_enough_evidence")
        self.assertEqual(data["references"], [])
        self.assertEqual([r["id"] for r in data["loosely_related"]], ["yt:hi1"])
        self.assertEqual(
            data["why"],
            "only 2 strong references, 2 accounts: not enough evidence; 1 loosely related listed apart",
        )
        self.assertEqual(self._check(d, data), [])


# ----- 3: marks "en-US", null, and a failed read change nothing -----


class NonForeignMarksTests(_LangBase):
    """Ruling 47: 'en-US', null, unusable language strings, and failed reads leave references untouched."""

    TABLE = {"enfive": (5, 0.9)}

    def test_3a_en_us_null_and_failed_read_keep_all_three_references(self):
        d = self._run_dir("en_null_fail")
        v_us = _yt_short("us1", "enfive", views=50_000)
        v_null = _yt_short("null1", "enfive", views=50_000)
        v_fail = _yt_short("fail1", "enfive", views=50_000)
        items = [v_us, v_null, v_fail]

        responses = {
            v_us["url"]: {"language": "en-US"},
            v_null["url"]: {"language": None},
            v_fail["url"]: RuntimeError("yt-dlp timeout"),
        }
        chat = S.make_judge_chat(self.TABLE, self.TABLE)
        rc, data = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake(responses), k=3, chat=chat
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["loosely_related"], [])
        self.assertEqual(data["why"], "3 strong references from 3 accounts")

        by_id = {r["id"]: r for r in data["references"]}
        self.assertEqual(sorted(by_id), ["yt:fail1", "yt:null1", "yt:us1"])
        self.assertEqual(by_id["yt:us1"]["language_mark"], "en-US")
        self.assertIsNone(by_id["yt:null1"]["language_mark"])
        self.assertIsNone(by_id["yt:fail1"]["language_mark"])

        for ref in by_id.values():
            self.assertEqual(ref["reason"]["relevance"], 5)
            self.assertNotIn("model_relevance", ref["reason"])
            self.assertEqual(ref["confidence"]["value"], CONF_STD_5)
            self.assertEqual(ref["confidence"]["level"], "high")
            self.assertEqual(ref["confidence"]["limited_by"], [])

        db_path = self._paths(d)[0]
        self.assertEqual(_extra_of(db_path, "yt:us1").get("platform_language"), "en-US")
        null_extra = _extra_of(db_path, "yt:null1")
        self.assertIn("platform_language", null_extra)
        self.assertIsNone(null_extra["platform_language"])
        self.assertNotIn("platform_language", _extra_of(db_path, "yt:fail1"))

        self.assertEqual(self._check(d, data), [])

    def test_3b_missing_empty_na_and_none_strings_store_null_and_change_nothing(self):
        d = self._run_dir("unusable_strings")
        cases = [
            ("miss", {}),
            ("empty", {"language": ""}),
            ("na", {"language": "NA"}),
            ("none", {"language": "none"}),
        ]
        items = [_yt_short(cid, "enfive", views=50_000) for cid, _ in cases]
        responses = {it["url"]: resp for it, (_, resp) in zip(items, cases)}
        chat = S.make_judge_chat(self.TABLE, self.TABLE)

        rc, data = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake(responses), k=4, chat=chat
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)
        db_path = self._paths(d)[0]
        for ref in data["references"]:
            self.assertIsNone(ref["language_mark"])
            self.assertEqual(ref["confidence"]["value"], CONF_STD_5)
            self.assertEqual(ref["confidence"]["level"], "high")
            self.assertNotIn("model_relevance", ref["reason"])
            extra = _extra_of(db_path, ref["id"])
            self.assertIn("platform_language", extra)
            self.assertIsNone(extra["platform_language"])
        self.assertEqual(self._check(d, data), [])


# ----- 4: read eligibility, ordering, 3k cap, caching, retries, and exact sources lines -----


class MarkReadRulesTests(_LangBase):
    """Ruling 47 Reading and Invariant L2: who is read, in what order, how many, retry, and sources line."""

    def test_4a_non_youtube_items_are_never_read_and_no_sources_line_when_none_tried(self):
        d = self._run_dir("non_yt_only")
        tt_items = [
            R._tt_item(f"t{i}", f"Busy dad routine workout tt {i}", author=f"tt_acc_{i}", views=180_000)
            for i in range(3)
        ]
        prov = R._FakeSearchProvider(platforms=("instagram",), max_cost=50_000, actual_charge=40_000)
        calls = []
        chat = S.make_judge_chat({"workout": (5, 0.9)}, {"workout": (5, 0.9)})
        yt = S.make_yt([], precise=[], wide_original=[])

        rc, data = self._run_with_marks(
            d,
            ytdlp_fn=_make_ytdlp_fake({}, calls=calls),
            yt_fn=yt,
            tt_items=tt_items,
            accounts=("tt_acc_0", "tt_acc_1", "tt_acc_2"),
            provider=prov,
            tags=("dadfit",),
            chat_fn=chat,
            k=4,
            max_usd=2.0,
            free_only=False,
        )
        self.assertEqual(rc, 0)
        self.assertTrue(prov.calls, msg="paid Instagram search must have run")
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)
        self.assertEqual(calls, [], msg="TikTok and Instagram must never trigger ytdlp_json")
        self.assertEqual(_lang_sources(data), [], msg="no sources line when no read was tried")
        for ref in data["references"]:
            self.assertIn(ref["platform"], ("tiktok", "instagram"))
            self.assertIsNone(ref["language_mark"])
        self.assertEqual(self._check(d, data), [])

    def test_4b_mixed_platforms_read_youtube_only(self):
        d = self._run_dir("mixed_platforms")
        yt_items = [_yt_short(f"y{i}", "workout", views=50_000) for i in range(2)]
        tt_items = [
            R._tt_item(f"t{i}", f"Busy dad routine workout tt {i}", author=f"tt_acc_{i}", views=180_000)
            for i in range(2)
        ]
        prov = R._FakeSearchProvider(platforms=("instagram",), max_cost=50_000, actual_charge=40_000)
        calls = []
        chat = S.make_judge_chat({"workout": (5, 0.9)}, {"workout": (5, 0.9)})
        yt = S.make_yt(yt_items, precise=[], wide_original=[])

        rc, data = self._run_with_marks(
            d,
            ytdlp_fn=_make_ytdlp_fake({}, calls=calls),
            yt_fn=yt,
            tt_items=tt_items,
            accounts=("tt_acc_0", "tt_acc_1"),
            provider=prov,
            tags=("dadfit",),
            chat_fn=chat,
            k=4,
            max_usd=2.0,
            free_only=False,
        )
        self.assertEqual(rc, 0)
        self.assertTrue(prov.calls, msg="paid Instagram search must have run")
        self.assertEqual({url for _, _, url in calls}, {v["url"] for v in yt_items})
        self.assertEqual(
            _lang_sources(data),
            [{"source": "youtube language", "ok": True, "count": 2, "error": ""}],
        )

    def test_4c_only_gated_youtube_with_final_relevance_three_or_more_after_strong_before_links(self):
        d = self._run_dir("final_rel_filter")
        light = {
            "stayfive": (5, 0.9),
            "stayfour": (4, 0.9),
            "staythree": (3, 0.9),
            "raisethree": (2, 0.5),  # uncertain -> escalated -> strong 3 -> must be read
            "droptwo": (5, 0.9),     # escalated -> strong 2 -> must NOT be read
            "onlytwo": (2, 0.9),
            "offzero": (0, 0.9),
            "lowviews": (5, 0.9),
        }
        strong = {
            "stayfive": (5, 0.9),
            "stayfour": (4, 0.9),
            "staythree": (3, 0.9),
            "raisethree": (3, 0.9),
            "droptwo": (2, 0.9),
            "onlytwo": (2, 0.9),
            "offzero": (0, 0.9),
        }
        v_five = _yt_short("f5", "stayfive")
        v_four = _yt_short("f4", "stayfour")
        v_three = _yt_short("f3", "staythree")
        v_raised = _yt_short("r3", "raisethree")
        v_dropped = _yt_short("d2", "droptwo")
        v_two = _yt_short("l2", "onlytwo")
        v_zero = _yt_short("l0", "offzero")
        v_unjudged = _yt_short("uj", "unjudgedmk")
        v_ungated = _yt_short("ug", "lowviews", views=200)
        items = [v_five, v_four, v_three, v_raised, v_dropped, v_two, v_zero, v_unjudged, v_ungated]

        events = []
        calls = []
        base_chat = S.make_judge_chat(light, strong)

        def recording_chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
            if stage in ("judge", "judge_strong"):
                events.append((stage, None))
            return base_chat(stage, content, max_tokens=max_tokens, system=system, retries=retries)

        def recording_links(url):
            events.append(("link_check", url))
            return True

        rc, data = self._run_yt_items(
            d,
            items,
            ytdlp_fn=_make_ytdlp_fake({}, calls=calls, events=events),
            k=4,
            chat=recording_chat,
            links_ok_fn=recording_links,
        )
        self.assertEqual(rc, 0)
        expected_urls = {v_five["url"], v_four["url"], v_three["url"], v_raised["url"]}
        self.assertEqual({url for _, _, url in calls}, expected_urls)
        self.assertEqual(
            _lang_sources(data),
            [{"source": "youtube language", "ok": True, "count": 4, "error": ""}],
        )

        # Every ytdlp_json read happens after the last strong judge call and before any link check.
        strong_idx = [i for i, (ev, _) in enumerate(events) if ev == "judge_strong"]
        read_idx = [i for i, (ev, _) in enumerate(events) if ev == "ytdlp_json"]
        link_idx = [i for i, (ev, _) in enumerate(events) if ev == "link_check"]
        self.assertTrue(strong_idx and read_idx and link_idx)
        self.assertLess(max(strong_idx), min(read_idx))
        self.assertLess(max(read_idx), min(link_idx))

    def test_4d_best_score_first_and_at_most_3k_reads_with_k_three(self):
        d = self._run_dir("cap_3k_best_first")
        # k = 3 -> at most 3k = 9 reads. Build 12 eligible YouTube videos, all relevance 5,
        # median 10,000, channel_count 20.
        # Put the 3 lowest-scoring videos FIRST in input order and with alphabetically smallest ids
        # (a01..a03) so input order or id order would pick them, while best-score-first skips them.
        # Bottom 3 (views 20k, 25k, 30k, age 30d): highest score is a03:
        #   lift = log2(3) * 20/24 = 1.3208, strength = 0.6321, recency(30) = 0.6858 -> score = 0.4335.
        # Top 9 (views 100k..300k, age 2d): lowest score is z01 (views 100k):
        #   lift = log2(10) * 20/24 = 2.7683, strength = 0.7768, recency(2) = 0.9681 -> score = 0.7520.
        bottom3 = [
            _yt_short(f"a0{i + 1}", "enfive", views=20_000 + i * 5_000, median=10_000, channel_count=20, age_days=30)
            for i in range(3)
        ]
        top9 = [
            _yt_short(f"z0{i + 1}", "enfive", views=100_000 + i * 25_000, median=10_000, channel_count=20, age_days=2)
            for i in range(9)
        ]
        items = bottom3 + top9
        calls = []
        chat = S.make_judge_chat({"enfive": (5, 0.9)}, {"enfive": (5, 0.9)})

        rc, data = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake({}, calls=calls), k=3, chat=chat
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 9, msg="at most 3k = 9 reads for k = 3")
        self.assertEqual({url for _, _, url in calls}, {v["url"] for v in top9})
        for v in bottom3:
            self.assertNotIn(v["url"], {url for _, _, url in calls})
        for arg_list, timeout, url in calls:
            self.assertEqual(arg_list, ["--skip-download", url])
            self.assertEqual(timeout, 60)
        self.assertEqual(
            _lang_sources(data),
            [{"source": "youtube language", "ok": True, "count": 9, "error": ""}],
        )

    def test_4e_cached_extra_skipped_including_null_failed_retried_and_exact_sources_lines(self):
        d = self._run_dir("retry_and_cache")
        items = [_yt_short(f"r{i}", "enfive", views=50_000 + i * 1_000) for i in range(5)]
        chat = S.make_judge_chat({"enfive": (5, 0.9)}, {"enfive": (5, 0.9)})

        # Run 1: r0 -> "hi", r1 -> "en-US", r2 -> None (stored null), r3 & r4 -> raise (2 failed).
        resp1 = {
            items[0]["url"]: {"language": "hi"},
            items[1]["url"]: {"language": "en-US"},
            items[2]["url"]: {"language": None},
            items[3]["url"]: RuntimeError("read failed 1"),
            items[4]["url"]: RuntimeError("read failed 2"),
        }
        calls1 = []
        rc1, data1 = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake(resp1, calls=calls1), k=3, chat=chat
        )
        self.assertEqual(rc1, 0)
        self.assertEqual({url for _, _, url in calls1}, {v["url"] for v in items})
        self.assertEqual(
            _lang_sources(data1),
            [{"source": "youtube language", "ok": False, "count": 3, "error": "2 reads failed"}],
        )

        db_path = self._paths(d)[0]
        self.assertEqual(_extra_of(db_path, "yt:r0").get("platform_language"), "hi")
        self.assertEqual(_extra_of(db_path, "yt:r1").get("platform_language"), "en-US")
        r2_extra = _extra_of(db_path, "yt:r2")
        self.assertIn("platform_language", r2_extra)
        self.assertIsNone(r2_extra["platform_language"])
        self.assertNotIn("platform_language", _extra_of(db_path, "yt:r3"))
        self.assertNotIn("platform_language", _extra_of(db_path, "yt:r4"))

        # Run 2 on the same store: r0, r1, r2 (even though null!) must NOT be read again;
        # r3 and r4 (failed in Run 1, nothing stored) MUST be read again.
        resp2 = {
            items[3]["url"]: {"language": "en"},
            items[4]["url"]: {"language": "pt-BR"},
        }
        calls2 = []
        rc2, data2 = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake(resp2, calls=calls2), k=3, chat=chat
        )
        self.assertEqual(rc2, 0)
        self.assertEqual({url for _, _, url in calls2}, {items[3]["url"], items[4]["url"]})
        self.assertEqual(
            _lang_sources(data2),
            [{"source": "youtube language", "ok": True, "count": 2, "error": ""}],
        )
        self.assertEqual(_extra_of(db_path, "yt:r3").get("platform_language"), "en")
        self.assertEqual(_extra_of(db_path, "yt:r4").get("platform_language"), "pt-BR")
        self.assertEqual(sorted(r["id"] for r in data2["references"]), ["yt:r1", "yt:r2", "yt:r3"])
        self.assertEqual(sorted(r["id"] for r in data2["loosely_related"]), ["yt:r0", "yt:r4"])

        # Run 3 on the same store: every item already has platform_language in items.extra ->
        # 0 reads tried and NO "youtube language" line in sources.
        calls3 = []
        rc3, data3 = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake({}, calls=calls3), k=3, chat=chat
        )
        self.assertEqual(rc3, 0)
        self.assertEqual(calls3, [])
        self.assertEqual(_lang_sources(data3), [])
        self.assertEqual(self._check(d, data3), [])


# ----- 5: niche.check finds each of the three new spoils and passes the unbroken result -----


class CheckLanguageMarkSpoilsTests(_LangBase):
    """Ruling 47 and Invariant O5: niche.check catches each language_mark spoil in isolation."""

    TABLE = {"enfive": (5, 0.9), "hifive": (5, 0.95)}

    def _make_good(self, d):
        items = [
            _yt_short("e0", "enfive", views=50_000),
            _yt_short("e1", "enfive", views=50_000),
            _yt_short("e2", "enfive", views=50_000),
            _yt_short("h0", "hifive", views=100_000),
        ]
        responses = {
            items[0]["url"]: {"language": "en"},
            items[1]["url"]: {"language": "en-US"},
            items[2]["url"]: {"language": None},
            items[3]["url"]: {"language": "hi"},
        }
        chat = S.make_judge_chat(self.TABLE, self.TABLE)
        rc, data = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake(responses), k=3, chat=chat
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 3)
        self.assertEqual(len(data["loosely_related"]), 1)
        return data

    def test_5_check_passes_unbroken_and_finds_all_three_new_spoils(self):
        d = self._run_dir("check_lang_spoils")
        good = self._make_good(d)
        self.assertEqual(self._check(d, copy.deepcopy(good)), [])

        # Spoil 1: a reference with a foreign language_mark (matching the store so only this rule triggers).
        db_path = self._paths(d)[0]
        ref0_id = good["references"][0]["id"]
        orig_extra = _extra_of(db_path, ref0_id)
        con = sqlite3.connect(db_path)
        try:
            updated = dict(orig_extra)
            updated["platform_language"] = "hi"
            con.execute("UPDATE items SET extra=? WHERE id=?", (json.dumps(updated), ref0_id))
            con.commit()
        finally:
            con.close()
        try:
            bad_ref_foreign = copy.deepcopy(good)
            bad_ref_foreign["references"][0]["language_mark"] = "hi"
            self.assertTrue(
                self._check(d, bad_ref_foreign),
                msg="check did not find: reference with foreign language_mark",
            )
        finally:
            con = sqlite3.connect(db_path)
            try:
                con.execute("UPDATE items SET extra=? WHERE id=?", (json.dumps(orig_extra), ref0_id))
                con.commit()
            finally:
                con.close()

        # Verify restored store still passes unbroken result.
        self.assertEqual(self._check(d, copy.deepcopy(good)), [])

        # Spoil 2: a loose entry with a foreign mark whose limited_by lacks the language text.
        def loose_lacks_lang_text(r):
            r["loosely_related"][0]["confidence"]["limited_by"] = ["relevance 3 is only loosely related"]

        def loose_wrong_lang_text(r):
            r["loosely_related"][0]["confidence"]["limited_by"] = [
                "relevance 3 is only loosely related",
                "the platform marks the language as fr",
            ]

        # Spoil 3: a language_mark that differs from the store (without triggering Spoil 1 or Spoil 2).
        def ref_mark_differs_en_variant(r):
            # Store has "en" for yt:e0 (or "en-US" for yt:e1); swap to a different English tag.
            cur = r["references"][0]["language_mark"]
            r["references"][0]["language_mark"] = "en-GB" if cur != "en-GB" else "en"

        def ref_mark_differs_null(r):
            for ref in r["references"]:
                if ref["language_mark"] is not None:
                    ref["language_mark"] = None
                    return

        def loose_mark_differs_store(r):
            # Store has "hi"; change both mark and limited_by to "fr" so only store-mismatch triggers.
            r["loosely_related"][0]["language_mark"] = "fr"
            r["loosely_related"][0]["confidence"]["limited_by"] = [
                "relevance 3 is only loosely related",
                "the platform marks the language as fr",
            ]

        spoils = [
            ("loose entry with foreign mark lacking limited_by text", loose_lacks_lang_text),
            ("loose entry with foreign mark naming wrong language in limited_by", loose_wrong_lang_text),
            ("reference language_mark differs from store (other English tag)", ref_mark_differs_en_variant),
            ("reference language_mark differs from store (changed to null)", ref_mark_differs_null),
            ("loose language_mark differs from store", loose_mark_differs_store),
        ]
        for label, breaker in spoils:
            with self.subTest(spoil=label):
                bad = copy.deepcopy(good)
                breaker(bad)
                self.assertTrue(self._check(d, bad), msg=f"check did not find: {label}")


# ----- 6: --recompute after a run with marks -----


class RecomputeWithMarksTests(_LangBase):
    """Ruling 44, Ruling 47, Invariants L2 and O6: --recompute reads no marks and matches the run."""

    TABLE = {"enfive": (5, 0.9), "hifive": (5, 0.95), "esfour": (4, 0.9)}

    def test_6_recompute_makes_no_ytdlp_call_and_matches_run_references_loose_and_why(self):
        d = self._run_dir("recompute_marks")
        v_en1 = _yt_short("e1", "enfive", views=50_000)
        v_en2 = _yt_short("e2", "enfive", views=55_000)
        v_fail = _yt_short("f1", "enfive", views=60_000)  # no stored key in items.extra after failed read
        v_hi = _yt_short("h1", "hifive", views=100_000)
        v_es = _yt_short("s1", "esfour", views=90_000)
        items = [v_en1, v_en2, v_fail, v_hi, v_es]

        responses = {
            v_en1["url"]: {"language": "en"},
            v_en2["url"]: {"language": "en-US"},
            v_fail["url"]: RuntimeError("yt-dlp failed during run"),
            v_hi["url"]: {"language": "hi"},
            v_es["url"]: {"language": "es_MX"},
        }
        chat = S.make_judge_chat(self.TABLE, self.TABLE)
        rc, run_data = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake(responses), k=4, chat=chat
        )
        self.assertEqual(rc, 0)
        self.assertEqual(run_data["status"], "partial")
        self.assertEqual(
            run_data["why"],
            "3 of 4 strong references from 3 accounts; 2 loosely related listed apart",
        )
        # Confirm yt:f1 truly has no platform_language key in items.extra; --recompute must still not call ytdlp_json.
        self.assertNotIn("platform_language", _extra_of(self._paths(d)[0], "yt:f1"))

        run_id = self._run_id(d)
        con = self._con(d)
        try:
            runs_before = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        finally:
            con.close()

        # _recompute patches util.ytdlp_json (and every source/model/link/provider) with S._forbidden.
        rc1, rec1, _out1, err1 = self._recompute(d, extra_argv=[str(run_id)], out_name="rec1.json")
        self.assertEqual(rc1, 0, msg=err1)
        self.assertEqual(rec1["references"], run_data["references"])
        self.assertEqual(rec1["loosely_related"], run_data["loosely_related"])
        self.assertEqual(rec1["why"], run_data["why"])
        self.assertEqual(rec1["status"], run_data["status"])
        self.assertEqual(rec1["spend"]["llm_calls"], 0)
        self.assertEqual(self._check(d, rec1), [])

        # Running --recompute a second time gives equal results except generated_at, and adds no run rows (O6).
        rc2, rec2, _out2, err2 = self._recompute(d, extra_argv=[str(run_id)], out_name="rec2.json")
        self.assertEqual(rc2, 0, msg=err2)
        con = self._con(d)
        try:
            runs_after = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        finally:
            con.close()
        self.assertEqual(runs_after, runs_before)

        rec1_cmp = copy.deepcopy(rec1)
        rec2_cmp = copy.deepcopy(rec2)
        rec1_cmp.pop("generated_at", None)
        rec2_cmp.pop("generated_at", None)
        self.assertEqual(rec1_cmp, rec2_cmp)


# ----- 7: language mark gaps (ruling 47 gate, non-dict reader results, ruling 42 pool) -----


class LanguageMarkGaps(_LangBase):
    """Ruling 42, Ruling 47: mark read gates, non-dict results as failed reads, and foreign marks in strong pool."""

    TABLE = {"enfive": (5, 0.9)}

    def test_7a_ungated_youtube_video_judged_five_gets_no_ytdlp_call(self):
        d = self._run_dir("ungated_no_ytdlp")
        # Three gated videos (views = 50,000 >= 1,000) that pass gate and are read.
        v_gated = [_yt_short(f"g{i}", "enfive", views=50_000) for i in range(3)]
        # One ungated video under 1,000 views (views = 500) that fails gate.
        v_ungated = _yt_short("ug", "enfive", views=500)
        items = v_gated + [v_ungated]

        # Verify gate failure directly on v_ungated (Ruling 6, DECISION_LAYER.md line 61).
        gate_ok, gate_why = decide.gate(v_ungated)
        self.assertFalse(gate_ok)
        self.assertTrue(gate_why)

        calls = []
        chat = S.make_judge_chat(self.TABLE, self.TABLE)
        rc, data = self._run_yt_items(
            d, items, ytdlp_fn=_make_ytdlp_fake({}, calls=calls), k=3, chat=chat
        )
        self.assertEqual(rc, 0)
        # Ruling 47: only gated YouTube videos with final relevance >= 3 get ytdlp_json calls.
        self.assertEqual({url for _, _, url in calls}, {v["url"] for v in v_gated})
        self.assertNotIn(v_ungated["url"], {url for _, _, url in calls})

        # Exactly 3 reads succeeded, none failed.
        self.assertEqual(
            _lang_sources(data),
            [{"source": "youtube language", "ok": True, "count": 3, "error": ""}],
        )

        # Nothing is stored in items.extra for the ungated video.
        db_path = self._paths(d)[0]
        self.assertNotIn("platform_language", _extra_of(db_path, v_ungated["id"]) or {})
        for v in v_gated:
            self.assertEqual(_extra_of(db_path, v["id"]).get("platform_language"), "en")

        # The ungated video is rejected and never recommended.
        self.assertEqual(data["rejected"], {"views < 1000": 1})
        self.assertEqual(data["status"], "ok")
        self.assertEqual(sorted(r["id"] for r in data["references"]), sorted(v["id"] for v in v_gated))
        self.assertEqual(self._check(d, data), [])

    def test_7b_non_dict_mark_reader_result_counts_as_failed_read(self):
        # Test both None and a list: when ytdlp_json returns a non-dict value, it counts as a failed read.
        for label, non_dict_val in (("none", None), ("list", ["unexpected"])):
            with self.subTest(non_dict=label):
                d = self._run_dir(f"non_dict_{label}")
                v_ok1 = _yt_short("ok1", "enfive", views=50_000)
                v_ok2 = _yt_short("ok2", "enfive", views=50_000)
                v_bad = _yt_short("bad", "enfive", views=50_000)
                items = [v_ok1, v_ok2, v_bad]

                responses = {
                    v_ok1["url"]: {"language": "en"},
                    v_ok2["url"]: {"language": "en-US"},
                    v_bad["url"]: non_dict_val,
                }
                calls = []
                chat = S.make_judge_chat(self.TABLE, self.TABLE)
                rc, data = self._run_yt_items(
                    d, items, ytdlp_fn=_make_ytdlp_fake(responses, calls=calls), k=3, chat=chat
                )
                self.assertEqual(rc, 0)
                self.assertEqual({url for _, _, url in calls}, {v["url"] for v in items})

                # Ruling 47: 2 succeeded, 1 failed read -> ok is False, count is 2, error is "1 reads failed".
                self.assertEqual(
                    _lang_sources(data),
                    [{"source": "youtube language", "ok": False, "count": 2, "error": "1 reads failed"}],
                )

                # Key platform_language stays absent from items.extra for the failed read item.
                db_path = self._paths(d)[0]
                self.assertEqual(_extra_of(db_path, v_ok1["id"]).get("platform_language"), "en")
                self.assertEqual(_extra_of(db_path, v_ok2["id"]).get("platform_language"), "en-US")
                self.assertNotIn("platform_language", _extra_of(db_path, v_bad["id"]))

                # The failed read leaves language_mark as None, keeping the reference intact.
                by_id = {r["id"]: r for r in data["references"]}
                self.assertEqual(sorted(by_id), ["yt:bad", "yt:ok1", "yt:ok2"])
                self.assertIsNone(by_id["yt:bad"]["language_mark"])
                self.assertEqual(by_id["yt:ok1"]["language_mark"], "en")
                self.assertEqual(by_id["yt:ok2"]["language_mark"], "en-US")
                self.assertEqual(data["status"], "ok")
                self.assertEqual(self._check(d, data), [])

    def test_7c_earlier_run_hindi_mark_excluded_from_ruling_42_strong_pool(self):
        d = self._run_dir("hi_earlier_run_pool")
        v_en1 = _yt_short("en1", "enfive", views=50_000)
        v_en2 = _yt_short("en2", "enfive", views=55_000)
        v_hi = _yt_short("hi1", "hifive", views=100_000)

        table = {"enfive": (5, 0.9), "hifive": (5, 0.95)}
        base_chat = S.make_judge_chat(table, table)

        def chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
            if stage == "profile":
                return json.dumps({"youtube_queries": S.PHRASES})
            return base_chat(stage, content, max_tokens=max_tokens, system=system, retries=retries)

        # Earlier run (Run 1): fetch v_hi, read its language mark as "hi", and store it in items.extra.
        resp1 = {v_hi["url"]: {"language": "hi"}}
        calls1 = []
        rc1, data1 = self._run_yt_items(
            d, [v_hi], ytdlp_fn=_make_ytdlp_fake(resp1, calls=calls1), k=3, chat=chat
        )
        self.assertEqual(rc1, 0)
        db_path = self._paths(d)[0]
        self.assertEqual(_extra_of(db_path, v_hi["id"]).get("platform_language"), "hi")

        # Second run (Run 2) on the same store: k = 3 with two other light-5 videos (v_en1, v_en2)
        # plus v_hi (judged 5 by light model).
        # Ruling 47: foreign mark "hi" caps effective relevance at min(5, 3) = 3 for every decision.
        # Ruling 42: strong pool counts only gated videos with light relevance >= 4.
        # v_hi is not strong (effective relevance 3 < 4), so strong pool is 2, not 3.
        # With k = 3, 3k = 9, strong pool 2 < 9 triggers precise round with "strong pool 2 < 9".
        items2 = [v_en1, v_en2, v_hi]
        resp2 = {v_en1["url"]: {"language": "en"}, v_en2["url"]: {"language": "en-US"}}
        calls2 = []
        yt2 = S.make_yt(items2, precise=[], wide_original=[])
        rc2, data2 = self._run_with_marks(
            d,
            ytdlp_fn=_make_ytdlp_fake(resp2, calls=calls2),
            yt_fn=yt2,
            chat_fn=chat,
            tags=("dadfit_r2",),
            queries=("dad workout r2",),
            k=3,
            yt_wide_items=[],
        )
        self.assertEqual(rc2, 0)

        # v_hi was already cached with mark "hi", so only v_en1 and v_en2 get ytdlp_json calls in Run 2.
        self.assertEqual({url for _, _, url in calls2}, {v_en1["url"], v_en2["url"]})
        self.assertNotIn(v_hi["url"], {url for _, _, url in calls2})

        # Ruling 42 decision: strong pool is 2 < 9 (not 3).
        precise = S._precise_decisions(data2)
        self.assertEqual(len(precise), 1)
        self.assertEqual(precise[0]["why"], "free, precise: strong pool 2 < 9")
        self.assertEqual(precise[0]["tag"], "; ".join(S.PHRASES))

        # Ruling 43: after precise round, strong pool is still 2 < k (3), triggering wide round.
        wide = S._wide_decisions(data2)
        self.assertEqual(len(wide), 1)
        self.assertEqual(wide[0]["why"], "free, wider: strong pool 2 < 3")

        # In Run 2 result: v_hi is loosely related with model_relevance 5, not a reference.
        self.assertEqual([r["id"] for r in data2["loosely_related"]], [v_hi["id"]])
        hi_entry = data2["loosely_related"][0]
        self.assertEqual(hi_entry["reason"]["relevance"], 3)
        self.assertEqual(hi_entry["reason"]["model_relevance"], 5)
        self.assertEqual(hi_entry["language_mark"], "hi")

        # Stored judgement keeps the model's 5 (Ruling 47).
        run_id2 = self._run_id(d)
        con = self._con(d)
        try:
            j_row = con.execute(
                "SELECT relevance, source FROM judgements WHERE run_id=? AND item_id=?",
                (run_id2, v_hi["id"]),
            ).fetchone()
            self.assertEqual(j_row, (5, "strong"))
        finally:
            con.close()

        self.assertEqual(self._check(d, data2), [])


if __name__ == "__main__":
    unittest.main()
