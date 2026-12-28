"""FR10 of docs/INVARIANTS.md: the sheets of the videos are made by another command, for example on another machine.

The commands here are `cat` of a file and this repo's own `read-formats --sheets`. No network and no other machine.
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
import pathlib
import random
import shlex
import shutil
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from collections import Counter
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

try:
    from tests import test_format_reader as reader
    from tests.test_evidence import SEEDS, film
except ImportError:
    import test_format_reader as reader
    from test_evidence import SEEDS, film

from hypothesis import given, settings, strategies as st  # noqa: E402
from researcher import describe, format_reader, llm  # noqa: E402

UNREAD = (b"", 0, [])


def jpeg(rnd):
    return b"\xff\xd8\xff\xe0" + rnd.randbytes(rnd.choice((26, 27, 28, 400))) + b"\xff\xd9"


def line(iid, data, frames, mark, **more):
    return {"id": iid, "frames": frames, "mark": mark, "sheet": base64.b64encode(data).decode(), **more}


class _Folder(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix="elsewhere_")
        self.addCleanup(shutil.rmtree, self.folder, True)

    def path(self, name):
        return os.path.join(self.folder, name)

    def says(self, data: bytes, name="said"):
        with open(self.path(name), "wb") as fh:
            fh.write(data)
        return f"cat {shlex.quote(self.path(name))}"


class Lines(_Folder):
    """For every output: one entry for each video, in order, from the first well formed line with its id."""

    # kind -> what it does to a good line. Every one of these is not well formed.
    BAD = {
        "no id": lambda x, rnd: x.pop("id"), "id is a number": lambda x, rnd: x.update(id=7), "id is a list": lambda x, rnd: x.update(id=[x["id"]]), "id is an object": lambda x, rnd: x.update(id={"a": 1}),
        "id is null": lambda x, rnd: x.update(id=None), "foreign": lambda x, rnd: x.update(id="tiktok:foreign"),
        "no sheet": lambda x, rnd: x.pop("sheet"), "sheet is null": lambda x, rnd: x.update(sheet=None), "sheet is empty": lambda x, rnd: x.update(sheet=""), "sheet is a number": lambda x, rnd: x.update(sheet=5),
        "sheet is a list": lambda x, rnd: x.update(sheet=[x["sheet"]]), "sheet is a text": lambda x, rnd: x.update(sheet="no picture, sorry"), "sheet is not ascii": lambda x, rnd: x.update(sheet="\u00e9\u00e9\u00e9\u00e9"),
        "junk inside the sheet": lambda x, rnd: x.update(sheet=x["sheet"][:8] + "!*" + x["sheet"][8:]),
        "sheet is a png": lambda x, rnd: x.update(sheet=base64.b64encode(b"\x89PNG\r\n\x1a\n" + rnd.randbytes(40)).decode()), "sheet is html": lambda x, rnd: x.update(sheet=base64.b64encode(b"<html>login</html>").decode()),
        "no frames": lambda x, rnd: x.pop("frames"), "0 frames": lambda x, rnd: x.update(frames=0), "1 frame": lambda x, rnd: x.update(frames=1), "5 frames": lambda x, rnd: x.update(frames=5), "-2 frames": lambda x, rnd: x.update(frames=-2),
        "2.5 frames": lambda x, rnd: x.update(frames=2.5), "frames is a text": lambda x, rnd: x.update(frames="3"), "frames is true": lambda x, rnd: x.update(frames=True), "frames is null": lambda x, rnd: x.update(frames=None),
        "frames is a list": lambda x, rnd: x.update(frames=[3]), "frames is nan": lambda x, rnd: x.update(frames=float("nan")),
        "no mark": lambda x, rnd: x.pop("mark"), "mark is null": lambda x, rnd: x.update(mark=None), "mark is empty": lambda x, rnd: x.update(mark=[]), "3 colours": lambda x, rnd: x["mark"].pop(), "5 colours": lambda x, rnd: x["mark"].append("red"),
        "unknown colour": lambda x, rnd: x["mark"].__setitem__(rnd.randrange(4), "black"), "mark is a text": lambda x, rnd: x.update(mark=" ".join(x["mark"])), "4 letters": lambda x, rnd: x.update(mark="blue"),
        "a colour is a list": lambda x, rnd: x["mark"].__setitem__(rnd.randrange(4), ["red"]), "a colour is null": lambda x, rnd: x["mark"].__setitem__(rnd.randrange(4), None), "mark is an object": lambda x, rnd: x.update(mark=dict.fromkeys(("red", "blue", "pink", "green"), 1)),
        "cut off": None, "two in one line": None, "not utf-8": None, "a list": None, "words": None, "empty line": None, "a number": None, "null": None, "deep": None}

    def bad_line(self, kind, good, rnd):
        text = json.dumps(good)
        whole = {"cut off": text[:rnd.randrange(1, len(text) - 1)], "two in one line": text + text, "a list": f"[{text}]", "words": "Warning: the host key of x was added", "empty line": "", "a number": "12", "null": "null",
                 "deep": "[" * 100_000}
        if kind == "not utf-8":
            return b"\xff\xfe\x80 " + text.encode()
        if kind in whole:
            return whole[kind].encode()
        self.BAD[kind](good, rnd)
        return json.dumps(good).encode()

    def test_FR10_one_entry_for_each_video(self):
        met = Counter()

        @settings(derandomize=True, deadline=None, max_examples=5)
        @given(seed=st.integers(0, 10**9), n=st.integers(1, 5), order=st.randoms(use_true_random=False), end=st.sampled_from(["\n", "\n", "\r\n"]), code=st.sampled_from([0, 0, 1, 255]), data=st.data())
        def check(kind, seed, n, order, end, code, data):
            rnd = random.Random(f"{kind} {seed}")
            group = [film(f"tiktok:n{i}", f"maker{i}", 2, 9, None) for i in range(n)]
            ids = [x["id"] for x in group]
            lines = []
            for i in ids:
                for what in data.draw(st.lists(st.sampled_from(["good", "good", "bad"]), max_size=4), "lines of a video"):
                    good = line(i, jpeg(rnd), rnd.randint(2, 4), reader.a_mark(rnd))
                    entry = base64.b64decode(good["sheet"]), good["frames"], list(good["mark"])
                    lines.append((i, None, self.bad_line(kind, good, rnd)) if what == "bad" else (i, entry, json.dumps(good).encode()))
            order.shuffle(lines)
            first, spoilt = {}, set()
            for i, entry, _ in lines:
                if entry is None:
                    met["used after a bad one"] += i not in first and i not in spoilt and any(j == i and e for j, e, _ in lines)
                    spoilt.add(i)
                elif i in first:
                    met["a second good one"] += 1
                else:
                    first[i] = entry
            met[kind] += bool(spoilt)
            met["unread"] += len(first) < n
            met["another order"] += [i for i in ids if i in first] != list(first)
            command = self.says(end.encode().join(raw for _, _, raw in lines) + (end.encode() if seed % 2 else b""))
            got = format_reader.sheets_elsewhere(f"{command}; exit {code}", group)
            self.assertEqual([tuple(x) for x in got], [first.get(i, UNREAD) for i in ids], kind)

        for kind in self.BAD:
            check(kind)
        for kind in self.BAD:
            self.assertGreaterEqual(met[kind], 1, kind)
        for kind in ("used after a bad one", "a second good one", "unread", "another order"):
            self.assertGreaterEqual(met[kind], 20, met)

    @settings(derandomize=True, deadline=None, max_examples=60)
    @given(raw=st.one_of(st.binary(max_size=80), st.recursive(st.one_of(st.none(), st.booleans(), st.integers(), st.floats(), st.text(max_size=8)),
                                                              lambda x: st.one_of(st.lists(x, max_size=4), st.dictionaries(st.sampled_from(["id", "frames", "mark", "sheet"]), x, max_size=4)), max_leaves=8).map(lambda x: json.dumps(x).encode())))
    def test_FR10_any_output_at_all(self, raw):
        group = [film("tiktok:a", "maker", 2, 9, None), film("tiktok:b", "maker", 2, 9, None)]
        self.assertEqual([tuple(x) for x in format_reader.sheets_elsewhere(self.says(raw), group)], [UNREAD, UNREAD])

    def test_a_command_that_does_not_work(self):
        group = [film("tiktok:a", "maker", 2, 9, None), film("tiktok:b", "maker", 2, 9, None)]
        for command in ("true", "false", "exit 255", "no-such-program-here", "kill -9 $$", "cat", "cat; cat; echo '{'"):
            with self.subTest(command):
                self.assertEqual([tuple(x) for x in format_reader.sheets_elsewhere(command, group)], [UNREAD, UNREAD])
        with mock.patch.object(format_reader, "SHEETS_SECONDS", 0.5):
            start = time.monotonic()
            self.assertEqual([tuple(x) for x in format_reader.sheets_elsewhere("sleep 30", group)], [UNREAD, UNREAD])
            self.assertLess(time.monotonic() - start, 5)


SECRET = st.text(st.sampled_from("abcdefghijk "), min_size=0, max_size=6).map(lambda x: f"SECRET{x}SECRET")


class WhatLeaves(_Folder):
    """Only id, platform, url, duration, thumbnail_url and the clip address leave this machine."""

    TOP = {"id", "platform", "url", "duration", "thumbnail_url", "extra"}

    def sent(self, group):
        path = self.path("asked")
        format_reader.sheets_elsewhere(f"cat > {shlex.quote(path)}", group)
        with open(path, "rb") as fh:
            return fh.read()

    @settings(derandomize=True, deadline=None, max_examples=80)
    @given(secrets=st.lists(SECRET, min_size=8, max_size=8), numbers=st.lists(st.integers(700_000_000, 799_999_999), min_size=5, max_size=5), as_text=st.booleans(), n=st.integers(1, 3),
           platform=st.sampled_from(["tiktok", "instagram", "youtube"]), seconds=st.sampled_from([None, 12, 30.5]), where=st.sampled_from(["video_url", "videoUrl", "raw.videoUrl", "raw.video_url", "nowhere"]))
    def test_FR10_only_the_address_of_a_video_leaves(self, secrets, numbers, as_text, n, platform, seconds, where):
        def group(s, m):
            out = []
            for i in range(n):
                extra = {"thumb": f"https://cdn.example/t{i}.jpg", "caption": s[0], "ownerUsername": s[1], "views": m[0], "hashtags": [s[2]], "raw": {"caption": s[3], "ownerFullName": s[4], "videoViewCount": m[1]}}
                if where != "nowhere":
                    (extra["raw"] if where.startswith("raw.") else extra)[where.split(".")[-1]] = f"https://cdn.example/clip{i}.mp4"
                out.append(film(f"x:{i}", s[5], 2, m[2], {"key": s[6], "name": s[6]}, platform=platform, title=s[7], text=s[0], duration=seconds, likes=m[3], author_followers=m[4],
                                url=f"https://www.example.com/v/{i}", thumbnail_url=f"https://cdn.example/cover{i}.jpg", extra=json.dumps(extra) if as_text else extra, hook_quote=s[1], metrics={"views": m[2]}))
            return out
        raw = self.sent(group(secrets, numbers))
        self.assertNotIn(b"SECRET", raw)
        for number in numbers:
            self.assertNotIn(str(number).encode(), raw)
        self.assertEqual(self.sent(group(["other"] * 8, [1, 2, 3, 4, 5])), raw)
        asked = json.loads(raw)
        self.assertEqual([(x["id"], x["platform"], x["url"], x["duration"], x["thumbnail_url"]) for x in asked],
                         [(f"x:{i}", platform, f"https://www.example.com/v/{i}", seconds, f"https://cdn.example/cover{i}.jpg") for i in range(n)])
        for i, x in enumerate(asked):
            self.assertLessEqual(set(x), self.TOP)
            addresses = list(reader.strings(list((x.get("extra") or {}).values())))
            self.assertLessEqual(set(addresses) - {"raw", "videoUrl", "video_url"}, {f"https://cdn.example/clip{i}.mp4", f"https://cdn.example/t{i}.jpg"})
            if where in ("video_url", "videoUrl") and not as_text:  # where stored videos keep it
                self.assertIn(f"https://cdn.example/clip{i}.mp4", addresses, "without it an Instagram video cannot be downloaded")


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is missing")
class OtherEnd(_Folder):
    """make_sheets and `read-formats --sheets N`."""

    @classmethod
    def setUpClass(cls):
        cls.shots = [reader.Sheet().jpeg((40 * i, 200 - 50 * i, 90), (90, 160)) for i in range(4)]

    COUNTS = {"tiktok:a": 4, "ig:b": 2, "yt:c": 3, "tiktok:one": 1, "tiktok:none": 0, "ig:broken": None}

    def pictures(self, iid):
        n = self.COUNTS[iid]
        return [b"not a picture"] * 3 if n is None else self.shots[4 - n:] if n else []

    def there(self, workers=2, store="/nowhere/store.sqlite", together=1):
        """A command that runs this repo's own command in a new process, with pictures from this folder in place of downloads."""
        for iid in self.COUNTS:
            for k, data in enumerate(self.pictures(iid)):
                with open(self.path(f"{iid.replace(':', '_')}_{k}.jpg"), "wb") as fh:
                    fh.write(data)
        code = textwrap.dedent(f"""
            import glob, pathlib, sys, time
            from researcher import __main__ as command, db, describe, format_reader, llm
            def no(*args, **kwargs):
                raise SystemExit("this must not be used here")
            db.connect, llm.chat, db.DB_PATH = no, no, {store!r}
            describe.frames_for = format_reader.http = describe.http = no
            def frames(it):
                pathlib.Path({self.folder!r}, "started_" + it["id"].replace(":", "_")).touch()
                end = time.monotonic() + 6
                while len(glob.glob({self.folder!r} + "/started_*")) < {together}:
                    if time.monotonic() > end:
                        return []  # it had to wait for the other one
                    time.sleep(0.02)
                return pictures(it)
            format_reader.frames = frames
            pictures = lambda it: [pathlib.Path(p).read_bytes() for p in sorted(glob.glob({self.folder!r} + "/" + it["id"].replace(":", "_") + "_*.jpg"))]
            sys.argv = ["researcher", "read-formats", "--sheets", "{workers}"]
            sys.exit(command.main())
        """)
        with open(self.path("there.py"), "w") as fh:
            fh.write(code)
        return f"cd {shlex.quote(_safe_env.ROOT)} && PYTHONPATH=. {shlex.quote(sys.executable)} {shlex.quote(self.path('there.py'))}"

    def test_FR10_round_trip_through_the_command(self):
        group = [film(i, "maker", 2, 9, None) for i in self.COUNTS]
        want = [(format_reader.sheet(self.pictures(i)), n, format_reader.mark_of(self.pictures(i))) if n and n > 1 else UNREAD for i, n in self.COUNTS.items()]
        self.assertEqual(sum(bool(w[0]) for w in want), 3)
        for workers in (1, 2):
            with self.subTest(workers=workers):
                self.assertEqual([tuple(x) for x in format_reader.sheets_elsewhere(self.there(workers), group)], want)

    def test_the_command_says_only_lines(self):
        code, out = format_reader.tied_output(self.there(), 30, json.dumps([{"id": i, "platform": "tiktok", "url": "", "extra": {}} for i in self.COUNTS]).encode())
        self.assertEqual(code, 0)
        said = [json.loads(x) for x in out.splitlines()]
        good = {x["id"]: x for x in said if x.get("sheet")}
        self.assertEqual(set(good), {"tiktok:a", "ig:b", "yt:c"})
        for i, x in good.items():
            self.assertEqual((x["frames"], x["mark"], base64.b64decode(x["sheet"])), (self.COUNTS[i], format_reader.mark_of(self.pictures(i)), format_reader.sheet(self.pictures(i))))
        self.assertEqual(format_reader.tied_output(self.there(), 30, b"[]"), (0, b""))

    def test_the_command_works_on_as_many_as_asked(self):
        """Each of two videos waits until the other one was started, too."""
        group = [film(i, "maker", 2, 9, None) for i in ("tiktok:a", "yt:c")]
        self.assertEqual([n for _, n, _ in format_reader.sheets_elsewhere(self.there(2, together=2), group)], [4, 3])

    def test_a_sheet_is_sent_as_soon_as_it_is_ready(self):
        """The first video hangs until the lines of the others came out at the other end of a real pipe. One that fails costs only itself."""
        r, w = os.pipe()
        got, others = [], threading.Event()

        def read():
            with os.fdopen(r, "rb") as fh:
                for raw in fh:
                    got.append(json.loads(raw))
                    if {x["id"] for x in got if x.get("sheet")} >= {"b", "c"}:
                        others.set()

        def frames(it):
            if it["id"] == "a":
                self.assertTrue(others.wait(8), "the others had to wait")
            if it["id"] == "bad":
                raise OSError("no space left")
            return self.shots[:2]

        thread = threading.Thread(target=read)
        thread.start()
        with mock.patch.object(format_reader, "frames", side_effect=frames), os.fdopen(w, "w") as sink:
            format_reader.make_sheets(io.StringIO(json.dumps([{"id": i} for i in ("a", "bad", "b", "c")])), sink, 2)
        thread.join(10)
        self.assertEqual({x["id"] for x in got if x.get("sheet")}, {"a", "b", "c"})

    def test_no_more_at_once_than_asked(self):
        for workers in (1, 3):
            cond, now, most = threading.Condition(), 0, 0

            def frames(it):
                nonlocal now, most
                with cond:
                    now += 1
                    most = max(most, now)
                    cond.notify_all()
                    cond.wait_for(lambda: now > workers, 0.1)
                with cond:
                    now -= 1
                return []

            with self.subTest(workers=workers), mock.patch.object(format_reader, "frames", side_effect=frames):
                format_reader.make_sheets(io.StringIO(json.dumps([{"id": str(n)} for n in range(9)])), io.StringIO(), workers)
                self.assertEqual(most, workers)


class RunWithCommand(reader._Store, _Folder):
    """`run` with FRAMES_COMMAND: nothing is downloaded here, and FR6 and FR8 hold as before."""

    @contextlib.contextmanager
    def elsewhere(self, command, chat):
        def no(*args, **kwargs):
            here.append(args)
            raise AssertionError("a download on this machine")
        here = []
        with mock.patch.dict(os.environ, {"FRAMES_COMMAND": command}), mock.patch.object(llm, "chat", side_effect=chat), mock.patch.object(describe, "frames_for", side_effect=no), \
                mock.patch.object(format_reader, "frames", side_effect=no), mock.patch.object(format_reader, "http", side_effect=no), mock.patch.object(describe, "http", side_effect=no), \
                mock.patch.object(format_reader, "sheet", side_effect=no):
            yield
        self.assertEqual(here, [])

    def test_FR10_a_run_with_sheets_from_elsewhere(self):
        met = Counter()

        @settings(derandomize=True, deadline=None, max_examples=50)
        @given(seed=SEEDS, n=st.integers(0, 12), batch=st.integers(1, 5), workers=st.integers(1, 3))
        def check(seed, n, batch, workers):
            rnd = random.Random(seed)
            targets = [film(f"tiktok:n{i:02d}", f"SECRET{i}", 2, 765_432_100 + i, None, title=f"title {i}") for i in range(n)]
            ids = [t["id"] for t in targets]
            kinds = {i: rnd.choice(("ok", "ok", "ok", "ok", "no line", "broken line", "unseen", "left out")) for i in ids}
            away = {k for k in range(1, n + 2) if rnd.random() < 0.2}
            lost = []

            def answer(k, seen):
                if k in away:
                    lost.append(seen)
                    raise RuntimeError("the model is away")
                return json.dumps([reader.reading(p + 1, i, reader.mark_for(i)[::-1] if kinds[i] == "unseen" else None) for p, i in enumerate(seen) if kinds[i] != "left out"])

            model = reader.ScriptedModel(ids, answer)
            sheets = {i: b"\xff\xd8\xff" + model.sheet(i) for i in ids}  # 33 bytes: no padding, so the model finds them
            model.keys = {base64.b64encode(data).decode(): i for i, data in sheets.items()}
            frames = {i: rnd.randint(2, 4) for i in ids}
            lines = [json.dumps(line(i, sheets[i], 9 if kinds[i] == "broken line" else frames[i], reader.mark_for(i))) for i in ids if kinds[i] != "no line"]
            rnd.shuffle(lines)
            asked = tempfile.mkdtemp(dir=self.folder)
            command = f"cat > $(mktemp {shlex.quote(asked)}/XXXXXX); {self.says(chr(10).join(lines).encode())}"
            with self.store() as db, self.elsewhere(command, model):
                got = format_reader.run(db, targets, batch=batch, workers=workers, log=lambda *a: None)
                stored = self.readings(db)
            raw = [pathlib.Path(asked, name).read_bytes() for name in os.listdir(asked)]
            self.assertEqual(sorted(x["id"] for part in raw for x in json.loads(part)), ids)  # each video once
            self.assertFalse([part for part in raw if b"SECRET" in part or b"7654321" in part or b"title" in part])

            blind = {i for i in ids if kinds[i] in ("no line", "broken line")}
            self.assertEqual(sorted(i for call in model.calls for i in call), sorted(set(ids) - blind))
            self.assertTrue(all(1 <= len(c) <= batch for c in model.calls))
            self.assertLessEqual(model.most, workers)
            failed = {i for call in lost for i in call}
            want = {i for i in ids if kinds[i] == "ok"} - failed
            self.assertEqual({i: (r["topic"], r["_frames"]) for i, r in stored.items()}, {i: (f"about {i}", frames[i]) for i in want})
            self.assertEqual(got["read"], len(want))
            alone = set(ids) - want - failed
            self.assertEqual(len(got["problems"]), len(alone) + len(lost), got["problems"])
            for i in alone:
                self.assertEqual(sum(i in str(p) for p in got["problems"]), 1, (i, got["problems"]))
            for kind in ("no line", "broken line", "unseen", "left out"):
                met[kind] += kind in kinds.values()
            met["failed"] += bool(failed)
            met["read"] += bool(want)
            met["several commands"] += len(raw) > 1

        check()
        for kind in ("no line", "broken line", "unseen", "left out", "failed", "read", "several commands"):
            self.assertGreaterEqual(met[kind], 5, met)

    def test_FR6_a_command_that_fails_costs_only_its_own_batch(self):
        """The second batch has no answer. The videos of the others are read."""
        targets = [film(f"tiktok:n{i}", f"maker{i}", 2, 90_000, None) for i in range(6)]
        ids = [t["id"] for t in targets]
        model = reader.ScriptedModel(ids, lambda k, seen: json.dumps([reader.reading(p + 1, i) for p, i in enumerate(seen)]))
        sheets = {i: b"\xff\xd8\xff" + model.sheet(i) for i in ids}
        model.keys = {base64.b64encode(data).decode(): i for i, data in sheets.items()}
        says = self.says("\n".join(json.dumps(line(i, sheets[i], 3, reader.mark_for(i))) for i in ids).encode())
        for name, bad in (("fails", "exit 1"), ("hangs", "sleep 30"), ("talks", "echo nonsense")):
            with self.subTest(name), self.store() as db, mock.patch.object(format_reader, "SHEETS_SECONDS", 2), self.elsewhere(f"if grep -q '{ids[2]}'; then {bad}; else {says}; fi", model):
                model.calls.clear()
                got = format_reader.run(db, targets, batch=2, workers=1, log=lambda *a: None)
                self.assertEqual(set(self.readings(db)), set(ids) - {ids[2], ids[3]})
                self.assertEqual((got["read"], len(got["problems"])), (4, 2))
                self.assertEqual(sorted(map(len, model.calls)), [2, 2])

    def test_without_the_variable_the_work_is_done_here(self):
        item = film("tiktok:a", "maker", 2, 90_000, None)
        model = reader.ScriptedModel([item["id"]], lambda k, seen: json.dumps([reader.reading(1, i) for i in seen]))
        with self.store() as db, mock.patch.object(llm, "chat", side_effect=model), mock.patch.object(format_reader, "sheets_elsewhere", side_effect=AssertionError), \
                mock.patch.object(format_reader, "_sheet_of", side_effect=lambda it: (model.sheet(it["id"]), 4, reader.mark_for(it["id"]))):
            self.assertNotIn("FRAMES_COMMAND", os.environ)
            self.assertEqual(format_reader.run(db, [item], log=lambda *a: None)["read"], 1)


if __name__ == "__main__":
    unittest.main()
