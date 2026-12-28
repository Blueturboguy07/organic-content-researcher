"""The reel diary: DIA-9 (cut), DIA-10 (what the model sees) and DIA-11 (shape), with a fixed seed.
Expected values are computed here from "Reel diary" in docs/INVARIANTS.md, not taken from diary.py."""
from __future__ import annotations

try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import math
import re
import statistics
import unittest
from collections import Counter

from hypothesis import assume, given, strategies as st

from tests import test_diary as X  # noqa: E402
from tests import test_talk_types as TT  # noqa: E402
from researcher import diary as R  # noqa: E402

E = 0.005
prop = TT.prop


def r2(x):
    return round(x, 2)


def said_words(spans):
    """Words w0, w1, ... from (pause before, length, punctuation)."""
    out, t = [], 0.0
    for i, (pause, length, mark) in enumerate(spans):
        t = r2(t + pause)
        out.append(dict(X.word(t, t + length, f"w{i}{mark}"), pause_s=pause))
        t = r2(t + length)
    return out


def shape_of(d):
    return [(b["from_s"], b["to_s"], b["words"]) for b in d["beats"]]


def answer(beats, visuals=(), sounds=()):
    return {"beats": beats, "visuals": list(visuals), "sounds": list(sounds)}


def cut_flags(spans, cuts):
    """DIA-9 for beats [f, t): a list of the sets of flags that the rule allows (two only when two beats are as near)."""
    sure, either = set(), []
    for c in cuts:
        inside = [i for i, (f, t) in enumerate(spans) if f - 0.1 - 1e-9 <= c < t - 1e-9]
        if inside:
            sure.add(inside[-1])
            continue
        away = [f - c if c < f else c - t for f, t in spans]
        near = min(away)
        if near <= 0.5 + 1e-9:
            best = [i for i, a in enumerate(away) if a <= near + E]
            if len(best) == 1:
                sure.add(best[0])
            else:
                either.append(set(best))
    return sure, either


# ---------------------------------------------------------------------------------------- DIA-11, computed

def fits(words, p, q, length):
    after = words[q + 1]["from_s"] if q + 1 < len(words) else length
    return (q - p + 1 <= 14 and words[q]["to_s"] - words[p]["from_s"] <= 5.7 + 1e-9
            and after - words[p]["from_s"] >= 0.3 - 1e-9)


def is_long(words, p, q):
    return q - p + 1 > 14 or words[q]["to_s"] - words[p]["from_s"] > 5.7 + 1e-9


def divided(words, p, q):
    """The parts of a long stretch of words; None when two places are equally good."""
    if not is_long(words, p, q):
        return [(p, q)]
    weight = {}
    for k in range(p + 1, q + 1):
        stop = 0.25 if words[k - 1]["word"][-1] in ".?!," else 0
        weight[k] = words[k]["from_s"] - words[k - 1]["to_s"] + stop - 0.05 * abs(k - (p + q + 1) / 2)
    best = sorted(weight, key=weight.get, reverse=True)
    if len(best) > 1 and weight[best[0]] - weight[best[1]] < 0.012:
        return None
    left, right = divided(words, p, best[0] - 1), divided(words, best[0], q)
    return None if left is None or right is None else left + right


def ends(words, p, q):
    return r2(max(words[q]["to_s"], words[p]["from_s"] + 0.3))


@st.composite
def long_reels(draw):
    """Beats of the model that are fit or long, never too short."""
    sizes = draw(st.lists(st.sampled_from((1, 3, 8, 13, 14, 15, 17, 30)), min_size=1, max_size=3))
    pace = draw(st.sampled_from(((0.3, 0.34), (0.3, 0.42), (0.5, 0.9))))
    spans = [(draw(st.sampled_from((0.0, 0.01, 0.02, 0.05, 0.11, 0.17, 0.23, 0.4, 0.9))),
              r2(draw(st.integers(int(pace[0] * 100), int(pace[1] * 100))) / 100),
              draw(st.sampled_from(("", "", "", "", ".", "?", "!", ",", ";", ":")))) for _ in range(sum(sizes))]
    words, beats, i = said_words(spans), [], 0
    for k, size in enumerate(sizes):
        beats.append(X.beat(i, i + size - 1, role=R.ROLES[k], emotion=R.EMOTIONS[k + 1]))
        i += size
    return words, beats


class Shape(unittest.TestCase):
    def test_DIA11_shape(self):
        seen = Counter()

        @prop(120)
        @given(case=long_reels())
        def check(case):
            words, beats = case
            length = r2(words[-1]["to_s"] + 1.0)
            want = []
            for b in beats:
                p, q = b["w"]
                parts = divided(words, p, q)
                assume(parts is not None and all(fits(words, a, z, length) for a, z in parts))
                want += [(words[a]["from_s"], ends(words, a, z), " ".join(w["word"] for w in words[a:z + 1]), b)
                         for a, z in parts]
                seen["divided"] += len(parts) > 1
                seen["divided twice"] += len(parts) > 2
                seen["whole"] += len(parts) == 1
            d = X.build(X.measured(length, words), answer(beats))
            self.assertEqual(shape_of(d), [w[:3] for w in want], (words, beats))
            for got, (*_, b) in zip(d["beats"], want):
                self.assertEqual((got["role"], got["emotion"]), (b["role"], b["emotion"]), (got, b))

        check()
        for case, least in (("divided", 40), ("divided twice", 10), ("whole", 40)):
            self.assertGreaterEqual(seen[case], least, dict(seen))

    def test_DIA11_a_beat_that_is_too_short_joins_a_neighbour(self):
        seen = Counter()

        @prop(60)
        @given(before=st.integers(1, 12), after=st.integers(1, 12), tiny=st.integers(1, 2),
               where=st.sampled_from(("first", "middle", "middle", "last")))
        def check(before, after, tiny, where):
            sizes = [tiny, after] if where == "first" else [before, tiny] if where == "last" else [before, tiny, after]
            short = 0 if where == "first" else 1
            spans, t_tiny = [], 0.12 / tiny
            for k, size in enumerate(sizes):
                for j in range(size):
                    spans.append((0.02, r2(t_tiny - 0.02) if k == short else 0.3, ""))
            words = said_words(spans)
            beats, i = [], 0
            for k, size in enumerate(sizes):
                beats.append(X.beat(i, i + size - 1, role=R.ROLES[k], emotion=R.EMOTIONS[k + 1]))
                i += size
            last = words[-1]["to_s"]
            length = r2(last + (0.1 if where == "last" else 1.0))
            near = [k for k in (short - 1, short + 1) if 0 <= k < len(sizes)]
            joins = []
            for k in near:
                p, q = beats[min(k, short)]["w"][0], beats[max(k, short)]["w"][1]
                if fits(words, p, q, length):
                    joins.append(k)
            assume(joins and not fits(words, *beats[short]["w"], length))
            fewest = min(sizes[k] for k in joins)
            joins = [k for k in joins if sizes[k] == fewest]
            assume(len(joins) == 1 and sizes[joins[0]] != tiny)
            k = joins[0]
            keeps = beats[k] if sizes[k] > tiny else beats[short]
            want = [(b["w"][0], b["w"][1], b) for i, b in enumerate(beats) if i not in (k, short)]
            want.append((beats[min(k, short)]["w"][0], beats[max(k, short)]["w"][1], keeps))
            want.sort(key=lambda w: w[0])
            d = X.build(X.measured(length, words), answer(beats))
            self.assertEqual(shape_of(d), [(words[p]["from_s"], ends(words, p, q), " ".join(
                w["word"] for w in words[p:q + 1])) for p, q, _ in want], (words, beats))
            self.assertEqual([(b["role"], b["emotion"]) for b in d["beats"]],
                             [(b["role"], b["emotion"]) for *_, b in want], (words, beats))
            seen["joins the one before" if k < short else "joins the one after"] += 1
            seen[where] += 1

        check()
        for case in ("joins the one before", "joins the one after", "first", "middle", "last"):
            self.assertGreaterEqual(seen[case], 5, dict(seen))

    def test_DIA11_a_moment_in_a_silence(self):
        seen = Counter()

        @prop(70)
        @given(silence=st.sampled_from((0.5, 0.8, 0.95, 1.05, 1.5, 3.0, 6.5, 9.0, 14.0)),
               first=st.sampled_from((2, 5, 12)), each=st.sampled_from((0.3, 0.45)),
               where=st.sampled_from(("before", "between", "after")), item=st.sampled_from(("sound", "visual")))
        def check(silence, first, each, where, item):
            start = silence if where == "before" else 0.2
            spans = [(start if i == 0 else 0.0, each, "") for i in range(first)]
            spans += [(silence if where == "between" else 0.0, each, "") for _ in range(1)]
            spans += [(0.0, each, "") for _ in range(2)]
            words = said_words(spans)
            end = words[-1]["to_s"]
            length = r2(end + (silence if where == "after" else 0.3))
            begin, stop = {"before": (0.0, words[0]["from_s"]), "between": (words[first - 1]["to_s"], words[first]["from_s"]),
                           "after": (end, length)}[where]
            at = r2(begin + 0.1)  # early in the silence, out of reach of the beat that follows (0.15 s, 0.35 s)
            beats = [X.beat(0, first - 1), X.beat(first, first + 2)]
            d = X.build(X.measured(length, words),
                        answer(beats, [X.visual(at, "a chart")] if item == "visual" else [],
                               [X.sound(at, "tick", on="pause")] if item == "sound" else []))
            holder = [b for b in d["beats"] if (b["visual"] if item == "visual" else b["sounds"])]
            self.assertEqual(len(holder), 1, d["beats"])
            h = holder[0]
            talk = [b for b in d["beats"] if b["words"]]
            self.assertEqual(len(talk), 2, d["beats"])
            earlier = {"between": talk[0], "after": talk[1], "before": None}[where]
            reach = None if earlier is None else (words[first]["from_s"] if where == "between" else length)
            if silence < 1 and earlier is not None and reach - earlier["from_s"] <= 6 + 1e-9 and where == "between":
                self.assertEqual((h, earlier["to_s"], len(d["beats"])), (earlier, reach, 2), d["beats"])
                seen["reached"] += 1
            elif silence > 1 or where == "before":
                if where == "before" and silence < 1:
                    return  # there is no beat before it, so either way of holding it is judged by DIA-1 to DIA-3
                self.assertEqual(h["words"], "", d["beats"])
                self.assertTrue(h["from_s"] - 0.35 - E <= at < h["to_s"] + E, (at, h))
                self.assertTrue(0.3 - E <= h["to_s"] - h["from_s"] <= 6 + E, h)
                if earlier is not None:
                    p, q = (0, first - 1) if where == "between" else (first, first + 2)
                    self.assertEqual(earlier["to_s"], ends(words, p, q), d["beats"])
                seen["a beat without words"] += 1
                seen["long silence"] += silence > 6

        check()
        for case, least in (("reached", 3), ("a beat without words", 20), ("long silence", 8)):
            self.assertGreaterEqual(seen[case], least, dict(seen))

    def test_DIA11_a_second_visual_divides_the_beat_at_the_nearest_word(self):
        seen = Counter()

        @prop(60)
        @given(n=st.integers(2, 8), at=st.integers(0, 500), gap=st.sampled_from((0.6, 0.7)))
        def check(n, at, gap):
            words = said_words([(0.0, gap, "") for i in range(n)])  # no silences: only the visual decides
            length = r2(words[-1]["to_s"] + 0.5)
            second = r2(min(0.35 + at / 100, length - 0.1))
            d = X.build(X.measured(length, words),
                        answer([X.beat(0, n - 1)], [X.visual(0.0, "first thing"), X.visual(second, "other thing")]))
            after = lambda k: words[k + 1]["from_s"] if k + 1 < n else length
            can = [k for k in range(1, n) if words[k]["from_s"] >= 0.3 and after(n - 1) - words[k]["from_s"] >= 0.3]
            away = sorted((abs(words[k]["from_s"] - second), k) for k in can)
            assume(len(away) == 1 or away[1][0] - away[0][0] > 0.02)
            k = away[0][1]
            assume(away[0][0] <= 0.3)
            self.assertEqual(shape_of(d), [
                (0.0, ends(words, 0, k - 1), " ".join(w["word"] for w in words[:k])),
                (words[k]["from_s"], ends(words, k, n - 1), " ".join(w["word"] for w in words[k:]))], (second, d["beats"]))
            self.assertEqual([b["visual"]["shows"] for b in d["beats"]], ["first thing", "other thing"])
            seen[min(k, 3)] += 1

        check()
        self.assertGreaterEqual(min(seen[1], seen[2], seen[3]), 4, dict(seen))


class Cut(unittest.TestCase):
    def test_DIA9_cut(self):
        seen = Counter()

        @prop(120)
        @given(sizes=st.lists(st.integers(1, 5), min_size=2, max_size=4),
               silences=st.lists(st.sampled_from((0.0, 0.05, 0.3, 0.8, 1.6, 3.0)), min_size=4, max_size=4),
               picks=st.lists(st.tuples(st.integers(0, 7), st.sampled_from(
                   (-0.8, -0.52, -0.49, -0.3, -0.11, -0.09, -0.05, 0.0, 0.05, 0.3, 0.49, 0.52, 0.8, 1.4))),
                   min_size=1, max_size=4))
        def check(sizes, silences, picks):
            spans, beats, i = [], [], 0
            for k, size in enumerate(sizes):
                spans += [(r2(0.9 + silences[k]) if k == 0 else silences[k], 0.4, "")] + [(0.0, 0.4, "")] * (size - 1)
                beats.append(X.beat(i, i + size - 1))
                i += size
            words = said_words(spans)
            length = r2(words[-1]["to_s"] + 2.0)
            edges = [e for b in beats for e in (words[b["w"][0]]["from_s"], words[b["w"][1]]["to_s"])]
            cuts = sorted({r2(min(max(edges[i % len(edges)] + off, 0.01), length)) for i, off in picks})
            m = R.check_measure(X.measured(length, words, cuts=cuts))
            d = X.build(m, answer(beats))
            sure, either = cut_flags([(b["from_s"], b["to_s"]) for b in d["beats"]], m["cuts"])
            got = {i for i, b in enumerate(d["beats"]) if b["cut"]}
            self.assertLessEqual(sure, got, (cuts, shape_of(d), got))
            self.assertLessEqual(got - sure, set().union(set(), *either), (cuts, shape_of(d), got))
            for pair in either:
                self.assertTrue(pair & got, (cuts, shape_of(d), got))
            seen["no beat has it"] += not got
            seen["several"] += len(got) > 1
            seen["without"] += len(got) < len(d["beats"])

        check()
        for case in ("no beat has it", "several", "without"):
            self.assertGreaterEqual(seen[case], 8, dict(seen))


def marks_of(words):
    """DIA-10: the letters that stand out, word by word; None where the number is too near the limit to say."""
    db = statistics.median(w["db"] for w in words)
    hz = statistics.median([w["hz"] for w in words if w["hz"]] or [0])
    each = [(w["to_s"] - w["from_s"]) / (len(w["word"]) + 1) for w in words]
    pace = statistics.median(each)
    out = []
    for w, t in zip(words, each):
        out.append({"L": abs(w["db"] - db) >= 3 - 1e-9,
                    "H": bool(w["hz"] and hz) and abs(12 * math.log2(w["hz"] / hz)) >= 3 - 1e-9,
                    "S": None if abs(t - 1.6 * pace) < 1e-6 else t > 1.6 * pace,
                    "P": w["pause_s"] >= 0.2 - 1e-9})
    return out


def lines_of(content):
    text = "\n".join(p["text"] for p in content if p["type"] == "text")
    text = text[text.index("\nWords:\n"):]
    return text, re.findall(r"^(\d+) (\d+\.\d\d) (\S+)(?: \[([^\]]*)\])?$", text, re.M)


class Seen(unittest.TestCase):
    def test_DIA10_what_the_model_sees(self):
        seen = Counter()
        one = st.tuples(st.sampled_from((0.0, 0.1, 0.19, 0.2, 0.5)),                       # pause before
                        st.sampled_from((0.2, 0.31, 0.32, 0.4, 0.4, 0.4, 0.63, 0.65, 0.9)),  # length
                        st.sampled_from((-20, -20, -20, -18, -17, -23, -22, -10)),           # loudness
                        st.sampled_from((0, 200, 200, 200, 236, 239, 168, 167, 300)),        # pitch
                        st.sampled_from(("tree", "tree", "tree", "abc", "elephant", "abcdefghijklmnop")))

        @prop(80)
        @given(spoken=st.lists(one, min_size=1, max_size=12), onsets=st.integers(0, 90), cuts=st.integers(0, 60),
               given_files=st.tuples(st.booleans(), st.booleans(), st.integers(0, 3)))
        def check(spoken, onsets, cuts, given_files):
            words, t = [], 0.0
            for pause, length, db, hz, text in spoken:
                t = r2(t + pause)
                words.append(dict(X.word(t, t + length, text), db=db, hz=hz, pause_s=pause))
                t = r2(t + length)
            m = X.measured(30.0, words, [(r2(i * 0.3 + 0.07), -9.0, "high") for i in range(onsets)],
                           [r2(i * 0.4 + 0.13) for i in range(cuts)])
            clip, novoice, sheets = given_files
            want = []
            if clip:
                m["clip"] = "data:video/mp4;base64,Q0xJUA=="
                want.append(m["clip"])
            if novoice:
                m["novoice"] = "data:video/mp4;base64,Tk9WT0lDRQ=="
                want.append(m["novoice"])
            m["sheets"] = [f"data:image/jpeg;base64,U0hFRVQ{i}" for i in range(sheets)]
            want += m["sheets"]
            checked = R.check_measure(m)
            content = R.request(checked, R.words_of(checked))
            self.assertEqual(sorted(p[p["type"]]["url"] for p in content if p["type"] != "text"), sorted(want))
            text, lines = lines_of(content)
            self.assertEqual([(int(n), float(a), w) for n, a, w, _ in lines],
                             [(i, w["from_s"], w["word"]) for i, w in enumerate(words)], text)
            for (*_, got), expected, w in zip(lines, marks_of(words), words):
                got = {mark[0] for mark in got.split()}
                for letter, wanted in expected.items():
                    if wanted is not None:
                        self.assertEqual(letter in got, wanted, (letter, w, words))
                        seen[letter] += wanted
            times = [float(x) for x in re.findall(r"(\d+\.\d\d)\(", text)]
            self.assertEqual(times, [o[0] for o in checked["onsets"]], "every onset")
            after = text[text.index("Hard cuts:") + len("Hard cuts:"):].split("\n")[0]
            self.assertEqual([float(x) for x in re.findall(r"\d+\.\d\d", after)], checked["cuts"], "every cut")
            self.assertEqual((len(checked["onsets"]), len(checked["cuts"])), (onsets, cuts))

        check()
        for letter in "LHSP":
            self.assertGreaterEqual(seen[letter], 15, dict(seen))


if __name__ == "__main__":
    unittest.main()
