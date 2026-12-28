"""One property for each rule of "Reel diary" in docs/INVARIANTS.md: DIA-1 to DIA-8 and DK1 to DK8, with a fixed seed.
DIA-9 to DIA-11 are in test_diary_shape.py; DIA-6, DK9 and DK10 in test_diary_sounds.py.
Expected values come from the text of the rules. problems() is not used to judge build()."""
from __future__ import annotations

try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import datetime
import json
import math
import os
import re
import socket
import time
import unicodedata
import unittest
from collections import Counter
from unittest import mock

from hypothesis import given, strategies as st

from tests import test_diary as X  # noqa: E402
from tests import test_talk_types as TT  # noqa: E402
from researcher import diary as R, talk_types as T  # noqa: E402

E = 0.005
NOW = TT.NOW
prop = TT.prop
# The closed lists of DIA-8 are "in diary.py"; its constants are part of the public contract.
LISTS = {"role": R.ROLES, "emotion": R.EMOTIONS, "music": R.MUSIC}
DASHES = "\u2012\u2013\u2014\u2015\u2e3a\u2e3b"  # the long dashes that DIA-8 names

JUNK = st.sampled_from((None, "", "x", -1, 10**9, 2.5, [], {}, True, "nan"))


def cs(lo, hi):
    """A time in whole hundredths of a second."""
    return st.integers(lo, hi).map(lambda n: n / 100)


def near(draw, anchors, length):
    """A time at or near something that was measured, or anywhere."""
    top = int(length * 100)
    if anchors and draw(st.integers(0, 3)):
        t = draw(st.sampled_from(anchors)) + draw(st.sampled_from((0, 0.1, -0.1, 0.25, -0.25, 0.4, -0.4, 1.0, -1.2)))
        return float(round(min(max(t, 0), length), 2))
    return draw(cs(0, top))


@st.composite
def reels(draw, odd_words=("apps.", "Here", "why?", "so", "free,"), early=False, long=False, unique=False):
    """(m, answer): a measured reel and what a model might say about it, right or wrong."""
    length = draw(st.one_of(cs(200, 1500), cs(1500, 6000)))
    words, t = [], draw(st.sampled_from((0.0, 0.2, 1.0, 7.5, 13.0)))
    pace = draw(st.sampled_from(("fast", "fast", "plain", "mixed", "none")))
    for _ in range(0 if pace == "none" else draw(st.integers(1, 45))):
        each = draw({"fast": cs(5, 20), "plain": cs(20, 60), "mixed": st.sampled_from((0.05, 0.3, 1.4, 4.0, 5.9))}[pace])
        if t + each > length:
            break
        text = draw(st.sampled_from(("one", "two", "app", "the", *odd_words)))
        words.append(X.word(t, t + each, f"w{len(words)}" if unique else text))
        t = round(t + each + draw(st.sampled_from((0, 0, 0.04, 0.5, 2.0, 7.0, 14.0) if draw(st.integers(0, 5)) == 0 else (0, 0.04))), 2)
    starts = [w["from_s"] for w in words]
    cuts = sorted({near(draw, starts, length) for _ in range(draw(st.integers(0, 5)))})
    changes = sorted([near(draw, starts, length), draw(st.sampled_from((0.1, 0.3, 0.6, 0.9)))] for _ in range(draw(st.integers(0, 4))))
    changes = list({c[0]: c for c in changes}.values())
    onsets = {near(draw, starts + cuts, length): draw(st.integers(-30, -1)) for _ in range(draw(st.integers(0, 6)))}
    m = X.measured(length, words, [(k, float(v), "high") for k, v in sorted(onsets.items())], cuts, changes)

    n, beats, i = len(words), [], 0
    while i < n:
        j = i + draw(st.sampled_from((1, 3, 5, 8, 12, 14, 16, 30)))
        beats.append([i, min(j, n) - 1])
        i = j
    if draw(st.integers(0, 2)) == 0:  # spoil the list: lost, doubled, overlapping, reversed, out of range
        for _ in range(draw(st.integers(1, 3))):
            what = draw(st.sampled_from(("lose", "double", "over", "reverse", "far")))
            if what == "lose" and beats:
                beats.pop(draw(st.integers(0, len(beats) - 1)))
            elif what == "double" and beats:
                beats.append(list(draw(st.sampled_from(beats))))
            else:
                a, b = draw(st.integers(-3, n + 3)), draw(st.integers(-3, n + 3))
                beats.append([max(a, b), min(a, b)] if what == "reverse" else [a, b])

    def pick(values):
        return draw(st.one_of(st.sampled_from(values), st.sampled_from(values), st.sampled_from(values), JUNK))

    def number(of=n):
        return draw(st.one_of(st.integers(0, max(of - 1, 0)), st.none()))

    said = [{"w": w, "role": pick(R.ROLES), "emotion": pick(R.EMOTIONS), "emphasis": pick((0, 1, 2, 3, 3, 3, 3, 3)),
             "stress": draw(st.one_of(st.lists(st.integers(*sorted(w)), min_size=1, max_size=2),
                                   st.lists(st.integers(-2, n + 2), max_size=3))), "zoom": pick((True, False)), "music": pick(R.MUSIC)}
            for w in beats]
    if long and n > 14 and draw(st.integers(0, 2)) == 0:  # DIA-4: beats of over 14 words, weighty, with few stressed words or none
        size = draw(st.sampled_from((16, 24, 45)))
        for k, i in enumerate(range(0, n, size)):
            w = [i, min(i + size, n) - 1]
            one = {"w": w, "role": "claim", "emotion": "neutral", "emphasis": draw(st.sampled_from((2, 3))),
                   "stress": draw(st.one_of(st.just([]), st.lists(st.integers(*w), min_size=1, max_size=1))),
                   "zoom": False, "music": "off"}
            said[k:k + 1] = [one]
        del said[len(range(0, n, size)):]
    seen_times = starts + cuts + [c[0] for c in changes]
    visuals = [{"from": near(draw, seen_times, length), "to": draw(cs(0, 6000)), "kind": pick(R.KINDS),
                "shows": f"item{chr(97 + k)} here", "word": number(), "full": pick((True, False))}
               for k in range(draw(st.integers(0, 6)))]
    sounds = [{"at": near(draw, list(onsets) + cuts + starts, length), "class": pick(R.CLASSES + ("whoosh", "whoosh", "riser")),
               "name": f"fx{chr(97 + k)}", "on": pick(R.ANCHORS + ("cut", "visual")), "word": number(), "feeling": pick(R.EMOTIONS)}
              for k in range(draw(st.integers(0, 7)))]
    if early and draw(st.booleans()):  # DIA-5: things that happen around the first moment
        first = st.sampled_from((0.0, 0.01, 0.2, 0.29, 0.3, 0.31, 0.4, 0.55))
        visuals.insert(0, {"from": draw(first), "to": 2.0, "kind": "screenshot", "shows": "itemz here", "word": None,
                           "full": False})
        m["changes"] = sorted({t: [t, 0.9] for t in draw(st.lists(first, min_size=1, max_size=2))}.values()) + \
            [c for c in m["changes"] if c[0] > 0.9]
        m["cuts"] = [t for t in m["cuts"] if t > 0.9] + ([draw(first)] if draw(st.integers(0, 3)) == 0 else [])
        m["cuts"].sort()
    if sounds and draw(st.integers(0, 5)) == 0:
        sounds.append(dict(draw(st.sampled_from(sounds))))
    answer = {"beats": said, "visuals": visuals, "sounds": sounds,
              "pattern": draw(st.lists(st.sampled_from(("a price is shown", "two\nlines", f"long{DASHES}dash", "", "x" * 300)), max_size=8)),
              "talk_type": pick(R.TALK), "topic": draw(st.sampled_from(("money apps", f"apps {DASHES}\nand\tmore\x07\x85\x9b\x9f", "", None, 3)))}
    if draw(st.integers(0, 7)) == 0:  # parts of the whole answer are missing or of the wrong kind
        for key in draw(st.lists(st.sampled_from(("beats", "visuals", "sounds", "pattern", "talk_type", "topic")), max_size=4)):
            answer[key] = draw(JUNK)
        for key in ("beats", "visuals", "sounds"):
            if isinstance(answer[key], list) and draw(st.booleans()):
                answer[key] = answer[key] + draw(st.lists(JUNK, max_size=2))
    return m, answer


def listed(answer, key):
    value = answer.get(key)
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def sounds(d):
    return [(b, s) for b in d["beats"] for s in b["sounds"]]


class Diary(unittest.TestCase):
    def built(self, check, examples=120, **kw):
        """Runs check(m, answer, diary) on every diary that build() gives. It may raise Unreadable, and nothing else."""
        count = Counter()

        @prop(examples)
        @given(case=reels(**kw))
        def run(case):
            m, answer = case
            m = R.check_measure(m)  # C, O and W of the rules are those of the checked measurement
            try:
                d = X.build(m, answer, {**X.META, "talk_type": None})
            except R.Unreadable:
                count["unreadable"] += 1
                return
            count["built"] += 1
            check(m, answer, d, count)

        run()
        self.assertGreaterEqual(count["built"], examples * 0.7, count)
        return count

    def reached(self, count, least):
        for case, number in least.items():
            self.assertGreaterEqual(count[case], number, (case, dict(count)))

    def test_DIA1_order(self):
        def check(m, answer, d, count):
            beats = d["beats"]
            self.assertGreaterEqual(len(beats), 1)
            self.assertGreaterEqual(beats[0]["from_s"], -E)
            for b in beats:
                self.assertLess(b["from_s"], b["to_s"], b)
            for a, b in zip(beats, beats[1:]):
                self.assertLessEqual(a["to_s"], b["from_s"] + E, (a, b))
            self.assertLessEqual(beats[-1]["to_s"], m["length_s"] + 0.05 + E, beats[-1])
            count["several beats"] += len(beats) > 2

        self.reached(self.built(check, 180), {"several beats": 40})

    def test_DIA2_cover(self):
        def check(m, answer, d, count):
            self.assertEqual(X.texts(d), [w["word"] for w in m["words"]])
            for b in d["beats"]:
                if not b["words"]:
                    count["beat without words"] += 1
                    self.assertTrue(b["visual"] or b["sounds"], b)
                    self.assertEqual((b["emphasis"], b["stress"]), (0, []), b)
                    if b["visual"]:
                        self.assertEqual((b["visual"]["on_word"], b["visual"]["offset_s"]), (None, None), b)
            count["no speech"] += not m["words"]

        self.reached(self.built(check, 180), {"beat without words": 20, "no speech": 10})

    def test_DIA3_length(self):
        def check(m, answer, d, count):
            for b in d["beats"]:
                length = b["to_s"] - b["from_s"]
                self.assertTrue(0.3 - E <= length <= 6.0 + E, b)
                self.assertLessEqual(len(b["words"].split()), 14, b)
                count["long"] += length > 5
                count["short"] += length < 0.5
                count["full"] += len(b["words"].split()) >= 12

        self.reached(self.built(check, 180), {"long": 20, "short": 10, "full": 10})

    @staticmethod
    def told_from(m, answer):
        """The beats of the answer when they cut the words into clean pieces, else nothing."""
        said, at = listed(answer, "beats"), 0
        if not isinstance(answer.get("beats"), list) or len(said) != len(answer["beats"]):
            return []
        for b in said:
            w = b.get("w")
            if not (isinstance(w, list) and len(w) == 2 and w[0] == at and w[0] <= w[1] < len(m["words"])):
                return []
            at = w[1] + 1
        return said if at == len(m["words"]) else []

    def test_DIA4_emphasis(self):
        def check(m, answer, d, count):
            top = sum(b["emphasis"] == 3 for b in d["beats"])
            most = max(1, math.ceil(m["length_s"] / 15))
            said, first = self.told_from(m, answer), 0
            for b in d["beats"]:
                self.assertIn(b["emphasis"], (0, 1, 2, 3), b)
                self.assertLessEqual(set(b["stress"]), set(b["words"].split()), b)
                if b["emphasis"] == 0:
                    self.assertEqual(b["stress"], [], b)
                count["stressed"] += bool(b["stress"])
                last, first = first + len(b["words"].split()) - 1, first + len(b["words"].split())
                for given_beat in said if b["words"] else ():
                    lo, hi = given_beat["w"]
                    weight = given_beat.get("emphasis")
                    if not (lo <= first - len(b["words"].split()) and last <= hi) or type(weight) is not int \
                            or weight not in (0, 1, 2, 3):
                        continue  # words of two beats told as one, or no weight was given
                    stressed = [i for i in given_beat["stress"] if type(i) is int and lo <= i <= hi]
                    part = (first - len(b["words"].split()), last) != (lo, hi)
                    if part and not any(first - len(b["words"].split()) <= i <= last for i in stressed):
                        self.assertLessEqual(b["emphasis"], min(1, weight), (given_beat, b))
                        count["part without a stressed word"] += weight > 1
                    else:
                        allowed = (3, 2) if weight == 3 and top == most else (weight,)
                        self.assertIn(b["emphasis"], allowed, (given_beat, b))
                        count["part with a stressed word" if part else "whole"] += weight > 1
            self.assertLessEqual(top, most, d["beats"])
            count["at the limit"] += top == most

        self.reached(self.built(check, 220, long=True), {"stressed": 30, "at the limit": 15, "part without a stressed word": 15,
                                              "part with a stressed word": 8, "whole": 30})

    def near_start(self, m, at, start):
        """DIA-5: a cut within 0.3 s, else, when the time of the model is over 0.3 s, the largest change of the picture within
        0.3 s, else the time of the model. A distance of exactly 0.3 s is left open, because the times are fractions."""
        def within(times, reach):
            return [t for t in times if abs(t - at) <= reach]

        def is_one(times):
            return any(abs(start - t) <= E for t in times)

        cuts, changes = m["cuts"], dict((c[0], c[1]) for c in m["changes"])
        if within(cuts, 0.295):
            return is_one(within(cuts, 0.305))
        if is_one(within(cuts, 0.305)):
            return True
        if at <= 0.3 + 1e-9:
            return is_one([at])
        sure = within(changes, 0.295)
        if sure:
            top = max(changes[t] for t in sure)
            return is_one([t for t in within(changes, 0.305) if changes[t] >= top])
        return is_one([at, *within(changes, 0.305)])

    def test_DIA5_visual(self):
        def check(m, answer, d, count):
            given_visuals = {v["shows"].split()[0]: v for v in listed(answer, "visuals")
                             if v.get("kind") in R.KINDS and isinstance(v.get("from"), float)}
            told = Counter()
            for b in d["beats"]:
                v = b["visual"]
                if v is None:
                    continue
                self.assertTrue(b["from_s"] - 0.35 - E <= v["from_s"] < b["to_s"] + E, b)
                words = b["words"].split()
                if words:
                    self.assertIn(v["on_word"], words, b)
                    starts = [w["from_s"] for w in m["words"] if w["word"] == v["on_word"]]
                    self.assertTrue(any(abs(v["offset_s"] - (v["from_s"] - a)) <= 2 * E for a in starts), (b, starts))
                names = [n for n in given_visuals if re.search(rf"\b{n}\b", v["shows"])]
                self.assertTrue(names, (v, given_visuals))
                told.update(names)
                if len(names) == 1:
                    end = given_visuals[names[0]]["to"]
                    self.assertAlmostEqual(v["to_s"], min(max(end, v["from_s"] + 0.05), m["length_s"]), delta=E, msg=b)
                    at = given_visuals[names[0]]["from"]
                    other = any(E < abs(t - at) <= 0.295 for t, *_ in m["changes"])
                    count["early change left alone"] += at <= 0.3 and other and abs(v["from_s"] - at) <= E
                self.assertTrue(any(self.near_start(m, given_visuals[n]["from"], v["from_s"]) for n in names),
                                (v, [given_visuals[n]["from"] for n in names], m["cuts"], m["changes"]))
                count["merged"] += len(names) > 1
                count["moved to a cut"] += any(abs(v["from_s"] - c) <= E and abs(v["from_s"] - given_visuals[names[0]]["from"]) > E
                                               for c in m["cuts"])
            for name, v in given_visuals.items():
                if v["from"] <= m["length_s"] - 0.3:
                    self.assertEqual(told[name], 1, ("every visual is told once", v, d["beats"]))

        self.reached(self.built(check, 200, early=True),
                     {"merged": 10, "moved to a cut": 10, "early change left alone": 10})

    def test_DIA7_sums(self):
        def check(m, answer, d, count):
            beats, summary = d["beats"], d["summary"]
            all_sounds = [s for _, s in sounds(d)]
            self.assertAlmostEqual(summary["effects_per_min"], round(60 * len(all_sounds) / d["length_s"], 2), delta=E)
            self.assertAlmostEqual(d["length_s"], m["length_s"], delta=E)
            quiet = sum(not b["visual"] and not b["sounds"] for b in beats)
            self.assertAlmostEqual(summary["quiet_share"], round(quiet / len(beats), 2), delta=E)
            self.assertEqual(summary["sound_classes"], dict(Counter(s["class"] for s in all_sounds)))
            self.assertLessEqual(len(summary["pattern"]), 5)
            count["sounds"] += bool(all_sounds)
            count["partly quiet"] += 0 < quiet < len(beats)

        self.reached(self.built(check, 180), {"sounds": 40, "partly quiet": 30})

    def test_DIA8_closed_lists(self):
        def strings(x):
            if isinstance(x, str):
                yield x
            elif isinstance(x, dict):
                for k, v in x.items():
                    yield from strings(k)
                    yield from strings(v)
            elif isinstance(x, list):
                for v in x:
                    yield from strings(v)

        def check(m, answer, d, count):
            said = answer.get("talk_type")
            self.assertEqual(d["talk_type"], said if said in R.TALK else None)
            store = R.TALK[len(m["words"]) % 3]
            other = X.build(m, answer, {**X.META, "talk_type": store})
            self.assertEqual(other["talk_type"], store, "the type in the store comes first")
            if answer.get("topic") in (None, ""):
                self.assertEqual(d["topic"], X.META["topic"])
            elif answer.get("topic") == "money apps":
                self.assertEqual(d["topic"], "money apps")
            for b in d["beats"]:
                for key, allowed in LISTS.items():
                    self.assertIn(b[key], (*allowed, None), b)
                if b["visual"]:
                    self.assertIn(b["visual"]["kind"], R.KINDS, b)
                for s in b["sounds"]:
                    self.assertIn(s["class"], R.CLASSES, s)
                    self.assertIn(s["on"], (*R.ANCHORS, None), s)
                    self.assertIn(s["feeling"], (*R.EMOTIONS, None), s)
            unknown = {s["name"] for s in listed(answer, "sounds")} - {s["name"] for s in listed(answer, "sounds") if s.get("class") in R.CLASSES}
            self.assertEqual(unknown & {s["name"] for _, s in sounds(d)}, set(), "an effect without a known class is left out")
            for v in listed(answer, "visuals"):
                if v.get("kind") not in R.KINDS:
                    name = v["shows"].split()[0]
                    self.assertFalse(any(b["visual"] and re.search(rf"\b{name}\b", b["visual"]["shows"]) for b in d["beats"]), v)
                    count["unknown kind"] += 1
            for text in strings(d):
                self.assertEqual([c for c in text if unicodedata.category(c) == "Cc" or c in DASHES], [], repr(text))
            count["unknown class"] += bool(unknown)

        self.reached(self.built(check, odd_words=(f"wait{DASHES}now", "tab\there", "line\nbreak", "c1\x9bsign\x80", "Here")),
                     {"unknown kind": 20, "unknown class": 15})


class Keeper(unittest.TestCase):
    """DK1 to DK7. The calls that cost something are counted."""

    def setUp(self):
        patcher = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("no network in tests"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def programs(self, m=None, answer=None, fail=None):
        calls = {"measure": [], "ask": []}

        def measure(*a, **kw):
            calls["measure"].append((a, kw))
            if fail and fail[0] == "measure":
                if fail[1] is None:
                    return {"error": fail[2]}
                raise R.Unreadable(fail[2])
            return json.loads(json.dumps(m or X.NEWS))

        def ask(content):
            calls["ask"].append(content)
            if fail and fail[0] == "ask":
                if fail[1] is None:
                    return fail[2]
                raise RuntimeError(fail[2])
            return json.loads(json.dumps(answer or X.NEWS_ANSWER))

        return calls, {"measure": measure, "ask": ask, "link": lambda item: item["url"]}

    def publish(self, db, now, age=100):
        db.execute("UPDATE items SET published_at=?", (None if age is None else now - age,))
        db.commit()

    def kept(self, db):
        return db.execute("SELECT COUNT(*) FROM diaries").fetchone()[0]

    def test_DK1_once(self):
        @prop(15)
        @given(later=st.lists(st.tuples(st.sampled_from((0, 1, 86_399, 86_400, 30 * 86_400, 10**8)),
                                        st.sampled_from(("tt:" + X.CODE, X.CODE, f"https://www.tiktok.com/@someone/video/{X.CODE}")),
                                        st.sampled_from(("0", "2"))), min_size=1, max_size=5))
        def check(later):
            with X.box() as b, b.here(), b.db() as db:
                calls, kw = self.programs()
                now = int(NOW)
                self.publish(db, now)
                first = R.get(db, X.CODE, now_ts=now, **kw)
                self.assertNotIn("error", first)
                for wait, name, limit in later:
                    with mock.patch.dict("os.environ", {"DIARY_LIMIT": limit}):
                        self.assertEqual(R.get(db, name, now_ts=now + wait, **kw), first)
                        item = next(i for i in TT.items_of(db))
                        self.assertEqual(R.make(db, item, now_ts=now + wait, **kw), first)
                self.assertEqual((len(calls["measure"]), len(calls["ask"]), self.kept(db)), (1, 1, 1))

        check()

    def test_DK2_daily_limit(self):
        seen = Counter()
        waits = st.sampled_from((0, 1, 3600, 43_200, 86_399, 86_400, 86_401, 200_000))
        steps = st.lists(st.tuples(waits, st.integers(0, 14), st.sampled_from(("ok", "ok", "ok", "ask", "measure"))),
                         min_size=4, max_size=16)
        limits = st.sampled_from(((None, 2), ("", 2), ("two", 2), ("2.5", 2), ("0", 0), ("1", 1), ("3", 3), ("10", 10),
                                  ("11", 10), ("1000", 10),
                                  ("-1", 2), ("abc", 2), ("99", 10)))

        @prop(55)
        @given(limit=limits, steps=steps)
        def check(limit, steps):
            setting, most = limit
            with X.box([X.stored(f"{100000 + i}") for i in range(15)]) as b, b.here(), b.db() as db:
                os.environ.pop("DIARY_LIMIT", None)  # b.here() puts the environment back afterwards
                if setting is not None:
                    os.environ["DIARY_LIMIT"] = setting
                now, asked_at, made = int(NOW), [], set()
                for wait, i, how in steps:
                    now += wait
                    self.publish(db, now)
                    calls, kw = self.programs(fail=None if how == "ok" else (how, "raise", "it broke"))
                    used = sum(now - 86_400 < t <= now for t in asked_at)
                    out = R.get(db, f"tt:{100000 + i}", now_ts=now, **kw)
                    asked_at += [now] * len(calls["ask"])
                    self.assertLessEqual(sum(now - 86_400 < t <= now for t in asked_at), most, (setting, steps))
                    if i in made:
                        self.assertEqual((len(calls["measure"]), len(calls["ask"])), (0, 0))
                        self.assertNotIn("error", out)
                        continue
                    free = used < most
                    want = (int(free), int(free and how != "measure"))
                    self.assertEqual((len(calls["measure"]), len(calls["ask"])), want, (setting, steps, i, used))
                    self.assertEqual("error" not in out, free and how == "ok", out)
                    if free and how == "ok":
                        made.add(i)
                    seen["refused"] += not free
                    seen["a failed call counted"] += how == "ask" and free
                    seen["free again"] += free and len(asked_at) > most
                    seen["exactly a day later"] += any(now - t == 86_400 for t in asked_at)

        check()
        for case, least in (("refused", 30), ("a failed call counted", 15), ("free again", 10), ("exactly a day later", 10)):
            self.assertGreaterEqual(seen[case], least, (case, dict(seen)))

    def test_DK3_failure(self):
        reason = st.one_of(st.text(max_size=60), st.sampled_from(("", "a\nb\nc", "x" * 900, "tab\there\r\n", f"a {DASHES} b")))
        junk = st.sampled_from((None, "", "text", [], 5, {}))

        @prop(25)
        @given(fail=st.one_of(st.tuples(st.just("measure"), st.sampled_from((None, "raise")), reason),
                              st.tuples(st.just("ask"), st.just("raise"), reason),
                              st.tuples(st.just("ask"), st.just(None), junk)))
        def check(fail):
            with X.box() as b, b.here(), b.db() as db:
                calls, kw = self.programs(fail=fail)
                self.publish(db, int(NOW))
                out = R.get(db, X.CODE, now_ts=int(NOW), **kw)
                if fail[0] == "ask" and fail[1] is None and "error" not in out:
                    return  # an answer with nothing usable may still give a diary of the measured words (DIA-1 to DIA-8)
                X.is_failure(self, out)
                self.assertEqual(self.kept(db), 0)
                db.commit()
                again, good = self.programs()
                with mock.patch.object(R, "LOCK_SECONDS", 2):
                    out = R.get(db, X.CODE, now_ts=int(NOW), **good)
                self.assertNotIn("error", out, "a failure leaves nothing held")

        check()

    def test_DK8_head(self):
        seen = Counter()
        day = 86400

        def date(t):
            return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d")

        @prop(30)
        @given(views=st.one_of(st.none(), st.just(0), st.integers(1, 10**9)),
               creator=st.from_regex(r"[a-z][a-z._]{2,12}[a-z]", fullmatch=True),
               before=st.sampled_from((0, 1, 2, 3600, 43_200)), age=st.sampled_from((1, 7200, 5 * day, 20 * day)),
               zone=st.sampled_from(("Pacific/Kiritimati", "Etc/GMT+12", "UTC")))
        def check(views, creator, before, age, zone):
            midnight = (int(NOW) // day) * day
            posted = midnight - before
            made = posted + age
            with mock.patch.dict("os.environ", {"TZ": zone}):
                time.tzset()
                try:
                    with X.box([X.stored(creator=creator, views=views)]) as b, b.here(TZ=zone), b.db() as db:
                        db.execute("UPDATE items SET published_at=?", (posted,))
                        db.commit()
                        calls, kw = self.programs()
                        d = R.get(db, X.CODE, now_ts=made, **kw)
                finally:
                    os.environ.pop("TZ", None)
            time.tzset()
            self.assertNotIn("error", d)
            self.assertEqual((d["link"], d["creator"], d["views"], d["posted"]),
                             (f"https://www.tiktok.com/@someone/video/{X.CODE}", creator, views, date(posted)))
            self.assertEqual(set(d["measured"]), {"by", "on", "checked"}, d["measured"])
            self.assertEqual((d["measured"]["on"], d["measured"]["checked"]), (date(made), False))
            seen["views null"] += views is None
            seen["another day"] += date(posted) != date(made)

        check()
        for case in ("views null", "another day"):
            self.assertGreaterEqual(seen[case], 3, dict(seen))

    def test_DK4_recent(self):
        seen = Counter()

        @prop(40)
        @given(age=st.one_of(st.sampled_from((None, -86_400, -1, 0, 21 * 86_400 - 1, 21 * 86_400, 21 * 86_400 + 1,
                                              22 * 86_400, 400 * 86_400)), st.integers(-10**6, 4 * 10**6)))
        def check(age):
            with X.box() as b, b.here(), b.db() as db:
                calls, kw = self.programs()
                self.publish(db, int(NOW), age)
                out = R.get(db, X.CODE, now_ts=int(NOW), **kw)
                allowed = age is not None and 0 <= age <= 21 * 86_400
                seen[allowed] += 1
                self.assertEqual("error" not in out, allowed, (age, out))
                self.assertEqual((len(calls["measure"]), len(calls["ask"]), self.kept(db)), (int(allowed),) * 3, age)

        check()
        self.assertGreaterEqual(min(seen[True], seen[False]), 8, seen)

    def test_DK5_first_pick_only(self):
        seen = Counter()
        some = st.lists(st.tuples(st.sampled_from(("news", "news", "camera")), st.integers(60_000, 900_000),
                                  st.sampled_from((1.0, 5.0, 18.0))), min_size=0, max_size=4)

        @prop(12)
        @given(specs=some, days=st.sampled_from((None, "3", "21", "22")), limit=st.sampled_from((None, "1", "3")),
               broken=st.booleans(), flag=st.booleans())
        def check(specs, days, limit, broken, flag):
            stored = [X.stored(f"{200000 + i}", creator=f"c{i}", answer=a, views=v, age=age,
                               **({} if a == "news" else {"quote": "OpenAI released"})) for i, (a, v, age) in enumerate(specs)]
            argv = ["--talk-type", "news", "--platform", "tiktok"] + (["--days", days] if days else []) + \
                (["--limit", limit] if limit else []) + (["--json"] if flag else [])
            with X.box(stored) as b, b.here():
                b.set(model="fail" if broken else "ok")
                code, plain = TT.cli(T.pick_cli, argv)
                self.assertEqual(b.calls(), (0, 0), "without the option nothing is measured and no model is called")
                code2, full = TT.cli(T.pick_cli, argv + ["--with-diary"])
                self.assertEqual(code2, code, (argv, plain, full))
                if code != 0:
                    seen["wrong"] += 1
                    self.assertEqual((full, b.calls()), ("", (0, 0)))
                    return
                if not flag:
                    with self.subTest("without --json the calls are the same"):
                        self.assertLessEqual(b.calls()[1], 1)
                    return
                plain, full = json.loads(plain), json.loads(full)
                if not plain["references"]:
                    seen["nothing"] += 1
                    self.assertEqual((full, b.calls()), (plain, (0, 0)))
                    return
                seen["several"] += len(plain["references"]) > 1
                diary = full["references"][0].pop("diary")
                self.assertEqual(full, plain)
                self.assertEqual(b.calls(), (1, 1))
                first = plain["references"][0]["link"].rsplit("/", 1)[1]
                if broken:
                    X.is_failure(self, diary, first)
                else:
                    self.assertEqual((diary["schema"], diary["reel"], "error" in diary), ("reel-diary/1", first, False))

        check()

    def test_DK6_names(self):
        code = st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{9}[A-Za-z0-9]", fullmatch=True)
        number = st.integers(10**9, 10**12).map(str)

        @prop(25)
        @given(data=st.data(), platform=st.sampled_from(("instagram", "tiktok")))
        def check(data, platform):
            if platform == "instagram":
                own = data.draw(code)
                other = own.swapcase()  # codes of Instagram differ by case alone
                iid, url = "ig:" + own, f"https://www.instagram.com/reel/{own}/"
                links = [url, url.rstrip("/"), url + "?igsh=abc123", f"https://instagram.com/reel/{own}/",
                         f"https://www.instagram.com/reels/{own}/", f"https://www.instagram.com/p/{own}/"]
                stored = [X.stored(iid, platform="instagram", url=url),
                          X.stored("ig:" + other, platform="instagram", url=f"https://www.instagram.com/reel/{other}/")]
            else:
                own = data.draw(number)
                iid, url = "tt:" + own, f"https://www.tiktok.com/@someone/video/{own}"
                links = [url, url + "?is_from_webapp=1", url + "/"]
                stored = [X.stored(own), X.stored(str(int(own) + 1))]
            name = data.draw(st.sampled_from([iid, own, *links]))
            with X.box(stored) as b, b.here(), b.db() as db:
                calls, kw = self.programs()
                self.publish(db, int(NOW))
                out = R.get(db, name, now_ts=int(NOW), **kw)
                self.assertEqual((out.get("reel"), out.get("error")), (own, None), name)
                self.assertEqual([a[0] for a, _ in calls["measure"]], [url], name)
                for again in (iid, own, *links):
                    self.assertEqual(R.get(db, again, now_ts=int(NOW), **kw), out, again)
                self.assertEqual(len(calls["ask"]), 1)

        check()

    def test_DK7_what_leaves(self):
        @prop(20)
        @given(creator=st.from_regex(r"zq[a-z]{6,10}(\.[a-z]{3})?", fullmatch=True),
               views=st.sampled_from((7_654_321, 8_123_457, 1_946_283, 64_821, 912_647)),
               heard=st.booleans())
        def check(creator, views, heard):
            m = X.NEWS if heard else X.measured(9.0, cuts=[2.0])
            with X.box([X.stored(creator=creator, views=views, followers=5_318_642, likes=4_297_531)]) as b, b.here(), \
                    b.db() as db:
                calls, kw = self.programs(m=m, answer=None if heard else {"beats": [], "visuals": [X.visual(2.0, "a dog")]})
                self.publish(db, int(NOW))
                out = R.get(db, X.CODE, now_ts=int(NOW), **kw)
                self.assertNotIn("error", out)
                self.assertEqual(calls["measure"], [((f"https://www.tiktok.com/@someone/video/{X.CODE}",), {})])
                sent = json.dumps(calls["ask"]).lower().replace(",", "").replace("_", "")
                for secret in (creator, str(views), f"{views / 1e6:.1f}m", f"{views // 1000}k"):
                    self.assertNotIn(secret, sent, secret)

        check()

        with X.box([X.stored(creator="zqsecretmaker", views=7_654_321)]) as b, b.here():  # the whole request, as sent
            code, out = TT.cli(R.cli, ["--reel", X.CODE, "--json"])
            self.assertEqual(code, 0, out)
            (body,), (asked,) = b.log("model"), b.log("measure")
            self.assertEqual(json.loads(asked), {"url": f"https://www.tiktok.com/@someone/video/{X.CODE}"})
            plain = body.lower().replace(",", "")
            for secret in ("zqsecretmaker", "7654321", "7.7m", "7654k"):
                self.assertNotIn(secret, plain)


if __name__ == "__main__":
    unittest.main()
