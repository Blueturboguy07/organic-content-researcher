"""The reader of formats, rules FR5 to FR8 of docs/INVARIANTS.md, the picture of one video, and the command read-formats.

The model, the download and the store are replaced or temporary. Every expected value comes from the text of the rules.
"""
from __future__ import annotations

try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import base64
import contextlib
import io
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

try:
    from tests.test_evidence import SEEDS, film, seed_store, sha
except ImportError:
    from test_evidence import SEEDS, film, seed_store, sha

from hypothesis import example, given, settings, strategies as st  # noqa: E402
from researcher import __main__ as command, db as D, describe, format_reader, llm  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=250)
RUNS = settings(derandomize=True, deadline=None, max_examples=60)
DASH = "\u2014"
DAY = 86_400

# The labels that the prompt offers. An answer outside of its list is no answer.
KNOWN = {"visual": describe.VISUALS, "hook_source": ("caption", "frame", "none"), "hook_type": describe.HOOK_TYPES,
         "hook_visual_type": describe.HOOK_VISUAL_TYPES}
KNOWN_EDIT = {"caption_style": describe.CAPTION_STYLES, "hook_edit": describe.HOOK_EDITS, "setting": describe.SETTINGS}


NAMES = ("red", "green", "blue", "yellow", "white", "pink")


def a_mark(rnd):
    """Four of the six colour names, no two neighbours equal."""
    out = [rnd.choice(NAMES)]
    while len(out) < 4:
        out.append(rnd.choice([c for c in NAMES if c != out[-1]]))
    return out


def mark_for(iid):
    """The colours below the made-up picture of this video."""
    return a_mark(random.Random(f"mark of {iid}"))


def strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from strings(k)
            yield from strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from strings(v)


def one_line(text):
    return " ".join(text.split())


WORDS = st.sampled_from(["", " ", "Rank store brands", "  two   spaces ", "two\nlines\r\nand\ta tab", f"with {DASH} a dash", f"{DASH}", "caf\u00e9 \u2019 \U0001f600"])
JUNK = st.recursive(st.one_of(st.none(), st.booleans(), st.integers(-3, 9), st.floats(allow_nan=False, allow_infinity=False), WORDS),
                    lambda x: st.one_of(st.lists(x, max_size=4), st.dictionaries(st.sampled_from(["v", "name", "beats", "format", "edit", "visual"]), x, max_size=3)), max_leaves=6)


def or_junk(good):
    return st.one_of(good, good, good, JUNK)


FORMAT = st.fixed_dictionaries({}, optional={
    "name": or_junk(WORDS), "hook": or_junk(WORDS), "on_screen": or_junk(WORDS), "payoff": or_junk(WORDS), "beats": or_junk(st.lists(or_junk(WORDS), max_size=8))})
CLEAN_FORMAT = st.fixed_dictionaries({k: st.sampled_from(["", " ", "Rank  store\nbrands", "Two plates"]) for k in ("name", "hook", "on_screen", "payoff")},
                                     optional={}).flatmap(lambda d: st.lists(st.sampled_from(["", "Show it", "Taste\tit", "Name the winner"]), max_size=8).map(lambda b: {**d, "beats": b}))
EDIT = st.fixed_dictionaries({}, optional={
    "caption_style": or_junk(st.sampled_from(["none", "Word_By_Word", "huge"])), "hook_edit": or_junk(st.sampled_from(["result_first", "x"])),
    "setting": or_junk(st.sampled_from(["desk", "moon"])), "overlays": or_junk(st.lists(st.sampled_from(["b_roll_cutaway", "fire"]), max_size=3))})
READING = st.fixed_dictionaries({}, optional={
    "v": st.one_of(st.integers(-1, 6), st.integers(1, 4), st.sampled_from([True, False, 1.0, 2.0, "1", "2", None, [1]])),
    "visual": or_junk(st.sampled_from([*describe.VISUALS, "Talking Head", "a dance"])), "is_original_creator": or_junk(st.booleans()),
    "speaker_on_camera": or_junk(st.booleans()), "has_screen_ui": or_junk(st.booleans()), "hook_quote": or_junk(WORDS),
    "hook_source": or_junk(st.sampled_from(["caption", "frame", "none", "dream"])), "hook_type": or_junk(st.sampled_from(["question", "yelling"])),
    "onscreen_text": or_junk(st.lists(or_junk(WORDS), max_size=5)), "what_happens": or_junk(WORDS), "language": or_junk(WORDS),
    "edit": or_junk(EDIT), "format": or_junk(FORMAT)})
SIZES = st.lists(st.integers(0, 4), max_size=5)


class CheckedReading(unittest.TestCase):
    def check_format(self, f):
        self.assertEqual(set(f), {"name", "hook", "on_screen", "beats", "payoff"})
        lines = [f["name"], f["hook"], f["on_screen"], f["payoff"], *f["beats"]]
        self.assertIsInstance(f["beats"], list)
        self.assertLessEqual(len(f["beats"]), 5)
        for x in lines:
            self.assertIsInstance(x, str)
            self.assertEqual(x, one_line(x))
        self.assertTrue(all(f["beats"]), "an empty step is not a step")
        if not f["on_screen"] or len(f["beats"]) < 2:
            self.assertEqual(f["name"], "")
        self.assertNotIn(DASH, "".join(lines))

    @PURE
    @given(reply=st.one_of(st.lists(or_junk(READING), max_size=7), JUNK, READING), sizes=SIZES)
    @example(reply=[{"v": 1, "topic": "0"}, {"v": 1, "topic": "1"}], sizes=[2])
    @example(reply=[{"v": True, "topic": "0"}, {"v": 1.0, "topic": "1"}, {"v": "1", "topic": "2"}, {"v": 1, "topic": "3"}], sizes=[4])
    @example(reply=[{"v": 0}, {"v": 3}, {"v": -1}, {"v": 2}], sizes=[4, 1])
    @example(reply=[{"v": 1, "hook_source": [None]}], sizes=[4])
    def test_FR5_a_reading_is_checked(self, reply, sizes):
        first, mark = {}, ["red", "blue", "red", "pink"]  # every object names the right colours, so only `v` decides here
        if isinstance(reply, dict):
            reply["mark"] = mark
        if isinstance(reply, list):
            for n, x in enumerate(reply):
                if isinstance(x, dict):
                    x["mark"] = mark
                    x["topic"] = f"object {n}"
                    if type(x.get("v")) is int and 1 <= x["v"] <= len(sizes):
                        first.setdefault(x["v"] - 1, x)
        got = format_reader.parse_batch(json.dumps(reply), sizes, [mark] * len(sizes))
        if isinstance(reply, list):
            self.assertEqual({p: r["topic"] for p, r in got.items()}, {p: x["topic"] for p, x in first.items()})
        self.assertLessEqual(set(got), set(range(len(sizes))))
        for p, r in got.items():
            self.assertEqual(r["_frames"], sizes[p])
            for k, known in KNOWN.items():
                self.assertTrue(not r.get(k) or r[k] in known, (k, r.get(k)))
            edit = r.get("edit") or {}
            for k, known in KNOWN_EDIT.items():
                self.assertTrue(not edit.get(k) or edit[k] in known, (k, edit.get(k)))
            self.assertLessEqual(set(edit.get("overlays") or []), set(describe.OVERLAYS))
            for k in ("is_original_creator", "speaker_on_camera", "has_screen_ui"):
                self.assertIsInstance(r[k], bool, k)
            self.assertFalse([x for x in strings(r) if DASH in x])
            self.check_format(r["format"])

    def test_known_labels_are_kept(self):
        raw = {"v": 1, "mark": ["pink", "red", "pink", "white"], "visual": "animation", "is_original_creator": False, "speaker_on_camera": False, "has_screen_ui": True, "hook_source": "frame",
               "hook_quote": "Which one wins", "onscreen_text": ["Day 1", "Day 2"], "what_happens": "Two plates", "topic": "food", "language": "English",
               "edit": {"caption_style": "word_by_word", "hook_edit": "split_compare", "overlays": ["sticker_or_emoji", "b_roll_cutaway"], "setting": "kitchen"},
               "format": {"name": "Rank by taste", "hook": "Both plates", "on_screen": "One table", "beats": ["Show", "Taste"], "payoff": "A winner"}}
        (_, got), = format_reader.parse_batch(json.dumps([raw]), [3], [["pink", "red", "pink", "white"]]).items()
        self.assertEqual({k: got[k] for k in raw if k not in ("v", "mark", "edit")}, {k: v for k, v in raw.items() if k not in ("v", "mark", "edit")})
        self.assertEqual({k: got["edit"][k] for k in ("caption_style", "hook_edit", "setting")}, {k: raw["edit"][k] for k in ("caption_style", "hook_edit", "setting")})
        self.assertEqual(set(got["edit"]["overlays"]), set(raw["edit"]["overlays"]))

    @PURE
    @given(raw=CLEAN_FORMAT)
    @example(raw={"name": "A", "hook": "", "on_screen": "B", "payoff": "", "beats": ["1", "2"]})
    @example(raw={"name": "A", "hook": "", "on_screen": "B", "payoff": "", "beats": ["1", ""]})
    @example(raw={"name": "A", "hook": "h", "on_screen": "", "payoff": "p", "beats": ["1", "2", "3", "4", "5", "6"]})
    def test_FR5_clean_format(self, raw):
        got = format_reader.clean_format(raw)
        self.check_format(got)
        beats = [one_line(b) for b in raw["beats"] if b.strip()]
        self.assertEqual(got["beats"], beats[:5])
        self.assertEqual([got[k] for k in ("hook", "on_screen", "payoff")], [one_line(raw[k]) for k in ("hook", "on_screen", "payoff")])
        self.assertEqual(got["name"], one_line(raw["name"]) if raw["on_screen"].strip() and len(beats) >= 2 else "")

    @PURE
    @given(raw=or_junk(FORMAT))
    def test_FR5_clean_format_of_anything(self, raw):
        self.check_format(format_reader.clean_format(raw))

    @PURE
    @given(text=st.one_of(st.text(max_size=60), st.sampled_from(["", "null", "[", "[1, 2", "```json\n[{\"v\": 1}]\n```", "Here: [{\"v\": 1}] ok", "{\"v\": 1}", "[[[[", "NaN", "[NaN]"])),
           sizes=SIZES)
    def test_FR5_never_raises_on_text(self, text, sizes):
        self.assertLessEqual(set(format_reader.parse_batch(text, sizes, [mark_for(n) for n in range(len(sizes))])), set(range(len(sizes))))


class ScriptedModel:
    """Finds the videos of a request by their pictures, in the order in which the model sees them."""

    def __init__(self, ids, answer):
        self.keys = {base64.b64encode(self.sheet(i)).decode(): i for i in ids}
        self.answer, self.calls, self.lock = answer, [], threading.Lock()
        self.now = self.most = 0

    @staticmethod
    def sheet(iid):
        return f"<{iid}>".rjust(30, "#").encode()  # 30 bytes: no padding in base64

    def __call__(self, stage, content, *args, **kwargs):
        text = json.dumps(content)
        seen = sorted((text.index(k), i) for k, i in self.keys.items() if k in text)
        with self.lock:
            self.calls.append([i for _, i in seen])
            n = len(self.calls)
            self.now += 1
            self.most = max(self.most, self.now)
        try:
            return self.answer(n, [i for _, i in seen])
        finally:
            with self.lock:
                self.now -= 1


def reading(v, iid, mark=None):
    """What a model that saw the picture answers. `mark`: the colours it names, when they are not those of the made-up picture."""
    return {"v": v, "mark": mark_for(iid) if mark is None else mark, "visual": "talking head", "is_original_creator": True, "topic": f"about {iid}", "what_happens": "She cooks",
            "format": {"name": "Rank by taste", "hook": "Both plates", "on_screen": "One table", "beats": ["Show", "Taste"], "payoff": "A winner"}}


MARKS = st.integers(0, 10**9).map(lambda n: a_mark(random.Random(n)))


class PictureWasSeen(unittest.TestCase):
    """FR8: a reading counts only when the reply names the colours below the picture of that video."""

    @staticmethod
    def said(kind, right, other, rnd):
        """What a reply can hold as `mark`."""
        wrong = list(right)
        at = rnd.randrange(4)
        wrong[at] = rnd.choice([c for c in NAMES if c != right[at]])
        return {"right": right, "one colour wrong": wrong, "of another video": other, "reversed": right[::-1], "turned": right[1:] + right[:1], "sorted": sorted(right),
                "too long": right + [rnd.choice(NAMES)], "twice": right * 2, "too short": right[:3], "without the first": right[1:], "empty": [], "one name": right[:1],
                "null": None, "words": " ".join(right), "words with commas": ",".join(right), "json in a text": json.dumps(right), "nested": [right], "each in a list": [[c] for c in right],
                "object": dict(enumerate(right)), "object by name": {c: True for c in right}, "numbers": [NAMES.index(c) for c in right], "true": True, "number": 4,
                "null inside": right[:3] + [None], "a list inside": right[:3] + [[right[3]]]}[kind]

    KINDS = ("one colour wrong", "of another video", "reversed", "turned", "sorted", "too long", "twice", "too short", "without the first", "empty", "one name", "null", "words",
             "words with commas", "json in a text", "nested", "each in a list", "object", "object by name", "numbers", "true", "number", "null inside", "a list inside", "missing")

    def test_FR8_kept_only_with_the_right_colours(self):
        met = Counter()

        @settings(derandomize=True, deadline=None, max_examples=30)
        @given(marks=st.lists(MARKS, min_size=1, max_size=5), seed=st.integers(0, 10**9), data=st.data())
        def check(bad, marks, seed, data):
            rnd = random.Random(seed)
            sizes = [rnd.randint(1, 4) for _ in marks]
            reply, first = [], {}
            for n in range(data.draw(st.integers(0, 8), "objects")):
                v = data.draw(st.integers(1, len(marks)), "v")
                kind = data.draw(st.sampled_from(["right", bad]), "kind")
                raw = {"v": v, "topic": f"object {n}", "visual": "talking head"}
                if kind != "missing":
                    raw["mark"] = self.said(kind, marks[v - 1], marks[v % len(marks)], rnd)
                reply.append(raw)
                kept = kind != "missing" and isinstance(raw["mark"], list) and raw["mark"] == marks[v - 1]
                if v in first:
                    met["a right one after a wrong one"] += kept and not first[v][1]
                    met["a wrong one after a right one"] += first[v][1] and not kept
                else:
                    first[v] = f"object {n}", kept
                    met[kind] += 1
            before = json.dumps(marks)
            got = format_reader.parse_batch(json.dumps(reply), sizes, marks)
            self.assertEqual({p: (r["topic"], r["_frames"]) for p, r in got.items()}, {v - 1: (topic, sizes[v - 1]) for v, (topic, kept) in first.items() if kept})
            self.assertEqual(json.dumps(marks), before)

        for bad in self.KINDS:
            check(bad)
        for kind in ("right", *self.KINDS, "a right one after a wrong one", "a wrong one after a right one"):
            self.assertGreaterEqual(met[kind], 5, (kind, met))

    def test_the_first_object_decides(self):
        a, b = ["red", "green", "red", "blue"], ["pink", "white", "pink", "yellow"]
        def read(*objects):
            got = format_reader.parse_batch(json.dumps([{"v": v, "mark": m, "topic": t} for v, m, t in objects]), [4, 2], [a, b])
            return {p: r["topic"] for p, r in got.items()}
        self.assertEqual(read((1, a, "x"), (2, b, "y")), {0: "x", 1: "y"})
        self.assertEqual(read((2, b, "y"), (1, a, "x")), {0: "x", 1: "y"})
        self.assertEqual(read((1, b, "x"), (2, a, "y")), {})  # the pictures of two videos were mixed up
        self.assertEqual(read((1, b, "guess"), (1, a, "x"), (2, b, "y")), {1: "y"})
        self.assertEqual(read((1, a, "x"), (1, b, "guess"), (1, a, "again")), {0: "x"})

    @PURE
    @given(images=st.lists(st.binary(max_size=40), min_size=1, max_size=4))
    def test_FR8_the_mark_follows_from_the_pictures(self, images):
        mark = format_reader.mark_of(images)
        self.assertIsInstance(mark, list)
        self.assertEqual(len(mark), 4)
        self.assertLessEqual(set(mark), set(NAMES))
        self.assertTrue(all(x != y for x, y in zip(mark, mark[1:])), mark)
        self.assertEqual(format_reader.mark_of([bytes(bytearray(x)) for x in images]), mark)

    def test_FR8_every_mark_is_about_as_likely(self):
        """6 x 5 x 5 x 5 = 750 marks. With 15,000 pictures each is expected 20 times."""
        rnd = random.Random(8)
        seen = Counter(tuple(format_reader.mark_of([rnd.randbytes(30) for _ in range(1 + n % 4)])) for n in range(15_000))
        self.assertEqual(len(seen), 750)
        self.assertLessEqual(max(seen.values()), 50)
        for at in range(4):
            share = Counter()
            for mark, k in seen.items():
                share[mark[at]] += k
            for name in NAMES:
                self.assertAlmostEqual(share[name] / 15_000, 1 / 6, delta=0.02, msg=(at, name))

    def test_FR8_another_process_gives_the_same_mark(self):
        images = [b"\xff\xd8 one", b"\xff\xd8 two"]
        code = "import json; from researcher import format_reader as f; print(json.dumps(f.mark_of([b'\\xff\\xd8 one', b'\\xff\\xd8 two'])))"
        for salt in ("1", "2"):
            got = subprocess.run([sys.executable, "-c", code], cwd=_safe_env.ROOT, env={**os.environ, "PYTHONHASHSEED": salt}, capture_output=True, text=True, check=True).stdout
            self.assertEqual(json.loads(got), format_reader.mark_of(images))


class _Store(unittest.TestCase):
    @contextlib.contextmanager
    def store(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(D, "DB_PATH", os.path.join(td, "store.sqlite")):
            db = D.connect()
            try:
                yield db
            finally:
                db.close()

    @staticmethod
    def readings(db):
        return {r["item_id"]: json.loads(r["data"]) for r in db.execute("SELECT * FROM format_readings")}

    @staticmethod
    def descriptions(db):
        return {r["item_id"]: (json.loads(r["data"]), r["model"], r["frames"]) for r in db.execute("SELECT * FROM descriptions")}


class Request(unittest.TestCase):
    """What the model gets for each video: its number in the reply, its length and its words (FR2, FR5)."""

    def parts(self, *items):
        """The text that stands before the picture of each video."""
        content = format_reader.request([(it, f"sheet {n}".encode()) for n, it in enumerate(items)])
        at = [i for i, x in enumerate(content) if x["type"] == "image_url"]
        self.assertEqual([base64.b64decode(content[i]["image_url"]["url"].split(",")[1]) for i in at], [f"sheet {n}".encode() for n in range(len(items))])
        return [content[i - 1]["text"] for i in at]

    def test_the_number_of_a_video_is_the_v_of_its_reading(self):
        texts = self.parts(*(film(f"tiktok:n{i}", "maker", 2, 9, None, title="words", duration=None) for i in range(5)))
        self.assertEqual([int(re.search(r"\d+", t).group()) for t in texts], [1, 2, 3, 4, 5])

    def test_length_title_and_text_reach_the_model(self):
        def text(**kw):
            return self.parts(film("x:1", "maker", 2, 9, None, **{"title": "Two plates", "duration": None, **kw}))[0]
        for seconds in (1, 12, 47.6):
            self.assertRegex(text(duration=seconds), rf"\b{int(seconds)}\b(?! *plates)")
            self.assertNotEqual(text(duration=seconds), text())
        for unknown in (0, -4, True, "12", float("nan"), float("inf")):
            self.assertEqual(text(duration=unknown), text(), unknown)
        for platform in ("tiktok", "instagram", "youtube"):
            self.assertIn("Two plates", text(platform=platform))
            self.assertIn("Two plates", text(platform=platform, text="Which one wins the test"))
        for platform in ("tiktok", "instagram"):
            self.assertIn("Which one wins the test", text(platform=platform, text="Which one wins the test"))
            self.assertIn("Two plates and one winner", text(platform=platform, text="Two plates and one winner"))  # a title is often its first words


class RunLosesNothing(_Store):
    def test_FR6_a_run_loses_nothing(self):
        met = Counter()

        @RUNS
        @given(seed=SEEDS, n=st.integers(0, 14), batch=st.integers(1, 6), workers=st.integers(1, 4))
        def check(seed, n, batch, workers):
            rnd = random.Random(seed)
            targets = [film(f"tiktok:n{i:02d}", f"maker{i}", 2, 90_000, None) for i in range(n)]
            ids = [t["id"] for t in targets]
            blind = {i for i in ids if rnd.random() < 0.25}
            left_out = {i for i in ids if rnd.random() < 0.2}
            unseen = {i for i in ids if rnd.random() < 0.15}  # answered from the caption, with colours that are not there
            fails = {k: rnd.choice(("raise", "raise", "text", "ok", "ok", "ok", "ok")) for k in range(1, n + 2)}
            shuffle = rnd.random() < 0.5
            lost, spoilt = [], []

            def answer(k, seen):
                if fails[k] == "raise":
                    lost.append(seen)
                    raise RuntimeError("the model is away")
                if fails[k] == "text":
                    spoilt.extend(seen)
                    return "I cannot do that"
                out = [reading(p + 1, i, mark_for(i)[::-1] if i in unseen else None) for p, i in enumerate(seen) if i not in left_out]
                if shuffle:
                    rnd.shuffle(out)
                return json.dumps(out)

            model = ScriptedModel(ids, answer)
            older = {i: ({"visual": "animation"}, "older", 4) for i in ids if rnd.random() < 0.4}
            with self.store() as db, mock.patch.object(llm, "chat", side_effect=model), mock.patch.object(
                    format_reader, "_sheet_of", side_effect=lambda it: (b"", 0, []) if it["id"] in blind else (model.sheet(it["id"]), 1 + int(it["id"][-1]) % 4, mark_for(it["id"]))):
                for i, (data, name, frames) in older.items():
                    db.execute("INSERT INTO descriptions VALUES(?,?,?,?,?)", (i, json.dumps(data), name, frames, 5))
                db.commit()
                got = format_reader.run(db, targets, batch=batch, workers=workers, log=lambda *a: None)
                other = sqlite3.connect(D.DB_PATH)  # what another program sees: nothing waits for a commit
                try:
                    stored = {i: json.loads(d) for i, d in other.execute("SELECT item_id, data FROM format_readings")}
                finally:
                    other.close()
                described = self.descriptions(db)

            sent = [i for call in model.calls for i in call]
            self.assertEqual(sorted(sent), sorted(set(ids) - blind))
            self.assertTrue(all(1 <= len(c) <= batch for c in model.calls), model.calls)
            self.assertLessEqual(model.most, workers)
            failed = {i for call in lost for i in call}
            want = set(sent) - failed - set(spoilt) - left_out - unseen
            self.assertEqual(set(stored), want)
            self.assertEqual({i: (r["topic"], r["_frames"]) for i, r in stored.items()}, {i: (f"about {i}", 1 + int(i[-1]) % 4) for i in want})
            self.assertEqual(got["read"], len(want))
            alone = set(ids) - want - failed
            self.assertEqual(len(got["problems"]), len(alone) + len(lost), got["problems"])
            for i in alone:
                self.assertEqual(sum(i in str(p) for p in got["problems"]), 1, (i, got["problems"]))
            self.assertEqual(sum("the model is away" in str(p) for p in got["problems"]), len(lost))

            self.assertEqual({i: described[i] for i in older}, older)
            self.assertEqual(set(described), set(older) | want)
            for i in want - set(older):
                self.assertEqual(described[i][0]["topic"], f"about {i}")
                self.assertEqual(described[i][2], 1 + int(i[-1]) % 4)
            for kind, there in (("blind", blind), ("failed", failed), ("left out", left_out & set(sent) - failed), ("unseen", unseen & set(sent) - failed - left_out - set(spoilt)), ("read", want), ("several calls", len(model.calls) > 1),
                                ("failed and read", failed and want), ("new description", want - set(older)), ("old description", want & set(older))):
                met[kind] += bool(there)

        check()
        for kind in ("blind", "failed", "left out", "unseen", "read", "several calls", "failed and read", "new description", "old description"):
            self.assertGreaterEqual(met[kind], 5, met)

    def test_FR6_each_batch_is_stored_as_it_comes(self):
        """The third call waits until the first two batches can be seen from outside. Then a person stops the run (Ctrl-C
        reaches the main thread, which is the one that logs), and all that was read is still there."""
        targets = [film(f"tiktok:n{i}", f"maker{i}", 2, 90_000, None) for i in range(6)]
        for stop in (False, True):
            seen_outside, logged = [], []

            def answer(k, seen):
                if k == 3 and not stop:
                    end = time.monotonic() + 5
                    while time.monotonic() < end and self.outside() < 4:
                        time.sleep(0.01)
                    seen_outside.append(self.outside())
                return json.dumps([reading(p + 1, i) for p, i in enumerate(seen)])

            def log(*args):
                logged.append(args)
                if stop and len(logged) == 2:
                    raise KeyboardInterrupt

            model = ScriptedModel([t["id"] for t in targets], answer)
            with self.subTest(stop=stop), self.store() as db, mock.patch.object(llm, "chat", side_effect=model), \
                    mock.patch.object(format_reader, "_sheet_of", side_effect=lambda it: (model.sheet(it["id"]), 4, mark_for(it["id"]))):
                if stop:
                    with self.assertRaises(KeyboardInterrupt):
                        format_reader.run(db, targets, batch=2, workers=1, log=log)
                    self.assertEqual(self.outside(), 4)
                else:
                    self.assertEqual(format_reader.run(db, targets, batch=2, workers=1, log=log)["read"], 6)
                    self.assertEqual(seen_outside, [4])

    @staticmethod
    def outside():
        other = sqlite3.connect(D.DB_PATH)
        try:
            return other.execute("SELECT COUNT(*) FROM format_readings").fetchone()[0]
        finally:
            other.close()

    def test_FR6_a_download_that_fails_costs_only_its_own_video(self):
        targets = [film(f"tiktok:n{i}", f"maker{i}", 2, 90_000, None) for i in range(4)]
        ids = [t["id"] for t in targets]
        model = ScriptedModel(ids, lambda k, seen: json.dumps([reading(p + 1, i, format_reader.mark_of([i.encode()] * 2)) for p, i in enumerate(seen)]))

        def frames_for(it):
            if it["id"] == ids[1]:
                raise OSError("no space left")
            return [it["id"].encode()] * 2, "note"

        with self.store() as db, mock.patch.object(llm, "chat", side_effect=model), mock.patch.object(describe, "frames_for", side_effect=frames_for), \
                mock.patch.object(format_reader, "sheet", side_effect=lambda pics: model.sheet(pics[0].decode())):
            got = format_reader.run(db, targets, batch=4, log=lambda *a: None)
            self.assertEqual(model.calls, [[ids[0], ids[2], ids[3]]])
            self.assertEqual(set(self.readings(db)), {ids[0], ids[2], ids[3]})
        self.assertEqual((got["read"], len(got["problems"])), (3, 1))
        self.assertIn(ids[1], got["problems"][0])

    def test_FR6_downloads_and_calls_at_the_same_time(self):
        """Every download and every call stays open until one more than allowed is there, or for a short time."""
        for workers in (1, 2, 3):
            targets = [film(f"tiktok:n{i:02d}", f"maker{i}", 2, 90_000, None) for i in range(24)]
            cond, now, most = threading.Condition(), Counter(), Counter()

            @contextlib.contextmanager
            def open_one(kind, allowed):
                with cond:
                    now[kind] += 1
                    most[kind] = max(most[kind], now[kind])
                    cond.notify_all()
                    cond.wait_for(lambda: now[kind] > allowed, 0.05)
                yield
                with cond:
                    now[kind] -= 1

            def load(it):
                with open_one("load", 8):
                    return model.sheet(it["id"]), 4, mark_for(it["id"])

            def answer(k, seen):
                with open_one("call", workers):
                    return json.dumps([reading(p + 1, i) for p, i in enumerate(seen)])

            model = ScriptedModel([t["id"] for t in targets], answer)
            with self.subTest(workers=workers), self.store() as db, mock.patch.object(llm, "chat", side_effect=model), \
                    mock.patch.object(format_reader, "_sheet_of", side_effect=load):
                self.assertEqual(format_reader.run(db, targets, batch=2, workers=workers, log=lambda *a: None)["read"], 24)
                self.assertLessEqual(most["load"], 8)
                self.assertLessEqual(most["call"], workers)
                self.assertGreater(most["load"], 1, "a slow download must not hold up the others")

    def test_save_takes_the_newest_reading_and_keeps_the_first_description(self):
        with self.store() as db:
            self.assertEqual(format_reader.save(db, {"a": {"topic": "one", "_frames": 3}, "b": {"topic": "two", "_frames": 4}}, "first"), 2)
            self.assertEqual(format_reader.save(db, {"a": {"topic": "new", "_frames": 2}}, "second"), 1)
            self.assertEqual(format_reader.save(db, {}, "third"), 0)
            self.assertEqual({k: v["topic"] for k, v in self.readings(db).items()}, {"a": "new", "b": "two"})
            self.assertEqual({r["item_id"]: r["reader"] for r in db.execute("SELECT * FROM format_readings")}, {"a": "second", "b": "first"})
            self.assertEqual({k: (d["topic"], n) for k, (d, _, n) in self.descriptions(db).items()}, {"a": ("one", 3), "b": ("two", 4)})


class Frames(unittest.TestCase):
    @staticmethod
    def picture(n):
        return b"\xff\xd8\xff\xe0" + f"picture {n:03d}".encode() * 400

    @PURE
    @given(platform=st.sampled_from(["youtube", "youtube", "tiktok", "instagram"]), stills=st.lists(st.sampled_from(["ok", "ok", "gone", "empty"]), min_size=4, max_size=4),
           taken=st.integers(0, 14))
    @example(platform="youtube", stills=["ok", "gone", "gone", "ok"], taken=6)
    @example(platform="youtube", stills=["ok", "gone", "gone", "gone"], taken=6)
    @example(platform="youtube", stills=["gone"] * 4, taken=0)
    @example(platform="tiktok", stills=["ok"] * 4, taken=5)
    def test_FR7_frames(self, platform, stills, taken):
        asked = []

        def http(url, *args, **kwargs):
            if url not in asked:
                asked.append(url)
            n = asked.index(url)
            self.assertLess(n, 4, "a video has four stills")
            return {"ok": (200, self.picture(100 + n)), "gone": (404, self.picture(100 + n)), "empty": (200, b"")}[stills[n]]

        item = film(f"{'yt' if platform == 'youtube' else platform}:abc", "maker", 2, 90_000, None, platform=platform)
        with mock.patch.object(format_reader, "http", side_effect=http), \
                mock.patch.object(describe, "frames_for", side_effect=lambda it: ([self.picture(i) for i in range(taken)], "note")):
            got = format_reader.frames(item)
        loaded = [self.picture(100 + n) for n, s in enumerate(stills) if s == "ok"]
        if platform == "youtube" and len(loaded) >= 2:
            self.assertTrue(all("abc" in u for u in asked), asked)
            self.assertEqual(got, loaded)
            return
        if platform != "youtube":
            self.assertEqual(asked, [])
        at = [int(x[12:15]) for x in got]
        self.assertEqual(got, [self.picture(i) for i in at])
        self.assertEqual(len(at), min(4, taken))
        if at:
            self.assertEqual((at[0], at[-1]), (0, taken - 1))
        steps = [b - a for a, b in zip(at, at[1:])]
        self.assertTrue(all(s > 0 for s in steps), at)
        self.assertLessEqual(max(steps, default=0) - min(steps, default=0), 1, f"not evenly spread: {at} of {taken}")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is missing")
class Sheet(unittest.TestCase):
    COLOURS = ((220, 20, 20), (20, 200, 20), (20, 20, 220), (220, 220, 20))

    def ffmpeg(self, *args, data=b""):
        return subprocess.run(["ffmpeg", "-v", "error", *args, "-"], input=data, capture_output=True, check=True).stdout

    def jpeg(self, colour, size):
        return self.ffmpeg("-f", "lavfi", "-i", "color=c=0x%02x%02x%02x:s=%dx%d" % (*colour, *size), "-frames:v", "1", "-f", "mjpeg")

    def test_one_to_four_pictures_side_by_side(self):
        sizes = ((360, 640), (270, 480), (90, 160), (1080, 1920))
        for n in range(1, 5):
            with self.subTest(n=n):
                got = format_reader.sheet([self.jpeg(c, s) for c, s in zip(self.COLOURS[:n], sizes)])
                self.assertEqual((got[:2], got[-2:]), (b"\xff\xd8", b"\xff\xd9"))
                raw = self.ffmpeg("-f", "mjpeg", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgb24", data=got)
                self.assertEqual(len(raw), 270 * n * 540 * 3, "one picture, 270 for each frame, 480 high and a bar of 60")
                for i, colour in enumerate(self.COLOURS[:n]):
                    for y in (10, 240, 470):  # the bar hides nothing of a frame
                        p = (y * 270 * n + 270 * i + 135) * 3
                        self.assertTrue(all(abs(a - b) < 40 for a, b in zip(raw[p:p + 3], colour)), (i, y, tuple(raw[p:p + 3]), colour))

    def test_FR8_the_bar_shows_the_colours_in_order(self):
        """Four blocks of equal width below the frames, for one to four frames."""
        self.assertEqual(set(format_reader.MARK_COLOURS), set(NAMES))
        self.assertEqual(format_reader.MARK_HEIGHT, 60)
        shown = set()
        for n in range(1, 5):
            for shade in (0, 90, 200):
                pictures = [self.jpeg((shade, 40 * i, 120), (90, 160)) for i in range(n)]
                mark = format_reader.mark_of(pictures)
                raw = self.ffmpeg("-f", "mjpeg", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgb24", data=format_reader.sheet(pictures))
                wide = 270 * n
                for i, name in enumerate(mark):
                    want = bytes.fromhex(format_reader.MARK_COLOURS[name][2:])
                    left, right = wide * i / 4, wide * (i + 1) / 4
                    for x in (left + 8, (left + right) / 2, right - 8):
                        for y in (488, 510, 532):
                            p = (y * wide + int(x)) * 3
                            self.assertTrue(all(abs(a - b) < 40 for a, b in zip(raw[p:p + 3], want)), (n, mark, i, int(x), y, tuple(raw[p:p + 3])))
                    shown.add(name)
                    if i:  # equal width: the colour changes at a quarter, a half and three quarters
                        before = bytes.fromhex(format_reader.MARK_COLOURS[mark[i - 1]][2:])
                        def off(x, colour):
                            p = (510 * wide + x) * 3
                            return sum((a - b) ** 2 for a, b in zip(raw[p:p + 3], colour))
                        edge = next(x for x in range(int(left) - 20, int(left) + 20) if off(x, want) < off(x, before))
                        self.assertLessEqual(abs(edge - left), 2, (n, mark, i))
        self.assertEqual(shown, set(NAMES), "a colour was never drawn: use other pictures")

    def test_other_shapes_have_the_same_size(self):
        got = format_reader.sheet([self.jpeg(self.COLOURS[0], (640, 360)), self.jpeg(self.COLOURS[1], (300, 300))])
        self.assertEqual(len(self.ffmpeg("-f", "mjpeg", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgb24", data=got)), 540 * 540 * 3)

    def test_nothing_or_broken_data(self):
        for images in ([], [b""], [b"not a picture"], [b"\xff\xd8\xff" + b"x" * 500, b"y" * 500]):
            self.assertEqual(format_reader.sheet(images), b"", images)

    def test_sheet_of_a_video_counts_its_frames(self):
        item = film("tiktok:a", "maker", 2, 90_000, None)
        picture = self.jpeg(self.COLOURS[0], (90, 160))
        for n in (0, 1, 2, 3, 9):
            with mock.patch.object(describe, "frames_for", return_value=([picture] * n, "note")):
                data, count, mark = format_reader._sheet_of(item)
            if n < 2:
                self.assertEqual(data, b"", "one picture shows no structure")
            else:
                self.assertEqual((bool(data), count), (True, min(n, 4)))
                self.assertEqual(mark, format_reader.mark_of([picture] * min(n, 4)))
        with mock.patch.object(describe, "frames_for", return_value=([b"broken"] * 3, "note")):
            self.assertEqual(format_reader._sheet_of(item)[0], b"")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is missing")
class BlindModel(_Store):
    """FR8 from end to end with real pictures. The model knows only what arrives: it reads the colours out of the JPEG. A
    bridge between the reader and the model can lose pictures, and the model answers all the same, with good looking text."""

    GUESS = ["red", "green", "blue", "yellow"]

    @classmethod
    def setUpClass(cls):
        """Six videos of two to four frames whose marks are neither the guess nor the mark of the video before."""
        cls.pictures, last, shade = {}, None, 0
        while len(cls.pictures) < 6:
            n = len(cls.pictures)
            shots = [Sheet().jpeg((shade % 256, 60 * i, 200), (90, 160)) for i in range(2 + n % 3)]
            shade += 23
            mark = format_reader.mark_of(shots)
            if mark not in (cls.GUESS, last):
                cls.pictures[f"tiktok:v{n}"], last = shots, mark

    drawn, drawing, draw = {}, threading.Lock(), staticmethod(format_reader.sheet)

    def sheet_once(self, pictures):
        """The real sheet, drawn once for the same pictures and one at a time: many ffmpeg at once can hang until the time limit."""
        with self.drawing:
            key = tuple(pictures)
            if key not in self.drawn:
                self.drawn[key] = self.draw(pictures)
            return self.drawn[key]

    def setUp(self):
        self.requests = []
        patch = mock.patch.object(format_reader, "sheet", side_effect=self.sheet_once)
        patch.start()
        self.addCleanup(patch.stop)

    @staticmethod
    def look(jpeg):
        """The colours of the four blocks at the bottom of a picture."""
        raw = Sheet().ffmpeg("-f", "mjpeg", "-i", "-", "-f", "rawvideo", "-pix_fmt", "rgb24", data=jpeg)
        wide = len(raw) // 3 // 540
        out = []
        for i in range(4):
            p = (510 * wide + wide * (2 * i + 1) // 8) * 3
            out.append(min(NAMES, key=lambda c: sum((a - b) ** 2 for a, b in zip(raw[p:p + 3], bytes.fromhex(format_reader.MARK_COLOURS[c][2:])))))
        return out

    def model(self, arrives, blind_mark):
        """arrives(n): does the n-th picture of the request get through? blind_mark(marks seen so far): the `mark` for a video without its picture."""
        def chat(stage, content, *args, **kwargs):
            self.requests.append((content, args, kwargs))
            pictures = [base64.b64decode(x["image_url"]["url"].split(",")[1]) for x in content if x["type"] == "image_url"]
            out, seen = [], []
            for n, jpeg in enumerate(pictures):
                if arrives(n):
                    seen.append(self.look(jpeg))
                    mark = seen[-1]
                else:
                    mark = blind_mark(seen)
                raw = reading(n + 1, f"number {n + 1}", mark)
                if mark == "missing":
                    del raw["mark"]
                out.append(raw)
            return json.dumps(out)
        return chat

    def fill(self, db):
        now = int(time.time())
        items = [film(i, f"maker{i}", 1, 90_000, None, title="Two plates and one winner", published_at=now - 2 * DAY) for i in self.pictures]
        seed_store(db, items)
        db.execute("DELETE FROM descriptions")  # nobody has looked at these videos yet
        db.commit()
        return items

    def frames_for(self, item):
        return self.pictures[item["id"]], "note"

    def run_with(self, db, items, model, batch=6):
        with mock.patch.object(describe, "frames_for", side_effect=self.frames_for), mock.patch.object(llm, "chat", side_effect=model):
            return format_reader.run(db, items, batch=batch, workers=1, log=lambda *a: None)

    def unread(self, db, items):
        return {it["id"] for it in format_reader.queue(items, int(time.time()), done=set(self.readings(db)))}

    def test_FR8_a_model_that_saw_nothing_stores_nothing(self):
        for name, mark in (("no mark", "missing"), ("as the prompt asks", []), ("a guess", self.GUESS), ("a text", "red green blue yellow"), ("null", None)):
            with self.subTest(name), self.store() as db:
                items = self.fill(db)
                got = self.run_with(db, items, self.model(lambda n: False, lambda seen: mark), batch=4)
                self.assertEqual(got["read"], 0)
                self.assertEqual((self.readings(db), self.descriptions(db)), ({}, {}))
                self.assertEqual(len(got["problems"]), 6, got["problems"])
                for i in self.pictures:
                    self.assertEqual(sum(i in str(p) for p in got["problems"]), 1, (i, got["problems"]))
                self.assertEqual(self.unread(db, items), set(self.pictures))

    def test_FR8_a_model_that_saw_some_pictures(self):
        """It names the colours of the last picture it saw when one is missing."""
        for arrives in ((0, 1, 2, 3, 4, 5), (0, 2, 5), (3,), (1, 2, 3, 4, 5)):
            with self.subTest(arrives), self.store() as db:
                items = self.fill(db)
                ids = [it["id"] for it in items]
                want = {ids[n] for n in arrives}
                got = self.run_with(db, items, self.model(lambda n: n in arrives, lambda seen: seen[-1] if seen else self.GUESS))
                self.assertEqual({i: (r["topic"], r["_frames"]) for i, r in self.readings(db).items()}, {ids[n]: (f"about number {n + 1}", len(self.pictures[ids[n]])) for n in arrives})
                self.assertEqual(set(self.descriptions(db)), want)
                self.assertEqual((got["read"], len(got["problems"])), (len(arrives), 6 - len(arrives)))
                for i in set(ids) - want:
                    self.assertEqual(sum(i in str(p) for p in got["problems"]), 1, (i, got["problems"]))
                self.assertEqual(self.unread(db, items), set(ids) - want)

    def test_FR7_fewer_than_two_frames_are_not_sent(self):
        shots = [Sheet().jpeg((90, 70 * i, 30), (90, 160)) for i in range(4)]
        for name, counts in (("0, 1 and 2 among others", (4, 1, 2, 0, 3, 1)), ("only 2", (2,) * 6), ("only 1", (1,) * 6), ("only 0", (0,) * 6), ("one of them has 2", (1, 0, 1, 2, 0, 1))):
            with self.subTest(name), self.store() as db:
                items = self.fill(db)
                have = {it["id"]: n for it, n in zip(items, counts)}
                want = {i: n for i, n in have.items() if n >= 2}
                self.requests = []
                with mock.patch.object(self, "pictures", {i: shots[:n] for i, n in have.items()}):
                    got = self.run_with(db, items, self.model(lambda n: True, None))
                sent = [sum(x["type"] == "image_url" for x in content) for content, _, _ in self.requests]
                self.assertEqual(sent, [len(want)] if want else [])  # with nothing to show there is no call
                self.assertEqual({i: r["_frames"] for i, r in self.readings(db).items()}, want)
                self.assertEqual(set(self.descriptions(db)), set(want))
                self.assertEqual((got["read"], len(got["problems"])), (len(want), 6 - len(want)))
                for i in set(have) - set(want):
                    self.assertEqual(sum(i in str(p) for p in got["problems"]), 1, (i, got["problems"]))
                self.assertEqual(self.unread(db, items), set(have) - set(want))

    def test_FR7_an_instagram_video_that_gives_only_its_cover(self):
        """The download is too slow, so the cover is the only picture. The video waits for a run in which it can be downloaded."""
        cover, *shots = [Sheet().jpeg((200, 60 * i, 30), (90, 160)) for i in range(4)]
        fetched = []

        def http(url, *args, **kwargs):
            fetched.append(url)
            return 200, cover

        now = int(time.time())
        item = film("ig:slow", "maker", 1, 90_000, None, platform="instagram", published_at=now - 2 * DAY,
                    extra={"video_url": "https://cdn.example/reel.mp4", "thumb": "https://cdn.example/cover.jpg"})
        with self.store() as db, mock.patch.object(describe, "http", side_effect=http), mock.patch.object(llm, "chat", side_effect=self.model(lambda n: True, None)):
            seed_store(db, [item])
            db.execute("DELETE FROM descriptions")
            db.commit()
            with mock.patch.object(describe, "_extract_ig_video_frames", return_value=None):
                got = format_reader.run(db, [item], log=lambda *a: None)
            self.assertEqual(fetched, ["https://cdn.example/cover.jpg"])
            self.assertEqual((got["read"], len(got["problems"]), self.requests), (0, 1, []))
            self.assertIn("ig:slow", got["problems"][0])
            self.assertEqual((self.readings(db), self.descriptions(db)), ({}, {}))
            self.assertEqual(self.unread(db, [item]), {"ig:slow"})
            with mock.patch.object(describe, "_extract_ig_video_frames", return_value=shots):
                self.assertEqual(format_reader.run(db, [item], log=lambda *a: None)["read"], 1)
            self.assertEqual(self.readings(db)["ig:slow"]["_frames"], 3)

    def test_FR8_the_command_reads_them_again(self):
        def read_formats(model):
            with mock.patch.object(sys, "argv", ["researcher", "read-formats"]), mock.patch.object(describe, "frames_for", side_effect=self.frames_for), \
                    mock.patch.object(llm, "chat", side_effect=model), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return command.main()
        with self.store() as db:
            self.fill(db)
            self.assertEqual(read_formats(self.model(lambda n: False, lambda seen: [])), 1)
            self.assertEqual((self.readings(db), self.descriptions(db)), ({}, {}))
            self.assertEqual(read_formats(self.model(lambda n: True, None)), 0)
            self.assertEqual(set(self.readings(db)), set(self.pictures))

    def test_FR8_no_text_of_the_request_tells_the_mark(self):
        """The words are the same whatever the pictures show, so they cannot tell the colours. And no video has its own colours in its text."""
        with self.store() as db:
            items = self.fill(db)
            self.run_with(db, items, self.model(lambda n: True, None))
            mine = dict(self.pictures)
            try:
                ids = list(mine)
                self.pictures = {i: mine[j] for i, j in zip(ids, ids[1:] + ids[:1])}
                self.run_with(db, items, self.model(lambda n: True, None))
            finally:
                self.pictures = mine
        def words(request):
            content, args, kwargs = request
            return [x if x["type"] != "image_url" else {k: v for k, v in x.items() if k != "image_url"} | {"rest": {k: v for k, v in x["image_url"].items() if k != "url"},
                                                                                                          "head": x["image_url"]["url"].split(",")[0]} for x in content], args, kwargs
        first, second = self.requests
        self.assertNotEqual(first, second)
        self.assertEqual(words(first), words(second))
        rules, *others = [x["text"] for x in first[0] if x["type"] == "text"]
        for text in others:
            self.assertFalse(re.findall("|".join(NAMES), text.lower()), text)
        self.assertIn('"mark"', rules)  # without this no model could answer
        for name in NAMES:
            self.assertIn(name, rules)


class ReadCommand(_Store):
    def run_it(self, *args, chat=None, blind=()):
        """(exit code, model calls)"""
        ids = [f"{p}:v{i}" for p in ("tiktok", "yt") for i in range(12)]
        model = ScriptedModel(ids, chat or (lambda k, seen: json.dumps([reading(p + 1, i) for p, i in enumerate(seen)])))
        with mock.patch.object(sys, "argv", ["researcher", "read-formats", *args]), mock.patch.object(llm, "chat", side_effect=model), \
                mock.patch.object(format_reader, "_sheet_of", side_effect=lambda it: (b"", 0, []) if it["id"] in blind else (model.sheet(it["id"]), 4, mark_for(it["id"]))), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return command.main(), model.calls

    def fill(self, db):
        now = int(time.time())
        items = [film(f"tiktok:v{i}", f"maker{i}", 1, 1_000 * (i + 1), None, published_at=now - (2 if i < 9 else 10) * DAY) for i in range(12)]
        items += [film(f"yt:v{i}", f"tube{i}", 1, 90_000, None, platform="youtube", published_at=now - 2 * DAY) for i in range(3)]
        seed_store(db, items)
        return items

    def test_reads_the_queue_and_skips_what_was_read(self):
        with self.store() as db:
            self.fill(db)
            self.assertEqual(self.run_it("--limit", "0"), (0, []))
            near = sorted((f"tiktok:v{i}" for i in range(9)), key=sha)
            tubes = sorted((f"yt:v{i}" for i in range(3)), key=sha)
            rc, calls = self.run_it("--days", "3", "--limit", "5", "--batch", "2")
            self.assertEqual(rc, 0)
            self.assertEqual({i for c in calls for i in c}, set(near[:5]))
            self.assertEqual(sorted(map(len, calls)), [1, 2, 2])
            self.assertEqual(set(self.readings(db)), set(near[:5]))
            rc, calls = self.run_it("--days", "3")
            self.assertEqual((rc, {i for c in calls for i in c}), (0, set(near[5:] + tubes)))
            rc, calls = self.run_it("--days", "3")
            self.assertEqual((rc, calls), (0, []))  # all was read before
            rc, calls = self.run_it("--batch", "1")  # 14 days
            self.assertEqual((rc, sorted(calls)), (0, [[i] for i in sorted(f"tiktok:v{i}" for i in range(9, 12))]))
            self.assertEqual(len(self.readings(db)), 15)

    def test_nothing_could_be_read(self):
        def away(k, seen):
            raise RuntimeError("the model is away")
        with self.store() as db:
            self.fill(db)
            self.assertEqual(self.run_it("--limit", "4", chat=away)[0], 1)
            everything = {r["id"] for r in db.execute("SELECT id FROM items")}
            self.assertEqual(self.run_it(blind=everything), (1, []))
            self.assertEqual(self.readings(db), {})
            one = lambda k, seen: json.dumps([reading(1, seen[0])]) if k == 1 else away(k, seen)  # noqa: E731
            self.assertEqual(self.run_it("--batch", "3", chat=one)[0], 0)  # one video is not nothing
            self.assertEqual(len(self.readings(db)), 1)

    def test_a_wrong_option(self):
        with self.store() as db:
            self.fill(db)
            for args in (("--nope",), ("--days", "many"), ("--days", "0"), ("--days", "-3"), ("--days", "nan"), ("--limit", "x"), ("--batch", "x")):
                with self.subTest(args):
                    self.assertEqual(self.run_it(*args), (2, []))
            self.assertEqual(self.readings(db), {})


if __name__ == "__main__":
    unittest.main()
