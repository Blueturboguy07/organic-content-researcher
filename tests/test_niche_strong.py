"""Full runs of the niche command for the strong-only rules (docs/DECISION_LAYER.md rulings 37 to 44).

Fakes come from tests/test_rulings.py (fake sources, fake model, fake links, temporary store and ledger). The
decisions are read from the output file, the exit code and the calls the fakes received. Written from the rules
only, by the test author.
"""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import contextlib
import copy
import io
import json
import math
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

try:
    from tests import test_rulings as R
except ImportError:
    import test_rulings as R

from researcher import db as D, decide, describe, links, llm, niche, providers, util  # noqa: E402
from researcher.collectors import video as video_collectors  # noqa: E402

PHRASES = ["busy dad stretch routine", "dad home workout"]

# Marker word in the title -> (relevance, sure). The light judge and the stronger judge differ where a test needs it.
LIGHT_TABLE = {
    "basestrong": (5, 1.0),
    "precisevid": (5, 1.0),
    "looseonly": (3, 0.5),
    "lowerme": (4, 0.9),
    "raiseme": (3, 0.5),
}
STRONG_TABLE = {
    "basestrong": (5, 1.0),
    "precisevid": (5, 1.0),
    "looseonly": (3, 0.5),
    "lowerme": (3, 0.9),
    "raiseme": (4, 0.9),
}


def _yt(idx, marker, median=10_000, views=50_000):
    text = f"Busy dad routine {marker} clip {idx}"
    return R._yt_item(idx, text, views=views, channel_median=median, channel_count=20)


def _lookup(table, chunk_lower):
    for marker, value in table.items():
        if marker in chunk_lower:
            return value
    return (5, 1.0)


def _active_profile():
    """The profile the fake youtube source sees: util.APPS_OVERRIDE, as one profile or as {name: profile}."""
    ov = getattr(util, "APPS_OVERRIDE", None)
    if isinstance(ov, dict) and "youtube_queries" not in ov and len(ov) == 1:
        ov = next(iter(ov.values()))
    if isinstance(ov, (list, tuple)) and len(ov) == 1:
        ov = ov[0]
    return ov


def _is_precise(profile, phrases):
    return (
        isinstance(profile, dict)
        and profile.get("youtube_queries") == list(phrases)
        and not profile.get("youtube_hashtags")
        and not profile.get("youtube_channels")
    )


def make_chat(profile_reply=None, profile_exc=None, log=None):
    """Fake model. The light judge answers LIGHT_TABLE, the stronger judge STRONG_TABLE.

    The "profile" stage returns `profile_reply` (or raises `profile_exc`); by default it returns no phrases.
    """
    counter = [0]

    def chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
        if log is not None:
            log.append(stage)
        if stage == "describe":
            counter[0] += 1
            return R._default_describe_reply(counter[0])
        if stage == "profile":
            if profile_exc is not None:
                raise profile_exc
            if profile_reply is not None:
                return profile_reply
            return json.dumps({"youtube_queries": []})
        if stage == "judge":
            table = LIGHT_TABLE
        elif stage == "judge_strong":
            table = STRONG_TABLE
        else:
            return "{}"
        out = []
        for bid, chunk in R._parse_batch_sections(content):
            rel, sure = _lookup(table, chunk.lower())
            out.append({"id": bid, "relevance": rel, "sure": sure, "reason": "fits busy dad fitness"})
        return json.dumps(out)

    return chat


def make_yt(first, precise=None, wide_original=None, log=None, phrases=PHRASES):
    """Fake free YouTube source. The first round returns `first`. A wide call whose active profile is exactly the
    phrases returns `precise`; any other wide call returns `wide_original`. Every call is logged with its profile."""

    def yt_fn(db, wide=False):
        profile = _active_profile()
        if log is not None:
            log.append((bool(wide), copy.deepcopy(profile)))
        if not wide:
            return copy.deepcopy(list(first)), []
        if _is_precise(profile, phrases):
            return copy.deepcopy(list(precise or [])), []
        return copy.deepcopy(list(wide_original or [])), []

    return yt_fn


def make_judge_chat(light, strong, *, strong_fail_on=None, describe_reply=None, asked=None, prompts=None):
    """Fake model with explicit tables (ruling 45 runs). `light` and `strong` map a marker in the title to
    (relevance, sure). A video whose marker is in no table entry gets no answer, so it is left out of the reply.
    `asked` collects (stage, marker) for every video a judge is asked about. `prompts` collects (stage, marker,
    text) with the whole text of the call (content and system). A stronger-judge call whose text holds
    `strong_fail_on` raises, like a failed model call."""
    counter = [0]

    def chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
        if stage == "describe":
            counter[0] += 1
            return describe_reply if describe_reply is not None else R._default_describe_reply(counter[0])
        if stage == "profile":
            return json.dumps({"youtube_queries": []})
        if stage not in ("judge", "judge_strong"):
            return "{}"
        table = light if stage == "judge" else strong
        text = R._content_text(content)
        whole = text + "\n" + str(system or "")
        if stage == "judge_strong" and strong_fail_on is not None and strong_fail_on in text.lower():
            raise RuntimeError("second judge down")
        out = []
        for bid, chunk in R._parse_batch_sections(content):
            marker = next((m for m in table if m in chunk.lower()), None)
            if asked is not None:
                asked.append((stage, marker))
            if prompts is not None:
                prompts.append((stage, marker, whole))
            if marker is None:
                continue
            rel, sure = table[marker]
            out.append({"id": bid, "relevance": rel, "sure": sure, "reason": "fits busy dad fitness"})
        return json.dumps(out)

    return chat


def _forbidden(name):
    def _fail(*args, **kwargs):
        raise AssertionError(f"{name} must never be called by recompute")
    return _fail


def _precise_decisions(data):
    return [d for d in data["decisions"] if str(d.get("why", "")).startswith("free, precise")]


def _wide_decisions(data):
    return [d for d in data["decisions"] if str(d.get("why", "")).startswith("free, wider")]


class NicheStrongRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="niche_strong_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def setUp(self):
        # Same network, sign-in and account guards as the end-to-end class in test_rulings.
        R.NicheRunEndToEndTests.setUp(self)

    def _run_dir(self, label):
        type(self)._seq += 1
        d = os.path.join(self._tmp, f"{label}_{type(self)._seq}")
        os.makedirs(d, exist_ok=True)
        return d

    def _paths(self, d):
        return (
            os.path.join(d, "store.sqlite"),
            os.path.join(d, "refs.json"),
            os.path.join(d, "ledger.jsonl"),
        )

    def _run(self, d, **kwargs):
        db_path, out_path, ledger_path = self._paths(d)
        kwargs.setdefault("free_only", True)
        return R.NicheRunEndToEndTests._run_niche(
            self, db_path=db_path, out_path=out_path, ledger_path=ledger_path, **kwargs
        )

    def _check(self, d, data):
        db = R._fresh_db(d, "store.sqlite")
        try:
            return niche.check(db, data)
        finally:
            db.close()

    # ----- 1: four strong and eight loose -----

    def test_1_four_strong_and_eight_loose_is_partial_with_exact_why(self):
        d = self._run_dir("four_strong")
        items = [_yt(i, "basestrong") for i in range(4)] + [_yt(10 + i, "looseonly") for i in range(8)]
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=make_chat(), k=10)
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "partial")
        self.assertEqual(sorted(r["id"] for r in data["references"]), ["yt:0", "yt:1", "yt:2", "yt:3"])
        for r in data["references"]:
            self.assertIn(r["reason"]["relevance"], (4, 5))
        self.assertEqual(sorted(r["id"] for r in data["loosely_related"]), [f"yt:{10 + i}" for i in range(8)])
        for r in data["loosely_related"]:
            self.assertEqual(r["reason"]["relevance"], 3)
        self.assertEqual(data["why"], "4 of 10 strong references from 4 accounts; 8 loosely related listed apart")
        self.assertEqual(self._check(d, data), [])

    # ----- 2: ten strong is ok; two strong and ten loose is not enough -----

    def test_2a_ten_strong_is_ok(self):
        d = self._run_dir("ten_strong")
        items = [_yt(i, "basestrong") for i in range(10)]
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=make_chat(), k=10)
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 10)
        self.assertEqual(data["why"], "10 strong references from 10 accounts")

    def test_2b_two_strong_and_ten_loose_is_not_enough_and_keeps_loose_list(self):
        d = self._run_dir("two_strong_ten_loose")
        items = [_yt(i, "basestrong") for i in range(2)] + [_yt(10 + i, "looseonly") for i in range(10)]
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=make_chat(), k=10)
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "not_enough_evidence")
        self.assertEqual(data["references"], [])
        self.assertEqual(len(data["loosely_related"]), 10)
        self.assertEqual(
            data["why"],
            "only 2 strong references, 2 accounts: not enough evidence; 10 loosely related listed apart",
        )

    # ----- 3: channel median 199 against 600 -----

    def test_3_channel_median_199_caps_and_600_can_be_high(self):
        d = self._run_dir("median_199_600")
        items = [
            _yt(0, "basestrong", median=199),
            _yt(1, "basestrong", median=600),
            _yt(2, "basestrong", median=1000),
            _yt(3, "basestrong", median=1000),
        ]
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=make_chat(), k=10)
        self.assertEqual(rc, 0)
        by_id = {r["id"]: r for r in data["references"]}
        self.assertIn("yt:0", by_id)
        self.assertIn("yt:1", by_id)
        self.assertNotEqual(by_id["yt:0"]["confidence"]["level"], "high")
        self.assertEqual(by_id["yt:0"]["confidence"]["limited_by"], ["channel median 199 is below 500 views"])
        self.assertEqual(by_id["yt:1"]["confidence"]["level"], "high")
        self.assertEqual(by_id["yt:1"]["confidence"]["limited_by"], [])
        self.assertEqual(self._check(d, data), [])

    # ----- 4: light 4 lowered to 3, light 3 raised to 4 -----

    def test_4_light_4_lowered_to_3_goes_loose_and_light_3_raised_to_4_is_a_reference(self):
        d = self._run_dir("lower_raise")
        items = [_yt(i, "basestrong") for i in range(3)] + [_yt(3, "lowerme"), _yt(4, "raiseme")]
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=make_chat(), k=10)
        self.assertEqual(rc, 0)
        refs = {r["id"]: r for r in data["references"]}
        loose = {r["id"]: r for r in data["loosely_related"]}
        self.assertEqual(sorted(refs), ["yt:0", "yt:1", "yt:2", "yt:4"])
        self.assertEqual(refs["yt:4"]["reason"]["relevance"], 4)
        self.assertEqual(sorted(loose), ["yt:3"])
        self.assertEqual(loose["yt:3"]["reason"]["relevance"], 3)
        self.assertNotIn("yt:3", refs)
        self.assertNotIn("yt:4", loose)
        self.assertEqual(data["status"], "partial")

    # ----- 5: precise round before the wide one -----

    def _precise_items(self, n_first_strong=2):
        return [_yt(10, "precisevid"), _yt(11, "precisevid"), _yt(12, "precisevid")]

    def test_5a_precise_round_reaching_k_means_no_wide_round(self):
        d = self._run_dir("precise_reaches_k")
        stages = []
        calls = []
        first = [_yt(0, "basestrong"), _yt(1, "basestrong")]
        chat = make_chat(profile_reply=json.dumps({"youtube_queries": PHRASES}), log=stages)
        yt = make_yt(first, precise=self._precise_items(), wide_original=[], log=calls)
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        self.assertIn("profile", stages)
        self.assertEqual([c[0] for c in calls], [False, True])
        self.assertEqual(calls[1][1]["youtube_queries"], PHRASES)
        self.assertFalse(calls[1][1].get("youtube_hashtags"))
        precise = _precise_decisions(data)
        self.assertEqual(len(precise), 1)
        self.assertEqual(precise[0], {
            "action": "search",
            "platform": "youtube",
            "tag": "; ".join(PHRASES),
            "why": "free, precise: strong pool 2 < 12",
        })
        self.assertEqual(_wide_decisions(data), [])
        self.assertEqual(len(data["references"]), 4)
        self.assertEqual(data["status"], "ok")

    def test_5b_precise_below_k_runs_wide_once_with_original_words_after_it(self):
        d = self._run_dir("precise_below_k")
        calls = []
        first = [_yt(0, "basestrong"), _yt(1, "basestrong")]
        chat = make_chat(profile_reply=json.dumps({"youtube_queries": PHRASES}))
        yt = make_yt(first, precise=[_yt(10, "precisevid")], wide_original=[_yt(11, "basestrong")], log=calls)
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in calls], [False, True, True])
        self.assertEqual(calls[1][1]["youtube_queries"], PHRASES)
        original = calls[2][1]
        self.assertIsInstance(original, dict)
        self.assertNotEqual(original.get("youtube_queries"), PHRASES)
        self.assertIn("dad workout", original.get("youtube_queries") or [])
        precise = _precise_decisions(data)
        wide = _wide_decisions(data)
        self.assertEqual(len(precise), 1)
        self.assertEqual(len(wide), 1)
        self.assertEqual(precise[0]["why"], "free, precise: strong pool 2 < 12")
        self.assertEqual(wide[0]["why"], "free, wider: strong pool 3 < 4")
        self.assertLess(data["decisions"].index(precise[0]), data["decisions"].index(wide[0]))
        self.assertEqual(len(data["references"]), 4)

    def test_5c_junk_profile_reply_means_no_precise_round_and_the_run_goes_on(self):
        d = self._run_dir("junk_profile")
        calls = []
        first = [_yt(0, "basestrong"), _yt(1, "basestrong")]
        chat = make_chat(profile_reply="Sorry, I cannot make search phrases right now.")
        yt = make_yt(first, precise=[_yt(10, "precisevid")], wide_original=[], log=calls)
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        self.assertEqual(_precise_decisions(data), [])
        self.assertEqual([c[0] for c in calls], [False, True])
        self.assertIn("dad workout", calls[1][1].get("youtube_queries") or [])
        self.assertEqual(len(_wide_decisions(data)), 1)

    def test_5d_raising_profile_call_means_no_precise_round_and_is_counted_as_failed(self):
        d = self._run_dir("raising_profile")
        calls = []
        first = [_yt(0, "basestrong"), _yt(1, "basestrong")]
        chat = make_chat(profile_exc=RuntimeError("model down"))
        yt = make_yt(first, precise=[_yt(10, "precisevid")], wide_original=[], log=calls)
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        self.assertEqual(_precise_decisions(data), [])
        self.assertEqual([c[0] for c in calls], [False, True])
        self.assertTrue(data["why"].endswith("(1 model calls failed)"), msg=data["why"])

    def test_5e_first_round_with_3k_strong_runs_neither_precise_nor_wide(self):
        d = self._run_dir("full_pool")
        stages = []
        calls = []
        first = [_yt(i, "basestrong") for i in range(9)]
        chat = make_chat(profile_reply=json.dumps({"youtube_queries": PHRASES}), log=stages)
        yt = make_yt(first, precise=[_yt(20, "precisevid")], wide_original=[_yt(21, "basestrong")], log=calls)
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=3)
        self.assertEqual(rc, 0)
        self.assertEqual([c[0] for c in calls], [False])
        self.assertNotIn("profile", stages)
        self.assertEqual(_precise_decisions(data), [])
        self.assertEqual(_wide_decisions(data), [])
        self.assertEqual(len(data["references"]), 3)

    # ----- 6: nothing is filled up with loose videos -----

    def test_6_many_loose_videos_never_add_references_or_stop_the_precise_round(self):
        strong = [_yt(i, "basestrong") for i in range(3)]
        loose = [_yt(10 + i, "looseonly") for i in range(20)]
        profile = json.dumps({"youtube_queries": PHRASES})

        d_a = self._run_dir("loose_pool")
        calls_a = []
        yt_a = make_yt(strong + loose, precise=[], wide_original=[], log=calls_a)
        rc_a, data_a = self._run(d_a, yt_fn=yt_a, chat_fn=make_chat(profile_reply=profile), k=4)

        d_b = self._run_dir("strong_only_pool")
        yt_b = make_yt(strong, precise=[], wide_original=[])
        rc_b, data_b = self._run(d_b, yt_fn=yt_b, chat_fn=make_chat(profile_reply=profile), k=4)

        self.assertEqual((rc_a, rc_b), (0, 0))
        self.assertEqual(
            sorted(r["id"] for r in data_a["references"]),
            sorted(r["id"] for r in data_b["references"]),
        )
        self.assertEqual(len(data_a["references"]), 3)
        self.assertEqual(data_a["status"], "partial")
        self.assertLessEqual(len(data_a["loosely_related"]), 4)
        self.assertEqual(len(_precise_decisions(data_a)), 1)
        self.assertEqual(len(_wide_decisions(data_a)), 1)

    # ----- 7: niche.check finds each broken fact -----

    def _good(self, d):
        items = [_yt(i, "basestrong") for i in range(5)] + [_yt(10 + i, "looseonly") for i in range(2)]
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=make_chat(), k=4)
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["loosely_related"]), 2)
        return data

    def test_7_check_finds_each_single_break_and_the_unbroken_result_passes(self):
        d = self._run_dir("check_breaks")
        good = self._good(d)
        db = R._fresh_db(d, "store.sqlite")
        try:
            self.assertEqual(niche.check(db, copy.deepcopy(good)), [])

            def ref_rel3(r):
                r["references"][0]["reason"]["relevance"] = 3

            def loose_rel4(r):
                r["loosely_related"][0]["reason"]["relevance"] = 4

            def same_id_in_both(r):
                r["loosely_related"].append(copy.deepcopy(r["references"][0]))

            def wrong_level(r):
                r["references"][0]["confidence"]["level"] = "nonsense"

            def high_with_median_199(r):
                r["references"][0]["confidence"] = {"value": 0.8, "level": "high", "limited_by": []}
                r["references"][0]["numbers"]["baseline_median"] = 199

            def missing_list(r):
                del r["loosely_related"]

            def loose_number(r):
                r["loosely_related"][0]["numbers"]["views"] += 1

            def changed_baseline_median(r):
                nums = r["references"][0]["numbers"]
                nums["baseline_median"] = (nums.get("baseline_median") or 0) + 1

            breaks = [
                ("relevance 3 in references", ref_rel3),
                ("relevance 4 in loosely_related", loose_rel4),
                ("same id in both lists", same_id_in_both),
                ("wrong level", wrong_level),
                ("high with median 199", high_with_median_199),
                ("missing loosely_related", missing_list),
                ("changed number in a loose entry", loose_number),
                ("changed baseline_median", changed_baseline_median),
            ]
            for label, breaker in breaks:
                with self.subTest(break_=label):
                    bad = copy.deepcopy(good)
                    breaker(bad)
                    self.assertTrue(niche.check(db, bad), msg=f"check did not find: {label}")
        finally:
            db.close()

    # ----- 9: the second judge checks light 3, 4 and 5 too (ruling 45) -----

    RULE45_LIGHT = {
        "basestrong": (5, 1.0),
        "lowerfive": (5, 0.95),
        "confirmfive": (5, 0.95),
        "failfive": (5, 0.95),
        "fivepick": (5, 0.95),
        "fourpick": (4, 0.9),
        "threepick": (3, 0.9),
        "twopick": (2, 0.9),
        "massfive": (5, 0.95),
    }
    RULE45_STRONG = {
        "basestrong": (5, 1.0),
        "lowerfive": (3, 0.9),
        "confirmfive": (5, 0.9),
        "failfive": (5, 0.9),
        "fivepick": (5, 0.95),
        "fourpick": (4, 0.9),
        "threepick": (3, 0.9),
        "massfive": (5, 0.95),
    }

    def test_9a_light_5_lowered_to_3_by_second_judge_is_loose_only_and_counts_for_nothing(self):
        d = self._run_dir("lowered_to_loose")
        items = [_yt(i, "basestrong") for i in range(4)] + [_yt(4, "lowerfive")]
        chat = make_judge_chat(self.RULE45_LIGHT, self.RULE45_STRONG)
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(r["id"] for r in data["references"]), ["yt:0", "yt:1", "yt:2", "yt:3"])
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["why"], "4 strong references from 4 accounts; 1 loosely related listed apart")
        self.assertEqual([r["id"] for r in data["loosely_related"]], ["yt:4"])
        loose = data["loosely_related"][0]
        self.assertEqual(loose["reason"]["relevance"], 3)
        self.assertEqual(loose["reason"]["judged_by"], "strong")
        self.assertNotIn("yt:4", [r["id"] for r in data["references"]])
        self.assertEqual(self._check(d, data), [])

    def test_9b_light_5_confirmed_by_second_judge_stays_reference_with_its_sure(self):
        d = self._run_dir("confirmed_stays")
        items = [_yt(0, "confirmfive")] + [_yt(i, "basestrong") for i in range(1, 4)]
        chat = make_judge_chat(self.RULE45_LIGHT, self.RULE45_STRONG)
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        by_id = {r["id"]: r for r in data["references"]}
        self.assertEqual(sorted(by_id), ["yt:0", "yt:1", "yt:2", "yt:3"])
        self.assertEqual(by_id["yt:0"]["reason"]["relevance"], 5)
        self.assertEqual(by_id["yt:0"]["reason"]["judged_by"], "strong")
        baseline_n = by_id["yt:0"]["numbers"]["baseline_n"]
        self.assertEqual(baseline_n, 20, msg="channel_count of _yt is the baseline of 20 Shorts")
        # 0.5 * 20/24 + 0.2 * log10(50001)/6 + 0.3 * 0.9 * 5/5 = 0.41667 + 0.15663 + 0.27 = 0.84330 -> 0.843
        self.assertEqual(by_id["yt:0"]["confidence"]["value"], 0.843)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(self._check(d, data), [])

    def test_9c_when_the_second_call_raises_the_light_5_stays_with_judged_by_light(self):
        d = self._run_dir("second_call_raises")
        items = [_yt(0, "failfive")] + [_yt(i, "basestrong") for i in range(1, 4)]
        chat = make_judge_chat(self.RULE45_LIGHT, self.RULE45_STRONG, strong_fail_on="failfive")
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        by_id = {r["id"]: r for r in data["references"]}
        self.assertIn("yt:0", by_id)
        self.assertEqual(by_id["yt:0"]["reason"]["relevance"], 5)
        self.assertEqual(by_id["yt:0"]["reason"]["judged_by"], "light")
        self.assertTrue(data["why"].endswith("(1 model calls failed)"), msg=data["why"])
        self.assertEqual(self._check(d, data), [])

    def test_9d_second_judge_is_asked_about_light_3_4_5_and_not_light_2_at_most_2k(self):
        d = self._run_dir("asked_set")
        asked = []
        items = [_yt(0, "fivepick"), _yt(1, "fourpick"), _yt(2, "threepick"), _yt(3, "twopick")]
        chat = make_judge_chat(self.RULE45_LIGHT, self.RULE45_STRONG, asked=asked)
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        strong_asked = {m for stage, m in asked if stage == "judge_strong"}
        self.assertEqual(strong_asked, {"fivepick", "fourpick", "threepick"})
        self.assertNotIn("twopick", strong_asked)
        self.assertLessEqual(len([1 for stage, _ in asked if stage == "judge_strong"]), 2 * 4)

        d2 = self._run_dir("asked_cap")
        asked2 = []
        items2 = [_yt(i, "massfive") for i in range(10)]
        chat2 = make_judge_chat(self.RULE45_LIGHT, self.RULE45_STRONG, asked=asked2)
        rc2, data2 = self._run(d2, yt_items=items2, yt_wide_items=[], chat_fn=chat2, k=4)
        self.assertEqual(rc2, 0)
        strong_calls = [1 for stage, _ in asked2 if stage == "judge_strong"]
        self.assertGreater(len(strong_calls), 0, msg="the second judge must run for light 5 videos")
        self.assertLessEqual(len(strong_calls), 2 * 4, msg="at most 2k videos go to the second judge in all")
        self.assertEqual(self._check(d2, data2), [])

    def test_9e_second_judge_text_holds_the_frame_description_and_says_frames_win(self):
        d = self._run_dir("frames_win")
        prompts = []
        described = json.loads(R._default_describe_reply(1))
        described["what_happens"] = "a sled is pushed across gym turf with no kitchen in sight"
        items = [_yt(0, "confirmfive")] + [_yt(i, "basestrong") for i in range(1, 4)]
        chat = make_judge_chat(
            self.RULE45_LIGHT, self.RULE45_STRONG,
            describe_reply=json.dumps(described), prompts=prompts,
        )
        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        strong_texts = [text for stage, marker, text in prompts if stage == "judge_strong"]
        self.assertTrue(strong_texts, msg="the second judge must be called")
        joined = "\n".join(strong_texts).lower()
        self.assertIn("sled is pushed across gym turf", joined)
        self.assertIn("contradict", joined)
        self.assertIn("caption", joined)
        self.assertEqual(self._check(d, data), [])

    # ----- 10: the stored k and the status checks (ruling 46) -----

    def test_10a_result_holds_k_and_the_unbroken_result_passes_with_or_without_k(self):
        d = self._run_dir("k_in_result")
        good = self._good(d)
        self.assertEqual(good["k"], 4)
        self.assertEqual(len(good["references"]), 4)
        self.assertEqual(self._check(d, good), [])
        no_k = copy.deepcopy(good)
        del no_k["k"]
        self.assertEqual(self._check(d, no_k), [])

    def test_10b_each_spoil_of_ruling_46_is_found_by_check(self):
        d = self._run_dir("k_spoils")
        good = self._good(d)
        db = R._fresh_db(d, "store.sqlite")

        def k_two(r):
            r["k"] = 2

        def k_three_and_a_half(r):
            r["k"] = 3.5

        def more_refs_than_k(r):
            r["k"] = 3

        def ok_with_fewer_than_k(r):
            r["k"] = 6

        def other_status_with_exactly_k(r):
            r["status"] = "partial"

        spoils = [
            ("k is 2", k_two),
            ("k is 3.5", k_three_and_a_half),
            ("more references than k", more_refs_than_k),
            ("status ok with fewer than k references", ok_with_fewer_than_k),
            ("status partial with exactly k references", other_status_with_exactly_k),
        ]
        try:
            self.assertEqual(niche.check(db, copy.deepcopy(good)), [])
            for label, breaker in spoils:
                with self.subTest(spoil=label):
                    bad = copy.deepcopy(good)
                    breaker(bad)
                    self.assertTrue(niche.check(db, bad), msg=f"check did not find: {label}")
        finally:
            db.close()

    # ----- 11: a run with an unreadable reply and a raising call recomputes to the same why (ruling 46) -----

    def test_11_unreadable_reply_and_raising_call_recompute_gives_the_same_why(self):
        d = self._run_dir("unreadable_and_raise")
        items = [_yt(i, "basestrong") for i in range(4)]
        desc_counter = [0]

        def chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
            if stage == "describe":
                desc_counter[0] += 1
                return R._default_describe_reply(desc_counter[0])
            if stage == "profile":
                return json.dumps({"youtube_queries": []})
            if stage == "judge":
                return "this reply is not a list at all"
            if stage == "judge_strong":
                raise RuntimeError("second judge down")
            return "{}"

        rc, data = self._run(d, yt_items=items, yt_wide_items=[], chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        self.assertIn("model calls failed)", data["why"], msg=data["why"])
        run_id = self._run_id(d)
        rc2, again, err = self._recompute(d, extra_argv=[str(run_id)], out_name="unreadable_recompute.json")
        self.assertEqual(rc2, 0, msg=err)
        self.assertEqual(again["why"], data["why"])
        self.assertEqual(again["status"], data["status"])

    # ----- 8: --recompute -----

    def _recompute(self, d, extra_argv=(), out_name="recomputed.json", drop_model_key=False):
        out = os.path.join(d, out_name)
        argv = ["--recompute"] + list(extra_argv) + ["--out", out]
        db_path, _, _ = self._paths(d)
        out_io = io.StringIO()
        err_io = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {"OCR_DB": db_path}))
            if drop_model_key:
                os.environ.pop("LLM_API_KEY", None)
            stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
            stack.enter_context(mock.patch.object(video_collectors, "youtube", side_effect=_forbidden("youtube")))
            stack.enter_context(mock.patch.object(video_collectors, "tiktok", side_effect=_forbidden("tiktok")))
            stack.enter_context(mock.patch.object(links, "check_many", side_effect=_forbidden("links.check_many")))
            stack.enter_context(mock.patch.object(llm, "chat", side_effect=_forbidden("llm.chat")))
            stack.enter_context(mock.patch.object(describe, "frames_for", side_effect=_forbidden("frames_for")))
            stack.enter_context(mock.patch.object(providers, "get_provider", side_effect=_forbidden("get_provider")))
            if hasattr(niche, "get_provider"):
                stack.enter_context(mock.patch.object(niche, "get_provider", side_effect=_forbidden("get_provider")))
            stack.enter_context(contextlib.redirect_stdout(out_io))
            stack.enter_context(contextlib.redirect_stderr(err_io))
            try:
                rc = niche.cli(argv)
            except SystemExit as ex:
                rc = ex.code if isinstance(ex.code, int) else (1 if ex.code else 0)
        data = None
        if os.path.exists(out):
            with open(out, encoding="utf8") as f:
                data = json.load(f)
        return rc, data, err_io.getvalue()

    def _run_id(self, d):
        db_path, _, _ = self._paths(d)
        con = sqlite3.connect(db_path)
        try:
            return con.execute("SELECT MAX(id) FROM runs").fetchone()[0]
        finally:
            con.close()

    def _count_runs(self, d):
        db_path, _, _ = self._paths(d)
        con = sqlite3.connect(db_path)
        try:
            return con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
        finally:
            con.close()

    def test_8a_recompute_makes_no_calls_and_keeps_the_lists(self):
        d = self._run_dir("recompute")
        good = self._good(d)
        run_id = self._run_id(d)
        runs_before = self._count_runs(d)
        rc, data, err = self._recompute(d, extra_argv=[str(run_id)])
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(data["references"], good["references"])
        self.assertEqual(data["loosely_related"], good["loosely_related"])
        self.assertEqual(data["status"], good["status"])
        self.assertEqual(data["spend"]["llm_calls"], 0)
        self.assertEqual(
            data["spend"]["paid_search_micros_this_run"],
            good["spend"]["paid_search_micros_this_run"],
        )
        self.assertEqual(data["decisions"], [{
            "action": "recompute",
            "platform": "",
            "tag": "",
            "why": f"from stored run {run_id}: no search, no model call",
        }])
        self.assertEqual(self._count_runs(d), runs_before)

    def test_8b_recompute_twice_gives_the_same_apart_from_generated_at(self):
        d = self._run_dir("recompute_twice")
        self._good(d)
        run_id = self._run_id(d)
        rc1, first, err1 = self._recompute(d, extra_argv=[str(run_id)], out_name="a.json")
        rc2, second, err2 = self._recompute(d, extra_argv=[str(run_id)], out_name="b.json")
        self.assertEqual((rc1, rc2), (0, 0), msg=err1 + err2)
        self.assertIn("generated_at", first)
        first.pop("generated_at")
        second.pop("generated_at")
        self.assertEqual(first, second)

    def test_8c_recompute_works_without_any_model_key(self):
        d = self._run_dir("recompute_nokey")
        good = self._good(d)
        run_id = self._run_id(d)
        rc, data, err = self._recompute(d, extra_argv=[str(run_id)], drop_model_key=True)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(data["references"], good["references"])
        self.assertEqual(data["spend"]["llm_calls"], 0)

    def test_8d_unknown_run_id_exits_2_with_one_stderr_line(self):
        d = self._run_dir("recompute_unknown")
        self._good(d)
        rc, data, err = self._recompute(d, extra_argv=["999999"], out_name="unknown.json")
        self.assertEqual(rc, 2)
        lines = [line for line in err.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, msg=err)
        self.assertIsNone(data)

    def test_8e_without_judgement_rows_recompute_uses_evals_with_sure_zero(self):
        d = self._run_dir("recompute_evals")
        self._good(d)
        run_id = self._run_id(d)
        db_path, _, _ = self._paths(d)
        con = sqlite3.connect(db_path)
        try:
            judged = con.execute("SELECT COUNT(*) FROM judgements WHERE run_id=?", (run_id,)).fetchone()[0]
            self.assertGreater(judged, 0, msg="a niche run must write its judgements")
            con.execute("DELETE FROM judgements")
            con.commit()
            cur = con.execute("SELECT * FROM evals WHERE run_id=?", (run_id,))
            cols = [c[0] for c in cur.description]
            rows = cur.fetchall()
        finally:
            con.close()

        id_col = next(c for c in ("target_id", "item_id", "video_id", "item", "video", "id") if c in cols)
        rel_col = "relevance"
        eval_rel = {row[cols.index(id_col)]: row[cols.index(rel_col)] for row in rows}

        rc, data, err = self._recompute(d, extra_argv=[str(run_id)], out_name="evals.json")
        self.assertEqual(rc, 0, msg=err)
        entries = list(data["references"]) + list(data["loosely_related"])
        self.assertGreater(len(entries), 0)
        for e in entries:
            self.assertEqual(e["reason"]["relevance"], eval_rel[e["id"]])
            nums = e["numbers"]
            n = nums["baseline_n"] if nums.get("outlier") is not None else 0
            base = n / (n + 4) if n > 0 else 0.0
            reach = min(1.0, math.log10(1 + nums["views"]) / 6)
            expected_sure_zero = round(0.5 * base + 0.2 * reach, 3)
            self.assertAlmostEqual(e["confidence"]["value"], expected_sure_zero, delta=0.0011)


class RecommendCapExamples(unittest.TestCase):
    """Direct decide.recommend examples (ruling 37 caps). The docs define no behaviour for k=0, a negative k, or a
    max_per_author / max_per_format of 0, so those are not tested here."""

    def test_max_per_author_one_keeps_one_reference_per_author(self):
        videos = [
            R._vid(f"s{i}", author="solo", outlier=8.0, baseline_n=12, views=50_000) for i in range(3)
        ] + [
            R._vid("other1", author="someone_else", outlier=8.0, baseline_n=12, views=50_000),
            R._vid("other2", author="third_one", outlier=8.0, baseline_n=12, views=50_000),
        ]
        js = {v["id"]: R._j(relevance=4, sure=0.9) for v in videos}
        links_ok = {v["id"]: True for v in videos}
        res = decide.recommend(videos, js, links_ok, k=10, max_per_author=1)
        ids = [r["id"] for r in res["references"]]
        self.assertEqual(len(ids), 3, msg=res["why"])
        self.assertIn("other1", ids)
        self.assertIn("other2", ids)
        self.assertEqual(sum(1 for i in ids if i.startswith("s")), 1)
        for i in (x for x in ("s0", "s1", "s2") if x not in ids):
            self.assertIn(i, res["rejected"])


if __name__ == "__main__":
    unittest.main()
