"""Sound habits tests, written from docs/INVARIANTS.md (SD1 to SD8, MCP1, MCP6), docs/MCP.md, README.md and
the public contract of researcher/sound_habits.py only."""
from __future__ import annotations

from tests import _safe_env

import calendar
import contextlib
import datetime as dt
import decimal
import io
import json
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from unittest import mock

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from researcher import db as D, edit_styles as E, mcp_server as M, sound_habits as S
from tests import _page as P

NOW, DAY = P.NOW, 86400  # 2026-12-22 12:00:00 UTC
TODAY = dt.date(2026, 12, 22)
NAMES = {"whoosh": ("fast whoosh", "swoosh"), "riser": ("tension riser",), "pop": ("bubble pop",),
         "chime": ("bell ding",), "click": ("mouse click",), "boom": ("deep bass boom",), "other": ("censor beep",)}
ON = ("speech moment", "drawn_graphic", "full_clip", "screenshot", "cutout")
MISSING = "(no on_kind key)"
NOT_KNOWN = (MISSING, None, "", "hologram", "nothing", 7, True, ["cutout"], {"on": "cutout"})
FEELINGS = ("playful", "tense", "crisp")
NAN = float("nan")
HUGE = 10**400  # a whole number that no float can hold

REAL_CONNECT = D.connect


def quick_connect(*args, **kwargs):
    db = REAL_CONNECT(*args, **kwargs)
    db.execute("PRAGMA synchronous=OFF")
    return db


QUICK = mock.patch.object(D, "connect", quick_connect)


def setUpModule():
    QUICK.start()


def tearDownModule():
    QUICK.stop()


def prop(n):
    return settings(max_examples=n, derandomize=True, deadline=None, database=None,
                    suppress_health_check=list(HealthCheck))


# Building the two input lists

def midnight(day: dt.date) -> int:
    return calendar.timegm(day.timetuple())


def fx(kind, start, on="cutout", db=-8.0, feeling="playful", name=None):
    e = {"kind": "effect", "name": name or NAMES[kind][0], "start_s": start, "on_kind": on, "feeling": feeling,
         "level_db_vs_voice": db}
    if on == MISSING:
        del e["on_kind"]
    return e


def reel(code, creator, ago, effects=(), *, length=30.0, music=True, music_db=-13.0, memes=0):
    """One reel as it stands in the two files, posted `ago` days before 2026-12-22."""
    row = {"reel": code, "creator": creator, "posted": (TODAY - dt.timedelta(days=ago)).isoformat()}
    events = list(effects) + ([{"kind": "meme", "name": "a meme", "start_s": 1.0} for _ in range(memes)]
                              if isinstance(memes, int) else list(memes))
    ev = {"reel": code, "length_s": length, "music": music, "music_db_vs_voice": music_db, "events": events}
    return row, ev


def take(pairs):
    return S.take_in([p[0] for p in pairs], [p[1] for p in pairs])


def measured(v):
    """A finite number. 10**400 is not one that can be measured with."""
    return not isinstance(v, bool) and isinstance(v, (int, float)) and -1e300 < v < 1e300


def tenth_down(v):
    return float(decimal.Decimal(repr(float(v))).quantize(decimal.Decimal("0.1"), rounding=decimal.ROUND_DOWN))


def age(pair, now):
    return (now - midnight(dt.date.fromisoformat(pair[0]["posted"]))) / DAY


def recent(pairs, now):
    return [p for p in pairs if 0 <= age(p, now) <= 21]


def kept(pair):
    return [e for e in pair[1]["events"] if e["kind"] == "effect" and 0 <= e["start_s"] <= pair[1]["length_s"]]


def kind_of_effect(e):
    return next(k for k, names in NAMES.items() if e["name"] in names)


def uses(pairs):
    """kind -> [(pair, effect)] over the given reels."""
    out = {}
    for p in pairs:
        for e in kept(p):
            out.setdefault(kind_of_effect(e), []).append((p, e))
    return out


def enough(s):
    return len(s) >= 10 and len({p[0]["creator"] for p in s}) >= 5


def listed(s):
    return {k for k, u in uses(s).items()
            if k != "other" and len({p[0]["reel"] for p, _ in u}) >= 3 and len({p[0]["creator"] for p, _ in u}) >= 3}


# Strategies

LENGTHS = st.sampled_from((12.0, 30.04, 58.18, 90.0))
MEMES = st.lists(st.sampled_from(({"kind": "meme", "name": "a meme", "start_s": 1.0}, {"kind": "meme", "start_s": 500.0},
                                  {"kind": "meme"}, {"kind": "meme", "start_s": -1.0})), max_size=2)
LEVELS = st.one_of(st.none(), st.sampled_from((NAN, HUGE, "loud", True, -8.0, -8.4, -9.0, -20.0, 0.0, 3.0)),
                   st.integers(-400, 100).map(lambda n: n / 10))
AGES = st.one_of(st.integers(0, 3), st.integers(4, 20), st.sampled_from((3, 14, 15, 20, 21, 22, -1, 40)))
CLOCK = st.sampled_from((0, 1, 43200, 86399))  # seconds after midnight of 2026-12-22


@st.composite
def effects_for(draw, length, most=4):
    out = []
    for _ in range(draw(st.integers(0, most))):
        kind = draw(st.sampled_from(("whoosh", "whoosh", "pop", "pop", "riser", "chime", "click", "boom", "other")))
        start = draw(st.one_of(st.sampled_from((0.0, length, 1.5, 1.59, length / 2, -0.1, length + 0.1, HUGE)),
                               st.integers(0, int(length * 100)).map(lambda n: n / 100)))
        out.append(fx(kind, start, draw(st.one_of(st.sampled_from(ON), st.sampled_from(ON), st.sampled_from(NOT_KNOWN))), draw(LEVELS), draw(st.sampled_from(FEELINGS)),
                      draw(st.sampled_from(NAMES[kind]))))
    return out


@st.composite
def corpora(draw, ages=AGES, sizes=(3, 9, 10, 11, 12, 14, 18)):
    n = draw(st.sampled_from(sizes))
    people = draw(st.sampled_from((4, 5, 6, 7)))
    start = draw(st.integers(0, 6))
    out = []
    for i in range(n):
        length = draw(LENGTHS)
        music = draw(st.booleans())
        out.append(reel(f"CODE{i:03d}", f"maker{(i + start) % people}", draw(ages), draw(effects_for(length)),
                        length=length, music=music, music_db=draw(LEVELS) if music else None,
                        memes=draw(MEMES)))
    return out


JUNK = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(-5, 10**12), st.sampled_from((HUGE, -HUGE)),
              st.floats(allow_nan=True, allow_infinity=True),
              st.text(max_size=8), st.sampled_from(("effect", "meme", "CODE000", "2026-12-20", "whoosh", "music"))),
    lambda c: st.one_of(st.lists(c, max_size=3), st.dictionaries(st.text(max_size=6), c, max_size=3)), max_leaves=6)


# SD1

GOOD_CODES = ("abcde", "A1_-zZ9012345678901x"[:20], "Dd5H0A1Tn10", "CoDe_2", "CoDe-3", "1234567", "zzzzzzzz", "Qq_Qq_Qq")
BAD_CODES = ("abcd", "x" * 21, "has space", "a/b/cde", "", None, 12345678, ["abcde"])
GOOD_DAYS = ("2026-12-20", "2026-12-01", "2025-02-28")
BAD_DAYS = ("2026-02-30", "2026-13-01", "soon", "", None, 20261220, ["2026-12-20"])
GOOD_WHO = ("ana", "ben.c")
BAD_WHO = ("", None, ["ana"], {"name": "ana"}, 7)
GOOD_LEN = (30, 58.18, 0.5)
BAD_LEN = (0, -3, None, "30", NAN, float("inf"), HUGE, -HUGE, [30])


def mostly(good, bad):
    return st.one_of(st.sampled_from(good), st.sampled_from(good), st.sampled_from(good), st.sampled_from(bad))


EFFECT_ROW = st.one_of(
    st.fixed_dictionaries(
        {"kind": st.sampled_from(("effect", "effect", "effect", "meme", "music", "zoom", None, ["effect"])),
         "name": st.one_of(st.sampled_from(("bubble pop", "swoosh", "censor beep")), JUNK),
         "start_s": st.one_of(st.sampled_from((0, 30, 58.18, 0.5, -0.01, 30.01, 58.19, 2.0, HUGE, -HUGE, "1.0", None, NAN, [1])),),
         "level_db_vs_voice": st.sampled_from((-9.0, None, NAN, HUGE, -HUGE, float("inf"), "x", [1]))},
        optional={"on_kind": JUNK, "feeling": JUNK}),
    JUNK)


@st.composite
def messy(draw):
    reels, events = [], []
    for _ in range(draw(st.integers(1, 4))):
        code = draw(mostly(GOOD_CODES, BAD_CODES))
        for _ in range(draw(st.sampled_from((1, 1, 1, 2, 0)))):
            row = {"reel": code, "creator": draw(mostly(GOOD_WHO, BAD_WHO)), "posted": draw(mostly(GOOD_DAYS, BAD_DAYS))}
            if draw(st.integers(0, 9)) == 0:
                del row[draw(st.sampled_from(sorted(row)))]
            reels.append(row)
        for _ in range(draw(st.sampled_from((1, 1, 1, 2, 0)))):
            row = {"reel": code, "length_s": draw(mostly(GOOD_LEN, BAD_LEN)), "music": draw(st.one_of(st.booleans(), JUNK)),
                   "music_db_vs_voice": draw(st.one_of(st.just(-12.0), JUNK)),
                   "events": draw(st.one_of(st.lists(EFFECT_ROW, max_size=5), st.lists(EFFECT_ROW, max_size=5), JUNK))}
            if draw(st.integers(0, 9)) == 0:
                del row[draw(st.sampled_from(sorted(row)))]
            events.append(row)
    reels += draw(st.lists(JUNK, max_size=2))
    events += draw(st.lists(JUNK, max_size=2))
    return reels, events


def is_code(c):
    return isinstance(c, str) and re.fullmatch(r"[A-Za-z0-9_-]{5,20}", c) is not None


def good_reel(r):
    return isinstance(r.get("creator"), str) and r.get("creator") != "" and r.get("posted") in GOOD_DAYS


def good_event(e):
    return measured(e.get("length_s")) and e["length_s"] > 0


class Rules(unittest.TestCase):
    def covered(self, met, *names):
        for name in names:
            self.assertGreater(met[name], 0, f"{name} never happened: {dict(met)}")

    def test_SD1_join(self):
        met = Counter()

        @prop(250)
        @given(doc=messy())
        @example(doc=([{"reel": "abcde", "creator": "ana", "posted": "2026-12-20"}],
                      [{"reel": "abcde", "length_s": 58.18, "events": [
                          {"kind": "effect", "name": "swoosh", "start_s": t} for t in (0, 58.18, 58.19, -0.01, HUGE)]
                          + [{"kind": "effect", "name": "swoosh", "start_s": 2, "level_db_vs_voice": HUGE}]}]))
        @example(doc=([{"reel": "abcde", "creator": "ana", "posted": "2026-12-20"},
                       {"reel": "abcde", "creator": 7, "posted": "2026-12-20"},
                       {"reel": "CoDe_2", "creator": 7, "posted": "2026-12-20"},
                       {"reel": "CoDe_2", "creator": "ben.c", "posted": "2026-12-01"}],
                      [{"reel": "abcde", "length_s": 30}, {"reel": "CoDe_2", "length_s": HUGE},
                       {"reel": "CoDe_2", "length_s": 30}]))
        # the last row of a code has the length that cannot be measured, so that case never depends on luck
        @example(doc=([{"reel": "CoDe_2", "creator": "ben.c", "posted": "2026-12-20"}],
                      [{"reel": "CoDe_2", "length_s": 30}, {"reel": "CoDe_2", "length_s": HUGE}]))
        def check(doc):
            reels, events = doc
            rows = S.take_in(reels, events)  # no shape of a row raises
            json.dumps(rows, allow_nan=False)
            got = [r["id"] for r in rows]
            self.assertEqual(len(got), len(set(got)), "a code is there once")
            last_reel = {r["reel"]: r for r in reels if isinstance(r, dict) and is_code(r.get("reel"))}
            last_event = {e["reel"]: e for e in events if isinstance(e, dict) and is_code(e.get("reel"))}
            want_ids = {"ig:" + c for c in set(last_reel) & set(last_event)
                        if good_reel(last_reel[c]) and good_event(last_event[c])}
            self.assertEqual(set(got), want_ids)
            for code in set(last_reel) & set(last_event):
                a = [r for r in reels if isinstance(r, dict) and r.get("reel") == code]
                b = [e for e in events if isinstance(e, dict) and e.get("reel") == code]
                now_in = "ig:" + code in want_ids
                met["duplicate code"] += len(a) > 1 or len(b) > 1
                met["the last row spoils"] += not now_in and any(map(good_reel, a)) and any(map(good_event, b))
                met["the last row saves"] += now_in and not (all(map(good_reel, a)) and all(map(good_event, b)))
                met["creator not text"] += not isinstance(last_reel[code].get("creator"), (str, type(None)))
                met["huge length"] += last_event[code].get("length_s") == HUGE
            met["in one list only"] += bool(set(last_reel) ^ set(last_event))
            met["a reel taken in"] += bool(got)
            for row in rows:
                code = row["id"][3:]
                self.assertTrue(row["url"].startswith("https://www.instagram.com/"), row["url"])
                self.assertIn(code, row["url"])
                a, b = last_reel[code], last_event[code]
                self.assertEqual(row["author"], a["creator"])
                self.assertEqual(row["published_at"], midnight(dt.date.fromisoformat(a["posted"])))
                self.assertEqual(row["seconds"], b["length_s"])
                raw = b.get("events") if isinstance(b.get("events"), list) else []
                want = [e for e in raw if isinstance(e, dict) and e.get("kind") == "effect"
                        and measured(e.get("start_s")) and 0 <= e["start_s"] <= b["length_s"]]
                self.assertEqual(sorted(x["at"] for x in row["effects"]), sorted(e["start_s"] for e in want))
                self.assertEqual(sorted(repr(x["db"] if x["db"] is None else float(x["db"])) for x in row["effects"]),
                                 sorted(repr(float(e["level_db_vs_voice"]) if measured(e.get("level_db_vs_voice")) else None)
                                        for e in want))
                met["effect at 0"] += any(e["start_s"] == 0 for e in want)
                met["effect at the length"] += any(e["start_s"] == b["length_s"] for e in want)
                met["effect outside"] += any(isinstance(e, dict) and e.get("kind") == "effect" and measured(e.get("start_s"))
                                             and not 0 <= e["start_s"] <= b["length_s"] for e in raw)
                met["events not a list"] += not isinstance(b.get("events"), list)
                met["huge start"] += any(isinstance(e, dict) and e.get("start_s") == HUGE for e in raw)
                met["huge level"] += any(e.get("level_db_vs_voice") == HUGE for e in want)

        check()
        self.covered(met, "duplicate code", "the last row spoils", "the last row saves", "creator not text", "huge length",
                     "huge start", "huge level", "in one list only", "a reel taken in", "effect at 0",
                     "effect at the length", "effect outside", "events not a list")

    def test_SD2_recent_only(self):
        met = Counter()

        @prop(200)
        @given(pairs=corpora(), extra=corpora(ages=st.sampled_from((-30, -1, 22, 23, 60))), clock=CLOCK,
               days=st.sampled_from((3, 7, 14, 21, 30)), rng=st.randoms(use_true_random=False))
        def check(pairs, extra, clock, days, rng):
            now = midnight(TODAY) + clock
            extra = [({**a, "reel": "X" + a["reel"]}, {**b, "reel": "X" + b["reel"]}) for a, b in extra
                     if not 0 <= age((a, b), now) <= 21]
            inside = recent(pairs, now)
            whole = S.summary(take(pairs), now_ts=now, days=days)
            self.assertEqual(whole, S.summary(take(inside), now_ts=now, days=days), "removing old reels changed it")
            self.assertEqual(whole, S.summary(take(pairs + extra), now_ts=now, days=days), "adding old reels changed it")
            mixed = list(pairs)
            rng.shuffle(mixed)
            self.assertEqual(whole, S.summary(take(mixed), now_ts=now, days=days), "the order of the rows changed it")
            met["exactly 21 days"] += any(age(p, now) == 21 for p in pairs)
            met["just over 21 days"] += any(21 < age(p, now) < 21.001 for p in pairs)
            met["a future day"] += any(age(p, now) < 0 for p in pairs + extra)
            if whole is None:
                return
            self.assertEqual(whole["reels"], len(inside))
            ages = [age(p, now) for p in inside]
            self.assertLess(abs(whole["newest_days"] - min(ages)), 1)
            self.assertLess(abs(whole["oldest_days"] - max(ages)), 1)
            self.assertLessEqual(whole["oldest_days"], 21)
            for k in whole["kinds"]:
                for x in k["examples"]:
                    self.assertGreaterEqual(x["age_days"], 0)
                    self.assertLessEqual(x["age_days"], min(days, 21))
                    met["an example"] += 1
                    met["an old reel kept from the examples"] += any(age(p, now) > days for p, _ in uses(inside)[k["kind"]])

        check()
        self.covered(met, "exactly 21 days", "just over 21 days", "a future day", "an example",
                     "an old reel kept from the examples")

    def test_SD3_enough(self):
        met = Counter()

        @prop(200)
        @given(n=st.sampled_from((9, 10, 11)), people=st.sampled_from((4, 5, 6)), old=st.integers(0, 3),
               reels_of=st.sampled_from((2, 3, 4)), authors_of=st.sampled_from((2, 3, 4)),
               kind=st.sampled_from(("whoosh", "riser", "pop", "chime", "click", "boom", "other")),
               ago=st.sampled_from((0, 5, 21)))
        @example(n=10, people=5, old=0, reels_of=4, authors_of=4, kind="other", ago=0)
        def check(n, people, old, reels_of, authors_of, kind, ago):
            authors_of = min(authors_of, reels_of, people)
            pairs, left = [], reels_of
            for i in range(n):
                who = i % people
                has = left > 0 and who < authors_of
                left -= has
                pairs.append(reel(f"CODE{i:03d}", f"maker{who}", ago if i == 0 else 1, [fx(kind, 2.0)] * 2 if has else []))
            pairs += [reel(f"OLD{i:03d}", f"old{i}", 22, [fx(kind, 2.0)]) for i in range(old)]
            now = midnight(TODAY)
            s, got = recent(pairs, now), S.summary(take(pairs), now_ts=now)
            self.assertEqual(got is None, not enough(s), f"{len(s)} reels of {people}")
            met["9 reels"] += len(s) == 9
            met["10 reels"] += len(s) == 10
            met["4 creators"] += people == 4
            met["5 creators"] += people == 5
            met["old reels that must not fill up"] += len(s) == 9 and old > 0
            if got is None:
                return
            self.assertEqual({k["kind"] for k in got["kinds"]}, listed(s))
            n_r = len({p[0]["reel"] for p, _ in uses(s)[kind]})
            n_c = len({p[0]["creator"] for p, _ in uses(s)[kind]})
            met["2 reels"] += n_r == 2
            met["3 reels of 2 creators"] += n_r == 3 and n_c == 2
            met["3 reels of 3 creators"] += n_r == 3 and n_c == 3 and kind != "other"
            met["other often"] += kind == "other" and n_c >= 3

        check()
        self.covered(met, "9 reels", "10 reels", "4 creators", "5 creators", "old reels that must not fill up",
                     "2 reels", "3 reels of 2 creators", "3 reels of 3 creators", "other often")

    def test_SD4_counts(self):
        met = Counter()

        @prop(200)
        @given(pairs=corpora(ages=st.one_of(st.integers(0, 20), st.integers(0, 20), st.integers(0, 20), st.sampled_from((21, 22, -1))),
                             sizes=(10, 12, 14, 18)), clock=CLOCK)
        @example(pairs=[reel(f"CODE{i:03d}", f"maker{i % 5}", 1, [fx("chime", 1.0, on) for on in NOT_KNOWN]) for i in range(10)],
                 clock=0)
        def check(pairs, clock):
            now = midnight(TODAY) + clock
            s = recent(pairs, now)
            got = S.summary(take(pairs), now_ts=now)
            self.assertEqual(got is None, not enough(s))
            if got is None:
                return
            met["a summary"] += 1
            self.assertEqual(got["platform"], "instagram")
            self.assertEqual((got["reels"], got["creators"]), (len(s), len({p[0]["creator"] for p in s})))
            self.assertEqual(got["music"]["reels"], sum(1 for p in s if p[1]["music"]))
            self.assertEqual(got["effects"]["reels"], sum(1 for p in s if kept(p)))
            rate = statistics.median(60 * len(kept(p)) / p[1]["length_s"] for p in s)
            self.assertAlmostEqual(got["effects"]["per_minute"], rate, delta=0.0501)
            met["a reel without an effect"] += any(not kept(p) for p in s)
            memes = [sum(1 for e in p[1]["events"] if e["kind"] == "meme") for p in s]
            met["a reel with two memes"] += any(m > 1 for m in memes)
            met["a meme without a time in the reel"] += any(e["kind"] == "meme" and not 0 <= e.get("start_s", -9) <= p[1]["length_s"]
                                                          for p in s for e in p[1]["events"])
            met["a meme outside the 21 days"] += any(e["kind"] == "meme" for p in pairs if p not in s for e in p[1]["events"])
            self.assertEqual(got["meme_pictures"], {"times": sum(memes), "reels": sum(1 for m in memes if m)})
            u = uses(s)
            self.assertEqual({k["kind"] for k in got["kinds"]}, listed(s))
            order = [(-k["times"], k["kind"]) for k in got["kinds"]]
            self.assertEqual(order, sorted(order))
            met["a tie between kinds"] += len({o[0] for o in order}) < len(order)
            for k in got["kinds"]:
                mine = u[k["kind"]]
                self.assertEqual(k["times"], len(mine))
                self.assertEqual(k["reels"], len({p[0]["reel"] for p, _ in mine}))
                self.assertEqual(k["creators"], len({p[0]["creator"] for p, _ in mine}))
                self.assertTrue(k["creators"] <= k["reels"] <= k["times"])
                known = [e["on_kind"] for _, e in mine if e.get("on_kind") in ON]
                counts = sorted(Counter(known).values(), reverse=True)
                for _, e in mine:
                    on = e.get("on_kind", MISSING)
                    if on not in ON:
                        met["on_kind " + ("missing" if on == MISSING else "unknown text" if isinstance(on, str)
                                          else "of a wrong type")] += 1
                met["a kind with no known on_kind"] += not known
                self.assertEqual([x["times"] for x in k["used_on"]], counts[:3])
                self.assertEqual(len({x["on"] for x in k["used_on"]}), len(k["used_on"]))
                self.assertLessEqual(sum(x["times"] for x in k["used_on"]), k["times"])
                self.assertLessEqual(set(k["feeling"] or []), {e["feeling"] for _, e in mine})
                met["more than 3 things"] += len(counts) > 3

        check()
        self.covered(met, "a summary", "a reel without an effect", "a tie between kinds", "more than 3 things",
                     "on_kind missing", "on_kind unknown text",
                     "on_kind of a wrong type", "a kind with no known on_kind", "a reel with two memes", "a meme without a time in the reel", "a meme outside the 21 days")

    def test_SD5_level(self):
        met = Counter()
        level = st.one_of(st.sampled_from((None, NAN, HUGE, -HUGE, float("inf"), "quiet", True, [-3], -8.0, -8.5, -9.0, 0.0, 2.0)),
                          st.integers(-400, 100).map(lambda n: n / 10))

        @prop(200)
        @given(data=st.data(), mode=st.sampled_from(("mixed", "mixed", "none measured")))
        def check(data, mode):
            draw = st.sampled_from((None, NAN, HUGE, "quiet", True)) if mode == "none measured" else level
            pairs = [reel(f"CODE{i:03d}", f"maker{i % 5}", 1, [fx("pop", 2.0, db=data.draw(draw))],
                          music_db=data.draw(draw)) for i in range(10)]
            got = S.summary(take(pairs), now_ts=NOW)
            json.dumps(got, allow_nan=False)
            for name, shown, raw in (("effect", got["kinds"][0]["db_under_voice"], [kept(p)[0]["level_db_vs_voice"] for p in pairs]),
                                     ("music", got["music"]["db_under_voice"], [p[1]["music_db_vs_voice"] for p in pairs])):
                nums = [v for v in raw if measured(v)]
                if not nums:
                    self.assertIsNone(shown, f"{name}: {raw}")
                    met["nothing measured " + name] += 1
                    continue
                self.assertEqual(shown, int(shown), "whole dB")
                self.assertLessEqual(abs(shown + statistics.median(nums)), 0.5 + 1e-9, f"{name}: {raw}")
                met["some unmeasured " + name] += len(nums) < len(raw)
                met["louder than the voice " + name] += statistics.median(nums) > 0.5

        check()
        self.covered(met, "nothing measured effect", "nothing measured music", "some unmeasured effect",
                     "some unmeasured music", "louder than the voice effect")

    def test_SD6_examples(self):
        met = Counter()

        @prop(200)
        @given(pairs=corpora(ages=st.one_of(st.integers(0, 20), st.sampled_from((0, 1, 21)))), clock=CLOCK,
               days=st.sampled_from((3, 7, 14, 21)))
        @example(pairs=[reel(f"CODE{i:03d}", f"maker{i % 5}", i // 2, [fx("pop", 58.18)], length=58.18) for i in range(10)],
                 clock=0, days=14)
        def check(pairs, clock, days):
            now = midnight(TODAY) + clock
            got = S.summary(take(pairs), now_ts=now, days=days)
            if got is None:
                return
            by_code = {p[0]["reel"]: p for p in pairs}
            urls = {r["id"]: r["url"] for r in take(pairs)}
            for k in got["kinds"]:
                xs = k["examples"]
                self.assertLessEqual(len(xs), 2)
                self.assertEqual(len({x["creator"] for x in xs}), len(xs), "different creators")
                self.assertEqual([x["age_days"] for x in xs], sorted(x["age_days"] for x in xs), "newest first")
                for x in xs:
                    pair = by_code[x["id"][3:]]
                    self.assertEqual(x["url"], urls[x["id"]])
                    self.assertTrue(x["url"].startswith("https://www.instagram.com/"))
                    self.assertIn(pair[0]["reel"], x["url"])
                    self.assertEqual((x["creator"], x["platform"]), (pair[0]["creator"], "instagram"))
                    self.assertLess(abs(x["age_days"] - age(pair, now)), 1)
                    self.assertLessEqual(x["age_days"], days)
                    self.assertTrue(0 <= x["at_second"] <= pair[1]["length_s"], x)
                    at = [e["start_s"] for e in kept(pair) if kind_of_effect(e) == k["kind"]]
                    self.assertTrue(any(abs(x["at_second"] - tenth_down(v)) < 1e-9 for v in at), f"{x} is not cut down from {at}")
                    met["cut down, not rounded"] += all(round(v, 1) != tenth_down(v) for v in at)
                    met["at 0"] += x["at_second"] == 0
                    met["at the length"] += pair[1]["length_s"] in at
                fresh = {p[0]["creator"] for p, _ in uses(recent(pairs, now))[k["kind"]] if age(p, now) <= days}
                met["two"] += len(xs) == 2
                met["none in the window"] += not fresh
                if fresh:
                    newest = min(age(p, now) for p, _ in uses(recent(pairs, now))[k["kind"]])
                    self.assertTrue(xs, "a reel inside the window has this kind and no example is given")
                    self.assertLess(abs(xs[0]["age_days"] - newest), 0.05)

        check()
        self.covered(met, "at 0", "at the length", "cut down, not rounded", "two", "none in the window")


# The file and the MCP answer

def write_folder(folder, reels_text, events_text):
    os.makedirs(folder, exist_ok=True)
    for name, text in (("reels.jsonl", reels_text), ("events.jsonl", events_text)):
        if text is not None:
            with open(os.path.join(folder, name), "w", encoding="utf8") as fh:
                fh.write(text)


def lines(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def run_cli(folder, out):
    """(exit code, what it printed)"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            code = S.cli([folder, "--out-dir", out])
        except SystemExit as ex:
            code = ex.code
    return code, buf.getvalue()


def read(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except FileNotFoundError:
        return None


def page_files(out, now=NOW):
    os.makedirs(out, exist_ok=True)
    windows = {str(d): {"formats": P.formats_doc([], days=d, now=now), "edit_styles": P.edit_doc([], [], days=d, now=now),
                        "videos": P.pack([], days=d, now=now)} for d in P.PRESETS}
    with open(os.path.join(out, "windows.json"), "w", encoding="utf8") as fh:
        json.dump({"schema": "windows/1", "generated_at": now, "windows": windows}, fh)


@contextlib.contextmanager
def world():
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "out")
        page_files(out)
        with mock.patch.object(D, "DB_PATH", os.path.join(td, "store", "s.sqlite")):
            yield td, out


def ask(out, **args):
    """The real server, one tools/call line in, the reply out: (structured, text)."""
    msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "how_to_edit", "arguments": args}}
    buf = io.BytesIO()
    M.serve(M.Research(out, lambda: NOW), [(json.dumps(msg) + "\n").encode()], buf)
    reply = json.loads(buf.getvalue().decode("utf8").strip(), parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    result = reply["result"]
    assert not result.get("isError"), result
    return result["structuredContent"], result["content"][0]["text"]


# A set that a person can check by hand. Now is 2026-12-22 12:00 UTC.
# 12 recent reels of 6 creators (2 each), all 30 s long. Reel i has creator i % 6 and is i days old.
# whoosh: reels 0 to 5 (6 creators), twice in reel 0: 7 times. On: cutout 5, screenshot 2. Levels -8 (6 times) and one unmeasured.
# pop: reels 1, 2, 3 (3 creators), 3 times, level never measured.
# riser: reels 0, 6 (one creator) and 1: 3 reels of 2 creators, not listed. censor beep: in every reel, "other", not listed.
# effects per reel: 0: 4, 1: 4, 2: 3, 3: 3, 4: 2, 5: 2, 6: 2, 7 to 11: 1. Sorted 1 1 1 1 1 2 2 2 3 3 4 4, median 2, so 4 a minute.
# music: reels 0 to 8 (9 reels), levels -12, -13, -14 three times each, middle -13. Meme: one in reel 2, two in reel 3.
# Reel OLD is 40 days old, has everything and must not count.
def hand_set():
    pairs = []
    for i in range(12):
        ef = [fx("other", 5.0, "speech moment")]
        if i < 6:
            ef.append(fx("whoosh", 1.5, "screenshot" if i == 5 else "cutout", -8.0, "fast"))
        if i == 0:
            ef.append(fx("whoosh", 30.0, "screenshot", None, "fast"))
        if i in (1, 2, 3):
            ef.append(fx("pop", 0.0, "drawn_graphic", None, "playful"))
        if i in (0, 1, 6):
            ef.append(fx("riser", 10.0))
        pairs.append(reel(f"HandReel{i:02d}", f"creator{i % 6}", i, ef, music=i < 9,
                          music_db=(-12.0, -13.0, -14.0)[i % 3] if i < 9 else None, memes={2: 1, 3: 2}.get(i, 0)))
    pairs.append(reel("OldReel999", "oldtimer", 40, [fx("boom", 1.0)] * 9, memes=7, music_db=-1.0))
    return pairs


def take_into(folder_parent, out, pairs):
    folder = os.path.join(folder_parent, "measured")
    write_folder(folder, lines([p[0] for p in pairs]), lines([p[1] for p in pairs]))
    code, said = run_cli(folder, out)
    assert code == 0, (code, said)
    return os.path.join(out, "sounds.json")


SPOKEN = ("talking_head_selfie", "interview")


class RulesOfTheAnswer(unittest.TestCase):
    covered = Rules.covered

    def test_SD7_where(self):
        met = Counter()
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, "made")
            good = read(take_into(td, out, hand_set()))
            few = read(take_into(td, os.path.join(td, "few"), hand_set()[:9]))
        doc = json.loads(good)
        rows_key = next(k for k, v in doc.items() if isinstance(v, list))
        row_keys = sorted(doc[rows_key][0])
        effect_keys = sorted(next(r for r in doc[rows_key] if r["effects"])["effects"][0])
        small = st.sampled_from((None, True, 0, -1, HUGE, -HUGE, "x", "", [], ["x"], {}, {"a": 1}, [None], 1.5))

        @st.composite
        def files(draw):
            state = draw(st.sampled_from(("good", "good", "good", "missing", "few", "not json", "wrong schema",
                                          "wrong rows", "one field", "one field", "one effect field", "one effect field",
                                          "a directory")))
            if state == "good":
                return state, good
            if state == "few":
                return state, few
            if state in ("missing", "a directory"):
                return state, None
            if state == "not json":
                return state, draw(st.sampled_from((b"", b"{", good[:len(good) // 2], b"\xff\xfe\x00", b"hello")))
            if state == "wrong schema":
                return state, json.dumps(draw(st.sampled_from(({**doc, "schema": "sound-habits/2"}, {rows_key: doc[rows_key]},
                                                                [], None, 3, "x", doc[rows_key])))).encode()
            if state == "wrong rows":
                return state, json.dumps({**doc, rows_key: draw(st.sampled_from((None, 4, "x", {}, {"a": 1}, [1, 2, 3], [None] * 12,
                                                                                ["x"] * 12, [[]] * 12, [{}] * 12)))}).encode()
            bad = json.loads(good)
            value = draw(small)
            if state == "one field":
                key = draw(st.sampled_from(row_keys))
                target = bad[rows_key][:draw(st.sampled_from((1, 13)))]
            else:
                key = draw(st.sampled_from(effect_keys))
                target = [e for r in bad[rows_key] for e in r["effects"]][:draw(st.sampled_from((1, 99)))]
            gone = draw(st.booleans())
            for row in target:
                if gone:
                    row.pop(key, None)
                else:
                    row[key] = value
            return state, json.dumps(bad).encode()

        with world() as (_, out):
            path = os.path.join(out, "sounds.json")

            @prop(260)
            @given(file=files(), platform=st.sampled_from((None, "instagram", "instagram", "all", "tiktok", "youtube")),
                   footage=st.sampled_from((None,) + tuple(E.FOOTAGE_TYPES) + SPOKEN * 3),
                   about=st.sampled_from((None, "something", "a podcast with a guest")),
                   speech=st.sampled_from((None, True, False)), days=st.sampled_from((None, 3, 7, 14, 21)))
            @example(file=("good", good), platform=None, footage="screen_demo", about=None, speech=True, days=None)
            def check(file, platform, footage, about, speech, days):
                state, content = file
                if os.path.isdir(path):
                    os.rmdir(path)
                elif os.path.exists(path):
                    os.remove(path)
                if state == "a directory":
                    os.mkdir(path)
                elif content is not None:
                    with open(path, "wb") as fh:
                        fh.write(content)
                args = {k: v for k, v in (("platform", platform), ("footage", footage), ("about", about),
                                          ("has_speech", speech), ("days", days)) if v is not None}
                why = f"{state} {args} {content[:300] if content and state != 'good' else ''}"
                got, text = ask(out, **args)  # never an error
                known = got["status"] != "need_footage_type"
                if footage is not None:
                    self.assertTrue(known, why)
                spoken = speech if speech is not None else got["footage"] in SPOKEN
                where = platform in (None, "instagram", "all") and spoken and known
                if "sound" in got:
                    self.assertTrue(where, why)
                    self.assertIsInstance(got["sound"], dict, why)
                    self.assertIn("Music:", text)
                    for k in got["sound"]["kinds"]:
                        for x in k["examples"]:
                            self.assertRegex(str(x["url"]), r"^https?://", why)  # MCP6
                            self.assertTrue(0 <= x["age_days"] <= got["days"], why)  # MCP1
                else:
                    self.assertNotIn("Music:", text, why)
                if state == "good":
                    self.assertEqual("sound" in got, where, why)
                elif state in ("missing", "few", "not json", "wrong schema", "wrong rows", "a directory"):
                    self.assertNotIn("sound", got, why)
                met["good and shown " + str(platform)] += "sound" in got and state == "good"
                met["speech true on a silent type"] += speech is True and footage == "screen_demo" and "sound" in got
                met["speech false on a spoken type"] += speech is False and footage in SPOKEN
                met["not given, spoken"] += speech is None and "sound" in got
                met["not given, silent type"] += speech is None and footage == "screen_demo"
                met["type from the words"] += footage is None and known and "sound" in got
                met["no type, speech said"] += not known and speech is True
                met[state] += 1
                met["other platform"] += platform in ("tiktok", "youtube") and spoken and known and state == "good"

            check()
        self.covered(met, "good and shown None", "good and shown instagram", "good and shown all", "speech true on a silent type",
                     "speech false on a spoken type", "not given, spoken", "not given, silent type", "type from the words",
                     "no type, speech said", "missing", "few", "not json", "wrong schema", "wrong rows", "one field",
                     "one effect field", "a directory", "other platform")

    def test_SD8_taking_in(self):
        met = Counter()
        ok = reel("GoodReel01", "ana", 1, [fx("pop", 2.0)])
        spoiled = reel("GoodReel01", "ana", 1, length=0)  # the same code, not valid
        no_length = reel("BadLength1", "ana", 1, length=HUGE)
        no_day = ({"reel": "NoDayReel1", "creator": "ana", "posted": "soon"}, reel("NoDayReel1", "ana", 1)[1])
        no_text = reel("SevenReel1", 7, 1)
        only_reel = (reel("OnlyReels1", "ana", 1)[0], None)
        only_event = (None, reel("OnlyEvent1", "ana", 1)[1])
        clean = st.recursive(st.one_of(st.none(), st.booleans(), st.integers(), st.text(max_size=8)),
                             lambda c: st.one_of(st.lists(c, max_size=3), st.dictionaries(st.text(max_size=3), c, max_size=2)),
                             max_leaves=4)

        with tempfile.TemporaryDirectory() as td:
            n = [0]

            @prop(150)
            @given(picked=st.lists(st.sampled_from((ok, ok, spoiled, no_length, no_day, no_text, only_reel, only_event)), max_size=3),
                   junk=st.lists(clean, max_size=2), before=st.sampled_from((None, b"not json at all", b'{"schema": "old"}')),
                   absent=st.sampled_from(("none", "none", "none", "none", "reels", "events", "folder")),
                   bad=st.sampled_from((None, None, "{ this is not json", "hello", '{"reel": "GoodReel01",', "[1,")),
                   bad_in=st.sampled_from(("reels", "events", "both")), bad_at=st.sampled_from((0, 1, 99)))
            @example(picked=[ok, spoiled], junk=[], before=b"old", absent="none", bad=None, bad_in="reels", bad_at=0)
            @example(picked=[spoiled, ok], junk=[], before=None, absent="none", bad=None, bad_in="reels", bad_at=0)
            def check(picked, junk, before, absent, bad, bad_in, bad_at):
                n[0] += 1
                folder, out = os.path.join(td, f"in{n[0]}"), os.path.join(td, f"out{n[0]}")
                texts = {}
                for i, name in enumerate(("reels", "events")):
                    rows = [json.dumps(p[i]) for p in picked if p[i]] + [json.dumps(j) for j in junk]
                    if bad is not None and bad_in in (name, "both"):
                        rows.insert(bad_at, bad)
                    texts[name] = "".join(r + "\n" for r in rows)
                if absent != "folder":
                    write_folder(folder, None if absent == "reels" else texts["reels"],
                                 None if absent == "events" else texts["events"])
                path = os.path.join(out, "sounds.json")
                if before is not None:
                    os.makedirs(out)
                    with open(path, "wb") as fh:
                        fh.write(before)
                # The last row of each code counts.
                good = False
                last_reel = {p[0]["reel"]: p[0] for p in picked if p[0]}
                last_event = {p[1]["reel"]: p[1] for p in picked if p[1]}
                for c in set(last_reel) & set(last_event):
                    good |= (last_reel[c]["creator"] == "ana" and last_reel[c]["posted"] != "soon"
                             and last_event[c]["length_s"] == 30.0)
                expect = absent == "none" and bad is None and good
                code, said = run_cli(folder, out)
                after = read(path)
                why = f"{[(p[0] or p[1])['reel'] for p in picked]} junk={junk} absent={absent} bad={bad!r} in {bad_in} at {bad_at}: {code} {said}"
                self.assertEqual(code == 0, expect, why)
                if expect:
                    self.assertNotEqual(after, before, why)
                    json.loads(after)
                    met["replaced an old file" if before else "made a new file"] += 1
                else:
                    self.assertEqual(after, before, why)
                    met["nothing, file kept" if before else "nothing, no file"] += 1
                    met["missing " + absent] += 1
                    if absent == "none" and good:
                        met["a bad line beside good rows, " + bad_in] += 1
                if absent == "none" and bad is None and ok in picked and spoiled in picked:
                    met["the last row decides, " + ("in" if good else "out")] += 1

            check()
        self.covered(met, "a bad line beside good rows, reels", "a bad line beside good rows, events",
                     "a bad line beside good rows, both", "replaced an old file", "made a new file", "nothing, file kept",
                     "nothing, no file", "missing reels", "missing events", "missing folder", "missing none",
                     "the last row decides, in", "the last row decides, out")


class Examples(unittest.TestCase):
    maxDiff = None

    def test_kind_of_common_names(self):
        for kind, names in NAMES.items():
            for name in names:
                self.assertEqual(S.kind_of(name), kind, name)
        for name in (None, 5, "", ["x"], {}):
            self.assertEqual(S.kind_of(name), "other", repr(name))

    def check_hand_numbers(self, s):
        self.assertEqual((s["platform"], s["reels"], s["creators"]), ("instagram", 12, 6))
        self.assertEqual(s["music"], {"reels": 9, "db_under_voice": 13})
        self.assertEqual(s["effects"], {"per_minute": 4, "reels": 12})
        self.assertEqual(s["meme_pictures"], {"times": 3, "reels": 2})
        self.assertEqual([k["kind"] for k in s["kinds"]], ["whoosh", "pop"])
        whoosh, pop = s["kinds"]
        self.assertEqual((whoosh["times"], whoosh["reels"], whoosh["creators"], whoosh["db_under_voice"]), (7, 6, 6, 8))
        self.assertEqual([x["times"] for x in whoosh["used_on"]], [5, 2])
        self.assertEqual(whoosh["feeling"], ["fast"])
        self.assertEqual((pop["times"], pop["reels"], pop["creators"], pop["db_under_voice"]), (3, 3, 3, None))
        self.assertEqual([x["times"] for x in pop["used_on"]], [3])
        self.assertEqual([(x["id"], x["creator"]) for x in whoosh["examples"]],
                         [("ig:HandReel00", "creator0"), ("ig:HandReel01", "creator1")])
        self.assertIn(whoosh["examples"][0]["at_second"], (1.5, 30.0))
        self.assertEqual([(x["id"], x["at_second"]) for x in pop["examples"]], [("ig:HandReel01", 0.0), ("ig:HandReel02", 0.0)])
        self.assertTrue(s["note"])

    def test_the_command_and_the_answer(self):
        with world() as (td, out):
            folder = os.path.join(td, "measured")
            pairs = hand_set()
            write_folder(folder, lines([p[0] for p in pairs]), lines([p[1] for p in pairs]))
            run = subprocess.run([sys.executable, "-B", "-m", "researcher", "sounds", folder, "--out-dir", out],
                                 cwd=_safe_env.ROOT, env=_safe_env.subproc_env(), capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.check_hand_numbers(S.stored(out, now_ts=NOW))
            for args in ({"platform": "instagram"}, {}, {"platform": "all"}, {"has_speech": True}):
                got, text = ask(out, footage="talking_head_selfie", **args)
                self.check_hand_numbers(got["sound"])
                for part in ("13 dB under the voice", "4 a minute", "whoosh", "7 times", "pop",
                             "https://www.instagram.com/reel/HandReel00/", "https://www.instagram.com/reel/HandReel02/"):
                    self.assertIn(part, text, args)
                for part in ("riser", "censor beep", "OldReel999"):
                    self.assertNotIn(part, text, args)
            got, _ = ask(out, footage="screen_demo", has_speech=True)
            self.check_hand_numbers(got["sound"])
            for args in ({"footage": "talking_head_selfie", "platform": "tiktok"},
                         {"footage": "talking_head_selfie", "platform": "youtube"},
                         {"footage": "talking_head_selfie", "has_speech": False}, {"footage": "screen_demo"},
                         {"about": "something", "has_speech": True}):
                got, text = ask(out, **args)
                self.assertNotIn("sound", got, args)
                self.assertNotIn("HandReel", text, args)

    def test_a_short_window_limits_the_examples_but_not_the_numbers(self):
        pairs = [reel(f"HandReel{i:02d}", f"creator{i % 5}", 4 + i, [fx("pop", 1.0)]) for i in range(10)]
        three, week = (S.summary(take(pairs), now_ts=NOW, days=d) for d in (3, 7))
        self.assertEqual((three["reels"], three["kinds"][0]["times"], three["kinds"][0]["examples"]), (10, 10, []))
        self.assertEqual([x["id"] for x in week["kinds"][0]["examples"]], ["ig:HandReel00", "ig:HandReel01"])

    def test_an_effect_on_nothing_known_counts_but_is_not_placed(self):
        # 3 pops on a cutout, then one each with no on_kind, an unknown one and a list: 6 times, 3 of them placed.
        ons = ("cutout", "cutout", "cutout", MISSING, "hologram", ["cutout"])
        pairs = [reel(f"HandReel{i:02d}", f"creator{i % 5}", 1, [fx("pop", 1.0, ons[i])] if i < 6 else []) for i in range(10)]
        pop, = S.summary(take(pairs), now_ts=NOW)["kinds"]
        self.assertEqual((pop["times"], pop["reels"]), (6, 6))
        self.assertEqual([x["times"] for x in pop["used_on"]], [3])

    def test_the_second_is_cut_down_to_a_tenth(self):
        pairs = [reel(f"HandReel{i:02d}", f"creator{i % 5}", i, [fx("pop", 58.18 if i == 0 else 2.99)], length=58.18)
                 for i in range(10)]
        got = S.summary(take(pairs), now_ts=NOW)
        self.assertEqual([x["at_second"] for x in got["kinds"][0]["examples"]], [58.1, 2.9])

    def test_missing_and_damaged_files(self):
        with world() as (td, out):
            path = take_into(td, out, hand_set())
            doc = json.loads(read(path))
            self.assertIsNotNone(S.stored(out, now_ts=NOW))
            self.assertIsNone(S.stored(os.path.join(td, "nowhere"), now_ts=NOW))
            key = next(k for k, v in doc.items() if isinstance(v, list))
            rows = doc[key]
            for name, content in (("missing", None), ("not JSON", "{oops"), ("wrong schema", json.dumps({**doc, "schema": "other/1"})),
                                  ("rows are numbers", json.dumps({**doc, key: list(range(12))})),
                                  ("rows are empty objects", json.dumps({**doc, key: [{}] * 12}))):
                if os.path.exists(path):
                    os.remove(path)
                if content is not None:
                    with open(path, "w", encoding="utf8") as fh:
                        fh.write(content)
                self.assertIsNone(S.stored(out, now_ts=NOW), name)
                got, _ = ask(out, footage="talking_head_selfie")
                self.assertNotEqual(got["status"], "need_footage_type", name)
                self.assertNotIn("sound", got, name)
            # One field of every row has a wrong shape: no sound or a sound, but never an error.
            for field, value in (("author", ["a"]), ("author", {"a": 1}), ("published_at", "yesterday"), ("published_at", None),
                                 ("seconds", 0), ("seconds", "30"), ("effects", None), ("effects", [1]), ("effects", "pop"),
                                 ("memes", "two"), ("memes", None), ("music_db", "loud"), ("id", None), ("url", None),
                                 ("seconds", HUGE), ("published_at", HUGE), ("memes", HUGE), ("music_db", HUGE)):
                with self.subTest(field=field, value=value):
                    with open(path, "w", encoding="utf8") as fh:
                        json.dump({**doc, key: [{**r, field: value} for r in rows]}, fh)
                    got, _ = ask(out, footage="talking_head_selfie")
                    self.assertNotEqual(got["status"], "need_footage_type")

    def test_a_run_with_nothing_usable_keeps_the_old_file(self):
        with world() as (td, out):
            path = take_into(td, out, hand_set())
            before = read(path)
            folder = os.path.join(td, "empty")
            write_folder(folder, "", "")
            code, _ = run_cli(folder, out)
            self.assertNotEqual(code, 0)
            self.assertEqual(read(path), before)
            take_into(td, out, hand_set()[:10])
            self.assertNotEqual(read(path), before)
            self.assertEqual(S.stored(out, now_ts=NOW)["reels"], 10)


if __name__ == "__main__":
    unittest.main()
