"""Learning loop tests, written from docs/INVARIANTS.md (LP1 to LP9) and docs/MCP.md only."""
from __future__ import annotations

from tests import _safe_env

import contextlib
import inspect
import io
import json
import os
import random
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from unittest import mock

from hypothesis import given
from hypothesis import strategies as st

from researcher import db as D, discover, llm, loop as L, mcp_server as M, verticals as V
from tests import _page as P
from tests.test_mcp_server import FIT_WORDS, FOOTAGE, fit_blueprint, fmt, ids_of, prop, quick_connect, vids, world

NOW, DAY = P.NOW, P.DAY
TOPICS = ("ai_tools", "beauty", "business", "creator", "education", "family", "fitness", "food", "home", "money",
          "travel", "wellness")
TITLES = {"beauty": "skincare routine", "fitness": "gym workout", "food": "dinner recipe", "money": "budget money tips"}


QUICK = mock.patch.object(D, "connect", quick_connect)


def setUpModule():
    QUICK.start()


def tearDownModule():
    QUICK.stop()


@contextlib.contextmanager
def store():
    with tempfile.TemporaryDirectory() as td:
        with mock.patch.object(D, "DB_PATH", os.path.join(td, "s.sqlite")):
            db = D.connect()
            try:
                yield db, td
            finally:
                db.close()


def dump(db):
    names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return {n: sorted(repr(tuple(r)) for r in db.execute(f"SELECT * FROM {n}")) for n in names}


def answer(db, topic, returned, asked=3, at=NOW, ids=(), tool="what_to_film"):
    out = L.log_answer(db, tool=tool, topic=topic, platform=None, days=14, asked=asked, returned=returned,
                       ids=list(ids), now_ts=at)
    db.commit()
    return out


def request_rows(db):
    return [dict(r) for r in db.execute("SELECT * FROM requests ORDER BY id")]


def ok(db, **kw):
    return {"stored": 1, "failures": []}


def built(db, out_dir):
    return {}


def improve(db, td, now, collect=ok, rebuild=built, max_queries=40):
    out = L.improve(db, max_queries=max_queries, out_dir=td, now_ts=now, collect=collect, rebuild=rebuild)
    db.commit()
    return out


# ------------------------------------------------------------------------------------------------ LP1

KEY_PREFIX = re.compile(r"(?<![a-z0-9])(sk-|ghp_|gho_|xox[a-z]-|akia)")


def expected_words(text):
    """The one plain form of LP1, or None when the words are refused. Only for text without dots, colons or slashes."""
    s = " ".join(text.split()).lower()
    words = s.split(" ")
    if not (2 <= len(s) <= 80 and 1 <= len(words) <= 10):
        return None
    if "@" in s or "," in s or re.search(r"\d{6}", s) or sum(c.isdigit() for c in s) > 8 or KEY_PREFIX.search(s):
        return None
    for run in re.findall(r"[a-z0-9_\-]+", s):
        if len(run) >= 30 or (len(run) >= 18 and re.search("[a-z]", run) and re.search("[0-9]", run)):
            return None
    return s


TOKEN = st.one_of(
    st.text("abcXYZ", min_size=1, max_size=7), st.text("abc019_-", min_size=1, max_size=34),
    st.text("0123456789", min_size=1, max_size=9), st.sampled_from(
        ["ai", "demo", "a@b", "x,y", "risk-free", "desk-setup", "sk-abc", "ghp_abc", "кофе", "寿司", "Éclair"]))
SPACE = st.sampled_from([" ", "  ", "\t", "\n", " \u00a0"])


class TestPublicWords(unittest.TestCase):
    @prop(400)
    @given(tokens=st.lists(TOKEN, min_size=0, max_size=12), space=SPACE, pad=SPACE)
    def test_LP1_plain_form_or_refused(self, tokens, space, pad):
        text = pad + space.join(tokens) + pad
        want = expected_words(text)
        if want is not None and not re.search(r"[^\W\d_]{2}", want):
            return  # no two letters side by side: test_LP1_short_words_are_accepted covers these on its own
        if want is None:
            with self.assertRaises(ValueError, msg=repr(text)):
                L.clean_words(text)
        else:
            self.assertEqual(L.clean_words(text), want, repr(text))

    def test_LP1_every_listed_key_prefix_is_refused_and_not_stored(self):
        # short, no run of 18 and no digits, so that the prefix is the only reason to refuse
        keys = ["sk-abc", "ghp_abc", "gho_abc", "xoxa-abc", "xoxb-abc", "xoxp-abc", "xoxs-abc", "akiaabc"]
        with store() as (db, _):
            for key in keys:
                for text in (key, f"use {key} today", key.upper(), f"token ({key})"):
                    with self.subTest(text=text):
                        with self.assertRaises(ValueError):
                            L.clean_words(text)
                        with self.assertRaises(ValueError):
                            L.add_request(db, text, None, NOW)
                        self.assertEqual(request_rows(db), [])
            # the same letters where they are no prefix of a key
            for text in ("desk-setup", "risk-free ideas", "slovakia travel", "xoxo party", "sk8 tricks", "ghost gho story"):
                with self.subTest(accepted=text):
                    self.assertEqual(L.clean_words(text), text)

    def test_LP1_private_looking_words_are_refused_and_not_stored(self):
        bad = ["mail me@example.com", "@somehandle tips", "see https://example.com/x", "visit www.example.com",
               "example.com deals", "coffee, tea", "call 5551234567", "order 123456", "pin 1234 5678 901",
               "sk-proj-abcdef123", "ghp_abcdefgh", "AKIAABCDEFGHIJ", "a" * 30, "abc123def456ghi789",
               "x", "", "   ", "one two three four five six seven eight nine ten eleven", "ab " * 40,
               "call ١٢٣٤٥٦٧٨٩ now"]
        with store() as (db, _):
            for text in bad:
                with self.assertRaises(ValueError, msg=repr(text)):
                    L.add_request(db, text, None, NOW)
            self.assertEqual(request_rows(db), [])

    def test_LP1_short_words_are_accepted(self):
        for text in ("f1", "3d", "f1 2026", "a b c"):  # 1 to 10 words, 2 to 80 characters, nothing private
            try:
                self.assertEqual(L.clean_words(text), text)
            except ValueError as e:
                self.fail(f"{text!r} was refused: {e}")

    def test_LP1_foreign_letters_are_ordinary_words(self):
        self.assertEqual(L.clean_words("  Кофе   Рецепт "), "кофе рецепт")
        self.assertEqual(L.clean_words("寿司 レシピ"), "寿司 レシピ")
        self.assertEqual(L.clean_words("CRÈME Brûlée"), "crème brûlée")

    @prop(60)
    @given(asks=st.lists(st.tuples(st.integers(0, 4), st.booleans(), SPACE), min_size=1, max_size=20))
    def test_LP1_one_queued_request_for_one_form(self, asks):
        with store() as (db, _):
            want = {}
            for i, upper, space in asks:
                words = f"topic word{'abcde'[i]}"
                sent = space + (words.upper() if upper else words).replace(" ", space) + space
                L.add_request(db, sent, None, NOW)
                want[words] = want.get(words, 0) + 1
            db.commit()
            rows = request_rows(db)
            self.assertEqual(sorted((r["words"], r["wanted"], r["status"]) for r in rows),
                             sorted((w, n, "queued") for w, n in want.items()))

    def test_LP1_at_most_fifty_are_queued(self):
        with store() as (db, _):
            refused = 0
            for i in range(60):
                try:
                    L.add_request(db, "idea " + P.words(i), None, NOW + i)
                except ValueError:
                    refused += 1
            self.assertEqual((refused, len(request_rows(db))), (10, 50))
            L.add_request(db, "IDEA  " + P.words(3), None, NOW + 100)  # asking a waiting one again is still counted
            db.commit()
            self.assertEqual(request_rows(db)[3]["wanted"], 2)
            self.assertEqual(len(request_rows(db)), 50)


# ------------------------------------------------------------------------------------------------ LP2

RANKED = st.tuples(st.sampled_from(["proven", "unproven", None]), st.sampled_from([None, "missing", 0, 10, 20, 35.5, 80]),
                   st.sampled_from([-15, -10, -5, 0, 5, 10, 15]))


class TestOrder(unittest.TestCase):
    @prop(300)
    @given(specs=st.lists(RANKED, max_size=9))
    def test_LP2_proven_first_then_score_plus_points_stable(self, specs):
        formats, points = [], {}
        for i, (status, score, pts) in enumerate(specs):
            f = {"format_id": f"f{i}"}
            if status:
                f["evidence"] = {"status": status}
            if score != "missing":
                f["opportunity_score"] = score
            formats.append(f)
            points[f"f{i}"] = pts

        def key(i):
            status, score, pts = specs[i]
            value = (0 if score in (None, "missing") else score) + pts
            return (0 if status == "proven" else 1, -value, i)

        got = [f["format_id"] for f in L.rank(list(formats), points)]
        self.assertEqual(got, [f"f{i}" for i in sorted(range(len(specs)), key=key)])

    @prop(40)
    @given(votes=st.lists(st.tuples(st.integers(0, 2), st.sampled_from(["useful", "not_useful"])), max_size=14))
    def test_LP2_points_are_five_a_vote_and_at_most_fifteen(self, votes):
        with store() as (db, _):
            net = {}
            for n, (item, outcome) in enumerate(votes):
                a = answer(db, None, 3, ids=["i0", "i1", "i2"], at=NOW + n)
                L.add_feedback(db, a, f"i{item}", outcome, now_ts=NOW + n)
                net[f"i{item}"] = net.get(f"i{item}", 0) + (1 if outcome == "useful" else -1)
            got = L.vote_points(db)
            for item in ("i0", "i1", "i2"):
                self.assertEqual(got.get(item, 0), max(-15, min(15, 5 * net.get(item, 0))), item)

    def vote(self, w, tool, args, item, outcome, times):
        for _ in range(times):
            out = w.call(tool, **args)
            w.call("report_result", answer_id=out["answer_id"], item_id=item, outcome=outcome)

    def test_LP2_votes_move_a_format_inside_its_status_only(self):
        with world() as w:
            v = vids([1.0])
            w.files([fmt("p1", v, score=80.0), fmt("p2", v, score=70.0), fmt("u1", v, proven=False),
                     fmt("u2", v, proven=False)])
            args = {"limit": 10}
            order = lambda: [f["id"] for f in w.call("what_to_film", **args)["formats"]]
            self.assertEqual(order(), ["p1", "p2", "u1", "u2"])
            self.vote(w, "what_to_film", args, "u2", "useful", 3)
            self.assertEqual(order(), ["p1", "p2", "u2", "u1"])
            self.vote(w, "what_to_film", args, "p1", "not_useful", 3)  # 80 - 15 < 70
            self.assertEqual(order(), ["p2", "p1", "u2", "u1"])
            self.vote(w, "what_to_film", args, "p2", "not_useful", 3)  # 55 and 65: back
            self.assertEqual(order(), ["p1", "p2", "u2", "u1"])

    @prop(20)
    @given(votes=st.lists(st.tuples(st.integers(0, 3), st.sampled_from(["useful", "not_useful"])), min_size=1, max_size=10))
    def test_LP2_edits_are_in_order_of_score_plus_points_and_scores_do_not_change(self, votes):
        with world() as w:
            styles, refs = [], []
            for i, views in enumerate((60_000, 200_000, 900_000, 5_000_000)):
                mine = [P.video(f"e{i}v{j}", views=views, author=f"a{i}{j}", age=1.0 + j) for j in range(2 + i)]
                refs += mine
                styles.append(P.edit_style(f"e{i}", FOOTAGE, mine, median_views=views))
            w.files([], styles, refs)
            args = {"footage": FOOTAGE, "limit": 5}
            first = w.call("how_to_edit", **args)
            score = {e["id"]: e["score"] for e in first["edits"]}
            self.assertEqual(len(score), 4)
            net = {}
            for item, outcome in votes:
                a = w.call("how_to_edit", **args)
                w.call("report_result", answer_id=a["answer_id"], item_id=f"e{item}", outcome=outcome)
                net[f"e{item}"] = net.get(f"e{item}", 0) + (1 if outcome == "useful" else -1)
            edits = w.call("how_to_edit", **args)["edits"]
            self.assertEqual({e["id"]: e["score"] for e in edits}, score)
            values = [e["score"] + max(-15, min(15, 5 * net.get(e["id"], 0))) for e in edits]
            for a, b in zip(values, values[1:]):
                self.assertGreaterEqual(a, b - 0.051, list(zip([e["id"] for e in edits], values)))

    def test_LP2_a_vote_on_a_video_changes_no_order_and_says_so(self):
        with world() as w:
            w.files([])
            w.store([{"id": "tt:1", "title": "gym one", "views": 900_000},
                     {"id": "tt:2", "title": "gym two", "views": 600_000, "author": "b"}])
            first = w.call("find_videos")
            for item, outcome in (("tt:1", "not_useful"), ("tt:2", "useful")):
                out = w.call("report_result", answer_id=first["answer_id"], item_id=item, outcome=outcome)
                self.assertRegex(out["note"].lower(), r"not change|no order|order")
            self.assertEqual([v["id"] for v in w.call("find_videos")["videos"]], ["tt:1", "tt:2"])


# ------------------------------------------------------------------------------------------------ LP3

ITEMS = {"A": ["i1", "i2", "i3"], "B": ["i1", "i4"]}
REPORT = st.tuples(st.sampled_from(["A", "B", "unknown"]), st.sampled_from(["i1", "i2", "i3", "i4", "zz"]),
                   st.sampled_from(["useful", "not_useful", "posted"]))
JUNK = st.sampled_from(["", "?igsh=abc123", "?utm_source=share&utm_medium=x", "#t=3", "?si=Zz#frag"])


@st.composite
def posted_link(draw):
    """(the link as a person pastes it, the link that must be kept)."""
    host = draw(st.sampled_from(["tiktok.com", "instagram.com", "youtube.com"]))
    scheme = draw(st.sampled_from(["https://", "http://", "HTTPS://"]))
    www = draw(st.sampled_from(["", "www.", "WWW."]))
    if host == "youtube.com" and draw(st.booleans()):
        ident = draw(st.sampled_from(["AbC12", "xyz_9"]))
        extra = draw(st.sampled_from(["", "&t=12s", "&si=track#x", "&utm_source=a"]))
        before = draw(st.sampled_from(["", "si=1&"]))
        return f"{scheme}{www}{host}/watch?{before}v={ident}{extra}", f"https://{host}/watch?v={ident}"
    path = draw(st.sampled_from(["/@Maker/video/71", "/reel/AbCd", "/shorts/q_1"]))
    slash = draw(st.sampled_from(["", "/"]))
    return f"{scheme}{www}{host}{path}{slash}{draw(JUNK)}", f"https://{host}{path}"


class TestFeedback(unittest.TestCase):
    @prop(50)
    @given(reports=st.lists(REPORT, min_size=1, max_size=16))
    def test_LP3_one_vote_for_each_answer_and_item_the_newest(self, reports):
        with store() as (db, _):
            ids = {name: answer(db, None, len(items), ids=items) for name, items in ITEMS.items()}
            votes, posts = {}, 0
            for n, (name, item, outcome) in enumerate(reports):
                extra = {"posted_url": f"https://tiktok.com/v/{n}"} if outcome == "posted" else {}
                call = lambda: L.add_feedback(db, ids.get(name, "a_nothing"), item, outcome, now_ts=NOW + n, **extra)
                if name == "unknown" or item not in ITEMS[name]:
                    with self.assertRaises(ValueError, msg=(name, item, outcome)):
                        call()
                    continue
                call()
                if outcome == "posted":
                    posts += 1
                else:
                    votes[(ids[name], item)] = 1 if outcome == "useful" else -1
            db.commit()
            rows = db.execute("SELECT answer_id, item_id, vote FROM feedback").fetchall()
            self.assertEqual(len(rows), len(votes))
            net = {}
            for (_, item), v in votes.items():
                net[item] = net.get(item, 0) + v
            points = L.vote_points(db)
            for item in ("i1", "i2", "i3", "i4", "zz"):
                self.assertEqual(points.get(item, 0), max(-15, min(15, 5 * net.get(item, 0))), item)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM own_posts").fetchone()[0], posts)

    @prop(150)
    @given(link=posted_link())
    def test_LP3_the_kept_link_has_no_tracking_part(self, link):
        pasted, kept = link
        self.assertEqual(L.clean_link(pasted), kept, pasted)

    @prop(30)
    @given(reports=st.lists(st.tuples(posted_link(), st.sampled_from(["A", "B"]), st.booleans(), st.integers(0, 10**6)),
                            min_size=1, max_size=10))
    def test_LP3_one_row_for_one_video_and_the_newest_report_decides(self, reports):
        with store() as (db, _):
            ids = {name: answer(db, None, len(items), ids=items) for name, items in ITEMS.items()}
            want = {}
            for n, ((pasted, kept), name, give_views, views) in enumerate(reports):
                item = ITEMS[name][n % len(ITEMS[name])]
                L.add_feedback(db, ids[name], item, "posted", posted_url=pasted, views=views if give_views else None,
                               now_ts=NOW + n)
                old = want.get(kept, (None, None, None))[2]
                want[kept] = (item, ids[name], views if give_views else old)
            db.commit()
            got = {r["url"]: (r["item_id"], r["answer_id"], r["views"]) for r in db.execute("SELECT * FROM own_posts")}
            self.assertEqual(got, want)
            self.assertEqual(L.vote_points(db), {})

    def test_LP3_what_is_refused_through_the_server(self):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            a = w.call("what_to_film")["answer_id"]
            base = {"answer_id": a, "item_id": "f1"}
            bad = [{"outcome": "posted"}, {"outcome": "posted", "posted_url": ""},
                   {"outcome": "posted", "posted_url": "javascript:alert(1)"},
                   {"outcome": "posted", "posted_url": "ftp://tiktok.com/v/1"},
                   {"outcome": "posted", "posted_url": "https://me:secret@tiktok.com/v/1"},
                   {"outcome": "posted", "posted_url": "https://me@tiktok.com/v/1"},
                   {"outcome": "useful", "posted_url": "https://tiktok.com/v/1"}, {"outcome": "not_useful", "views": 5},
                   {"outcome": "useful", "item_id": "never_shown"}, {"outcome": "useful", "answer_id": "a_0000000000"}]
            for extra in bad:
                with self.assertRaises(M.ToolError, msg=extra):
                    w.call("report_result", **{**base, **extra})
            with w.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM own_posts").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM feedback").fetchone()[0], 0)

    def test_LP3_a_change_of_mind_and_a_post_in_one_session(self):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            a = w.call("what_to_film")["answer_id"]
            say = lambda **kw: w.call("report_result", answer_id=a, item_id="f1", **kw)
            self.assertEqual(say(outcome="useful")["points"], 5)
            self.assertEqual(say(outcome="useful")["points"], 5)
            self.assertEqual(say(outcome="not_useful")["points"], -5)
            self.assertEqual(say(outcome="posted", posted_url="https://www.tiktok.com/@me/video/9?is_from_webapp=1",
                                 views=10)["points"], -5)


# ------------------------------------------------------------------------------------------------ LP4

@contextlib.contextmanager
def no_model():
    """Every public function of the model client fails, and so does any connection or program start."""
    called = []

    def forbidden(name):
        def f(*a, **k):
            called.append(name)
            raise AssertionError("not allowed: " + name)
        return f

    with contextlib.ExitStack() as stack:
        for name, obj in list(vars(llm).items()):
            if not name.startswith("_") and inspect.isfunction(obj) and obj.__module__ == llm.__name__:
                stack.enter_context(mock.patch.object(llm, name, forbidden("llm." + name)))
        stack.enter_context(mock.patch.object(socket.socket, "connect", forbidden("connect")))
        stack.enter_context(mock.patch.object(subprocess, "Popen", forbidden("Popen")))
        yield called


class TestNoSpend(unittest.TestCase):
    @prop(25)
    @given(words=st.lists(st.integers(0, 20), max_size=5, unique=True), short=st.lists(st.sampled_from(TOPICS), max_size=6),
           n=st.integers(1, 40), fail=st.booleans())
    def test_LP4_every_collection_has_a_paid_limit_of_zero(self, words, short, n, fail):
        with store() as (db, td), no_model() as called:
            for i in words:
                L.add_request(db, "idea " + P.words(i), None, NOW)
            for t in short:
                answer(db, t, 0)
            paid = []

            def collect(db, **kw):
                paid.append(kw.get("max_usd", "missing"))
                if fail:
                    raise RuntimeError("source down")
                return {"stored": 0, "failures": []}

            improve(db, td, NOW + 10, collect=collect, max_queries=n)
            self.assertTrue(paid)
            self.assertEqual(set(paid), {0}, paid)
            self.assertEqual(called, [])

    def test_LP4_the_real_collector_is_called_with_no_money(self):
        seen = []

        def run(db, **kw):
            seen.append(kw)
            return {"stored": 1, "failures": []}

        with store() as (db, td), mock.patch.object(discover, "run", run), no_model() as called:
            L.add_request(db, "ai demo", None, NOW)
            L.improve(db, max_queries=4, out_dir=td, now_ts=NOW + 1, rebuild=built)
            self.assertTrue(seen)
            self.assertEqual([kw.get("max_usd") for kw in seen], [0] * len(seen))
            self.assertEqual(called, [])

    def test_LP4_a_round_with_the_real_rebuild_calls_no_model(self):
        with store() as (db, td), no_model() as called:
            for i in range(6):
                P.store_video(db, f"tt:{i}", f"maker{i}", 1 + i, 200_000, "gym workout plan")
            db.commit()
            L.improve(db, max_queries=2, out_dir=os.path.join(td, "out"), now_ts=NOW + 1, collect=ok)
            self.assertEqual([c for c in called if c.startswith("llm.")], [])


# ------------------------------------------------------------------------------------------------ LP5

def title_of(topic, i):
    return f"{TITLES[topic]} {P.words(i)}"


class TestPlan(unittest.TestCase):
    def test_the_titles_mean_what_the_tests_say(self):
        for topic in TITLES:
            self.assertEqual(V.classify(title_of(topic, 3)), topic)

    @prop(60)
    @given(requests=st.lists(st.integers(1, 4), max_size=6), short=st.dictionaries(st.sampled_from(TOPICS), st.integers(1, 3),
                                                                                  max_size=5),
           videos=st.dictionaries(st.sampled_from(sorted(TITLES)), st.tuples(st.integers(0, 3), st.integers(0, 3))),
           n=st.integers(1, 40))
    def test_LP5_bounded_and_in_order(self, requests, short, videos, n):
        with store() as (db, _):
            for i, wanted in enumerate(requests):
                for k in range(wanted):
                    L.add_request(db, "idea " + P.words(i), None, NOW - 1000 + i * 10 + (k and 500 + k))
            for topic, times in short.items():
                for k in range(times):
                    answer(db, topic, 1, at=NOW - 500 + k)
            for j, (topic, (fresh, old)) in enumerate(sorted(videos.items())):
                for k in range(fresh + old):
                    age = 1.0 + 0.1 * k if k < fresh else 5.0 + k
                    P.store_video(db, f"tt:{j}-{k}", f"m{j}x{k}", age, 100_000, title_of(topic, j * 10 + k))
            db.commit()
            plan = L.plan(db, n, NOW)
            queries = [q for t in plan for q in t["queries"]]
            self.assertLessEqual(len(queries), n)
            self.assertEqual(len(queries), len(set(queries)))

            asked = ["idea " + P.words(i) for i in sorted(range(len(requests)), key=lambda i: (-requests[i], i))]
            head = plan[:min(n, len(asked))]
            self.assertEqual([t["queries"] for t in head], [[w] for w in asked[:n]])
            topics = [t["topic"] for t in plan[len(head):]]
            order = sorted(TOPICS, key=lambda t: (-short.get(t, 0), videos.get(t, (0, 0))[0], t))
            self.assertEqual(topics, order[:len(topics)])
            for t in plan[len(head):]:
                self.assertIn(len(t["queries"]), (1, 2))
            if n > len(asked):
                self.assertTrue(topics)

    def test_LP5_max_queries_outside_1_to_40_is_refused(self):
        with store() as (db, td):
            before = dump(db)
            for n in (0, -1, 41, 1000):
                with self.assertRaises(ValueError):
                    L.plan(db, n, NOW)
                with self.assertRaises(ValueError):
                    L.improve(db, max_queries=n, out_dir=td, now_ts=NOW, collect=ok, rebuild=built)
                with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                    try:
                        code = L.cli(["--max-queries", str(n), "--dry-run", "--out-dir", td])
                    except SystemExit as e:
                        code = e.code
                self.assertEqual(code, 2, n)
            self.assertEqual(dump(db), before)


# ------------------------------------------------------------------------------------------------ LP6

ROUND = st.tuples(st.just("round"), st.sets(st.sampled_from(["food", "beauty", "money"])), st.booleans(), st.booleans())
ASK = st.tuples(st.just("answer"), st.sampled_from(["food", "beauty", "money", None]), st.integers(0, 4), st.integers(1, 4))
STEP = st.tuples(st.sampled_from([3600, DAY + 7, 5 * DAY + 11, 13 * DAY + 13]), st.one_of(ASK, ASK, ROUND))


class TestGaps(unittest.TestCase):
    @prop(50)
    @given(steps=st.lists(STEP, max_size=10), end=st.sampled_from([60, DAY + 3, 10 * DAY + 5, 15 * DAY + 9]))
    def test_LP6_short_answers_of_14_days_since_the_topic_was_last_collected(self, steps, end):
        with store() as (db, td):
            now, shorts, collected = NOW, [], {}
            for dt, event in steps:
                now += dt
                if event[0] == "answer":
                    _, topic, returned, asked = event
                    answer(db, topic, returned, asked, at=now)
                    if topic and returned < asked:
                        shorts.append((topic, now))
                    continue
                _, failing, all_fail, rebuild_fails = event
                by_query = {q: t["topic"] for t in L.plan(db, 40, now) for q in t["queries"]}

                def collect(db, queries=(), **kw):
                    if all_fail or by_query[queries[0]] in failing:
                        raise RuntimeError("down")
                    return {"stored": 1, "failures": []}

                def rebuild(db, out):
                    if rebuild_fails:
                        raise RuntimeError("disk")
                    return {}

                improve(db, td, now, collect=collect, rebuild=rebuild)
                if not all_fail and not rebuild_fails:
                    for t in TOPICS:
                        if t not in failing:
                            collected[t] = now
            now += end
            want = {}
            for topic, at in shorts:
                if now - at <= 14 * DAY and at > collected.get(topic, 0):
                    want[topic] = want.get(topic, 0) + 1
            self.assertEqual({k: v for k, v in L.gaps(db, now).items() if v}, want)

    @prop(20)
    @given(proven=st.integers(0, 3), unproven=st.integers(0, 3), limit=st.integers(1, 4),
           tool=st.sampled_from(["what_to_film", "ideas_for_business"]))
    def test_LP6_only_proven_formats_count_as_coming_back(self, proven, unproven, limit, tool):
        words = "a dinner recipe app"
        bp = {"hook_template": words, "visual_structure": words, "beats": [words], "payoff": words}
        with world() as w:
            v = vids([1.0])
            w.files([fmt(f"p{i}", v, topics=("food",), blueprint=bp) for i in range(proven)] +
                    [fmt(f"u{i}", v, topics=("food",), proven=False, blueprint=bp) for i in range(unproven)])
            args = {"topic": "food"} if tool == "what_to_film" else {"description": words}
            out = w.call(tool, limit=limit, **args)
            shown = sum(f["evidence"] == "proven" for f in out["formats"])
            with w.db() as db:
                got = L.gaps(db, w.now + 1).get("food", 0)
            self.assertEqual(got, 1 if shown < limit else 0, (proven, unproven, limit, shown))


# ------------------------------------------------------------------------------------------------ LP7

OUTCOME = st.sampled_from(["ok", "raise", "nothing_and_failure", "nothing", "partial"])


def fake_result(outcome):
    if outcome == "raise":
        raise RuntimeError("source down")
    return {"ok": {"stored": 3, "failures": []}, "nothing_and_failure": {"stored": 0, "failures": ["blocked"]},
            "nothing": {"stored": 0, "failures": []}, "partial": {"stored": 2, "failures": ["one of two"]}}[outcome]


class TestRequestLife(unittest.TestCase):
    @prop(50)
    @given(steps=st.lists(st.one_of(st.tuples(st.just("ask"), st.integers(0, 2)),
                                    st.tuples(st.just("round"), st.tuples(OUTCOME, OUTCOME, OUTCOME), st.booleans())),
                          min_size=1, max_size=10))
    def test_LP7_done_after_one_good_collection_failed_after_three_bad(self, steps):
        words = ["idea " + P.words(i) for i in range(3)]
        with store() as (db, td):
            model, now = [], NOW  # [words, status, tries]
            for step in [("ask", 0), *steps]:
                now += 100
                if step[0] == "ask":
                    L.add_request(db, words[step[1]], None, now)
                    db.commit()
                    if not any(r[0] == words[step[1]] and r[1] == "queued" for r in model):
                        model.append([words[step[1]], "queued", 0])
                    continue
                _, outcomes, rebuild_fails = step

                def collect(db, queries=(), **kw):
                    q = queries[0]
                    return fake_result(outcomes[words.index(q)]) if q in words else {"stored": 1, "failures": []}

                def rebuild(db, out):
                    if rebuild_fails:
                        raise RuntimeError("disk")
                    return {}

                improve(db, td, now, collect=collect, rebuild=rebuild)
                for r in model:
                    if r[1] != "queued":
                        continue
                    if outcomes[words.index(r[0])] in ("raise", "nothing_and_failure"):
                        r[2] += 1
                        r[1] = "failed" if r[2] >= 3 else "queued"
                    else:
                        r[1] = "done"
                rows = request_rows(db)
                self.assertEqual([(x["words"], x["status"]) for x in rows], [(r[0], r[1]) for r in model], step)
                for x, r in zip(rows, model):
                    if r[1] != "done":
                        self.assertEqual(x["tries"], r[2], x)


# ------------------------------------------------------------------------------------------------ LP8

SCRIPT = """
import os, sys, time
from researcher import discover, loop
mark, go = sys.argv[1], sys.argv[2]
def fake(db, **kw):
    open(mark, "a").close()
    while go != "-" and not os.path.exists(go):
        time.sleep(0.02)
    return {"stored": 1, "failures": []}
discover.run = fake
sys.exit(loop.cli(["--max-queries", "2", "--out-dir", sys.argv[3]]))
"""


class TestOneAtATime(unittest.TestCase):
    def start(self, td, name, go):
        env = _safe_env.subproc_env({"OCR_DB": os.path.join(td, "s.sqlite"), "PYTHONPATH": _safe_env.ROOT})
        return subprocess.Popen([sys.executable, "-c", SCRIPT, os.path.join(td, name), go, os.path.join(td, "out")],
                                env=env, cwd=td, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def wait_for(self, path, proc):
        end = time.time() + 30
        while not os.path.exists(path):
            if proc.poll() is not None or time.time() > end:
                self.fail("the first round never collected: " + str(proc.communicate()))
            time.sleep(0.02)

    def test_LP8_a_second_process_ends_with_code_3_and_changes_nothing(self):
        with store() as (db, td):
            L.add_request(db, "ai demo", None, int(time.time()))
            db.commit()
            go = os.path.join(td, "go")
            first = self.start(td, "first", go)
            try:
                self.wait_for(os.path.join(td, "first"), first)
                before = dump(db)
                second = self.start(td, "second", "-")
                out, err = second.communicate(timeout=30)
                self.assertEqual(second.returncode, 3, (out, err))
                self.assertFalse(os.path.exists(os.path.join(td, "second")), "the second round collected")
                self.assertEqual(dump(db), before)
            finally:
                open(go, "w").close()
                out, err = first.communicate(timeout=30)
            self.assertEqual(first.returncode, 0, (out, err))
            third = self.start(td, "third", "-")
            out, err = third.communicate(timeout=30)
            self.assertEqual(third.returncode, 0, (out, err))

    def test_LP8_a_killed_round_does_not_block_the_next_one(self):
        with store() as (db, td):
            first = self.start(td, "first", os.path.join(td, "never"))
            try:
                self.wait_for(os.path.join(td, "first"), first)
            finally:
                first.kill()
                first.communicate(timeout=30)
            second = self.start(td, "second", "-")
            out, err = second.communicate(timeout=30)
            self.assertEqual(second.returncode, 0, (out, err))

    @prop(20)
    @given(words=st.lists(st.integers(0, 9), max_size=4), short=st.lists(st.sampled_from(TOPICS), max_size=4),
           n=st.integers(1, 40))
    def test_LP8_dry_run_changes_no_row(self, words, short, n):
        def never(*a, **k):
            raise AssertionError("a dry run collected")

        with store() as (db, td), mock.patch.object(discover, "run", never):
            for i in words:
                L.add_request(db, "idea " + P.words(i), None, int(time.time()))
            for t in short:
                answer(db, t, 0, at=int(time.time()))
            db.commit()
            before = dump(db)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(L.cli(["--dry-run", "--max-queries", str(n), "--out-dir", td]), 0)
            self.assertEqual(dump(db), before)


# ------------------------------------------------------------------------------------------------ LP9

class TestPartialFailure(unittest.TestCase):
    @prop(50)
    @given(failing=st.sets(st.integers(0, 14)), everything=st.booleans(), mode=st.sampled_from(["raise", "nothing_and_failure"]),
           rebuild_fails=st.booleans(), n=st.integers(1, 30))
    def test_LP9_one_failure_stops_neither_the_others_nor_the_rebuild(self, failing, everything, mode, rebuild_fails, n):
        with store() as (db, td):
            L.add_request(db, "ai demo", None, NOW)
            L.add_request(db, "desk tour", None, NOW + 1)
            db.commit()
            targets = [t["queries"] for t in L.plan(db, n, NOW + 10)]
            bad = set(range(len(targets))) if everything else failing
            calls, rebuilds = [], []

            def collect(db, queries=(), **kw):
                calls.append(list(queries))
                return fake_result(mode if len(calls) - 1 in bad else "ok")

            def rebuild(db, out):
                rebuilds.append(out)
                if rebuild_fails:
                    raise OSError("disk full")
                return {}

            out = improve(db, td, NOW + 10, collect=collect, rebuild=rebuild, max_queries=n)
            self.assertEqual(calls, targets)
            self.assertEqual(len(rebuilds), 1)
            good = any(i not in bad for i in range(len(targets)))
            self.assertEqual(out["status"] == "done", good and not rebuild_fails, (out["status"], good, rebuild_fails))
            row = db.execute("SELECT status FROM improvements").fetchall()
            self.assertEqual([r["status"] == "done" for r in row], [good and not rebuild_fails])


# ------------------------------------------------------------------------------------------------ LP1: the limits

LONG_80 = "abcdefghi " * 7 + "abcdefghij"  # 80 characters, 8 words
AT_THE_LIMIT = [
    "ab",                      # 2 characters
    LONG_80,                   # 80 characters
    "a b c d e f g h i j",     # 10 words
    "top 12345 ideas",         # 5 digits in a row
    "1234 5678 tips",          # 8 digits in all
    "a" * 29,                  # 29 in a row
    "abcdefghijklm1234",       # 17 in a row with letters and digits
    "abcdefghijklmnopqr",      # 18 in a row, letters only
]
OVER_THE_LIMIT = [
    "a",                       # 1 character
    LONG_80 + "k",             # 81 characters
    "a b c d e f g h i j k",   # 11 words
    "top 123456 ideas",        # 6 digits in a row
    "1234 5678 9 tips",        # 9 digits in all
    "a" * 30,                  # 30 in a row
    "abcdefghij-klmnop_qrstuvwxyzab",  # 30 in a row, with - and _
    "abcdefghijklmn1234",      # 18 in a row with letters and digits
    "ideas, please",
    "me@home tips",
]
ADDRESSES = ["youtu.be/dQw4w9WgXcQ", "bit.ly/abc", "t.me/abcd", "see ftp://files.host", "example.co.uk deals", "myshop.app",
             "my shop.de", "tiktok.tv trends"]


class TestWordLimits(unittest.TestCase):
    def test_LP1_the_limits_themselves(self):
        self.assertEqual((len(LONG_80), len(LONG_80.split())), (80, 8))
        with store() as (db, _):
            for text in OVER_THE_LIMIT:
                with self.subTest(refused=text):
                    with self.assertRaises(ValueError):
                        L.clean_words(text)
                    with self.assertRaises(ValueError):
                        L.add_request(db, text, None, NOW)
                    self.assertEqual(request_rows(db), [])
            for text in AT_THE_LIMIT:
                with self.subTest(accepted=text):
                    self.assertEqual(L.clean_words(text), text)
                    spread = "  \t " + text.upper().replace(" ", "   ") + " " * 40  # longer than 80 as sent
                    self.assertEqual(L.clean_words(spread), text)
                    L.add_request(db, spread, None, NOW)
            db.commit()
            self.assertEqual([r["words"] for r in request_rows(db)], AT_THE_LIMIT)

    def test_LP1_the_server_keeps_the_plain_form_and_nothing_of_refused_words(self):
        with world() as w:
            for text in OVER_THE_LIMIT:
                with self.assertRaises(M.ToolError, msg=text):
                    w.call("request_research", search_words=text)
            with w.db() as db:
                self.assertEqual(request_rows(db), [])
            self.assertEqual(w.call("request_research", search_words="  Desk\tSETUP   ideas ")["search_words"],
                             "desk setup ideas")

    def test_LP1_web_addresses_and_links_are_refused_and_not_stored(self):
        with store() as (db, _):
            for text in ADDRESSES:
                with self.subTest(text=text):
                    with self.assertRaises(ValueError):
                        L.add_request(db, text, None, NOW)
                    self.assertNotIn(text.lower(), [r["words"] for r in request_rows(db)])

    def test_LP1_a_name_that_ends_in_js_is_a_subject_and_is_stored(self):
        names = ["node.js", "next.js tutorial", "Vue.JS  or React", "three.js demo ideas"]
        plain = ["node.js", "next.js tutorial", "vue.js or react", "three.js demo ideas"]
        with store() as (db, _):
            for text, form in zip(names, plain):
                with self.subTest(accepted=text):
                    self.assertEqual(L.clean_words(text), form)
                    L.add_request(db, text, None, NOW)
            db.commit()
            self.assertEqual([r["words"] for r in request_rows(db)], plain)
            # the ending that counts is the last one, and a link stays a link whatever file it names
            for text in ("node.js.example.com", "example.com/app.js", "https://nodejs.org/next.js"):
                with self.subTest(refused=text):
                    with self.assertRaises(ValueError):
                        L.add_request(db, text, None, NOW)
            self.assertEqual([r["words"] for r in request_rows(db)], plain)

    def test_LP1_words_of_a_closed_request_can_be_asked_again(self):
        def down(db, **kw):
            raise RuntimeError("down")

        with store() as (db, td):
            for i, (collect, end) in enumerate(((ok, "done"), (down, "failed"))):
                words, at = "idea " + P.words(i), NOW + 1000 * i
                L.add_request(db, words, None, at)
                for k in range(3):
                    improve(db, td, at + 10 + k, collect=collect)
                L.add_request(db, words.upper(), None, at + 100)
                db.commit()
                mine = [(r["status"], r["wanted"]) for r in request_rows(db) if r["words"] == words]
                self.assertEqual(mine, [(end, 1), ("queued", 1)], words)

    def test_LP1_a_collected_request_frees_its_place_in_the_queue(self):
        with store() as (db, td):
            for i in range(50):
                L.add_request(db, "idea " + P.words(i), None, NOW + i)
            with self.assertRaises(ValueError):
                L.add_request(db, "one more", None, NOW + 60)
            improve(db, td, NOW + 70, max_queries=1)
            L.add_request(db, "one more", None, NOW + 80)
            with self.assertRaises(ValueError):
                L.add_request(db, "and another", None, NOW + 90)


# ------------------------------------------------------------------------------------------------ LP2: the lists

def clamp(votes):
    return max(-15, min(15, 5 * votes))


def report(w, answer_id, item, outcome="useful", **kw):
    return w.call("report_result", answer_id=answer_id, item_id=item, outcome=outcome, **kw)


def same_edits(n=4):
    """`n` edit styles that the server has no reason to tell apart."""
    styles, refs = [], []
    for i in range(n):
        mine = [P.video(f"ig:e{i}v{j}", views=200_000, author=f"a{i}{j}", age=2.0) for j in range(3)]
        refs += mine
        styles.append(P.edit_style(f"e{i}", FOOTAGE, mine, median_views=200_000))
    return styles, refs


class TestOrderOfLists(unittest.TestCase):
    def test_LP2_votes_decide_which_edits_are_shown_and_in_what_order(self):
        rng, seen = random.Random(2_2026), Counter()
        for _ in range(8):
            with world() as w:
                styles, refs = same_edits()
                w.files([], styles, refs)
                first = w.call("how_to_edit", footage=FOOTAGE, limit=5)["edits"]
                score = {e["id"]: e["score"] for e in first}
                self.assertEqual((len(score), len(set(score.values()))), (4, 1), first)
                plain, net = [e["id"] for e in first], Counter()
                for _ in range(9):
                    shown = w.call("how_to_edit", footage=FOOTAGE, limit=5)
                    item, up = rng.choice(plain), rng.random() < 0.6
                    report(w, shown["answer_id"], item, "useful" if up else "not_useful")
                    net[item] += 1 if up else -1
                    value = {i: score[i] + clamp(net[i]) for i in plain}
                    best = sorted(value.values(), reverse=True)
                    for limit in (1, 2, 5):
                        edits = w.call("how_to_edit", footage=FOOTAGE, limit=limit)["edits"]
                        got = [e["id"] for e in edits]
                        self.assertEqual({e["id"]: e["score"] for e in edits}, {i: score[i] for i in got})
                        self.assertEqual([value[i] for i in got], best[:limit], (limit, dict(net), got))
                        seen["not the plain order"] += got != plain[:limit]
                        seen["plain first edit left out"] += plain[0] not in got
                    seen["points at the cap"] += max(map(abs, net.values())) > 3
        for case, least in (("not the plain order", 60), ("plain first edit left out", 10), ("points at the cap", 3)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_LP2_votes_reorder_the_formats_of_other_topics(self):
        with world() as w:
            v = vids([1.0])
            w.files([fmt("own", v, topics=("food",), score=90.0)] +
                    [fmt(f"g{i}", v, topics=("general",), score=s) for i, s in ((1, 80.0), (2, 75.0), (3, 70.0))])
            other = lambda: [f["id"] for f in w.call("what_to_film", topic="food", limit=10)["from_other_topics"]]
            self.assertEqual(other(), ["g1", "g2"])
            for _ in range(3):
                report(w, w.call("what_to_film", limit=10)["answer_id"], "g3")
            self.assertEqual(other(), ["g3", "g1"])  # 85, 80, 75
            for _ in range(3):
                report(w, w.call("what_to_film", limit=10)["answer_id"], "g1", "not_useful")
            self.assertEqual(other(), ["g3", "g2"])  # 85, 75, 65

    def test_LP2_votes_reorder_the_offers_to_a_business_and_the_shortest_list(self):
        with world() as w:
            v, bp = vids([1.0]), fit_blueprint()
            w.files([fmt("p1", v, score=80.0, blueprint=bp), fmt("p2", v, score=75.0, blueprint=bp),
                     fmt("u1", v, proven=False, blueprint=bp), fmt("u2", v, proven=False, blueprint=bp)])
            offers = lambda n=10: [f["id"] for f in w.call("ideas_for_business", description=FIT_WORDS, limit=n)["formats"]]
            film = lambda n=10: [f["id"] for f in w.call("what_to_film", limit=n)["formats"]]
            self.assertEqual((offers(), film(1)), (["p1", "p2", "u1", "u2"], ["p1"]))
            for item in ("p2", "u2", "p2", "u2", "u2", "u2"):
                report(w, w.call("what_to_film", limit=10)["answer_id"], item)
            self.assertEqual(offers(), ["p2", "p1", "u2", "u1"])
            self.assertEqual((offers(1), film(1)), (["p2"], ["p2"]))

    def test_LP2_a_vote_on_a_video_moves_no_format_and_no_video_in_any_sort(self):
        with world() as w:  # the ids start with the platform, as stored ids do
            a, b = vids([1.0], prefix="tt:a"), vids([1.0], prefix="ig:b")
            styles, refs = same_edits(2)
            w.files([fmt("p1", a, score=80.0), fmt("p2", b, score=79.0)], styles, refs)
            w.store([{"id": "tt:s1", "title": "gym one", "views": 900_000, "age": 2.0, "usual": 9.0},
                     {"id": "yt:s2", "title": "gym two", "views": 600_000, "age": 1.0, "usual": 2.0, "author": "b"}])
            sorts = {s: ids_of(w.call("find_videos", sort=s)["videos"]) for s in ("views", "newest", "breakout")}
            film = lambda: [f["id"] for f in w.call("what_to_film", limit=10)["formats"]]
            edits = lambda: [e["id"] for e in w.call("how_to_edit", footage=FOOTAGE, limit=5)["edits"]]
            before = (film(), edits())
            self.assertEqual(before[0], ["p1", "p2"])
            example = w.call("how_to_edit", footage=FOOTAGE, limit=5)["edits"][1]["examples"][0]["id"]
            notes = []
            for _ in range(3):
                notes.append(report(w, w.call("what_to_film", limit=10)["answer_id"], b[0]["id"])["note"])
                notes.append(report(w, w.call("how_to_edit", footage=FOOTAGE, limit=5)["answer_id"], example)["note"])
                notes.append(report(w, w.call("find_videos")["answer_id"], "yt:s2")["note"])
                notes.append(report(w, w.call("find_videos")["answer_id"], "tt:s1", "not_useful")["note"])
            self.assertEqual((film(), edits()), before)
            self.assertEqual({s: ids_of(w.call("find_videos", sort=s)["videos"]) for s in sorts}, sorts)
            of_format = report(w, w.call("what_to_film", limit=10)["answer_id"], "p1")["note"]
            for note in notes:
                self.assertRegex(note.lower(), r"\b(no|not)\b.*\b(order|change)|\b(order|change)\w*\b.*\b(no|not)\b")
                self.assertNotEqual(note, of_format)


# ------------------------------------------------------------------------------------------------ LP3: the edges

def own_rows(db):
    return [(r["url"], r["item_id"], r["answer_id"], r["views"]) for r in db.execute("SELECT * FROM own_posts ORDER BY url")]


class TestFeedbackEdges(unittest.TestCase):
    def test_LP3_a_later_report_without_views_keeps_them_and_zero_replaces_them(self):
        with world() as w:
            w.files([fmt("f1", vids([1.0])), fmt("f2", vids([1.0]))])
            a, b = (w.call("what_to_film")["answer_id"] for _ in range(2))
            kept = "https://tiktok.com/@me/video/9"

            def post(answer_id, item, link, **kw):
                report(w, answer_id, item, "posted", posted_url=link, **kw)
                with w.db() as db:
                    return own_rows(db)

            self.assertEqual(post(a, "f1", kept, views=10), [(kept, "f1", a, 10)])
            self.assertEqual(post(b, "f2", "http://WWW.tiktok.com/@me/video/9/?x=1"), [(kept, "f2", b, 10)])
            self.assertEqual(post(b, "f2", kept, views=None), [(kept, "f2", b, 10)])
            self.assertEqual(post(a, "f1", kept, views=0), [(kept, "f1", a, 0)])
            self.assertEqual(post(b, "f1", kept), [(kept, "f1", b, 0)])
            self.assertEqual(post(b, "f1", kept, views=11), [(kept, "f1", b, 11)])

    def test_LP3_views_that_are_not_a_whole_number_of_zero_or_more_are_refused(self):
        link = "https://tiktok.com/v/1"
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            a = w.call("what_to_film")["answer_id"]
            report(w, a, "f1", "posted", posted_url=link, views=7)
            bad = [-1, -(10 ** 9), -0.5, 1.5, "10", True, False, [10], {"n": 1}]
            for views in bad:
                with self.subTest(views=views, way="server"), self.assertRaises(M.ToolError):
                    report(w, a, "f1", "posted", posted_url=link, views=views)
            with w.db() as db:
                for views in bad + [float("nan"), float("inf")]:
                    with self.subTest(views=views, way="loop"), self.assertRaises(ValueError):
                        L.add_feedback(db, a, "f1", "posted", posted_url=link, views=views, now_ts=NOW + 100)
                self.assertEqual(own_rows(db), [(link, "f1", a, 7)])

    def test_LP3_a_link_and_views_belong_to_posted_only(self):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            a = w.call("what_to_film")["answer_id"]
            extras = [{"views": 5}, {"views": 0}, {"posted_url": "https://tiktok.com/v/1"},
                      {"posted_url": "https://tiktok.com/v/1", "views": 5}]
            for outcome in ("useful", "not_useful"):
                for extra in extras:
                    with self.subTest(outcome=outcome, **extra):
                        with self.assertRaises(M.ToolError):
                            report(w, a, "f1", outcome, **extra)
                        with w.db() as db, self.assertRaises(ValueError):
                            L.add_feedback(db, a, "f1", outcome, now_ts=NOW, **extra)
            with w.db() as db:
                self.assertEqual((L.vote_points(db), own_rows(db)), ({}, []))

    def test_LP3_only_v_of_a_watch_page_stays_and_a_login_is_refused(self):
        for pasted, kept in (("https://tiktok.com/@a/video/1?v=abc", "https://tiktok.com/@a/video/1"),
                             ("http://www.youtube.com/shorts/q1?v=2", "https://youtube.com/shorts/q1"),
                             ("https://youtube.com/watch?v=abc&list=PL1&index=2#t", "https://youtube.com/watch?v=abc")):
            self.assertEqual(L.clean_link(pasted), kept, pasted)
        for pasted in ("http://me@tiktok.com/v/1", "http://me:pw@tiktok.com/v/1", "https://:pw@tiktok.com/v/1",
                       "HTTPS://ME@youtube.com/watch?v=1"):
            with self.subTest(pasted=pasted), self.assertRaises(ValueError):
                L.clean_link(pasted)

    def test_LP3_every_id_that_an_answer_shows_is_accepted(self):
        with world() as w:
            def mine(tag):
                return vids([1.0, 2.0], prefix=f"tt:{tag}")

            styles, refs = same_edits(2)
            w.files([fmt("m1", mine("m1"), blueprint=fit_blueprint()),
                     fmt("m2", mine("m2"), proven=False, blueprint=fit_blueprint()),
                     fmt("g1", mine("g1"), topics=("general",)), fmt("g2", mine("g2"), topics=("general",))], styles, refs)
            w.store([{"id": f"s{i}", "title": "budget money tips", "author": f"a{i}", "hook": "watch"} for i in range(3)])
            seen, pairs = Counter(), set()
            for tool, args in (("what_to_film", {"topic": "money", "limit": 10}), ("what_to_film", {"limit": 10}),
                               ("how_to_edit", {"footage": FOOTAGE}), ("find_videos", {}), ("find_videos", {"query": "money"}),
                               ("ideas_for_business", {"description": FIT_WORDS})):
                out = w.call(tool, **args)
                shown = [("video", v["id"]) for v in out.get("videos") or []]
                for key in ("formats", "from_other_topics", "edits"):
                    for item in out.get(key) or []:
                        shown.append((key, item["id"]))
                        shown += [(key + " example", v["id"]) for v in item["examples"]]
                for kind, item in shown:
                    seen[kind] += 1
                    pairs.add((out["answer_id"], item))
                    for outcome in ("useful", "not_useful", "posted"):
                        extra = {"posted_url": f"https://tiktok.com/p/{len(pairs)}"} if outcome == "posted" else {}
                        try:
                            report(w, out["answer_id"], item, outcome, **extra)
                        except M.ToolError as e:
                            self.fail(f"{tool} showed {item} as {kind} and then refused it: {e}")
            for kind in ("formats", "formats example", "from_other_topics", "from_other_topics example", "edits",
                         "edits example", "video"):
                self.assertGreaterEqual(seen[kind], 2, (kind, seen))
            with w.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM feedback").fetchone()[0], len(pairs))


# ------------------------------------------------------------------------------------------------ LP4 and LP5

class Recorder:
    """A collection that stores nothing and keeps what it was asked."""

    def __init__(self):
        self.calls = []

    def __call__(self, db, **kw):
        self.calls.append(kw)
        return {"stored": 1, "failures": []}


def creators(db, rows, topic="food"):
    for i, (author, views) in enumerate(rows):
        P.store_video(db, f"tt:{topic}{i}", author, 1.0, views, title_of(topic, i))
    db.commit()


FOOD_CREATORS = [("ana", 100_000), ("bo", 900_000), ("cy", 500_000), ("dee", 700_000), ("eli", 60_000), ("fay", 300_000)]


class TestPlanOverRounds(unittest.TestCase):
    def test_LP4_a_round_that_reads_creator_accounts_pays_nothing_either(self):
        run = Recorder()
        with store() as (db, td), mock.patch.object(discover, "run", run), no_model() as called:
            creators(db, FOOD_CREATORS[:4])
            answer(db, "food", 0)
            L.improve(db, max_queries=6, out_dir=td, now_ts=NOW + 1, rebuild=built)
            self.assertTrue(any(kw.get("tiktok_accounts") for kw in run.calls), run.calls)
            self.assertEqual([kw.get("max_usd") for kw in run.calls], [0] * len(run.calls))
            self.assertEqual(called, [])

    def walk(self, topic, max_queries, rounds):
        """The phrases that `rounds` rounds in a row read for a topic that is short each time."""
        phrases = V.VERTICALS[topic]["queries"]
        with store() as (db, td):
            flat = []
            for r in range(rounds):
                at = NOW + r * 3600
                answer(db, topic, 0, at=at)
                run = Recorder()
                improve(db, td, at + 1, collect=run, max_queries=max_queries)
                mine = [q for kw in run.calls for q in kw["queries"] if q in phrases]
                self.assertEqual(len(mine), max_queries, run.calls)
                flat += mine
        return flat, phrases

    def assert_walks_the_list(self, flat, phrases):
        start = phrases.index(flat[0])
        self.assertEqual(flat, [phrases[(start + k) % len(phrases)] for k in range(len(flat))])
        self.assertGreater(len(flat), len(phrases), "the walk must pass the end of the list")

    def test_LP5_following_rounds_take_the_next_phrases_two_at_a_time(self):
        for topic in ("food", "beauty"):
            with self.subTest(topic=topic):
                self.assert_walks_the_list(*self.walk(topic, 2, 6))

    def test_LP5_following_rounds_take_the_next_phrases_one_at_a_time(self):
        self.assert_walks_the_list(*self.walk("beauty", 1, 7))

    def test_LP5_at_most_three_creators_of_a_topic_those_with_most_views_first(self):
        with store() as (db, td):
            creators(db, FOOD_CREATORS)
            creators(db, [("zed", 9_000_000)], "beauty")
            self.assertEqual(L.tiktok_creators(db, "food", NOW + 1), ["bo", "dee", "cy"])
            answer(db, "food", 0)
            run = Recorder()
            improve(db, td, NOW + 1, collect=run)
            food = set(V.VERTICALS["food"]["queries"])
            mine = [a for kw in run.calls if food & set(kw["queries"]) for a in kw["tiktok_accounts"]]
            self.assertEqual(sorted(set(mine)), ["bo", "cy", "dee"], run.calls)
            for kw in run.calls:
                self.assertLessEqual(len(kw["tiktok_accounts"]), 3, kw)
                if not food & set(kw["queries"]):
                    self.assertFalse(set(kw["tiktok_accounts"]) & {a for a, _ in FOOD_CREATORS}, kw)

    def test_LP5_requests_most_wanted_first_then_oldest(self):
        with store() as (db, _):
            L.add_request(db, "zulu idea", None, NOW - 100)  # the oldest, and last by name
            L.add_request(db, "alpha idea", None, NOW - 50)
            L.add_request(db, "mid idea", None, NOW - 10)
            L.add_request(db, "mid idea", None, NOW - 5)
            db.commit()
            for n in (1, 2, 3):
                self.assertEqual([t["queries"] for t in L.plan(db, n, NOW)],
                                 [["mid idea"], ["zulu idea"], ["alpha idea"]][:n])

    def test_LP5_short_answers_of_14_days_and_videos_of_3_days_order_the_topics(self):
        with store() as (db, _):
            answer(db, "wellness", 0, at=NOW - 100)
            for at in (NOW - 15 * DAY, NOW - 15 * DAY + 1):
                answer(db, "travel", 0, at=at)  # too old to count
            answer(db, "money", 3, at=NOW - 100)  # came back full
            for i, (topic, age) in enumerate((("food", 3.1), ("beauty", 2.9), ("fitness", 1.0), ("fitness", 1.0),
                                              ("money", 1.0))):
                P.store_video(db, f"tt:{i}", f"m{i}", age, 100_000, title_of(topic, i))
            db.commit()
            none = sorted(t for t in TOPICS if t not in ("wellness", "beauty", "fitness", "money"))
            self.assertEqual([t["topic"] for t in L.plan(db, 40, NOW)], ["wellness", *none, "beauty", "money", "fitness"])


# ------------------------------------------------------------------------------------------------ LP6: a model

GAP_TOPICS = ("food", "beauty", "money")
ENDS_WELL = ("ok", "nothing", "partial")


class TestGapModel(unittest.TestCase):
    def test_LP6_gap_counts_against_a_small_model_over_many_histories(self):
        rng, seen = random.Random(6_2026), Counter()
        for _ in range(80):
            self.history(rng, seen)
        for case, least in (("cleared by a later collection", 40), ("kept, the topic failed in a done round", 10),
                            ("kept, collected in a round that did not end done", 10),
                            ("kept, the topic was not in the plan of a done round", 15),
                            ("kept, only a request with the same words worked", 5),
                            ("kept, only a request that names the topic worked", 5),
                            ("answered in the second of the clearing round", 8),
                            ("counted after a clearing round", 30), ("older than 14 days", 20),
                            ("cleared by a collection that found nothing or part", 15),
                            ("looked one second before, at and after 14 days", 10)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def history(self, rng, seen):
        with store() as (db, td):
            now, shorts, cleared, unique = NOW, [], {}, 0

            def model(at):
                return Counter(a["topic"] for a in shorts  # exactly 14 days is outside, the same second is not newer
                               if at - a["at"] < 14 * DAY and a["at"] > cleared.get(a["topic"], 0))

            def check(at, why):
                got = {k: v for k, v in L.gaps(db, at).items() if v}
                self.assertEqual(got, dict(model(at)), (why, [(a["topic"], at - a["at"]) for a in shorts],
                                                        {t: at - c for t, c in cleared.items()}))

            for step in range(14):
                now += rng.choice([0, 0, 0, 1, 3600, DAY + 7, 5 * DAY + 11, 13 * DAY + 13])
                kind = rng.choice(["answer", "answer", "answer", "round", "round", "request", "request"])
                if kind == "answer":
                    topic = rng.choice([*GAP_TOPICS, None])
                    asked = rng.randint(1, 4)
                    returned = rng.randint(0, asked)
                    answer(db, topic, returned, asked, at=now, tool=rng.choice(["what_to_film", "find_videos"]))
                    if topic and returned < asked:
                        shorts.append({"topic": topic, "at": now})
                        seen["answered in the second of the clearing round"] += cleared.get(topic) == now
                        seen["counted after a clearing round"] += now > cleared.get(topic, now)
                elif kind == "request":
                    if rng.random() < 0.8:  # the same words as a phrase of a topic, mostly of a topic that waits
                        topic = rng.choice(sorted(model(now)) or GAP_TOPICS)
                        words = rng.choice(V.VERTICALS[topic]["queries"])
                    else:
                        words, unique = "idea " + P.words(unique), unique + 1
                    of = next((t for t in GAP_TOPICS if words in V.VERTICALS[t]["queries"]), rng.choice(GAP_TOPICS))
                    L.add_request(db, words, rng.choice([of, of, of, None]), now)  # a request can name a topic
                    db.commit()
                else:
                    self.round(rng, seen, db, td, now, shorts, cleared)
                check(now, (step, kind))
            live = [a for a in shorts if a["at"] > cleared.get(a["topic"], 0) and a["at"] + 14 * DAY - 1 >= now]
            if live:
                edge = rng.choice(live)["at"] + 14 * DAY
                check(edge - 1, "one second inside 14 days")
                check(edge, "exactly 14 days")
                check(edge + 1, "one second past 14 days")
                seen["looked one second before, at and after 14 days"] += 1
            seen["older than 14 days"] += sum(now - a["at"] > 14 * DAY for a in shorts)

    def round(self, rng, seen, db, td, now, shorts, cleared):
        n = rng.choice([1, 2, 2, 3, 8, 40, 40])
        targets = L.plan(db, n, now)
        how = {t: rng.choice(["ok", "raise", "nothing_and_failure", "nothing", "partial"]) for t in GAP_TOPICS}
        outcomes = [how.get(t["topic"], rng.choice(["ok", "ok", "raise"])) if t["kind"] == "topic"
                    else rng.choice(["ok", "ok", "ok", "raise", "nothing_and_failure"]) for t in targets]
        rebuild_fails = rng.random() < 0.2
        calls = []

        def collect(db, queries=(), **kw):
            calls.append(list(queries))
            return fake_result(outcomes[len(calls) - 1])

        def rebuild(db, out):
            if rebuild_fails:
                raise RuntimeError("disk")
            return {}

        improve(db, td, now, collect=collect, rebuild=rebuild, max_queries=n)
        self.assertEqual(calls, [t["queries"] for t in targets])
        done = not rebuild_fails and any(o in ENDS_WELL for o in outcomes)
        topic_outcome = {t["topic"]: o for t, o in zip(targets, outcomes) if t["kind"] == "topic"}
        named = {t["topic"] for t, o in zip(targets, outcomes) if t["kind"] == "request" and o in ENDS_WELL}
        asked_well = {q for t, o in zip(targets, outcomes) if t["kind"] == "request" and o in ENDS_WELL for q in t["queries"]}
        for topic in GAP_TOPICS:
            waiting = any(a["topic"] == topic and a["at"] > cleared.get(topic, 0) and now - a["at"] <= 14 * DAY
                          for a in shorts)
            if not waiting:
                continue
            outcome = topic_outcome.get(topic)
            if done and outcome in ENDS_WELL:
                seen["cleared by a later collection"] += 1
                seen["cleared by a collection that found nothing or part"] += outcome != "ok"
                continue
            seen["kept, the topic failed in a done round"] += done and outcome is not None
            seen["kept, the topic was not in the plan of a done round"] += done and outcome is None
            seen["kept, collected in a round that did not end done"] += not done and outcome in ENDS_WELL
            seen["kept, only a request with the same words worked"] += (
                done and outcome not in ENDS_WELL and bool(asked_well & set(V.VERTICALS[topic]["queries"])))
            seen["kept, only a request that names the topic worked"] += done and outcome not in ENDS_WELL and topic in named
        if done:
            for topic, outcome in topic_outcome.items():
                if outcome in ENDS_WELL:
                    cleared[topic] = now

    def test_LP6_formats_of_other_topics_are_not_counted_as_returned(self):
        for own, limit, short in ((0, 1, 1), (0, 2, 1), (1, 1, 0), (1, 2, 1), (1, 3, 1), (2, 2, 0), (2, 3, 1)):
            with self.subTest(own=own, limit=limit), world() as w:
                v = vids([1.0])
                w.files([fmt(f"f{i}", v, topics=("fitness",)) for i in range(own)] +
                        [fmt(f"g{i}", v, topics=("general",)) for i in range(2)])
                out = w.call("what_to_film", topic="fitness", limit=limit)
                others = len(out["from_other_topics"])
                self.assertEqual((len(out["formats"]), others), (min(own, limit), max(0, min(2, limit - own))))
                with w.db() as db:
                    self.assertEqual(L.gaps(db, w.now + 1).get("fitness", 0), short, (own, limit, others))

    def test_LP6_find_videos_is_short_only_when_fewer_came_back_than_asked(self):
        for limit, short in ((1, 0), (2, 0), (3, 1)):
            with self.subTest(limit=limit), world() as w:
                w.files([])
                w.store([{"id": f"s{i}", "title": "gym workout", "author": f"a{i}"} for i in range(2)])
                self.assertEqual(len(w.call("find_videos", topic="fitness", limit=limit)["videos"]), min(2, limit))
                with w.db() as db:
                    self.assertEqual(L.gaps(db, w.now + 1).get("fitness", 0), short)


# ------------------------------------------------------------------------------------------------ LP7 and LP9: more

class Storing:
    """A collection that stores new videos before it returns or raises, as the script of its tries says."""

    def __init__(self, script):
        self.script, self.tries, self.made = script, Counter(), 0

    def __call__(self, db, queries=(), **kw):
        q = queries[0]
        if q not in self.script:
            return {"stored": 1, "failures": []}
        stores, end = self.script[q][self.tries[q]]
        self.tries[q] += 1
        for _ in range(stores):
            self.made += 1
            D.upsert_item(db, 1, {"id": f"tt:new{self.made}", "kind": "video", "platform": "tiktok",
                                  "url": f"https://www.tiktok.com/@a/video/{self.made}", "author": "a", "title": "new", "text": "",
                                  "published_at": NOW, "duration": 30.0, "metrics": {"views": 1}, "extra": {}, "fetched_at": NOW})
        db.commit()
        if end == "raise":
            raise RuntimeError("the source broke after it stored")
        return {"stored": stores, "failures": [] if end == "ok" else ["blocked"]}


class TestRequestGains(unittest.TestCase):
    def test_LP7_gained_is_what_the_good_try_stored(self):
        rng, seen = random.Random(7_2026), Counter()
        for case in range(15):
            script = {}
            for i in range(rng.randint(1, 3)):
                bad = [(0, rng.choice(["raise", "failure"])) for _ in range(rng.randint(0, 2))]
                script["idea " + P.words(i)] = bad + [(rng.randint(0, 4), rng.choice(["ok", "partial"]))]
            for q, tries in script.items():
                if tries[-1][0] == 0:
                    tries[-1] = (0, "ok")  # nothing stored and a failure would be an error
            with store() as (db, td):
                for q in script:
                    L.add_request(db, q, None, NOW)
                run = Storing(script)
                for r in range(3):
                    improve(db, td, NOW + 10 + r, collect=run)
                got = {r["words"]: (r["status"], r["gained"]) for r in request_rows(db)}
                self.assertEqual(got, {q: ("done", tries[-1][0]) for q, tries in script.items()}, (case, script))
            seen["a later try"] += any(len(t) > 1 and t[-1][0] > 0 for t in script.values())
            seen["more than one video"] += any(t[-1][0] > 1 for t in script.values())
        self.assertGreaterEqual(min(seen["a later try"], seen["more than one video"]), 5, seen)

    def test_LP7_gained_adds_up_what_every_try_stored(self):
        for script, want in (([(2, "raise"), (0, "failure"), (3, "ok")], ("done", 5)),
                             ([(1, "raise"), (2, "raise"), (3, "raise")], ("failed", 6))):
            with self.subTest(script=script), store() as (db, td):
                L.add_request(db, "ai demo", None, NOW)
                run = Storing({"ai demo": script})
                for r in range(3):
                    improve(db, td, NOW + 10 + r, collect=run)
                row = request_rows(db)[0]
                self.assertEqual((row["status"], row["gained"]), want, row)

    def test_LP7_any_exception_is_an_error_and_a_failed_request_is_not_read_again(self):
        for error in (ValueError, OSError, KeyError, TimeoutError):
            with self.subTest(error=error.__name__), store() as (db, td):
                read = []

                def collect(db, queries=(), **kw):
                    read.extend(queries)
                    if queries[0] == "ai demo":
                        raise error("down")
                    return {"stored": 1, "failures": []}

                L.add_request(db, "ai demo", None, NOW)
                for r in range(5):
                    improve(db, td, NOW + 10 + r, collect=collect, max_queries=3)
                self.assertEqual([(x["status"], x["tries"]) for x in request_rows(db)], [("failed", 3)])
                self.assertEqual(read.count("ai demo"), 3)

    def test_LP9_nothing_found_or_part_found_is_not_an_error(self):
        for outcome in ("nothing", "partial"):
            with self.subTest(outcome=outcome), store() as (db, td):
                L.add_request(db, "ai demo", None, NOW)
                out = improve(db, td, NOW + 10, collect=lambda db, **kw: fake_result(outcome), max_queries=3)
                self.assertEqual(out["status"], "done", out)
                self.assertEqual(request_rows(db)[0]["status"], "done")

    def test_LP9_any_exception_of_one_target_leaves_the_others_and_the_rebuild(self):
        for error in (ValueError, OSError, KeyError, TimeoutError, ZeroDivisionError):
            with self.subTest(error=error.__name__), store() as (db, td):
                calls, rebuilds = [], []

                def collect(db, queries=(), **kw):
                    calls.append(queries)
                    if len(calls) == 1:
                        raise error("down")
                    return {"stored": 1, "failures": []}

                out = improve(db, td, NOW + 10, collect=collect, rebuild=lambda db, d: rebuilds.append(d) or {},
                              max_queries=5)
                self.assertGreater(len(calls), 1)
                self.assertEqual((len(rebuilds), out["status"]), (1, "done"), out)


if __name__ == "__main__":
    unittest.main()
