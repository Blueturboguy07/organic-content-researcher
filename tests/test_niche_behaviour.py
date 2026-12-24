"""Behaviour tests for docs/DECISION_LAYER.md rulings 37 to 46 and invariants N6, N7, O5, O6 (docs/INVARIANTS.md).

Written from the rules only. The fakes and helpers come from tests/test_rulings.py and tests/test_niche_strong.py
and are reused, not copied. Expected values are worked out by hand in the comments.
"""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import contextlib
import copy
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

try:
    from tests import test_rulings as R
    from tests import test_niche_strong as S
except ImportError:
    import test_rulings as R
    import test_niche_strong as S

from researcher import db as D, describe, links, llm, niche, providers  # noqa: E402
from researcher.collectors import video as video_collectors  # noqa: E402

# Markers in a title -> (relevance, sure). The stronger judge answers the same table, so no judgement changes
# between the light and the strong call. "unjudgedmk" is in no table: the model gives no answer for it.
TABLE = {
    "fivemk": (5, 0.9),
    "fourmk": (4, 0.9),
    "threemk": (3, 0.9),
    "twomk": (2, 0.9),
    "onemk": (1, 0.9),
    "zeromk": (0, 0.9),
}

DESCRIBE_QUOTE = json.dumps({
    "hook_quote": "Busy dad routine",
    "hook_source": "caption",
    "hook_type": "statement",
    "structure": ["hook", "demo", "cta"],
    "format_label": "demo",
    "format_visual": "home",
    "what_happens": "creator demonstrates a routine",
    "onscreen_text": [],
    "cta": "",
})


def _title(marker, n):
    return f"Busy dad routine {marker} title-{n:02d}"


def _v(marker, n, **kw):
    """A YouTube Short with a title that names its marker. Defaults: outlier 5 (50,000 / 10,000), baseline 8."""
    return R._yt_item(f"{marker}{n:02d}", _title(marker, n), **kw)


def _chat(profile=None, describe_reply=None):
    """Judge fake from test_niche_strong (TABLE for both judges). The "profile" stage gets `profile` (a JSON text,
    default: no phrases). Every profile prompt is recorded in CHAT_LOG."""
    base = S.make_judge_chat(TABLE, TABLE, describe_reply=describe_reply)
    log = []

    def chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
        if stage == "profile":
            log.append(R._content_text(content) + "\n" + str(system or ""))
            return profile if profile is not None else json.dumps({"youtube_queries": []})
        return base(stage, content, max_tokens=max_tokens, system=system, retries=retries)

    chat.profile_prompts = log
    return chat


def _strong_and_loose():
    """Five Shorts judged 5 and two judged 3, all gated, all from different channels."""
    return [_v("fivemk", i) for i in range(1, 6)] + [_v("threemk", i) for i in range(1, 3)]


def _whys(data, prefix):
    return [d["why"] for d in data["decisions"] if str(d.get("why", "")).startswith(prefix)]


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="niche_behaviour_")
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

    def _run_items(self, d, items, k=4, chat=None, links_ok_fn=None, first_only=False):
        """A full niche run whose free YouTube round returns `items`. The precise and wide rounds return nothing."""
        yt = S.make_yt(items, precise=[], wide_original=[])
        return self._run(
            d, yt_fn=yt, chat_fn=chat or _chat(), k=k, links_ok_fn=links_ok_fn,
            yt_wide_items=[],
        )

    def _check(self, d, data):
        return S.NicheStrongRunTests._check(self, d, data)

    def _con(self, d):
        return sqlite3.connect(self._paths(d)[0])

    def _run_id(self, d):
        con = self._con(d)
        try:
            return con.execute("SELECT MAX(id) FROM runs").fetchone()[0]
        finally:
            con.close()

    def _recompute(self, d, extra_argv=(), out_name="recomputed.json"):
        """`niche --recompute` with every source, model, link and provider call forbidden. Returns rc, the result,
        stdout and stderr."""
        out = os.path.join(d, out_name)
        argv = ["--recompute"] + list(extra_argv) + ["--out", out]
        db_path, _, _ = self._paths(d)
        out_io = io.StringIO()
        err_io = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {"OCR_DB": db_path}))
            stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
            for target, attr, label in (
                (video_collectors, "youtube", "youtube"),
                (video_collectors, "tiktok", "tiktok"),
                (links, "check_many", "links.check_many"),
                (llm, "chat", "llm.chat"),
                (describe, "frames_for", "frames_for"),
                (providers, "get_provider", "get_provider"),
            ):
                stack.enter_context(mock.patch.object(target, attr, side_effect=S._forbidden(label)))
            if hasattr(niche, "get_provider"):
                stack.enter_context(mock.patch.object(niche, "get_provider", side_effect=S._forbidden("get_provider")))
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
        return rc, data, out_io.getvalue(), err_io.getvalue()


class NicheBehaviourPoolTests(_Base):
    """Rule 42 and 43: the strong pool counts light relevance 4 and 5 only (N7)."""

    def test_1a_four_light_fours_make_a_pool_of_exactly_k_and_no_wide_round(self):
        d = self._run_dir("pool_fours")
        calls = []
        items = [_v("fourmk", i) for i in range(1, 5)]
        yt = S.make_yt(items, precise=[], wide_original=[], log=calls)
        chat = _chat(profile=json.dumps({"youtube_queries": S.PHRASES}))
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        # Pool 4 < 3k = 12, so a precise round. Pool 4 is not < k = 4, so no wide round.
        self.assertEqual([c[0] for c in calls], [False, True])
        self.assertEqual(S._precise_decisions(data)[0]["why"], "free, precise: strong pool 4 < 12")
        self.assertEqual(S._wide_decisions(data), [])
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)

    def test_1b_relevance_three_is_not_counted_in_the_pool(self):
        d = self._run_dir("pool_threes_not_counted")
        calls = []
        items = [_v("fourmk", i) for i in range(1, 4)] + [_v("threemk", i) for i in range(1, 3)]
        yt = S.make_yt(items, precise=[], wide_original=[], log=calls)
        chat = _chat(profile=json.dumps({"youtube_queries": S.PHRASES}))
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        # Three fours and two threes: the pool is 3, not 5. Precise round, then a wide round since 3 < 4.
        self.assertEqual([c[0] for c in calls], [False, True, True])
        self.assertEqual(S._precise_decisions(data)[0]["why"], "free, precise: strong pool 3 < 12")
        self.assertEqual(S._wide_decisions(data)[0]["why"], "free, wider: strong pool 3 < 4")
        refs = sorted(r["id"] for r in data["references"])
        self.assertEqual(refs, [f"yt:fourmk{i:02d}" for i in range(1, 4)])
        self.assertEqual(data["status"], "partial")

    def test_1c_a_video_whose_light_call_failed_is_counted_in_the_pool(self):
        d = self._run_dir("pool_failed_counted")
        calls = []
        failed = _v("unjudgedmk", 1)
        items = [_v("fourmk", i) for i in range(1, 4)] + [failed] + [_v("threemk", i) for i in range(1, 3)]
        yt = S.make_yt(items, precise=[], wide_original=[], log=calls)
        chat = _chat(profile=json.dumps({"youtube_queries": S.PHRASES}))
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        # Three fours and one video with no light judgement make 4, which is not < 4: no wide round.
        self.assertEqual([c[0] for c in calls], [False, True])
        self.assertEqual(S._precise_decisions(data)[0]["why"], "free, precise: strong pool 4 < 12")
        self.assertEqual(S._wide_decisions(data), [])
        self.assertNotIn(failed["id"], [r["id"] for r in data["references"]])


class NicheBehaviourPromptTests(_Base):
    """Rule 42: the phrase prompt of stage "profile" shows strong titles as good, 2 and 3 as too broad."""

    def _profile_prompt(self, chat):
        self.assertEqual(len(chat.profile_prompts), 1, msg="the phrase prompt must be asked exactly once")
        return chat.profile_prompts[0]

    def test_2a_three_strong_and_two_broad_titles_are_shown_and_zero_and_one_are_not(self):
        d = self._run_dir("prompt_small")
        strong = [_v("fivemk", 1), _v("fivemk", 2), _v("fourmk", 1)]
        broad = [_v("threemk", 1), _v("twomk", 1)]
        off = [_v("onemk", 1), _v("zeromk", 1)]
        chat = _chat()
        rc, _ = self._run_items(d, strong + broad + off, chat=chat)
        self.assertEqual(rc, 0)
        prompt = self._profile_prompt(chat)
        for v in strong:
            self.assertIn(v["title"], prompt)
        for v in broad:
            self.assertIn(v["title"], prompt)
        for v in off:
            self.assertNotIn(v["title"], prompt)

    def test_2b_at_most_eight_strong_and_at_most_eight_broad_titles(self):
        d = self._run_dir("prompt_cap")
        strong = [_v("fivemk", i) for i in range(1, 6)] + [_v("fourmk", i) for i in range(1, 6)]
        broad = [_v("threemk", i) for i in range(1, 6)] + [_v("twomk", i) for i in range(1, 6)]
        chat = _chat()
        rc, _ = self._run_items(d, strong + broad, chat=chat)
        self.assertEqual(rc, 0)
        prompt = self._profile_prompt(chat)
        shown_strong = sum(1 for v in strong if v["title"] in prompt)
        shown_broad = sum(1 for v in broad if v["title"] in prompt)
        self.assertGreater(shown_strong, 0)
        self.assertLessEqual(shown_strong, 8)
        self.assertGreater(shown_broad, 0)
        self.assertLessEqual(shown_broad, 8)

    def test_2c_with_no_strong_video_it_still_asks_and_shows_no_strong_title(self):
        d = self._run_dir("prompt_no_strong")
        broad = [_v("threemk", 1), _v("twomk", 1)]
        off = [_v("zeromk", 1), _v("onemk", 1)]
        chat = _chat()
        rc, _ = self._run_items(d, broad + off, chat=chat)
        self.assertEqual(rc, 0)
        prompt = self._profile_prompt(chat)
        for v in broad:
            self.assertIn(v["title"], prompt)
        for v in off:
            self.assertNotIn(v["title"], prompt)
        self.assertNotIn("fivemk", prompt)
        self.assertNotIn("fourmk", prompt)

    def test_2d_one_usable_phrase_leads_to_a_precise_round_with_that_phrase(self):
        d = self._run_dir("prompt_one_phrase")
        phrase = "busy dad stretch routine"
        calls = []
        items = [_v("fivemk", 1), _v("fivemk", 2), _v("fourmk", 1)]
        yt = S.make_yt(items, precise=[], wide_original=[], log=calls, phrases=[phrase])
        chat = _chat(profile=json.dumps({"youtube_queries": [phrase]}))
        rc, data = self._run(d, yt_fn=yt, chat_fn=chat, k=4)
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 3, msg=f"calls: {[c[0] for c in calls]}")
        self.assertTrue(calls[1][0])
        self.assertEqual(calls[1][1]["youtube_queries"], [phrase])
        precise = S._precise_decisions(data)
        self.assertEqual(len(precise), 1)
        self.assertEqual(precise[0]["tag"], phrase)
        self.assertEqual(precise[0]["why"], "free, precise: strong pool 3 < 12")


class NicheBehaviourPhraseLengthTests(unittest.TestCase):
    """Rule 42: clean_queries keeps 2 to 8 words of at most 80 characters."""

    def test_3_a_phrase_of_80_characters_is_kept_and_81_is_dropped(self):
        # 8 words: a first word of 10 letters, then 7 words of 9 letters, joined by 7 spaces.
        p80 = "a" * 10 + " " + " ".join(["b" * 9] * 7)
        p81 = "a" * 11 + " " + " ".join(["b" * 9] * 7)
        self.assertEqual(len(p80), 80)
        self.assertEqual(len(p81), 81)
        self.assertEqual(niche.clean_queries([p80]), [p80])
        self.assertEqual(niche.clean_queries([p81]), [])
        self.assertEqual(niche.clean_queries([p81, "busy dad stretch routine"]), ["busy dad stretch routine"])


class NicheBehaviourLinkTests(_Base):
    """Rule 4 of the task: links are checked for gated videos of final relevance 3 or more, for no others (N6 area)."""

    def test_4_links_checked_for_relevance_three_and_up_only(self):
        d = self._run_dir("links_which")
        checked = []

        def record(url):
            checked.append(url)
            return True

        five = [_v("fivemk", 1), _v("fivemk", 2)]
        three = [_v("threemk", 1)]
        two = [_v("twomk", 1)]
        zero = [_v("zeromk", 1)]
        unjudged = _v("unjudgedmk", 1)
        items = five + three + two + zero + [unjudged]
        rc, data = self._run_items(d, items, links_ok_fn=record)
        self.assertEqual(rc, 0)
        expected = {v["url"] for v in five + three}
        self.assertEqual(set(checked), expected)
        for v in two + zero + [unjudged]:
            self.assertNotIn(v["url"], checked)


class NicheBehaviourResultShapeTests(_Base):
    """Rules 37 and 40: the ranks, and the hook quote of the result."""

    def test_5_ranks_are_one_to_n_in_order_and_the_hook_quote_is_kept(self):
        d = self._run_dir("ranks_hook")
        rc, data = self._run_items(d, _strong_and_loose(), chat=_chat(describe_reply=DESCRIBE_QUOTE))
        self.assertEqual(rc, 0)
        refs = data["references"]
        loose = data["loosely_related"]
        self.assertEqual(len(refs), 4)
        self.assertEqual(len(loose), 2)
        self.assertEqual([r["rank"] for r in refs], list(range(1, len(refs) + 1)))
        self.assertEqual([r["rank"] for r in loose], list(range(1, len(loose) + 1)))
        for r in refs + loose:
            self.assertEqual(r["hook"]["quote"], "Busy dad routine")
        self.assertEqual(self._check(d, data), [])


class NicheBehaviourCheckTests(_Base):
    """Rules 40 and 46 and invariant O5: niche.check finds each broken fact (O1, O5)."""

    def _good(self, d):
        rc, data = self._run_items(d, _strong_and_loose(), k=4)
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(self._check(d, data), [])
        return data

    def test_6_check_finds_each_of_the_listed_link_time_and_relevance_faults(self):
        d = self._run_dir("check_link_relevance")
        good = self._good(d)

        def link_none(r):
            r["references"][0]["link_checked_at"] = None

        def link_differs(r):
            r["references"][0]["link_checked_at"] += 1

        def relevance_true(r):
            r["references"][0]["reason"]["relevance"] = True

        def relevance_four_point_five(r):
            r["references"][0]["reason"]["relevance"] = 4.5

        def relevance_text(r):
            r["references"][0]["reason"]["relevance"] = "4"

        def id_empty(r):
            r["references"][0]["id"] = ""

        def id_not_text(r):
            r["references"][0]["id"] = 123

        def k_true(r):
            r["k"] = True

        def k_text(r):
            r["k"] = "10"

        def k_two(r):
            r["k"] = 2

        def k_zero(r):
            r["k"] = 0

        breaks = [
            ("link_checked_at None", link_none),
            ("link_checked_at differs from the store", link_differs),
            ("relevance True", relevance_true),
            ("relevance 4.5", relevance_four_point_five),
            ("relevance \"4\"", relevance_text),
            ("id empty", id_empty),
            ("id not a string", id_not_text),
            ("k True", k_true),
            ("k \"10\"", k_text),
            ("k 2", k_two),
            ("k 0", k_zero),
        ]
        db = R._fresh_db(d, "store.sqlite")
        try:
            self.assertEqual(niche.check(db, copy.deepcopy(good)), [])
            for label, breaker in breaks:
                with self.subTest(break_=label):
                    bad = copy.deepcopy(good)
                    breaker(bad)
                    self.assertTrue(niche.check(db, bad), msg=f"check did not find: {label}")
        finally:
            db.close()

    def test_6b_check_finds_a_link_check_with_no_time_in_the_store(self):
        d = self._run_dir("check_store_no_time")
        good = self._good(d)
        url = good["references"][0]["url"]
        con = self._con(d)
        try:
            con.execute("UPDATE link_checks SET checked_at=NULL WHERE url=?", (url,))
            con.commit()
        finally:
            con.close()
        self.assertTrue(self._check(d, copy.deepcopy(good)), msg="check did not find a link check with no time")


class NicheBehaviourRecomputeTests(_Base):
    """Rule 44 and invariant O6: --recompute reads the store only."""

    def _base(self, d, k=4):
        items = _strong_and_loose()
        rc, data = self._run_items(d, items, k=k)
        self.assertEqual(rc, 0)
        return data, self._run_id(d), items

    def test_7a_recompute_accepts_k_three_and_gives_three_references(self):
        d = self._run_dir("recompute_k3")
        _, run_id, _ = self._base(d, k=4)
        rc, data, out, err = self._recompute(d, extra_argv=[str(run_id), "--k", "3"], out_name="k3.json")
        self.assertEqual(rc, 0, msg=err)
        # Five strong videos from five channels, k = 3: the top three, status ok.
        self.assertEqual(len(data["references"]), 3)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["k"], 3)

    def test_7b_stored_k_of_three_is_used_when_k_is_missing(self):
        d = self._run_dir("recompute_stored_k")
        _, run_id, _ = self._base(d, k=3)
        rc, data, out, err = self._recompute(d, extra_argv=[str(run_id)], out_name="stored_k.json")
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(data["k"], 3)
        self.assertEqual(len(data["references"]), 3)
        self.assertEqual(data["status"], "ok")

    def test_7c_a_run_without_stored_k_recomputes_with_ten(self):
        d = self._run_dir("recompute_no_stored_k")
        _, run_id, _ = self._base(d, k=3)
        # The stored k is the key "k" of the JSON column runs.stats (written by the niche run as k = 3).
        db_path, _, _ = self._paths(d)
        con = sqlite3.connect(db_path)
        try:
            original = json.loads(con.execute("SELECT stats FROM runs WHERE id=?", (run_id,)).fetchone()[0])
        finally:
            con.close()
        self.assertEqual(original.get("k"), 3)

        def set_stats(stats):
            con = sqlite3.connect(db_path)
            try:
                con.execute("UPDATE runs SET stats=? WHERE id=?", (json.dumps(stats), run_id))
                con.commit()
            finally:
                con.close()

        # Without the key, and with a value that is not a whole number of at least 3: all recompute with 10.
        variants = [
            ("key absent", None, False),
            ("string 5", "5", True),
            ("true", True, True),
            ("two", 2, True),
        ]
        for label, value, present in variants:
            with self.subTest(stored=label):
                stats = dict(original)
                if present:
                    stats["k"] = value
                else:
                    stats.pop("k", None)
                set_stats(stats)
                rc, data, out, err = self._recompute(
                    d, extra_argv=[str(run_id)], out_name=f"no_k_{label.replace(' ', '_')}.json"
                )
                self.assertEqual(rc, 0, msg=err)
                self.assertEqual(data["k"], 10)
                # Five strong videos, k = 10: five references, status partial (3 <= 5 < 10).
                self.assertEqual(len(data["references"]), 5)
                self.assertEqual(data["status"], "partial")

    def test_7d_link_check_before_the_run_is_not_used_and_one_at_its_start_is(self):
        d = self._run_dir("recompute_link_time")
        _, run_id, items = self._base(d, k=4)
        con = self._con(d)
        try:
            started = con.execute("SELECT started_at FROM runs WHERE id=?", (run_id,)).fetchone()[0]
            con.execute("UPDATE link_checks SET checked_at=? WHERE url=?", (started - 1, items[0]["url"]))
            con.execute("UPDATE link_checks SET checked_at=? WHERE url=?", (started, items[4]["url"]))
            con.commit()
        finally:
            con.close()
        rc, data, out, err = self._recompute(d, extra_argv=[str(run_id)], out_name="link_time.json")
        self.assertEqual(rc, 0, msg=err)
        ids = [r["id"] for r in data["references"]]
        # fivemk01 (checked before the run) is out. fivemk05 (checked at the run start) is in: four eligible.
        self.assertNotIn(items[0]["id"], ids)
        self.assertIn(items[4]["id"], ids)
        self.assertEqual(len(ids), 4)
        self.assertEqual(data["status"], "ok")

    def test_7e_a_failed_link_check_is_not_recommended(self):
        d = self._run_dir("recompute_link_failed")
        _, run_id, items = self._base(d, k=4)
        con = self._con(d)
        try:
            con.execute("UPDATE link_checks SET ok=0, status=404 WHERE url=?", (items[2]["url"],))
            con.commit()
        finally:
            con.close()
        rc, data, out, err = self._recompute(d, extra_argv=[str(run_id)], out_name="link_failed.json")
        self.assertEqual(rc, 0, msg=err)
        ids = [r["id"] for r in data["references"]]
        self.assertNotIn(items[2]["id"], ids)
        self.assertEqual(len(ids), 4)
        self.assertEqual(data["status"], "ok")

    def test_7f_niche_llm_calls_and_the_one_decision(self):
        d = self._run_dir("recompute_fields")
        base, run_id, _ = self._base(d, k=4)
        rc, data, out, err = self._recompute(d, extra_argv=[str(run_id)], out_name="fields.json")
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(data["niche"], base["niche"])
        self.assertEqual(data["spend"]["llm_calls"], 0)
        self.assertEqual(data["decisions"], [{
            "action": "recompute",
            "platform": "",
            "tag": "",
            "why": f"from stored run {run_id}: no search, no model call",
        }])


class NicheBehaviourTableTests(_Base):
    """The printed table: the loose line and thousands separators in the views."""

    LOOSE_LINE = "Loosely related (not counted):"

    def test_8_loose_line_only_when_loose_videos_and_views_have_separators(self):
        d_loose = self._run_dir("table_loose")
        _, run_loose = self._base_table(d_loose, _strong_and_loose())
        rc1, _, out1, err1 = self._recompute(d_loose, extra_argv=[str(run_loose)], out_name="t1.json")
        self.assertEqual(rc1, 0, msg=err1)
        self.assertIn(self.LOOSE_LINE, out1)
        self.assertIn("50,000", out1)
        self.assertNotIn("50000", out1)

        d_none = self._run_dir("table_no_loose")
        _, run_none = self._base_table(d_none, [_v("fivemk", i) for i in range(1, 6)])
        rc2, _, out2, err2 = self._recompute(d_none, extra_argv=[str(run_none)], out_name="t2.json")
        self.assertEqual(rc2, 0, msg=err2)
        self.assertNotIn(self.LOOSE_LINE, out2)
        self.assertIn("50,000", out2)

    def _base_table(self, d, items):
        rc, data = self._run_items(d, items, k=4)
        self.assertEqual(rc, 0)
        return data, self._run_id(d)


class NicheBehaviourFallbackTests(_Base):
    """Rule 44: a run with only evals rows (no judgement rows) recomputes with sure 0.0."""

    def test_9_judge_fallback_keeps_the_confidence_that_follows_from_sure_zero(self):
        d = self._run_dir("fallback_sure_zero")
        # Channel of 20 videos (baseline_n 20), median 10,000, views 1,000,000: outlier 100, gate passes.
        items = [_v("fivemk", i, views=1_000_000, channel_count=20) for i in range(1, 5)]
        rc, data = self._run_items(d, items, k=4)
        self.assertEqual(rc, 0)
        self.assertEqual(len(data["references"]), 4)
        for r in data["references"]:
            self.assertEqual(r["numbers"]["baseline_n"], 20)
        run_id = self._run_id(d)
        con = self._con(d)
        try:
            con.execute("DELETE FROM judgements WHERE run_id=?", (run_id,))
            con.commit()
        finally:
            con.close()
        rc2, again, out, err = self._recompute(d, extra_argv=[str(run_id)], out_name="fallback.json")
        self.assertEqual(rc2, 0, msg=err)
        self.assertEqual(len(again["references"]), 4)
        # sure = 0.0, so fit = 0. base = 20 / 24 = 0.8333..., reach = min(1, log10(1000001) / 6) = 1.
        # confidence = 0.5 * 0.8333 + 0.2 * 1 + 0 = 0.61666..., rounded 0.617, medium (not capped: median 10,000).
        for r in again["references"]:
            self.assertEqual(r["confidence"]["value"], 0.617)
            self.assertEqual(r["confidence"]["level"], "medium")
            self.assertEqual(r["reason"]["relevance"], 5)


if __name__ == "__main__":
    unittest.main()
