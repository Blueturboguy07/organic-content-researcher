"""The sound rules of the reel diary (docs/INVARIANTS.md, "Reel diary"): DIA-6, DK9 (measuring again) and DK10 (the
command of it), and DK1 with --kept-only. Examples of real reels, then one generated property a rule, with a fixed seed.
Expected values come from the text of the rules."""
from __future__ import annotations

try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import copy
import json
import os
import select
import sys
import time
import tempfile
import unittest
from collections import Counter

from hypothesis import given, strategies as st

from tests import test_diary as X  # noqa: E402
from tests import test_talk_types as TT  # noqa: E402
from researcher import diary as R  # noqa: E402

E = 0.005
GROW = ("whoosh", "riser")
BANDED = ("whoosh", "riser", "pop", "click", "ding", "typing", "cash", "sparkle", "camera", "scratch", "glitch")
prop = TT.prop


def cs(x):
    """A time in whole hundredths of a second, to compare limits without fractions."""
    return int(round(x * 100))


def build(m, sounds, beats=None, visuals=()):
    words = m["words"]
    beats = beats or [X.beat(0, len(words) - 1)]
    return X.build(m, {"beats": beats, "visuals": list(visuals), "sounds": list(sounds)})


def reel(onsets=(), length=30.0, cuts=(), words=None):
    """Words w0, w1, ... of one second each from 0 to the end of the reel, without a pause."""
    words = words if words is not None else [X.word(i, min(i + 1, length), f"w{i}") for i in range(int(length + 0.999))]
    return X.measured(length, words, onsets, cuts)


def heard(d, name="s"):
    return X.sounds_of(d)[name][1]


def one(onsets, at, kind="pop", length=30.0):
    """(hit_s, start_s, db_vs_voice, sure) of the one effect of a reel."""
    s = heard(build(reel(onsets, length), [X.sound(at, "s", kind)]))
    return s["hit_s"], s.get("start_s"), s["db_vs_voice"], s["sure"]


def checked(onsets, length=30.0):
    return R.check_measure({**reel(onsets, length), "tools": []})


def all_sounds(d):
    return [(k, s) for k, b in enumerate(d["beats"]) for s in b["sounds"]]


def sums(d):
    heard_ = [s for _, s in all_sounds(d)]
    quiet = sum(not b["visual"] and not b["sounds"] for b in d["beats"])
    return (round(60 * len(heard_) / d["length_s"], 2), round(quiet / len(d["beats"]), 2), dict(Counter(s["class"] for s in heard_)))


class Hit(unittest.TestCase):
    """DIA-6: which onset a sound gets, and the moment it hits."""

    def test_DIA6_a_whoosh_that_swells_before_a_cut_hits_at_its_loudest_point(self):
        m = X.measured(10.0, X.speech((0.2, 0.5, "one two three four five six"), (4.6, 0.5, "now look at this thing")),
                       onsets=[(3.9, -10.0, "high", 4.5)], cuts=[4.5])
        for kind in GROW:
            with self.subTest(kind):
                d = build(m, [X.sound(3.95, "s", kind, "cut")], [X.beat(0, 5), X.beat(6, 10)])
                b, s = X.sounds_of(d)["s"]
                self.assertEqual(b["words"], "now look at this thing")
                self.assertEqual((s["start_s"], s["hit_s"], s["on"], s["offset_s"], s["db_vs_voice"], s["sure"]),
                                 (3.9, 4.5, "cut", 0.0, -10.0, True))
        d = build(m, [X.sound(3.95, "s", "impact", "cut")], [X.beat(0, 5), X.beat(6, 10)])
        self.assertEqual((heard(d)["hit_s"], heard(d).get("start_s"), heard(d)["sure"]), (3.9, None, True),
                         "a sound that does not grow hits at its start")

    def test_DIA6_without_a_loudest_point_the_start_is_it(self):
        self.assertEqual(one([(3.0, -6.0, "high")], 3.0, "whoosh"), (3.0, 3.0, -6.0, True))

    def test_DIA6_the_distance_of_a_swell_is_to_its_whole_rise_and_0_3_s_is_the_limit(self):
        onset = [(5.0, -6.0, "high", 6.0)]
        for at, sure in ((5.5, True), (4.7, True), (4.69, False), (6.3, True), (6.31, False)):
            with self.subTest(at=at):
                self.assertEqual(one(onset, at, "whoosh"), (6.0, 5.0, -6.0, True) if sure else (at, None, None, False))

    def test_DIA6_0_3_s_is_the_limit_for_the_other_classes(self):
        for at, start, sure in ((1.0, 1.3, True), (1.0, 1.31, False), (2.3, 2.0, True), (2.31, 2.0, False)):
            with self.subTest(at=at, start=start):
                want = (start, None, -6.0, True) if sure else (at, None, None, False)
                self.assertEqual(one([(start, -6.0, "high", start + 0.4)], at), want)

    def test_DIA6_a_pop_does_not_take_an_onset_that_has_only_low_bands(self):
        low = [(3.0, -4.0, "low")]
        for kind in BANDED:
            with self.subTest(kind):
                self.assertEqual(one(low, 3.0, kind), (3.0, None, None, False))
        self.assertEqual(one(low + [(3.2, -12.0, "mid")], 3.0), (3.2, None, -12.0, True))
        for band in ("high", "low+high", ""):  # "": the bands are not known
            with self.subTest(band=band):
                self.assertEqual(one([(3.0, -4.0, band)], 3.0), (3.0, None, -4.0, True))
        for kind in ("impact", "boom"):
            with self.subTest(kind):
                self.assertEqual(one(low, 3.0, kind), (3.0, None, -4.0, True))

    DENSE = [(float(t), -20.0, "high") for t in range(1, 11)]  # ten onsets, one a second, in 30 s

    def test_DIA6_in_a_dense_reel_a_near_onset_proves_nothing_and_a_loud_one_does(self):
        # y = 0.3: ten intervals of 0.6 s are 6 s, over 0.1 of 30 s
        self.assertEqual(one(self.DENSE, 3.3), (3.3, None, None, False))
        loud = [(t, -5.0 if t == 3.0 else db, b) for t, db, b in self.DENSE]
        self.assertEqual(one(loud, 3.3), (3.0, None, -5.0, True))
        # five that are as loud count too: 5 * 0.6 = 3.0 s is just 0.1 of 30 s, six are 3.6 s
        for n, sure in ((5, True), (6, False)):
            with self.subTest(as_loud=n):
                mixed = [(t, -5.0 if t <= n else -20.0, b) for t, _, b in self.DENSE]
                self.assertEqual(one(mixed, 3.29)[3], sure)

    def test_DIA6_a_tenth_of_the_length_is_the_limit(self):
        for name, onsets, at, length, sure in (
                ("2 y = 0.5 of 5 s", [(2.0, -6.0, "high")], 2.25, 5.0, True),
                ("2 y = 0.52 of 5 s", [(2.0, -6.0, "high")], 2.26, 5.0, False),
                ("cut at 0: 0.35 of 3.5 s", [(0.1, -6.0, "high")], 0.35, 3.5, True),
                ("cut at 0: 0.37 of 3.5 s", [(0.1, -6.0, "high")], 0.37, 3.5, False),
                ("cut at the end: 0.35 of 3.5 s", [(3.4, -6.0, "high")], 3.15, 3.5, True),
                ("y is never under 0.05: 0.1 of 1 s", [(0.5, -6.0, "high")], 0.5, 1.0, True),
                ("y is never under 0.05: 0.1 of 0.98 s", [(0.5, -6.0, "high")], 0.5, 0.98, False)):
            with self.subTest(name):
                self.assertEqual(one(onsets, at, length=length)[3], sure)

    def test_DIA6_the_long_rise_of_a_swell_counts_in_the_tenth(self):
        for top, sure in ((7.9, True), (7.92, False)):  # [4.95, top + 0.05] is at most 3 s of 30 s
            with self.subTest(top=top):
                self.assertEqual(one([(5.0, -6.0, "high", top)], 6.0, "riser")[3], sure)

    def test_DIA6_of_two_at_the_same_distance_the_one_that_starts_nearer_is_taken(self):
        self.assertEqual(one([(2.0, -6.0, "high", 3.0), (2.6, -6.0, "high", 2.9)], 2.7, "whoosh"), (2.9, 2.6, -6.0, True))

    def test_DIA6_two_whooshes_get_one_onset_each(self):
        m = reel([(3.0, -6.0, "high", 3.4), (9.0, -8.0, "high", 9.5)])
        d = build(m, [X.sound(9.1, "b", "whoosh"), X.sound(3.1, "a", "whoosh")])
        self.assertEqual([(heard(d, n)["start_s"], heard(d, n)["hit_s"]) for n in "ab"], [(3.0, 3.4), (9.0, 9.5)])

    def test_DIA6_two_whooshes_do_not_hit_at_the_same_loudest_point(self):
        d = build(reel([(3.0, -6.0, "high", 3.4), (3.2, -6.0, "high", 3.4)]),
                  [X.sound(3.0, "a", "whoosh"), X.sound(3.2, "b", "riser")])
        sure = [s for _, s in all_sounds(d) if s["sure"]]
        self.assertEqual([s["hit_s"] for s in sure], [3.4])
        self.assertLessEqual(len(all_sounds(d)), 2)

    def test_DIA6_the_same_effect_told_twice_is_left_out(self):
        onset = [(3.0, -6.0, "high")]
        d = build(reel(onset), [X.sound(3.0, "a"), X.sound(3.1, "b")])
        (_, s), = all_sounds(d)
        self.assertEqual((s["hit_s"], s["sure"]), (3.0, True))
        d = build(reel(onset), [X.sound(3.0, "a"), X.sound(3.1, "b", "click")])
        self.assertEqual(sorted((s["class"], s["sure"]) for _, s in all_sounds(d)), [("click", False), ("pop", True)]
                         if heard(d, "a")["sure"] else [("click", True), ("pop", False)])
        d = build(reel(onset), [X.sound(3.0, "a"), X.sound(8.0, "b")])
        self.assertEqual((len(all_sounds(d)), heard(d, "b")["hit_s"], heard(d, "b")["sure"]), (2, 8.0, False),
                         "a second pop that has no onset at all is not the first one told twice")

    def test_DIA6_on_falls_back_only_to_something_at_most_0_3_s_away(self):
        words = [X.word(1.0, 2.0, "a"), X.word(2.0, 3.0, "b"), X.word(3.0, 4.0, "c")]
        for at, want in ((2.3, ("word", 0.3)), (2.31, (None, None))):
            with self.subTest(at=at):
                d = build(X.measured(4.2, words), [X.sound(at, "s", on="visual")],
                          [X.beat(0, 0), X.beat(1, 1), X.beat(2, 2)])
                self.assertEqual((heard(d)["on"], heard(d)["offset_s"]), want)

    def test_DIA6_a_sound_without_a_time_in_the_reel_is_left_out(self):
        m = reel([(0.0, -6.0, "high"), (29.9, -6.0, "high")])
        for at in (-0.01, -0.2, -5.0, 30.0, 30.1, 99.0, None, "soon"):
            with self.subTest(at=at):
                d = build(m, [X.sound(at, "gone"), X.sound(12.0, "stays")])
                self.assertEqual([x["name"] for _, x in all_sounds(d)], ["stays"])
        with self.subTest("no time at all"):
            gone = X.sound(1.0, "gone")
            del gone["at"]
            d = build(m, [gone, X.sound(12.0, "stays")])
            self.assertEqual([x["name"] for _, x in all_sounds(d)], ["stays"])
        for at in (0.0, 29.99):
            with self.subTest(in_the_reel=at):
                self.assertEqual([x["name"] for _, x in all_sounds(build(m, [X.sound(at, "s")]))], ["s"])

    def test_DIA6_the_loudest_point_of_a_loud_onset_near_the_start(self):
        for start, top, level in ((0.1, 0.4, 6.0), (0.2, 0.55, 12.0), (0.0, 0.3, 0.5), (1.0, 1.7, 6.0)):
            with self.subTest(start=start, top=top, level=level):
                onset = [(start, level, "high", top)]
                self.assertEqual(checked(onset)["onsets"], [[start, level, "high", top]])
                self.assertEqual(one(onset, start, "whoosh"), (top, start, level, True))

    def test_DIA6_a_loudest_point_before_the_start_is_the_start(self):
        for top in (1.5, 0.0, 1.99, -3.0):
            with self.subTest(top=top):
                onset = [(2.0, -6.0, "high", top)]
                self.assertEqual(checked(onset)["onsets"], [[2.0, -6.0, "high", 2.0]])
                self.assertEqual(one(onset, 2.1, "riser"), (2.0, 2.0, -6.0, True))

    def test_DIA6_a_loudest_point_after_the_end_is_just_before_it(self):
        for top in (30.0, 30.5, 99.0):
            with self.subTest(top=top):
                onset = [(29.0, -6.0, "high", top)]
                self.assertEqual(checked(onset)["onsets"], [[29.0, -6.0, "high", 29.99]])
                self.assertEqual(one(onset, 29.2, "whoosh"), (29.99, 29.0, -6.0, True))

    def test_DIA6_a_visual_exactly_1_s_away_still_counts(self):
        words = [X.word(0.8 * i, 0.8 * (i + 1), f"w{i}") for i in range(7)]  # 5.6 s: one beat
        for seen in (1.1, 1.13, 1.27, 2.07, 2.3, 2.57, 3.33, 4.01, 4.47):
            for away in (1.0, -1.0, 1.01, -1.01):
                at = round(seen + away, 2)
                if not 0 <= at < 5.6:
                    continue
                with self.subTest(visual=seen, hit=at):
                    d = build(X.measured(6.0, words), [X.sound(at, "s", on="visual")], visuals=[X.visual(seen, "a", None)])
                    self.assertEqual((len(d["beats"]), d["beats"][0]["visual"]["from_s"]), (1, seen))
                    if abs(away) == 1.0:
                        self.assertEqual((heard(d)["on"], heard(d)["offset_s"]), ("visual", away))
                    else:
                        self.assertNotEqual(heard(d)["on"], "visual")


def diary(sounds, onsets=(), spans=((0.0, 4.0), (4.0, 8.0)), length=12.0, visuals=(), cuts=()):
    """A diary with one word every half second inside `spans`, one beat of the model a span."""
    words, beats = [], []
    for a, b in spans:
        n = int(round((b - a) / 0.5))
        beats.append(X.beat(len(words), len(words) + n - 1))
        words += [X.word(a + 0.5 * i, a + 0.5 * (i + 1), f"w{len(words) + i}") for i in range(n)]
    return build(X.measured(length, words, onsets, cuts), sounds, beats, visuals)


class Again(unittest.TestCase):
    """DK9: resound(d, m)."""

    def resound(self, d, onsets, length=12.0):
        before = copy.deepcopy(d)
        new = R.resound(d, checked(onsets, length))
        self.assertEqual(d, before, "d stays as it was")
        self.assertEqual(sorted((s["class"], s["name"], str(s["feeling"])) for _, s in all_sounds(new)),
                         sorted((s["class"], s["name"], str(s["feeling"])) for _, s in all_sounds(d)))
        s = new["summary"]
        self.assertEqual((s["effects_per_min"], s["quiet_share"], s["sound_classes"]), sums(new))
        return new

    def state(self, d, name="s"):
        k, s = next((k, s) for k, s in all_sounds(d) if s["name"] == name)
        return k, s["hit_s"], s["on"], s["offset_s"], s["db_vs_voice"], s["sure"], s.get("start_s")

    def test_DK9_a_hit_that_stays_in_its_beat_keeps_what_it_lies_on(self):
        d = diary([X.sound(3.7, "s", on="visual")], visuals=[X.visual(3.5, "a", 7), X.visual(4.0, "b", 8)])
        self.assertEqual(self.state(d), (0, 3.7, "visual", 0.2, None, False, None))
        self.assertEqual(self.state(self.resound(d, [(3.9, -6.0, "high")])), (0, 3.9, "visual", 0.4, -6.0, True, None))

    def test_DK9_a_hit_that_moves_to_another_beat(self):
        visuals = [X.visual(3.5, "a", 7), X.visual(4.0, "b", 8)]
        for on, visuals_, want in (("visual", visuals, ("visual", 0.1)), ("visual", visuals[:1], (None, None)),
                                   ("word", visuals, (None, None))):
            with self.subTest(on=on, visuals=len(visuals_)):
                d = diary([X.sound(3.8, "s", on=on)], visuals=visuals_)
                self.assertEqual(self.state(d)[0], 0)
                new = self.resound(d, [(4.1, -6.0, "high")])
                self.assertEqual(self.state(new), (1, 4.1, *want, -6.0, True, None))
                self.assertEqual([(b["from_s"], b["to_s"], b["words"], b["visual"]) for b in new["beats"]],
                                 [(b["from_s"], b["to_s"], b["words"], b["visual"]) for b in d["beats"]])

    def test_DK9_a_hit_in_a_silence_makes_the_beat_before_it_longer(self):
        d = diary([X.sound(2.9, "s", on="word")], spans=((0.0, 3.0), (8.0, 11.0)))
        k, hit, on, offset = self.state(d)[:4]
        self.assertEqual((k, d["beats"][0]["to_s"]), (0, 3.0))
        new = self.resound(d, [(3.0, -6.0, "high", 3.2)])
        self.assertEqual(new["beats"][0]["to_s"], 3.01 if self.state(new)[1] == 3.0 else 3.21)
        d = diary([X.sound(2.9, "s", "whoosh")], spans=((0.0, 3.0), (8.0, 11.0)))
        new = self.resound(d, [(3.0, -6.0, "high", 3.2)])
        _, hit_, on_, offset_, db, sure, start = self.state(new)
        self.assertEqual((hit_, db, sure, start, new["beats"][0]["to_s"]), (3.2, -6.0, True, 3.0, 3.21))
        self.assertEqual((on_, offset_), (self.state(d)[2], round(self.state(d)[3] + 0.3, 2)), "the same on and the same t")

    def test_DK9_a_beat_grows_to_6_s_and_not_further(self):
        for start, grows in ((5.99, True), (6.0, False)):
            with self.subTest(start=start):
                d = diary([X.sound(5.2, "s", on="word")], spans=((0.0, 5.5), (8.0, 11.0)))
                beat, sound = d["beats"][0], d["beats"][0]["sounds"][0]
                hit = 5.79 if grows else 5.8  # an older hit, near the end of a beat that ends at 5.81
                sound["offset_s"] = round(sound["offset_s"] + hit - sound["hit_s"], 2)
                sound["hit_s"], beat["to_s"] = hit, 5.81
                self.assertEqual(R.problems(d), [])
                old = self.state(d)
                new = self.resound(d, [(start, -6.0, "high")])
                if grows:
                    self.assertEqual((new["beats"][0]["to_s"], *self.state(new)[:2], self.state(new)[5]), (6.0, 0, 5.99, True))
                else:
                    self.assertEqual(self.state(new), (*old[:4], None, False, None))
                    self.assertEqual(new["beats"][0]["to_s"], 5.81)

    def test_DK9_a_hit_in_the_windows_of_two_beats_goes_to_the_earlier_one(self):
        d = diary([X.sound(1.0, "s", "whoosh")], spans=((0.0, 4.0), (4.0, 8.0), (8.0, 11.0)), length=100.0)
        self.assertEqual(self.state(d)[0], 0)
        new = self.resound(d, [(0.9, -6.0, "high", 7.9)], length=100.0)  # 7.9 is in [3.85, 8.0) and in [7.85, 11.0)
        self.assertEqual((self.state(new)[0], self.state(new)[1], self.state(new)[5]), (1, 7.9, True))

    def test_DK9_a_hit_0_15_s_before_a_beat_belongs_to_it(self):
        for f in (4.0, 4.13, 4.35, 4.47, 5.01, 6.13, 7.77):
            words = [X.word(round(f - 2.3, 2), round(f - 0.3, 2), "a"), X.word(f, round(f + 2, 2), "b")]
            m = X.measured(12.0, words)
            early = round(f - 0.15, 2)
            with self.subTest(f=f, case="it comes from the beat before"):
                d = build(m, [X.sound(round(f - 0.35, 2), "s")], [X.beat(0, 0), X.beat(1, 1)])
                self.assertEqual((self.state(d)[0], d["beats"][1]["from_s"]), (0, f))
                new = self.resound(d, [(early, -6.0, "high")])
                self.assertEqual((self.state(new)[0], self.state(new)[1], self.state(new)[5]), (1, early, True))
                self.assertEqual(new["beats"][0]["to_s"], d["beats"][0]["to_s"])
            with self.subTest(f=f, case="it is in that beat already"):
                d = build(m, [X.sound(f, "s")], [X.beat(0, 0), X.beat(1, 1)])
                self.assertEqual(self.state(d)[0], 1)
                new = self.resound(d, [(early, -6.0, "high")])
                self.assertEqual((self.state(new)[0], self.state(new)[1]), (1, early))

    def test_DK9_a_visual_1_s_from_a_sound_that_moved(self):
        for f in (4.0, 4.13, 4.27, 4.47, 5.01, 5.33):
            for away, want in ((1.0, ("visual", -1.0)), (1.2, (None, None))):
                with self.subTest(f=f, away=away):
                    words = [X.word(round(f - 4, 2), f, "a"), X.word(f, round(f + 4, 2), "b")]
                    hit = round(f + 0.1, 2)
                    seen = [X.visual(round(f - 0.6, 2), "old", None), X.visual(round(hit + away, 2), "new", None)]
                    d = build(X.measured(12.0, words), [X.sound(round(f - 0.2, 2), "s", on="visual")],
                              [X.beat(0, 0), X.beat(1, 1)], seen)
                    self.assertEqual((self.state(d)[0], self.state(d)[2]), (0, "visual"))
                    self.assertEqual(d["beats"][1]["visual"]["from_s"], round(hit + away, 2))
                    new = self.resound(d, [(hit, -6.0, "high")])
                    self.assertEqual(self.state(new)[:4], (1, hit, *want))

    def test_DK9_a_diary_that_broke_a_rule_already_is_measured_all_the_same(self):
        long_beat = diary([X.sound(2.0, "s")], length=20.0)
        long_beat["beats"][1]["to_s"] = round(long_beat["beats"][1]["from_s"] + 7.0, 2)
        heavy = diary([X.sound(2.0, "s")], length=20.0)
        heavy["beats"][1]["role"] = "boss"
        for d, rule in ((long_beat, "DIA-3"), (heavy, "DIA-8")):
            with self.subTest(rule):
                self.assertEqual(R.problems(d), [rule])
                new = self.resound(d, [(2.1, -6.0, "high")], length=20.0)
                self.assertEqual((self.state(new)[1], self.state(new)[5], R.problems(new)), (2.1, True, [rule]))

    def test_DK9_without_an_onset_the_time_stays_and_the_level_goes(self):
        d = diary([X.sound(2.0, "s", "whoosh")], [(1.8, -6.0, "high", 2.2)])
        self.assertEqual(self.state(d)[1:], (2.2, *self.state(d)[2:4], -6.0, True, 1.8))
        for onsets in ([], [(9.0, -6.0, "high")], [(2.2, -6.0, "low")]):
            with self.subTest(onsets=onsets):
                self.assertEqual(self.state(self.resound(d, onsets)), (*self.state(d)[:4], None, False, None))

    def test_DK9_an_old_diary_without_sure_and_start_s(self):
        d = diary([X.sound(2.0, "s", "whoosh")])
        s = d["beats"][0]["sounds"][0]
        s.pop("sure")
        s.pop("start_s", None)
        self.assertEqual(R.problems(d), [])
        new = self.resound(d, [(1.9, -6.0, "high", 2.2)])
        self.assertEqual((self.state(new)[1], self.state(new)[5], self.state(new)[6]), (2.2, True, 1.9))

    def test_DK9_nothing_is_left_out_as_told_twice(self):
        d = diary([X.sound(2.0, "a"), X.sound(2.1, "b")])
        self.assertEqual(len(all_sounds(d)), 2)
        new = self.resound(d, [(2.0, -6.0, "high")])
        self.assertEqual(sorted(s["sure"] for _, s in all_sounds(new)), [False, True])


# ---------------------------------------------------------------- the properties

@st.composite
def noisy_reels(draw):
    """(m, sounds, beats, visuals): speech with short and long pauses, clusters of onsets, effects at or near them."""
    words, spans, t = [], [], draw(st.sampled_from((0.0, 0.4)))
    for _ in range(draw(st.integers(1, 5))):
        first = len(words)
        for _ in range(draw(st.integers(1, 8))):
            each = draw(st.integers(20, 60)) / 100
            words.append(X.word(t, t + each, f"w{len(words)}"))
            t = round(t + each, 2)
        spans.append((first, len(words) - 1))
        t = round(t + draw(st.sampled_from((0, 0, 0.4, 1.5, 4.0))), 2)
    length = round(t + draw(st.sampled_from((0.5, 3.0, 20.0))), 2)
    top = cs(length) - 30
    times = [draw(st.integers(0, top)) for _ in range(draw(st.integers(1, 6)))]
    onsets = {}
    for _ in range(draw(st.integers(0, 12))):
        s = max(0, min(top, draw(st.sampled_from(times)) + draw(st.sampled_from((0, 10, -10, 20, 45, 120, -200)))))
        rise = draw(st.sampled_from((0, 20, 20, 60, 250)))
        onsets[s] = (s / 100, float(draw(st.sampled_from((-5, -12, -20)))), draw(st.sampled_from(("high", "mid", "low", ""))),
                     min(s + rise, top) / 100)
    sounds = []
    for k in range(draw(st.integers(1, 6))):
        at = draw(st.sampled_from(times + sorted(onsets))) + draw(st.sampled_from((0, 5, -15, 29, -29, 35, -80)))
        sounds.append(X.sound(max(0, min(top, at)) / 100, f"fx{chr(97 + k)}",
                              draw(st.sampled_from(("whoosh", "whoosh", "riser", "pop", "pop", "impact"))),
                              draw(st.sampled_from(R.ANCHORS)), draw(st.one_of(st.none(), st.integers(0, len(words) - 1)))))
    if draw(st.integers(0, 3)) == 0:  # the model tells one effect twice
        x = draw(st.sampled_from(sounds))
        sounds.append(dict(x, name="fxz", at=round(min(top / 100, x["at"] + draw(st.sampled_from((0, 0.05, 0.1)))), 2)))
    starts = [cs(words[a]["from_s"]) for a, _ in spans]  # often a picture where a beat starts
    visuals = [X.visual(min(top, draw(st.one_of(st.sampled_from(starts), st.integers(0, top)))) / 100, f"item{chr(97 + k)} here",
                        None) for k in range(draw(st.integers(0, 3)))]
    m = X.measured(length, words, [onsets[s] for s in sorted(onsets)], sorted({draw(st.integers(1, top)) / 100 for _ in range(draw(st.integers(0, 3)))}))
    return m, sounds, [X.beat(*w, stress=[w[1]] if draw(st.booleans()) else []) for w in spans], visuals


def distance(o, kind, at):
    """x of DIA-6 in hundredths."""
    s, p, m = cs(o[0]), cs(o[3]), cs(at)
    return max(s - m, m - p, 0) if kind in GROW else abs(s - m)


def can(o, onsets, kind, at, length):
    """DIA-6 (1) to (3): True, False, or None when a limit is met exactly (the rules hold up to 0.005)."""
    if kind in BANDED and o[2] and "mid" not in o[2] and "high" not in o[2]:
        return False
    x = distance(o, kind, at)
    if x > 30:
        return False
    y, end, union = max(x, 5), 0, 0
    for a, b in sorted((cs(f[0]) - y, (cs(f[3]) if kind in GROW else cs(f[0])) + y) for f in onsets
                       if f[1] >= o[1] and not (kind in BANDED and f[2] and "mid" not in f[2] and "high" not in f[2])):
        a, b = max(a, end, 0), min(b, cs(length))
        if b > a:
            union, end = union + b - a, b
    if x == 30 or 10 * union == cs(length):
        return None
    return 10 * union < cs(length)


def used_onset(s, onsets):
    """The numbers of the onsets that a sure sound can have come from."""
    grows = s["class"] in GROW
    return [i for i, o in enumerate(onsets) if abs(o[1] - s["db_vs_voice"]) <= E
            and abs(s["hit_s"] - o[3 if grows else 0]) <= E and (not grows or abs(s["start_s"] - o[0]) <= E)]


def cut_beat(beats, c):
    """DIA-9: the number of the beat that a cut belongs to, or None."""
    inside = [i for i, b in enumerate(beats) if b["from_s"] - 0.1 - E / 2 <= c < b["to_s"] - E / 2]
    if inside:
        return inside[-1]
    away = [b["from_s"] - c if c < b["from_s"] else c - b["to_s"] for b in beats]
    return away.index(min(away)) if min(away) <= 0.5 + E else None


def may_lie_on(m, d, k, first, hit, said):
    """DIA-6: the (on, offset_s) that the rule allows for a sound of beat k, whose first word is number `first`.
    A distance that meets its limit within 0.005 is taken both ways."""
    b, words = d["beats"][k], m["words"]
    mine = words[first:first + len(b["words"].split())]
    pauses = []
    for i, w in enumerate(words):
        start = words[i + 1]["from_s"] if i + 1 < len(words) else None
        silent = (m["length_s"] if start is None else start) - w["to_s"]
        if w["to_s"] <= hit + 0.15 + 1e-9 and silent >= 0.3 - 1e-9 and (start is None or hit <= start + 1e-9):
            pauses.append(w["to_s"])
    there = {"visual": [b["visual"]["from_s"]] if b["visual"] else [],
             "cut": [c for c in m["cuts"] if cut_beat(d["beats"], c) == k],
             "word": [w["from_s"] for w in mine if w["word"] in b["stress"]] or [w["from_s"] for w in mine],
             "pause": [max(pauses)] if pauses else []}
    reach = {"visual": 1.0, "cut": 0.5, "word": 1e9, "pause": 1e9}
    allowed = set()
    for slack in (-0.006, 0.006):
        ok = {kind: [t for t in ts if abs(hit - t) <= reach[kind] + slack] for kind, ts in there.items()}
        ok = {kind: ts for kind, ts in ok.items() if ts}
        if said in ok:
            kinds = [said]
        else:
            away = {kind: min(abs(hit - t) for t in ts) for kind, ts in ok.items()}
            away = {kind: a for kind, a in away.items() if a <= 0.3 + slack}
            kinds = [kind for kind, a in away.items() if a <= min(away.values()) + 0.006] or [None]
        for kind in kinds:
            if kind is None:
                allowed.add((None, None))
            else:
                best = min(abs(hit - t) for t in ok[kind])
                allowed |= {(kind, round(hit - t, 2)) for t in ok[kind] if abs(hit - t) <= best + 0.006}
    return allowed


class Properties(unittest.TestCase):
    def reached(self, count, wanted):
        short = {k: (count[k], n) for k, n in wanted.items() if count[k] < n}
        self.assertEqual(short, {}, ("the examples did not reach these cases often enough", dict(count)))

    def test_DIA6_property(self):
        count = Counter()

        @prop(300)
        @given(case=noisy_reels())
        def run(case):
            m, sounds, beats, visuals = case
            m = R.check_measure(m)
            d = build(m, sounds, beats, visuals)
            onsets, length = m["onsets"], m["length_s"]
            given_ = {s["name"]: s for s in sounds}
            out = {s["name"]: s for _, s in all_sounds(d)}
            self.assertEqual(len(out), len(all_sounds(d)), "each effect in exactly one beat")
            took = {}
            for name, s in out.items():
                self.assertEqual(s["class"], given_[name]["class"])
                if s["sure"] is True:
                    found = used_onset(s, onsets)
                    self.assertTrue(found, (s, onsets))
                    took[name] = found[0]
                    self.assertEqual("start_s" in s, s["class"] in GROW, s)
                else:
                    self.assertIs(s["sure"], False, s)
                    self.assertEqual((s["db_vs_voice"], s.get("start_s", "no")), (None, "no"), s)
                    self.assertAlmostEqual(s["hit_s"], given_[name]["at"], delta=E)
                if "start_s" in s:
                    self.assertTrue(0 <= s["start_s"] <= s["hit_s"] + E, s)
            self.assertEqual(len(took.values()), len(set(took.values())), ("no onset is used twice", out, onsets))
            tops = [s["hit_s"] for n, s in out.items() if n in took and s["class"] in GROW]
            self.assertEqual(len(tops), len(set(tops)), ("two swells hit at one loudest point", out))
            used = set(took.values())

            def verdict(name, i):
                return can(onsets[i], onsets, given_[name]["class"], given_[name]["at"], length)

            def free(name, i):
                return i not in used and not (given_[name]["class"] in GROW and any(abs(onsets[i][3] - p) <= E for p in tops))

            for name, x in given_.items():
                fits = [i for i in range(len(onsets)) if verdict(name, i) is True]
                if name not in out:
                    count["told twice"] += 1
                    maybe = [i for i in range(len(onsets)) if verdict(name, i) is not False]
                    self.assertTrue(any(out[n]["class"] == x["class"] and i in maybe for n, i in took.items()), (x, out, onsets))
                    self.assertEqual([i for i in fits if free(name, i)], [], (x, out, onsets))
                    continue
                if name in took:
                    i = took[name]
                    self.assertIsNot(verdict(name, i), False, (x, onsets[i], onsets, length))
                    mine = (distance(onsets[i], x["class"], x["at"]), abs(cs(onsets[i][0]) - cs(x["at"])))
                    nearer = [onsets[j] for j in fits if free(name, j)
                              and (distance(onsets[j], x["class"], x["at"]), abs(cs(onsets[j][0]) - cs(x["at"]))) < mine]
                    self.assertEqual(nearer, [], (x, onsets[i], "a nearer free onset was there"))
                    count["a swell hits after its start"] += x["class"] in GROW and onsets[i][3] > onsets[i][0]
                    count["sure"] += 1
                else:
                    self.assertEqual([onsets[j] for j in fits if free(name, j)], [], (x, out, onsets, length))
                    count["unsure"] += 1
                    count["near but by chance"] += any(distance(o, x["class"], x["at"]) < 30 and verdict(name, i) is False
                                                       and (not o[2] or o[2] != "low") for i, o in enumerate(onsets))
            first = 0
            for k, b in enumerate(d["beats"]):
                for s in b["sounds"]:
                    self.assertTrue(b["from_s"] - 0.15 - E <= s["hit_s"] < b["to_s"] + E, (s, b))
                    self.assertEqual(s["on"] is None, s["offset_s"] is None, s)
                    allowed = may_lie_on(m, d, k, first, s["hit_s"], given_[s["name"]]["on"])
                    self.assertTrue(any(s["on"] == on and (off is None or abs(off - s["offset_s"]) <= 0.011) for on, off in allowed),
                                    (given_[s["name"]]["on"], s, sorted(allowed, key=str), b, m["cuts"], m["words"]))
                    count["on " + str(s["on"])] += 1
                first += len(b["words"].split())

        run()
        self.reached(count, {"sure": 100, "unsure": 100, "near but by chance": 30, "told twice": 10,
                             "a swell hits after its start": 20, "on visual": 10, "on cut": 10, "on word": 40,
                             "on pause": 10, "on None": 20})

    def test_DK9_property(self):
        count = Counter()

        @prop(350)
        @given(case=noisy_reels(), other=noisy_reels(), shifts=st.lists(st.tuples(
            st.sampled_from((0, 10, -20, 28, -28)), st.sampled_from((0, 0, 30, 100))), min_size=6, max_size=6))
        def run(case, other, shifts):
            m, sounds, beats, visuals = case
            if len(beats) > 1:  # one on a picture at the end of the first beat, and a picture where the next one starts
                edge = cs(m["words"][beats[1]["w"][0]]["from_s"])
                if 30 < edge < cs(m["length_s"]) - 60:
                    sounds = [X.sound((edge - 20) / 100, "edge", "pop", "visual")] + sounds[:5]
                    visuals = [X.visual((edge - 30) / 100, "itemx here", None), X.visual((edge + 5) / 100, "itemy here", None)]
            # one just before a silence of 1 s or more, so that its onset can make the beat longer
            words = m["words"]
            for x in [] if any(y["name"] == "edge" for y in sounds) else beats:
                end = words[x["w"][1]]["to_s"]
                then = words[x["w"][1] + 1]["from_s"] if x["w"][1] + 1 < len(words) else m["length_s"]
                if cs(then) - cs(end) >= 100 and cs(end) > 30 and cs(end) + 30 < cs(m["length_s"]):
                    sounds = [X.sound((cs(end) - 20) / 100, "tail", "pop", "word")] + sounds[:5]
                    break
            d = build(R.check_measure(m), sounds, beats, visuals)
            length = d["length_s"]
            old = {s["name"]: (k, s) for k, s in all_sounds(d)}
            new_onsets = {}  # near the old hits, so that there is something to move to
            shifts = dict(zip(sorted(old), shifts))
            shifts.update({name: (28, 0) for name in ("edge", "tail") if name in old})
            for name, (_, s) in sorted(old.items()):
                by, rise = shifts.get(name, (0, 0))
                a = max(0, min(cs(length) - 1, cs(s["hit_s"]) + by))
                level = -3.0 if name in ("edge", "tail") else -6.0  # loud: not near by chance in a busy reel
                new_onsets[a] = (a / 100, level, "high", min(a + rise, cs(length) - 1) / 100)
            for o in other[0]["onsets"][:3]:
                if o[3] < length:
                    new_onsets.setdefault(cs(o[0]), o)
            m2 = R.check_measure(X.measured(length, onsets=[new_onsets[a] for a in sorted(new_onsets)]))
            onsets = m2["onsets"]
            before = copy.deepcopy(d)
            new = R.resound(d, m2)
            self.assertEqual(d, before, "d stays as it was")
            now = {s["name"]: (k, s) for k, s in all_sounds(new)}
            self.assertEqual({(n, s["class"], s["feeling"]) for n, (_, s) in old.items()},
                             {(n, s["class"], s["feeling"]) for n, (_, s) in now.items()})
            self.assertEqual(len(all_sounds(new)), len(all_sounds(d)))
            used = {used_onset(s, onsets)[0] for _, s in now.values() if s["sure"] and used_onset(s, onsets)}
            tops = [s["hit_s"] for _, s in now.values() if s["sure"] and s["class"] in GROW]
            self.assertEqual(len(tops), len(set(tops)))
            self.assertEqual(len(used), sum(s["sure"] for _, s in now.values()), ("each sure sound has its own onset", now))
            for name, (k, s) in now.items():
                k0, s0 = old[name]
                b, hit, at = new["beats"][k], s["hit_s"], s0["hit_s"]
                self.assertTrue(b["from_s"] - 0.15 - E <= hit < b["to_s"] + E, (s, b))
                if s["sure"]:
                    i = used_onset(s, onsets)[0]
                    self.assertIsNot(can(onsets[i], onsets, s["class"], at, length), False, (s0, onsets[i], onsets))
                    self.assertEqual("start_s" in s, s["class"] in GROW)
                    count["sure"] += 1
                else:
                    self.assertEqual((s["sure"], s["db_vs_voice"], s.get("start_s", "no")), (False, None, "no"), s)
                    self.assertEqual((k, hit, s["on"], s["offset_s"]), (k0, at, s0["on"], s0["offset_s"]), (s0, s))
                    fits = [o for i, o in enumerate(onsets) if i not in used and can(o, onsets, s["class"], at, length) is True
                            and not (s["class"] in GROW and o[3] in tops)]
                    if fits:  # only when the nearest one cannot be given a beat
                        near = min(fits, key=lambda o: (distance(o, s["class"], at), abs(cs(o[0]) - cs(at))))
                        h = near[3 if s["class"] in GROW else 0]
                        self.assertFalse(any(x["from_s"] - 0.15 <= h < x["to_s"] for x in d["beats"]), (s0, near, d["beats"]))
                        prior = [x for x in d["beats"] if x["from_s"] <= h]
                        self.assertTrue(not prior or h + 0.01 - prior[-1]["from_s"] > 6.0 - E, (s0, near, d["beats"]))
                        count["no beat for it"] += 1
                    count["unsure"] += 1
                    continue
                def window(j):
                    x = d["beats"][j]
                    return cs(x["from_s"]) - 15 <= cs(hit) < cs(x["to_s"])

                holding = [j for j in range(len(d["beats"])) if window(j)]
                if window(k0):
                    self.assertEqual((k, s["on"]), (k0, s0["on"]), (s0, s))
                elif holding:
                    self.assertEqual(k, holding[0], ("the earlier of the beats that have it", s0, s, d["beats"]))
                    count["in the windows of two"] += len(holding) > 1
                else:
                    before = [j for j, x in enumerate(d["beats"]) if cs(x["from_s"]) <= cs(hit)]
                    self.assertEqual(k, before[-1], ("the last beat before it", s0, s, d["beats"]))
                if k == k0:
                    self.assertEqual(s["on"], s0["on"], (s0, s))
                    if s["on"] is not None:
                        self.assertAlmostEqual(s["offset_s"], hit - (at - s0["offset_s"]), delta=0.011, msg=(s0, s))
                    else:
                        self.assertIsNone(s["offset_s"])
                    count["stays"] += abs(hit - at) > E
                else:
                    v = b["visual"]
                    if s0["on"] == "visual" and v and abs(hit - v["from_s"]) <= 1.0:
                        self.assertEqual(s["on"], "visual", (s0, s, v))
                        self.assertAlmostEqual(s["offset_s"], hit - v["from_s"], delta=0.011)
                        count["moved, on the visual"] += 1
                    else:
                        self.assertEqual((s["on"], s["offset_s"]), (None, None), (s0, s))
                        count["moved, on nothing"] += 1
            self.assertEqual(len(new["beats"]), len(d["beats"]))
            for k, (a, b) in enumerate(zip(d["beats"], new["beats"])):
                if abs(a["to_s"] - b["to_s"]) > E:
                    self.assertGreater(b["to_s"], a["to_s"])
                    self.assertLessEqual(b["to_s"] - b["from_s"], 6.0 + E)
                    self.assertTrue(any(abs(s["hit_s"] + 0.01 - b["to_s"]) <= E for s in b["sounds"]), (a, b))
                    count["a beat got longer"] += 1
                self.assertEqual({key: v for key, v in a.items() if key not in ("sounds", "to_s")},
                                 {key: v for key, v in b.items() if key not in ("sounds", "to_s")})
            summary = new["summary"]
            self.assertEqual((summary["effects_per_min"], summary["quiet_share"], summary["sound_classes"]), sums(new))
            self.assertEqual({key: v for key, v in d.items() if key not in ("beats", "summary")},
                             {key: v for key, v in new.items() if key not in ("beats", "summary")})
            self.assertEqual(summary["pattern"], d["summary"]["pattern"])

        run()
        self.reached(count, {"sure": 100, "unsure": 50, "stays": 40, "moved, on the visual": 3, "moved, on nothing": 10,
                             "a beat got longer": 5})

    def test_DK10_property(self):
        count = Counter()
        fates = ("ok", "ok", "close", "silent", "no link", "no measurement", "far", "done already")
        base = diary([X.sound(2.0, "s"), X.sound(9.0, "t", "ding")], spans=((0.0, 2.5), (4.0, 6.0)))
        self.assertIn("", [b["words"] for b in base["beats"]])  # a beat without words is not speech
        spoken = [[b["from_s"], b["to_s"]] for b in base["beats"] if b["words"]]
        silent = diary([])
        onsets = [[2.1, -7.0, "high", 2.1]]

        @prop(120)
        @given(case=st.lists(st.tuples(st.sampled_from(fates), st.sampled_from((0.5, -0.5)), st.sampled_from((0.51, -0.51, 4.0))),
                             max_size=6))
        def run(case):
            made = []
            for i, (fate, near_, far) in enumerate(case):
                d = copy.deepcopy(silent if fate == "silent" else base)
                d["reel"] = f"reel{i}"
                d["link"] = None if fate == "no link" else f"https://www.tiktok.com/@a/video/{i}"
                made.append((d, fate, 12.0 + (near_ if fate == "close" else far if fate == "far" else 0)))
            by_link = {d["link"]: (fate, length) for d, fate, length in made if d["link"]}
            asked, told_spoken = [], []

            def link(item):
                return item.get("url")

            def measure(url, **more):
                asked.append(url)
                fate, length = by_link[url]
                if fate == "no measurement":
                    raise R.Unreadable("the video is private")
                self.assertEqual(more["only"], "sounds")
                told_spoken.append(more["spoken"])
                return {"length_s": length, "onsets": copy.deepcopy(onsets), "tools": []}

            with tempfile.TemporaryDirectory() as td:
                src, dst = os.path.join(td, "in.jsonl"), os.path.join(td, "out.jsonl")
                with open(src, "w") as fh:
                    fh.write("".join(json.dumps(d) + "\n" for d, _, _ in made))
                old = [dict(d, topic="done before") for d, fate, _ in made if fate == "done already"]
                if old:
                    with open(dst, "w") as fh:
                        fh.write("".join(json.dumps(d) + "\n" for d in old))
                bad = {d["reel"] for d, fate, _ in made if fate in ("no link", "no measurement", "far")}
                code = R.resound_file(src, dst, measure=measure, link=link)
                self.assertEqual(told_spoken, [spoken] * sum(fate in ("ok", "close", "far") for _, fate, _ in made))
                out = []
                if os.path.exists(dst):
                    with open(dst) as fh:
                        out = [json.loads(line) for line in fh]
                self.assertEqual(code, 3 if bad else 0, (case, out))
                self.assertEqual(sorted(x["reel"] for x in out), sorted(d["reel"] for d, _, _ in made if d["reel"] not in bad))
                by_reel = {x["reel"]: x for x in out}
                for d, fate, _ in made:
                    if fate == "silent":
                        self.assertEqual(by_reel[d["reel"]], d)
                    elif fate == "done already":
                        self.assertEqual(by_reel[d["reel"]], dict(d, topic="done before"))
                    elif fate in ("ok", "close"):
                        s = heard(by_reel[d["reel"]])
                        self.assertEqual((s["hit_s"], s["db_vs_voice"], s["sure"], by_reel[d["reel"]]["length_s"]),
                                         (2.1, -7.0, True, 12.0))
                    count[fate] += 1
                self.assertEqual(sorted(asked), sorted(d["link"] for d, fate, _ in made
                                                       if fate in ("ok", "close", "no measurement", "far")))
                # a second run does only what is left, and a mended reel is added
                asked.clear()
                for key, (fate, _) in list(by_link.items()):
                    if fate in ("no measurement", "far"):
                        by_link[key] = ("ok", 12.0)
                again = R.resound_file(src, dst, measure=measure, link=link)
                self.assertEqual(again, 3 if any(fate == "no link" for _, fate, _ in made) else 0)
                self.assertEqual(sorted(asked), sorted(d["link"] for d, fate, _ in made if fate in ("no measurement", "far")))
                if os.path.exists(dst):
                    with open(dst) as fh:
                        after = [json.loads(line) for line in fh]
                    self.assertEqual(after[:len(out)], out, "what was done stays")
                    self.assertEqual(sorted(x["reel"] for x in after), sorted(d["reel"] for d, fate, _ in made if fate != "no link"))
                    count["mended"] += len(after) > len(out)

        run()
        self.reached(count, {**{f: 15 for f in set(fates)}, "mended": 20})


# ---------------------------------------------------------------- the command

FAKE = '''import json, os, sys
box = os.path.dirname(os.path.abspath(__file__))
asked = json.loads(sys.stdin.read())
with open(os.path.join(box, "measure.log"), "a") as fh:
    fh.write(json.dumps(asked) + "\\n")
with open(os.path.join(box, "answers.json")) as fh:
    answer = json.load(fh)[asked["url"]]
if answer is None:
    sys.exit(1)
print(json.dumps(answer))
'''


class Command(unittest.TestCase):
    """DK10, run as a program."""

    def reels(self, box, *fates):
        """A file of diaries (one for each fate) and a measuring program that answers for each address."""
        diaries, answers = [], {}
        for i, fate in enumerate(fates):
            d = copy.deepcopy(diary([] if fate == "silent" else [X.sound(2.0, "s")]))
            d["reel"], d["link"] = f"reel{i}", f"https://www.tiktok.com/@a/video/{i}"
            answers[d["link"]] = None if fate == "crash" else \
                {"length_s": 12.51 if fate == "far" else 12.0, "onsets": [[2.1, -7.0, "high", 2.1]], "tools": []}
            diaries.append(d)
        with open(os.path.join(box.path, "answers.json"), "w") as fh:
            json.dump(answers, fh)
        with open(os.path.join(box.path, "fake.py"), "w") as fh:
            fh.write(FAKE)
        src = os.path.join(box.path, "in.jsonl")
        with open(src, "w") as fh:
            fh.write("".join(json.dumps(d) + "\n" for d in diaries))
        self.env = {"DIARY_MEASURE_COMMAND": f'"{sys.executable}" "{os.path.join(box.path, "fake.py")}"', "DIARY_LIMIT": "0"}
        return diaries, src, os.path.join(box.path, "out.jsonl")

    def read(self, path):
        with open(path, "rb") as fh:
            return fh.read()

    def lines(self, path):
        return {d["reel"]: d for d in map(json.loads, self.read(path).splitlines())}

    def test_DK10_one_failing_reel_does_not_stop_the_others(self):
        with X.box() as box:
            diaries, src, dst = self.reels(box, "ok", "crash", "silent", "far", "ok")
            store, given_ = self.read(box.db_path), self.read(src)
            code, out, err = box.run("diary", "--resound", src, "--out", dst, **self.env)
            self.assertEqual(code, 3, (out, err))
            done = self.lines(dst)
            self.assertEqual(sorted(done), ["reel0", "reel2", "reel4"])
            self.assertEqual(done["reel2"], diaries[2], "a diary without effects is copied")
            self.assertEqual((heard(done["reel4"])["hit_s"], heard(done["reel4"])["sure"]), (2.1, True))
            self.assertEqual(sorted(x["url"] for x in box.log("measure")), sorted(diaries[i]["link"] for i in (0, 1, 3, 4)))
            for asked in box.log("measure"):
                self.assertEqual(asked["spoken"], [[0.0, 4.0], [4.0, 8.0]], asked)
            self.assertEqual(box.log("model"), [], "no model")
            self.assertEqual((self.read(box.db_path), self.read(src)), (store, given_), "the store and FILE stay")

    def test_DK10_a_stopped_run_goes_on(self):
        with X.box() as box:
            diaries, src, dst = self.reels(box, "ok", "ok", "ok")
            with open(dst, "w") as fh:
                fh.write(json.dumps(dict(diaries[1], topic="done before")) + "\n")
            code, out, err = box.run("diary", "--resound", src, "--out", dst, **self.env)
            self.assertEqual(code, 0, (out, err))
            done = self.lines(dst)
            self.assertEqual((sorted(done), len(self.read(dst).splitlines()), done["reel1"]["topic"]),
                             (["reel0", "reel1", "reel2"], 3, "done before"))
            self.assertEqual(len(box.log("measure")), 2)

    def test_DK10_wrong_use_ends_with_2(self):
        with X.box() as box:
            _, src, dst = self.reels(box, "ok")
            given_ = self.read(src)
            for argv in (["--resound", src, "--out", src], ["--resound", src + ".gone", "--out", dst],
                         ["--resound", src, "--out", dst, "--reel", X.CODE], ["--resound", src], ["--out", dst], [],
                         ["--reel", X.CODE, "--out", dst], ["--resound"]):
                with self.subTest(argv=argv):
                    code, out, err = box.run("diary", *argv, **self.env)
                    self.assertEqual(code, 2, (out, err))
                    self.assertEqual((self.read(src), box.log("measure"), box.log("model"), os.path.exists(dst)),
                                     (given_, [], [], False))


# ---------------------------------------------------------------- DK1: only a kept diary

# A measuring program that says that it has started and then waits until the test lets it go on.
HELD = '''import os, sys
box = os.path.dirname(os.path.abspath(__file__))
sys.stdin.read()
with open(os.path.join(box, "started"), "w") as fh:
    fh.write("x")
with open(os.path.join(box, "release")) as fh:
    fh.read()
with open(os.path.join(box, "m.json")) as fh:
    print(fh.read())
'''

TWO = ("111111", "222222")


def two():
    return X.box([X.stored(i, creator=f"c{i}") for i in TWO])


def dump(box):
    with box.db() as db:
        return list(db.iterdump())


def never(*a, **kw):
    raise AssertionError("--kept-only measured, read a page or asked the model")


class Link(unittest.TestCase):
    """DK10: what `link` is asked with."""

    def asked(self, reel_, address):
        d = copy.deepcopy(diary([X.sound(2.0, "s")]))
        d["reel"], d["link"] = reel_, address
        seen = []

        def link(item):
            seen.append(copy.deepcopy(item))
            return "https://cdn.example/clip.mp4"

        def measure(url, **more):
            self.assertEqual(url, "https://cdn.example/clip.mp4")
            return {"length_s": 12.0, "onsets": [], "tools": []}

        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.jsonl")
            with open(src, "w") as fh:
                fh.write(json.dumps(d) + "\n")
            self.assertEqual(R.resound_file(src, src + ".out", measure=measure, link=link), 0)
        (item,) = seen
        return item

    def test_DK10_link_of_an_instagram_reel(self):
        for code, address in (("Zz9_new-1", "https://www.instagram.com/reel/Zz9_new-1/"),
                              ("Ab12", "https://instagram.com/p/Ab12/"),
                              ("Cd34", "https://www.instagram.com/reel/Cd34/?igsh=x")):
            with self.subTest(address):
                self.assertEqual(self.asked(code, address), {"platform": "instagram", "id": "ig:" + code, "url": address})

    def test_DK10_link_of_a_reel_from_elsewhere(self):
        for code, address in (("7999999999999", "https://www.tiktok.com/@who/video/7999999999999"),
                              ("aB3dE5gH7iJ", "https://www.youtube.com/shorts/aB3dE5gH7iJ")):
            with self.subTest(address):
                item = self.asked(code, address)
                self.assertEqual(item["url"], address)
                self.assertNotEqual(item.get("platform"), "instagram")
                self.assertFalse(str(item.get("id")).startswith("ig:"), item)


class Readable(unittest.TestCase):
    """DK3 without --json."""

    def test_DK3_a_missing_diary_is_one_line_with_the_reason(self):
        for name, reel_, extra, how, reason in (
                ("none kept", TWO[0], ["--kept-only"], {}, "no diary is kept"),
                ("unknown", "9999999999", [], {}, "not in the store"),
                ("measuring says why", TWO[0], [], {"m": {"error": "the video is private"}}, "the video is private")):
            with self.subTest(name), two() as box:
                box.set(**how)
                code, out, err = box.run("diary", "--reel", reel_, *extra)
                self.assertEqual(code, 3, (out, err))
                line, = (out + err).strip().splitlines()
                self.assertIn(reason, line)
                self.assertFalse(line.startswith("{"), line)
                self.assertEqual(box.kept(), 0)

    def test_DK3_a_kept_diary_is_printed_as_text(self):
        with two() as box:
            code, out, err = box.run("diary", "--reel", TWO[0], "--json")
            self.assertEqual(code, 0, (out, err))
            words = [b["words"] for b in json.loads(out)["beats"] if b["words"]]
            for extra in ([], ["--kept-only"]):
                with self.subTest(extra=extra):
                    code, out, err = box.run("diary", "--reel", TWO[0], *extra)
                    self.assertEqual(code, 0, (out, err))
                    self.assertFalse(out.lstrip().startswith("{"), out[:200])
                    for said in words:
                        self.assertIn(said, out)
            self.assertEqual(box.calls(), (1, 1))


class KeptOnly(unittest.TestCase):
    def none_kept(self, value, reel):
        X.is_failure(self, value, reel)
        self.assertEqual(value["error"], "no diary is kept" if reel in TWO else "not in the store")

    def cli(self, box, reel, **env):
        code, out, err = box.run("diary", "--reel", reel, "--kept-only", "--json", **env)
        return code, json.loads(out)

    def test_DK1_kept_only_gives_the_kept_diary(self):
        with two() as box:
            code, out, err = box.run("diary", "--reel", TWO[0], "--json")
            self.assertEqual(code, 0, (out, err))
            first, store = json.loads(out), dump(box)
            box.set(measure="crash", model="fail")
            for name in (TWO[0], f"tt:{TWO[0]}", f"https://www.tiktok.com/@someone/video/{TWO[0]}"):
                with self.subTest(name):
                    self.assertEqual(self.cli(box, name, DIARY_LIMIT="0"), (0, first))
            with box.here(), box.db() as db:
                later = int(time.time()) + 400 * X.DAY
                self.assertEqual(R.get(db, TWO[0], kept_only=True, now_ts=later, measure=never, ask=never, link=never), first)
            self.assertEqual((box.calls(), dump(box)), ((1, 1), store))

    def test_DK1_kept_only_with_none_kept_makes_nothing_and_leaves_the_limit(self):
        with two() as box:
            store = dump(box)
            code, value = self.cli(box, TWO[0], DIARY_LIMIT="1")
            self.assertEqual(code, 3)
            self.none_kept(value, TWO[0])
            with box.here(DIARY_LIMIT="1"), box.db() as db:
                self.none_kept(R.get(db, TWO[1], kept_only=True, measure=never, ask=never, link=never), TWO[1])
            self.assertEqual((box.calls(), box.kept(), dump(box)), ((0, 0), 0, store))
            code, out, err = box.run("diary", "--reel", TWO[0], "--json", DIARY_LIMIT="1")
            self.assertEqual((code, box.calls()), (0, (1, 1)), (out, err))  # the one call of the day was still free

    def test_DK1_kept_only_with_an_unknown_reel(self):
        with two() as box:
            store = dump(box)
            code, value = self.cli(box, "9999999999")
            self.assertEqual(code, 3)
            self.none_kept(value, "9999999999")
            self.assertEqual((box.calls(), dump(box)), ((0, 0), store))

    def test_DK1_kept_only_does_not_wait_for_a_diary_that_another_program_makes(self):
        with two() as box:
            code, out, err = box.run("diary", "--reel", TWO[1], "--json")
            self.assertEqual(code, 0, (out, err))
            kept = json.loads(out)
            for name in ("started", "release"):
                os.mkfifo(os.path.join(box.path, name))
            with open(os.path.join(box.path, "held.py"), "w") as fh:
                fh.write(HELD)
            started = os.open(os.path.join(box.path, "started"), os.O_RDONLY | os.O_NONBLOCK)
            maker = box.start("diary", "--reel", TWO[0], "--json",
                              DIARY_MEASURE_COMMAND=f'"{sys.executable}" "{os.path.join(box.path, "held.py")}"')
            try:
                self.assertTrue(select.select([started], [], [], 30)[0], "the first program did not start to measure")
                for reel, want in ((TWO[0], None), (TWO[1], kept)):
                    with self.subTest(reel=reel):
                        asker = box.start("diary", "--reel", reel, "--kept-only", "--json")
                        try:
                            out, err = asker.communicate(timeout=20)
                        finally:
                            asker.kill()
                        self.assertIsNone(maker.poll(), "the first program is still at work")
                        if want is None:
                            self.assertEqual(asker.returncode, 3, err)
                            self.none_kept(json.loads(out), reel)
                        else:
                            self.assertEqual((asker.returncode, json.loads(out)), (0, want), err)
                with open(os.path.join(box.path, "release"), "w") as fh:
                    fh.write("go")
                out, err = maker.communicate(timeout=30)
                self.assertEqual(maker.returncode, 0, (out, err))
            finally:
                maker.kill()
                maker.communicate()
                os.close(started)

    def test_DK1_kept_only_without_a_reel_is_wrong_use(self):
        with two() as box:
            path = os.path.join(box.path, "in.jsonl")
            open(path, "w").close()
            store = dump(box)
            for argv in (["--kept-only"], ["--kept-only", "--json"], ["--resound", path, "--out", path + ".out", "--kept-only"]):
                with self.subTest(argv=argv):
                    self.assertEqual(box.run("diary", *argv)[0], 2)
            self.assertEqual((box.calls(), dump(box), os.path.exists(path + ".out")), ((0, 0), store, False))

    def test_DK1_property(self):
        count = Counter()

        @prop(35)
        @given(asks=st.lists(st.tuples(st.sampled_from(TWO + ("9999999999",)), st.booleans(), st.sampled_from((0, 30, 400))),
                             min_size=1, max_size=6))
        def run(asks):
            with two() as box, box.here(DIARY_LIMIT="10"), box.db() as db:
                kept, now = {}, int(time.time())
                for reel, kept_only, days in asks:
                    calls = box.calls()
                    if kept_only:
                        before = list(db.iterdump())
                        out = R.get(db, reel, kept_only=True, now_ts=now + days * X.DAY, measure=never, ask=never, link=never)
                        self.assertEqual(list(db.iterdump()), before, "nothing is written")
                    else:
                        out = R.get(db, reel, now_ts=now)
                        db.commit()
                    if reel in kept:
                        self.assertEqual((out, box.calls()), (kept[reel], calls))
                        count["kept, kept only" if kept_only else "kept"] += 1
                    elif kept_only:
                        self.none_kept(out, reel)
                        self.assertEqual(box.calls(), calls)
                        count["none kept"] += 1
                    elif reel in TWO:
                        self.assertNotIn("error", out)
                        self.assertEqual(box.calls(), (calls[0] + 1, calls[1] + 1))
                        kept[reel] = out
                        count["made"] += 1
                    else:
                        X.is_failure(self, out, reel)

        run()
        short = {k: count[k] for k in ("kept, kept only", "none kept", "made", "kept") if count[k] < 5}
        self.assertEqual(short, {}, dict(count))


if __name__ == "__main__":
    unittest.main()
