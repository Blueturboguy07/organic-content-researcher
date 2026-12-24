"""Edit style rules ES1 to ES9 of docs/INVARIANTS.md, and matching the footage that people really have."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import contextlib
import copy
import io
import json
import math
import os
import re
import socket
import statistics
import sys
import tempfile
import time
import unittest
from collections import Counter
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import example, given, settings, strategies as st  # noqa: E402
from researcher import describe, edit_cli, edit_probe, edit_styles as E  # noqa: E402
from tests import _page as P  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=100)
NOW = 1797940800  # 2026-12-22 12:00:00 UTC
DAY = 86400
BASES = {"measured", "seen", "seen+measured"}
# What a viewer would call the raw footage behind each picture type that has one clear answer.
FOOTAGE_OF = {
    "talking head": "talking_head_selfie",
    "screen recording or app demo": "screen_demo",
    "podcast or interview clip": "interview",
    "split screen or comparison": "side_by_side",
    "vlog or day in the life": "desk_vlog",
}


def clip(iid, author="maker", age=3.0, views=120_000, visual="talking head", captions="word_by_word", shot=2.0,
         seconds=30.0, frames=6, original=True, title="How I plan my week", silence=0.02, now=NOW, **edit):
    return {
        "id": iid, "platform": "tiktok", "url": f"https://www.tiktok.com/@{author}/video/{iid}", "author": author,
        "title": title, "text": "", "visual": visual, "views": views, "author_followers": 8_000,
        "published_at": None if age is None else now - round(age * DAY), "duration": seconds, "numbers": {"views": views},
        "desc": {"visual": visual, "is_original_creator": original, "_frames": frames,
                 "edit": dict({"caption_style": captions, "hook_edit": "face_plus_headline", "overlays": ["b_roll_cutaway"],
                               "setting": "desk"}, **edit)},
        "edit_signals": None if shot is None else {
            "duration_seconds": seconds, "has_audio": True, "is_vertical": True, "cut_count": max(0, round(seconds / shot) - 1),
            "cuts_in_first_3s": 1, "avg_shot_seconds": shot, "first_cut_seconds": min(shot, 2.5), "loudness_lufs": -14.0,
            "lra_lu": 4.0, "silence_ratio": silence},
    }


CLIPS = st.lists(st.fixed_dictionaries({
    "author": st.sampled_from(("ana", "Ana", "ben", "cy", "dee")),
    "age": st.one_of(st.floats(0, 13), st.floats(0, 13), st.floats(0, 13), st.floats(0, 30), st.none()),
    "views": st.one_of(st.integers(50_000, 5_000_000), st.sampled_from((50_000, 90_000)), st.sampled_from((49_999, 0, None))),
    "visual": st.one_of(st.sampled_from(("talking head", "screen recording or app demo")), st.sampled_from(describe.VISUALS + [None])),
    "captions": st.sampled_from(("word_by_word", "phrase_blocks") + describe.CAPTION_STYLES + (None,)),
    "shot": st.one_of(st.floats(0.3, 3), st.floats(0.3, 3), st.floats(0.3, 40), st.none()),
    "seconds": st.floats(3, 180),
    "frames": st.sampled_from((0, 1, 6, 6, 6)),
    "original": st.sampled_from((True, True, True, None, False)),
}), max_size=18).map(lambda rows: [clip(f"v{i}", **r) for i, r in enumerate(rows)])


NO_CUTS = r"(?i)\b(no cuts?|one take|without (a )?cuts?|do not cut|not cut)\b"


def sentences(plan):
    return [x.strip() for s in plan["steps"] for x in re.split(r"(?<=[.!?])\s+", s["step"]) if x.strip()]


def asks_to_cut_pauses(plan):
    return [x for x in sentences(plan) if re.search(r"(?i)\b(cut|trim|remove|tighten|delete|drop)\b.*\b(pauses?|silences?|breaths?|gaps?)\b", x)
            and not re.match(r"(?i)(do not|never)\b", x)]


def asks_to_caption_speech(plan):
    return [x for x in sentences(plan) if re.search(r"(?i)\b(speech|spoken|voice)\b", x) and re.search(r"(?i)caption|sync", x)
            and not re.match(r"(?i)(do not|never)\b", x)]


def build(items, **kw):
    return E.build(items, now_ts=NOW, **kw)


def usable(it):
    """The gate of ES1, ES2 and RC3 for pictures with one clear footage type, from the text of the rules."""
    return (it["desc"]["_frames"] >= 1 and it["desc"]["is_original_creator"] is not False and it["published_at"] is not None
            and (NOW - it["published_at"]) / DAY <= 14 and (it["views"] or 0) >= 50_000
            and it["desc"]["edit"]["caption_style"] is not None and it["edit_signals"] is not None)


class EditStyleRules(unittest.TestCase):
    @PURE
    @given(items=CLIPS)
    def test_ES1_seen_or_nothing(self, items):
        for it in items:
            kind = E.footage_type(it)
            if it["desc"]["_frames"] < 1 or it["desc"]["is_original_creator"] is False:
                self.assertIsNone(kind)
            elif it["visual"] in FOOTAGE_OF:
                self.assertEqual(kind, FOOTAGE_OF[it["visual"]])
            bare = {k: x for k, x in it.items() if k != "desc"}
            self.assertIsNone(E.footage_type(bare))

    @PURE
    @given(items=CLIPS)
    def test_ES2_evidence(self, items):
        doc = build(items)
        by_id = {it["id"]: it for it in items}
        for r in doc["references"]:
            it = by_id[r["id"]]
            self.assertTrue(usable(it), r["id"])
            self.assertIn(r["footage"], E.FOOTAGE_TYPES)
            self.assertEqual(r["edit"]["measured"]["avg_shot_seconds"], it["edit_signals"]["avg_shot_seconds"])
            self.assertEqual(r["edit"]["seen"]["caption_style"], it["desc"]["edit"]["caption_style"])
        clear = {it["id"] for it in items if usable(it) and it["visual"] in FOOTAGE_OF}
        self.assertLessEqual(clear, {r["id"] for r in doc["references"]})
        for s in doc["styles"]:
            self.assertTrue(s["mechanics"])
            for m in s["mechanics"]:
                self.assertIn(m["basis"], BASES)
                self.assertTrue(0 < m["support"] <= m["of"] == len(s["reference_ids"]))

    @PURE
    @given(items=CLIPS)
    def test_ES2_no_evidence_no_mechanic(self, items):
        refs = build(items)["references"]
        blind, unmeasured = copy.deepcopy(refs), copy.deepcopy(refs)
        for r in blind:
            r["edit"]["seen"] = {}
        for r in unmeasured:
            r["edit"]["measured"], r["edit"]["pace"] = {}, None
        self.assertFalse({"captions", "inserts"} & {m["key"] for m in E.mechanics(blind)})
        self.assertFalse({"cadence", "audio"} & {m["key"] for m in E.mechanics(unmeasured)})
        self.assertTrue(all(m["basis"] == "measured" for m in E.mechanics(blind)))
        self.assertTrue(all(m["basis"] == "seen" for m in E.mechanics(unmeasured)))

    @PURE
    @given(items=CLIPS)
    def test_ES3_partition(self, items):
        doc = build(items)
        kind = {r["id"]: r["footage"] for r in doc["references"]}
        listed = [(i, s["footage"]) for s in doc["styles"] for i in s["reference_ids"]]
        self.assertEqual(sorted(listed), sorted(kind.items()))
        self.assertEqual(len({s["style_id"] for s in doc["styles"]}), len(doc["styles"]))

    @PURE
    @given(items=CLIPS)
    def test_ES4_proven(self, items):
        doc = build(items)
        who = {r["id"]: r["author"].lower() for r in doc["references"]}
        for s in doc["styles"]:
            makers = {who[i] for i in s["reference_ids"]}
            self.assertEqual(s["proven"], len(makers) >= 2)
            self.assertEqual(s["creator_count"], len(makers))

    @PURE
    @given(items=CLIPS, f=st.sampled_from(list(E.FOOTAGE_TYPES)), wait=st.floats(0, 16))
    def test_ES5_footage_is_a_gate(self, items, f, wait):
        doc = build(items)
        now = NOW + wait * DAY
        recent = {r["footage"] for r in doc["references"] if (now - r["published_at"]) / DAY <= 14}
        got = E.match(doc, footage=f, now_ts=now, k=20)["matches"]
        kinds = {(m["footage"], m["fit"]) for m in got}
        kinds |= {(r["footage"], m["fit"]) for m in got for r in m["references"]}
        if f in recent:
            self.assertEqual(kinds, {(f, "exact")})
        else:
            self.assertLessEqual(kinds, {(t, "close") for t in E.RELATED[f]})
            self.assertEqual(bool(kinds), bool(recent & set(E.RELATED[f])))

    @PURE
    @given(items=CLIPS, r=st.one_of(st.sampled_from((0.04, 0.5, 12.34, 12.36, 29.96)), st.floats(0.01, 7200)))
    def test_ES6_plan_fits_the_footage(self, items, r):
        doc = build(items + [clip("base", seconds=30.0)])
        for s in doc["styles"]:
            plan = E.edit_plan(s, r)
            self.assertLessEqual(plan["target_seconds"], r)
            if r >= 1:
                self.assertGreater(plan["target_seconds"], 0)
        for m in E.match(doc, footage="talking_head_selfie", seconds=r, now_ts=NOW)["matches"]:
            self.assertLessEqual(m["plan"]["target_seconds"], r)

    @PURE
    @given(items=CLIPS, f=st.sampled_from(list(E.FOOTAGE_TYPES)), about=st.sampled_from(("", "budgeting tips", "gym")),
           seconds=st.one_of(st.none(), st.floats(1, 900)), speech=st.sampled_from((None, True, False)), k=st.integers(1, 6))
    def test_ES7_order(self, items, f, about, seconds, speech, k):
        doc = build(items)
        before = copy.deepcopy(doc)
        ask = {"footage": f, "about": about, "seconds": seconds, "has_speech": speech, "now_ts": NOW, "k": k}
        got = E.match(doc, **ask)
        scores = [m["score"] for m in got["matches"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertTrue(all(0 <= x <= 100 for x in scores))
        self.assertLessEqual(len(scores), k)
        self.assertEqual(doc, before)
        self.assertEqual(E.match(json.loads(json.dumps(doc)), **ask), got)

    @PURE
    @given(seconds=st.floats(1, 180), others=st.integers(0, 3))
    def test_ES8_one_take(self, seconds, others):
        def uncut(i):
            it = clip(f"take{i}", f"t{i}", seconds=seconds, shot=seconds)
            it["edit_signals"].update(cut_count=0, cuts_in_first_3s=0, first_cut_seconds=None)
            return it
        doc = build([uncut(i) for i in range(others + 1)])
        self.assertEqual([s["pace"] for s in doc["styles"]], ["long_take"])
        self.assertTrue(all(r["edit"]["pace"] == "long_take" for r in doc["references"]))
        cadence = next(m for m in doc["styles"][0]["mechanics"] if m["key"] == "cadence")
        plan = E.edit_plan(doc["styles"][0], 60)
        for step in [cadence["step"]] + [s["step"] for s in plan["steps"] if s["key"] == "cadence"]:
            self.assertRegex(step.lower(), r"\b(no cuts?|one take|without (a )?cuts?|do not cut|not cut)\b")
            self.assertNotRegex(step, r"(?i)about every|\b[1-9]\d* cuts?\b")

    @PURE
    @given(cuts=st.lists(st.sampled_from((0, 0, 0, 1, 2, 5)), min_size=1, max_size=7), speech=st.sampled_from((None, True, False)))
    def test_ES8_median_of_the_style(self, cuts, speech):
        """Slow clips of 60 seconds. Some were never cut, some were cut a few times. All of them are long takes."""
        items = [clip(f"c{i}", f"m{i}", seconds=60, shot=60 / (n + 1)) for i, n in enumerate(cuts)]
        for it, n in zip(items, cuts):
            it["edit_signals"].update(cut_count=n, cuts_in_first_3s=0, first_cut_seconds=60 / (n + 1) if n else None)
        doc = build(items)
        self.assertEqual([s["pace"] for s in doc["styles"]], ["long_take"])
        steps = [m["step"] for m in doc["styles"][0]["mechanics"] if m["key"] == "cadence"]
        steps += [s["step"] for s in E.edit_plan(doc["styles"][0], 60, speech)["steps"] if s["key"] == "cadence"]
        self.assertEqual(len(steps), 2)
        for step in steps:
            if statistics.median(cuts) == 0:
                self.assertRegex(step, NO_CUTS)
                self.assertNotRegex(step, r"(?i)about every|\b[1-9]\d* cuts?\b")
            elif statistics.median(cuts) >= 1:
                self.assertNotRegex(step, NO_CUTS)

    @PURE
    @given(visual=st.sampled_from(sorted(FOOTAGE_OF) + ["demonstration or workout"]), captions=st.sampled_from(describe.CAPTION_STYLES),
           hook=st.sampled_from(describe.HOOK_EDITS), silence=st.sampled_from((0.0, 0.02, 0.1, 0.4)), uncut=st.booleans(),
           speech=st.sampled_from((None, True, False)), raw=st.one_of(st.none(), st.floats(1, 600)), makers=st.integers(1, 3))
    def test_ES9_steps_agree(self, visual, captions, hook, silence, uncut, speech, raw, makers):
        items = [clip(f"p{i}", f"m{i}", visual=visual, captions=captions, silence=silence, shot=30.0 if uncut else 2.0, hook_edit=hook)
                 for i in range(makers)]
        if uncut:
            for it in items:
                it["edit_signals"].update(cut_count=0, cuts_in_first_3s=0, first_cut_seconds=None)
        doc = build(items)
        kind = FOOTAGE_OF.get(visual, "handheld_pov")
        plans = [E.edit_plan(doc["styles"][0], raw, speech)]
        plans += [m["plan"] for m in E.match(doc, footage=kind, seconds=raw, has_speech=speech, now_ts=NOW)["matches"]]
        self.assertEqual(len(plans), 2)
        spoken = kind in ("talking_head_selfie", "interview") or captions in ("word_by_word", "phrase_blocks", "full_sentences")
        for plan in plans:
            if uncut or speech is False or not spoken:
                self.assertEqual(asks_to_cut_pauses(plan), [])
            if speech is False:
                self.assertEqual(asks_to_caption_speech(plan), [])

    def test_ES7_bad_input(self):
        doc = build([clip("a")])
        for bad in ({"footage": "drone"}, {"footage": "interview", "seconds": 0}, {"footage": "interview", "seconds": -5}):
            with self.assertRaises(ValueError):
                E.match(doc, now_ts=NOW, **bad)
        for words in ("", "something nice"):
            got = E.match(doc, about=words, now_ts=NOW)
            self.assertEqual((got["status"], got["matches"]), ("need_footage_type", []))

    def test_build_does_not_depend_on_the_order_of_the_store(self):
        items = [clip(f"v{i}", author=f"m{i % 3}", age=i, shot=1 + i % 4) for i in range(10)]
        self.assertEqual({s["style_id"]: set(s["reference_ids"]) for s in build(items)["styles"]},
                         {s["style_id"]: set(s["reference_ids"]) for s in build(items[::-1])["styles"]})


def library():
    """Three talking head makers with fast captions, one slow interview, two screen recordings, one vlog."""
    money = "3 budgeting rules that fixed my money"
    return [
        clip("th1", "nia", 2, 400_000, title=money, seconds=28, shot=2.0),
        clip("th2", "omar", 5, 150_000, title=money, seconds=32, shot=2.2),
        clip("th3", "pia", 12.5, 90_000, title=money, seconds=30, shot=2.4),
        clip("iv1", "castroom", 4, 300_000, "podcast or interview clip", "full_sentences", 9.0, 50, title="Guest on debt"),
        clip("sc1", "devon", 3, 220_000, "screen recording or app demo", "headline_only", 4.0, 24, title="Notion app setup"),
        clip("sc2", "erin", 6, 80_000, "screen recording or app demo", "headline_only", 4.4, 26, title="ChatGPT prompt trick"),
        clip("vl1", "finn", 1, 75_000, "vlog or day in the life", "none", 5.0, 40, title="Day in my life founder"),
    ]


LENGTH_SENTENCE = r"(?:Use all [\d.]+ seconds\.|Cut down to about \d+ seconds(?: from your [\d.]+ seconds)?\.)"
HALVES = st.integers(2, 240).map(lambda n: n / 2)  # typical lengths, whole and half seconds


def planned(typical, shot, raw):
    """The length step and the cadence step of a plan for a style with these two numbers."""
    style = P.edit_style("s", "talking_head_selfie", [P.video("tt:a"), P.video("tt:b", author="other")], typical_seconds=typical, median_shot_seconds=shot)
    plan = E.edit_plan(style, raw)
    text = " ".join(s["step"] for s in plan["steps"])
    return plan, text


class ES6Wording(unittest.TestCase):
    def length(self, typical, raw):
        plan, text = planned(typical, 2.5, raw)
        found = re.findall(LENGTH_SENTENCE, text)
        self.assertEqual(len(found), 1, f"typical {typical}, raw {raw}: {text}")
        if raw:
            self.assertLessEqual(plan["target_seconds"], raw)
        return found[0]

    @settings(PURE, max_examples=300)
    @given(typical=HALVES, extra=st.integers(-20, 40))
    @example(typical=30.0, extra=1)
    @example(typical=30.0, extra=2)
    @example(typical=30.5, extra=2)
    @example(typical=31.5, extra=40)
    def test_ES6_the_length_step_around_the_edge(self, typical, extra):
        raw = max(1, int(typical) + extra)
        half_up = math.floor(typical + 0.5)
        want = f"Use all {raw} seconds." if raw <= typical + 1 else f"Cut down to about {half_up} seconds from your {raw} seconds."
        self.assertEqual(self.length(typical, raw), want)

    @PURE
    @given(typical=HALVES, gap=st.sampled_from((-0.01, 0.0, 0.01)))
    def test_ES6_the_edge_is_typical_plus_one(self, typical, gap):
        said = self.length(typical, typical + 1 + gap)
        self.assertEqual(said.startswith("Use all"), gap <= 0, said)

    @PURE
    @given(typical=HALVES)
    @example(typical=30.5)
    @example(typical=31.5)
    def test_ES6_without_a_length_the_typical_one_is_rounded_half_up(self, typical):
        self.assertEqual(self.length(typical, None), f"Cut down to about {math.floor(typical + 0.5)} seconds.")

    @PURE
    @given(raw=st.one_of(st.integers(1, 31), st.integers(1001, 30999).map(lambda n: n / 1000).filter(lambda x: x != int(x))))
    @example(raw=30.5)
    @example(raw=6.25)
    @example(raw=12.345)
    def test_ES6_a_short_raw_length_is_the_target_and_is_printed_as_given(self, raw):
        plan, _ = planned(30.0, 2.5, raw)
        self.assertEqual(self.length(30.0, raw), f"Use all {raw} seconds.")
        self.assertEqual(plan["target_seconds"], raw)

    def test_ES6_a_long_raw_length_is_printed_as_given(self):
        self.assertEqual(self.length(30.0, 90.5), "Cut down to about 30 seconds from your 90.5 seconds.")

    @PURE
    @given(k=st.integers(0, 11), shot=st.sampled_from((2.0, 2.5)))
    @example(k=4, shot=2.5)
    @example(k=2, shot=2.0)
    def test_ES6_shots_are_rounded_half_up(self, k, shot):
        raw = (k + 0.5) * shot  # exactly k and a half shots, so k + 1 shots and k cuts
        _, text = planned(40.0, shot, raw)
        cuts = re.findall(r"about (\d+) cuts?\b", text)
        self.assertEqual(cuts, [str(k)] if k else [], text)
        self.assertEqual("one shot" in text, not k, text)

    @PURE
    @given(shots=st.integers(1, 40), shot=st.sampled_from((0.5, 1.0, 2.0, 2.5, 4.0)), own=st.booleans())
    @example(shots=1, shot=2.5, own=False)
    @example(shots=2, shot=2.5, own=True)
    def test_ES6_one_cut_less_than_there_are_shots(self, shots, shot, own):
        seconds = shots * shot
        _, text = planned(max(seconds, 200.0) if own else seconds, shot, seconds if own else None)
        cuts = re.findall(r"about (\d+) cuts?\b", text)
        if shots == 1:
            self.assertEqual(cuts, [], text)
            self.assertIn("one shot", text)
        else:
            self.assertEqual(cuts, [str(shots - 1)], text)
            self.assertNotIn("one shot", text)


class RealFootage(unittest.TestCase):
    def setUp(self):
        self.doc = build(library())

    def test_ninety_seconds_of_talking_about_budgeting(self):
        got = E.match(self.doc, about="me talking to camera about budgeting", seconds=90, has_speech=True, now_ts=NOW)
        self.assertEqual((got["status"], got["footage"], got["inferred"]), ("ok", "talking_head_selfie", True))
        top = got["matches"][0]
        self.assertEqual({r["id"] for r in top["references"]}, {"th1", "th2", "th3"})
        self.assertEqual((top["fit"], top["proven"]), ("exact", True))
        # The middle of 28, 30 and 32 seconds
        self.assertEqual(top["plan"]["target_seconds"], 30)
        text = json.dumps(top["plan"]["steps"])
        self.assertIn("90 seconds", text)
        self.assertIn("2.2 seconds", text)  # the middle of 2.0, 2.2 and 2.4 seconds a shot
        for step in top["plan"]["steps"]:
            self.assertIn(step["basis"], BASES)

    def test_topic_leads_between_equal_edits(self):
        items = [clip(f"m{i}", f"m{i}", title="Budgeting money and debt tips", captions="word_by_word") for i in range(2)]
        items += [clip(f"g{i}", f"g{i}", title="Gym workout for abs", captions="headline_only") for i in range(2)]
        for about, first in (("budgeting my money", "m"), ("gym workout", "g")):
            got = E.match(build(items), footage="talking_head_selfie", about=about, now_ts=NOW)["matches"]
            self.assertEqual(got[0]["references"][0]["id"][0], first)

    def test_silent_screen_recording(self):
        got = E.match(self.doc, about="silent screen recording of my app", seconds=45, has_speech=False, now_ts=NOW)
        self.assertEqual((got["status"], got["footage"]), ("ok", "screen_demo"))
        for m in got["matches"]:
            self.assertEqual({r["footage"] for r in m["references"]}, {"screen_demo"})
        self.assertEqual({r["id"] for m in got["matches"] for r in m["references"]}, {"sc1", "sc2"})

    def test_silent_footage_is_not_told_to_caption_speech_first(self):
        items = [clip(f"s{i}", f"s{i}", visual="screen recording or app demo", captions="word_by_word") for i in range(2)]
        items += [clip(f"h{i}", f"h{i}", visual="screen recording or app demo", captions="headline_only") for i in range(2)]
        got = E.match(build(items), footage="screen_demo", has_speech=False, now_ts=NOW)["matches"]
        self.assertEqual({r["id"] for r in got[0]["references"]}, {"h0", "h1"})

    def test_pauses_are_cut_only_in_an_edit_where_somebody_speaks(self):
        """The same tight reference edits, asked about by three people with different footage."""
        talk = build([clip(f"t{i}", f"t{i}", silence=0.0) for i in range(3)])
        for speech in (None, True):
            plan = E.match(talk, footage="talking_head_selfie", seconds=80, has_speech=speech, now_ts=NOW)["matches"][0]["plan"]
            self.assertTrue(asks_to_cut_pauses(plan))
            self.assertTrue(asks_to_caption_speech(plan))
        silent = E.match(talk, footage="talking_head_selfie", seconds=80, has_speech=False, now_ts=NOW)["matches"][0]["plan"]
        self.assertEqual((asks_to_cut_pauses(silent), asks_to_caption_speech(silent)), ([], []))
        # Hands at work with one headline: nobody speaks in the references, whatever the person says about the raw clip.
        hands = build([clip(f"h{i}", f"h{i}", visual="demonstration or workout", captions="headline_only", silence=0.0) for i in range(3)])
        plan = E.match(hands, footage="handheld_pov", seconds=80, has_speech=True, now_ts=NOW)["matches"][0]["plan"]
        self.assertEqual(asks_to_cut_pauses(plan), [])
        # A person who talks to the camera speaks, also when the edit shows only a headline
        head = build([clip(f"n{i}", f"n{i}", captions="headline_only", silence=0.0) for i in range(3)])
        self.assertTrue(asks_to_cut_pauses(E.match(head, footage="talking_head_selfie", now_ts=NOW)["matches"][0]["plan"]))
        # Hands at work with the voice in captions: somebody speaks over it
        voice = build([clip(f"v{i}", f"v{i}", visual="demonstration or workout", silence=0.0) for i in range(3)])
        self.assertTrue(asks_to_cut_pauses(E.match(voice, footage="handheld_pov", now_ts=NOW)["matches"][0]["plan"]))

    def test_no_exact_footage_gives_a_marked_close_match(self):
        got = E.match(self.doc, footage="handheld_pov", seconds=60, now_ts=NOW)
        self.assertEqual([(m["footage"], m["fit"]) for m in got["matches"]], [("desk_vlog", "close")])
        # Side by side is related to the screen recording only, never to a talking head
        got = E.match(self.doc, footage="side_by_side", now_ts=NOW)
        self.assertEqual({(m["footage"], m["fit"]) for m in got["matches"]}, {("screen_demo", "close")})
        empty = E.match(build([]), footage="interview", now_ts=NOW)
        self.assertEqual(empty["matches"], [])
        self.assertNotEqual(empty["status"], "ok")

    def test_footage_shorter_than_the_references(self):
        got = E.match(self.doc, footage="talking_head_selfie", seconds=12, now_ts=NOW)["matches"][0]
        self.assertLessEqual(got["plan"]["target_seconds"], 12)
        length = next(s for s in got["plan"]["steps"] if s["key"] == "length")["step"]
        self.assertNotIn("Cut down to about 30", length)
        # 12 seconds at 2.2 seconds a shot is 5 or 6 shots, so 4 or 5 cuts and not the 13 of a 30 second edit
        cadence = next(s for s in got["plan"]["steps"] if s["key"] == "cadence")["step"]
        self.assertRegex(cadence, r"\b[45] cuts\b")

    def test_the_advice_is_what_most_of_the_references_do(self):
        items = [clip("a", "a", captions="word_by_word", hook_edit="result_first", silence=0.0),
                 clip("b", "b", captions="phrase_blocks", hook_edit="face_plus_headline", silence=0.0),
                 clip("c", "c", captions="phrase_blocks", hook_edit="face_plus_headline", silence=0.0)]
        for order in (items, items[::-1]):
            doc = build(order)
            self.assertEqual(len(doc["styles"]), 1)
            rows = {m["key"]: m for m in doc["styles"][0]["mechanics"]}
            self.assertEqual((rows["captions"]["value"], rows["captions"]["support"], rows["captions"]["of"]), ("phrase blocks", 2, 3))
            self.assertIn("face", rows["hook"]["value"])

    def test_two_creators_prove_a_style_and_one_does_not(self):
        for makers, want in ((("ana", "ana", "ANA"), False), (("ana", "ben"), True), (("ana", "ben", "cy"), True)):
            s = build([clip(f"p{i}", m) for i, m in enumerate(makers)])["styles"]
            self.assertEqual([x["proven"] for x in s], [want], makers)

    def test_the_opening_is_described_as_measured(self):
        for cuts, words in ((4, "4 cuts"), (1, "one cut"), (0, "Hold the first shot")):
            items = [clip(f"o{i}", f"o{i}") for i in range(3)]
            for it in items:
                it["edit_signals"].update(cuts_in_first_3s=cuts, first_cut_seconds=4.0 if cuts == 0 else 0.7)
            hook = next(m for m in build(items)["styles"][0]["mechanics"] if m["key"] == "hook")
            self.assertIn(words, hook["step"])
            self.assertEqual(hook["basis"], "seen+measured")

    def test_inferred_says_who_chose_the_footage_type(self):
        doc, words = self.doc, "me talking to camera about budgeting"
        self.assertTrue(E.match(doc, about=words, now_ts=NOW)["inferred"])
        got = E.match(doc, footage="screen_demo", about=words, now_ts=NOW)
        self.assertEqual((got["inferred"], got["footage"]), (False, "screen_demo"))

    def test_sound_advice_repeats_the_measured_silence_and_loudness(self):
        def sound(silence, lufs):
            items = [clip(f"s{i}", f"s{i}", silence=silence) for i in range(3)]
            for it in items:
                it["edit_signals"]["loudness_lufs"] = lufs
            return next(m for m in build(items)["styles"][0]["mechanics"] if m["key"] == "audio")
        tight, loose = sound(0.02, -14.0), sound(0.25, None)
        self.assertIn("2%", tight["value"])
        self.assertIn("-14 LUFS", tight["step"])
        self.assertIn("25%", loose["value"])
        self.assertNotIn("LUFS", loose["step"])
        self.assertRegex(loose["step"], r"^(?!.*\d%)|\b25%")
        self.assertNotIn("almost no silence", loose["step"])

    def test_stats_say_why_videos_were_left_out(self):
        doc = build([clip("ok"), clip("old", age=15), clip("undated", age=None), clip("small", views=10), clip("small2", views=9),
                     clip("noframes", frames=0), clip("nocuts", shot=None), clip("nocaps", captions=None)])
        self.assertEqual(doc["stats"], {"input_items": 8, "too_old_or_undated": 2, "below_min_views": 2, "footage_not_seen": 1,
                                        "edit_not_read": 2, "references": 1, "styles": 1})

    def test_reposts_and_unseen_or_unmeasured_videos_teach_nothing(self):
        bad = [clip("repost", original=False), clip("noframes", frames=0), clip("nocuts", shot=None),
               clip("nocaps", captions=None), clip("small", views=49_999), clip("old", age=15), clip("undated", age=None)]
        doc = build(bad)
        self.assertEqual((doc["references"], doc["styles"]), ([], []))

    def test_a_style_left_with_one_creator_is_no_longer_proven(self):
        """ES4 on the day of the match: th2 and th3 are too old by then, only one creator is left as evidence."""
        got = E.match(self.doc, footage="talking_head_selfie", now_ts=NOW + 11 * DAY)["matches"]
        self.assertEqual([[r["id"] for r in m["references"]] for m in got], [["th1"]])
        self.assertFalse(got[0]["proven"])
        self.assertNotIn("3 creators", " ".join(got[0]["reasons"]))


class MatchEditCommand(unittest.TestCase):
    """The command reads the real clock, so the library here is built for the present moment."""

    def setUp(self):
        blocked = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("no network in tests"))
        blocked.start()
        self.addCleanup(blocked.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "styles.json")
        self.missing = os.path.join(tmp.name, "nothing.json")
        now = int(time.time())
        items = library()
        for it in items:
            it["published_at"] += now - NOW
        with open(self.path, "w", encoding="utf8") as f:
            json.dump(E.build(items, now_ts=now), f)

    def run_cli(self, *args, styles=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = edit_cli.match_cli([*args, "--styles", styles or self.path])
        return code, out.getvalue(), err.getvalue()

    def test_text_answer(self):
        code, out, _ = self.run_cli("--about", "me talking to camera about budgeting", "--seconds", "90")
        self.assertEqual(code, 0)
        self.assertIn("exact footage match", out)
        for who in ("@nia", "@omar", "@pia"):
            self.assertIn(who, out)
        self.assertNotIn("@devon", out)
        self.assertIn("https://www.tiktok.com/@nia/video/th1", out)

    def test_json_answer(self):
        code, out, _ = self.run_cli("--footage", "screen_demo", "--no-speech", "--seconds", "20", "--json")
        got = json.loads(out)
        self.assertEqual((code, got["status"], got["footage"], got["seconds"]), (0, "ok", "screen_demo", 20))
        self.assertTrue(all(m["plan"]["target_seconds"] <= 20 for m in got["matches"]))

    def test_problems_give_a_message_and_a_code_that_is_not_zero(self):
        for args, styles in ((["--about", "something nice"], None), (["--footage", "drone"], None),
                             (["--footage", "interview", "--seconds", "0"], None), (["--footage", "interview"], self.missing)):
            code, out, err = self.run_cli(*args, styles=styles)
            self.assertNotEqual(code, 0, args)
            self.assertTrue((out + err).strip(), args)
            self.assertNotIn("Traceback", out + err)

    def test_a_raw_file_gives_its_own_length(self):
        sig = {"duration_seconds": 14.0, "has_audio": True}
        with mock.patch.object(edit_probe, "measure_file", return_value=sig) as probe:
            code, out, _ = self.run_cli("raw.mov", "--footage", "talking_head_selfie", "--json")
        probe.assert_called_once_with("raw.mov")
        got = json.loads(out)
        self.assertEqual((code, got["seconds"]), (0, 14))
        self.assertLessEqual(got["matches"][0]["plan"]["target_seconds"], 14)

    def test_a_file_that_cannot_be_read(self):
        with mock.patch.object(edit_probe, "measure_file", side_effect=RuntimeError("no video stream")):
            code, _, err = self.run_cli("notes.txt", "--footage", "interview")
        self.assertNotEqual(code, 0)
        self.assertIn("no video stream", err)


class OnlyTheseClips(unittest.TestCase):
    """ES10 with `ids`: only(doc, platform, ids) is the document of exactly those clips."""

    def test_ES10_only_the_asked_ids_of_the_asked_platform(self):
        seen = Counter()

        @settings(PURE, max_examples=250)
        @given(items=CLIPS, data=st.data(), platform=st.sampled_from((None, "tiktok", "instagram", "youtube")))
        def check(items, data, platform):
            for i, it in enumerate(items):
                it["platform"] = data.draw(st.sampled_from(("tiktok", "tiktok", "instagram")), label=f"platform {i}")
            ids = {it["id"] for it in items if data.draw(st.sampled_from((True, True, True, False)), label="keep " + it["id"])}
            ids |= data.draw(st.sampled_from((set(), {"nobody"})), label="unknown")
            doc = build(items)
            before = copy.deepcopy(doc)
            got = E.only(doc, platform, ids=ids)
            self.assertEqual(doc, before, "the document that was given stays as it was")
            want = {r["id"] for r in doc["references"] if r["id"] in ids and platform in (None, r["platform"])}
            self.assertEqual(sorted(r["id"] for r in got["references"]), sorted(want))
            alone = build([it for it in items if it["id"] in ids and platform in (None, it["platform"])])
            self.assertEqual(got["styles"], alone["styles"])
            self.assertEqual(got["footage_types"], alone["footage_types"])
            self.assertEqual(got["stats"], {k: alone["stats"][k] for k in ("references", "styles")})
            left = [r for r in doc["references"] if r["id"] not in want]
            seen["some kept"] += bool(want)
            seen["some left out by id"] += any(r["id"] not in ids for r in left)
            seen["asked but on another platform"] += any(r["id"] in ids for r in left)
            seen["a style is left"] += bool(got["styles"])
            seen["the styles changed"] += got["styles"] != doc["styles"]

        check()
        for case, least in (("some kept", 30), ("some left out by id", 20), ("asked but on another platform", 10),
                            ("a style is left", 30), ("the styles changed", 20)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_ES10_no_id_at_all_leaves_nothing(self):
        doc = build([clip("a", "ana"), clip("b", "ben")])
        for nothing in ([], set()):
            got = E.only(doc, None, ids=nothing)
            self.assertEqual((got["references"], got["styles"]), ([], []))
        self.assertEqual(E.only(doc, None), doc)
        one = E.only(doc, "tiktok", ids=["a"])
        self.assertEqual([(s["creator_count"], s["proven"]) for s in one["styles"]], [(1, False)])


if __name__ == "__main__":
    unittest.main()
