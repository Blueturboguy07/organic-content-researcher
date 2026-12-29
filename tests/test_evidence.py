"""Fair sample and evidence, rules FR1 to FR3 and EV1 to EV7 of docs/INVARIANTS.md.

Every expected value is worked out here from the text of the rules, on videos that are built by hand.
"""
from __future__ import annotations

try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import copy
import hashlib
import json
import math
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

from hypothesis import assume, given, settings, strategies as st  # noqa: E402
from researcher import db as D, evidence, format_library, format_reader, formats, llm  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=150)
POOL = settings(derandomize=True, deadline=None, max_examples=60)

NOW = 1797940800  # 2026-12-22 12:00:00 UTC
DAY = 86400
FLOOR = 50_000
Z = 1.28
PLATFORMS = ("tiktok", "instagram", "youtube")
NONE = {"key": ""}  # checked, and it follows no format of the library


# ---- videos built by hand (also used by the other modules that need a whole pool)

def structure(key, **kw):
    return {"key": key, "name": f"Format {key}", "hook": "Show both plates at once", "on_screen": "One table, two plates, one person",
            "beats": ["Show the first plate", "Show the second plate", "Taste both"], "payoff": "The better plate is named",
            "test": "Two versions of one thing are compared", **kw}


def film(iid, author, age, views, struct, *, platform="tiktok", original=True, title="My week", **kw):
    """One stored video as load_items_from_db gives it, read from its frames."""
    return {"id": iid, "platform": platform, "url": f"https://www.{platform}.com/v/{iid}", "author": author, "title": title, "text": "",
            "visual": "talking head", "views": views, "likes": 10, "author_followers": 10_000, "duration": 30.0, "extra": {},
            "published_at": None if age is None else NOW - int(age * DAY), "structure": struct,
            "desc": {"visual": "talking head", "is_original_creator": original, "_frames": 4}, **kw}


def group(key, wins, *, platform="tiktok", hit=90_000, miss=20_000, name=None, start=1.0):
    """Videos of one format. `wins`: for each creator (hits, misses). At most five videos each, so all are in the fair sample."""
    out = []
    for c, (hits, misses) in enumerate(wins):
        assert hits + misses <= 5
        for j in range(hits + misses):
            out.append(film(f"{platform}:{key}{c}_{j}", f"{name or key}{c}", start + (j * 2 + c) % 12, hit if j < hits else miss,
                            structure(key) if key else dict(NONE), platform=platform))
    return out


# ---- the rules, written straight from their text

def sha(iid):
    return hashlib.sha256(iid.encode("utf-8")).hexdigest()


def key_of(it):
    return it["platform"], it["author"].replace("@", "").lower()


def age_of(it):
    p = it["published_at"]
    return None if p is None or not math.isfinite(p) or p <= 0 else max(0.0, (NOW - p) / DAY)


def measured(it, days=21):
    v = it["views"]
    number = isinstance(v, (int, float)) and math.isfinite(v) and v > 0
    return number and age_of(it) is not None and age_of(it) <= days


def spec_sample(items, per_creator=5):
    by = {}
    for it in items:
        if measured(it):
            by.setdefault(key_of(it), []).append(it["id"])
    return {i for ids in by.values() for i in sorted(ids, key=sha)[:per_creator]}


def wilson(p, n):
    mid = p + Z * Z / (2 * n)
    return (mid - Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n))) / (1 + Z * Z / n)


def rate(rows, floor=FLOOR):
    """EV2: the mean over creators of hits / checked. rows: (creator, platform, views)."""
    by = {}
    for who, _, views in rows:
        by.setdefault(who, []).append(views >= floor)
    return sum(sum(x) / len(x) for x in by.values()) / len(by)


def spec_checks(rows, base, coverage, floor=FLOOR):
    """EV4: the six conditions by name, and the numbers they stand on. rows: (creator, platform, views)."""
    hits = [r for r in rows if r[2] >= floor]
    p, n = rate(rows, floor), len({r[0] for r in rows})
    pairs = {(r[0], r[1]) for r in rows}
    ordinary = sum(base[plat] for _, plat in pairs) / len(pairs)
    low = wilson(p, n)
    return {
        "checked": len(rows) >= 12, "creators": n >= 5, "hit_creators": len({r[0] for r in hits}) >= 3,
        "misses": len(rows) - len(hits) >= 3, "coverage": all(coverage[r[1]] >= 0.5 for r in hits), "better": low > ordinary,
    }, {"checked": len(rows), "hits": len(hits), "misses": len(rows) - len(hits), "creators": n, "hit_creators": len({r[0] for r in hits}),
        "p": p, "low": low, "ordinary": ordinary}


def spec_pool(items, days, floor=FLOOR):
    """What discover_formats has to count: coverage and ordinary rate for each platform, and the checked rows of each format."""
    sample = spec_sample(items)
    inside = [it for it in items if it["id"] in sample and age_of(it) <= days]
    read = [it for it in inside if it["structure"] is not None]
    row = lambda it: (key_of(it), it["platform"], it["views"])  # noqa: E731
    coverage = {p: sum(it["platform"] == p for it in read) / sum(it["platform"] == p for it in inside) for p in {it["platform"] for it in inside}}
    own = [it for it in read if it["desc"]["is_original_creator"]]
    base = {p: rate([row(it) for it in own if it["platform"] == p], floor) for p in {it["platform"] for it in own}}
    by = {}
    for it in read:
        if it["structure"]["key"]:
            by.setdefault(it["structure"]["key"], []).append(row(it))
    return coverage, base, by


def discover(items, days=14, **kw):
    return formats.discover_formats(items, now_ts=NOW, max_age_days=days, **kw)


def as_rows(rows):
    return [{"creator": who, "platform": plat, "views": views} for who, plat, views in rows]


# ---- generated inputs

AGES = st.one_of(st.sampled_from((0, 3, 7, 14, 20.99, 21, 21.01, 22, -0.5, None)), st.floats(0, 25))
VIEWS = st.one_of(st.sampled_from((1, 49_999, 50_000, 0, -5, None, float("nan"), float("inf"), 0.5)), st.integers(1, 3_000_000))
HANDLES = ("nia", "@nia", "NIA", "@Omar", "omar", "pia", "Pia", "quinn")


def loose_pool(draw, most=45):
    """Videos of a few creators under several spellings, with unknown and old dates and with missing views."""
    out = []
    for i in range(draw(st.integers(0, most))):
        plat = draw(st.sampled_from(PLATFORMS[:2] if i % 3 else PLATFORMS))
        out.append(film(f"{plat}:{draw(st.integers(0, 10**6))}_{i}", draw(st.sampled_from(HANDLES)), draw(AGES), draw(VIEWS), None, platform=plat))
    return out


loose_pools = st.composite(loose_pool)()


SEEDS = st.integers(0, 10**6)


def library_pool(seed):
    """Three library formats, videos that follow none, unread ones and reposts. Some creators have more than five videos."""
    rnd = random.Random(seed)
    items, luck = [], {"a": rnd.choice((0.7, 0.8, 0.9)), "b": rnd.choice((0.1, 0.6, 1.0)), "c": 0.6, "": 0.1, None: 0.5}
    unread = rnd.choice((0.0, 0.0, 0.1, 0.45, 0.6))
    for c in range(rnd.randint(3, 26)):
        plat, main = rnd.choice(PLATFORMS), rnd.choice(("a", "a", "a", "b", "c", "", "", ""))
        for j in range(rnd.choice((1, 2, 3, 4, 5, 8, 11))):
            what = None if rnd.random() < unread else rnd.choice((main, main, main, "a", ""))
            views = rnd.choice((50_000, 90_000, 400_000)) if rnd.random() < luck[what] else rnd.choice((49_999, 30_000, 41_000))
            it = film(f"{plat}:{c}_{j}_{rnd.random()}", rnd.choice((f"maker{c}", f"@Maker{c}")), rnd.choice((rnd.uniform(0, 14), rnd.uniform(0, 23))),
                      views, None if what is None else structure(what) if what else dict(NONE), platform=plat)
            if what == "" and rnd.random() < 0.2:
                it["desc"]["is_original_creator"] = False  # a repost was read, and it says nothing about ordinary videos
            items.append(it)
    return items


class FairSample(unittest.TestCase):
    @PURE
    @given(items=loose_pools, seed=st.integers(0, 10_000), per=st.sampled_from((1, 2, 5)))
    def test_FR1_fair_sample(self, items, seed, per):
        want = spec_sample(items)
        self.assertEqual(evidence.fair_sample(items, NOW), want)
        self.assertEqual(evidence.fair_sample(items, NOW, per_creator=per), spec_sample(items, per))
        rnd = random.Random(seed)
        other = [dict(it, views=rnd.choice((1, 49_999, 50_000, 7_000_000)) if measured(it) else it["views"], likes=rnd.random()) for it in items]
        rnd.shuffle(other)
        self.assertEqual(evidence.fair_sample(other, NOW), want)

    def test_a_busy_creator_gives_five_and_the_same_handle_elsewhere_gives_five_more(self):
        items = [film(f"{p}:{i}", name, 1 + i, 10 ** (i % 7), None, platform=p)
                 for p, name in (("tiktok", "Nia"), ("tiktok", "@nia"), ("instagram", "nia")) for i in range(9 if name == "Nia" else 4)]
        items = [dict(it, id=f"{it['id']}{it['author']}") for it in items]
        got = evidence.fair_sample(items, NOW)
        self.assertEqual({p: sum(i.startswith(p) for i in got) for p in ("tiktok", "instagram")}, {"tiktok": 5, "instagram": 4})

    @PURE
    @given(data=st.data(), title=st.sampled_from(("Pasta in one pan", "My first marathon")), duration=st.sampled_from((None, 8, 31.5)),
           n=st.integers(1, 4), line=st.integers(1, 300))
    def test_FR2_blind_reader(self, data, title, duration, n, line):
        """The whole request is compared, pictures too, while everything about the success and the owner of the video changes."""
        number = st.one_of(st.none(), st.integers(0, 10**9))
        seen, other = [], []
        for i in range(n):
            it = film(f"tiktok:{i}", "nia", 3, 100, None, title=f"{title} {i}", duration=duration, text="Salt first")
            pic = b"\xff\xd8 picture %d" % i
            changed = {k: data.draw(number) for k in ("views", "likes", "comments", "shares", "saves", "author_followers")}
            changed |= {"author": data.draw(st.sampled_from(("omar", "@Zoe", "", "MrBeast"))), "numbers": {"outlier": data.draw(number), "views": data.draw(number)},
                        "id": f"tiktok:x{i}", "url": f"https://www.tiktok.com/@zoe/video/{i}", "published_at": NOW - DAY * (i + 1), "extra": {"play_count": 9_000_000},
                        "structure": structure("a"), "niches": ["money"]}
            seen.append((it, pic))
            other.append((dict(it, **changed), pic))
        got = json.dumps(format_reader.request(copy.deepcopy(seen)))
        self.assertEqual(json.dumps(format_reader.request(copy.deepcopy(other))), got)
        for i in range(n):  # and it is not blind for the video itself
            self.assertIn(f"{title} {i}", got)
        swapped = [(it, b"another picture") for it, _ in seen]
        self.assertNotEqual(json.dumps(format_reader.request(swapped)), got)

        reading = {"visual": "talking head", "is_original_creator": True, "what_happens": "She salts the water",
                   "format": {"name": "One pan, one rule", "hook": "The pan is empty", "on_screen": "Hands and a pan",
                              "beats": ["Salt the water", "Add the pasta"], "payoff": "A full plate"}}
        loud = {**reading, **{k: data.draw(number) for k in ("views", "likes", "author_followers")}, "author": "MrBeast", "id": "tiktok:9", "item_id": "tiktok:9"}
        for what in (False, True):
            text = format_library.reading_line(line, copy.deepcopy(reading), what)
            self.assertEqual(format_library.reading_line(line, copy.deepcopy(loud), what), text)
            for part in ("talking head", "One pan, one rule", "The pan is empty", "Hands and a pan", "Salt the water", "Add the pasta", "A full plate"):
                self.assertIn(part, text)
            self.assertEqual("She salts the water" in text, what)

    def test_FR3_reading_order(self):
        seen = Counter()
        order = {"instagram": 0, "tiktok": 1, "youtube": 2}  # every other platform comes after these

        @PURE
        @given(items=loose_pools, floor=st.sampled_from((1_000, 50_000)), skip=st.sets(st.integers(0, 44), max_size=12),
               seed=st.integers(0, 9999))
        def reading_order(items, floor, skip, seed):
            rnd = random.Random(seed)
            moved = rnd.choice((0.0, 0.3))  # in some pools a part of the videos is on a fourth and fifth platform
            items = [dict(it, platform=rnd.choice(("facebook", "x"))) if rnd.random() < moved else it for it in items]
            done = {it["id"] for i, it in enumerate(items) if i in skip}
            for p in rnd.sample(PLATFORMS, rnd.choice((0, 1, 2, 3))):  # creators with more videos than F takes
                items += [film(f"{p}:busy{j}_{rnd.random()}", "busy", rnd.uniform(0, 20), rnd.choice((900, 60_000, 90_000)),
                               None, platform=p) for j in range(rnd.randint(6, 11))]
            sample = spec_sample(items)  # of all videos: a video that was read keeps its place
            by = {it["id"]: it for it in items}
            got = [it["id"] for it in format_reader.queue(items, NOW, max_age_days=21, min_views=floor, done=done)]
            self.assertEqual(sorted(got), sorted(i for i, it in by.items() if measured(it) and i not in done and (i in sample or it["views"] >= floor)))
            fair = [i for i in got if i in sample]
            place = lambda i: (order.get(by[i]["platform"], 3), i not in sample)  # noqa: E731
            self.assertEqual([place(i) for i in got], sorted(place(i) for i in got))
            for p in {by[i]["platform"] for i in fair}:  # inside F of one platform only sha256(id) decides
                mine = [i for i in fair if by[i]["platform"] == p]
                self.assertEqual(mine, sorted(mine, key=sha))
            other = [dict(it, views=rnd.choice((3, 60_000, 9_000_000)) if measured(it) else it["views"]) for it in items]
            rnd.shuffle(other)
            again = [it["id"] for it in format_reader.queue(other, NOW, max_age_days=21, min_views=floor, done=done)]
            self.assertEqual([i for i in again if i in sample], fair)
            self.assertEqual([place(i) for i in again], sorted(place(i) for i in again))

            plats = [by[i]["platform"] for i in got]
            for p in order:
                seen[p] += p in plats
            seen["another platform"] += any(p not in order for p in plats)
            seen["all three in one queue"] += set(order) <= set(plats)
            outside = [i for i in got if i not in sample]
            seen["a hit outside F"] += bool(outside)
            # where "all of F first over all platforms" and "F first inside one platform" differ
            seen["an outside hit before F of a later platform"] += any(place(a)[0] < place(b)[0] for a in outside for b in fair)
            seen["an outside hit after F of its platform"] += any(by[a]["platform"] == by[b]["platform"] for a in outside for b in fair)

        reading_order()
        for case, least in (("instagram", 60), ("tiktok", 60), ("youtube", 40), ("another platform", 20),
                            ("all three in one queue", 30), ("a hit outside F", 20),
                            ("an outside hit before F of a later platform", 10),
                            ("an outside hit after F of its platform", 15)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_a_hit_outside_the_five_is_read_from_the_floor_on(self):
        five = sorted((f"tiktok:{i}" for i in range(5)), key=sha)
        out = unlucky_ids("tiktok:more", five, 3)
        items = [film(i, "nia", 2, 10, None) for i in five] + [film(i, "nia", 2, v, None) for i, v in zip(out, (50_000, 49_999, 50_001))]
        for kw, floor in (({}, 50_000), ({"min_views": 50_001}, 50_001)):  # 50K is the default
            got = [it["id"] for it in format_reader.queue(items, NOW, **kw)]
            self.assertEqual(got[:5], five)
            self.assertEqual(sorted(got[5:]), sorted(i for i, v in zip(out, (50_000, 49_999, 50_001)) if v >= floor))


# One way to break each condition of EV4, exactly at its edge: (counts that pass, counts that fail). A creator is (hits, misses).
EDGES = {
    "checked": ([(2, 1), (2, 1), (2, 1), (1, 0), (1, 1)], [(2, 1), (2, 1), (2, 1), (1, 0), (1, 0)]),
    "creators": ([(2, 1), (2, 1), (2, 1), (2, 1), (1, 0)], [(2, 1), (2, 1), (2, 1), (3, 1)]),
    "hit_creators": ([(2, 1), (2, 1), (1, 1), (0, 2), (0, 2)], [(2, 1), (3, 1), (0, 1), (0, 2), (0, 2)]),
    "misses": ([(3, 1), (3, 1), (3, 1), (2, 0), (2, 0)], [(3, 1), (3, 1), (3, 0), (2, 0), (2, 0)]),
}


def rows_of(counts, plats, hit=FLOOR, miss=FLOOR - 1):
    return [(f"maker{c}", plats[c % len(plats)], hit if j < h else miss) for c, (h, m) in enumerate(counts) for j in range(h + m)]


class Evidence(unittest.TestCase):
    @PURE
    @given(rows=st.lists(st.tuples(st.integers(0, 12).map(lambda i: f"maker{i}"), st.sampled_from(PLATFORMS),
                                   st.sampled_from((1, 49_999, 50_000, 900_000))), min_size=1, max_size=60),
           floor=st.sampled_from((50_000, 100_000)))
    def test_EV2_creator_rate(self, rows, floor):
        p, n = rate(rows, floor), len({r[0] for r in rows})
        self.assertAlmostEqual(evidence.creator_rate(as_rows(rows), floor), p, places=9)
        self.assertAlmostEqual(evidence.wilson_low(p, n), wilson(p, n), places=9)
        got = evidence.assess(as_rows(rows), min_views=floor, base=dict.fromkeys(PLATFORMS, 0.2), coverage=dict.fromkeys(PLATFORMS, 1.0))
        self.assertAlmostEqual(got["creator_hit_rate"], p, delta=0.000051)
        self.assertAlmostEqual(got["low"], max(0.0, wilson(p, n)), delta=0.000051)
        self.assertTrue(0 <= got["low"] <= got["creator_hit_rate"] <= 1)
        self.assertAlmostEqual(got["hit_rate"], sum(r[2] >= floor for r in rows) / len(rows), delta=0.000051)
        for k in ("creator_hit_rate", "low", "hit_rate", "ordinary_rate", "coverage"):  # the contract: 4 decimals
            self.assertEqual(got[k], round(got[k], 4), k)

    def test_wilson_by_hand(self):
        # p = 0.5, n = 4, z = 1.28: (0.5 + 0.2048 - 1.28 x sqrt(0.0625 + 0.0256)) / 1.4096 = (0.7048 - 0.37992) / 1.4096
        self.assertAlmostEqual(evidence.wilson_low(0.5, 4), 0.23047, delta=0.0001)
        self.assertEqual(evidence.wilson_low(0.5, 0), 0)
        # Ten videos of one creator are one opinion
        rows = as_rows([("a", "tiktok", 90_000)] * 10 + [("b", "tiktok", 5)])
        self.assertAlmostEqual(evidence.creator_rate(rows, FLOOR), 0.5, places=9)

    @PURE
    @given(rows=st.lists(st.tuples(st.integers(0, 9), st.sampled_from(PLATFORMS), st.sampled_from((1, 49_999, 50_000, 900_000))), min_size=1, max_size=50),
           mine=st.integers(1, 50))
    def test_EV3_ordinary(self, rows, mine):
        """Rates of three platforms, then one format that uses them in another mix. A creator may be on two platforms."""
        rows = [(f"maker{c}", p, v) for c, p, v in rows]
        want = {p: rate([r for r in rows if r[1] == p]) for p in {r[1] for r in rows}}
        got = evidence.base_rates(as_rows(rows), FLOOR)
        self.assertEqual(set(got), set(want))
        for p, val in want.items():
            self.assertAlmostEqual(got[p], val, places=9)
        some = rows[:mine]
        pairs = {(c, p) for c, p, _ in some}
        ev = evidence.assess(as_rows(some), min_views=FLOOR, base=want, coverage=dict.fromkeys(want, 1.0))
        self.assertAlmostEqual(ev["ordinary_rate"], sum(want[p] for _, p in pairs) / len(pairs), delta=0.000051)

    @PURE
    @given(broken=st.sampled_from(sorted(EDGES) + ["coverage", "better"]), plats=st.permutations(PLATFORMS).map(lambda p: p[:2]), seed=st.integers(0, 9999),
           more=st.integers(0, 6), idle=st.booleans())
    def test_EV4_proven(self, broken, plats, seed, more, idle):
        """One condition fails at a time, at its edge, and the nearest input on the other side of that edge is proven."""
        rnd = random.Random(seed)
        good, bad = EDGES.get(broken, ([(2, 1)] * (5 + more),) * 2)
        good, bad = rows_of(good, plats), rows_of(bad, plats)
        used = dict.fromkeys(plats, 0.5)
        cover, base = (dict(used), dict(used)), (dict.fromkeys(plats, 0.0), dict.fromkeys(plats, 0.0))
        if broken == "coverage":
            cover[1][rnd.choice(plats)] = rnd.choice((0.4999, 0.0, 0.25))
        elif broken == "better":
            low = wilson(rate(good), len({r[0] for r in good}))
            base = dict.fromkeys(plats, low - 1e-6), dict.fromkeys(plats, low + 1e-6)
        if idle:  # a platform where the format has no hit needs no coverage
            third = next(p for p in PLATFORMS if p not in plats)
            if broken in ("coverage", "hit_creators"):
                good, bad = good + [("extra", third, 10)], bad + [("extra", third, 10)]
                for c, b in zip(cover, base):
                    c[third], b[third] = 0.01, 0.0
        for rows, cov, ordinary, fails in ((good, cover[0], base[0], set()), (bad, cover[1], base[1], {broken})):
            checks, _ = spec_checks(rows, ordinary, cov)
            self.assertEqual({k for k, ok in checks.items() if not ok}, fails)  # the generator does what it says
            rnd.shuffle(rows)
            got = evidence.assess(as_rows(rows), min_views=FLOOR, base=ordinary, coverage=cov)
            self.assertEqual(got["status"], "unproven" if fails else "proven", (broken, got))
            self.assertEqual(bool(got["reasons"]), bool(fails), got)
            self.assertTrue(all(isinstance(r, str) and r.strip() for r in got["reasons"]))
            if fails and broken in EDGES:  # the reason names the count that was found and the one that is needed
                self.assertEqual(len(got["reasons"]), 1)
                found = {"checked": 11, "creators": 4, "hit_creators": 2, "misses": 2}[broken]
                needed = {"checked": 12, "creators": 5, "hit_creators": 3, "misses": 3}[broken]
                self.assertEqual({int(x) for x in re.findall(r"\d+", got["reasons"][0])}, {found, needed}, got["reasons"])

    def test_EV4_as_good_as_ordinary_is_not_better(self):
        rows = [(f"maker{c}", "tiktok", 90_000 if j == 0 else 5) for c in range(8) for j in range(2)]  # every rate is 0.5 exactly
        same = evidence.wilson_low(0.5, 8)
        for base, status in ((same, "unproven"), (math.nextafter(same, 1), "unproven"), (same - 1e-9, "proven")):
            self.assertEqual(evidence.assess(as_rows(rows), min_views=FLOOR, base={"tiktok": base}, coverage={"tiktok": 1.0})["status"], status)

    def test_EV4_any_mix(self):
        """Free inputs around the edges. Both answers and every single reason to fail have to turn up."""
        rnd, seen = random.Random(20261222), {"proven": 0, "unproven": 0}
        alone = dict.fromkeys(("checked", "creators", "hit_creators", "misses", "coverage", "better"), 0)
        for _ in range(4000):
            plats = rnd.sample(PLATFORMS, rnd.randint(1, 3))
            rows = []
            for c in range(rnd.randint(3, 9)):
                luck, plat = rnd.choice((0.0, 0.5, 0.9, 0.95)), rnd.choice(plats)
                rows += [(f"maker{c}", plat, rnd.choice((50_000, 70_000)) if rnd.random() < luck else rnd.choice((1, 49_999))) for _ in range(rnd.randint(1, 5))]
            base = {p: rnd.choice((0.0, 0.05, 0.2, 0.4)) for p in plats}
            cover = {p: rnd.choice((0.49, 0.5, 0.51, 0.8, 1.0)) for p in plats}
            checks, num = spec_checks(rows, base, cover)
            if abs(num["low"] - num["ordinary"]) < 1e-9:
                continue
            got = evidence.assess(as_rows(rows), min_views=FLOOR, base=base, coverage=cover)
            want = "proven" if all(checks.values()) else "unproven"
            self.assertEqual((got["status"], bool(got["reasons"])), (want, want == "unproven"), (checks, got))
            for k in ("checked", "hits", "misses", "creators", "hit_creators"):
                self.assertEqual(got[k], num[k], k)
            seen[want] += 1
            fails = [k for k, ok in checks.items() if not ok]
            if len(fails) == 1:
                alone[fails[0]] += 1
        self.assertGreater(min(seen.values()), 200, seen)
        self.assertGreater(min(alone.values()), 5, alone)


def unlucky_ids(prefix, taken, n):
    """n ids whose hash is above every hash in `taken`, so they stay outside the five of their creator."""
    top, out, i = max(map(sha, taken)), [], 0
    while len(out) < n:
        if sha(f"{prefix}{i}") > top:
            out.append(f"{prefix}{i}")
        i += 1
    return out


class EvidenceInDiscovery(unittest.TestCase):
    def compare(self, doc, items, days, floor=FLOOR):
        """Every count and rate in the document against the rules. Returns the formats that were looked at."""
        coverage, base, by = spec_pool(items, days, floor)
        for name, want, near in (("coverage", coverage, 0.00051), ("ordinary_hit_rate", base, 0.000051)):
            self.assertEqual(set(doc[name]), set(want), name)
            for p, val in want.items():
                self.assertAlmostEqual(doc[name][p], val, delta=near, msg=(name, p))
        shown = {f["format_key"]: f for f in doc["formats"]}
        listed = {f["format_key"]: f for f in doc["also_checked"]}
        self.assertEqual(sorted(list(shown) + list(listed)), sorted("structure|" + k for k in by))
        for key, rows in by.items():
            checks, num = spec_checks(rows, base, coverage, floor)
            f = shown.get("structure|" + key)
            got = f["evidence"] if f else listed["structure|" + key]
            for k in ("checked", "hits", "creators", "hit_creators"):
                self.assertEqual(got[k], num[k], (key, k))
            if f:
                self.assertEqual(got["misses"], num["checked"] - num["hits"])
                for k, want in (("creator_hit_rate", num["p"]), ("low", num["low"]), ("ordinary_rate", num["ordinary"])):
                    self.assertAlmostEqual(got[k], want, delta=0.000051, msg=(key, k))
                if abs(num["low"] - num["ordinary"]) > 1e-9:
                    self.assertEqual(got["status"], "proven" if all(checks.values()) else "unproven", (key, checks))
        return shown

    @POOL
    @given(seed=SEEDS, days=st.sampled_from((3, 7, 14, 21)), floor=st.sampled_from((50_000, 60_000)))
    def test_EV1_counts(self, seed, days, floor):
        """Busy creators have hits outside their five. The five are fixed over 21 days, also when the page shows fewer."""
        items = library_pool(seed)
        assume(any(it["structure"] is not None for it in items))
        self.compare(discover(items, days, min_views=floor), items, days, floor)

    def test_the_random_pools_hold_every_kind_of_case(self):
        """Otherwise the two properties that use them would prove nothing."""
        seen = dict.fromkeys(("proven", "unproven", "also", "hit outside the five", "read share below half"), 0)
        for seed in range(60):
            items = library_pool(seed)
            sample = spec_sample(items)
            doc = discover(items)
            for f in doc["formats"]:
                seen[f["evidence"]["status"]] += 1
            seen["also"] += len(doc["also_checked"])
            seen["hit outside the five"] += any(it["structure"] and it["structure"]["key"] and measured(it, 14) and it["views"] >= FLOOR and it["id"] not in sample for it in items)
            seen["read share below half"] += min(doc["coverage"].values(), default=1) < 0.5
        self.assertGreaterEqual(min(seen.values()), 8, seen)

    def test_EV1_hits_outside_the_sample_never_count(self):
        """Six creators with two hits and a miss in the sample, two of them old. Then forty more hits that are outside of it."""
        items = []
        for c in range(6):
            ids = sorted((f"tiktok:{c}_{j}" for j in range(5)), key=sha)
            items += [film(i, f"maker{c}", age, views, structure("a"))
                      for i, age, views in zip(ids, (16, 17, 2, 3, 4), (90_000, 90_000, 90_000, 90_000, 9_000))]
            items += [film(i, f"maker{c}", 1, 800_000, structure("a")) for i in unlucky_ids(f"tiktok:more{c}_", ids, 7)]
        for days, checked, hits in ((14, 18, 12), (21, 30, 24)):
            ev = discover(items, days)["formats"][0]["evidence"]
            self.assertEqual((ev["checked"], ev["hits"], ev["misses"]), (checked, hits, 6), days)

    @POOL
    @given(seed=SEEDS, days=st.sampled_from((7, 14, 21)), legacy=st.booleans())
    def test_EV5_unproven_is_not_ranked(self, seed, days, legacy):
        items = library_pool(seed)
        if legacy:  # a store that nobody read for structures: the older formats obey the same rule
            items = [dict(it, structure=None, title="3 mistakes killing your savings" if i % 3 else "How to set up a home studio tutorial")
                     for i, it in enumerate(items)]
        doc = discover(items, days)
        order = [f["evidence"]["status"] for f in doc["formats"]]
        self.assertEqual(order, sorted(order))  # "proven" sorts before "unproven"
        for f in doc["formats"]:
            unproven = f["evidence"]["status"] == "unproven"
            self.assertEqual((f["opportunity_score"] is None, f["saturation"]["level"] == "unproven"), (unproven, unproven))
            self.assertEqual(bool(f["evidence"]["reasons"]), unproven)
        self.assertEqual((doc["stats"]["proven"], doc["stats"]["unproven"]), (order.count("proven"), order.count("unproven")))
        self.assertEqual(sum(doc["stats"]["saturation_levels"].values()), order.count("proven"))

    def test_EV5_all_three_kinds_come_out_of_one_pool(self):
        """a is proven, b has only hits so nobody knows, c fails the older gates, and most other videos miss."""
        items = group("a", [(3, 1)] * 6) + group("b", [(3, 0)] * 6) + group("c", [(1, 3)] * 6) + group("", [(0, 5)] * 12, name="other")
        for shuffled in (items, items[::-1]):
            doc = discover(shuffled)
            self.assertEqual([(f["format_key"], f["evidence"]["status"]) for f in doc["formats"]], [("structure|a", "proven"), ("structure|b", "unproven")])
            self.assertEqual([f["format_key"] for f in doc["also_checked"]], ["structure|c"])
            best, unknown = doc["formats"]
            self.assertIsInstance(best["opportunity_score"], float)
            self.assertIn(best["saturation"]["level"], ("emerging", "active", "crowded", "saturated"))
            self.assertIsNone(unknown["opportunity_score"])
            self.assertRegex(" ".join(unknown["evidence"]["reasons"]), r"miss")

    @POOL
    @given(wins=st.lists(st.tuples(st.integers(1, 5), st.integers(0, 4)).filter(lambda x: x[0] + x[1] <= 5), min_size=2, max_size=8), extra=st.integers(1, 9),
           quiet=st.integers(0, 8), days=st.sampled_from((14, 21)))
    def test_EV6_hit_rate_is_of_the_checked(self, wins, extra, quiet, days):
        """The same pool with and without hits outside the fair sample. No count and no rate moves."""
        hits, checked = sum(h for h, _ in wins), sum(h + m for h, m in wins)
        assume(hits >= 3 and hits >= 0.6 * checked)
        full = [(h, 5 - h) for h, _ in wins[:1]] + wins[1:]  # the first creator has five videos in the sample
        hits, checked = sum(h for h, _ in full), sum(h + m for h, m in full)
        assume(hits >= 3 and hits >= 0.6 * checked)
        pool = group("a", full) + group("", [(0, 5)] * quiet, name="other")
        first = [it["id"] for it in pool if it["author"] == "a0"]
        more = [film(i, "a0", 0.5, 3_000_000, structure("a")) for i in unlucky_ids("tiktok:more", first, extra)]
        docs = [discover(pool, days), discover(pool + more, days)]
        for doc in docs:
            self.compare(doc, pool, days)
            f, = doc["formats"]
            self.assertEqual((f["episode_count"], f["winning_episodes_50k"]), (checked, hits))
            self.assertAlmostEqual(f["hit_rate_50k"], hits / checked, delta=0.000051)
        plain, rich = (d["formats"][0] for d in docs)
        for k in ("evidence", "creator_count", "median_views", "p25_views", "p75_views", "consistency_score", "repeatability_mode"):
            self.assertEqual(rich[k], plain[k], k)
        self.assertEqual(docs[0]["coverage"], docs[1]["coverage"])
        self.assertEqual(docs[0]["ordinary_hit_rate"], docs[1]["ordinary_hit_rate"])
        self.assertTrue({x["id"] for x in rich["examples"]} & {it["id"] for it in more})  # they may be examples, and here they are


    @POOL
    @given(seed=SEEDS, days=st.sampled_from((14, 21)), floor=st.sampled_from((50_000, 60_000)))
    def test_EV7_typical_hit(self, seed, days, floor):
        """The middle of the counted hits. Misses, hits older than the window and hits outside the five of a creator do not move it."""
        rnd = random.Random(seed)
        items = []
        for key in "ab":
            for c in range(rnd.randint(4, 8)):
                hits = rnd.randint(1, 5)
                mine = group(key, [(hits, rnd.randint(0, min(1, 5 - hits)))], name=f"{key}{c}_", start=rnd.uniform(0, 3))
                for it in mine:
                    it["id"] += f"_{c}_{rnd.randint(0, 10**6)}"
                    good = it["views"] >= FLOOR
                    it["views"] = rnd.choice((floor, floor + 1, round(floor * 10 ** rnd.uniform(0, 2)), round(floor * 10 ** rnd.uniform(0, 2)))) if good else rnd.choice((floor - 1, rnd.randint(1, floor - 1)))
                    if rnd.random() < 0.15:
                        it["published_at"] = NOW - int(rnd.uniform(14.1, 20.9) * DAY)
                items += mine
                if len(mine) == 5:
                    more = unlucky_ids(f"tiktok:{key}{c}more", [it["id"] for it in mine], rnd.randint(1, 6))
                    items += [film(i, mine[0]["author"], 0.5, rnd.choice((floor, 90_000_000)), structure(key)) for i in more]
        items += group("", [(0, 5)] * 3, name="other")
        sample = spec_sample(items)
        doc = discover(items, days, min_views=floor)
        assume(doc["formats"])
        for f in doc["formats"]:
            hits = sorted(it["views"] for it in items if it["id"] in sample and age_of(it) <= days and it["views"] >= floor and "structure|" + it["structure"]["key"] == f["format_key"])
            n = len(hits)
            middle = hits[n // 2] if n % 2 else (hits[n // 2 - 1] + hits[n // 2]) / 2
            self.assertEqual(f["evidence"]["hits"], n)
            self.assertAlmostEqual(f["median_hit_views"], middle, delta=0.5)  # a whole number of views is exact enough

    def test_EV7_by_hand(self):
        """Hits of 50,000 to 400,000, misses far below them, and forty loud hits outside of the five."""
        for views, want in (((50_000, 70_000, 100_000, 400_000), 85_000), ((50_000, 70_000, 100_000, 300_000, 400_000), 100_000)):
            pool = group("a", [(1, 4)] + [(1, 0)] * (len(views) - 1))
            for it, v in zip([it for it in pool if it["views"] >= FLOOR], views):
                it["views"] = v
            loud = [film(i, "a0", 0.5, 9_000_000, structure("a")) for i in unlucky_ids("tiktok:more", [it["id"] for it in pool if it["author"] == "a0"], 40)]
            for items in (pool, pool + loud):
                f, = discover(items)["formats"]
                self.assertEqual((f["evidence"]["hits"], f["median_hit_views"]), (len(views), want))

    @POOL
    @given(seed=SEEDS)
    def test_EV3_a_store_without_a_library_counts_every_video_with_frames(self, seed):
        """Before any structure is known, checked means that the frames were read, also when the words name no format."""
        rnd = random.Random(seed)
        items = []
        for c in range(rnd.randint(4, 14)):
            plat = rnd.choice(PLATFORMS[:2])
            for j in range(rnd.randint(1, 5)):
                it = film(f"{plat}:{c}_{j}", f"maker{c}", rnd.uniform(0, 13), rnd.choice((90_000, 50_000, 900, 49_999)), None, platform=plat,
                          title=rnd.choice(("3 mistakes killing your savings", "Wait for it")))
                if it["title"] == "Wait for it":  # hands at work without a topic: by rule F1 it has no format
                    it["visual"] = it["desc"]["visual"] = "demonstration or workout"
                if rnd.random() < 0.4:
                    it.update(desc=None, visual=None, title="Wait for it")
                items.append(it)
        doc = discover(items)
        for p in {it["platform"] for it in items}:
            mine = [it for it in items if it["platform"] == p]
            read = [(key_of(it), p, it["views"]) for it in mine if it["desc"]]
            self.assertAlmostEqual(doc["coverage"][p], len(read) / len(mine), delta=0.00051)
            self.assertEqual(p in doc["ordinary_hit_rate"], bool(read))
            if read:
                self.assertAlmostEqual(doc["ordinary_hit_rate"][p], rate(read), delta=0.000051)

    def test_EV6_a_hit_outside_the_sample_starts_at_the_floor(self):
        """Exactly min_views is a hit, also outside the five. One view less is not."""
        pool = group("a", [(1, 4), (2, 0), (2, 0)])
        out = unlucky_ids("tiktok:more", [it["id"] for it in pool if it["author"] == "a0"], 3)
        for floor in (50_000, 60_000):
            extra = [film(i, "a0", 0.5, v, structure("a")) for i, v in zip(out, (floor, floor - 1, floor + 1))]
            f, = discover(pool + extra, min_views=floor)["formats"]
            self.assertEqual({x["id"] for x in f["examples"]} & set(out), {out[0], out[2]}, floor)
            self.assertEqual((f["evidence"]["hits"], f["evidence"]["checked"]), (5, 9))


def seed_store(db, items):
    """Items, numbers and frame descriptions of hand-built videos, without any reading."""
    for it in items:
        D.upsert_item(db, 1, {**{k: it[k] for k in ("id", "platform", "url", "title", "text", "author", "author_followers", "published_at", "duration", "extra")},
                              "kind": "video", "metrics": {"views": it["views"], "likes": it["likes"]}, "fetched_at": NOW})
        db.execute("INSERT OR REPLACE INTO descriptions VALUES(?,?,?,?,?)", (it["id"], json.dumps({k: v for k, v in it["desc"].items() if k != "_frames"}), "m", 4, NOW))
    db.commit()


def reading_of(it):
    """What the reader model would say about a hand-built video."""
    s = it["structure"]
    named = {k: s[k] for k in ("name", "hook", "on_screen", "beats", "payoff")} if s["key"] else {"name": "Loose moment", "hook": "Nothing", "on_screen": "A street", "beats": ["Walk", "Stop"], "payoff": "None"}
    return {"visual": "talking head", "is_original_creator": it["desc"]["is_original_creator"], "what_happens": "Somebody films something", "format": named, "_frames": 4}


LABELS = {  # label -> values that an older description and a reading can hold. Empty ones are answers too.
    "visual": ("talking head", "animation", "demonstration or workout", None), "is_original_creator": (True, False), "speaker_on_camera": (True, False, None),
    "topic": ("pasta", "running", ""), "what_happens": ("She cooks", "He runs", ""), "onscreen_text": ([], ["Day 1"], ["Salt", "Oil"]),
    "edit": ({"caption_style": "none"}, {"caption_style": "word_by_word", "overlays": ["b_roll_cutaway"]}, {}), "old_only": ("kept", 0), "new_only": (3, False),
}


class OneReader(unittest.TestCase):
    def test_FR4_one_reader(self):
        """Each store holds videos with an older description, a reading, both or none. The answer is put together here label by label."""
        met = Counter()

        @settings(derandomize=True, deadline=None, max_examples=40)
        @given(seed=SEEDS)
        def check(seed):
            rnd = random.Random(seed)

            def labels(never):
                return {k: copy.deepcopy(rnd.choice(v)) for k, v in LABELS.items() if k != never and rnd.random() < 0.6}

            want, older = {}, {}
            with tempfile.TemporaryDirectory() as td, mock.patch.object(D, "DB_PATH", os.path.join(td, "store.sqlite")):
                db = D.connect()
                try:
                    items = [film(f"tiktok:{i}", f"maker{i}", 1 + i, 90_000, None) for i in range(12)]
                    seed_store(db, items)
                    db.execute("DELETE FROM descriptions")
                    for it in items:
                        i, o, r = it["id"], None, None
                        if rnd.random() < 0.75:
                            frames = rnd.choice((0, 1, 4, 6))
                            data = labels("new_only")
                            db.execute("INSERT INTO descriptions VALUES(?,?,?,?,?)", (i, json.dumps(data), "older", frames, NOW - 9))
                            o = {**data, "_frames": frames}
                        if rnd.random() < 0.75:
                            r = {**labels("old_only"), "_frames": rnd.choice((0, 1, 4, 4))}
                            db.execute("INSERT INTO format_readings VALUES(?,?,?,?)", (i, json.dumps(r), "reader", NOW))
                        seen = r is not None and r["_frames"] >= 1
                        want[i], older[i] = (r if seen else None), o
                        met["both" if seen and o else "reading" if seen else "blind reading" if r and o else "older" if o else "nothing"] += 1
                        met["conflict"] += bool(seen and o and any(k in o and o[k] != r[k] for k in r if k != "_frames"))
                        met["empty answer wins"] += bool(seen and o and any(not r[k] and o.get(k) for k in r))
                    db.commit()

                    def stored():
                        return [[tuple(x) for x in db.execute(f"SELECT * FROM {t} ORDER BY item_id")] for t in ("descriptions", "format_readings")]
                    before = stored()
                    got = {it["id"]: it["desc"] for it in formats.load_items_from_db(db)}
                    self.assertEqual(stored(), before)
                    self.assertFalse(db.in_transaction)  # and nothing waits to be written
                finally:
                    db.close()
            self.assertEqual(set(got), set(want))
            for i, r in want.items():
                o = older[i]
                if r is None:
                    self.assertEqual(got[i], o)
                elif o is None:
                    self.assertEqual(got[i], r)
                elif not o["_frames"]:  # it saw nothing, so it fills nothing
                    self.assertEqual(got[i], r)
                    met["guess kept out"] += any(k not in r for k in o)
                else:
                    self.assertEqual(got[i], {k: r[k] if k in r else o[k] for k in {*r, *o}})

        check()
        for kind in ("both", "reading", "blind reading", "older", "nothing", "conflict", "empty answer wins", "guess kept out"):
            self.assertGreaterEqual(met[kind], 10, met)


class EvidenceThroughTheStore(unittest.TestCase):
    def test_readings_library_and_assignments_give_the_same_numbers(self):
        """Read, build and assign with a scripted model, then count. The answer is that of the rules on the hand-built pool."""
        pool = group("a", [(3, 1)] * 6) + group("b", [(3, 0)] * 6, platform="instagram") + group("", [(0, 5)] * 8, name="other") + group("", [(0, 4)] * 3, name="gram", platform="instagram")
        unread = [film(f"tiktok:un{c}_{j}", f"quiet{c}", 2 + j, 90_000, None) for c in range(3) for j in range(2)]
        prompts = []

        def model(stage, content, *a, **kw):
            text = content if isinstance(content, str) else json.dumps(content)
            prompts.append(text)
            lines = [x.split(" | ") for x in text.splitlines() if x.split(" | ")[0].isdigit()]
            if '"key": "a key' in text:
                keys = {k: next(x.split(":")[0].strip(" -") for x in text.splitlines() if f": Format {k}" in x) for k in "ab"}
                return json.dumps([{"v": int(x[0]), "key": keys.get(x[2][-1] if x[2].startswith("Format ") else "", "none")} for x in lines])
            found = [{**structure(k), "lines": [int(x[0]) for x in lines if x[2] == f"Format {k}"]} for k in "ab"]
            return json.dumps([{k: v for k, v in f.items() if k != "key"} for f in found])

        with tempfile.TemporaryDirectory() as td, mock.patch.object(D, "DB_PATH", os.path.join(td, "store.sqlite")), \
                mock.patch.object(llm, "chat", side_effect=model):
            db = D.connect()
            self.addCleanup(db.close)
            seed_store(db, pool + unread)
            self.assertEqual(format_reader.save(db, {it["id"]: reading_of(it) for it in pool}, "test"), len(pool))
            self.assertEqual({e["name"] for e in format_library.build(db, log=lambda *a: None)}, {"Format a", "Format b"})
            format_library.assign(db, log=lambda *a: None)
            items = formats.load_items_from_db(db)
            db.commit()
        by = {it["id"]: it for it in items}
        self.assertEqual(set(by), {it["id"] for it in pool + unread})
        for it in pool:
            self.assertEqual((by[it["id"]]["structure"] or {}).get("name"), it["structure"].get("name"), it["id"])
            self.assertIsNotNone(by[it["id"]]["structure"])
        self.assertTrue(all(by[it["id"]]["structure"] is None for it in unread))
        text = "\n".join(prompts)
        for secret in ("90000", "90,000", "20000", "20,000", "quiet", "other0", "tiktok:", "instagram:"):
            self.assertNotIn(secret, text)

        doc = discover(items)
        coverage, base, rows = spec_pool(pool + unread, 14)
        self.assertEqual(set(doc["coverage"]), set(coverage))
        for p, val in coverage.items():
            self.assertAlmostEqual(doc["coverage"][p], val, delta=0.00051)
        self.assertEqual(doc["stats"]["not_read"], len(unread))
        got = {f["format_label"]: f for f in doc["formats"]}
        self.assertEqual(set(got), {"Format a", "Format b"})
        for key, status in (("a", "proven"), ("b", "unproven")):
            ev, (checks, num) = got[f"Format {key}"]["evidence"], spec_checks(rows[key], base, coverage)
            self.assertEqual({k: ev[k] for k in ("checked", "hits", "misses", "creators", "hit_creators")}, {k: num[k] for k in ("checked", "hits", "misses", "creators", "hit_creators")})
            self.assertAlmostEqual(ev["ordinary_rate"], num["ordinary"], delta=0.000051)
            self.assertEqual((ev["status"], all(checks.values())), (status, status == "proven"))
            self.assertEqual(got[f"Format {key}"]["blueprint"]["beats"], structure(key)["beats"])


if __name__ == "__main__":
    unittest.main()
