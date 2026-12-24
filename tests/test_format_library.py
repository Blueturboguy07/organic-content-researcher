"""The library of film formats, rules FL1 to FL4 and F5 of docs/INVARIANTS.md. Expected values come from the text of the rules."""
from __future__ import annotations

try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import contextlib
import hashlib
import io
import json
import os
import random
import re
import sys
import tempfile
import unittest
from collections import Counter
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import given, settings, strategies as st  # noqa: E402
from researcher import __main__ as command, db as D, format_library, format_reader, formats, llm  # noqa: E402
from tests.test_evidence import FLOOR, NONE, PLATFORMS, SEEDS, discover, film, group, key_of, library_pool, measured, spec_pool, structure  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=150)
JSONISH = settings(derandomize=True, deadline=None, max_examples=400)
POOL = settings(derandomize=True, deadline=None, max_examples=60)

# Advice for the cutting room, one list for each subject that FL1 names. Written by hand, not taken from the code.
ADVICE = {
    "cutting": ("Jump cut to the result", "Use quick cuts", "Cut every two seconds", "Cut out the pauses", "Cut to the next shot on each step", "Cut on the beat"),
    "captions": ("Add captions to every line", "Caption every word", "Put subtitles under the speech"),
    "zooms": ("Zoom in on the face", "Slow zoom on the plate"),
    "transitions": ("Use a whip transition", "Add a smooth transition to the second plate"),
    "overlays": ("Put a text overlay on the clip", "Overlay the price"),
    "music": ("Add trending music under it", "Put upbeat music in the background", "Play soft music under the whole video"),
    "voice-over": ("Record a voice-over", "Add a voiceover about the price", "Explain the step in a voice over"),
}
ALL_ADVICE = [x for xs in ADVICE.values() for x in xs]
# Things to film. Some use a word that also exists in the cutting room.
FILMING = ("Show the finished plate", "Hold the two jars side by side", "Ask a stranger one question", "Cut the onion in half", "Walk from the kitchen to the garden",
           "Say the price out loud", "Trim the beard with scissors", "Put the old shirt next to the new one")
LOOK_ALIKE = ("Cut the cake and show the inside", "Cut through the bread", "Cut away the dry leaves", "Cut between the joints of the chicken", "Cut the paper to the size of the box",
              "Cut to the bone with a sharp knife", "Show the clean cut in the bread", "Cut every carrot into four pieces", "Cut out the paper heart",
              "Beat the eggs in the bowl", "Beat the rug on the balcony", "Try to beat the old time", "Play the first song you learned on the piano",
              "Play one round against your brother", "Let the dog play in the garden", "Speed walk to the door", "Show the speed on the treadmill", "Ride down the hill at full speed")

JSON = st.recursive(st.one_of(st.none(), st.booleans(), st.integers(-3, 9), st.floats(), st.text(max_size=8), st.sampled_from(("a", "b", "none", "zz", "1", " a ", "A"))),
                    lambda x: st.one_of(st.lists(x, max_size=5), st.dictionaries(st.sampled_from(("v", "key", "name", "hook", "beats", "formats", "x")), x, max_size=4)), max_leaves=25)


def lines_of(rnd, fewest, most, empty=0.05):
    """[(line, is it something to film)]. Now and then nothing to film is left."""
    film_lines = [] if rnd.random() < empty else rnd.sample(FILMING + LOOK_ALIKE, rnd.randint(fewest, most))
    out = [(x, True) for x in film_lines] + [(x, False) for x in rnd.sample(ALL_ADVICE, rnd.choice((0, 0, 1, 2)))]
    rnd.shuffle(out)
    return out


class Library(unittest.TestCase):
    def assert_entry(self, e):
        for k in ("name", "hook", "on_screen", "payoff"):
            self.assertIsInstance(e[k], str)
            self.assertTrue(e[k].strip(), k)
        self.assertGreaterEqual(len(e["beats"]), 2)
        self.assertTrue(all(isinstance(b, str) and b.strip() for b in e["beats"]))

    @settings(PURE, max_examples=300)
    @given(seed=SEEDS)
    def test_FL1_something_to_film(self, seed):
        rnd = random.Random(seed)
        fields = {k: lines_of(rnd, 1, 2) for k in ("hook", "on_screen", "payoff")}
        beats = lines_of(rnd, 1, 4)[:5]  # the prompt asks for 3 to 5
        name = rnd.choice(("Two jars, one winner", "Price first, then the reason") * 4 + ("", "   "))
        got = format_library.clean_entry({"name": name, **{k: " ".join(x + "." for x, _ in v) for k, v in fields.items()}, "beats": [x for x, _ in beats], "test": "Two jars"})
        keep = {k: [x for x, ok in v if ok] for k, v in fields.items()}
        steps = [x for x, ok in beats if ok]
        if not name.strip() or len(steps) < 2 or not all(keep.values()):
            self.assertIsNone(got)
            return
        self.assertIsNotNone(got)
        self.assert_entry(got)
        self.assertEqual([b.strip(" .") for b in got["beats"]], steps)
        for k, want in keep.items():
            self.assertEqual([x.strip() for x in got[k].split(".") if x.strip()], want, k)

    def test_FL1_every_kind_of_advice_goes(self):
        """The same rule sentence by sentence, so the message names all that stay."""
        stay = []
        for subject, lines in ADVICE.items():
            for line in lines:
                for field in ("hook", "on_screen", "payoff", "beats"):
                    raw = structure("a")
                    raw[field] = [*raw[field], line] if field == "beats" else f"{raw[field]}. {line}."
                    if line in json.dumps(format_library.clean_entry(raw)):
                        stay.append((subject, line, field))
        self.assertEqual(sorted({x[:2] for x in stay}), [])

    def test_FL1_a_step_with_a_look_alike_word_stays(self):
        """These are filmed with the hands. Only advice about the edit goes."""
        lost = []
        for line in LOOK_ALIKE:
            raw = structure("a")
            got = format_library.clean_entry({**raw, "beats": [*raw["beats"], line]})
            if line not in got["beats"]:
                lost.append(line)
        self.assertEqual(lost, [])

    @JSONISH
    @given(raw=JSON, swap=st.sampled_from(("hook", "on_screen", "beats", "payoff", "name", "test")))
    def test_FL1_no_entry_from_a_broken_reply(self, raw, swap):
        for x in (raw, {**structure("a"), swap: raw}):
            got = format_library.clean_entry(x)
            if got is not None:
                self.assert_entry(got)

    @PURE
    @given(names=st.lists(st.sampled_from(("Two jars, one winner", "two jars one WINNER", "Price first", "Old shirt, new shirt")), max_size=7), take=st.booleans(), wrap=st.booleans())
    def test_entries_have_one_key_each(self, names, take, wrap):
        reply = json.dumps([{**structure("x"), "name": n} for n in names])
        got = format_library.parse_formats(f"Here it is:\n```json\n{reply}\n```" if wrap else reply)
        keys = [e["key"] for e in got]
        self.assertEqual(len(keys), len(set(keys)))
        plain = {"".join(c for c in n.lower() if c.isalpha()) for n in names}
        self.assertEqual({"".join(c for c in e["name"].lower() if c.isalpha()) for e in got}, plain)
        taken = keys[:1] if take else []
        self.assertEqual([e["key"] for e in format_library.parse_formats(reply, taken)], [k for k in keys if k not in taken])

    @JSONISH
    @given(x=JSON, rows=st.lists(st.fixed_dictionaries({}, optional={"v": st.one_of(st.integers(-2, 9), JSON), "key": st.one_of(st.sampled_from(("a", "b", "none", "zz")), JSON)}), max_size=8),
           n=st.integers(0, 6), keys=st.sampled_from(((), ("a",), ("a", "b"))), shape=st.sampled_from(("any", "rows", "text", "cut")), junk=st.text(max_size=30))
    def test_FL2_known_keys(self, x, rows, n, keys, shape, junk):
        reply = {"any": json.dumps(x), "rows": json.dumps(rows), "text": junk, "cut": json.dumps(rows)[:-2]}[shape]
        got = format_library.parse_assignment(reply, n, list(keys))
        self.assertIsInstance(got, dict)
        for pos, key in got.items():
            self.assertIs(type(pos), int)
            self.assertTrue(0 <= pos < n, (pos, n))
            self.assertIn(key, {*keys, "none"})

    @PURE
    @given(says=st.lists(st.sampled_from(("a", "b", "none", "zz", None)), min_size=1, max_size=12), seed=SEEDS)
    def test_FL2_a_good_reply_is_kept(self, says, seed):
        """Video 1 of the prompt is position 0. An unknown key is none, and a video that is left out stays open."""
        rows = [{"v": i + 1, "key": k} for i, k in enumerate(says) if k is not None]
        random.Random(seed).shuffle(rows)
        got = format_library.parse_assignment(json.dumps(rows), len(says), ["a", "b"])
        self.assertEqual(got, {i: k if k in ("a", "b") else "none" for i, k in enumerate(says) if k is not None})

    def test_only_original_work_with_a_structure_can_name_a_format(self):
        raw = {"visual": "talking head", "is_original_creator": True, "what_happens": "Two plates", "format": {k: v for k, v in structure("a").items() if k not in ("key", "test")}}
        self.assertTrue(format_library.usable(format_reader.clean_reading(raw, 4)))
        for bad in ({"is_original_creator": False}, {"format": {}}, {"format": {**raw["format"], "name": ""}}, {"format": {**raw["format"], "beats": ["One"]}}):
            self.assertFalse(format_library.usable(format_reader.clean_reading({**raw, **bad}, 4)), bad)


LIST_TITLE, TUTORIAL_TITLE = "3 mistakes killing your savings", "How to set up a home studio tutorial"


def passes_older_gates(rows, floor=FLOOR):
    """FL4 from its text. rows: (creator, platform, views) of the checked videos. Consistent means 60% hits, and then the median is a hit too."""
    by = {}
    for who, _, views in rows:
        by.setdefault(who, []).append(views >= floor)
    hits = sum(map(sum, by.values()))
    together = sum(any(x) for x in by.values()) >= 2 and hits >= 3 and hits / len(rows) >= 0.6
    strong = [x for x in by.values() if sum(x) / len(x) >= 0.6]
    return together or (len(strong) >= 2 and sum(map(sum, strong)) >= 3)


class LibraryInDiscovery(unittest.TestCase):
    @POOL
    @given(seed=SEEDS, one=st.sampled_from(("a", "")))
    def test_FL3_the_library_decides(self, seed, one):
        """Plenty of unread videos whose words name an older format. They form formats until one single video has a structure."""
        rnd = random.Random(seed)
        old = [film(f"tiktok:o{c}_{j}", f"maker{c}", rnd.uniform(0, 6), rnd.choice((90_000, 90_000, 90_000, 9_000)), None, title=LIST_TITLE if c % 2 else TUTORIAL_TITLE)
               for c in range(rnd.randint(8, 12)) for j in range(3)]
        self.assertTrue(discover(old)["formats"])  # without a library the words decide
        blank = [film(f"tiktok:b{c}_{j}", f"blank{c}", rnd.uniform(0, 6), 90_000, dict(NONE), title=LIST_TITLE) for c in range(rnd.randint(0, 5)) for j in range(3)]
        lead = group("a", [(3, 1)] * rnd.randint(2, 6)) if one else [film("tiktok:one", "someone", 2, 900, dict(NONE))]
        pool = old + blank + lead
        rnd.shuffle(pool)
        doc = discover(pool)
        self.assertEqual([f["format_key"] for f in doc["formats"]], ["structure|a"] if one else [])
        self.assertEqual(doc["also_checked"], [])
        self.assertEqual(doc["stats"]["not_read"], len(old))
        for f in doc["formats"]:
            mine = {it["id"] for it in lead}
            self.assertLessEqual({x["id"] for x in f["examples"]}, mine)
            self.assertEqual((f["episode_count"], f["saturation"]["videos"]), (len(lead), len(lead)))

    @settings(POOL, max_examples=120)
    @given(seed=SEEDS)
    def test_FL4_shared(self, seed):
        """Small groups around the gates: one or two creators, two or three hits, 60% or just below, and one strong pair among many misses."""
        rnd = random.Random(seed)
        pool, plats = [], rnd.sample(PLATFORMS, 2)
        for key in ("a", "b", "c", "d"):
            wins = [rnd.choice(((1, 0), (2, 0), (3, 0), (3, 2), (2, 2), (1, 1), (4, 1))) for _ in range(rnd.randint(1, 4))]
            wins += [(0, rnd.randint(1, 3)) for _ in range(rnd.choice((0, 0, 1, 2, 5)))]
            pool += group(key, wins, platform=rnd.choice(plats), miss=rnd.choice((30_000, 49_999)), hit=rnd.choice((50_000, 80_000)))
        rnd.shuffle(pool)
        self.check_gates(pool, 14)

    @POOL
    @given(seed=SEEDS, days=st.sampled_from((3, 7, 14, 21)))
    def test_FL4_shared_in_a_mixed_pool(self, seed, days):
        pool = library_pool(seed)
        if any(it["structure"] for it in pool):
            self.check_gates(pool, days)

    def check_gates(self, pool, days):
        by = spec_pool(pool, days)[2]
        doc = discover(pool, days)
        self.assertEqual({f["format_key"] for f in doc["formats"]}, {"structure|" + k for k, rows in by.items() if passes_older_gates(rows)})
        self.assertEqual({f["format_key"]: (f["checked"], f["hits"], f["creators"], f["hit_creators"]) for f in doc["also_checked"]},
                         {"structure|" + k: (len(rows), sum(r[2] >= FLOOR for r in rows), len({r[0] for r in rows}), len({r[0] for r in rows if r[2] >= FLOOR}))
                          for k, rows in by.items() if not passes_older_gates(rows)})

    def test_FL4_edges_by_hand(self):
        for wins, shown in (([(5, 0)], False), ([(1, 0), (1, 0)], False), ([(2, 0), (1, 0)], True), ([(3, 1), (0, 1)], False), ([(2, 1), (1, 1)], True), ([(2, 1), (1, 2)], False),
                            ([(3, 2), (3, 2)] + [(0, 5)] * 3, True), ([(3, 2), (2, 2)] + [(0, 5)] * 3, False), ([(1, 0), (1, 0)] + [(0, 5)] * 3, False), ([(2, 0), (1, 0)] + [(0, 5)] * 3, True)):
            doc = discover(group("a", wins))
            self.assertEqual((len(doc["formats"]), len(doc["also_checked"])), (1, 0) if shown else (0, 1), wins)

    @settings(POOL, max_examples=120)
    @given(seed=SEEDS, library=st.booleans(), days=st.sampled_from((7, 14)))
    def test_F5_example_mix(self, seed, library, days):
        """Few or many creators, one of them posts most hits, and Instagram has one old hit, several, or none."""
        rnd = random.Random(seed)
        pool = []
        for c in range(rnd.randint(2, 9)):
            plat = rnd.choice(("tiktok", "youtube"))
            for j in range(rnd.choice((1, 1, 2, 3)) if c else 9):
                pool.append(film(f"{plat}:{c}_{j}", f"maker{c}", rnd.uniform(0, 6), rnd.choice((50_000, 90_000, 2_000_000)), None, platform=plat))
            if rnd.random() < 0.3:
                pool.append(film(f"{plat}:{c}_miss", f"maker{c}", 0.1, 49_999, None, platform=plat))
        for c in range(rnd.choice((0, 1, 1, 3))):
            pool.append(film(f"instagram:{c}", f"gram{c}", rnd.uniform(6, 6.9), 50_000, None, platform="instagram"))
        pool.append(film("tiktok:old", "maker0", days + 1, 5_000_000, None))
        for it in pool:
            it.update({"structure": structure("a")} if library else {"title": LIST_TITLE})
        rnd.shuffle(pool)
        found = discover(pool, days)["formats"]
        self.assertEqual(len(found), 1)
        hits = {it["id"]: it for it in pool if measured(it, days) and it["views"] >= FLOOR}
        ids = [x["id"] for x in found[0]["examples"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertLessEqual(set(ids), set(hits))
        self.assertEqual(len(ids), min(6, len(hits)))
        makers = {key_of(it) for it in hits.values()}
        self.assertEqual(len({key_of(hits[i]) for i in ids}), min(6, len(makers)))  # nobody twice while somebody waits
        if any(it["platform"] == "instagram" for it in hits.values()):
            self.assertIn("instagram", {hits[i]["platform"] for i in ids})

    @POOL
    @given(wins=st.lists(st.sampled_from(((1, 0), (2, 0), (1, 1), (0, 2), (3, 0), (2, 1), (3, 2), (1, 2), (4, 1))), min_size=2, max_size=6))
    def test_FL4_mode_says_if_a_creator_has_a_series(self, wins):
        """A series is three or more videos of one creator, 60% of them hits. Without one, the format is only shared."""
        rows = [(f"a{c}", "tiktok", FLOOR if j < h else 1) for c, (h, m) in enumerate(wins) for j in range(h + m)]
        found = discover(group("a", wins))["formats"]
        self.assertEqual(bool(found), passes_older_gates(rows))
        for f in found:
            series = any(h + m >= 3 and h / (h + m) >= 0.6 for h, m in wins)
            self.assertEqual(f["repeatability_mode"], "hybrid_series_and_niche" if series else "cross_creator_format", wins)

    def test_FL3_a_read_video_is_verified_only_by_the_format_it_follows(self):
        """The words name an older format in both cases. The library decided, so they verify nothing."""
        name = structure("a")["name"]
        follows = film("tiktok:1", "nia", 2, 90_000, structure("a"), title=LIST_TITLE)
        got, none = (formats.extract_format_fingerprint(x) for x in (follows, dict(follows, structure=dict(NONE))))
        self.assertEqual((got["format_key"], got["verified"], got["format_verified_by"]), ("structure|a", True, "vlm"))
        self.assertIn(name, got["verification_reason"])
        self.assertEqual((none["verified"], none["format_verified_by"]), (False, "unverified"))
        self.assertNotIn("frames follow", none["verification_reason"])
        f, = discover(group("a", [(3, 1)] * 3))["formats"]
        self.assertEqual({x["format_verified_by"] for x in f["examples"]}, {"vlm"})
        self.assertTrue(all(name in x["verification_reason"] for x in f["examples"]))
        self.assertEqual(f["format_key"], "structure|" + f["hook_pattern"])  # not "unclassified": it has a name in the library

    def test_the_blueprint_is_the_library_entry(self):
        plan = discover(group("a", [(3, 1)] * 4))["formats"][0]["blueprint"]
        self.assertTrue(plan["hook_template"].startswith("Show both plates at once"))
        self.assertTrue(plan["visual_structure"].startswith("One table, two plates, one person"))
        self.assertEqual((plan["beats"], plan["payoff"]), (["Show the first plate", "Show the second plate", "Taste both"], "The better plate is named"))



NAMES = [f"Library shape {x}" for x in ("alder", "birch", "cedar", "dogwood", "elm", "fir", "ginkgo", "hazel")]


def key_for(name):
    return name.lower().replace(" ", "_")


class Script:
    """A model that answers from its prompt alone, so the order of parallel calls does not matter. It keeps every prompt and what it meant.

    A group call names some formats, known ones too, and one that nobody can film. A merge call keeps some of them."""

    def __init__(self, seed, sure=False):
        self.seed, self.sure, self.calls = seed, sure, []

    def __call__(self, stage, content, *a, **kw):
        text = content if isinstance(content, str) else json.dumps(content)
        rnd = random.Random(hashlib.sha256(f"{self.seed}{text}".encode()).hexdigest())
        lines = [x.split(" | ") for x in text.splitlines() if re.match(r"\d+ \| ", x)]
        kind = "assign" if "Give each video below" in text else "merge" if "found in separate groups" in text else "group"
        mood = "good" if self.sure else rnd.choice(("good", "good", "good", "junk", "fail"))
        call = {"kind": kind, "mood": mood, "text": text, "lines": lines, "said": []}
        self.calls.append(call)
        if mood == "fail":
            raise RuntimeError("the model is away")
        if mood == "junk":
            return rnd.choice(("", "Sorry, I can not do that.", "[1, 2", "{}", "[]", '[{"v": "x"}, 7, null]'))
        if kind == "assign":
            keys = re.findall(r"^(library_shape_\w+):", text, re.M)
            rows = []
            for cells in lines:
                says = rnd.choice((*keys, *keys, "none", "library_shape_unheard_of", None))
                if says:
                    rows.append({"v": int(cells[0]), "key": says})
                    call["said"].append((cells[2], says if says in keys else "none"))
            rows += [{"v": len(lines) + 1, "key": "none"}, {"v": 0, "key": "none"}]
            rnd.shuffle(rows)
            return json.dumps(rows)
        names = [n for n in NAMES if n in text] if kind == "merge" else rnd.sample(NAMES, rnd.randint(1, 3))
        if kind == "merge":
            names = rnd.sample(names, rnd.randint(1, len(names)))
        entries = [{**{k: v for k, v in structure("x").items() if k != "key"}, "name": n, "test": f"Told by {kind} {self.seed}"} for n in names]
        call["said"] = [{**e, "key": key_for(e["name"])} for e in entries]
        return json.dumps(entries + [{"name": "Library shape without an end", "hook": "Wave", "on_screen": "A street", "beats": ["Walk", "Stop"], "payoff": ""}])


class StoreOfTheLibrary(unittest.TestCase):
    """The test keeps its own library and assignments, moves them by the rule, and compares them with the store after each step."""

    def add_readings(self, db, world, rnd, n):
        new = {}
        for _ in range(n):
            i = len(world["readings"])
            kind = rnd.choice(("good",) * 6 + ("repost", "shapeless"))
            r = {"visual": rnd.choice(("talking head", "animation", "demonstration or workout")), "is_original_creator": kind != "repost", "what_happens": f"Moment {i} happens",
                 "format": {**{k: v for k, v in structure("x").items() if k not in ("key", "test")}, "name": "" if kind == "shapeless" else f"Shape of reading {i}"},
                 "views": 987_654, "likes": 456_789, "author": "secrethandle", "_frames": 4}
            iid = f"tiktok:secretid{i}"
            world["readings"][iid] = {"name": r["format"]["name"], "good": kind == "good", "what": r["what_happens"]}
            new[iid] = r
        format_reader.save(db, new, "test")

    def read_store(self, db):
        lib = {r["key"]: json.loads(r["data"]) for r in db.execute("SELECT key, data FROM format_library ORDER BY rowid")}
        return lib, {r["item_id"]: r["key"] for r in db.execute("SELECT item_id, key FROM format_assignments")}

    def step(self, db, world, op, seed, met, sure=False):
        lib, given_to = dict(world["library"]), dict(world["assigned"])
        db.execute("UPDATE format_assignments SET assigned_at=7")
        db.commit()
        script = Script(seed, sure)
        with mock.patch.object(llm, "chat", side_effect=script):
            if op == "assign":
                rep = format_library.assign(db, log=lambda *a: None)
            else:
                try:
                    new = format_library.build(db, log=lambda *a: None, **({"fresh": True} if op == "fresh" else {}))
                except RuntimeError:  # the rule does not say what a merge call that fails does to the caller
                    self.assertIn(("merge", "fail"), {(c["kind"], c["mood"]) for c in script.calls})
                    new = None
        text = "\n".join(c["text"] for c in script.calls)
        for secret in ("987654", "987,654", "456789", "secrethandle", "secretid", "tiktok:"):
            self.assertNotIn(secret, text)
        by_name = {r["name"]: i for i, r in world["readings"].items() if r["name"]}
        asked = [by_name[x[2]] for c in script.calls if c["kind"] != "merge" for x in c["lines"]]
        self.assertEqual(len(asked), len(set(asked)))  # nobody is asked twice
        for c in script.calls:
            if c["kind"] != "merge":
                self.assertEqual([int(x[0]) for x in c["lines"]], list(range(1, len(c["lines"]) + 1)))

        if op == "assign":
            todo = [i for i in world["readings"] if i not in given_to]
            if not lib:
                self.assertEqual((script.calls, rep["assigned"]), ([], 0))
                met["assign without a library"] += 1
            else:
                self.assertEqual(sorted(asked), sorted(i for i in todo if world["readings"][i]["good"]))
                given_to |= {i: "none" for i in todo if not world["readings"][i]["good"]}
                given_to |= {by_name[name]: key for c in script.calls for name, key in c["said"]}
                self.assertEqual((rep["asked"], rep["assigned"]), (len(todo), len(given_to) - len(world["assigned"])))
                self.assertEqual(len(rep["problems"]), sum(c["mood"] == "fail" for c in script.calls))
                for c in script.calls:
                    self.assertTrue(all(k in c["text"] and f["name"] in c["text"] for k, f in lib.items()))
                    self.assertTrue(all(x[-1] == world["readings"][by_name[x[2]]]["what"] for x in c["lines"]))
                met["left out"] += any(i not in given_to for i in todo)
                met["several assign calls"] += len(script.calls) > 1
            kept = world["assigned"]
        else:
            placed = {i for i, k in given_to.items() if k != "none"} if op == "build" and lib else set()
            self.assertEqual(sorted(asked), sorted(i for i, r in world["readings"].items() if r["good"] and i not in placed))
            groups = [c for c in script.calls if c["kind"] == "group"]
            for c in groups:
                self.assertEqual({len(x) for x in c["lines"]}, {7})  # the seven columns that the prompt names, up to the payoff
                for f in lib.values():
                    self.assertEqual(f["name"] in c["text"], op == "build", op)
            known = lib if op == "build" else {}
            found = {e["key"]: e for c in groups for e in c["said"] if e["key"] not in known}
            merges = [c for c in script.calls if c["kind"] == "merge"]
            self.assertEqual(len(merges), int(len(groups) > 1 and bool(found)))
            for c in merges:
                self.assertTrue(all(e["name"] in c["text"] and e["payoff"] in c["text"] for e in found.values()))
                merged = {e["key"]: e for e in c["said"] if e["key"] not in known}
                met["merged" if merged else "merge lost"] += 1
                found = {} if new is None else merged or found
            if new is not None:
                self.assertEqual({e["key"]: e for e in new}, found)
            if found:
                lib = {**known, **found}
                given_to = {} if op == "fresh" else {i: k for i, k in given_to.items() if k != "none"}
                met[f"{op} over an older library"] += bool(world["library"])
                met["a none answer is open again"] += op == "build" and "none" in world["assigned"].values()
            else:
                met["nothing found"] += bool(world["library"] and world["assigned"])
            met["known name again"] += op == "build" and any(e["key"] in world["library"] for c in groups for e in c["said"])
            kept = given_to
        self.assertEqual(self.read_store(db), (lib, given_to), op)
        old = dict(db.execute("SELECT item_id, assigned_at FROM format_assignments").fetchall())
        self.assertTrue(all(old[i] == 7 for i in kept))  # an earlier answer is not even written again
        got = format_library.structures(db)
        self.assertEqual(got, {i: lib.get(k, NONE) for i, k in given_to.items()} if lib else {})
        world["library"], world["assigned"] = lib, given_to

    def play(self, seed, met, big=False):
        rnd = random.Random(seed)
        ops = ["read"] + [rnd.choice(("read", "build", "build", "fresh", "assign", "assign", "assign")) for _ in range(8)]
        if big:
            ops = ["read", "fresh", "assign", "read", "build", "assign", "build"]
        world = {"readings": {}, "library": {}, "assigned": {}}
        with tempfile.TemporaryDirectory() as td, mock.patch.object(D, "DB_PATH", os.path.join(td, "store.sqlite")):
            db = D.connect()
            try:
                for n, op in enumerate(ops):
                    if op == "read":
                        self.add_readings(db, world, rnd, rnd.randint(380, 400) if big else rnd.randint(1, 30))
                    else:
                        self.step(db, world, op, f"{seed}/{n}", met, sure=n == 1 and rnd.random() < 0.7)
            finally:
                db.close()

    def test_FL5_store_of_the_library(self):
        met = Counter()

        @settings(derandomize=True, deadline=None, max_examples=70)
        @given(seed=SEEDS)
        def check(seed):
            self.play(seed, met)

        check()
        for seed in range(12):  # more readings than one group holds
            self.play(seed, met, big=True)
        for kind, least in (("build over an older library", 10), ("fresh over an older library", 10), ("a none answer is open again", 10), ("nothing found", 10), ("known name again", 10),
                            ("assign without a library", 5), ("left out", 10), ("several assign calls", 10), ("merged", 5), ("merge lost", 2)):
            self.assertGreaterEqual(met[kind], least, met)


class LibraryCommand(unittest.TestCase):
    def run_it(self, *args, chat=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["researcher", "format-library", *args]), mock.patch.object(llm, "chat", side_effect=chat or AssertionError("no model call is needed")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return command.main(), out.getvalue(), err.getvalue()

    def test_build_assign_list_and_a_wrong_option(self):
        def model(stage, content, *a, **kw):
            if "Give each video below" in content:
                return json.dumps([{"v": 1, "key": "two_plates_one_winner"}, {"v": 2, "key": "none"}])
            return json.dumps([{**structure("x"), "name": "Two plates, one winner"}])

        def broken(*a, **kw):
            raise RuntimeError("the model is away")

        with tempfile.TemporaryDirectory() as td, mock.patch.object(D, "DB_PATH", os.path.join(td, "store.sqlite")):
            db = D.connect()
            raw = {"visual": "talking head", "is_original_creator": True, "what_happens": "Two plates", "_frames": 4,
                   "format": {k: v for k, v in structure("x").items() if k not in ("key", "test")}}
            format_reader.save(db, {f"tiktok:{i}": raw for i in range(3)}, "test")
            db.close()

            def assigned():
                db = D.connect()
                try:
                    return sorted(r["key"] for r in db.execute("SELECT key FROM format_assignments"))
                finally:
                    db.close()

            self.assertEqual(self.run_it()[:2], (0, ""))  # an empty library
            rc, out, _ = self.run_it("--build", chat=model)
            self.assertEqual((rc, assigned()), (0, []))
            self.assertRegex(out, r"(?m)^1 new format")
            self.assertNotIn("Show the first plate", out)  # the list is only printed when it was asked for
            rc, out, _ = self.run_it("--build", "--fresh", "--assign", chat=model)
            self.assertEqual((rc, assigned()), (0, ["none", "two_plates_one_winner"]))
            self.assertIn("Assigned 2 of 3 readings", out)
            self.assertNotIn("Show the first plate", out)
            for args in ((), ("--list",)):
                rc, out, _ = self.run_it(*args)
                self.assertEqual(rc, 0)
                for part in ("two_plates_one_winner", "Two plates, one winner", "Show both plates at once", "One table, two plates, one person", "Show the first plate", "Taste both", "The better plate is named"):
                    self.assertIn(part, out)
            rc, out, err = self.run_it("--assign", "--list", chat=broken)
            self.assertEqual((rc, assigned()), (0, ["none", "two_plates_one_winner"]))
            self.assertIn("Assigned 0 of 1 readings", out)
            self.assertIn("Show the first plate", out)
            self.assertIn("the model is away", err)
            rc, _, err = self.run_it("--no-such-option")
            self.assertEqual(rc, 2)
            self.assertIn("--no-such-option", err)
            self.assertEqual(self.run_it("--help")[0], 0)


if __name__ == "__main__":
    unittest.main()
