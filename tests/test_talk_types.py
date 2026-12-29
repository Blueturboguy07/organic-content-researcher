"""Talk types, rules TT1 to TT9 of docs/INVARIANTS.md. Expected values come from the text of the rules.

No test calls a model or the network: `llm.chat` is replaced, and every store is a temporary one."""
from __future__ import annotations

try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import contextlib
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
import urllib.request
from collections import Counter
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import HealthCheck, given, settings, strategies as st  # noqa: E402
from researcher import db as D, formats as F, llm, talk_types as T, verticals as V  # noqa: E402
from tests import _page as P  # noqa: E402

NOW, DAY = P.NOW, P.DAY
TYPES = ("camera", "product", "news")
NICHES = ("fitness", "food", "beauty", "ai_tools", "money", "business", "creator", "education", "home", "travel", "wellness", "family")
# TT4, typed in from the document, nearest first.
NEAR = {
    "ai_tools": ("business", "creator", "education"), "business": ("money", "creator", "ai_tools"),
    "money": ("business", "creator", "education"), "creator": ("business", "ai_tools", "education"),
    "education": ("ai_tools", "creator", "family"), "family": ("home", "education"), "fitness": ("wellness", "food"),
    "wellness": ("fitness", "beauty", "food"), "beauty": ("wellness", "creator"), "food": ("home", "wellness"),
    "home": ("family", "food"), "travel": ("food", "creator"),
}
MISSING = None


def prop(n):
    return settings(max_examples=n, derandomize=True, deadline=None, database=None, suppress_health_check=list(HealthCheck))


REAL_CONNECT = D.connect


def quick_connect(*args, **kwargs):
    db = REAL_CONNECT(*args, **kwargs)
    db.execute("PRAGMA synchronous=OFF")
    return db


@contextlib.contextmanager
def store(reels=(), now=NOW):
    """A temporary store that holds these reels, opened as the program opens it."""
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "s.sqlite")
        with mock.patch.object(D, "DB_PATH", path), mock.patch.object(D, "connect", quick_connect):
            db = D.connect()
            try:
                put(db, reels, now)
                yield db
            finally:
                db.close()


def reel(iid, *, creator="mira", views=120_000, age=2.0, platform="instagram", title="", caption="", url=None,
         speaker=True, hook="", screen=(), happens="", topic="", answer="camera", quote="", niche="ai_tools",
         read=True, answered=True, **numbers):
    """One video as collected, read from its frames and sorted by the model. speaker=None: the reading does not say."""
    return dict(id=iid, creator=creator, views=views, age=age, platform=platform, title=title, caption=caption,
                url=f"https://www.instagram.com/reel/{iid}/" if url is None else url, speaker=speaker, hook=hook,
                screen=list(screen), happens=happens, topic=topic, answer=answer, quote=quote, niche=niche,
                read=read, answered=answered, numbers=numbers)


def put(db, reels, now=NOW):
    for r in reels:
        D.upsert_item(db, 1, {
            "id": r["id"], "kind": "video", "platform": r["platform"], "url": r["url"], "author": r["creator"],
            "title": r["title"], "text": r["caption"], "duration": r["numbers"].get("duration", 30.0),
            "published_at": None if r["age"] is None else round(now - r["age"] * DAY),
            "author_followers": r["numbers"].get("followers"),
            "metrics": {"views": r["views"], "likes": r["numbers"].get("likes")}, "extra": {}, "fetched_at": int(now)})
        if r["read"]:
            reading = {"visual": "talking head", "is_original_creator": True, "hook_quote": r["hook"],
                       "onscreen_text": r["screen"], "what_happens": r["happens"], "topic": r["topic"], "_frames": 4}
            if r["speaker"] is not MISSING:
                reading["speaker_on_camera"] = r["speaker"]
            db.execute("INSERT OR REPLACE INTO format_readings VALUES(?,?,?,?)", (r["id"], json.dumps(reading), "m", int(now)))
        if r["answered"]:
            db.execute("INSERT OR REPLACE INTO talk_types VALUES(?,?,?,?)", (
                r["id"], json.dumps({"talk_type": r["answer"], "quote": r["quote"], "niche": r["niche"]}), "m", int(now)))
    db.commit()


def items_of(db):
    return F.load_items_from_db(db)


@contextlib.contextmanager
def offline():
    """Every way out is recorded and refused. A caller that swallows the error is still found out."""
    tried = []

    def refuse(name):
        def f(*a, **k):
            tried.append((name, a[:2]))
            raise OSError("no network, no model and no program in this test")
        return f

    with mock.patch.object(socket.socket, "connect", refuse("connect")), \
            mock.patch.object(socket.socket, "connect_ex", refuse("connect_ex")), \
            mock.patch.object(socket, "getaddrinfo", refuse("getaddrinfo")), \
            mock.patch.object(socket, "create_connection", refuse("create_connection")), \
            mock.patch.object(urllib.request, "urlopen", refuse("urlopen")), \
            mock.patch.object(subprocess, "Popen", refuse("Popen")), \
            mock.patch.object(llm, "chat", refuse("llm.chat")):
        yield tried


def cli(fn, argv):
    """(exit code, standard output) of a command."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = fn(list(argv))
        except SystemExit as ex:
            code = ex.code
    return code, out.getvalue()


def links(answer):
    return [x["link"] for x in answer["references"]]


def ids(answer):
    return [x["link"].rstrip("/").rsplit("/", 1)[-1] for x in answer["references"]]


def names(why, niche):
    low = why.lower()
    return any(x.lower() in low for x in (niche, niche.replace("_", " "), V.label(niche)))


# ---------------------------------------------------------------- independent models of the rules

def words_of(x):
    return re.findall(r"[^\W_]+", str(x).lower())


def model_label(s, m, u, texts):
    if s is False:
        return "other"
    if s is not True or m not in TYPES + ("other",):
        return "unknown"
    if m in ("camera", "other"):
        return m
    u = words_of(u)
    for x in texts:
        w = words_of(x)
        if u and any(w[i:i + len(u)] == u for i in range(len(w) - len(u) + 1)):
            return m
    return "unknown"


def model_tier(niche, asked):
    if asked is None or niche == asked:
        return 0
    return NEAR[asked].index(niche) + 1 if niche in NEAR[asked] else 4


def person(creator):
    return creator.lstrip("@").lower()


def model_select(rows, niche, words, k):
    """TT5 to TT7: (ids in order, status, the set before the limit)."""
    asked = set(words)

    def key(r):
        return model_tier(r["niche"], niche), -len(asked & r["words"]), -r["breakout"], -r["views"], r["id"]

    kept, per = [], {}
    for r in sorted(rows, key=key):
        who = person(r["creator"])
        if per.get(who, 0) < 2:
            per[who] = per.get(who, 0) + 1
            kept.append(r)
    chosen = []
    for tier in sorted({model_tier(r["niche"], niche) for r in kept}):
        chosen += [r for r in kept if model_tier(r["niche"], niche) == tier]
        if len(chosen) >= 3 and len({person(r["creator"]) for r in chosen}) >= 2:
            break
    out = chosen if k is None else chosen[:k]
    if not out:
        status = "not_enough_evidence"
    elif (len(chosen) < 3 or len({person(r["creator"]) for r in chosen}) < 2
          or any(model_tier(r["niche"], niche) > 0 for r in out)):
        status = "partial"
    else:
        status = "ok"
    return [r["id"] for r in out], status, chosen


def row(iid, creator="ana", niche="ai_tools", breakout=1.0, views=100_000, words=(), talk_type="news"):
    return {"id": iid, "creator": creator, "platform": "instagram", "url": "https://x/" + iid, "views": views,
            "published_at": NOW - DAY, "talk_type": talk_type, "niche": niche, "breakout": breakout,
            "words": set(words), "item": {}, "reading": {}}


ASKED_WORDS = ("openai", "app", "study", "news", "release")
ROWS = st.lists(st.fixed_dictionaries({
    "creator": st.sampled_from(("ana", "Ana", "@ANA", "ben", "@ben", "cy", "dee", "eve")),
    "niche": st.sampled_from(("ai_tools", "ai_tools", "business", "creator", "education", "money", "food", None)),
    "breakout": st.sampled_from((0.0, 1.0, 1.0, 9.5, 10.0)),
    "views": st.sampled_from((50_000, 90_000, 90_000, 500_000)),
    "words": st.sets(st.sampled_from(ASKED_WORDS), max_size=3),
}), max_size=14).flatmap(lambda rs: st.permutations([row(f"r{i:02d}", **r) for i, r in enumerate(rs)]))


# ---------------------------------------------------------------- the rules

WORD = st.sampled_from(("app", "apps", "new", "news", "notion", "Notion", "ai", "GPT", "5", "the", "кофе", "open", "openai"))
JOIN = st.sampled_from((" ", " ", "  ", ", ", "! ", "-", "_", ": ", "\n"))


@st.composite
def phrase(draw, most=6):
    ws = draw(st.lists(WORD, max_size=most))
    return "".join((draw(JOIN) if i else "") + w for i, w in enumerate(ws))


@st.composite
def label_case(draw):
    texts = draw(st.lists(phrase(), max_size=4))
    how = draw(st.sampled_from(("inside", "inside", "across", "free", "piece", "empty")))
    quote = draw(phrase(3))
    if how == "inside" and any(words_of(t) for t in texts):
        w = words_of(draw(st.sampled_from([t for t in texts if words_of(t)])))
        i = draw(st.integers(0, len(w) - 1))
        quote = draw(JOIN).join(w[i:draw(st.integers(i + 1, len(w)))]).upper()
    elif how == "across" and len([t for t in texts if words_of(t)]) >= 2:
        a, b = [words_of(t) for t in texts if words_of(t)][:2]
        quote = a[-1] + " " + b[0]
    elif how == "piece" and any(words_of(t) for t in texts):
        w = words_of(next(t for t in texts if words_of(t)))[0]
        quote = w[:-1] if len(w) > 1 else w + "s"
    elif how == "empty":
        quote = draw(st.sampled_from(("", " ", "?!", "...", "_")))
    speaker = draw(st.sampled_from((True, True, True, False, None)))
    answer = draw(st.sampled_from(("camera", "product", "news", "product", "news", "other", "News", "unknown", "", None, "skit")))
    return speaker, answer, quote, texts


def reached(test, seen, least):
    """A property is only worth something if its hard cases were generated."""
    for case, count in least.items():
        test.assertGreaterEqual(seen[case], count, (case, dict(seen)))


def score(db, iid, run, parts):
    """One scoring round of one video. parts: the text of the column, or a dict."""
    db.execute("INSERT OR REPLACE INTO scores VALUES(?,?,1.0,?)", (run, iid, json.dumps(parts) if isinstance(parts, dict) else parts))
    db.commit()


class Rules(unittest.TestCase):
    def test_TT1_label(self):
        seen = Counter()

        @prop(600)
        @given(case=label_case())
        def check(case):
            speaker, answer, quote, texts = case
            want = model_label(speaker, answer, quote, texts)
            self.assertEqual(T.label(speaker, answer, quote, texts), want, case)
            u = words_of(quote)
            if speaker is True and answer in ("product", "news"):
                joined = [w for t in texts for w in words_of(t)]
                across = u and want == "unknown" and any(joined[i:i + len(u)] == u for i in range(len(joined)))
                seen["quote is there"] += want == answer
                seen["quote spans two texts"] += bool(across)
                seen["quote is only a piece of a word"] += bool(u) and want == "unknown" and any(quote.lower() in t.lower() for t in texts)
                seen["quote has no word"] += not u
            seen["speaker unknown"] += speaker is None
            seen["no speaker"] += speaker is False
            seen["answer of no known type"] += speaker is True and answer not in TYPES + ("other",)

        check()
        reached(self, seen, {"quote is there": 30, "quote spans two texts": 5, "quote is only a piece of a word": 5,
                             "quote has no word": 10, "speaker unknown": 30, "no speaker": 30, "answer of no known type": 30})

    def test_TT2_niche(self):
        seen = Counter()

        @prop(60)
        @given(rows=st.lists(st.tuples(
            st.sampled_from(NICHES + ("none", "", "crypto", "AI tools", None)),
            st.sampled_from(("", "zebra walrus", "zebra walrus", "skincare routine", "gym workout")),
            st.sampled_from(("", "", "", "budget money saving tips", "easy dinner recipe")),
            st.sampled_from(("ana", "ben", "cy", "dee", "eve", "fay"))), min_size=1, max_size=6))
        def check(rows):
            reels = [reel(f"r{i}", niche=n, title=title, topic=topic, creator=who) for i, (n, title, topic, who) in enumerate(rows)]
            with store(reels) as db:
                items = items_of(db)
                got = {r["id"]: r["niche"] for r in T.pool(db, items, NOW, talk_type="camera")}
            self.assertEqual(set(got), {r["id"] for r in reels})
            by_id = {it["id"]: it for it in items}
            for r in reels:
                own = V.of_item(by_id[r["id"]])
                want = r["niche"] if r["niche"] in NICHES else own if own in NICHES else None
                seen["stored niche"] += r["niche"] in NICHES
                seen["stored niche beats the words"] += r["niche"] in NICHES and own in NICHES and own != r["niche"]
                seen["from the video"] += r["niche"] not in NICHES and own in NICHES
                seen["none"] += want is None
                if want is None:
                    self.assertIn(got[r["id"]], (None, "none"), r)
                else:
                    self.assertEqual(got[r["id"]], want, r)

        check()
        reached(self, seen, {"stored niche": 30, "stored niche beats the words": 10, "from the video": 15, "none": 10})

    def test_TT3_pool(self):
        seen = Counter()

        @prop(90)
        @given(data=st.data(), t=st.sampled_from(TYPES), days=st.sampled_from((1, 3, 7, 14, 21)),
               platform=st.sampled_from(("instagram", "tiktok", None)), floor=st.sampled_from((None, None, 0, 80_000)))
        def check(data, t, days, platform, floor):
            minimum = 50_000 if floor is None else floor
            mine = platform or "instagram"
            good = st.fixed_dictionaries({
                "views": st.sampled_from((minimum or 1, 900_000)), "age": st.sampled_from((days, days, days, 0.0, 0.5)),
                "platform": st.just(mine), "answer": st.just(t)})
            flaws = ({"views": None}, {"views": max(0, minimum - 1)}, {"age": days + 0.001}, {"age": -0.5}, {"age": None},
                     {"platform": "youtube"}, {"url": ""}, {"url": "javascript:alert(1)"}, {"url": "ftp://x/y"},
                     {"url": "www.x.com/v"}, {"speaker": False}, {"speaker": MISSING}, {"answer": "other"}, {"answer": "skit"},
                     {"quote": "not there"}, {"quote": ""}, {"title": "Notion pov skit"}, {"read": False}, {"answered": False})
            drawn = data.draw(st.lists(st.tuples(good, st.sampled_from(({},) * 8 + flaws)), max_size=7))
            # every flaw also stands alone once in each example, so no case depends on luck
            drawn += [({"views": 900_000, "age": 0.5, "platform": mine, "answer": t}, flaw) for flaw in flaws]
            reels = [reel(f"r{i}", creator=f"c{i}", **{"quote": "Notion", "title": "Notion changed my week", **g, **flaw})
                     for i, (g, flaw) in enumerate(drawn)]
            with store(reels) as db:
                items = items_of(db)
                kw = {} if floor is None else {"min_views": floor}
                got = [r["id"] for r in T.pool(db, items, NOW, talk_type=t, days=days, platform=platform, **kw)]
                answer = T.pick(db, talk_type=t, days=days, platform=platform or "all", limit=25, now_ts=NOW)
            left_out = {it["id"] for it in items if F.extract_format_fingerprint(it)["excluded"]}

            def against(r, least):
                label = model_label(r["speaker"], r["answer"], r["quote"], [r["title"], r["caption"], r["hook"], *r["screen"]])
                checks = {"not read": not r["read"], "not sorted": not r["answered"], "label": label != t,
                          "views unknown": r["views"] is None, "too few views": r["views"] is not None and r["views"] < least,
                          "no date": r["age"] is None, "too old": r["age"] is not None and r["age"] > days,
                          "future": r["age"] is not None and r["age"] < 0, "platform": platform not in (None, r["platform"]),
                          "no web link": not r["url"].startswith(("http://", "https://")), "left out": r["id"] in left_out}
                return [name for name, hit in checks.items() if hit]

            want = sorted(r["id"] for r in reels if not against(r, minimum))
            self.assertEqual(sorted(got), want, (t, days, platform, floor, reels))
            allowed = {r["url"] for r in reels if not against(r, 50_000)}
            self.assertLessEqual(set(links(answer)), allowed)
            self.assertEqual({x["talk_type"] for x in answer["references"]} - {t}, set())
            self.assertEqual(bool(answer["references"]), bool(allowed))
            for r in reels:
                why = against(r, minimum)
                if len(why) == 1:
                    seen[why[0]] += 1
                if not why:
                    seen["in"] += 1
                    seen["age exactly the limit"] += r["age"] == days
                    seen["views exactly the floor"] += r["views"] == minimum

        check()
        reached(self, seen, {"in": 60, "age exactly the limit": 15, "views exactly the floor": 15, "not read": 3, "not sorted": 3,
                             "label": 10, "views unknown": 3, "too few views": 3, "no date": 3, "too old": 3, "future": 3,
                             "platform": 3, "no web link": 8, "left out": 3})

    def test_TT4_tier(self):
        self.assertEqual(sorted(NEAR), sorted(NICHES))
        self.assertEqual({k: tuple(v) for k, v in T.NEIGHBOURS.items()}, NEAR)
        for niche in NICHES:
            for asked in NICHES + (None,):
                with self.subTest(niche=niche, asked=asked):
                    self.assertEqual(T.tier(niche, asked), model_tier(niche, asked))
        for none in (None, "none"):
            self.assertEqual(T.tier(none, None), 0)
            for asked in NICHES:
                self.assertEqual(T.tier(none, asked), 4, asked)

    def test_TT5_order(self):
        seen = Counter()

        @prop(400)
        @given(rows=ROWS, niche=st.sampled_from(("ai_tools", "education", "food", None)),
               words=st.lists(st.sampled_from(ASKED_WORDS), max_size=4))
        def check(rows, niche, words):
            got = T.select(rows, talk_type="news", niche=niche, words=words, k=None)["rows"]
            asked = set(words)
            keys = [(model_tier(r["niche"], niche), -len(asked & r["words"]), -r["breakout"], -r["views"], r["id"]) for r in got]
            self.assertEqual(keys, sorted(keys))
            for r in got:
                self.assertEqual(r["niche_tier"], model_tier(r["niche"], niche))
                have = r["words_matched"]
                self.assertEqual(have if isinstance(have, int) else len(have), len(asked & r["words"]), r)
            # one reel for each creator: no cap applies, so words cannot change which reels are there
            single = [{**r, "creator": f"c{i}"} for i, r in enumerate(rows)]
            plain = T.select(single, talk_type="news", niche=niche, words=(), k=None)["rows"]
            worded = T.select(single, talk_type="news", niche=niche, words=words, k=None)["rows"]
            self.assertEqual(sorted(r["id"] for r in plain), sorted(r["id"] for r in worded))
            for a, b in zip(keys, keys[1:]):
                level = next(i for i in range(5) if a[i] != b[i])
                seen[("decided by " + ("tier", "words", "breakout", "views", "id")[level])] += 1
            seen["a word asked twice"] += len(words) > len(asked) and bool(got)

        check()
        reached(self, seen, {f"decided by {x}": 30 for x in ("tier", "words", "breakout", "views", "id")} | {"a word asked twice": 10})

    def test_TT5_breakout_is_that_of_the_newest_round(self):
        seen = Counter()
        rounds = st.lists(st.tuples(st.sampled_from((1, 2, 7)), st.sampled_from((0.0, 0.5, 3.0, 9.0))),
                          min_size=1, max_size=3, unique_by=lambda x: x[0])

        @prop(60)
        @given(scored=st.lists(st.tuples(rounds, st.sampled_from((60_000, 90_000, 900_000))), min_size=2, max_size=5))
        def check(scored):
            reels = [reel(f"r{i}", creator=f"c{i}", views=views) for i, (_, views) in enumerate(scored)]
            with store(reels) as db:
                for i, (per_round, _) in enumerate(scored):
                    for run, value in per_round:  # in the drawn order, so the newest is not always written last
                        score(db, f"r{i}", run, {"breakout_score": value})
                answer = T.pick(db, talk_type="camera", limit=25, now_ts=NOW)
            newest = {f"r{i}": max(per_round)[1] for i, (per_round, _) in enumerate(scored)}
            want = sorted(newest, key=lambda i: (-newest[i], -reels[int(i[1:])]["views"], i))
            self.assertEqual(ids(answer), want, scored)
            self.assertEqual([x["breakout"] for x in answer["references"]], [newest[i] for i in want], scored)
            for per_round, _ in scored:
                seen["rounds that disagree"] += len({v for _, v in per_round}) > 1
                seen["newest not written last"] += per_round[-1][0] != max(per_round)[0]
                seen["newest is lower"] += max(per_round)[1] < max(v for _, v in per_round)

        check()
        reached(self, seen, {"rounds that disagree": 30, "newest not written last": 20, "newest is lower": 15})

    def test_TT6_widening(self):
        seen = Counter()

        @prop(600)
        @given(rows=ROWS, niche=st.sampled_from(("ai_tools", "ai_tools", "education", "business", "travel", None)),
               words=st.lists(st.sampled_from(ASKED_WORDS), max_size=2), k=st.sampled_from((None, 1, 2, 3, 4, 10)))
        def check(rows, niche, words, k):
            got = T.select(rows, talk_type="news", niche=niche, words=words, k=k)
            want, _, chosen = model_select(rows, niche, words, k)
            self.assertEqual([r["id"] for r in got["rows"]], want, (niche, words, k, rows))
            tiers = {model_tier(r["niche"], niche) for r in rows}
            used = {model_tier(r["niche"], niche) for r in chosen}
            per = Counter(person(r["creator"]) for r in rows)
            seen["widened"] += len(used) > 1
            seen["a later tier stays out"] += bool(used) and max(tiers) > max(used)
            seen["a creator has more than two"] += any(n > 2 for n in per.values())
            seen["one creator in three spellings"] += any(
                len({r["creator"] for r in rows if person(r["creator"]) == who}) >= 3 for who in per)
            seen["limit cuts"] += k is not None and len(chosen) > k
            seen["three reels exactly"] += len(chosen) == 3

        check()
        reached(self, seen, {"widened": 50, "a later tier stays out": 50, "a creator has more than two": 50,
                             "one creator in three spellings": 20, "limit cuts": 50, "three reels exactly": 30})

    def test_TT7_status(self):
        seen = Counter()

        @prop(600)
        @given(rows=ROWS, niche=st.sampled_from(("ai_tools", "ai_tools", "education", "business", "travel", None)),
               words=st.lists(st.sampled_from(ASKED_WORDS), max_size=3), k=st.sampled_from((None, 1, 2, 3, 10)))
        def check(rows, niche, words, k):
            got = T.select(rows, talk_type="news", niche=niche, words=words, k=k)
            want, status, chosen = model_select(rows, niche, words, k)
            context = (niche, words, k, got["why"], rows)
            self.assertEqual(got["status"], status, context)
            by_id = {r["id"]: r for r in rows}
            seen[status] += 1
            if not want:
                self.assertEqual(got["rows"], [], context)
                return
            if status == "partial":
                seen["partial from the topic alone"] += len(chosen) >= 3
                for i in want:
                    other = by_id[i]["niche"]
                    if model_tier(other, niche) > 0 and other is not None:
                        self.assertTrue(names(got["why"], other), context)
                        seen["another niche named"] += 1
            seen["ok although the limit leaves one"] += status == "ok" and len(want) == 1
            if words and not any(set(words) <= by_id[i]["words"] for i in want):
                seen["no reel has all words"] += 1
                self.assertIn("word", got["why"].lower(), context)

        check()
        reached(self, seen, {"ok": 40, "partial": 100, "not_enough_evidence": 10, "partial from the topic alone": 30,
                             "another niche named": 50, "ok although the limit leaves one": 5, "no reel has all words": 50})

    def test_TT7_why_names_the_number_of_reels_when_too_few(self):
        """The number is that of the set before the limit."""
        seen = Counter()
        few = st.lists(st.tuples(st.sampled_from(("ana", "ana", "@Ana", "ben")), st.sampled_from(("ai_tools", "ai_tools", "business"))),
                       min_size=1, max_size=4)

        @prop(300)
        @given(spec=few, niche=st.sampled_from(("ai_tools", None)), k=st.sampled_from((1, 1, 2, None)))
        def check(spec, niche, k):
            rows = [row(f"r{i}", creator, n) for i, (creator, n) in enumerate(spec)]
            got = T.select(rows, talk_type="news", niche=niche, k=k)
            want, _, chosen = model_select(rows, niche, (), k)
            if len(chosen) >= 3:
                return
            n = len(chosen)
            self.assertRegex(got["why"], rf"\b{n} reel{'' if n == 1 else 's'}\b", (niche, k, got["why"], spec))
            seen["one reel"] += n == 1
            seen["two reels"] += n == 2
            seen["limit leaves fewer than there are"] += len(want) < n

        check()
        reached(self, seen, {"one reel": 20, "two reels": 60, "limit leaves fewer than there are": 40})

    def test_TT7_the_number_of_reels_for_each_size_and_limit(self):
        sets = {"one": [row("a")], "two of one creator": [row("a"), row("b")],
                "two of two creators": [row("a"), row("b", "ben")],
                "three of one creator are two": [row("a"), row("b"), row("c")]}
        for name, rows in sets.items():
            n = 1 if name == "one" else 2
            for k in (1, 2, 3, 10, None):
                with self.subTest(rows=name, limit=k):
                    got = T.select(rows, talk_type="news", niche="ai_tools", k=k)
                    self.assertEqual(got["status"], "partial")
                    self.assertEqual(len(got["rows"]), min(n, k or n))
                    self.assertRegex(got["why"], rf"\b{n} reel{'' if n == 1 else 's'}\b")
                    self.assertNotRegex(got["why"], rf"\b{3 - n} reel", "the other number is not the one")

    def test_TT8_pick(self):
        seen = Counter()

        @prop(40)
        @given(rows=st.lists(st.tuples(st.sampled_from(("ana", "ben", "cy")), st.sampled_from((60_000, 90_000)),
                                       st.sampled_from(("ai_tools", "business", "food")), st.sampled_from((1.0, 2.0))), min_size=2, max_size=8),
               niche=st.sampled_from((None, "ai_tools", "education")), words=st.sampled_from(("", "zebra", "zebra walrus")),
               seed=st.integers(0, 10_000), limit=st.sampled_from((1, 3, 10, 10)))
        def check(rows, niche, words, seed, limit):
            reels = [reel(f"r{i}", creator=who, views=v, niche=n, age=a, title=("zebra" if i % 3 else "walrus"))
                     for i, (who, v, n, a) in enumerate(rows)]
            shuffled = random.Random(seed).sample(reels, len(reels))
            answers = []
            for order in (reels, shuffled):
                with store(order) as db, offline() as tried:
                    answers.append(T.pick(db, talk_type="camera", niche=niche, words=words, limit=limit, now_ts=NOW))
                    argv = ["--talk-type", "camera", "--limit", str(limit), "--json"] + (["--niche", niche] if niche else [])
                    code, out = cli(T.pick_cli, argv)
                    self.assertEqual(tried, [])
                self.assertEqual(code, 0)
                self.assertIsInstance(json.loads(out), dict)  # exactly one object: json.loads refuses anything after it
            self.assertEqual(links(answers[0]), links(answers[1]))
            self.assertEqual(answers[0]["status"], answers[1]["status"])
            self.assertLessEqual(len(answers[0]["references"]), limit)
            shown = [rows[int(i[1:])] for i in ids(answers[0])]
            seen["stored in another order"] += [r["id"] for r in reels] != [r["id"] for r in shuffled]
            seen["several shown"] += len(shown) > 1
            seen["equal views, so a tie"] += len({r[1] for r in shown}) < len(shown)
            seen["limit cuts"] += len(shown) == limit < len(rows)

        check()
        reached(self, seen, {"stored in another order": 20, "several shown": 15, "equal views, so a tie": 10, "limit cuts": 5})

    def test_TT8_wrong_arguments(self):
        bad = [["--talk-type", "other"], ["--talk-type", "podcast"], ["--talk-type", ""], []]
        bad += [["--talk-type", "news", *x] for x in (
            ["--niche", "crypto"], ["--niche", "astrology"], ["--platform", "vimeo"], ["--days", "0"], ["--days", "-1"],
            ["--days", "22"], ["--days", "30"], ["--days", "1000"], ["--days", "21.5"], ["--days", "abc"], ["--limit", "0"],
            ["--limit", "-3"], ["--limit", "x"])]
        with store([reel("r1", answer="news", quote="Notion", title="Notion")]) as db, offline() as tried:
            for argv in bad:
                for flag in ([], ["--json"]):
                    with self.subTest(argv=argv + flag):
                        self.assertEqual(cli(T.pick_cli, argv + flag), (2, ""))
            self.assertEqual(tried, [])

    def test_TT8_pick_refuses_days_outside_the_window(self):
        with store([reel("r1")]) as db:
            for days in (0, -1, 21.5, 22, 30, 1000):
                with self.subTest(days=days), self.assertRaises(ValueError):
                    T.pick(db, talk_type="camera", days=days, now_ts=NOW)
            for days, limit in ((21, 10), (3, 1), (3, 1000)):
                self.assertEqual(ids(T.pick(db, talk_type="camera", days=days, limit=limit, now_ts=NOW)), ["r1"])

    def test_TT8_the_largest_window_and_a_large_limit_are_accepted(self):
        with store([reel("r1", age=2.0)], now=time.time()):
            for argv in (["--days", "21"], ["--days", "3"], ["--limit", "1"], ["--limit", "1000"]):
                code, out = cli(T.pick_cli, ["--talk-type", "camera", "--json", *argv])
                self.assertEqual((code, ids(json.loads(out))), (0, ["r1"]), argv)

    def test_TT8_a_missing_or_unreadable_store(self):
        seen = Counter()
        junk = b"this is a text file and no database. " * 200
        for case in ("no file", "no folder", "not a database"):
            for flag in ([], ["--json"]):
                with self.subTest(case=case, flag=flag), tempfile.TemporaryDirectory() as td:
                    path = os.path.join(td, "absent", "s.sqlite") if case == "no folder" else os.path.join(td, "s.sqlite")
                    if case == "not a database":
                        with open(path, "wb") as fh:
                            fh.write(junk)
                    with mock.patch.object(D, "DB_PATH", path), offline() as tried:
                        self.assertEqual(cli(T.pick_cli, ["--talk-type", "news", *flag]), (1, ""))
                        self.assertEqual(tried, [])
                    if case == "not a database":
                        with open(path, "rb") as fh:
                            self.assertEqual(fh.read(), junk)
                    else:
                        self.assertFalse(os.path.exists(path))
                        self.assertEqual(os.listdir(td), [], "nothing is created")
                    seen[case] += 1
        self.assertEqual(len(seen), 3)

    def test_TT9_sorting(self):
        seen = Counter()
        good = {"views": 900_000, "age": 1.0, "speaker": True, "read": True, "answered": False}
        flaws = ({"views": None}, {"views": 49_999}, {"age": 21.001}, {"age": None}, {"speaker": False},
                 {"speaker": MISSING}, {"read": False}, {"answered": True})
        edges = ({"views": 50_000}, {"age": 21})

        @prop(80)
        @given(changes=st.lists(st.sampled_from(({},) * 10 + edges + flaws), min_size=0, max_size=10),
               size=st.integers(1, 3), seed=st.integers(0, 10_000))
        def check(changes, size, seed):
            reels = [reel(P.words(i), title=f"{P.words(i)} talk", **{**good, **c}) for i, c in enumerate(changes)]
            todo_ids = {r["id"] for r in reels if r["views"] is not None and r["views"] >= 50_000 and r["age"] is not None
                        and r["age"] <= 21 and r["read"] and r["speaker"] is True and not r["answered"]}
            rng = random.Random(seed)
            fails, broken = bool(todo_ids) and rng.random() < 0.7, []
            stored_by_model, calls = {}, []

            def model(stage, prompt, max_tokens=None, **kw):
                mine = sorted((i for i in (r["id"] for r in reels) if i in prompt), key=prompt.index)
                calls.append(mine)
                if set(broken) & set(mine):
                    raise RuntimeError("the model is down")
                own = random.Random(f"{seed}:{mine}")  # batches run side by side, so each has its own draws
                out, first, known = [], {}, ("camera", "product", "news", "other")
                for _ in range(own.randint(0, 3 * len(mine) + 2)):
                    v = own.choice([0, len(mine) + 1] + 3 * list(range(1, len(mine) + 1)))
                    kind, niche = own.choice(known + ("skit", "", None, "News")), own.choice(NICHES)
                    out.append({"v": v, "talk_type": kind, "quote": "talk", "niche": niche})
                    if not 1 <= v <= len(mine):
                        seen["position not asked for"] += 1
                    elif kind in known:
                        earlier = first.setdefault(mine[v - 1], (kind, niche))
                        seen["second valid answer that differs"] += earlier != (kind, niche)
                for v in range(1, len(mine) + 1):
                    said = [x["talk_type"] in known for x in out if x["v"] == v]
                    seen["valid after an invalid one"] += any(said) and not said[0]
                stored_by_model.update(first)
                return json.dumps(out)

            with store(reels) as db:
                items = items_of(db)
                todo = T.queue(db, items, NOW)
                order = [it["id"] for it, _ in todo]
                if fails and order:  # mostly one in the middle, so that good batches stand on both sides
                    broken.append(order[len(order) // 2])
                self.assertEqual(sorted(order), sorted(todo_ids), reels)
                before = {x[0] for x in db.execute("SELECT item_id FROM talk_types")}
                with mock.patch.object(llm, "chat", model):
                    report = T.run(db, todo, batch=size, log=lambda *a: None)
                stored = {x[0]: json.loads(x[1]) for x in db.execute("SELECT item_id, data FROM talk_types")}
                after = [it["id"] for it, _ in T.queue(db, items, NOW)]
            self.assertEqual(sorted(i for c in calls for i in c), sorted(todo_ids), "every video is sent once")
            self.assertTrue(all(len(c) <= size for c in calls))
            self.assertEqual(set(stored) - before, set(stored_by_model))
            for i, (kind, niche) in stored_by_model.items():
                self.assertEqual((stored[i]["talk_type"], stored[i]["niche"]), (kind, niche), i)
            self.assertEqual(sorted(after), sorted(todo_ids - set(stored_by_model)))
            if broken:
                self.assertTrue(report["problems"], report)
                others = [order.index(i) for c in calls for i in c if broken[0] not in c]
                seen["a failed batch with others on both sides"] += bool(others) and min(others) < order.index(broken[0]) < max(others)
                seen["failed"] += 1
            for r in reels:
                seen["sent at the edge"] += r["id"] in todo_ids and (r["views"] == 50_000 or r["age"] == 21)
                seen["not sent"] += r["id"] not in todo_ids

        check()
        reached(self, seen, {"position not asked for": 50, "second valid answer that differs": 30, "valid after an invalid one": 20,
                             "a failed batch with others on both sides": 8, "failed": 20, "sent at the edge": 20, "not sent": 50})

    def test_TT9_parse(self):
        seen = Counter()
        known = ("camera", "product", "news", "other")

        @prop(300)
        @given(n=st.integers(0, 5), replies=st.lists(st.tuples(
            st.one_of(st.integers(-1, 6), st.integers(1, 3), st.none()), st.sampled_from(known + ("skit", "", None))), max_size=10),
            wrap=st.booleans())
        def check(n, replies, wrap):
            text = json.dumps([{"v": v, "talk_type": k, "quote": f"q{i}", "niche": "food"} for i, (v, k) in enumerate(replies)])
            got = T.parse(f"Here you are:\n```json\n{text}\n```" if wrap else text, n)
            want = {}
            for pos in range(n):
                mine = [(i, k) for i, (v, k) in enumerate(replies) if v == pos + 1]
                valid = [(i, k) for i, k in mine if k in known]
                if valid:
                    want[pos] = (valid[0][1], f"q{valid[0][0]}")
                    seen["valid after an invalid one"] += mine[0] != valid[0]
                    seen["second valid answer"] += len(valid) > 1
                elif mine:
                    seen["only invalid answers"] += 1
            self.assertEqual({p: (a["talk_type"], a["quote"]) for p, a in got.items()}, want, (n, replies))
            seen["position not asked for"] += any(v is not None and not 1 <= v <= n for v, _ in replies)

        check()
        reached(self, seen, {"valid after an invalid one": 30, "second valid answer": 30, "only invalid answers": 20,
                             "position not asked for": 100})


# ---------------------------------------------------------------- people using it

def news(iid, creator, title="OpenAI released a new model today", quote="OpenAI released", niche="ai_tools", **kw):
    return reel(iid, creator=creator, title=title, answer="news", quote=quote, niche=niche, **kw)


def product(iid, creator, niche, title="This app Anki helps me study", quote="app Anki", **kw):
    return reel(iid, creator=creator, title=title, answer="product", quote=quote, niche=niche, **kw)


class PeopleUsingIt(unittest.TestCase):
    def ask(self, reels, **kw):
        kw.setdefault("talk_type", "news")
        with store(reels) as db, offline() as tried:
            answer = T.pick(db, now_ts=NOW, **kw)
            self.assertEqual(tried, [])
        return answer

    def test_a_news_reel_about_ai(self):
        answer = self.ask([
            news("n1", "ana", views=900_000), news("n2", "ben", views=300_000), news("n3", "cy", views=60_000),
            reel("c1", creator="dee", title="My honest take on OpenAI", views=5_000_000),
            news("bad", "eve", quote="Google bought", views=8_000_000),
            news("skit", "fay", title="OpenAI released pov skit", views=8_000_000),
            news("food", "gil", niche="food", views=8_000_000),
        ], niche="ai_tools")
        self.assertEqual(ids(answer), ["n1", "n2", "n3"])
        self.assertEqual(answer["status"], "ok")
        first = answer["references"][0]
        for key in ("link", "creator", "views", "views_at_least", "posted", "talk_type", "niche", "niche_tier", "breakout",
                    "hook", "what_happens", "format"):
            self.assertIn(key, first)
        self.assertEqual((first["creator"], first["views"], first["talk_type"], first["niche"], first["niche_tier"]),
                         ("ana", 900_000, "news", "ai_tools", 0))
        for key in ("status", "why", "asked", "data_age_hours"):
            self.assertIn(key, answer)

    def test_a_study_app_widens_to_the_near_topic_and_says_so(self):
        answer = self.ask([
            product("e1", "ana", "education"),
            product("a1", "ben", "ai_tools"), product("a2", "cy", "ai_tools"),
            product("c1", "dee", "creator", views=9_000_000),
        ], talk_type="product", niche="education")
        self.assertEqual(ids(answer), ["e1", "a1", "a2"], "three reels of two creators end the widening")
        self.assertEqual([x["niche_tier"] for x in answer["references"]], [0, 1, 1])
        self.assertEqual(answer["status"], "partial")
        self.assertTrue(names(answer["why"], "ai_tools"), answer["why"])

    def test_nothing_of_the_type_is_not_enough_evidence(self):
        answer = self.ask([reel("c1", title="My story")], talk_type="news", niche="ai_tools")
        self.assertEqual((answer["status"], answer["references"]), ("not_enough_evidence", []))

    def test_views_and_age_exactly_at_the_limit(self):
        answer = self.ask([
            news("v50", "a", views=50_000), news("v49", "b", views=49_999), news("none", "c", views=None),
            news("d21", "d", age=21), news("late", "e", age=21 + 1 / DAY), news("undated", "f", age=None),
        ], limit=25)
        self.assertEqual(sorted(ids(answer)), ["d21", "v50"])
        three = self.ask([news("in", "a", age=3), news("out", "b", age=3 + 1 / DAY)], days=3)
        self.assertEqual(ids(three), ["in"])

    def test_three_reels_of_one_creator_are_two_and_widen(self):
        mine = [news(f"m{i}", who, views=900_000 - i) for i, who in enumerate(("@Mira", "mira", "MIRA"))]
        alone = self.ask(mine, niche="ai_tools")
        self.assertEqual(ids(alone), ["m0", "m1"])
        self.assertEqual(alone["status"], "partial")
        self.assertRegex(alone["why"], r"\b2\b")
        wider = self.ask(mine + [news("b1", "bo", niche="business")], niche="ai_tools")
        self.assertEqual(ids(wider), ["m0", "m1", "b1"])
        self.assertEqual(wider["status"], "partial")

    def test_words_of_the_request_lead_and_the_plural_counts_as_the_word(self):
        reels = [
            news("plain", "a", views=9_000_000), news("screen", "b", screen=["new apps out"], views=60_000),
            news("happens", "c", happens="She shows an app", views=60_001), news("topic", "d", topic="apps", views=60_002),
            news("hook", "e", hook="Apps everywhere", views=60_003), news("apply", "f", caption="apply now", views=8_000_000),
            news("name", "appfan", views=59_000),
        ]
        answer = self.ask(reels, words="apps", limit=4)
        self.assertEqual(sorted(ids(answer)), ["happens", "hook", "screen", "topic"])
        nobody = self.ask(reels, words="zebra walrus", limit=3)
        self.assertEqual(ids(nobody)[0], "plain")
        self.assertIn("word", nobody["why"].lower())

    def test_a_tie_in_everything_is_broken_by_the_id(self):
        answer = self.ask([news("b", "x"), news("a", "y"), news("c", "z")])
        self.assertEqual(ids(answer), ["a", "b", "c"])

    def test_a_limit_smaller_than_the_set(self):
        answer = self.ask([news(f"n{i}", f"c{i}", views=900_000 - i) for i in range(6)], limit=2)
        self.assertEqual(ids(answer), ["n0", "n1"])
        self.assertEqual(answer["status"], "ok", "the set before the limit is large enough")

    def test_all_platforms_by_either_name(self):
        reels = [news("i", "a"), news("t", "b", platform="tiktok"), news("y", "c", platform="youtube")]
        for everywhere in ("all", None):
            self.assertEqual(sorted(ids(self.ask(reels, platform=everywhere))), ["i", "t", "y"], everywhere)
        self.assertEqual(ids(self.ask(reels)), ["i"])

    def test_the_breakout_of_the_newest_round_leads_over_views(self):
        with store([news("big", "a", views=9_000_000), news("small", "b", views=60_000)]) as db:
            for run, big, small in ((1, 8.0, 1.0), (2, 1.0, 8.0)):
                score(db, "big", run, {"breakout_score": big})
                score(db, "small", run, {"breakout_score": small})
            answer = T.pick(db, talk_type="news", now_ts=NOW)
        self.assertEqual(ids(answer), ["small", "big"])
        self.assertEqual([x["breakout"] for x in answer["references"]], [8.0, 1.0])

    def test_breakout_is_computed_only_when_no_round_scored_the_video(self):
        reels = [news("huge", "a", views=900_000, followers=50_000_000), news("tiny", "b", views=900_000, followers=1_000)]
        with store(reels) as db:
            unscored = T.pick(db, talk_type="news", now_ts=NOW)
            score(db, "tiny", 1, {"breakout_score": 0.0})
            score(db, "huge", 1, {"breakout_score": 2.0})
            scored = T.pick(db, talk_type="news", now_ts=NOW)
        self.assertEqual(ids(unscored), ["tiny", "huge"], "900,000 views of 1,000 followers broke out more")
        self.assertGreater(unscored["references"][0]["breakout"], unscored["references"][1]["breakout"])
        self.assertEqual([(i, x["breakout"]) for i, x in zip(ids(scored), scored["references"])], [("huge", 2.0), ("tiny", 0.0)])

    def computed(self, db, video):
        """b of this video before any round has scored it, which is what "computed from its own numbers" gives."""
        answer = T.pick(db, talk_type="news", now_ts=NOW)
        b = next(x["breakout"] for x in answer["references"] if x["id"] == video)
        self.assertTrue(0 <= b <= 10, b)
        return b

    def test_stored_parts_that_are_broken_or_have_no_score(self):
        """TT5: the newest round has no number in [0, 10], so the score is computed: never the older one, never 0 by default."""
        broken = (None, "", "{not json", "null", "[1, 2]", '"text"', "7", "{}", '{"outlier": 3}', '{"breakout_score": null}',
                  '{"breakout_score": "high"}', '{"breakout_score": []}', '{"breakout_score": NaN}',
                  '{"breakout_score": Infinity}', '{"breakout_score": -0.1}', '{"breakout_score": 10.1}')
        for parts in broken:
            with self.subTest(parts=parts), store([news("n1", "a", views=900_000, followers=1_000)]) as db:
                want = self.computed(db, "n1")
                self.assertNotIn(want, (0, 9.0), "else this case would prove nothing")
                score(db, "n1", 1, {"breakout_score": 9.0})
                score(db, "n1", 2, parts)
                self.assertEqual(self.computed(db, "n1"), want, parts)

    def test_a_stored_score_outside_0_to_10_is_not_passed_on(self):
        """TT5: it is computed instead, and the order follows the computed number."""
        reels = [news("big", "a", views=900_000, followers=50_000_000), news("small", "b", views=60_000, followers=1_000)]
        for value in (99, -5, 10.5):
            with self.subTest(value=value), store(reels) as db:
                want = self.computed(db, "big"), self.computed(db, "small")
                self.assertGreater(want[1], want[0], "the small creator broke out more")
                score(db, "big", 1, {"breakout_score": value})
                score(db, "small", 1, {"breakout_score": value})
                self.assertEqual((self.computed(db, "big"), self.computed(db, "small")), want, value)
                self.assertEqual(ids(T.pick(db, talk_type="news", now_ts=NOW)), ["small", "big"], value)

    def test_a_stored_score_of_exactly_0_or_10_is_used(self):
        # each video's own numbers give the other end of the scale, so the stored number is told apart from a computed one
        for value, followers in ((0, 1_000), (10, 50_000_000)):
            with self.subTest(value=value), store([news("n1", "a", views=900_000, followers=followers)]) as db:
                self.assertNotEqual(self.computed(db, "n1"), value, "else this case would prove nothing")
                score(db, "n1", 1, {"breakout_score": value})
                self.assertEqual(self.computed(db, "n1"), value)

    def test_TT3_an_http_link_is_in_the_pool_and_no_other_scheme_is(self):
        links_by_id = {"plain": "http://www.instagram.com/reel/plain/", "safe": "https://www.instagram.com/reel/safe/",
                       "none": "", "ftp": "ftp://www.instagram.com/reel/ftp/", "file": "file:///tmp/reel.mp4",
                       "js": "javascript:alert(1)", "bare": "www.instagram.com/reel/bare/", "like": "httpx://a.example/reel"}
        with store([news(i, "c_" + i, url=url) for i, url in links_by_id.items()]) as db:
            pooled = [r["id"] for r in T.pool(db, items_of(db), NOW, talk_type="news")]
            picked = ids(T.pick(db, talk_type="news", limit=25, now_ts=NOW))
        self.assertEqual(sorted(pooled), ["plain", "safe"])
        self.assertEqual(sorted(picked), ["plain", "safe"])

    def test_TT8_days_0_is_a_wrong_argument_and_a_very_small_number_of_days_is_not(self):
        with store([reel("fresh", age=0.0001), reel("old", age=2.0)], now=time.time()) as db:
            now = int(time.time()) + 1
            with self.assertRaises(ValueError):
                T.pick(db, talk_type="camera", days=0, now_ts=now)
            for flag in ([], ["--json"]):
                self.assertEqual(cli(T.pick_cli, ["--talk-type", "camera", "--days", "0", *flag]), (2, ""), flag)
            self.assertEqual(ids(T.pick(db, talk_type="camera", days=0.001, now_ts=now)), ["fresh"])
            code, out = cli(T.pick_cli, ["--talk-type", "camera", "--days", "0.001", "--json"])
            self.assertEqual((code, ids(json.loads(out))), (0, ["fresh"]))

    def test_TT8_wrong_days_are_refused_also_when_the_store_holds_no_videos(self):
        with store([]) as db, offline() as tried:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM items").fetchone()[0], 0)
            for days in (0, -1, 22):
                with self.subTest(days=days):
                    with self.assertRaises(ValueError):
                        T.pick(db, talk_type="camera", days=days, now_ts=NOW)
                    for flag in ([], ["--json"]):
                        self.assertEqual(cli(T.pick_cli, ["--talk-type", "camera", "--days", str(days), *flag]), (2, ""), flag)
            self.assertEqual(tried, [])

    def test_MCP5_a_word_that_ends_in_ss_is_not_the_word_of_three_letters(self):
        for long, short in (("mass", "mas"), ("lass", "las")):
            with self.subTest(word=long):
                self.assertEqual(V.tokens(long), {long})
                self.assertEqual(V.tokens(short), {short})
                self.assertEqual(V.tokens(f"{long.upper()}, {short}!"), {long, short})

    def test_the_request_to_the_model_names_no_creator_and_no_numbers(self):
        v = news("x1", "uniqcreatorzzz", caption="zebra caption words", views=7_654_321, likes=8_765_432,
                 followers=6_543_219, duration=4747.0, answered=False)
        with store([v]) as db:
            todo = T.queue(db, items_of(db), NOW)
            text = T.request(todo)
        self.assertIn("zebra caption words", text)
        plain = text.replace(",", "").replace("_", "")
        for secret in ("uniqcreatorzzz", "7654321", "7.7M", "7.65", "8765432", "8.8M", "6543219", "6.5M", "4747",
                       str(NOW - 2 * DAY)):
            self.assertNotIn(secret, plain)

    def test_one_failed_batch_does_not_stop_the_others(self):
        reels = [news(P.words(i), f"c{i}", title=f"{P.words(i)} OpenAI released it", answered=False, views=900_000 - i)
                 for i in range(3)]
        broken = P.words(1)

        def model(stage, prompt, max_tokens=None, **kw):
            if broken in prompt:
                raise RuntimeError("timeout")
            return json.dumps([{"v": 1, "talk_type": "news", "quote": "OpenAI released", "niche": "ai_tools"},
                               {"v": 2, "talk_type": "news", "quote": "OpenAI released", "niche": "ai_tools"}])

        with store(reels) as db:
            items = items_of(db)
            with mock.patch.object(llm, "chat", model):
                report = T.run(db, T.queue(db, items, NOW), batch=1, log=lambda *a: None)
            stored = sorted(x[0] for x in db.execute("SELECT item_id FROM talk_types"))
            self.assertEqual([it["id"] for it, _ in T.queue(db, items, NOW)], [broken])
        self.assertEqual(stored, sorted((P.words(0), P.words(2))), "position 2 was not asked for in a batch of one")
        self.assertTrue(report["problems"])

    def test_sort_new_videos_then_ask_for_them(self):
        now = time.time()
        with store([news("n1", "a", answered=False), news("n2", "b", answered=False)], now=now) as db:
            reply = json.dumps([{"v": i, "talk_type": "news", "quote": "OpenAI released", "niche": "ai_tools"} for i in (1, 2)])
            with mock.patch.object(llm, "chat", lambda *a, **k: reply):
                code, _ = cli(T.label_cli, [])
            self.assertEqual(code, 0)
            with offline():
                code, out = cli(T.pick_cli, ["--talk-type", "news", "--niche", "ai_tools", "--platform", "all", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(sorted(ids(json.loads(out))), ["n1", "n2"])

    def test_the_program_as_it_is_run(self):
        with store([news("n1", "a")], now=time.time()) as db:
            path = D.DB_PATH
            db.commit()
            env = _safe_env.subproc_env({"OCR_DB": path})

            def run(*argv):
                return subprocess.run([sys.executable, "-m", "researcher", "pick", *argv], cwd=_safe_env.ROOT, env=env,
                                      capture_output=True, text=True, timeout=120)

            good, nothing, bad = run("--talk-type", "news", "--json"), run("--talk-type", "camera", "--json"), run("--talk-type", "rumour")
            gone = os.path.join(os.path.dirname(path), "gone.sqlite")
            env["OCR_DB"] = gone
            missing = run("--talk-type", "news", "--json")
            made = os.path.exists(gone)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(ids(json.loads(good.stdout)), ["n1"])
        self.assertEqual(nothing.returncode, 0, nothing.stderr)
        self.assertEqual(json.loads(nothing.stdout)["status"], "not_enough_evidence")
        self.assertEqual((bad.returncode, bad.stdout), (2, ""))
        self.assertEqual((missing.returncode, missing.stdout, made), (1, "", False), missing.stderr)


if __name__ == "__main__":
    unittest.main()
