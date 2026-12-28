"""The reel diary: examples of real kinds of reels, the program as it is run, and problems() on broken diaries.
Expected values come from "Reel diary" in docs/INVARIANTS.md. Shared helpers for test_diary_rules.py live here.

The measuring program and the model are small fake programs that log each call. Stores are temporary."""
from __future__ import annotations

try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import contextlib
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from researcher import db as D, diary as R, talk_types as T  # noqa: E402
from tests import test_talk_types as TT  # noqa: E402

DAY = 86400
CODE = "7311122233"
META = {"reel": "ABCde12345", "link": "https://www.instagram.com/reel/ABCde12345/", "creator": "mira",
        "talk_type": "news", "topic": "money apps", "posted": "2026-12-20", "views": 123_456}

MEASURE = '''import json, os, sys, time
box = os.path.dirname(os.path.abspath(__file__))
asked = sys.stdin.read()
with open(os.path.join(box, "measure.log"), "a") as fh:
    fh.write(json.dumps(asked) + "\\n")
mode = open(os.path.join(box, "measure.mode")).read()
if mode == "crash":
    sys.stderr.write("boom\\nsecond line\\n")
    sys.exit(1)
if mode == "garbage":
    print("this is not json")
    sys.exit(0)
if mode == "slow":  # does not answer before its time is up
    time.sleep(8)
if mode == "meet":  # waits until a second program measures too, so that both are under way together
    open(os.path.join(box, "here.%d" % os.getpid()), "w").close()
    end = time.monotonic() + 1.5
    while time.monotonic() < end and len([n for n in os.listdir(box) if n.startswith("here.")]) < 2:
        time.sleep(0.01)
print(open(os.path.join(box, "m.json")).read())
'''

MODEL = '''import json, os, signal, sys
box = os.path.dirname(os.path.abspath(__file__))
body = sys.stdin.read()
with open(os.path.join(box, "model.log"), "a") as fh:
    fh.write(json.dumps(body) + "\\n")
mode = open(os.path.join(box, "model.mode")).read()
if mode == "fail":
    sys.stderr.write("the model is down\\n")
    sys.exit(1)
if mode == "garbage":
    print("no idea")
    sys.exit(0)
if mode == "kill":  # the program that asked dies in the middle of the call
    os.kill(os.getppid(), signal.SIGKILL)
    sys.exit(0)
print(open(os.path.join(box, "answer.json")).read())
'''


def word(a, b, text):
    return {"from_s": round(a, 2), "to_s": round(b, 2), "word": text, "db": 0, "hz": 0, "pause_s": 0}


def speech(*spans):
    """(start, seconds per word, "the words") for each stretch of speech."""
    out = []
    for start, each, text in spans:
        for i, w in enumerate(text.split()):
            out.append(word(start + i * each, start + (i + 0.9) * each, w))
    return out


def measured(length, words=(), onsets=(), cuts=(), changes=()):
    return {"length_s": length, "words": list(words), "onsets": [list(o) for o in onsets], "cuts": list(cuts),
            "changes": [list(c) for c in changes], "music_db": [-30] * int(length)}


def visual(at, shows, word_no=None, kind="screenshot"):
    return {"from": at, "to": at + 1.5, "kind": kind, "shows": shows, "word": word_no, "full": False}


def sound(at, name, kind="pop", on="word", word_no=None):
    return {"at": at, "class": kind, "name": name, "on": on, "word": word_no, "feeling": None}


def beat(first, last, **kw):
    return {"w": [first, last], "role": "claim", "emotion": "neutral", "emphasis": 1, "stress": [], "zoom": False,
            "music": "off", **kw}


def build(m, answer, meta=META):
    return R.build(R.check_measure(copy.deepcopy(m)), copy.deepcopy(answer), dict(meta))


def texts(diary):
    return " ".join(b["words"] for b in diary["beats"]).split()


def sounds_of(diary):
    return {s["name"]: (b, s) for b in diary["beats"] for s in b["sounds"]}


def visuals_of(diary):
    return [(b, b["visual"]) for b in diary["beats"] if b["visual"]]


# A normal reel: a hook, a breath, the explanation. One screenshot on a cut, a whoosh that starts before that cut.
NEWS = measured(12.0, speech((0.2, 0.4, "Stop paying for these apps."), (2.8, 0.45, "Here is why it matters to you."),
                             (6.5, 0.35, "The new one does it all for free so switch today.")),
                onsets=[(2.3, -12.0, "high"), (6.52, -8.0, "low")], cuts=[2.6, 6.4], changes=[(2.6, 0.9), (8.1, 0.5)])
# word numbers count from 0, as in the request to the model
NEWS_ANSWER = {
    "beats": [beat(0, 4, role="hook", emotion="urgent", emphasis=3, stress=[1], zoom=True),
              beat(5, 11, role="proof", emotion="serious"),
              beat(12, 22, role="cta", emotion="excited", emphasis=2, stress=[12])],
    "visuals": [visual(2.7, "a price page", 5)],
    "sounds": [sound(2.35, "swish", "whoosh", "cut"), sound(6.55, "hit", "impact", "word", 12)],
    "pattern": ["a price is shown when money is named"], "talk_type": "news", "topic": "money apps"}


class Reels(unittest.TestCase):
    def test_a_normal_reel(self):
        d = build(NEWS, NEWS_ANSWER)
        self.assertEqual(d["schema"], "reel-diary/1")
        self.assertEqual((d["reel"], d["link"], d["creator"], d["views"]), ("ABCde12345", META["link"], "mira", 123_456))
        self.assertEqual(texts(d), [w["word"] for w in NEWS["words"]])
        self.assertEqual([(b["role"], b["emotion"], b["emphasis"]) for b in d["beats"]],
                         [("hook", "urgent", 3), ("proof", "serious", 1), ("cta", "excited", 2)])
        self.assertEqual(d["beats"][0]["stress"], ["paying"])
        (b, v), = visuals_of(d)
        self.assertEqual((v["from_s"], v["on_word"], v["offset_s"], v["shows"]), (2.6, "Here", -0.2, "a price page"),
                         "the cut within 0.3 s of the time of the model")
        self.assertIs(b, d["beats"][1])
        heard = sounds_of(d)
        self.assertEqual(set(heard), {"swish", "hit"})
        swish, hit = heard["swish"][1], heard["hit"][1]
        self.assertEqual((swish["hit_s"], swish["db_vs_voice"]), (2.3, -12.0))
        self.assertEqual((hit["hit_s"], hit["offset_s"], hit["db_vs_voice"]), (6.52, 0.02, -8.0))
        self.assertEqual(d["summary"], {"pattern": NEWS_ANSWER["pattern"], "effects_per_min": 10.0, "quiet_share": 0.0,
                                        "sound_classes": {"whoosh": 1, "impact": 1}})

    def test_a_whoosh_that_starts_before_its_cut_belongs_to_what_it_leads_into(self):
        m = measured(10.0, speech((0.2, 0.5, "one two three four five six"), (4.6, 0.5, "now look at this thing")),
                     onsets=[(3.9, -10.0, "high", 4.5)], cuts=[4.5])
        d = build(m, {"beats": [beat(0, 5), beat(6, 10)], "visuals": [], "sounds": [sound(3.95, "swish", "whoosh", "cut")]})
        b, s = sounds_of(d)["swish"]
        self.assertEqual(b["words"], "now look at this thing")
        self.assertEqual((s["start_s"], s["hit_s"], s["offset_s"], s["on"]), (3.9, 4.5, 0.0, "cut"))
        self.assertLess(s["start_s"], b["from_s"])

    def test_a_beat_with_two_visuals_that_are_far_apart_is_cut_in_two(self):
        m = measured(8.0, speech((0.2, 0.45, "first we open the app and then we open the second app too")),
                     cuts=[0.3, 3.8])
        d = build(m, {"beats": [beat(0, 12)], "visuals": [visual(0.3, "app one", 0), visual(3.8, "app two", 8)], "sounds": []})
        self.assertEqual([v["shows"] for _, v in visuals_of(d)], ["app one", "app two"])
        self.assertEqual([v["from_s"] for _, v in visuals_of(d)], [0.3, 3.8])
        self.assertEqual(texts(d), [w["word"] for w in m["words"]])

    def test_two_visuals_that_cannot_have_a_beat_each_are_told_as_one(self):
        d = build(measured(3.0, [word(0.2, 1.9, "wow")]),
                  {"beats": [beat(0, 0)], "visuals": [visual(0.3, "red car", 0), visual(0.45, "blue car", 0)], "sounds": []})
        (_, v), = visuals_of(d)
        self.assertIn("red car", v["shows"])
        self.assertIn("blue car", v["shows"])

    def test_talkers_with_very_long_and_very_short_words(self):
        fast = " ".join(f"w{i}" for i in range(60))
        for name, m in (("fast", measured(9.0, speech((0.0, 0.12, fast)))),
                        ("slow", measured(30.0, speech((0.5, 1.8, "this is a very slow and careful way of talking to you")))),
                        ("mixed", measured(20.0, [word(0, 0.05, "a"), word(0.05, 4.9, "sooooo"), word(5.0, 5.1, "b"),
                                                  word(5.1, 10.9, "loooong"), word(11.0, 11.01, "c")]))):
            with self.subTest(name):
                n = len(m["words"])
                d = build(m, {"beats": [beat(0, n - 1)], "visuals": [], "sounds": []})
                self.assertEqual(texts(d), [w["word"] for w in m["words"]])
                for b in d["beats"]:
                    self.assertTrue(0.295 <= b["to_s"] - b["from_s"] <= 6.005, b)
                    self.assertLessEqual(len(b["words"].split()), 14)

    def test_long_silences_around_little_speech(self):
        m = measured(40.0, speech((14.0, 0.4, "wait for it")), onsets=[(2.0, -5.0, "low"), (33.0, -6.0, "high")])
        d = build(m, {"beats": [beat(0, 2)], "visuals": [visual(25.0, "a dog", None, "meme")],
                      "sounds": [sound(2.0, "early", "boom", "pause"), sound(33.0, "late", "ding", "pause")]})
        self.assertEqual(texts(d), ["wait", "for", "it"])
        self.assertEqual(set(sounds_of(d)), {"early", "late"})
        self.assertEqual([v["shows"] for _, v in visuals_of(d)], ["a dog"])
        for b in d["beats"]:
            self.assertLessEqual(b["to_s"] - b["from_s"], 6.005)
            if not b["words"]:
                self.assertTrue(b["visual"] or b["sounds"], b)
                self.assertEqual((b["emphasis"], b["stress"]), (0, []))

    def test_a_reel_without_any_speech(self):
        m = measured(15.0, onsets=[(1.0, -3.0, "low"), (9.0, -3.0, "low")], cuts=[1.0, 9.0])
        d = build(m, {"beats": [], "visuals": [visual(1.0, "a title", None, "text"), visual(9.1, "a logo", None, "logo")],
                      "sounds": [sound(1.0, "a", "boom", "cut"), sound(9.0, "b", "ding", "visual")]})
        self.assertEqual(texts(d), [])
        self.assertEqual([(v["shows"], v["from_s"], v["on_word"], v["offset_s"]) for _, v in visuals_of(d)],
                         [("a title", 1.0, None, None), ("a logo", 9.0, None, None)])
        self.assertEqual({n: s["offset_s"] for n, (_, s) in sounds_of(d).items()}, {"a": 0.0, "b": 0.0})
        self.assertEqual(d["summary"]["effects_per_min"], 8.0)

    def test_only_one_beat_in_15_seconds_can_be_of_the_highest_weight(self):
        m = measured(30.0, speech(*[(i * 5.0, 0.5, f"part{i} of the reel") for i in range(6)]))
        d = build(m, {"beats": [beat(4 * i, 4 * i + 3, emphasis=3, stress=[4 * i]) for i in range(6)], "visuals": [], "sounds": []})
        self.assertEqual(sorted(b["emphasis"] for b in d["beats"]), [2, 2, 2, 2, 3, 3])

    def test_the_highest_weight_without_a_stressed_word(self):
        """DIA-4: of two beats marked 3 in a reel of 10 s, one stays 3 and the one above the limit becomes 2."""
        m = measured(10.0, speech((0.2, 0.5, "one two three four"), (5.0, 0.5, "five six seven eight")))
        d = build(m, {"beats": [beat(0, 3, emphasis=3), beat(4, 7, emphasis=3)], "visuals": [], "sounds": []})
        self.assertEqual(sorted(b["emphasis"] for b in d["beats"]), [2, 3], d["beats"])

    def test_a_beat_without_words_has_a_visual_or_a_sound_in_it(self):
        # DIA-2: a reel nobody talks in, one visual at the start and one whoosh near the end
        d = build(measured(12.01), {"beats": [], "visuals": [visual(0.0, "a screenshot of a chart")],
                                    "sounds": [sound(11.56, "a whoosh")]})
        empty = [(b["from_s"], b["to_s"]) for b in d["beats"]
                 if not b["words"] and not b["visual"] and not b["sounds"]]
        self.assertEqual(empty, [])

    def test_a_visual_takes_a_change_of_the_picture_only_after_the_first_moment(self):
        """DIA-5: a cut within 0.3 s counts at any time; a change of the picture only when the model's time is over 0.3 s."""
        cases = (  # the model's time, cuts, changes of the picture, from_s
            (0.01, [], [(0.2, 0.9)], 0.01),
            (0.29, [], [(0.5, 0.9)], 0.29),
            (0.3, [], [(0.5, 0.9)], 0.3),
            (0.31, [], [(0.5, 0.9)], 0.5),
            (0.4, [], [(0.2, 0.9)], 0.2),
            (2.0, [], [(2.2, 0.9)], 2.2),
            (0.0, [0.1], [], 0.1),
            (0.2, [0.4], [(0.25, 0.9)], 0.4),
            (2.0, [2.25], [(2.05, 0.9)], 2.25))
        for at, cuts, changes, want in cases:
            with self.subTest(at=at, cuts=cuts, changes=changes):
                d = build(measured(8.0, cuts=cuts, changes=changes),
                          {"beats": [], "visuals": [visual(at, "a screenshot of a chart")], "sounds": []})
                self.assertEqual([b["visual"]["from_s"] for b in d["beats"] if b["visual"]], [want])

    def test_only_the_parts_of_a_long_beat_with_a_stressed_word_keep_its_weight(self):
        """DIA-4: a long beat of the model told in parts; a part without a word stressed in it has at most 1."""
        said = [f"w{i}" for i in range(30)]
        m = measured(40.0, speech((0.2, 0.35, " ".join(said))))
        for weight, stress in ((2, [20]), (3, [20]), (2, []), (3, [])):
            with self.subTest(weight=weight, stress=stress):
                d = build(m, {"beats": [beat(0, 29, emphasis=weight, stress=stress)], "visuals": [], "sounds": []})
                parts = d["beats"]
                self.assertGreaterEqual(len(parts), 3, parts)
                for part in parts:
                    if any(said[i] in part["words"].split() for i in stress):
                        self.assertEqual((part["emphasis"], part["stress"]), (weight, ["w20"]), part)
                    else:
                        self.assertLessEqual(part["emphasis"], 1, part)
                        self.assertEqual(part["stress"], [], part)

    def test_a_beat_told_whole_keeps_its_weight_when_the_model_stressed_a_word_of_another(self):
        """DIA-4: a beat that is not told in parts has the weight the model gave."""
        m = measured(10.0, speech((0.2, 0.5, "one two"), (5.0, 0.5, "three four")))
        d = build(m, {"beats": [beat(0, 1, emphasis=2), beat(2, 3, emphasis=2, stress=[0])], "visuals": [], "sounds": []})
        self.assertEqual([b["emphasis"] for b in d["beats"]], [2, 2], d["beats"])

    def test_no_kind_of_long_dash_is_in_a_text(self):
        """DIA-8: texts are without long dashes, U+2012 to U+2015, U+2E3A and U+2E3B."""
        for dash in ("\u2012", "\u2013", "\u2014", "\u2015", "\u2e3a", "\u2e3b"):
            with self.subTest(dash=hex(ord(dash))):
                d = build(NEWS, {**NEWS_ANSWER, "topic": f"money {dash} apps"})
                self.assertNotIn(dash, d["topic"])
                d = build(NEWS, {**NEWS_ANSWER, "pattern": [f"a price {dash} then the app"],
                                 "visuals": [visual(2.0, f"a chart {dash} of prices")]})
                self.assertNotIn(dash, json.dumps([d["summary"]["pattern"], [b["visual"] for b in d["beats"]]],
                                                  ensure_ascii=False))

    def test_the_change_of_the_picture_is_used_when_no_cut_is_near(self):
        m = measured(10.0, speech((0.2, 0.5, "one two three four five six seven eight")), cuts=[5.0],
                     changes=[(1.9, 0.2), (2.2, 0.7), (2.4, 0.4)])
        d = build(m, {"beats": [beat(0, 7)], "visuals": [visual(2.1, "a chart", 3)], "sounds": []})
        self.assertEqual([v["from_s"] for _, v in visuals_of(d)], [2.2])

    def test_an_answer_that_is_not_a_diary_is_unreadable(self):
        for answer in (None, "text", 7, []):
            with self.subTest(answer=answer):
                try:
                    d = build(NEWS, answer)
                except R.Unreadable:
                    continue
                self.assertEqual(texts(d), [w["word"] for w in NEWS["words"]])

    def test_a_measurement_that_cannot_be_used_is_unreadable(self):
        for m in ({"error": "no video"}, {}, None, [], "x", {"length_s": 0, "words": []}):
            with self.subTest(m=m), self.assertRaises(R.Unreadable):
                R.check_measure(m)


class Broken(unittest.TestCase):
    """problems() on a good diary that is then broken in exactly one rule."""

    def setUp(self):
        self.good = build(NEWS, NEWS_ANSWER)
        self.words = [w["word"] for w in NEWS["words"]]

    def test_a_good_diary_has_no_problem(self):
        self.assertEqual(R.problems(self.good, self.words), [])
        self.assertEqual(R.problems(self.good), [])

    def check(self, rule, change, words=True):
        d = copy.deepcopy(self.good)
        change(d, d["beats"])
        self.assertEqual(R.problems(d, self.words if words else None), [rule])

    def test_each_rule_broken_alone_is_named(self):
        def overlap(d, b):
            b[1]["to_s"] = b[2]["from_s"] + 0.2

        def lost_word(d, b):
            b[2]["words"] = b[2]["words"].rsplit(" ", 1)[0]

        def too_long(d, b):  # the last beat reaches past 6 s, inside the reel
            d["length_s"] = 14.0
            b[2]["to_s"] = b[2]["from_s"] + 6.4
            d["summary"]["effects_per_min"] = round(60 * 2 / 14.0, 2)

        def weight(d, b):
            b[1]["emphasis"] = 4

        def early_picture(d, b):
            v = b[1]["visual"]
            v["from_s"] = round(b[1]["from_s"] - 0.8, 2)
            v["offset_s"] = round(v["from_s"] - 2.8, 2)

        def late_sound(d, b):
            s = b[2]["sounds"][0]
            move = b[2]["to_s"] + 0.5 - s["hit_s"]
            s["hit_s"], s["offset_s"] = round(s["hit_s"] + move, 2), round(s["offset_s"] + move, 2)

        def sum_off(d, b):
            d["summary"]["quiet_share"] = 0.9

        def unknown_role(d, b):
            b[0]["role"] = "banter"

        for rule, change in (("DIA-1", overlap), ("DIA-2", lost_word), ("DIA-3", too_long), ("DIA-4", weight),
                             ("DIA-5", early_picture), ("DIA-6", late_sound), ("DIA-7", sum_off), ("DIA-8", unknown_role)):
            with self.subTest(rule=rule):
                self.check(rule, change)


class Box:
    """A temporary store, the two fake programs with their logs, and reels in the store."""

    def __init__(self, path, reels):
        self.path = path
        self.db_path = os.path.join(path, "s.sqlite")
        for name, text in (("measure.py", MEASURE), ("model.py", MODEL)):
            with open(os.path.join(path, name), "w") as fh:
                fh.write(text)
        self.set(measure="ok", model="ok", m=NEWS, answer=NEWS_ANSWER)
        with self.db() as db:
            TT.put(db, reels, time.time())

    def set(self, measure=None, model=None, m=None, answer=None):
        for name, text in (("measure.mode", measure), ("model.mode", model),
                           ("m.json", None if m is None else json.dumps(m)),
                           ("answer.json", None if answer is None else json.dumps(answer))):
            if text is not None:
                with open(os.path.join(self.path, name), "w") as fh:
                    fh.write(text)

    @contextlib.contextmanager
    def db(self):
        db = TT.quick_connect(self.db_path)
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def log(self, name):
        try:
            with open(os.path.join(self.path, name + ".log")) as fh:
                return [json.loads(line) for line in fh]
        except FileNotFoundError:
            return []

    def calls(self):
        return len(self.log("measure")), len(self.log("model"))

    def kept(self):
        with self.db() as db:
            return db.execute("SELECT COUNT(*) FROM diaries").fetchone()[0]

    def env(self, **extra):
        python = f'"{sys.executable}"'
        dead = "http://127.0.0.1:9"  # nothing listens there: a request that should not happen fails at once
        return _safe_env.subproc_env({
            "OCR_DB": self.db_path, "DIARY_MEASURE_COMMAND": f'{python} "{os.path.join(self.path, "measure.py")}"',
            "LLM_COMMAND": f'{python} "{os.path.join(self.path, "model.py")}"', "http_proxy": dead, "https_proxy": dead,
            "HTTPS_PROXY": dead, "HTTP_PROXY": dead, **extra})

    def start(self, *argv, **env):
        return subprocess.Popen([sys.executable, "-m", "researcher", *argv], cwd=_safe_env.ROOT, env=self.env(**env),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def run(self, *argv, **env):
        p = self.start(*argv, **env)
        out, err = p.communicate(timeout=60)
        return p.returncode, out, err

    @contextlib.contextmanager
    def here(self, **env):
        """The same programs and store, for calls made in this process."""
        with mock.patch.dict(os.environ, self.env(**env)), mock.patch.object(D, "DB_PATH", self.db_path), \
                mock.patch.object(D, "connect", TT.quick_connect):
            yield


def stored(iid=CODE, **kw):
    """A reel on TikTok, so that finding the clip reads no page."""
    return TT.reel("tt:" + iid if not iid.startswith(("tt:", "ig:", "yt:")) else iid, **{
        "platform": "tiktok", "url": f"https://www.tiktok.com/@someone/video/{iid.split(':')[-1]}",
        "answer": "news", "quote": "OpenAI released", "title": "OpenAI released a new model today", **kw})


@contextlib.contextmanager
def box(reels=None):
    with tempfile.TemporaryDirectory() as td:
        yield Box(td, [stored()] if reels is None else reels)


def one_object(test, out):
    value = json.loads(out)
    test.assertIsInstance(value, dict)
    return value


def is_failure(test, value, reel=CODE):
    test.assertEqual(set(value), {"schema", "reel", "error"}, value)
    test.assertEqual((value["schema"], value["reel"]), ("reel-diary/1", reel), value)
    test.assertTrue(1 <= len(value["error"]) <= 200, value)
    test.assertEqual(len(value["error"].splitlines()), 1, value)


def spaced(*spans):
    """Words w0, w1, ... from (start, end)."""
    return [word(a, b, f"w{i}") for i, (a, b) in enumerate(spans)]


def told(words, beats, length=12.0, visuals=(), sounds=(), cuts=(), meta=META):
    return build(measured(length, words, cuts=cuts),
                 {"beats": beats, "visuals": list(visuals), "sounds": list(sounds)}, meta)


def spans_of(d):
    return [(b["from_s"], b["to_s"], b["words"]) for b in d["beats"]]


class Anchors(unittest.TestCase):
    """DIA-6: what a sound lies on."""

    WORDS = spaced((1.0, 1.4), (1.4, 1.8), (2.6, 3.0), (3.0, 3.4))   # a pause of 0.8 s after w1, silence after w3

    def one(self, at, on, kind="pop", **kw):
        d = told(self.WORDS, [beat(0, 1), beat(2, 3)], sounds=[sound(at, "s", kind, on)], **kw)
        b, s = sounds_of(d)["s"]
        return b["words"], s["on"], s["offset_s"], s["hit_s"]

    def test_what_the_model_says_counts_when_it_is_there(self):
        for at, on, kw, offset in ((2.75, "word", {}, 0.15), (2.55, "pause", {}, 0.75), (2.75, "cut", {"cuts": [3.2]}, -0.45),
                                   (2.75, "visual", {"visuals": [visual(3.0, "a")]}, -0.25)):
            with self.subTest(on=on):
                self.assertEqual(self.one(at, on, **kw), ("w2 w3", on, offset, at))  # 2.55 is still in the pause

    def test_when_it_is_not_there_the_nearest_thing_is_taken(self):
        cases = (("no visual at all", "visual", {}, ("word", 0.05)),
                 ("the visual is over 1 s away", "visual", {"visuals": [visual(3.7, "a")]}, ("word", 0.05)),
                 ("the cut is over 0.5 s away", "cut", {"cuts": [3.3]}, ("word", 0.05)),
                 ("a cut nearer than the word", None, {"cuts": [2.67]}, ("cut", -0.02)),
                 ("a visual nearer than the word", "nothing known", {"visuals": [visual(2.66, "a")]}, ("visual", -0.01)))
        for name, on, kw, want in cases:
            with self.subTest(name):
                self.assertEqual(self.one(2.65, on, **kw)[1:3], want)

    def test_a_visual_over_one_second_away_is_not_what_a_sound_lies_on(self):
        """DIA-6: no words, no cut, no pause: a visual 3 s before the sound is not there, so on and offset_s are null."""
        d = build(measured(10.0), {"beats": [], "visuals": [visual(0.0, "a")], "sounds": [sound(3.0, "s", on="visual")]})
        s = sounds_of(d)["s"][1]
        self.assertEqual((s["on"], s["offset_s"]), (None, None))

    def test_a_pause_is_counted_from_the_end_of_the_speech(self):
        self.assertEqual(self.one(2.55, "pause"), ("w2 w3", "pause", 0.75, 2.55))
        d = told(self.WORDS, [beat(0, 1), beat(2, 3)], sounds=[sound(4.0, "late", on="pause")])
        s = sounds_of(d)["late"][1]
        self.assertEqual((s["on"], s["offset_s"]), ("pause", 0.6), "the pause after the last word")

    def test_a_pause_is_over_when_the_next_word_has_started(self):
        """DIA-6: the pause of 0.8 s after w1 is there for a sound that is not after the start of w2, at 2.6."""
        self.assertEqual(self.one(2.6, "pause")[1:3], ("pause", 0.8))
        for at in (2.61, 2.62):
            with self.subTest(at=at):
                self.assertEqual(self.one(at, "pause")[1:3], ("word", round(at - 2.6, 2)))

    def test_nothing_to_lie_on(self):
        d = told(spaced((3.0, 3.4), (3.4, 3.8)), [beat(0, 1)], sounds=[sound(0.5, "s", on="word")])
        b, s = sounds_of(d)["s"]
        self.assertEqual((b["words"], s["on"], s["offset_s"]), ("", None, None))

    def test_a_stressed_word_is_the_word(self):
        d = told(self.WORDS, [beat(0, 1), beat(2, 3, stress=[3])], sounds=[sound(2.75, "s", on="word")])
        self.assertEqual(sounds_of(d)["s"][1]["offset_s"], -0.25)

    # two beats without a pause: a sound belongs to the beat that has the moment it hits
    TALK = [word(0.4 * i, 0.4 * (i + 1), f"w{i}") for i in range(20)]

    def lead(self, at, kind="whoosh", on="cut", **kw):
        d = told(self.TALK, [beat(0, 9), beat(10, 19)], sounds=[sound(at, "s", kind, on)], **kw)
        b, s = sounds_of(d)["s"]
        return b["from_s"], s["hit_s"]

    def test_a_whoosh_or_riser_does_not_reach_ahead_to_a_cut_or_a_visual(self):
        for kind in ("whoosh", "riser"):
            with self.subTest(kind):
                self.assertEqual(self.lead(2.55, kind, cuts=[4.0]), (0.0, 2.55))
                self.assertEqual(self.lead(2.55, kind, "visual", visuals=[visual(4.0, "a")]), (0.0, 2.55))

    def test_a_swell_takes_the_sound_to_the_beat_where_it_is_loudest(self):
        for kind in ("whoosh", "riser"):
            with self.subTest(kind):
                d = build(measured(12.0, self.TALK, onsets=[(2.9, -6.0, "high", 4.0)], cuts=[4.0]),
                          {"beats": [beat(0, 9), beat(10, 19)], "visuals": [], "sounds": [sound(3.0, "s", kind, "cut")]})
                b, s = sounds_of(d)["s"]
                self.assertEqual((b["from_s"], s["start_s"], s["hit_s"]), (4.0, 2.9, 4.0))

class Edges(unittest.TestCase):
    def test_word_number_0_can_be_stressed_and_can_carry_a_visual(self):
        d = told(spaced((1.0, 1.4), (1.4, 1.8)), [beat(0, 1, emphasis=2, stress=[0])], visuals=[visual(1.0, "a", 0)])
        (b,) = d["beats"]
        self.assertEqual((b["stress"], b["visual"]["on_word"], b["visual"]["offset_s"]), (["w0"], "w0", 0.0))

    def test_where_a_visual_ends(self):
        words = [word(0.4 * i, 0.4 * (i + 1), f"w{i}") for i in range(10)]
        for given, want in ((2.7, 2.7), (2.0, 2.05), (0.0, 2.05), (2.03, 2.05), (99.0, 4.2)):
            with self.subTest(to=given):
                d = told(words, [beat(0, 9)], length=4.2, visuals=[dict(visual(2.0, "a"), to=given)])
                self.assertEqual(visuals_of(d)[0][1]["to_s"], want)

    def test_DIA11_where_a_beat_stops_being_fit(self):
        for name, words, parts in (
                ("14 words", [word(0.3 * i, 0.3 * (i + 1), f"w{i}") for i in range(14)], 1),
                ("15 words", [word(0.3 * i, 0.3 * (i + 1), f"w{i}") for i in range(15)], 2),
                ("5.70 s of speech", spaced((0.0, 2.0), (2.0, 4.0), (4.0, 5.7)), 1),
                ("5.72 s of speech", spaced((0.0, 2.0), (2.0, 4.0), (4.0, 5.72)), 2)):
            with self.subTest(name):
                d = told(words, [beat(0, len(words) - 1)])
                self.assertEqual(len(d["beats"]), parts, spans_of(d))

    def test_DIA11_a_beat_is_divided_where_the_rule_says(self):
        def cut_at(gaps=(), stops=()):
            words, t = [], 0.0
            for i in range(20):
                t = round(t + dict(gaps).get(i, 0), 2)
                words.append(word(t, t + 0.25, f"w{i}{dict(stops).get(i, '')}"))
                t = round(t + 0.25, 2)
            d = told(words, [beat(0, 19)])
            return [len(b["words"].split()) for b in d["beats"]]

        # p = 0, q = 19: the middle is 10
        self.assertEqual(cut_at(gaps=[(6, 0.4)]), [6, 14], "0.4 - 0.2 beats every plain place")
        self.assertEqual(cut_at(gaps=[(6, 0.1), (11, 0.0)], stops=[(12, ".")]), [13, 7], "a full stop adds 0.25")
        for mark in "?!,":
            self.assertEqual(cut_at(stops=[(7, mark)]), [8, 12], mark)
        # word 10 ends with a comma, so place 11 has 0.2
        self.assertEqual(cut_at(gaps=[(7, 0.3)], stops=[(10, ",")]), [11, 9], "0.15 against 0.2")
        self.assertEqual(cut_at(gaps=[(7, 0.4)], stops=[(10, ",")]), [7, 13], "0.25 against 0.2")

    def test_DIA11_a_short_beat_beside_full_ones_keeps_the_rules(self):
        words = [word(0.3 * i, 0.3 * (i + 1), f"w{i}") for i in range(14)]
        words.append(word(4.2, 4.3, "w14"))
        words += [word(4.32 + 0.3 * i, 4.62 + 0.3 * i, f"w{15 + i}") for i in range(14)]
        d = told(words, [beat(0, 13), beat(14, 14), beat(15, 28)])
        self.assertEqual(texts(d), [w["word"] for w in words])
        for b in d["beats"]:
            self.assertTrue(0.295 <= b["to_s"] - b["from_s"] <= 6.005 and len(b["words"].split()) <= 14, spans_of(d))
        self.assertEqual(R.problems(d, [w["word"] for w in words]), [])

    def test_DIA11_a_beat_ends_with_its_last_word_but_not_before_0_3_s(self):
        d = told(spaced((1.0, 1.1), (3.0, 3.5)), [beat(0, 0), beat(1, 1)])
        self.assertEqual(spans_of(d), [(1.0, 1.3, "w0"), (3.0, 3.5, "w1")])

    def test_DIA11_a_one_word_beat_cannot_be_divided(self):
        d = told(spaced((0.0, 1.5)), [beat(0, 0)], visuals=[visual(0.0, "first"), visual(1.0, "second")])
        (b,) = d["beats"]
        self.assertIn("first", b["visual"]["shows"])
        self.assertIn("second", b["visual"]["shows"])

    def test_DIA9_how_near_a_cut_has_to_be(self):
        words = spaced((2.0, 3.0), (6.0, 7.0))
        for cut, want in ((1.89, [True, False]), (1.48, [False, False]), (1.9, [True, False]), (3.5, [True, False]),
                          (3.52, [False, False]), (5.49, [False, False]), (5.51, [False, True]), (7.5, [False, True]),
                          (7.52, [False, False])):
            with self.subTest(cut=cut):
                d = told(words, [beat(0, 0), beat(1, 1)], cuts=[cut])
                self.assertEqual([b["cut"] for b in d["beats"]], want)
        d = told(spaced((2.0, 3.0), (3.0, 4.0)), [beat(0, 0), beat(1, 1)], cuts=[2.95])
        self.assertEqual([b["cut"] for b in d["beats"]], [False, True], "it belongs to the later one of the two")

    def test_DIA8_type_and_topic_and_control_signs(self):
        words = spaced((0.0, 1.0))
        for store, model, want in (("news", "camera", "news"), (None, "camera", "camera"), (None, "x", None),
                                   ("product", None, "product")):
            with self.subTest(store=store, model=model):
                d = build(measured(3.0, words), {"beats": [beat(0, 0)], "talk_type": model},
                          {**META, "talk_type": store})
                self.assertEqual(d["talk_type"], want)
        for model, want in (("cheap phones", "cheap phones"), ("", "money apps"), (None, "money apps")):
            with self.subTest(topic=model):
                self.assertEqual(build(measured(3.0, words), {"beats": [beat(0, 0)], "topic": model})["topic"], want)
        d = build(measured(3.0, words), {"beats": [beat(0, 0)], "topic": "a\x80b\x9bc\x9fd", "pattern": ["x\x85y\x90z"]})
        for text in [d["topic"], *d["summary"]["pattern"]]:
            self.assertFalse([c for c in text if "\x00" <= c < " " or "\x7f" <= c <= "\x9f"], repr(text))


class Marks(unittest.TestCase):
    """DIA-10, each mark just below and at or above its limit. Five plain words set the median."""

    def marks(self, word_="tree", length=0.4, db=-20, hz=200.0, pause=0.0):
        words, t = [], 0.0
        for i in range(5):
            words.append(dict(word(t, t + 0.4, "tree"), db=-20, hz=200.0))
            t = round(t + 0.4, 2)
        t = round(t + pause, 2)
        words.append(dict(word(t, t + length, word_), db=db, hz=hz, pause_s=pause))
        m = R.check_measure(measured(10.0, words))
        text = R.request(m, R.words_of(m))[0]["text"]
        line = [x for x in text.split("\nWords:\n")[1].splitlines() if x.startswith("5 ")][0]
        self.assertTrue(line.startswith(f"5 {t:.2f} {word_}"), line)
        return "".join(sorted(x[0] for x in line.partition("[")[2].rstrip("]").split()))

    def test_loudness(self):
        for db, want in ((-18, ""), (-17, "L"), (-22, ""), (-23, "L")):
            self.assertEqual(self.marks(db=db), want, db)

    def test_pitch_in_semitones(self):
        for steps, want in ((2.9, ""), (3.05, "H"), (-2.9, ""), (-3.05, "H")):
            self.assertEqual(self.marks(hz=round(200 * 2 ** (steps / 12), 3)), want, steps)
        self.assertEqual(self.marks(hz=0.0), "", "no pitch was measured")

    def test_pause(self):
        for pause, want in ((0.19, ""), (0.2, "P")):
            self.assertEqual(self.marks(pause=pause), want, pause)

    def test_slow(self):
        for length, want in ((0.63, ""), (0.65, "S")):
            self.assertEqual(self.marks(length=length), want, length)

    def test_slow_is_time_for_each_letter(self):
        # the time divided by (letters + 1); the median is 0.4 / 5 = 0.08, so the limit is 0.128
        for text, length, want in (("abc", 0.51, ""), ("abc", 0.52, "S"), ("abcdefgh", 1.15, ""), ("abcdefgh", 1.16, "S")):
            self.assertEqual(self.marks(text, length), want, (text, length))


class AtTheLimit(unittest.TestCase):
    """problems(): a diary exactly at a limit is fine, just past it the rule is named."""

    def diary(self, spans=((0.0, 1.0),), length=30.0):
        beats = [{"from_s": a, "to_s": b, "words": f"w{i}", "role": "claim", "emotion": "neutral", "emphasis": 1,
                  "stress": [], "visual": None, "sounds": [], "cut": False, "zoom": False, "music": "off"}
                 for i, (a, b) in enumerate(spans)]
        return {"schema": "reel-diary/1", "talk_type": "news", "topic": "t", "length_s": length, "beats": beats,
                "summary": {"pattern": [], "effects_per_min": 0.0, "quiet_share": 1.0, "sound_classes": {}}}

    def summed(self, d):
        all_ = [s for b in d["beats"] for s in b["sounds"]]
        d["summary"].update(effects_per_min=round(60 * len(all_) / d["length_s"], 2),
                            quiet_share=round(sum(not b["visual"] and not b["sounds"] for b in d["beats"]) / len(d["beats"]), 2),
                            sound_classes={c: sum(s["class"] == c for s in all_) for c in {s["class"] for s in all_}})
        return d

    def both(self, rule, fine, past):
        self.assertEqual(R.problems(self.summed(fine)), [], (rule, "at the limit"))
        self.assertIn(rule, R.problems(self.summed(past)), (rule, "past the limit"))

    def test_DIA1(self):
        self.both("DIA-1", self.diary(((29.0, 30.05),)), self.diary(((29.0, 30.07),)))
        self.both("DIA-1", self.diary(((0.0, 1.0), (1.0, 2.0))), self.diary(((0.0, 1.02), (1.0, 2.0))))
        self.both("DIA-1", self.diary(((0.0, 1.0),)), self.diary(((-0.02, 1.0),)))

    def test_DIA3(self):
        self.both("DIA-3", self.diary(((1.0, 1.3),)), self.diary(((1.0, 1.28),)))
        self.both("DIA-3", self.diary(((1.0, 7.0),)), self.diary(((1.0, 7.02),)))
        fine, past = self.diary(), self.diary()
        fine["beats"][0]["words"] = " ".join(["a"] * 14)
        past["beats"][0]["words"] = " ".join(["a"] * 15)
        self.both("DIA-3", fine, past)

    def test_DIA4(self):
        def weighted(n, length):
            d = self.diary(tuple((i, i + 1.0) for i in range(n)), length)
            for b in d["beats"]:
                b["emphasis"] = 3
            return d

        for length, most in ((10.0, 1), (15.0, 1), (15.02, 2), (30.0, 2), (30.02, 3)):
            with self.subTest(length=length):
                self.both("DIA-4", weighted(most, length), weighted(most + 1, length))

    def visual_at(self, start):
        d = self.diary(((2.0, 3.0),))
        d["beats"][0]["visual"] = {"kind": "logo", "shows": "a", "from_s": start, "to_s": round(start + 0.5, 2),
                                   "on_word": "w0", "offset_s": round(start - 2.0, 2), "full": False}
        return d

    def test_DIA5(self):
        self.both("DIA-5", self.visual_at(1.65), self.visual_at(1.63))
        self.both("DIA-5", self.visual_at(2.98), self.visual_at(3.02))

    def sounded(self, *hits, kind="pop", on="word", level=-10.0):
        d = self.diary(((2.0, 3.0),))
        d["beats"][0]["sounds"] = [{"class": kind, "name": f"n{i}", "hit_s": t, "on": on, "offset_s": round(t - 2.0, 2),
                                    "feeling": None, "db_vs_voice": level} for i, t in enumerate(hits)]
        return d

    def test_DIA6(self):
        self.both("DIA-6", self.sounded(1.85), self.sounded(1.83))
        self.both("DIA-6", self.sounded(2.98), self.sounded(3.02))
        self.both("DIA-6", self.sounded(1.85, kind="whoosh", on="cut"), self.sounded(1.83, kind="whoosh", on="cut"))

    def test_DIA6_on_and_offset_are_null_together(self):
        fine, one, other = self.sounded(2.5), self.sounded(2.5), self.sounded(2.5)
        fine["beats"][0]["sounds"][0].update(on=None, offset_s=None)
        one["beats"][0]["sounds"][0].update(on=None)
        other["beats"][0]["sounds"][0].update(offset_s=None)
        self.both("DIA-6", fine, one)
        self.both("DIA-6", fine, other)

    def test_DIA6_a_swell_starts_at_or_before_its_hit_and_not_before_the_reel(self):
        def swell(start):
            d = self.sounded(2.5, kind="whoosh")
            d["beats"][0]["sounds"][0].update(start_s=start, sure=True)
            return d

        self.both("DIA-6", swell(2.5), swell(2.52))
        self.both("DIA-6", swell(0.0), swell(-0.02))

    def test_DIA7(self):
        for key, wrong in (("quiet_share", 0.98), ("effects_per_min", 0.02)):
            with self.subTest(key):
                past = self.summed(self.diary())
                past["summary"][key] = wrong
                self.assertIn("DIA-7", R.problems(past))
        fine, past = self.diary(), self.diary()
        fine["summary"]["pattern"], past["summary"]["pattern"] = ["a"] * 5, ["a"] * 6
        self.both("DIA-7", fine, past)

    def test_DIA8(self):
        for where, fine, past in (("role", None, "boss"), ("emotion", "urgent", "calm"), ("music", None, "loud")):
            with self.subTest(where):
                a, b = self.diary(), self.diary()
                a["beats"][0][where], b["beats"][0][where] = fine, past
                self.both("DIA-8", a, b)

    def test_DIA8_each_list_of_a_sound(self):
        for key, fine, wrong in (("class", "boom", "bang"), ("on", None, "beat"), ("feeling", "proud", "calm")):
            with self.subTest(key):
                a, b = self.sounded(2.5), self.sounded(2.5)
                a["beats"][0]["sounds"][0][key], b["beats"][0]["sounds"][0][key] = fine, wrong
                if key == "on":  # DIA-6: on and offset_s are null together
                    a["beats"][0]["sounds"][0]["offset_s"] = None
                self.both("DIA-8", a, b)

    def test_DIA8_texts(self):
        for name, text in (("long dash", "a\u2014b"), ("control sign", "a\x9bb"), ("two lines", "a\nb")):
            with self.subTest(name):
                a, b = self.diary(), self.diary()
                a["topic"], b["topic"] = "a-b", text
                self.both("DIA-8", a, b)


class Gaps(unittest.TestCase):
    """Behaviour that a mutation run showed no test to hold."""

    def keeps_length(self, d, words):
        self.assertEqual(texts(d), [w["word"] for w in words])
        for b in d["beats"]:
            self.assertTrue(0.295 <= b["to_s"] - b["from_s"] <= 6.005 and len(b["words"].split()) <= 14, spans_of(d))
        for a, b in zip(d["beats"], d["beats"][1:]):
            self.assertLessEqual(a["to_s"], b["from_s"] + 0.005, spans_of(d))

    def test_DIA10_the_band_of_an_onset_is_beside_its_time(self):
        m = R.check_measure(measured(10.0, onsets=[(1.0, -5, "low"), (2.5, -6, "mid"), (4.0, -7, "high")]))
        text = R.request(m, R.words_of(m))[0]["text"]
        for at, band in (("1.00", "low"), ("2.50", "mid"), ("4.00", "high")):
            self.assertRegex(text, rf"(?<![\d.]){at.replace('.', '[.]')}\([^()]*\b{band}\b[^()]*\)")

    def test_DIA10_the_number_behind_L_is_the_difference_with_its_sign(self):
        for base, other, want in ((-20, -23, -3), (-20, -16, 4), (-40, -47, -7), (-40, -35, 5)):
            with self.subTest(base=base, other=other):
                words = [dict(word(0.4 * i, 0.4 * (i + 1), "tree"), db=base) for i in range(5)]
                words.append(dict(word(2.0, 2.4, "tree"), db=other))
                m = R.check_measure(measured(10.0, words))
                line = R.request(m, R.words_of(m))[0]["text"].split("\n5 2.00 tree")[1].splitlines()[0]
                found = re.search(r"\bL([+-]\d+(?:[.]\d+)?)", line)
                self.assertIsNotNone(found, line)
                self.assertEqual(float(found.group(1)), want, line)

    def test_words_that_overlap_end_where_the_next_one_starts(self):
        words = [word(1.0, 2.0, "w0"), word(1.5, 2.5, "w1"), word(2.2, 2.8, "w2")]
        got = R.words_of(R.check_measure(measured(5.0, words)))
        self.assertEqual([(w["a"], w["b"]) for w in got], [(1.0, 1.5), (1.5, 2.2), (2.2, 2.8)])
        d = told(words, [beat(0, 0), beat(1, 1), beat(2, 2)], length=5.0)
        self.assertEqual(spans_of(d), [(1.0, 1.5, "w0"), (1.5, 2.2, "w1"), (2.2, 2.8, "w2")])

    TALK = [word(0.4 * i, 0.4 * (i + 1), f"w{i}") for i in range(10)]

    def heard(self, sounds, level=-5.0):
        d = build(measured(6.0, self.TALK, onsets=[(2.0, level, "high")]),
                  {"beats": [beat(0, 9)], "visuals": [], "sounds": sounds})
        return d["beats"][0]["sounds"]

    def test_the_same_effect_told_twice_is_one(self):
        got = self.heard([sound(1.9, "a", "pop"), sound(2.1, "b", "pop")])
        self.assertEqual([(s["class"], s["hit_s"]) for s in got], [("pop", 2.0)], got)

    def test_two_classes_at_one_onset_are_two_sounds_and_one_has_the_level(self):
        got = self.heard([sound(1.9, "a", "pop"), sound(2.1, "b", "click")])
        self.assertEqual(sorted((s["class"], s["hit_s"], s["db_vs_voice"]) for s in got),
                         [("click", 2.1, None), ("pop", 2.0, -5.0)], got)

    def test_the_level_of_a_sound_has_one_decimal(self):
        for level, want in ((-5.27, -5.3), (-12.04, -12.0), (3.16, 3.2)):
            self.assertEqual(self.heard([sound(2.0, "a")], level)[0]["db_vs_voice"], want, level)

    # DIA-11: fourteen words of 0.3 s are a full beat, and so are 5.7 s of speech
    @staticmethod
    def row(start, n, first):
        return [word(start + 0.3 * i, start + 0.3 * (i + 1), f"w{first + i}") for i in range(n)]

    def shared(self, words, sizes, length=None):
        beats, i = [], 0
        for k, n in enumerate(sizes):
            beats.append(beat(i, i + n - 1, role=R.ROLES[k]))
            i += n
        d = told(words, beats, length=length or round(words[-1]["to_s"] + 0.05, 2))
        self.keeps_length(d, words)
        return [len(b["words"].split()) for b in d["beats"]]

    def test_DIA11_a_short_beat_after_a_full_one_takes_its_last_word(self):
        words = self.row(0.0, 14, 0) + [word(4.2, 4.3, "w14")]
        self.assertEqual(self.shared(words, [14, 1]), [13, 2])

    def test_DIA11_a_short_beat_before_a_full_one_takes_its_first_word(self):
        words = [word(0.0, 0.1, "w0")] + self.row(0.1, 14, 1)
        self.assertEqual(self.shared(words, [1, 14]), [2, 13])

    def test_DIA11_a_short_beat_between_full_ones_takes_one_word_of_one_of_them(self):
        words = self.row(0.0, 14, 0) + [word(4.2, 4.3, "w14")] + self.row(4.3, 14, 15)
        self.assertIn(self.shared(words, [14, 1, 14]), ([13, 2, 14], [14, 2, 13]))

    def test_DIA11_a_short_last_beat_after_two_full_ones(self):
        words = self.row(0.0, 14, 0) + self.row(4.2, 14, 14) + [word(8.4, 8.5, "w28")]
        self.assertEqual(self.shared(words, [14, 14, 1]), [14, 13, 2])

    def test_DIA11_a_short_beat_beside_one_that_is_full_by_its_time(self):
        long_ = [word(0.0, 1.9, "w0"), word(1.9, 3.8, "w1"), word(3.8, 5.7, "w2")]
        self.assertEqual(self.shared(long_ + [word(5.7, 5.8, "w3")], [3, 1]), [2, 2])
        after = [word(0.0, 0.1, "w0"), word(0.1, 2.0, "w1"), word(2.0, 3.9, "w2"), word(3.9, 5.8, "w3")]
        self.assertEqual(self.shared(after, [1, 3]), [2, 2])

    def test_DIA11_a_second_visual_never_leaves_a_part_that_is_too_short(self):
        cases = (("near the last word", spaced((0.0, 0.6), (0.6, 1.2), (1.2, 1.3)), 1.2, 1.35),
                 ("near the second word", spaced((0.0, 0.1), (0.1, 0.7), (0.7, 1.3)), 0.1, 1.35),
                 ("two words", spaced((0.0, 0.8), (0.8, 0.9)), 0.8, 0.95))
        for name, words, at, length in cases:
            with self.subTest(name):
                d = told(words, [beat(0, len(words) - 1)], length=length,
                         visuals=[visual(0.0, "first thing"), visual(at, "other thing")])
                self.keeps_length(d, words)
                shown = " | ".join(b["visual"]["shows"] for b in d["beats"] if b["visual"])
                self.assertEqual((shown.count("first thing"), shown.count("other thing")), (1, 1), spans_of(d))

    def in_silence(self, spans, at, length):
        words = spaced(*spans)
        d = told(words, [beat(0, len(words) - 2), beat(len(words) - 1, len(words) - 1)], length=length,
                 sounds=[sound(at, "s", on="pause")])
        self.keeps_length(d, words)
        b, hit = sounds_of(d)["s"]
        self.assertTrue(b["from_s"] - 0.155 <= hit["hit_s"] < b["to_s"] + 0.005, spans_of(d))
        return d, b

    def test_DIA11_a_silence_just_below_a_second_and_the_six_seconds(self):
        d, b = self.in_silence(((0.0, 2.5), (2.5, 4.9), (5.85, 6.5)), 5.0, 7.0)
        self.assertEqual((b["words"], b["from_s"], b["to_s"], len(d["beats"])), ("w0 w1", 0.0, 5.85, 2), spans_of(d))
        d, b = self.in_silence(((0.0, 2.6), (2.6, 5.2), (6.15, 7.0)), 5.3, 7.5)
        self.assertEqual(b["words"], "", "reaching the next word would make it 6.15 s: " + str(spans_of(d)))
        self.assertEqual(d["beats"][0]["to_s"], 5.2)
        d, b = self.in_silence(((0.0, 2.8), (2.8, 5.7), (6.2, 7.0)), 5.75, 7.5)
        self.assertEqual((b["words"], d["beats"][0]["to_s"]), ("", 5.7), spans_of(d))

    def test_DIA11_a_silence_under_0_3_s_between_two_beats(self):
        d, b = self.in_silence(((0.0, 2.0), (2.0, 4.0), (4.25, 5.0)), 4.02, 5.5)
        self.assertEqual((b["words"], b["to_s"], len(d["beats"])), ("w0 w1", 4.25, 2), spans_of(d))

    def test_DIA11_a_silence_under_0_3_s_before_the_first_word(self):
        words = spaced((0.25, 1.0), (1.0, 2.0))
        d = told(words, [beat(0, 1)], length=3.0, sounds=[sound(0.02, "s")])
        self.keeps_length(d, words)
        self.assertEqual(len(d["beats"]), 1, spans_of(d))
        b, hit = sounds_of(d)["s"]
        self.assertTrue(hit["hit_s"] == 0.02 and b["from_s"] - 0.155 <= 0.02, spans_of(d))

    def test_DIA11_a_late_beat_is_not_divided_at_a_word_right_after_its_start(self):
        words = spaced((5.0, 5.1), (5.1, 5.7), (5.7, 6.3), (6.3, 6.9))
        d = told(words, [beat(0, 3)], length=8.0, visuals=[visual(5.0, "first thing"), visual(5.1, "other thing")])
        self.assertEqual(spans_of(d), [(5.0, 6.9, "w0 w1 w2 w3")])
        shows = d["beats"][0]["visual"]["shows"]
        self.assertIn("first thing", shows)
        self.assertIn("other thing", shows)

    def test_DIA11_a_late_beat_reaches_over_a_silence_of_0_6_s(self):
        words = spaced((20.0, 21.0), (21.0, 22.0), (22.6, 23.5))
        d = told(words, [beat(0, 1), beat(2, 2)], length=25.0, sounds=[sound(22.1, "s", on="pause")])
        self.assertEqual(spans_of(d), [(20.0, 22.6, "w0 w1"), (22.6, 23.5, "w2")])
        self.assertEqual([[x["name"] for x in b["sounds"]] for b in d["beats"]], [["s"], []])

    def test_a_short_last_beat_that_nothing_can_be_done_with(self):
        cases = (("one long word before", spaced((0.0, 5.6), (5.65, 5.8)), 5.8),
                 ("several beats before", spaced((0.0, 1.0), (1.0, 2.0), (2.0, 7.6), (7.65, 7.8)), 7.8))
        for name, words, length in cases:
            with self.subTest(name):
                try:
                    d = told(words, [beat(i, i) for i in range(len(words))], length=length)
                except R.Unreadable:
                    continue
                self.keeps_length(d, words)

    def test_answers_with_a_w_that_is_no_pair_of_numbers(self):
        words = self.TALK
        for w in (0, 7, -1, 2.5, "0-3", "", [], None, {}, [None, None], ["0", "3"], [3], [1, 2, 3], True):
            for name, beats in (("alone", [dict(beat(0, 9), w=w)]),
                                ("among good ones", [beat(0, 4), dict(beat(5, 9), w=w), beat(5, 9)])):
                with self.subTest(w=w, where=name):
                    try:
                        d = build(measured(6.0, words), {"beats": beats, "visuals": [visual(1.0, "a")],
                                                         "sounds": [sound(2.0, "s")]})
                    except R.Unreadable:
                        continue
                    self.keeps_length(d, words)


class Head(unittest.TestCase):
    """DK7 and DK8, and what a call leaves behind."""

    def calls(self):
        seen = []

        def measure(url):
            seen.append(url)
            return json.loads(json.dumps(NEWS))

        return seen, {"measure": measure, "ask": lambda content: json.loads(json.dumps(NEWS_ANSWER))}

    def page(self, link):
        doc = {"gql_data": {"shortcode_media": {"video_url": link}}}
        return '<script>s({"contextJSON":' + json.dumps(json.dumps(doc)) + "});</script>"

    def test_DK7_the_address_that_is_measured(self):
        item = {"id": "ig:ABC123", "platform": "instagram", "url": "https://www.instagram.com/reel/ABC123/",
                "extra": {"video_url": "https://cdn.example/stored.mp4"}}
        read = []

        def reader(answer):
            def get(url):
                read.append(url)
                return answer
            return get

        self.assertEqual(R.clip_link(item, get=reader((200, self.page("https://cdn.example/fresh.mp4")))),
                         "https://cdn.example/fresh.mp4")
        self.assertIn("instagram.com/reel/ABC123/", read[0])
        for answer in ((404, "gone"), (200, "<html>log in</html>"), (200, self.page(""))):
            with self.subTest(answer=answer[0], page=answer[1][:20]):
                self.assertEqual(R.clip_link(item, get=reader(answer)), "https://cdn.example/stored.mp4")

    def test_DK8_head(self):
        posted = 1_798_761_599  # 2026-12-31 23:59:59 UTC
        for views in (None, 0, 345_678):
            with self.subTest(views=views), box([stored("111111", creator="mira", views=views)]) as b, b.here(), \
                    b.db() as db:
                db.execute("UPDATE items SET published_at=?", (posted,))
                db.commit()
                (item,) = TT.items_of(db)
                seen, kw = self.calls()
                d = R.make(db, item, link=lambda it: it["url"], now_ts=posted + 2, **kw)
                link = "https://www.tiktok.com/@someone/video/111111"
                self.assertEqual((d["link"], d["creator"], d["views"], d["posted"]), (link, "mira", views, "2026-12-31"))
                self.assertEqual({k: d["measured"][k] for k in ("on", "checked")}, {"on": "2027-01-01", "checked": False})
                self.assertEqual(set(d["measured"]), {"by", "on", "checked"})
                self.assertEqual(seen, [link])

    def test_DK7_without_an_address_nothing_is_measured_and_nothing_counted(self):
        with box([stored("111111"), stored("222222")]) as b, b.here(DIARY_LIMIT="1"), b.db() as db:
            seen, kw = self.calls()
            now = int(time.time())
            for nothing in ("", None):
                out = R.get(db, "111111", link=lambda it: nothing, now_ts=now, **kw)
                is_failure(self, out, "111111")
            self.assertEqual(seen, [])
            out = R.get(db, "222222", link=lambda it: it["url"], now_ts=now, **kw)
            self.assertNotIn("error", out, "the one call of the day was still free")

    def test_DK3_an_unknown_link_is_named_by_its_code(self):
        with box() as b:
            for link, code in (("https://www.instagram.com/reel/Zz9_new-1/", "Zz9_new-1"),
                               ("https://www.instagram.com/p/Zz9abc/?igsh=x", "Zz9abc"),
                               ("https://www.tiktok.com/@who/video/7999999999999", "7999999999999"),
                               ("https://www.youtube.com/shorts/aB3dE5gH7iJ", "aB3dE5gH7iJ")):
                with self.subTest(link):
                    status, out, err = b.run("diary", "--reel", link, "--json")
                    self.assertEqual(status, 3, err)
                    is_failure(self, json.loads(out), code)

    def test_DK3_took_too_long_is_said_only_when_the_time_ran_out(self):
        for mode, late in (("slow", True), ("crash", False), ("garbage", False)):
            with self.subTest(mode), box() as b, b.here(), b.db() as db:
                b.set(measure=mode)
                with mock.patch.object(R, "MEASURE_SECONDS", 1 if late else 60):
                    out = R.get(db, CODE, now_ts=int(time.time()))
                is_failure(self, out)
                self.assertEqual("took too long" in out["error"], late, out["error"])
                self.assertEqual(b.calls()[1], 0)

    def test_DK2_a_call_that_is_over_holds_nothing_up(self):
        for how in ("ok", "fail"):
            with self.subTest(how), box([stored("111111"), stored("222222")]) as b, b.here(), b.db() as db:
                b.set(model=how)
                first = R.get(db, "111111", now_ts=int(time.time()))  # this process stays alive
                self.assertEqual("error" in first, how == "fail", first)
                db.commit()
                b.set(model="ok")
                p = b.start("diary", "--reel", "222222", "--json")
                try:
                    out, err = p.communicate(timeout=20)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.communicate()
                    self.fail("the next program waits for one that is done")
                self.assertEqual(p.returncode, 0, (out, err))


class Program(unittest.TestCase):
    def test_DK_a_diary_is_made_once_and_then_kept(self):
        with box() as b:
            code, out, err = b.run("diary", "--reel", "tt:" + CODE, "--json")
            self.assertEqual(code, 0, (out, err))
            first = one_object(self, out)
            self.assertEqual((first["schema"], first["reel"]), ("reel-diary/1", CODE))
            self.assertEqual(texts(first), [w["word"] for w in NEWS["words"]])
            self.assertEqual(b.calls(), (1, 1))
            self.assertEqual(json.loads(b.log("measure")[0]), {"url": f"https://www.tiktok.com/@someone/video/{CODE}"})
            b.set(measure="crash", model="fail")
            for name in (CODE, f"https://www.tiktok.com/@someone/video/{CODE}"):
                code, out, err = b.run("diary", "--reel", name, "--json", DIARY_LIMIT="0")
                self.assertEqual((code, json.loads(out)), (0, first), name)
            self.assertEqual((b.calls(), b.kept()), ((1, 1), 1))

    def test_DK3_each_way_of_failing_prints_one_object_and_keeps_nothing(self):
        cases = (("measure crashes", {"measure": "crash"}, CODE, {}),
                 ("measure prints no JSON", {"measure": "garbage"}, CODE, {}),
                 ("measure says why", {"m": {"error": "the video is private\nsecond line " + "x" * 500}}, CODE, {}),
                 ("no measuring program", {}, CODE, {"DIARY_MEASURE_COMMAND": ""}),
                 ("measuring program not there", {}, CODE, {"DIARY_MEASURE_COMMAND": "/no/such/program"}),
                 ("model fails", {"model": "fail"}, CODE, {}),
                 ("model talks", {"model": "garbage"}, CODE, {}),
                 ("unknown reel", {}, "9999999999", {}),
                 ("limit is 0", {}, CODE, {"DIARY_LIMIT": "0"}))
        for name, how, reel, env in cases:
            with self.subTest(name), box() as b:
                b.set(**how)
                code, out, err = b.run("diary", "--reel", reel, "--json", **env)
                self.assertEqual(code, 3, (out, err))
                is_failure(self, one_object(self, out), reel)
                self.assertEqual(b.kept(), 0)

    def test_DK3_wrong_arguments_end_with_2(self):
        with box() as b:
            for argv in ([], ["--json"], ["--reel"], ["--reel", CODE, "--nonsense"]):
                with self.subTest(argv=argv):
                    self.assertEqual(b.run("diary", *argv)[0], 2)
            self.assertEqual((b.calls(), b.kept()), ((0, 0), 0))

    def pick(self, b, *extra, **env):
        code, out, err = b.run("pick", "--talk-type", "news", "--platform", "tiktok", "--json", *extra, **env)
        return code, json.loads(out) if out else out

    def test_DK5_only_the_first_reel_of_a_pick_gets_a_diary(self):
        reels = [stored("111111", creator="a", views=900_000), stored("222222", creator="b", views=600_000),
                 stored("333333", creator="c", views=300_000)]
        with box(reels) as b:
            code, plain = self.pick(b)
            self.assertEqual((code, len(plain["references"]), b.calls()), (0, 3, (0, 0)))
            self.assertNotIn("diary", json.dumps(plain))
            code, full = self.pick(b, "--with-diary")
            self.assertEqual(code, 0)
            diary = full["references"][0].pop("diary")
            self.assertEqual((diary["schema"], diary["reel"]), ("reel-diary/1", "111111"))
            self.assertNotIn("error", diary)
            self.assertEqual(full, plain)
            self.assertEqual(b.calls(), (1, 1))
            self.assertEqual(self.pick(b)[1], plain, "the plain pick is the same when a diary is kept")

    def test_DK5_a_diary_that_cannot_be_made_is_said_in_the_first_reference(self):
        with box() as b:
            b.set(model="fail")
            code, plain = self.pick(b)
            code, full = self.pick(b, "--with-diary")
            self.assertEqual(code, 0)
            is_failure(self, full["references"][0].pop("diary"))
            self.assertEqual(full, plain)

    def test_DK5_other_ways_of_failing_leave_the_pick_as_it_was(self):
        reels = [stored("111111", creator="a", views=900_000), stored("222222", creator="b", views=600_000)]
        for name, how, env in (("measure crashes", {"measure": "crash"}, {}), ("limit 0", {}, {"DIARY_LIMIT": "0"})):
            with self.subTest(name), box(reels) as b:
                b.set(**how)
                _, plain = self.pick(b)
                code, full = self.pick(b, "--with-diary", **env)
                self.assertEqual((code, len(plain["references"])), (0, 2))
                is_failure(self, full["references"][0].pop("diary"), "111111")
                self.assertEqual(full, plain)
                self.assertEqual(b.kept(), 0)

    def test_DK2_what_DIARY_LIMIT_may_be(self):
        """DK2: a whole number >= 0, 2 when it is anything else, never above 10."""
        ids = [str(100000 + i) for i in range(12)]
        for setting, most in (("-1", 2), ("0", 0), ("abc", 2), ("3", 3), ("99", 10)):
            with self.subTest(DIARY_LIMIT=setting), box([stored(i) for i in ids]) as b, \
                    b.here(DIARY_LIMIT=setting), b.db() as db:
                now = int(time.time())
                made = [i for i in ids if "error" not in R.get(db, f"tt:{i}", now_ts=now)]
                self.assertEqual((len(made), b.calls()), (most, (most, most)))

    def test_DK5_nothing_picked_makes_nothing_and_the_exit_code_is_that_of_pick(self):
        with box() as b:
            code, plain = self.pick(b, "--days", "1")
            self.assertEqual((code, plain["references"]), (0, []))
            self.assertEqual(self.pick(b, "--days", "1", "--with-diary"), (0, plain))
            for extra in (["--days", "22"], ["--limit", "0"]):
                self.assertEqual(self.pick(b, *extra, "--with-diary"), (2, ""))
            self.assertEqual(self.pick(b, "--with-diary", OCR_DB=os.path.join(b.path, "none.sqlite")), (1, ""))
            self.assertEqual(b.calls(), (0, 0))

    def test_DK2_two_programs_at_once_stay_under_the_limit(self):
        for name, reels, asked, limit, kept in (("two reels, limit 1", ["111111", "222222"], ["111111", "222222"], "1", 1),
                                                ("the same reel twice", ["111111"], ["111111", "111111"], "2", 1)):
            with self.subTest(name), box([stored(r) for r in reels]) as b:
                b.set(measure="meet")
                both = [b.start("diary", "--reel", r, "--json", DIARY_LIMIT=limit) for r in asked]
                answers = [(p.communicate(timeout=60)[0], p.returncode) for p in both]
                self.assertEqual(len(b.log("model")), 1, answers)
                self.assertEqual(b.kept(), kept)
                codes = sorted(code for _, code in answers)
                if len(asked) == len(set(asked)):
                    self.assertEqual(codes, [0, 3], answers)
                else:  # the second waits for the first and gets its diary
                    self.assertEqual(codes, [0, 0], answers)
                    self.assertEqual(json.loads(answers[0][0]), json.loads(answers[1][0]))

    @unittest.skipUnless(hasattr(__import__("signal"), "SIGKILL"), "needs SIGKILL")
    def test_DK2_a_program_that_dies_during_the_model_call_has_used_its_call(self):
        with box([stored("111111"), stored("222222")]) as b:
            b.set(model="kill")
            code, out, _ = b.run("diary", "--reel", "111111", "--json", DIARY_LIMIT="1")
            self.assertLess(code, 0, "the program was killed")
            self.assertEqual((b.calls(), b.kept()), ((1, 1), 0))
            b.set(model="ok")
            code, out, _ = b.run("diary", "--reel", "222222", "--json", DIARY_LIMIT="1")
            self.assertEqual(code, 3, out)
            self.assertEqual(b.calls(), (1, 1), "at the limit nothing is measured")
            code, out, _ = b.run("diary", "--reel", "222222", "--json", DIARY_LIMIT="2")
            self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
