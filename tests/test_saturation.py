"""Saturation rules SAT1 to SAT10 of docs/INVARIANTS.md. Expected values come from the formulas there, worked by hand."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import copy
import math
import random
import statistics
import sys
import unittest
from collections import Counter
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import assume, given, settings, strategies as st  # noqa: E402
from researcher import formats, saturation  # noqa: E402
from tests import test_evidence as pool  # noqa: E402  videos of library formats, which are the only ones a small store can prove

PURE = settings(derandomize=True, deadline=None, max_examples=150)
E2E = settings(derandomize=True, deadline=None, max_examples=40)

NOW = 1797940800  # 2026-12-22 12:00:00 UTC
DAY = 86400
FLOOR = 50_000
WEIGHT = {"supply": 0.40, "dilution": 0.25, "decay": 0.20, "entrants": 0.15}
ORDER = ["emerging", "active", "crowded", "saturated"]


def v(creator, views, age, **more):
    return {"creator": creator, "views": views, "age_days": age, **more}


def measure(videos, window=14, **kw):
    return saturation.measure(videos, window_days=window, min_views=FLOOR, **kw)


def ls(k, full):
    return min(1.0, math.log(1 + k) / math.log(1 + full))


def spec_trend(videos, window, reach=None):
    """(views_trend, the platforms it is made of), straight from the text of SAT1. A video without a platform is in the group ""."""
    half = min(window, window if reach is None else reach) / 2
    ratios = {}
    for p in {x.get("platform") or "" for x in videos}:
        mine = [(x["creator"].strip().lower(), x["views"], x["age_days"]) for x in videos if (x.get("platform") or "") == p]
        late = [(who, views) for who, views, a in mine if 2 <= a < half]
        early = [(who, views) for who, views, a in mine if half <= a <= window]
        if any(len(g) < 3 or len({who for who, _ in g}) < 2 for g in (late, early)):
            continue
        base = statistics.median(views for _, views in early)
        if base > 0:
            ratios[p] = statistics.median(views for _, views in late) / base, min(len(late), len(early))
    if not ratios:
        return None, set()
    whole = sum(w for _, w in ratios.values())
    return math.prod(t ** (w / whole) for t, w in ratios.values()), set(ratios)


def spec_parts(videos, window, reach=None, known=()):
    """SAT1 written straight from the text of the rule. `reach` is S and `known` is known_before."""
    seen = [(x["creator"].strip().lower(), x["views"], x["age_days"]) for x in videos if x["age_days"] <= window]
    n = len(seen)
    if not n:
        return {"supply": None, "entrants": None, "decay": None, "dilution": None}, 0, 0
    names = {c for c, _, _ in seen}
    c = len(names)
    half = min(window, window if reach is None else reach) / 2
    known = {name.strip().lower() for name in known}
    out = {"supply": 0.7 * ls(c, 40) + 0.3 * ls(n, 120), "entrants": None, "decay": None, "dilution": None}
    if c >= 2:
        newcomers = sum(1 for name in names - known if max(a for who, _, a in seen if who == name) < half)
        out["entrants"] = newcomers / c * ls(c, 40)
    trend, _ = spec_trend(videos, window, reach)
    if trend is not None:
        out["decay"] = min(1.0, max(0.0, 1 - trend))
    if c >= 3 and any(views < FLOOR for _, views, _ in seen):  # no miss seen: nobody checked
        out["dilution"] = 1 - len({who for who, views, _ in seen if views >= FLOOR}) / c
    return out, n, c


def level_of(score, creators):
    lvl = 0 if score < 30 else 1 if score < 52 else 2 if score < 72 else 3
    if creators < 12:
        lvl = min(lvl, 2)
    if creators < 8:
        lvl = min(lvl, 1)
    if creators < 4:
        lvl = 0
    return ORDER[lvl]


def spec_opportunity(consistency, multiplier, hits, level):
    """SAT7 written straight from the text of the rule."""
    x = min(100, max(0, consistency * multiplier * (0.5 + 0.5 * min(1, hits / 10))))
    return {"emerging": 50 + x / 2, "active": 50 + x / 2, "crowded": 25 + x / 4, "saturated": x / 4}[level]


VIDEOS = st.integers(1, 45).flatmap(lambda pool: st.lists(
    st.builds(v, st.integers(1, pool).map(lambda i: f"creator{i}"),
              st.one_of(st.sampled_from((0, 49_999, 50_000)), st.integers(0, 3_000_000)),
              st.one_of(st.sampled_from((0.0, 1.99, 2.0, 6.99, 7.0, 14.0)), st.floats(0, 14, allow_nan=False))),
    max_size=130))


class SaturationRules(unittest.TestCase):
    @PURE
    @given(videos=VIDEOS)
    def test_SAT1_parts(self, videos):
        want, n, c = spec_parts(videos, 14)
        got = measure(videos)
        self.assertEqual((got["videos"], got["creators"]), (n, c))
        self.assertEqual(set(got["parts"]), set(want))
        for key, val in want.items():
            if val is None:
                self.assertIsNone(got["parts"][key], key)
            else:
                self.assertIsNotNone(got["parts"][key], key)
                self.assertAlmostEqual(got["parts"][key], val, delta=0.001, msg=key)
                self.assertTrue(0 <= got["parts"][key] <= 1)

    def check_trend(self, got, trend):
        if trend is None:
            self.assertIsNone(got["views_trend"])
            self.assertIsNone(got["parts"]["decay"])
            return
        self.assertIsNotNone(got["views_trend"])
        self.assertAlmostEqual(got["views_trend"], trend, delta=0.000501)
        self.assertAlmostEqual(got["parts"]["decay"], min(1, max(0, 1 - trend)), delta=0.0000501)

    def test_SAT1_views_trend(self):
        """One to three platforms, each with its own level of views, its own change and its own share in each half."""
        met = Counter()

        @settings(derandomize=True, deadline=None, max_examples=300)
        @given(platforms=st.lists(st.sampled_from(["youtube", "instagram", "tiktok", None]), min_size=1, max_size=3, unique=True),
               same=st.one_of(st.none(), st.sampled_from([0.25, 0.5, 1, 2, 5])), rich=st.booleans(), reach=st.sampled_from([None, None, 14, 9, 6]), data=st.data())
        def check(platforms, same, rich, reach, data):
            count = st.integers(3, 9) if rich else st.one_of(st.integers(0, 9), st.integers(2, 4))  # rich: every platform has enough
            half = min(14, reach or 14) / 2
            videos = []
            for p in platforms:
                level = data.draw(st.sampled_from([400, 8_000, 60_000, 1_000_000] + [0] * (not rich)), "level")
                change = same if same is not None else data.draw(st.sampled_from([0, 0.1, 0.7, 1, 3, 20]), "change")
                people = data.draw(st.sampled_from([2, 3, 5] + [1] * (not rich)), "creators")
                for factor, ages in ((change, [2, 2.5, half - 0.01]), (1, [half, half + 1, 14]), (50, [0, 1.99])):  # the newest say nothing yet
                    for i in range(data.draw(count, "videos")):
                        spread = 1 if same is not None else data.draw(st.sampled_from([0.5, 1, 1.5]), "spread")
                        videos.append(v(f"maker{i % people}", level * factor * spread, data.draw(st.sampled_from(ages)), **({} if p is None else {"platform": p})))
            data.draw(st.randoms(use_true_random=False)).shuffle(videos)
            trend, counted = spec_trend(videos, 14, reach)
            got = measure(videos, split_days=reach)
            self.check_trend(got, trend)
            if same is not None and counted:  # the last sentence of the rule
                self.assertAlmostEqual(got["views_trend"], same, delta=0.000501)
            met[f"{len(counted)} count"] += 1
            met["one counts, another does not"] += 0 < len(counted) < len({x.get("platform") for x in videos})
            met["fell to nothing"] += trend == 0
            met["rises"] += trend is not None and trend > 1
            met["falls"] += trend is not None and 0 < trend < 1
            met["without a platform"] += "" in counted
            met["a common change"] += same not in (None, 1) and len(counted) >= 2

        check()
        for kind, least in (("0 count", 20), ("1 count", 20), ("2 count", 20), ("3 count", 5), ("one counts, another does not", 20), ("fell to nothing", 5),
                            ("rises", 20), ("falls", 20), ("without a platform", 20), ("a common change", 10)):
            self.assertGreaterEqual(met[kind], least, met)

    @PURE
    @given(videos=VIDEOS)
    def test_SAT2_score(self, videos):
        parts, n, _ = spec_parts(videos, 14)
        got = measure(videos)
        known = {k: p for k, p in parts.items() if p is not None}
        want = 100 * sum(WEIGHT[k] * p for k, p in known.items()) / sum(WEIGHT[k] for k in known) if n else 0
        self.assertAlmostEqual(got["score"], want, delta=0.0501)
        self.assertAlmostEqual(got["score"], round(got["score"], 1), places=9)
        self.assertTrue(0 <= got["score"] <= 100)

    @PURE
    @given(videos=VIDEOS)
    def test_SAT3_confidence(self, videos):
        parts, n, _ = spec_parts(videos, 14)
        want = sum(WEIGHT[k] for k, p in parts.items() if p is not None) * min(1, n / 20)
        self.assertAlmostEqual(measure(videos)["confidence"], want, delta=0.0051)

    @PURE
    @given(score=st.one_of(st.sampled_from((0.0, 29.9, 30.0, 51.9, 52.0, 71.9, 72.0, 100.0)), st.floats(0, 100)),
           creators=st.integers(0, 60), videos=VIDEOS)
    def test_SAT4_level(self, score, creators, videos):
        self.assertEqual(saturation.level_for(score, creators), level_of(score, creators))
        got = measure(videos)
        self.assertEqual(got["level"], level_of(got["score"], got["creators"]))

    @PURE
    @given(a=st.floats(0, 100), b=st.floats(0, 100), q=st.floats(0, 1), q2=st.floats(0, 1))
    def test_SAT5_rank(self, a, b, q, q2):
        lo, hi = sorted((a, b))
        m = saturation.rank_multiplier
        self.assertGreaterEqual(m(lo, q), m(hi, q))
        self.assertTrue(0.55 - 1e-9 <= m(a, q) <= 1.12 + 1e-9)
        if m(a, q) > 1:
            self.assertTrue(a < 30 and q > 0)
        if a >= 30:
            self.assertEqual(m(a, q), m(a, q2))

    @PURE
    @given(videos=VIDEOS, seed=st.integers(0, 10_000))
    def test_SAT6_order_free(self, videos, seed):
        rnd = random.Random(seed)
        shuffled = copy.deepcopy(videos)
        rnd.shuffle(shuffled)
        self.assertEqual(measure(shuffled), measure(videos))
        restyled = [dict(x, creator=rnd.choice((x["creator"], x["creator"].upper(), f"  {x['creator'].title()} ")))
                    for x in videos]
        self.assertEqual(measure(restyled), measure(videos))

    @PURE
    @given(consistency=st.floats(0, 100), videos=VIDEOS, levels=st.lists(st.sampled_from(ORDER), min_size=2, max_size=2),
           other=st.floats(0, 100), mult=st.floats(0.55, 1.12), hits=st.integers(0, 25))
    def test_SAT7_opportunity(self, consistency, videos, levels, other, mult, hits):
        sat = measure(videos)
        want = spec_opportunity(consistency, sat["rank_multiplier"], sum(1 for x in videos if x["views"] >= FLOOR), sat["level"])
        self.assertAlmostEqual(saturation.opportunity(consistency, sat), want, delta=0.0051)
        # Every band, also the ones that random videos seldom reach
        a, b = (dict(sat, level=lvl, rank_multiplier=mult, hits=hits) for lvl in levels)
        got_a, got_b = saturation.opportunity(consistency, a), saturation.opportunity(other, b)
        self.assertAlmostEqual(got_a, spec_opportunity(consistency, mult, hits, levels[0]), delta=0.0051)
        self.assertAlmostEqual(got_a, round(got_a, 2), places=9)
        band = {"emerging": 2, "active": 2, "crowded": 1, "saturated": 0}
        if band[levels[0]] > band[levels[1]]:
            self.assertGreaterEqual(got_a, got_b)

    @PURE
    @given(videos=VIDEOS, hits_only=st.booleans())
    def test_SAT9_typical_video(self, videos, hits_only):
        if hits_only:
            videos = [dict(x, views=x["views"] + FLOOR) for x in videos]
        got = measure(videos)["field_median_views"]
        views = [x["views"] for x in videos]
        if any(x < FLOOR for x in views):
            self.assertIsNotNone(got)
            self.assertAlmostEqual(got, statistics.median(views), delta=0.5)  # shown as whole views
        else:
            self.assertIsNone(got)

    @PURE
    @given(videos=VIDEOS, reach=st.one_of(st.none(), st.sampled_from((3.98, 4, 10, 13.98, 14, 20)), st.floats(0.5, 25)),
           known=st.sets(st.integers(1, 45), max_size=12), loud=st.booleans())
    def test_SAT10_reach_in_measure(self, videos, reach, known, loud):
        known = {f"creator{i}" for i in known}
        want, _, c = spec_parts(videos, 14, reach, known)
        got = measure(videos, split_days=reach, known_before={f" {x.upper()} " for x in known} if loud else known)
        for key, val in want.items():
            if val is None:
                self.assertIsNone(got["parts"][key], key)
            else:
                self.assertIsNotNone(got["parts"][key], key)
                self.assertAlmostEqual(got["parts"][key], val, delta=0.001, msg=key)
        self.assertLessEqual(got["new_creators"], len({x["creator"] for x in videos} - known))

    @E2E
    @given(data=st.data())
    def test_SAT10_reach(self, data):
        """Two formats in one store. How far back the store reaches and who is known are worked out from the stored dates."""
        window = data.draw(st.sampled_from((7, 14, 21)), "window")
        newest = data.draw(st.sampled_from((3, 6, 11, 21)), "oldest age of most videos")
        items = []
        for name, title in (("list", LIST_TITLE), ("tut", TUTORIAL_TITLE)):
            for c in range(3):
                items += [film(f"{name}{c}{j}", f"{name}win{c}", data.draw(st.floats(0, min(newest, window))), 200_000, title)
                          for j in range(3)]
            for i in range(data.draw(st.integers(0, 14))):
                who = data.draw(st.sampled_from([f"{name}win0", f"{name}win1", "listwin2", "guest1", "guest2", "guest3"]))
                items.append(film(f"{name}x{i}", who, data.draw(st.one_of(st.floats(0, min(newest, window)), st.floats(0, 28))),
                                  data.draw(st.sampled_from((900, 30_000, 90_000))), title))
        age = {it["id"]: (NOW - it["published_at"]) / DAY for it in items}
        inside = [a for a in age.values() if a <= window]
        p95 = statistics.quantiles(inside, n=20, method="inclusive")[18]
        assume(p95 > 0 and abs(p95 - 0.8 * window) > 0.01)  # a reach of 0 has its own test
        reach = p95 if p95 < 0.8 * window else window
        found = {f["hook_pattern"]: f for f in formats.discover_formats(items, now_ts=NOW, max_age_days=window)["formats"]}
        self.assertEqual(set(found), {"numbered_list", "step_by_step_tutorial"})
        for title, hook in ((LIST_TITLE, "numbered_list"), (TUTORIAL_TITLE, "step_by_step_tutorial")):
            mine = [it for it in items if it["title"] == title]
            known = {it["author"] for it in mine if window < age[it["id"]] <= 21}
            want, n, c = spec_parts([v(it["author"], it["views"], age[it["id"]]) for it in mine], window, reach, known)
            got = found[hook]["saturation"]
            self.assertEqual((got["videos"], got["creators"]), (n, c))
            for key, val in want.items():
                if val is None:
                    self.assertIsNone(got["parts"][key], key)
                else:
                    self.assertAlmostEqual(got["parts"][key], val, delta=0.002, msg=(hook, key, reach, known))

    @E2E
    @given(data=st.data())
    def test_SAT8_honest_field(self, data):
        """Hits, misses, old, undated and unmeasured videos of one format: the field is counted by hand."""
        items, field = [], []
        for c in range(3):
            for j in range(3):
                items.append(film(f"win{c}_{j}", f"winner{c}", 1 + j * 3, 200_000, LIST_TITLE))
                field.append(f"winner{c}")
        for i in range(data.draw(st.integers(0, 40))):
            who = f"other{data.draw(st.integers(0, 15))}"
            kind = data.draw(st.sampled_from(("miss", "miss", "old", "undated", "no_views")))
            it = film(f"o{i}", who, 20 if kind == "old" else data.draw(st.integers(0, 13)),
                      data.draw(st.integers(1, 49_999)), LIST_TITLE)
            if kind == "undated":
                it["published_at"] = None
            elif kind == "no_views":
                it["views"] = None
            elif kind == "miss":
                field.append(who)
            items.append(it)
        found = formats.discover_formats(items, now_ts=NOW)["formats"]
        self.assertTrue(found)
        for f in found:
            self.assertEqual(f["saturation"]["videos"], len(field))
            self.assertEqual(f["saturation"]["creators"], len(set(field)))
            self.assertGreaterEqual(f["saturation"]["videos"], f["episode_count"])
            self.assertGreaterEqual(f["saturation"]["creators"], f["creator_count"])


LIST_TITLE = "3 mistakes killing your savings"
TUTORIAL_TITLE = "How to set up a home studio tutorial"


def film(iid, author, age, views, title):
    return {"id": iid, "platform": "tiktok", "url": f"https://www.tiktok.com/@{author}/video/{iid}", "author": author,
            "title": title, "text": "", "visual": "talking head", "views": views, "author_followers": 10_000,
            "published_at": NOW - int(age * DAY), "duration": 30.0}


class SaturationByHand(unittest.TestCase):
    def test_lone_creator_with_hits_is_not_crowded(self):
        # supply = 0.7 ln2/ln41 + 0.3 ln13/ln121 = 0.7 x 0.18665 + 0.3 x 0.53483 = 0.2911. It is the only known part.
        got = measure([v("Solo", 900_000, a) for a in range(12)])
        self.assertAlmostEqual(got["parts"]["supply"], 0.2911, delta=0.0002)
        self.assertEqual(got["score"], 29.1)
        self.assertEqual(got["level"], "emerging")
        self.assertAlmostEqual(got["confidence"], 0.24, places=6)  # 0.40 x 12/20
        # 120 hits by the same person: 0.13065 + 0.3 = 0.4307. Busy, but one creator is never more than emerging.
        busy = measure([v("Solo", 900_000, i % 14) for i in range(120)])
        self.assertEqual(busy["score"], 43.1)
        self.assertEqual(busy["level"], "emerging")

    def test_unknown_parts_are_none_not_zero(self):
        one = measure([v("a", 100_000, 3)])["parts"]
        self.assertEqual([one[k] for k in ("entrants", "decay", "dilution")], [None] * 3)
        two = measure([v("a", 100_000, 3), v("b", 100_000, 9)])["parts"]
        # b is an earlier creator, so half are new: 0.5 x ln3/ln41 = 0.1479
        self.assertAlmostEqual(two["entrants"], 0.1479, delta=0.0002)
        self.assertIsNone(two["dilution"])
        self.assertIsNone(two["decay"])
        empty = measure([])
        self.assertEqual((empty["score"], empty["confidence"], empty["videos"]), (0, 0, 0))

    def test_decay_needs_three_mature_videos_and_ignores_the_first_two_days(self):
        early = [v("a", 100_000, 8), v("b", 100_000, 9), v("a", 100_000, 10)]
        late = [v("a", 60_000, 2.0), v("b", 60_000, 4), v("b", 60_000, 6.9)]
        self.assertAlmostEqual(measure(early + late)["parts"]["decay"], 0.4, places=3)
        # Three fresh videos with almost no views yet change nothing
        fresh = [v("a", 10, 0.1), v("b", 10, 1), v("a", 10, 1.99)]
        self.assertAlmostEqual(measure(early + late + fresh)["parts"]["decay"], 0.4, places=3)
        self.assertIsNone(measure(early + late[:2] + fresh)["parts"]["decay"])
        # Rising views are no pressure, and one creator alone cannot show a trend
        self.assertEqual(measure([dict(x, views=900_000) for x in late] + early)["parts"]["decay"], 0)
        self.assertIsNone(measure([dict(x, creator="a") for x in late] + early)["parts"]["decay"])
        self.assertIsNone(measure([dict(x, views=0) for x in early] + late)["parts"]["decay"])

    @staticmethod
    def half(platform, age, views, creators="abc", n=3):
        """n videos of one platform in one half of the window, by the given creators in turn. `platform` None: the key is missing."""
        return [v(creators[i % len(creators)], views, age, **({} if platform is None else {"platform": platform})) for i in range(n)]

    def trend(self, *halves):
        got = measure([x for h in halves for x in h])
        return got["views_trend"], got["parts"]["decay"]

    def test_SAT1_another_mix_of_platforms_is_no_trend(self):
        # YouTube stays at 1K and Instagram at 30K. All together the median goes from 1K to 30K.
        h = self.half
        self.assertEqual(self.trend(h("youtube", 9, 1_000, n=10), h("instagram", 9, 30_000), h("youtube", 4, 1_000), h("instagram", 4, 30_000, n=10)), (1, 0))
        # Both double, so the answer is 2 with the same shares
        self.assertEqual(self.trend(h("youtube", 9, 1_000, n=10), h("instagram", 9, 30_000), h("youtube", 4, 2_000), h("instagram", 4, 60_000, n=10)), (2, 0))

    def test_SAT1_the_smaller_half_is_the_weight(self):
        # YouTube 3 late and 9 early: x2 with weight 3. Instagram 9 late and 6 early: x0.5 with weight 6.
        # 2^(3/9) x 0.5^(6/9) = 2^(-1/3) = 0.7937
        h = self.half
        got = self.trend(h("youtube", 4, 2_000), h("youtube", 9, 1_000, n=9), h("instagram", 4, 40_000, n=9), h("instagram", 9, 80_000, n=6))
        self.assertEqual(got, (0.794, 0.2063))
        # Three platforms with the weights 3, 3 and 4: 4^0.3 x 1^0.3 x 0.5^0.4 = 2^0.2 = 1.1487
        got = self.trend(h("youtube", 4, 4_000), h("youtube", 9, 1_000), h("tiktok", 4, 7_000), h("tiktok", 9, 7_000), h("instagram", 4, 40_000, n=4), h("instagram", 9, 80_000, n=8))
        self.assertEqual(got, (1.149, 0))

    def test_SAT1_a_platform_with_too_little_in_one_half_is_left_out(self):
        h = self.half
        tube = h("youtube", 4, 700) + h("youtube", 9, 1_000)  # 0.7 on its own
        for name, late, early in (("two late videos", dict(n=2), {}), ("two early videos", {}, dict(n=2)), ("no late video", dict(n=0), {}), ("no early video", {}, dict(n=0)),
                                  ("one late creator", dict(creators="a", n=5), {}), ("one early creator", {}, dict(creators="a", n=5))):
            with self.subTest(name):
                self.assertEqual(self.trend(tube, h("instagram", 4, 90_000, **late), h("instagram", 9, 10_000, **early)), (0.7, 0.3))
        # Three videos by two creators in each half are enough: (0.7 x 9)^(1/2) = 2.50998
        self.assertEqual(self.trend(tube, h("instagram", 4, 90_000, "ab"), h("instagram", 9, 10_000, "ab")), (2.51, 0))
        # The creators and videos of another platform do not help
        self.assertEqual(self.trend(h("instagram", 4, 90_000, n=2), h("tiktok", 4, 90_000, n=2), h("instagram", 9, 10_000), h("tiktok", 9, 10_000)), (None, None))

    def test_SAT1_a_platform_that_had_no_views_is_left_out(self):
        h = self.half
        silent = h("instagram", 4, 90_000) + h("instagram", 9, 0)
        self.assertEqual(self.trend(silent), (None, None))
        self.assertEqual(self.trend(silent, h("youtube", 4, 700), h("youtube", 9, 1_000)), (0.7, 0.3))
        self.assertEqual(self.trend(h("instagram", 4, 3), h("instagram", 9, 1)), (3, 0))  # one view is more than none
        # The other way round it did fall to nothing, and that counts
        self.assertEqual(self.trend(h("instagram", 4, 0), h("instagram", 9, 90_000)), (0, 1))
        self.assertEqual(self.trend(h("instagram", 4, 0), h("instagram", 9, 90_000), h("youtube", 4, 3_000), h("youtube", 9, 1_000)), (0, 1))

    def test_SAT1_videos_without_a_platform_are_one_group(self):
        h = self.half
        self.assertEqual(self.trend(h(None, 4, 600), h(None, 9, 1_000)), (0.6, 0.4))
        # No key, None and an empty text are the same: no platform
        mixed = [v("a", 600, 4), v("b", 600, 4, platform=None), v("c", 600, 4, platform=""), v("a", 1_000, 9, platform=""), v("b", 1_000, 9), v("c", 1_000, 9, platform=None)]
        self.assertEqual(self.trend(mixed), (0.6, 0.4))
        # They are not added to a platform: 0.6 and 0.15 with the same weight give 0.3
        self.assertEqual(self.trend(mixed, h("tiktok", 4, 15_000), h("tiktok", 9, 100_000)), (0.3, 0.7))
        self.assertEqual(self.trend(h(None, 4, 600), h("tiktok", 9, 1_000)), (None, None))

    def test_SAT1_no_platform_qualifies(self):
        """Six videos in each half, but no platform is in both. The part is unknown and leaves the score and the confidence."""
        videos = self.half("youtube", 9, 1_000, n=6) + self.half("instagram", 4, 21_700, n=6)
        got = measure(videos)
        self.assertIsNone(got["views_trend"])
        self.assertIsNone(got["parts"]["decay"])
        # supply 0.40, entrants 0.15 and dilution 0.25 are known: 0.80 x 12/20
        self.assertAlmostEqual(got["confidence"], 0.48, places=6)

    def test_dilution_counts_creators_not_videos(self):
        got = measure([v("a", 1_000, d) for d in range(9)] + [v("a", 50_000, 9), v("b", 49_999, 3), v("c", 5, 4), v("d", 5, 5)])
        self.assertAlmostEqual(got["parts"]["dilution"], 0.75, places=6)

    def test_dilution_is_unknown_when_only_hits_were_seen(self):
        hits = [v(c, 50_000, 3) for c in "abcd"]
        self.assertIsNone(measure(hits)["parts"]["dilution"])
        # One miss by a creator who also has a hit: the misses were looked at, and everybody still got one through
        self.assertEqual(measure(hits + [v("a", 49_999, 4)])["parts"]["dilution"], 0)

    def test_videos_older_than_the_window_do_not_count(self):
        got = measure([v("a", 100_000, 3), v("b", 100_000, 14.5), v("c", 100_000, 40)])
        self.assertEqual((got["videos"], got["creators"]), (1, 1))

    def test_level_edges(self):
        for score, creators, want in ((29.9, 40, "emerging"), (30, 4, "active"), (100, 3, "emerging"), (52, 8, "crowded"), (52, 7, "active"),
                                      (72, 12, "saturated"), (72, 11, "crowded"), (100, 11, "crowded"), (100, 7, "active")):
            self.assertEqual(saturation.level_for(score, creators), want, (score, creators))

    def test_opportunity_bands(self):
        def score(level, consistency, mult, hits):
            return saturation.opportunity(consistency, dict(measure([v("a", 90_000, 1)]), level=level, rank_multiplier=mult, hits=hits))
        # x = 80 with ten hits or more, and 80 x 0.75 = 60 with five
        for level, ten, five in (("emerging", 90, 80), ("active", 90, 80), ("crowded", 45, 40), ("saturated", 20, 15)):
            self.assertAlmostEqual(score(level, 80, 1.0, 10), ten, places=6)
            self.assertAlmostEqual(score(level, 80, 1.0, 40), ten, places=6)
            self.assertAlmostEqual(score(level, 80, 1.0, 5), five, places=6)
        # The bonus of a fresh format never takes it past 100
        self.assertEqual(score("emerging", 100, 1.12, 50), 100)
        # The worst open format is not below the best crowded one, and that one not below the best saturated one
        self.assertGreaterEqual(score("active", 0, 0.55, 0), score("crowded", 100, 1.12, 50))
        self.assertGreaterEqual(score("crowded", 0, 0.55, 0), score("saturated", 100, 1.12, 50))

    def test_typical_video_is_known_only_when_a_miss_was_seen(self):
        self.assertIsNone(measure([v("a", 90_000, 1), v("b", 50_000, 2)])["field_median_views"])
        self.assertIsNone(measure([])["field_median_views"])
        got = measure([v("a", 400_000, 1), v("b", 1_200, 2), v("c", 49_999, 3), v("d", 7, 40)])
        self.assertEqual(got["field_median_views"], 49_999)  # the 40 day old video is not in the window

    def test_a_short_collection_is_cut_in_its_own_middle(self):
        """Collection reached 6 days back in a 14 day window. Against day 7 everybody looks new. Against day 3 half of them are."""
        vids = [v("a", 1, 1), v("b", 1, 2.9), v("c", 1, 3), v("d", 1, 5)]
        full = math.log(5) / math.log(41)  # four creators
        self.assertAlmostEqual(measure(vids)["parts"]["entrants"], full, delta=0.0002)
        got = measure(vids, split_days=6)
        self.assertAlmostEqual(got["parts"]["entrants"], full / 2, delta=0.0002)
        self.assertEqual((got["new_creators"], got["earlier_creators"]), (2, 2))
        self.assertEqual(measure(vids, split_days=30), measure(vids))  # never later than the middle of the window
        trend = [v("a", 40_000, 2), v("b", 40_000, 2.5), v("a", 40_000, 2.9)] + [v(c, 100_000, a) for c, a in (("a", 3), ("b", 4), ("b", 6))]
        self.assertIsNone(measure(trend)["parts"]["decay"])
        self.assertAlmostEqual(measure(trend, split_days=6)["parts"]["decay"], 0.6, places=3)

    def test_SAT10_a_reach_of_zero(self):
        """SAT1 with S = 0: H2 = 0 and no age is below 0, so nobody can be told to be new."""
        vids = [v("a", 90_000, 0), v("b", 90_000, 0), v("c", 90_000, 0)]
        self.assertEqual(measure(vids, split_days=0)["parts"]["entrants"], 0)

    def test_a_creator_from_before_the_window_is_not_new(self):
        vids = [v("Nia", 1, 1), v("omar", 1, 2)]
        got = measure(vids, known_before={"nia"})
        self.assertEqual(got["new_creators"], 1)
        self.assertAlmostEqual(got["parts"]["entrants"], 0.5 * math.log(3) / math.log(41), delta=0.0002)
        self.assertEqual(measure(vids, known_before={"nia", "omar"})["parts"]["entrants"], 0)
        self.assertEqual(measure(vids, known_before={"somebody else"}), measure(vids))

    def test_two_creators_are_enough_for_entrants_and_a_nameless_video_is_nobody(self):
        both_new = measure([v("a", 1, 1), v("b", 1, 2)])["parts"]["entrants"]
        self.assertAlmostEqual(both_new, math.log(3) / math.log(41), delta=0.0002)
        got = measure([v("a", 90_000, 1), v("", 90_000, 1), v(None, 90_000, 1)])
        self.assertEqual((got["creators"], got["hits"]), (1, 1))

    def test_new_and_earlier_creators_are_told_apart(self):
        got = measure([v("a", 1, 6.9), v("b", 1, 1), v("b", 1, 7), v("c", 1, 13), v("d", 1, 0)])
        self.assertEqual((got["new_creators"], got["earlier_creators"]), (2, 2))

    def test_rank_multiplier_ends(self):
        self.assertAlmostEqual(saturation.rank_multiplier(0, 1), 1.12, places=6)
        self.assertAlmostEqual(saturation.rank_multiplier(100, 0.3), 0.55, places=6)
        self.assertLessEqual(saturation.rank_multiplier(0, 0), 1)

    def test_why_states_true_counts(self):
        vids = [v("a", 80_000, 3), v("A ", 90_000, 9), v("b", 10, 4), v("c", 60_000, 5), v("d", 7, 13)]
        why = saturation.explain(measure(vids), FLOOR)
        self.assertEqual(why, measure(vids)["why"])
        self.assertIn("4 creators", why)
        self.assertRegex(why, r"\b5 of these\b")
        self.assertIn("14 days", why)
        self.assertIn("2 of 4", why)
        self.assertIn("50K", why)
        solo = measure([v("a", 80_000, 3), v("a", 80_000, 4)])["why"]
        self.assertRegex(solo, r"\b1 creator\b")
        self.assertRegex(solo, r"\b2 of these\b")
        self.assertIn("misses not checked", solo)  # only hits were seen, and the sentence has to say so
        self.assertNotIn("misses not checked", why)
        self.assertIn("1 of 1", measure([v("a", 80_000, 3), v("a", 10, 4)])["why"])
        # A trend is only claimed when it was measured, and the number is the measured one
        self.assertNotIn("%", why)
        falling = [v("a", 100_000, 8), v("b", 100_000, 9), v("a", 100_000, 10),
                   v("a", 60_000, 3), v("b", 60_000, 4), v("b", 60_000, 5)]
        self.assertRegex(measure(falling)["why"], r"down 40%")


def crowd_that_misses(n):
    """Creators without a hit whose videos follow no format, so an ordinary video of this pool seldom hits."""
    return [pool.film(f"tiktok:none{c}", f"nobody{c}", 13, 900, dict(pool.NONE)) for c in range(n)]


def saturated_and_fresh():
    """Four creators with the same twelve hits in two formats, both proven. 36 more creators tried "full" and missed three
    times each, and one tried "fresh"."""
    items = crowd_that_misses(400)
    for c in range(4):
        for j, age in enumerate((1, 4, 9)):
            for key in ("full", "fresh"):
                items.append(pool.film(f"tiktok:{key}{c}{j}", f"{key}winner{c}", age, 200_000, pool.structure(key)))
    for c in range(37):
        key = "full" if c else "fresh"
        for j, (age, views) in enumerate(((3, 4_000), (5, 4_000), (10, 20_000))):
            items.append(pool.film(f"tiktok:miss{c}_{j}", f"late{c}", age, views, pool.structure(key)))
    return items


class SaturationEndToEnd(unittest.TestCase):
    def test_full_format_ranks_below_a_fresh_one_that_is_not_steadier(self):
        doc = formats.discover_formats(saturated_and_fresh(), now_ts=NOW)
        self.assertEqual([(f["format_key"], f["evidence"]["status"]) for f in doc["formats"]], [("structure|fresh", "proven"), ("structure|full", "proven")])
        fresh, full = doc["formats"]
        # supply 1 (40 creators, 120 videos), dilution 36/40, decay 1 - 4K/20K, no new creators:
        # 100 x (0.40 + 0.25 x 0.9 + 0.20 x 0.8) = 78.5
        sat = full["saturation"]
        self.assertEqual((sat["creators"], sat["videos"]), (40, 120))
        self.assertEqual(sat["parts"], {"supply": 1.0, "entrants": 0.0, "decay": 0.8, "dilution": 0.9})
        self.assertEqual((sat["score"], sat["level"], sat["confidence"]), (78.5, "saturated", 1.0))
        for text in ("40 creators", "120 of these", "4 of 40", "down 80%"):
            self.assertIn(text, sat["why"])
        # supply = 0.7 ln6/ln41 + 0.3 ln16/ln121 = 0.5112, dilution 1/5, no new creators. Ages 2 to 7: four hits and two
        # misses, median 200K, the same as later on, so decay 0: 100 x (0.40 x 0.5112 + 0.25 x 0.2) = 25.4, confidence 15/20
        self.assertEqual((fresh["saturation"]["score"], fresh["saturation"]["level"]), (25.4, "emerging"))
        self.assertAlmostEqual(fresh["saturation"]["confidence"], 0.75, places=6)
        self.assertLess(full["opportunity_score"], full["consistency_score"])
        self.assertGreaterEqual(fresh["opportunity_score"], fresh["consistency_score"])
        self.assertEqual(doc["stats"]["saturation_levels"], {"emerging": 1, "active": 0, "crowded": 0, "saturated": 1})

    def test_SAT1_the_platform_of_each_stored_video_is_used(self):
        """YouTube goes from 60K to 90K and Instagram from 800K to 1.2M: both x1.5. All together it looks like 60K to 1.2M."""
        items = []
        for platform, late, early, views in (("youtube", 3, 12, 60_000), ("instagram", 12, 3, 800_000)):
            for count, ages, factor in ((late, (3, 4, 5), 1.5), (early, (12, 12.5, 13), 1)):
                for i in range(count):
                    who = f"{platform}{i % 3}"
                    items.append(dict(film(f"{platform}:{factor}x{i}", who, ages[i % 3], int(views * factor), LIST_TITLE), platform=platform,
                                      url=f"https://www.{platform}.com/{who}/{i}"))
        found = {f["hook_pattern"]: f["saturation"] for f in formats.discover_formats(items, now_ts=NOW)["formats"]}
        self.assertEqual(list(found), ["numbered_list"])
        got = found["numbered_list"]
        self.assertEqual(got["videos"], 30)
        self.assertEqual((got["views_trend"], got["parts"]["decay"]), (1.5, 0))
        # Without the platforms the same store shows the false rise
        plain = {f["hook_pattern"]: f["saturation"] for f in formats.discover_formats([dict(x, platform="tiktok") for x in items], now_ts=NOW)["formats"]}
        self.assertEqual(plain["numbered_list"]["views_trend"], 20)

    def test_SAT7_ranking_is_by_opportunity(self):
        """Six formats in one pool: open ones, full ones, and ones with only hits, where nobody can know. Order and value of
        every proven one come from the rule, and the unproven ones follow without a score."""
        kinds, mixed = Counter(), 0

        @settings(E2E, max_examples=25)
        @given(seed=st.integers(0, 10**6))
        def check(seed):
            nonlocal mixed
            rnd = random.Random(seed)
            items = crowd_that_misses(300)
            for f in range(6):
                kind = ("open", "full", "only hits")[f % 3]
                rows = [(rnd.randint(2, 3), rnd.randint(0, 1)) for _ in range(rnd.randint(5, 7))]
                rows += [(0, 3)] * {"open": 1, "full": rnd.randint(12, 36), "only hits": 0}[kind]
                for c, (hits, misses) in enumerate(rows):
                    for j in range(hits + (0 if kind == "only hits" else misses)):
                        items.append(pool.film(f"tiktok:{f}_{c}_{j}", f"maker{f}_{c}", rnd.uniform(0, 13), rnd.randint(50_000, 900_000) if j < hits else rnd.randint(500, 49_999),
                                               pool.structure(f"k{f}")))
            rnd.shuffle(items)
            found = formats.discover_formats(items, now_ts=NOW)["formats"]
            self.assertEqual(len(found), 6)
            proven = [f for f in found if f["evidence"]["status"] == "proven"]
            self.assertEqual(found[:len(proven)], proven)
            scores = [f["opportunity_score"] for f in proven]
            self.assertEqual(scores, sorted(scores, reverse=True))
            for f in proven:
                sat = f["saturation"]
                self.assertEqual(sat["level"], level_of(sat["score"], sat["creators"]))
                want = spec_opportunity(f["consistency_score"], sat["rank_multiplier"], sat["hits"], sat["level"])
                self.assertAlmostEqual(f["opportunity_score"], want, delta=0.02)
            for f in found[len(proven):]:
                self.assertEqual((f["opportunity_score"], f["saturation"]["level"]), (None, "unproven"))
            levels = {f["saturation"]["level"] for f in found}
            kinds.update(f["saturation"]["level"] for f in found)
            mixed += bool(levels & {"emerging", "active"} and levels & {"crowded", "saturated"} and "unproven" in levels)

        check()
        self.assertGreaterEqual(mixed, 10, kinds)  # otherwise the order was never put to the test

    def test_who_is_new_when_the_store_is_young_or_the_creator_came_back(self):
        """Six creators, one video each on day 1, 2, 3, 4, 5 and 6 plus one old video of creator 0."""
        def entrants(*extra, window=14):
            items = [film(f"n{c}", f"maker{c}", c + 1, 90_000, LIST_TITLE) for c in range(6)]
            doc = formats.discover_formats(items + list(extra), now_ts=NOW, max_age_days=window)
            return doc["formats"][0]["saturation"]
        full = math.log(7) / math.log(41)
        # 95th percentile of 1..6 = 5.75 days, so the middle is 2.875 days: only day 1 and day 2 are new
        got = entrants()
        self.assertEqual(got["new_creators"], 2)
        self.assertAlmostEqual(got["parts"]["entrants"], full * 2 / 6, delta=0.0002)
        # In a 7 day window 5.75 is not below 5.6, so the window itself is cut: day 1, 2 and 3 are new
        self.assertEqual(entrants(window=7)["new_creators"], 3)
        # Creator 0 posted the same format 17 days ago, a miss: it came back and is not new
        self.assertEqual(entrants(film("back", "Maker0", 17, 800, LIST_TITLE))["new_creators"], 1)
        # Another format 17 days ago, or the same one 25 days ago (past the 21 day limit), says nothing
        self.assertEqual(entrants(film("other", "maker0", 17, 90_000, TUTORIAL_TITLE))["new_creators"], 2)
        self.assertEqual(entrants(film("ancient", "maker0", 25, 90_000, LIST_TITLE))["new_creators"], 2)

    def test_reach_at_exactly_80_percent_is_the_whole_window(self):
        """A 10 day window and a 95th percentile of 8.0 days is not below 0.8 W. The middle is day 5, not day 4."""
        items = [film(f"e{c}{j}", f"early{c}", 8, 90_000, LIST_TITLE) for c in range(3) for j in range(2)]
        items.append(film("n", "newcomer", 4.5, 90_000, LIST_TITLE))
        sat = formats.discover_formats(items, now_ts=NOW, max_age_days=10)["formats"][0]["saturation"]
        self.assertEqual((sat["new_creators"], sat["earlier_creators"]), (1, 3))

    def test_reach_and_known_creators_also_count_when_only_a_few_win(self):
        """Eight creators miss on day 4. The store reaches 4 days back, so its middle is day 2. Three guests came on day 1,
        and one of them had posted the format 16 days ago. That leaves two guests who are new."""
        crowd = [film(f"m{c}", f"misser{c}", 4, 900, LIST_TITLE) for c in range(8)]
        crowd += [film(f"g{c}", f"guest{c}", 1, 900, LIST_TITLE) for c in range(3)] + [film("old", "guest0", 16, 900, LIST_TITLE)]
        for winners in (1, 2):  # one creator with a series, or two creators who both keep winning
            hits = [film(f"w{c}{j}", f"winner{c}", 4 - j, 200_000, LIST_TITLE) for c in range(winners) for j in range(3)]
            found = formats.discover_formats(crowd + hits, now_ts=NOW)["formats"]
            self.assertEqual([(f["creator_count"], f["episode_count"]) for f in found], [(winners, 3 * winners)])
            sat = found[0]["saturation"]
            self.assertEqual((sat["creators"], sat["new_creators"]), (11 + winners, 2))

    def test_consistency_is_not_changed_by_saturation(self):
        def scores(mult):
            with mock.patch.object(saturation, "rank_multiplier", return_value=mult):
                doc = formats.discover_formats(saturated_and_fresh(), now_ts=NOW)
            return {f["format_id"]: (f["consistency_score"], f["opportunity_score"]) for f in doc["formats"]}
        low, high = scores(0.55), scores(1.0)
        self.assertEqual(len(low), 2)
        for fid in low:
            self.assertEqual(low[fid][0], high[fid][0])
            self.assertLess(low[fid][1], high[fid][1])


if __name__ == "__main__":
    unittest.main()
