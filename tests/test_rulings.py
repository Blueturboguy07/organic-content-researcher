"""Tests for Rulings 1 to 11, 13 to 17, 21 to 23, 25, 26, rejection reason order, and end-to-end niche.run laws."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import ast
import atexit
import contextlib
import copy
import inspect
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="rulings_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "rulings.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from researcher import (  # noqa: E402
    account,
    db as D,
    decide,
    describe,
    links,
    llm,
    niche,
    providers,
    publik,
    search_cache,
    spend,
    util,
)
from researcher.collectors import social, video as video_collectors  # noqa: E402


def _fresh_db(tmpdir, name="store.sqlite"):
    path = os.path.join(tmpdir, name)
    old = D.DB_PATH
    D.DB_PATH = path
    try:
        return D.connect()
    finally:
        D.DB_PATH = old


def _vid(
    vid="tt:1", platform="tiktok", url="https://tiktok.com/@alice/video/1",
    author="alice", title=None, text="Busy dad 15 min home workout", views=10_000,
    likes=500, comments=20, shares=10, saves=5, outlier=4.0, baseline_n=10,
    age_days=10.0, published_at=1_759_000_000, fetched_at=1_759_864_000, perf=0.7,
):
    return {
        "id": vid, "platform": platform, "url": url, "author": author,
        "title": (text[:120] if title is None else title), "text": text,
        "published_at": published_at, "fetched_at": fetched_at,
        "views": views, "likes": likes, "comments": comments, "shares": shares, "saves": saves,
        "outlier": outlier, "baseline_n": baseline_n, "age_days": age_days, "perf": perf,
    }


def _j(relevance=4, sure=0.8, reason="fits niche", source="light"):
    return {"relevance": relevance, "sure": sure, "reason": reason, "source": source}


def _yt_item(
    idx, text, author=None, views=50_000, likes=1200, comments=35, shares=10, saves=25,
    channel_median=10_000, channel_count=8, age_days=5, now_ts=None, niche_tag="busy dad fitness",
):
    t = int(time.time()) if now_ts is None else now_ts
    return {
        "id": f"yt:{idx}",
        "kind": "video",
        "platform": "youtube",
        "url": f"https://youtube.com/shorts/yt_{idx}",
        "title": text[:120],
        "text": text,
        "author": author or f"yt_ch_{idx}",
        "published_at": t - int(age_days * 86_400),
        "duration": 24.0,
        "enriched_at": t,
        "extra": {
            "channel_median": channel_median,
            "channel_count": channel_count,
        },
        "niches": [niche_tag],
        "metrics": {
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": saves,
        },
    }


def _tt_item(
    idx, text, author=None, views=160_000, likes=4200, comments=80, shares=45, saves=90,
    age_days=4, now_ts=None, niche_tag="busy dad fitness",
):
    t = int(time.time()) if now_ts is None else now_ts
    auth = author or f"tt_acc_{idx}"
    return {
        "id": f"tt:{idx}",
        "kind": "video",
        "platform": "tiktok",
        "url": f"https://tiktok.com/@{auth}/video/{idx}",
        "title": text[:120],
        "text": text,
        "author": auth,
        "published_at": t - int(age_days * 86_400),
        "duration": 19.0,
        "enriched_at": t,
        "extra": {},
        "niches": [niche_tag],
        "metrics": {
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": saves,
        },
    }


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return chr(10).join(parts)
    return str(content)


def _parse_batch_sections(content):
    """Extract (batch_id, text_chunk) pairs for prompts containing ids like V01."""
    text = _content_text(content)
    matches = list(re.finditer(r"\b(V\d{2,})\b", text))
    chunks = {}
    order = []
    for i, m in enumerate(matches):
        bid = m.group(1)
        start = m.start()
        end = len(text)
        for j in range(i + 1, len(matches)):
            if matches[j].group(1) != bid:
                end = matches[j].start()
                break
        if bid not in chunks:
            order.append(bid)
            chunks[bid] = []
        chunks[bid].append(text[start:end])
    return [(bid, chr(10).join(chunks[bid])) for bid in order]


def _make_links_fake(ok_fn=None):
    def fake_check_many(db, urls, fresh=False, *args, **kwargs):
        t = int(time.time())
        out = {}
        for u in urls:
            ok = True if ok_fn is None else bool(ok_fn(u))
            out[u] = ok
            db.execute(
                "INSERT OR REPLACE INTO link_checks(url, ok, status, checked_at) VALUES(?,?,?,?)",
                (u, 1 if ok else 0, 200 if ok else 404, t),
            )
        db.commit()
        return out

    return fake_check_many


class _FakeSearchProvider:
    def __init__(
        self, name="fake", platforms=("instagram", "tiktok"),
        max_cost=100_000, actual_charge=80_000, items_fn=None, fail_if_called=False,
    ):
        self.name = name
        self.platforms = tuple(platforms)
        self._max_cost = max_cost
        self._actual_charge = actual_charge
        self._items_fn = items_fn
        self._fail_if_called = fail_if_called
        self.calls = []
        self.total_paid = 0

    def max_cost_micros(self, platform, limit):
        return self._max_cost

    def search(self, platform, tag, limit):
        if self._fail_if_called:
            raise AssertionError("provider.search must not be called")
        self.calls.append((platform, tag, limit))
        self.total_paid += self._actual_charge
        if self._items_fn is not None:
            items = self._items_fn(platform, tag, limit, len(self.calls))
        else:
            t = int(time.time())
            short = "ig" if platform == "instagram" else "tt"
            items = []
            for i in range(4):
                auth = f"paid_{platform}_{tag}_{i}"
                url = (
                    f"https://instagram.com/reel/{tag}_{i}"
                    if platform == "instagram"
                    else f"https://tiktok.com/@{auth}/video/{tag}_{i}"
                )
                cap = f"Busy dad home workout routine {tag} {i}"
                items.append({
                    "id": f"{short}:{tag}_{i}",
                    "kind": "video",
                    "platform": platform,
                    "url": url,
                    "title": cap[:120],
                    "text": cap,
                    "author": auth,
                    "published_at": t - (3 + i) * 86_400,
                    "duration": 22.0,
                    "enriched_at": t,
                    "extra": {},
                    "niches": ["busy dad fitness"],
                    "metrics": {
                        "views": 180_000 + i * 10_000,
                        "likes": 5000 + i * 100,
                        "comments": 60 + i,
                        "shares": 25 + i,
                        "saves": 40 + i,
                    },
                })
        return items, self._actual_charge


def _default_describe_reply(call_idx):
    fmts = ("demo", "tutorial", "talking_head", "listicle")
    return json.dumps({
        "hook_quote": "",
        "hook_source": "caption",
        "hook_type": "statement",
        "structure": ["hook", "demo", "cta"],
        "format_label": fmts[call_idx % len(fmts)],
        "format_visual": "home gym",
        "what_happens": "creator demonstrates home workout",
        "onscreen_text": [],
        "cta": "",
    })


class RulingsSpendAndCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="rulings_spend_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _path(self, name):
        type(self)._seq += 1
        return os.path.join(self._tmp, f"{name}_{type(self)._seq}.jsonl")

    def test_ruling_1_booleans_negative_caps_and_corrupt_lines(self):
        # Negative caps raise ValueError; zero caps are valid
        with self.assertRaises(ValueError):
            spend.Ledger(self._path("neg_total"), total_cap_micros=-1)
        with self.assertRaises(ValueError):
            spend.Ledger(self._path("neg_run"), total_cap_micros=1000, run_cap_micros=-1)
        zero_led = spend.Ledger(self._path("zero_cap"), total_cap_micros=0, run_cap_micros=0)
        self.assertEqual(zero_led.remaining(), 0)

        # Booleans are not money
        led = spend.Ledger(self._path("bools"), total_cap_micros=1000)
        for bad in (True, False):
            with self.assertRaises(ValueError):
                led.reserve(bad)
        rid = led.reserve(100, note="valid")
        for bad in (True, False):
            with self.assertRaises(ValueError):
                led.settle(rid, bad)
        self.assertEqual(led.committed(), 100)
        self.assertEqual(led.spent(), 0)

        # Blank lines and non-record JSON lines are corrupt (fail closed on every method)
        nl = chr(10)
        corrupt_cases = [
            nl,
            "   " + nl,
            "123" + nl,
            "[]" + nl,
            "{}" + nl,
            '"just a string"' + nl,
            '{"op": "not_a_real_op"}' + nl,
        ]
        for idx, line in enumerate(corrupt_cases):
            p = self._path(f"corrupt_{idx}")
            l_ok = spend.Ledger(p, total_cap_micros=1000)
            l_ok.reserve(50, note="before_corrupt")
            with open(p, "a", encoding="utf8") as f:
                f.write(line)
            for inst in (l_ok, spend.Ledger(p, total_cap_micros=1000)):
                for fn in (inst.committed, inst.spent, inst.remaining, lambda i=inst: i.reserve(1)):
                    with self.assertRaises(spend.SpendLimit, msg=f"case {line!r} did not fail closed"):
                        fn()

        # File containing only a blank line also fails closed
        p_blank = self._path("only_blank")
        with open(p_blank, "w", encoding="utf8") as f:
            f.write(nl)
        l_blank = spend.Ledger(p_blank, total_cap_micros=1000)
        for fn in (l_blank.committed, l_blank.spent, l_blank.remaining, lambda: l_blank.reserve(1)):
            with self.assertRaises(spend.SpendLimit):
                fn()

    def test_ruling_2_run_cap_tracks_committed_and_frees_room(self):
        p = self._path("run_cap_free")
        prior = spend.Ledger(p, total_cap_micros=10_000)
        rp = prior.reserve(1_000, note="prior")
        prior.settle(rp, 1_000)

        led = spend.Ledger(p, total_cap_micros=10_000, run_cap_micros=500)
        r1 = led.reserve(400, note="a")
        self.assertEqual(led.committed(), 1_400)
        with self.assertRaises(spend.SpendLimit):
            led.reserve(200, note="over_400_plus_200")

        # Settling lower (150 instead of 400) frees 250 under run_cap_micros=500 -> 350 left
        led.settle(r1, 150)
        self.assertEqual(led.committed(), 1_150)
        self.assertEqual(led.spent(), 1_150)

        r2 = led.reserve(350, note="b_exact")
        self.assertEqual(led.committed(), 1_500)
        with self.assertRaises(spend.SpendLimit):
            led.reserve(1, note="over_500")

        led.settle(r2, 200)
        # Own committed is now 150 + 200 = 350 -> 150 left
        r3 = led.reserve(150, note="c_exact")
        self.assertEqual(led.committed(), 1_500)
        led.settle(r3, 150)

        # paid_call with NotCharged settles 0 and frees the full room under run_cap_micros
        led2 = spend.Ledger(self._path("run_cap_nc"), total_cap_micros=10_000, run_cap_micros=500)

        def fail_nc():
            raise spend.NotCharged("not billed")

        with self.assertRaises(spend.NotCharged):
            spend.paid_call(led2, 500, fail_nc, note="nc")
        r_after = led2.reserve(500, note="freed_by_nc")
        led2.settle(r_after, 500)
        self.assertEqual(led2.spent(), 500)

    def test_ruling_3_search_cache_key_limit_spaces_and_leading_hashes(self):
        # Limit is part of the key
        k10 = search_cache.key("instagram", "fitness", 10)
        k20 = search_cache.key("instagram", "fitness", 20)
        self.assertNotEqual(k10, k20)

        # Outer spaces and ALL leading '#' are removed, case folded
        self.assertEqual(search_cache.key("instagram", "  ###Fitness  ", 10), k10)
        self.assertEqual(search_cache.key("instagram", "####FITNESS", 10), k10)
        self.assertEqual(search_cache.key("instagram", "  #fitness  ", 10), k10)
        self.assertEqual(search_cache.key("instagram", chr(9) + "##FiTnEsS" + chr(10), 10), k10)

        # Different platforms differ
        self.assertNotEqual(k10, search_cache.key("tiktok", "fitness", 10))

    def test_ruling_4_db_upsert_item_honors_fetched_at(self):
        db = _fresh_db(self._tmp, "ruling4.sqlite")
        try:
            t_old = 1_700_123_456
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (t_old,))
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(2,?,'running')", (t_old + 5000,))

            # Item with explicit fetched_at stores that exact timestamp in snapshots
            it_with_ts = _yt_item(1, "Explicit fetched_at test", now_ts=t_old + 5000)
            it_with_ts["fetched_at"] = t_old
            D.upsert_item(db, 1, it_with_ts)
            snap1 = D.latest_snapshot(db, "yt:1", run_id=1)
            self.assertEqual(snap1["fetched_at"], t_old)

            # Item without fetched_at falls back to current time
            before = int(time.time())
            it_no_ts = _yt_item(2, "Default fetched_at test")
            it_no_ts.pop("fetched_at", None)
            D.upsert_item(db, 1, it_no_ts)
            after = int(time.time())
            snap2 = D.latest_snapshot(db, "yt:2", run_id=1)
            self.assertGreaterEqual(snap2["fetched_at"], before)
            self.assertLessEqual(snap2["fetched_at"], after + 1)

            # Cached item from search_one keeps first fetched_at when upserted in a later run
            t1 = 1_710_000_000
            t2 = t1 + 1800
            ledger = spend.Ledger(self._path("r4_led"), total_cap_micros=500_000)
            prov = _FakeSearchProvider(platforms=("instagram",), max_cost=50_000, actual_charge=50_000)
            with mock.patch("time.time", return_value=float(t1)):
                items1, cached1, _ = social.search_one(db, prov, ledger, "instagram", "r4tag", 4, ["fit"], 3600)
                for it in items1:
                    D.upsert_item(db, 1, it)
            self.assertFalse(cached1)
            with mock.patch("time.time", return_value=float(t2)):
                items2, cached2, _ = social.search_one(db, prov, ledger, "instagram", "r4tag", 4, ["fit"], 3600)
                for it in items2:
                    D.upsert_item(db, 2, it)
            self.assertTrue(cached2)
            for it in items2:
                snap = D.latest_snapshot(db, it["id"], run_id=2)
                self.assertEqual(snap["fetched_at"], t1)
        finally:
            db.close()


class RulingsDecideTests(unittest.TestCase):
    def test_ruling_5_dedupe_text_else_title_empty_author_and_case_insensitive_author(self):
        long_cap = "Five minute kettlebell circuit for busy dads"

        # 1. Uses text, else title: empty text falls back to title
        v_empty_text = _vid(
            "tt:1", url="https://tiktok.com/@alice/video/1", author="Alice",
            title=long_cap, text="", views=1_000,
        )
        v_with_text = _vid(
            "tt:2", url="https://tiktok.com/@alice/video/2", author="ALICE",
            title="short", text=long_cap, views=2_500,
        )
        v_none_text = _vid(
            "tt:3", url="https://tiktok.com/@alice/video/3", author="alice",
            title=long_cap, text=None, views=1_500,
        )
        # Non-empty short text takes precedence over long title -> NOT merged
        v_short_text = _vid(
            "tt:4", url="https://tiktok.com/@alice/video/4", author="alice",
            title=long_cap, text="short text", views=9_000,
        )
        out1 = decide.dedupe([v_empty_text, v_with_text, v_none_text, v_short_text])
        self.assertEqual([v["id"] for v in out1], ["tt:2", "tt:4"])

        # 2. Empty author with same long caption on same platform ARE merged; different platform NOT merged
        e1 = _vid("tt:e1", platform="tiktok", url="https://tiktok.com/@u1/video/11", author="", text=long_cap, views=500)
        e2 = _vid("tt:e2", platform="tiktok", url="https://tiktok.com/@u2/video/22", author="", text=long_cap, views=1_800)
        e3 = _vid("ig:e3", platform="instagram", url="https://instagram.com/reel/e3", author="", text=long_cap, views=900)
        out2 = decide.dedupe([e1, e2, e3])
        self.assertEqual([v["id"] for v in out2], ["tt:e2", "ig:e3"])

        # 3. Case-insensitive author compare in recommend: max_per_author
        v_a1 = _vid("v1", author="Alice", outlier=64.0, baseline_n=16, age_days=1.0)
        v_a2 = _vid("v2", author="alice", outlier=32.0, baseline_n=16, age_days=2.0)
        v_a3 = _vid("v3", author="ALICE", outlier=16.0, baseline_n=16, age_days=3.0)
        v_b1 = _vid("v4", author="Bob", outlier=8.0, baseline_n=16, age_days=4.0)
        v_c1 = _vid("v5", author="carol", outlier=8.0, baseline_n=16, age_days=5.0)
        vids = [v_a1, v_a2, v_a3, v_b1, v_c1]
        js = {v["id"]: _j(5, 0.95) for v in vids}
        links_ok = {v["id"]: True for v in vids}
        res_cap = decide.recommend(vids, js, links_ok, k=5, max_per_author=2, min_refs=3, min_authors=2)
        self.assertEqual(res_cap["status"], "partial")
        self.assertEqual([r["id"] for r in res_cap["references"]], ["v1", "v2", "v4", "v5"])
        self.assertIn("v3", res_cap["rejected"])

        # 4. Case-insensitive author compare in recommend: min_authors
        only_alice = [v_a1, v_a2, v_a3]
        js_a = {v["id"]: _j(5, 0.95) for v in only_alice}
        links_a = {v["id"]: True for v in only_alice}
        res_min = decide.recommend(only_alice, js_a, links_a, k=3, max_per_author=3, min_refs=3, min_authors=2)
        self.assertEqual(res_min["status"], "not_enough_evidence")
        self.assertEqual(res_min["references"], [])
        for v in only_alice:
            self.assertEqual(res_min["rejected"][v["id"]], "only 3 strong references, 1 accounts: not enough evidence")

    def test_ruling_6_gate_baseline_and_negative_age_in_score(self):
        # Known outlier with baseline_n < 5 fails gate regardless of huge views
        for bn in (0, 1, 3, 4):
            ok, why = decide.gate(_vid(outlier=12.0, baseline_n=bn, views=5_000_000, age_days=2.0))
            self.assertFalse(ok)
            self.assertTrue(why)
        # Contrast: outlier=None with views=100_000 passes as views-only; baseline_n=5 passes with outlier >= 2
        self.assertTrue(decide.gate(_vid(outlier=None, baseline_n=0, views=100_000, age_days=2.0))[0])
        self.assertTrue(decide.gate(_vid(outlier=2.0, baseline_n=5, views=1_000, age_days=2.0))[0])

        # Negative age_days counts as 0 in score:
        # outlier=32, baseline_n=16 -> lift = log2(32) * 16/20 = 4.0 -> strength = 0.5 + 0.5*(4/5) = 0.9
        # recency(0) = 0.5 + 0.5 * 1.0 = 1.0; relevance=5 -> (5/5)**2 * 0.9 * 1.0 = 0.9
        v_neg = _vid(outlier=32.0, baseline_n=16, views=50_000, age_days=-14.0)
        v_zero = _vid(outlier=32.0, baseline_n=16, views=50_000, age_days=0.0)
        self.assertAlmostEqual(decide.score(v_neg, _j(relevance=5, sure=0.9)), 0.9, places=9)
        self.assertAlmostEqual(decide.score(v_neg, _j(relevance=5, sure=0.9)), decide.score(v_zero, _j(relevance=5, sure=0.9)), places=9)

        # Negative age on views-only video: strength=0.5, recency(0)=1.0, rel=5 -> 0.5 (never > 1.0)
        v_vo_neg = _vid(outlier=None, baseline_n=0, views=200_000, age_days=-100.0)
        self.assertAlmostEqual(decide.score(v_vo_neg, _j(relevance=5, sure=0.9)), 0.5, places=9)

    def test_ruling_7_number_equivalence_first_valid_wins_and_non_text_reason(self):
        # 1,500 = 1500 = 1.5k (all pairs accepted; non-matching rejected)
        self.assertEqual(decide.grounded_reason("Got 1,500 views", "Reached 1500 views"), "Got 1,500 views")
        self.assertEqual(decide.grounded_reason("Got 1.5k views", "Reached 1500 views"), "Got 1.5k views")
        self.assertEqual(decide.grounded_reason("Got 1.5K views", "Reached 1,500 views"), "Got 1.5K views")
        self.assertEqual(decide.grounded_reason("Got 1500 views", "Reached 1.5k views"), "Got 1500 views")
        self.assertEqual(decide.grounded_reason("Got 1,500 views", "Reached 1.5k views"), "Got 1,500 views")
        self.assertEqual(decide.grounded_reason("Got 1,600 views", "Reached 1.5k views"), "")
        self.assertEqual(decide.grounded_reason("Got 1.6k views", "Reached 1500 views"), "")
        self.assertEqual(decide.grounded_reason("Got 15 views", "Reached 1,500 views"), "")

        # Non-text reason becomes ""
        for bad_reason in (None, 123, 4.5, True, ["fit"], {"why": "fit"}):
            self.assertEqual(decide.grounded_reason(bad_reason, "1500 views"), "")

        # First VALID entry for an id wins in apply_judgements; non-text reason becomes ""
        asked = ["v1", "v2", "v3"]
        sources = {i: "1,500 dads did this routine" for i in asked}
        reply = [
            {"id": "v1", "relevance": True, "sure": 0.9, "reason": "invalid bool"},
            {"id": "v1", "relevance": 2.5, "sure": 0.9, "reason": "invalid float"},
            {"id": "v1", "relevance": 4, "sure": 0.85, "reason": "Matches 1.5k dads"},
            {"id": "v1", "relevance": 1, "sure": 0.1, "reason": "second valid ignored"},
            {"id": "v2", "relevance": 5, "sure": 0.9, "reason": None},
            {"id": "v3", "relevance": 3, "sure": 0.7, "reason": 999},
        ]
        acc, problems = decide.apply_judgements(reply, asked, sources, "light")
        self.assertEqual(set(acc.keys()), {"v1", "v2", "v3"})
        self.assertEqual(acc["v1"]["relevance"], 4)
        self.assertEqual(acc["v1"]["sure"], 0.85)
        self.assertEqual(acc["v1"]["reason"], "Matches 1.5k dads")
        self.assertEqual(acc["v2"]["reason"], "")
        self.assertEqual(acc["v3"]["reason"], "")
        self.assertGreaterEqual(len(problems), 3)

    def test_ruling_8_grounded_reason_max_300_and_trailing_space_trim(self):
        src = "busy dad home fitness"
        # Exact 300 non-space chars -> 300
        exact_300 = "a" * 300
        self.assertEqual(decide.grounded_reason(exact_300, src), exact_300)
        self.assertEqual(len(decide.grounded_reason("   " + exact_300 + "   ", src)), 300)

        # 350 non-space chars -> cut to 300
        over_350 = "a" * 350
        out_350 = decide.grounded_reason(over_350, src)
        self.assertLessEqual(len(out_350), 300)
        self.assertEqual(out_350, "a" * 300)

        # Cut lands on a single space at index 299 -> trimmed to 299
        space_at_300 = ("a" * 299) + " " + ("b" * 20)
        out_299 = decide.grounded_reason(space_at_300, src)
        self.assertLessEqual(len(out_299), 300)
        self.assertEqual(out_299, out_299.strip())
        self.assertEqual(out_299, "a" * 299)
        self.assertEqual(len(out_299), 299)

        # Cut lands inside multiple spaces -> trimmed to 295
        spaces_cut = ("a" * 295) + "     " + ("b" * 20)
        out_295 = decide.grounded_reason(spaces_cut, src)
        self.assertLessEqual(len(out_295), 300)
        self.assertEqual(out_295, out_295.strip())
        self.assertEqual(out_295, "a" * 295)

    def test_rejection_reason_priority_order(self):
        """Verify all 8 stages of recommend's rejection order:
        gate > no judgement > relevance > confidence > link not checked > link check failed > caps > outside top k.
        """
        # Top 3 selected videos (k=3, max_per_author=1, max_per_format=2, min_refs=3, min_authors=2):
        # top1: author=a1, fmt=f1, strength 0.9 at age 0 -> score 0.900
        # top2: author=a2, fmt=f1, 0.9 * (0.5 + 0.5 * 0.5**(5/7)) = 0.724
        # top3: author=a3, fmt=f3, 0.9 * (0.5 + 0.5 * 0.5**(10/7)) = 0.617
        top1 = _vid("top1", author="a1", outlier=32.0, baseline_n=16, views=500_000, age_days=0.0)
        top2 = _vid("top2", author="a2", outlier=32.0, baseline_n=16, views=500_000, age_days=5.0)
        top3 = _vid("top3", author="a3", outlier=32.0, baseline_n=16, views=500_000, age_days=10.0)

        # Single-fault baselines (each fails ONLY one rule):
        # 1. gate only (views=500)
        p_gate = _vid("p_gate", author="u_g", outlier=32.0, baseline_n=16, views=500, age_days=0.0)
        # 2. no judgement only
        p_noj = _vid("p_noj", author="u_nj", outlier=32.0, baseline_n=16, views=500_000, age_days=0.0)
        # 3. relevance only: rel=2, sure=1.0, base=16/20=0.8, views=999_999 -> conf = 0.4 + 0.2 + 0.12 = 0.72 >= 0.5
        p_rel = _vid("p_rel", author="u_rel", outlier=32.0, baseline_n=16, views=999_999, age_days=0.0)
        # 4. confidence only: rel=3, sure=0.0, base=5/9=0.556, views=1000 -> conf = 0.278 + 0.100 + 0 = 0.378 < 0.5
        p_conf = _vid("p_conf", author="u_conf", outlier=2.0, baseline_n=5, views=1_000, age_days=0.0)
        # 5. link not checked only (id omitted from links_ok)
        p_lunk = _vid("p_lunk", author="u_lu", outlier=32.0, baseline_n=16, views=500_000, age_days=0.0)
        # 6. link check failed only (links_ok[id] = False)
        p_lfail = _vid("p_lfail", author="u_lf", outlier=32.0, baseline_n=16, views=500_000, age_days=0.0)
        # 7a. author cap only (higher score than top2/top3, same author a1 as top1)
        p_acap = _vid("p_acap", author="a1", outlier=32.0, baseline_n=16, views=500_000, age_days=1.0)
        # 7b. format cap only (higher score than top3, same format f1 as top1+top2)
        p_fcap = _vid("p_fcap", author="u_fc", outlier=32.0, baseline_n=16, views=500_000, age_days=7.0)
        # 8. outside top k only (unique author and format, 0.66 * 0.569 = 0.376 < top3).
        # Every age stays inside the 21 day gate, so age is never a second fault.
        p_outk = _vid("p_outk", author="u_ok", outlier=4.0, baseline_n=16, views=500_000, age_days=20.0)

        # Multi-fault probes testing every adjacent boundary in the priority order:
        # gate beats no-judgement, link-unchecked, author-cap, outside-k
        m_gate_noj = _vid("m_gate_noj", author="a1", outlier=32.0, baseline_n=16, views=500, age_days=20.0)
        # no-judgement beats link-unchecked, link-failed, author-cap, outside-k
        m_noj_lunk = _vid("m_noj_lunk", author="a1", outlier=32.0, baseline_n=16, views=500_000, age_days=20.0)
        m_noj_lfail = _vid("m_noj_lfail", author="a1", outlier=32.0, baseline_n=16, views=500_000, age_days=20.0)
        # relevance beats confidence (conf=0.338 < 0.5), link-unchecked, link-failed, author-cap
        m_rel_conf = _vid("m_rel_conf", author="a1", outlier=2.0, baseline_n=5, views=1_000, age_days=20.0)
        # confidence beats link-unchecked and link-failed and caps
        m_conf_lunk = _vid("m_conf_lunk", author="a1", outlier=2.0, baseline_n=5, views=1_000, age_days=20.0)
        m_conf_lfail = _vid("m_conf_lfail", author="a1", outlier=2.0, baseline_n=5, views=1_000, age_days=20.0)
        # link-not-checked beats caps and outside-k
        m_lunk_cap = _vid("m_lunk_cap", author="a1", outlier=4.0, baseline_n=16, views=500_000, age_days=20.0)
        # link-check-failed beats caps and outside-k
        m_lfail_cap = _vid("m_lfail_cap", author="a1", outlier=4.0, baseline_n=16, views=500_000, age_days=20.0)
        # caps beats outside-k (lower score than top3, same author a1 as top1 / same fmt f1 as top1+top2)
        m_acap_outk = _vid("m_acap_outk", author="a1", outlier=4.0, baseline_n=16, views=500_000, age_days=20.0)
        m_fcap_outk = _vid("m_fcap_outk", author="u_fo", outlier=4.0, baseline_n=16, views=500_000, age_days=20.0)

        videos = [
            top1, top2, top3,
            p_gate, p_noj, p_rel, p_conf, p_lunk, p_lfail, p_acap, p_fcap, p_outk,
            m_gate_noj, m_noj_lunk, m_noj_lfail, m_rel_conf, m_conf_lunk, m_conf_lfail,
            m_lunk_cap, m_lfail_cap, m_acap_outk, m_fcap_outk,
        ]
        js = {
            "top1": _j(5, 0.95), "top2": _j(5, 0.95), "top3": _j(5, 0.95),
            "p_gate": _j(5, 0.95),
            # p_noj, m_gate_noj, m_noj_lunk, m_noj_lfail intentionally absent from js
            "p_rel": _j(2, 1.0),
            "p_conf": _j(3, 0.0),
            "p_lunk": _j(5, 0.95),
            "p_lfail": _j(5, 0.95),
            "p_acap": _j(5, 0.95),
            "p_fcap": _j(5, 0.95),
            "p_outk": _j(5, 0.95),
            "m_rel_conf": _j(2, 0.0),
            "m_conf_lunk": _j(3, 0.0),
            "m_conf_lfail": _j(3, 0.0),
            "m_lunk_cap": _j(5, 0.95),
            "m_lfail_cap": _j(5, 0.95),
            "m_acap_outk": _j(5, 0.95),
            "m_fcap_outk": _j(5, 0.95),
        }
        links_ok = {
            "top1": True, "top2": True, "top3": True,
            "p_gate": True, "p_noj": True, "p_rel": True, "p_conf": True,
            # p_lunk, m_gate_noj, m_noj_lunk, m_rel_conf, m_conf_lunk, m_lunk_cap omitted -> not checked
            "p_lfail": False, "m_noj_lfail": False, "m_conf_lfail": False, "m_lfail_cap": False,
            "p_acap": True, "p_fcap": True, "p_outk": True,
            "m_acap_outk": True, "m_fcap_outk": True,
        }
        formats = {
            "top1": "f1", "top2": "f1", "top3": "f3",
            "p_fcap": "f1", "m_fcap_outk": "f1",
            "p_acap": "f2", "m_acap_outk": "f4", "p_outk": "f5",
        }

        # Verify hand-computed confidences on single-fault baselines
        self.assertGreaterEqual(decide.confidence(p_rel, js["p_rel"]), 0.5)
        self.assertLess(decide.confidence(p_conf, js["p_conf"]), 0.5)
        self.assertLess(decide.confidence(m_rel_conf, js["m_rel_conf"]), 0.5)

        res = decide.recommend(
            videos, js, links_ok,
            k=3, max_per_author=1, max_per_format=2, formats=formats,
            min_refs=3, min_authors=2,
        )
        self.assertEqual(res["status"], "ok")
        self.assertEqual([r["id"] for r in res["references"]], ["top1", "top2", "top3"])

        rej = res["rejected"]
        # All 8 distinct single-fault categories produce non-empty distinct reasons
        single_reasons = [
            rej["p_gate"], rej["p_noj"], rej["p_rel"], rej["p_conf"],
            rej["p_lunk"], rej["p_lfail"], rej["p_acap"], rej["p_outk"],
        ]
        for r in single_reasons:
            self.assertTrue(r)
        self.assertEqual(len(set(single_reasons)), 8)

        # Priority checks across every boundary
        self.assertEqual(rej["m_gate_noj"], rej["p_gate"])
        self.assertEqual(rej["m_noj_lunk"], rej["p_noj"])
        self.assertEqual(rej["m_noj_lfail"], rej["p_noj"])
        self.assertEqual(rej["m_rel_conf"], rej["p_rel"])
        self.assertEqual(rej["m_conf_lunk"], rej["p_conf"])
        self.assertEqual(rej["m_conf_lfail"], rej["p_conf"])
        self.assertEqual(rej["m_lunk_cap"], rej["p_lunk"])
        self.assertEqual(rej["m_lfail_cap"], rej["p_lfail"])
        self.assertEqual(rej["m_acap_outk"], rej["p_acap"])
        self.assertEqual(rej["m_fcap_outk"], rej["p_fcap"])
        self.assertNotEqual(rej["m_acap_outk"], rej["p_outk"])
        self.assertNotEqual(rej["m_fcap_outk"], rej["p_outk"])


class Ruling13LockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="ruling13_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_ruling_13_windows_portable_import_and_run_lock_mutual_exclusion(self):
        self.assertTrue(hasattr(util, "run_lock"))
        self.assertTrue(callable(util.run_lock))
        sig = inspect.signature(util.run_lock)
        self.assertIn("path", sig.parameters)
        self.assertIsNone(sig.parameters["path"].default)

        # Neither util nor spend may have an unguarded top-level `import fcntl` (breaks on Windows)
        for mod in (util, spend):
            tree = ast.parse(inspect.getsource(mod))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                    self.assertNotIn("fcntl", names, msg=f"{mod.__name__} has unguarded top-level import fcntl")
                elif isinstance(node, ast.ImportFrom):
                    self.assertNotEqual(node.module, "fcntl", msg=f"{mod.__name__} has unguarded top-level from fcntl import")

        lock_path = os.path.join(self._tmp, "test.lock")

        # Normal acquire and release (keyword and positional path)
        with util.run_lock(path=lock_path):
            pass
        with util.run_lock(lock_path):
            pass

        # Exception inside lock still releases cleanly
        with self.assertRaises(RuntimeError):
            with util.run_lock(path=lock_path):
                raise RuntimeError("inside lock")
        with util.run_lock(path=lock_path):
            pass

        # Ruling 15: another process holding the lock causes immediate BlockingIOError (at the call or on entry)
        p1_acq = os.path.join(self._tmp, "p1_acq")
        p2_done = os.path.join(self._tmp, "p2_done")
        for fp in (p1_acq, p2_done):
            if os.path.exists(fp):
                os.remove(fp)

        p1_script = """import os, sys, time
sys.path.insert(0, sys.argv[1])
from researcher import util
lock_path, acq, done_flag = sys.argv[2], sys.argv[3], sys.argv[4]
with util.run_lock(path=lock_path):
    with open(acq, 'w', encoding='utf8'):
        pass
    deadline = time.monotonic() + 15.0
    while not os.path.exists(done_flag) and time.monotonic() < deadline:
        time.sleep(0.01)
"""
        p2_script = """import sys
sys.path.insert(0, sys.argv[1])
from researcher import util
lock_path = sys.argv[2]
try:
    with util.run_lock(path=lock_path):
        print('ENTERED')
except BlockingIOError:
    print('BLOCKING')
"""
        p1 = subprocess.Popen(
            [sys.executable, "-c", p1_script, ROOT, lock_path, p1_acq, p2_done],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=_safe_env.subproc_env(),
        )
        p2 = None
        try:
            deadline = time.monotonic() + 10.0
            while not os.path.exists(p1_acq) and p1.poll() is None and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertTrue(os.path.exists(p1_acq), "p1 did not acquire lock")
            p2 = subprocess.Popen(
                [sys.executable, "-c", p2_script, ROOT, lock_path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                env=_safe_env.subproc_env(),
            )
            out2, err2 = p2.communicate(timeout=10)
            self.assertEqual(p2.returncode, 0, msg=err2)
            self.assertEqual(out2.strip(), "BLOCKING")
            self.assertIsNone(p1.poll(), "p2 must refuse at once while p1 still holds the lock")
            with open(p2_done, "w", encoding="utf8"):
                pass
            out1, err1 = p1.communicate(timeout=10)
            self.assertEqual(p1.returncode, 0, msg=err1)
        finally:
            try:
                with open(p2_done, "w", encoding="utf8"):
                    pass
            except OSError:
                pass
            for proc in (p1, p2):
                if proc is None:
                    continue
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()

        # Re-acquiring after p1 exited must succeed
        with util.run_lock(path=lock_path):
            pass


class NicheRunEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="niche_e2e_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def setUp(self):
        def _block_network(*args, **kwargs):
            raise AssertionError("network connection is forbidden in tests")

        def _forbid(name):
            def _fail(*args, **kwargs):
                raise AssertionError(f"{name} must never be called by niche.run")
            return _fail

        for target, attr, label in (
            (socket.socket, "connect", None),
            (publik, "provision", "researcher.publik.provision"),
            (publik, "ensure_signed_in", "researcher.publik.ensure_signed_in"),
            (account, "gate", "researcher.account.gate"),
        ):
            fn = _block_network if label is None else _forbid(label)
            patcher = mock.patch.object(target, attr, side_effect=fn)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run_dir(self, label):
        type(self)._seq += 1
        d = os.path.join(self._tmp, f"{label}_{type(self)._seq}")
        os.makedirs(d, exist_ok=True)
        return d

    def _run_niche(
        self,
        niche_arg="busy dad fitness",
        *,
        db_path,
        out_path,
        ledger_path,
        yt_items=None,
        yt_wide_items=None,
        tt_items=None,
        yt_errors=None,
        yt_wide_errors=None,
        tt_errors=None,
        yt_calls=None,
        tt_calls=None,
        yt_fn=None,
        chat_fn=None,
        links_ok_fn=None,
        provider=None,
        tags=("dadfit",),
        queries=("dad workout",),
        accounts=(),
        k=4,
        max_usd=None,
        free_only=False,
        env_extra=None,
    ):
        yt_list = list(yt_items or [])
        tt_list = list(tt_items or [])
        yt_err_list = list(yt_errors or [])
        tt_err_list = list(tt_errors or [])
        desc_counter = [0]

        def default_chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
            if stage == "describe":
                desc_counter[0] += 1
                return _default_describe_reply(desc_counter[0])
            sections = _parse_batch_sections(content)
            return json.dumps([
                {"id": bid, "relevance": 5, "sure": 0.95, "reason": "fits busy dad fitness"}
                for bid, _ in sections
            ])

        chat_impl = chat_fn or default_chat
        links_impl = _make_links_fake(links_ok_fn)

        def fake_yt(db, wide=False):
            if yt_calls is not None:
                yt_calls.append(bool(wide))
            if yt_fn is not None:
                return yt_fn(db, wide=wide)
            if wide and (yt_wide_items is not None or yt_wide_errors is not None):
                return copy.deepcopy(list(yt_wide_items or [])), list(yt_wide_errors or [])
            return copy.deepcopy(yt_list), list(yt_err_list)

        def fake_tt(*args, **kwargs):
            if tt_calls is not None:
                tt_calls.append((args, kwargs))
            return copy.deepcopy(tt_list), list(tt_err_list)

        def fake_frames(item, *args, **kwargs):
            return [], ""

        def fake_get_provider(env=None, *args, **kwargs):
            return provider

        env_updates = {"OCR_DB": db_path}
        if env_extra:
            env_updates.update(env_extra)

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, env_updates))
            stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
            stack.enter_context(mock.patch.object(video_collectors, "youtube", side_effect=fake_yt))
            stack.enter_context(mock.patch.object(video_collectors, "tiktok", side_effect=fake_tt))
            stack.enter_context(mock.patch.object(llm, "chat", side_effect=chat_impl))
            stack.enter_context(mock.patch.object(links, "check_many", side_effect=links_impl))
            stack.enter_context(mock.patch.object(describe, "frames_for", side_effect=fake_frames))
            stack.enter_context(mock.patch.object(providers, "get_provider", side_effect=fake_get_provider))
            if hasattr(niche, "get_provider"):
                stack.enter_context(mock.patch.object(niche, "get_provider", side_effect=fake_get_provider))
            rc = niche.run(
                niche_arg,
                app_slug=None,
                tags=list(tags),
                queries=list(queries),
                accounts=list(accounts),
                k=k,
                max_usd=max_usd,
                free_only=free_only,
                out_path=out_path,
                ledger_path=ledger_path,
            )

        with open(out_path, encoding="utf8") as f:
            data = json.load(f)
        return rc, data

    def test_ruling_9_model_words_never_a_number_source(self):
        d = self._run_dir("ruling9")
        db_path = os.path.join(d, "store.sqlite")
        out_path = os.path.join(d, "refs.json")
        ledger_path = os.path.join(d, "ledger.jsonl")

        yt_items = [
            _yt_item(0, "15 minute home workout for busy dads", views=50_000),
            _yt_item(1, "Kettlebell alpha routine for busy dads", views=55_000),
            _yt_item(2, "Bodyweight beta circuit for busy dads", views=60_000),
            _yt_item(3, "Morning gamma stretch for busy dads", views=65_000),
        ]
        stages_seen = []
        desc_i = [0]

        def chat_r9(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
            stages_seen.append(stage)
            if stage == "describe":
                desc_i[0] += 1
                fmts = ("demo", "tutorial", "talking_head", "listicle")
                return json.dumps({
                    "hook_quote": "",
                    "hook_source": "caption",
                    "hook_type": "statement",
                    "structure": ["hook with 888 reps", "workout demo"],
                    "format_label": fmts[desc_i[0] % len(fmts)],
                    "format_visual": "living room",
                    "what_happens": "Creator performs 777 jumping jacks at home",
                    "onscreen_text": [],
                    "cta": "",
                })
            sections = _parse_batch_sections(content)
            if stage == "judge":
                # Uncertain (relevance=3, sure=0.5) so all 4 are shortlisted, described, and escalated
                return json.dumps([
                    {"id": bid, "relevance": 3, "sure": 0.5, "reason": "fits busy dad fitness"}
                    for bid, _ in sections
                ])
            if stage == "judge_strong":
                out = []
                for bid, chunk in sections:
                    low = chunk.lower()
                    if "alpha" in low:
                        reason = "Shows 777 jumping jacks for dads"
                    elif "beta" in low:
                        reason = "Includes 888 reps beat for dads"
                    elif "15 minute" in low:
                        reason = "Great 15 minute dad workout"
                    else:
                        reason = "Clear morning stretch for busy dads"
                    out.append({"id": bid, "relevance": 5, "sure": 0.95, "reason": reason})
                return json.dumps(out)
            return "{}"

        rc, data = self._run_niche(
            db_path=db_path, out_path=out_path, ledger_path=ledger_path,
            yt_items=yt_items, chat_fn=chat_r9, k=4, free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertIn("describe", stages_seen)
        self.assertIn("judge_strong", stages_seen)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)

        by_id = {r["id"]: r for r in data["references"]}
        # Fetched caption number (15) is accepted; model-written what_happens (777) and beats (888) are rejected
        self.assertEqual(by_id["yt:0"]["reason"]["fit"], "Great 15 minute dad workout")
        self.assertEqual(by_id["yt:1"]["reason"]["fit"], "")
        self.assertEqual(by_id["yt:2"]["reason"]["fit"], "")
        self.assertEqual(by_id["yt:3"]["reason"]["fit"], "Clear morning stretch for busy dads")

        db = _fresh_db(d, "store.sqlite")
        try:
            self.assertEqual(niche.check(db, data), [])
        finally:
            db.close()

    def test_ruling_10_full_on_niche_pool_no_paid_call_and_off_niche_viral_pool_still_pays(self):
        # Part A: Full on-niche pool (10 >= 3 * k where k=3) makes NO paid call
        d_on = self._run_dir("ruling10_on")
        on_items = [_yt_item(i, f"Busy dad home workout routine {i}", views=50_000 + i * 1_000) for i in range(10)]
        prov_on = _FakeSearchProvider(max_cost=50_000, actual_charge=40_000)
        rc_on, data_on = self._run_niche(
            db_path=os.path.join(d_on, "store.sqlite"),
            out_path=os.path.join(d_on, "refs.json"),
            ledger_path=os.path.join(d_on, "ledger.jsonl"),
            yt_items=on_items,
            provider=prov_on,
            tags=("dadfit", "homeworkout"),
            k=3,
            max_usd=2.0,
            free_only=False,
        )
        self.assertEqual(rc_on, 0)
        self.assertEqual(prov_on.calls, [])
        self.assertEqual(prov_on.total_paid, 0)
        self.assertEqual(data_on["spend"]["paid_search_micros_this_run"], 0)
        self.assertEqual(data_on["status"], "ok")
        self.assertEqual(len(data_on["references"]), 3)

        # Part B: Pool full of 12 off-niche viral videos STILL makes a paid call (Ruling 10)
        d_off = self._run_dir("ruling10_off")
        off_items = [
            _yt_item(
                i, f"Italian pasta cooking recipe dish {i}",
                views=500_000 + i * 1_000, channel_median=10_000, channel_count=10,
            )
            for i in range(12)
        ]
        prov_off = _FakeSearchProvider(max_cost=50_000, actual_charge=40_000)
        desc_i = [0]

        def chat_off_vs_on(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
            if stage == "describe":
                desc_i[0] += 1
                return _default_describe_reply(desc_i[0])
            sections = _parse_batch_sections(content)
            out = []
            for bid, chunk in sections:
                low = chunk.lower()
                if "pasta" in low or "cooking" in low:
                    out.append({"id": bid, "relevance": 0, "sure": 0.95, "reason": "off niche cooking video"})
                else:
                    out.append({"id": bid, "relevance": 5, "sure": 0.95, "reason": "fits busy dad fitness"})
            return json.dumps(out)

        rc_off, data_off = self._run_niche(
            db_path=os.path.join(d_off, "store.sqlite"),
            out_path=os.path.join(d_off, "refs.json"),
            ledger_path=os.path.join(d_off, "ledger.jsonl"),
            yt_items=off_items,
            chat_fn=chat_off_vs_on,
            provider=prov_off,
            tags=("dadfit", "homeworkout"),
            k=3,
            max_usd=2.0,
            free_only=False,
        )
        self.assertEqual(rc_off, 0)
        self.assertGreaterEqual(len(prov_off.calls), 1)
        self.assertGreater(prov_off.total_paid, 0)
        self.assertEqual(data_off["status"], "ok")
        self.assertEqual(len(data_off["references"]), 3)
        off_ids = {it["id"] for it in off_items}
        for ref in data_off["references"]:
            self.assertNotIn(ref["id"], off_ids)

        # Part C: Model fails (no light judgement) -> gated videos still count toward pool (no paid call) and status is honest
        d_fail = self._run_dir("ruling10_no_model")
        prov_fail = _FakeSearchProvider(max_cost=50_000, actual_charge=40_000)
        rc_fail, data_fail = self._run_niche(
            db_path=os.path.join(d_fail, "store.sqlite"),
            out_path=os.path.join(d_fail, "refs.json"),
            ledger_path=os.path.join(d_fail, "ledger.jsonl"),
            yt_items=on_items,
            chat_fn=lambda *a, **kw: "",
            provider=prov_fail,
            tags=("dadfit",),
            k=3,
            max_usd=2.0,
            free_only=False,
        )
        self.assertEqual(rc_fail, 0)
        self.assertEqual(prov_fail.calls, [])
        self.assertEqual(data_fail["status"], "not_enough_evidence")
        self.assertEqual(data_fail["references"], [])
        self.assertIn("model calls failed", data_fail["why"])

    def test_ruling_11_youtube_median_never_says_other_shorts(self):
        # 1. Through niche.run with YouTube Shorts carrying extra.channel_median and extra.channel_count
        d = self._run_dir("ruling11")
        yt_items = [
            _yt_item(i, f"Home workout Short for busy dads {i}", views=50_000, channel_median=10_000, channel_count=8)
            for i in range(4)
        ]
        rc, data = self._run_niche(
            db_path=os.path.join(d, "store.sqlite"),
            out_path=os.path.join(d, "refs.json"),
            ledger_path=os.path.join(d, "ledger.jsonl"),
            yt_items=yt_items,
            k=4,
            free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)
        for ref in data["references"]:
            why = ref["reason"]["why_it_works"]
            self.assertTrue(why)
            self.assertNotIn("other shorts", why.lower())
            self.assertAlmostEqual(ref["numbers"]["outlier"], 5.0, places=3)
            self.assertEqual(ref["numbers"]["baseline_n"], 8)

        # 2. Directly through niche.build_result
        db = _fresh_db(d, "build.sqlite")
        try:
            run_now = 1_760_000_000
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (run_now - 30,))
            db.execute("INSERT INTO source_status VALUES(1,'youtube',1,3,NULL)")
            videos = []
            for i in range(3):
                v = _vid(
                    f"yt:b{i}", platform="youtube", url=f"https://youtube.com/shorts/b{i}",
                    author=f"ch_{i}", text=f"Short workout {i}", views=50_000,
                    outlier=5.0, baseline_n=8, age_days=5.0,
                    published_at=run_now - 5 * 86_400, fetched_at=run_now,
                )
                videos.append(v)
                D.upsert_item(db, 1, {
                    "id": v["id"], "kind": "video", "platform": "youtube", "url": v["url"],
                    "title": v["title"], "text": v["text"], "author": v["author"],
                    "published_at": v["published_at"], "duration": 20.0,
                    "extra": {"channel_median": 10_000, "channel_count": 8}, "niches": ["dads"],
                    "metrics": {k: v[k] for k in ("views", "likes", "comments", "shares", "saves")},
                })
                db.execute("UPDATE snapshots SET fetched_at=? WHERE item_id=? AND run_id=1", (run_now, v["id"]))
                parts = {
                    "outlier": 5.0, "outlier_basis": "channel", "baseline_n": 8,
                    "age_days": 5.0, "pace": 10_000.0, "engagement": 0.03,
                }
                db.execute("INSERT INTO scores VALUES(1,?,?,?)", (v["id"], 0.8, json.dumps(parts)))
                db.execute("INSERT INTO link_checks VALUES(?,1,200,?)", (v["url"], run_now))
            db.commit()
            js = {v["id"]: _j(5, 0.9, "fits niche", "light") for v in videos}
            rec = decide.recommend(videos, js, {v["id"]: True for v in videos}, k=3, min_refs=3, min_authors=2)
            spend_info = {"paid_search_micros_this_run": 0, "paid_search_micros_total": 0, "cap_micros": 25_000_000, "llm_calls": 1}
            res = niche.build_result(
                db, 1, "busy dad fitness", rec, js, {v["url"]: True for v in videos},
                spend_info, [], run_now,
            )
            self.assertEqual(res["status"], "ok")
            for ref in res["references"]:
                self.assertNotIn("other shorts", ref["reason"]["why_it_works"].lower())
        finally:
            db.close()

    def test_e2e_honest_status_no_reply_hallucinations_and_dead_links(self):
        yt_items = [_yt_item(i, f"Home workout routine for busy dads part {i}", views=50_000 + i * 2_000) for i in range(5)]

        # 1. No model reply -> not_enough_evidence
        d1 = self._run_dir("honest_no_reply")
        rc1, data1 = self._run_niche(
            db_path=os.path.join(d1, "store.sqlite"),
            out_path=os.path.join(d1, "refs.json"),
            ledger_path=os.path.join(d1, "ledger.jsonl"),
            yt_items=yt_items,
            chat_fn=lambda *a, **kw: "",
            k=5,
            free_only=True,
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(data1["status"], "not_enough_evidence")
        self.assertEqual(data1["references"], [])
        self.assertIn("model calls failed", data1["why"])

        # 2a. Model invents ONLY fake ids -> not_enough_evidence
        d2a = self._run_dir("honest_only_fake_ids")

        def chat_only_fake(stage, content, *args, **kwargs):
            if stage == "describe":
                return _default_describe_reply(0)
            return json.dumps([
                {"id": "V99", "relevance": 5, "sure": 1.0, "reason": "invented batch id"},
                {"id": "yt:fake_999", "relevance": 5, "sure": 1.0, "reason": "invented raw id"},
            ])

        rc2a, data2a = self._run_niche(
            db_path=os.path.join(d2a, "store.sqlite"),
            out_path=os.path.join(d2a, "refs.json"),
            ledger_path=os.path.join(d2a, "ledger.jsonl"),
            yt_items=yt_items,
            chat_fn=chat_only_fake,
            k=5,
            free_only=True,
        )
        self.assertEqual(rc2a, 0)
        self.assertEqual(data2a["status"], "not_enough_evidence")
        self.assertEqual(data2a["references"], [])

        # 2b. Model mixes invented ids with real ids that have invented numbers
        d2b = self._run_dir("honest_invented_ids_and_nums")
        desc_i = [0]

        def chat_mixed_fake(stage, content, *args, **kwargs):
            if stage == "describe":
                desc_i[0] += 1
                return _default_describe_reply(desc_i[0])
            sections = _parse_batch_sections(content)
            reply = [
                {"id": "V99", "relevance": 5, "sure": 1.0, "reason": "hallucinated id"},
                {"id": "tt:invented_77", "relevance": 5, "sure": 1.0, "reason": "hallucinated id"},
            ]
            for bid, _ in sections:
                reply.append({
                    "id": bid, "relevance": 5, "sure": 0.95,
                    "reason": "Grew 450% in 9 days with 3m views",
                })
            return json.dumps(reply)

        rc2b, data2b = self._run_niche(
            db_path=os.path.join(d2b, "store.sqlite"),
            out_path=os.path.join(d2b, "refs.json"),
            ledger_path=os.path.join(d2b, "ledger.jsonl"),
            yt_items=yt_items,
            chat_fn=chat_mixed_fake,
            k=5,
            free_only=True,
        )
        self.assertEqual(rc2b, 0)
        self.assertEqual(data2b["status"], "ok")
        real_ids = {it["id"] for it in yt_items}
        self.assertEqual({r["id"] for r in data2b["references"]}, real_ids)
        for ref in data2b["references"]:
            self.assertEqual(ref["reason"]["fit"], "")

        # 3a. All dead links -> not_enough_evidence
        d3a = self._run_dir("honest_dead_links")
        rc3a, data3a = self._run_niche(
            db_path=os.path.join(d3a, "store.sqlite"),
            out_path=os.path.join(d3a, "refs.json"),
            ledger_path=os.path.join(d3a, "ledger.jsonl"),
            yt_items=yt_items,
            links_ok_fn=lambda url: False,
            k=5,
            free_only=True,
        )
        self.assertEqual(rc3a, 0)
        self.assertEqual(data3a["status"], "not_enough_evidence")
        self.assertEqual(data3a["references"], [])

        # 3b. Only 2 alive links (< min_refs=3) -> not_enough_evidence
        alive_two = {yt_items[0]["url"], yt_items[1]["url"]}
        d3b = self._run_dir("honest_two_alive")
        rc3b, data3b = self._run_niche(
            db_path=os.path.join(d3b, "store.sqlite"),
            out_path=os.path.join(d3b, "refs.json"),
            ledger_path=os.path.join(d3b, "ledger.jsonl"),
            yt_items=yt_items,
            links_ok_fn=lambda url: url in alive_two,
            k=5,
            free_only=True,
        )
        self.assertEqual(rc3b, 0)
        self.assertEqual(data3b["status"], "not_enough_evidence")
        self.assertEqual(data3b["references"], [])

        # 3c. 3 alive links out of 5 with k=5 -> partial, and zero dead links in output
        alive_three = {yt_items[0]["url"], yt_items[1]["url"], yt_items[2]["url"]}
        d3c = self._run_dir("honest_three_alive")
        rc3c, data3c = self._run_niche(
            db_path=os.path.join(d3c, "store.sqlite"),
            out_path=os.path.join(d3c, "refs.json"),
            ledger_path=os.path.join(d3c, "ledger.jsonl"),
            yt_items=yt_items,
            links_ok_fn=lambda url: url in alive_three,
            k=5,
            free_only=True,
        )
        self.assertEqual(rc3c, 0)
        self.assertEqual(data3c["status"], "partial")
        self.assertEqual(len(data3c["references"]), 3)
        for ref in data3c["references"]:
            self.assertIn(ref["url"], alive_three)

    def test_e2e_every_reference_matches_collector_item_and_exact_numbers(self):
        d = self._run_dir("exact_numbers")
        now_ts = int(time.time())
        yt_items = [
            _yt_item(0, "Dumbbell routine for busy dads", author="dad_ch_0", views=47_321, likes=1_842, comments=63, shares=14, saves=31, channel_median=9_500, channel_count=9, age_days=3, now_ts=now_ts),
            _yt_item(1, "Bodyweight workout for busy dads", author="dad_ch_1", views=81_205, likes=None, comments=112, shares=None, saves=55, channel_median=12_000, channel_count=7, age_days=6, now_ts=now_ts),
            _yt_item(2, "Kettlebell flow for busy dads", author="dad_ch_2", views=64_910, likes=2_901, comments=49, shares=22, saves=88, channel_median=11_000, channel_count=10, age_days=8, now_ts=now_ts),
        ]
        tt_items = [
            _tt_item(10, "Core workout for busy dads", author="tt_dad_10", views=215_430, likes=9_100, comments=145, shares=77, saves=310, age_days=4, now_ts=now_ts),
            _tt_item(11, "Morning stretch for busy dads", author="tt_dad_11", views=142_880, likes=None, comments=84, shares=39, saves=195, age_days=5, now_ts=now_ts),
        ]
        all_by_id = {it["id"]: it for it in yt_items + tt_items}

        rc, data = self._run_niche(
            db_path=os.path.join(d, "store.sqlite"),
            out_path=os.path.join(d, "refs.json"),
            ledger_path=os.path.join(d, "ledger.jsonl"),
            yt_items=yt_items,
            tt_items=tt_items,
            accounts=("tt_dad_10", "tt_dad_11"),
            k=5,
            free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 5)

        for ref in data["references"]:
            self.assertIn(ref["id"], all_by_id)
            src = all_by_id[ref["id"]]
            self.assertEqual(ref["platform"], src["platform"])
            self.assertEqual(ref["url"], src["url"])
            self.assertEqual(ref["author"], src["author"])
            self.assertEqual(ref["published_at"], src["published_at"])
            for field in ("views", "likes", "comments", "shares", "saves"):
                self.assertEqual(ref["numbers"][field], src["metrics"][field])

        db = _fresh_db(d, "store.sqlite")
        try:
            self.assertEqual(niche.check(db, data), [])
        finally:
            db.close()

    def test_e2e_spend_caps_run_and_total_across_shared_ledger(self):
        # Part A: --max-usd cap in a single run
        d_run = self._run_dir("cap_run")
        ledger_run = os.path.join(d_run, "ledger.jsonl")

        def one_item_per_search(platform, tag, limit, call_no):
            t = int(time.time())
            short = "ig" if platform == "instagram" else "tt"
            auth = f"cap_{platform}_{tag}_{call_no}"
            url = (
                f"https://instagram.com/reel/cap_{tag}_{call_no}"
                if platform == "instagram"
                else f"https://tiktok.com/@{auth}/video/{call_no}"
            )
            return [{
                "id": f"{short}:cap_{tag}_{call_no}", "kind": "video", "platform": platform,
                "url": url, "title": f"Busy dad workout {tag}", "text": f"Busy dad workout {tag}",
                "author": auth, "published_at": t - 3 * 86_400, "duration": 20.0,
                "enriched_at": t, "extra": {}, "niches": ["busy dad fitness"],
                "metrics": {"views": 180_000, "likes": 4000, "comments": 50, "shares": 20, "saves": 30},
            }]

        cfg_social = util.config()["social"]
        cfg_run_micros = int(round(cfg_social.get("max_usd_per_run", 2.0) * 1_000_000))
        cfg_total_micros = int(round(cfg_social.get("max_usd_total", 25.0) * 1_000_000))

        eff_run_cap = min(500_000, cfg_run_micros)
        run_cost = max(1, int(eff_run_cap * 0.4))
        run_actual = max(1, int(eff_run_cap * 0.35))
        prov_run = _FakeSearchProvider(
            platforms=("instagram", "tiktok"),
            max_cost=run_cost,
            actual_charge=run_actual,
            items_fn=one_item_per_search,
        )
        self._run_niche(
            db_path=os.path.join(d_run, "store.sqlite"),
            out_path=os.path.join(d_run, "refs.json"),
            ledger_path=ledger_run,
            yt_items=[],
            provider=prov_run,
            tags=("t1", "t2", "t3", "t4", "t5", "t6"),
            k=10,
            max_usd=round(eff_run_cap / 1_000_000, 6),
            free_only=False,
        )
        # 1st search reserves 40% (settles 35%), 2nd reserves 40% (settles 35% -> 70%), 3rd needs 40% > 30% remaining
        self.assertGreaterEqual(len(prov_run.calls), 1)
        self.assertLessEqual(prov_run.total_paid, eff_run_cap)
        self.assertEqual(prov_run.total_paid, 2 * run_actual)

        # Part B: Total cap across several runs sharing one ledger
        d_tot = self._run_dir("cap_total")
        shared_ledger = os.path.join(d_tot, "shared_ledger.jsonl")
        budget_left = min(1_500_000, cfg_total_micros, int(cfg_run_micros * 1.5))
        cost = max(1, int(budget_left * 0.4))
        per_run_usd = round(min(cfg_run_micros, int(cost * 1.5)) / 1_000_000, 6)

        if cfg_total_micros > budget_left:
            seed_led = spend.Ledger(shared_ledger, cfg_total_micros)
            prior_amt = cfg_total_micros - budget_left
            rid = seed_led.reserve(prior_amt, note="prior_runs")
            seed_led.settle(rid, prior_amt)

        prov_tot = _FakeSearchProvider(
            platforms=("instagram",),
            max_cost=cost,
            actual_charge=cost,
            items_fn=one_item_per_search,
        )
        run_tag_sets = [
            ("r1a", "r1b", "r1c"),
            ("r2a", "r2b", "r2c"),
            ("r3a", "r3b", "r3c"),
        ]
        paid_after_run = []
        for idx, tag_set in enumerate(run_tag_sets):
            self._run_niche(
                db_path=os.path.join(d_tot, f"store_{idx}.sqlite"),
                out_path=os.path.join(d_tot, f"refs_{idx}.json"),
                ledger_path=shared_ledger,
                yt_items=[],
                provider=prov_tot,
                tags=tag_set,
                k=10,
                max_usd=per_run_usd,
                free_only=False,
            )
            paid_after_run.append(prov_tot.total_paid)

        # Runs 1 and 2 can each pay at most 1 search (40% + 40% = 80% of remaining); run 3 cannot pay (20% < 40%)
        self.assertLessEqual(prov_tot.total_paid, budget_left)
        self.assertEqual(paid_after_run[2], paid_after_run[1])
        final_led = spend.Ledger(shared_ledger, cfg_total_micros)
        self.assertLessEqual(final_led.committed(), cfg_total_micros)
        self.assertLessEqual(final_led.spent(), cfg_total_micros)

    def test_e2e_second_run_same_search_not_paid_again(self):
        d = self._run_dir("cache_second_run")
        db_path = os.path.join(d, "store.sqlite")
        ledger_path = os.path.join(d, "ledger.jsonl")
        prov = _FakeSearchProvider(platforms=("instagram",), max_cost=200_000, actual_charge=200_000)

        rc1, data1 = self._run_niche(
            db_path=db_path,
            out_path=os.path.join(d, "refs_1.json"),
            ledger_path=ledger_path,
            yt_items=[],
            provider=prov,
            tags=("dadfit",),
            queries=("dad workout",),
            k=3,
            max_usd=1.0,
            free_only=False,
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(len(prov.calls), 1)
        self.assertEqual(prov.total_paid, 200_000)
        self.assertEqual(data1["spend"]["paid_search_micros_this_run"], 200_000)

        # Second run with same DB, ledger, and tag hits cache and pays 0
        rc2, data2 = self._run_niche(
            db_path=db_path,
            out_path=os.path.join(d, "refs_2.json"),
            ledger_path=ledger_path,
            yt_items=[],
            provider=prov,
            tags=("dadfit",),
            queries=("dad workout",),
            k=3,
            max_usd=1.0,
            free_only=False,
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(len(prov.calls), 1)
        self.assertEqual(prov.total_paid, 200_000)
        self.assertEqual(data2["spend"]["paid_search_micros_this_run"], 0)
        self.assertEqual(data2["status"], "ok")
        self.assertEqual(len(data2["references"]), 3)

    def test_e2e_free_only_never_calls_provider(self):
        d = self._run_dir("free_only")
        prov = _FakeSearchProvider(fail_if_called=True)
        rc, data = self._run_niche(
            db_path=os.path.join(d, "store.sqlite"),
            out_path=os.path.join(d, "refs.json"),
            ledger_path=os.path.join(d, "ledger.jsonl"),
            yt_items=[],
            tt_items=[],
            provider=prov,
            tags=("dadfit", "homeworkout"),
            k=5,
            max_usd=2.0,
            free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(prov.calls, [])
        self.assertEqual(prov.total_paid, 0)
        self.assertEqual(data["spend"]["paid_search_micros_this_run"], 0)
        self.assertEqual(data["status"], "not_enough_evidence")
        self.assertEqual(data["references"], [])

    def test_e2e_no_env_key_leaks_into_output_or_ledger(self):
        d = self._run_dir("no_secret_leak")
        out_path = os.path.join(d, "refs.json")
        ledger_path = os.path.join(d, "ledger.jsonl")
        secrets = {
            "APIFY_TOKEN": "apify_sentinel_key_9f8e7d6c5b4a",
            "SEARCH_API_KEY": "search_sentinel_key_1a2b3c4d5e6f",
            "LLM_API_KEY": "llm_sentinel_key_7a8b9c0d1e2f",
            "PUBLIK_API_KEY": "publik_sentinel_key_3c4d5e6f7a8b",
        }
        prov = _FakeSearchProvider(platforms=("instagram",), max_cost=100_000, actual_charge=80_000)
        rc, data = self._run_niche(
            db_path=os.path.join(d, "store.sqlite"),
            out_path=out_path,
            ledger_path=ledger_path,
            yt_items=[],
            provider=prov,
            tags=("dadfit",),
            k=3,
            max_usd=1.0,
            free_only=False,
            env_extra=secrets,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertTrue(os.path.exists(out_path))
        self.assertTrue(os.path.exists(ledger_path))

        with open(out_path, encoding="utf8") as f:
            out_text = f.read()
        with open(ledger_path, encoding="utf8") as f:
            ledger_text = f.read()
        self.assertTrue(ledger_text.strip())

        for env_name, secret_val in secrets.items():
            self.assertNotIn(secret_val, out_text, msg=f"{env_name} leaked into output file")
            self.assertNotIn(secret_val, ledger_text, msg=f"{env_name} leaked into spend ledger")

    def test_ruling_14_free_tiktok_called_only_when_accounts_named(self):
        # Part A: With no named accounts, the free TikTok collector is not called
        d_no = self._run_dir("ruling14_no_accounts")
        yt_items = [_yt_item(i, f"Home workout for busy dads {i}", views=50_000 + i * 1_000) for i in range(4)]
        tt_unused = [_tt_item(10 + i, f"TikTok dad routine {i}", author=f"tt_u_{i}") for i in range(3)]
        tt_calls_no = []
        rc_no, data_no = self._run_niche(
            db_path=os.path.join(d_no, "store.sqlite"),
            out_path=os.path.join(d_no, "refs.json"),
            ledger_path=os.path.join(d_no, "ledger.jsonl"),
            yt_items=yt_items,
            tt_items=tt_unused,
            tt_calls=tt_calls_no,
            tags=("dadfit",),
            queries=("dad workout",),
            accounts=(),
            k=4,
            free_only=True,
        )
        self.assertEqual(rc_no, 0)
        self.assertEqual(tt_calls_no, [])
        self.assertEqual(data_no["status"], "ok")
        self.assertEqual(len(data_no["references"]), 4)
        for ref in data_no["references"]:
            self.assertNotEqual(ref["platform"], "tiktok")

        # Part B: With named accounts, the free TikTok collector is called and its items are used
        d_yes = self._run_dir("ruling14_with_accounts")
        tt_accounts = ("tt_dad_1", "tt_dad_2", "tt_dad_3", "tt_dad_4")
        tt_named = [
            _tt_item(20 + i, f"Named TikTok dad routine {i}", author=acc, views=170_000 + i * 5_000)
            for i, acc in enumerate(tt_accounts)
        ]
        tt_calls_yes = []
        rc_yes, data_yes = self._run_niche(
            db_path=os.path.join(d_yes, "store.sqlite"),
            out_path=os.path.join(d_yes, "refs.json"),
            ledger_path=os.path.join(d_yes, "ledger.jsonl"),
            yt_items=[],
            tt_items=tt_named,
            tt_calls=tt_calls_yes,
            tags=("dadfit",),
            queries=("dad workout",),
            accounts=tt_accounts,
            k=3,
            free_only=True,
        )
        self.assertEqual(rc_yes, 0)
        self.assertEqual(len(tt_calls_yes), 1)
        self.assertEqual(data_yes["status"], "ok")
        self.assertEqual(len(data_yes["references"]), 3)
        for ref in data_yes["references"]:
            self.assertEqual(ref["platform"], "tiktok")
            self.assertIn(ref["author"], tt_accounts)

    def test_ruling_16_free_source_cache_health(self):
        # Part A: Healthy YouTube result (items present, no failures) is fetched once per round over two runs
        # With k=4 and 4 strong videos the pool is not below k, so no wide round runs (ruling 43).
        d_yt_ok = self._run_dir("ruling16_yt_healthy")
        db_yt_ok = os.path.join(d_yt_ok, "store.sqlite")
        led_yt_ok = os.path.join(d_yt_ok, "ledger.jsonl")
        yt_healthy = [_yt_item(i, f"Healthy dad workout {i}", views=50_000 + i * 1_000) for i in range(4)]
        yt_calls_ok = []
        rc1, data1 = self._run_niche(
            db_path=db_yt_ok,
            out_path=os.path.join(d_yt_ok, "refs_1.json"),
            ledger_path=led_yt_ok,
            yt_items=yt_healthy,
            yt_errors=[],
            yt_calls=yt_calls_ok,
            tags=("dadfit",),
            queries=("dad workout",),
            k=4,
            free_only=True,
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(yt_calls_ok, [False])
        self.assertEqual(data1["status"], "ok")
        self.assertEqual(len(data1["references"]), 4)

        rc2, data2 = self._run_niche(
            db_path=db_yt_ok,
            out_path=os.path.join(d_yt_ok, "refs_2.json"),
            ledger_path=led_yt_ok,
            yt_items=yt_healthy,
            yt_errors=[],
            yt_calls=yt_calls_ok,
            tags=("dadfit",),
            queries=("dad workout",),
            k=4,
            free_only=True,
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(yt_calls_ok, [False])
        self.assertEqual(data2["status"], "ok")
        self.assertEqual(len(data2["references"]), 4)

        # Part B: Poor YouTube result (> 1/4 reads failed) is used in run 1 and fetched again in run 2
        # With k=4 and 4 strong videos no wide round runs (ruling 43); the poor first round is fetched again in run 2.
        d_yt_poor = self._run_dir("ruling16_yt_poor")
        db_yt_poor = os.path.join(d_yt_poor, "store.sqlite")
        led_yt_poor = os.path.join(d_yt_poor, "ledger.jsonl")
        yt_poor_items = [_yt_item(10 + i, f"Partial dad workout {i}", views=50_000 + i * 1_000) for i in range(4)]
        yt_poor_errors = [
            "channel fail_ch_1: timeout",
            "channel fail_ch_2: timeout",
            "channel fail_ch_3: timeout",
            "channel fail_ch_4: timeout",
            "tag dadfit: timeout",
            "query home gym: timeout",
        ]
        yt_calls_poor = []
        rc_p1, data_p1 = self._run_niche(
            db_path=db_yt_poor,
            out_path=os.path.join(d_yt_poor, "refs_1.json"),
            ledger_path=led_yt_poor,
            yt_items=yt_poor_items,
            yt_errors=yt_poor_errors,
            yt_calls=yt_calls_poor,
            tags=("dadfit", "fitdad"),
            queries=("dad workout", "home gym"),
            k=4,
            free_only=True,
        )
        self.assertEqual(rc_p1, 0)
        self.assertEqual(yt_calls_poor, [False])
        self.assertEqual(data_p1["status"], "ok")
        self.assertEqual(len(data_p1["references"]), 4)

        rc_p2, data_p2 = self._run_niche(
            db_path=db_yt_poor,
            out_path=os.path.join(d_yt_poor, "refs_2.json"),
            ledger_path=led_yt_poor,
            yt_items=yt_poor_items,
            yt_errors=yt_poor_errors,
            yt_calls=yt_calls_poor,
            tags=("dadfit", "fitdad"),
            queries=("dad workout", "home gym"),
            k=4,
            free_only=True,
        )
        self.assertEqual(rc_p2, 0)
        self.assertEqual(yt_calls_poor, [False, False])
        self.assertEqual(data_p2["status"], "ok")
        self.assertEqual(len(data_p2["references"]), 4)

        # Part C: Empty YouTube result (no items) is not cached and is fetched again in run 2 (both normal and wide)
        d_yt_empty = self._run_dir("ruling16_yt_empty")
        db_yt_empty = os.path.join(d_yt_empty, "store.sqlite")
        led_yt_empty = os.path.join(d_yt_empty, "ledger.jsonl")
        yt_calls_empty = []
        rc_e1, data_e1 = self._run_niche(
            db_path=db_yt_empty,
            out_path=os.path.join(d_yt_empty, "refs_1.json"),
            ledger_path=led_yt_empty,
            yt_items=[],
            yt_errors=[],
            yt_calls=yt_calls_empty,
            tags=("dadfit",),
            queries=("dad workout",),
            k=4,
            free_only=True,
        )
        self.assertEqual(rc_e1, 0)
        self.assertEqual(yt_calls_empty, [False, True])
        self.assertEqual(data_e1["status"], "not_enough_evidence")

        rc_e2, data_e2 = self._run_niche(
            db_path=db_yt_empty,
            out_path=os.path.join(d_yt_empty, "refs_2.json"),
            ledger_path=led_yt_empty,
            yt_items=[],
            yt_errors=[],
            yt_calls=yt_calls_empty,
            tags=("dadfit",),
            queries=("dad workout",),
            k=4,
            free_only=True,
        )
        self.assertEqual(rc_e2, 0)
        self.assertEqual(yt_calls_empty, [False, True, False, True])
        self.assertEqual(data_e2["status"], "not_enough_evidence")

        # Part D: Healthy TikTok result is fetched once; poor TikTok result (> 1/4 accounts failed) is fetched twice
        d_tt_ok = self._run_dir("ruling16_tt_healthy")
        db_tt_ok = os.path.join(d_tt_ok, "store.sqlite")
        led_tt_ok = os.path.join(d_tt_ok, "ledger.jsonl")
        tt_ok_accounts = ("tt_h1", "tt_h2", "tt_h3", "tt_h4")
        tt_ok_items = [
            _tt_item(30 + i, f"Healthy TikTok dad workout {i}", author=acc, views=170_000 + i * 5_000)
            for i, acc in enumerate(tt_ok_accounts)
        ]
        tt_calls_ok = []
        rc_t1, data_t1 = self._run_niche(
            db_path=db_tt_ok,
            out_path=os.path.join(d_tt_ok, "refs_1.json"),
            ledger_path=led_tt_ok,
            yt_items=[],
            tt_items=tt_ok_items,
            tt_errors=[],
            tt_calls=tt_calls_ok,
            accounts=tt_ok_accounts,
            k=3,
            free_only=True,
        )
        self.assertEqual(rc_t1, 0)
        self.assertEqual(len(tt_calls_ok), 1)
        self.assertEqual(data_t1["status"], "ok")
        self.assertEqual(len(data_t1["references"]), 3)

        rc_t2, data_t2 = self._run_niche(
            db_path=db_tt_ok,
            out_path=os.path.join(d_tt_ok, "refs_2.json"),
            ledger_path=led_tt_ok,
            yt_items=[],
            tt_items=tt_ok_items,
            tt_errors=[],
            tt_calls=tt_calls_ok,
            accounts=tt_ok_accounts,
            k=3,
            free_only=True,
        )
        self.assertEqual(rc_t2, 0)
        self.assertEqual(len(tt_calls_ok), 1)
        self.assertEqual(data_t2["status"], "ok")
        self.assertEqual(len(data_t2["references"]), 3)

        d_tt_poor = self._run_dir("ruling16_tt_poor")
        db_tt_poor = os.path.join(d_tt_poor, "store.sqlite")
        led_tt_poor = os.path.join(d_tt_poor, "ledger.jsonl")
        tt_poor_accounts = ("tt_p1", "tt_p2", "tt_p3", "tt_p4", "tt_p5", "tt_p6")
        tt_poor_items = [
            _tt_item(40 + i, f"Partial TikTok dad workout {i}", author=acc, views=170_000 + i * 5_000)
            for i, acc in enumerate(tt_poor_accounts[:3])
        ]
        tt_poor_errors = [
            "@tt_p4: timeout",
            "@tt_p5: timeout",
            "@tt_p6: timeout",
        ]
        tt_calls_poor = []
        rc_tp1, data_tp1 = self._run_niche(
            db_path=db_tt_poor,
            out_path=os.path.join(d_tt_poor, "refs_1.json"),
            ledger_path=led_tt_poor,
            yt_items=[],
            tt_items=tt_poor_items,
            tt_errors=tt_poor_errors,
            tt_calls=tt_calls_poor,
            accounts=tt_poor_accounts,
            k=3,
            free_only=True,
        )
        self.assertEqual(rc_tp1, 0)
        self.assertEqual(len(tt_calls_poor), 1)
        self.assertEqual(data_tp1["status"], "ok")
        self.assertEqual(len(data_tp1["references"]), 3)

        rc_tp2, data_tp2 = self._run_niche(
            db_path=db_tt_poor,
            out_path=os.path.join(d_tt_poor, "refs_2.json"),
            ledger_path=led_tt_poor,
            yt_items=[],
            tt_items=tt_poor_items,
            tt_errors=tt_poor_errors,
            tt_calls=tt_calls_poor,
            accounts=tt_poor_accounts,
            k=3,
            free_only=True,
        )
        self.assertEqual(rc_tp2, 0)
        self.assertEqual(len(tt_calls_poor), 2)
        self.assertEqual(data_tp2["status"], "ok")
        self.assertEqual(len(data_tp2["references"]), 3)

    def test_ruling_17_not_enough_evidence_exits_zero_and_reports_failed_model_calls(self):
        yt_items = [_yt_item(i, f"Home workout for busy dads {i}", views=50_000 + i * 2_000) for i in range(5)]

        # Part A: Failed model reply gives not_enough_evidence, exit code 0, and "model calls failed" in why
        d_fail = self._run_dir("ruling17_model_fail")
        rc_fail, data_fail = self._run_niche(
            db_path=os.path.join(d_fail, "store.sqlite"),
            out_path=os.path.join(d_fail, "refs.json"),
            ledger_path=os.path.join(d_fail, "ledger.jsonl"),
            yt_items=yt_items,
            chat_fn=lambda *a, **kw: "",
            k=5,
            free_only=True,
        )
        self.assertEqual(rc_fail, 0)
        self.assertEqual(data_fail["status"], "not_enough_evidence")
        self.assertEqual(data_fail["references"], [])
        self.assertIn("model calls failed", data_fail["why"])
        db = _fresh_db(d_fail, "store.sqlite")
        try:
            self.assertEqual(niche.check(db, data_fail), [])
        finally:
            db.close()

        # Part B: Honest not_enough_evidence without model failures also exits 0 and does not claim model failure
        d_dead = self._run_dir("ruling17_dead_links")
        rc_dead, data_dead = self._run_niche(
            db_path=os.path.join(d_dead, "store.sqlite"),
            out_path=os.path.join(d_dead, "refs.json"),
            ledger_path=os.path.join(d_dead, "ledger.jsonl"),
            yt_items=yt_items,
            links_ok_fn=lambda url: False,
            k=5,
            free_only=True,
        )
        self.assertEqual(rc_dead, 0)
        self.assertEqual(data_dead["status"], "not_enough_evidence")
        self.assertEqual(data_dead["references"], [])
        self.assertNotIn("model calls failed", data_dead["why"])

    def test_ruling_21_unusable_json_list_counts_as_failed_model_call(self):
        yt_items = [_yt_item(i, f"Home workout for busy dads {i}", views=50_000 + i * 2_000) for i in range(5)]

        bad_replies = (
            ("prose", "Sorry, I cannot rate these videos right now."),
            ("json_object", json.dumps({"id": "V1", "relevance": 5, "sure": 0.95, "reason": "fits busy dad fitness"})),
            ("truncated_json", '[{"id": "V1", "relevance": 5, "sure": 0.9'),
        )
        for label, bad_reply in bad_replies:
            with self.subTest(case=label):
                d = self._run_dir(f"ruling21_{label}")
                desc_i = [0]

                def chat_bad(stage, content, *args, _reply=bad_reply, _desc=desc_i, **kwargs):
                    if stage == "describe":
                        _desc[0] += 1
                        return _default_describe_reply(_desc[0])
                    return _reply

                rc, data = self._run_niche(
                    db_path=os.path.join(d, "store.sqlite"),
                    out_path=os.path.join(d, "refs.json"),
                    ledger_path=os.path.join(d, "ledger.jsonl"),
                    yt_items=yt_items,
                    chat_fn=chat_bad,
                    k=5,
                    free_only=True,
                )
                self.assertEqual(rc, 0)
                self.assertEqual(data["status"], "not_enough_evidence")
                self.assertEqual(data["references"], [])
                self.assertIn("model calls failed", data["why"])
                self.assertRegex(data["why"], r"\([1-9]\d* model calls failed\)")
                db = _fresh_db(d, "store.sqlite")
                try:
                    self.assertEqual(niche.check(db, data), [])
                finally:
                    db.close()

        # Strong judge returning no usable JSON list after uncertain light judgements also counts as failed
        d_strong = self._run_dir("ruling21_strong_prose")
        stages_seen = []
        desc_strong = [0]

        def chat_strong_bad(stage, content, *args, **kwargs):
            stages_seen.append(stage)
            if stage == "describe":
                desc_strong[0] += 1
                return _default_describe_reply(desc_strong[0])
            if stage == "judge":
                sections = _parse_batch_sections(content)
                return json.dumps([
                    {"id": bid, "relevance": 2, "sure": 0.4, "reason": "maybe fits busy dad fitness"}
                    for bid, _ in sections
                ])
            return "Unable to produce structured output for these videos."

        rc_s, data_s = self._run_niche(
            db_path=os.path.join(d_strong, "store.sqlite"),
            out_path=os.path.join(d_strong, "refs.json"),
            ledger_path=os.path.join(d_strong, "ledger.jsonl"),
            yt_items=yt_items,
            chat_fn=chat_strong_bad,
            k=5,
            free_only=True,
        )
        self.assertIn("judge_strong", stages_seen)
        self.assertEqual(rc_s, 0)
        self.assertEqual(data_s["status"], "not_enough_evidence")
        self.assertEqual(data_s["references"], [])
        self.assertIn("model calls failed", data_s["why"])
        self.assertRegex(data_s["why"], r"\([1-9]\d* model calls failed\)")
        db_s = _fresh_db(d_strong, "store.sqlite")
        try:
            self.assertEqual(niche.check(db_s, data_s), [])
        finally:
            db_s.close()

        # Control: valid JSON list of off-niche judgements is not a failed model call
        d_ok = self._run_dir("ruling21_valid_off_niche")
        desc_ok = [0]

        def chat_off_niche(stage, content, *args, **kwargs):
            if stage == "describe":
                desc_ok[0] += 1
                return _default_describe_reply(desc_ok[0])
            sections = _parse_batch_sections(content)
            return json.dumps([
                {"id": bid, "relevance": 0, "sure": 0.95, "reason": "off niche video"}
                for bid, _ in sections
            ])

        rc_ok, data_ok = self._run_niche(
            db_path=os.path.join(d_ok, "store.sqlite"),
            out_path=os.path.join(d_ok, "refs.json"),
            ledger_path=os.path.join(d_ok, "ledger.jsonl"),
            yt_items=yt_items,
            chat_fn=chat_off_niche,
            k=5,
            free_only=True,
        )
        self.assertEqual(rc_ok, 0)
        self.assertEqual(data_ok["status"], "not_enough_evidence")
        self.assertEqual(data_ok["references"], [])
        self.assertNotIn("model calls failed", data_ok["why"])

    def test_ruling_22_no_keys_stops_before_fetch_and_never_signs_in(self):
        def _forbid(name):
            def _fail(*args, **kwargs):
                raise AssertionError(f"{name} must not be called")
            return _fail

        def _clean_env(db_path, empty_home, extra=None):
            env = dict(os.environ)
            env["HOME"] = empty_home
            if os.name == "nt":
                env["USERPROFILE"] = empty_home
            env["OCR_DB"] = db_path
            for var in (
                "LLM_API_KEY",
                "LLM_COMMAND",
                "PUBLIK_API_KEY",
                "APIFY_TOKEN",
                "SEARCH_API_KEY",
                "SEARCH_PROVIDER",
                "PUBLIK_SELF_TEST",
                "XDG_CONFIG_HOME",
                "XDG_DATA_HOME",
            ):
                env.pop(var, None)
            if extra:
                env.update(extra)
            return env

        scenarios = (
            ("default_paid_allowed", False, ["dadfit"], ["dad workout"], ["fitdad"], None),
            ("free_only", True, ["dadfit"], ["dad workout"], ["fitdad"], None),
            ("no_tags_or_queries", False, [], [], [], None),
            ("apify_only_no_llm_key", False, ["dadfit"], ["dad workout"], ["fitdad"], {"APIFY_TOKEN": "apify_only_key_no_llm"}),
        )

        for label, free_only, tags, queries, accounts, extra_env in scenarios:
            with self.subTest(scenario=label):
                d = self._run_dir(f"ruling22_{label}")
                empty_home = os.path.join(d, "home")
                os.makedirs(empty_home, exist_ok=True)
                db_path = os.path.join(d, "store.sqlite")
                out_path = os.path.join(d, "refs.json")
                ledger_path = os.path.join(d, "ledger.jsonl")
                env = _clean_env(db_path, empty_home, extra=extra_env)

                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
                    stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
                    stack.enter_context(mock.patch.object(publik, "provision", side_effect=_forbid("researcher.publik.provision")))
                    stack.enter_context(mock.patch.object(publik, "ensure_signed_in", side_effect=_forbid("researcher.publik.ensure_signed_in")))
                    stack.enter_context(mock.patch.object(account, "gate", side_effect=_forbid("researcher.account.gate")))
                    for mod in (niche, llm, account):
                        for fn_name in ("provision", "ensure_signed_in", "gate"):
                            if hasattr(mod, fn_name):
                                stack.enter_context(mock.patch.object(mod, fn_name, side_effect=_forbid(f"{mod.__name__}.{fn_name}")))
                    stack.enter_context(mock.patch.object(video_collectors, "youtube", side_effect=_forbid("video.youtube")))
                    stack.enter_context(mock.patch.object(video_collectors, "tiktok", side_effect=_forbid("video.tiktok")))
                    stack.enter_context(mock.patch.object(social, "search_one", side_effect=_forbid("social.search_one")))
                    if hasattr(social, "collect"):
                        stack.enter_context(mock.patch.object(social, "collect", side_effect=_forbid("social.collect")))
                    stack.enter_context(mock.patch.object(llm, "chat", side_effect=_forbid("llm.chat")))
                    stack.enter_context(mock.patch.object(links, "check_many", side_effect=_forbid("links.check_many")))
                    stack.enter_context(mock.patch.object(describe, "frames_for", side_effect=_forbid("describe.frames_for")))
                    stack.enter_context(mock.patch.object(urllib.request, "urlopen", side_effect=_forbid("urllib.request.urlopen")))
                    stack.enter_context(contextlib.redirect_stdout(out_buf))
                    stack.enter_context(contextlib.redirect_stderr(err_buf))
                    rc = niche.run(
                        "busy dad fitness",
                        app_slug=None,
                        tags=list(tags),
                        queries=list(queries),
                        accounts=list(accounts),
                        k=4,
                        max_usd=1.0,
                        free_only=free_only,
                        out_path=out_path,
                        ledger_path=ledger_path,
                    )

                self.assertEqual(rc, 1)
                combined = out_buf.getvalue() + "\n" + err_buf.getvalue()
                self.assertIn("LLM_API_KEY", combined)
                self.assertIn("LLM_COMMAND", combined)
                self.assertIn("researcher signin", combined)

        # With LLM_API_KEY set (and no stored publik key), niche.run succeeds and never signs in or registers a key
        d_api = self._run_dir("ruling22_with_llm_api_key")
        yt_items = [_yt_item(i, f"Home workout for busy dads {i}", views=50_000 + i * 1_000) for i in range(4)]
        rc_api, data_api = self._run_niche(
            db_path=os.path.join(d_api, "store.sqlite"),
            out_path=os.path.join(d_api, "refs.json"),
            ledger_path=os.path.join(d_api, "ledger.jsonl"),
            yt_items=yt_items,
            k=4,
            free_only=True,
        )
        self.assertEqual(rc_api, 0)
        self.assertEqual(data_api["status"], "ok")

        # With LLM_COMMAND set (and LLM_API_KEY unset, no stored publik key), niche.run runs and never signs in
        d_cmd = self._run_dir("ruling22_with_llm_command")
        empty_home_cmd = os.path.join(d_cmd, "home")
        os.makedirs(empty_home_cmd, exist_ok=True)
        cmd_val = sys.executable if " " not in sys.executable else shlex.quote(sys.executable)
        cmd_env = _clean_env(os.path.join(d_cmd, "store.sqlite"), empty_home_cmd, extra={"LLM_COMMAND": cmd_val})
        with mock.patch.dict(os.environ, cmd_env, clear=True):
            rc_cmd, data_cmd = self._run_niche(
                db_path=os.path.join(d_cmd, "store.sqlite"),
                out_path=os.path.join(d_cmd, "refs.json"),
                ledger_path=os.path.join(d_cmd, "ledger.jsonl"),
                yt_items=yt_items,
                k=4,
                free_only=True,
            )
        self.assertEqual(rc_cmd, 0)
        self.assertEqual(data_cmd["status"], "ok")

    def _assert_wide_decision(self, decisions, expected_pool, k):
        # Ruling 43: the wide round is recorded as "free, wider: strong pool N < k" (the precise round of
        # ruling 42 has its own "free, precise" entry and is not counted here).
        wide_decs = [
            d for d in decisions
            if d.get("action") == "search" and d.get("platform") == "youtube"
            and str(d.get("why", "")).startswith("free, wider")
        ]
        self.assertEqual(len(wide_decs), 1, msg=f"expected exactly one wide youtube decision, got {decisions!r}")
        d = wide_decs[0]
        self.assertEqual(d.get("why"), f"free, wider: strong pool {expected_pool} < {k}")
        return decisions.index(d)

    def test_ruling_23_small_pool_asks_wide_once_before_paid_and_records_decision(self):
        d = self._run_dir("ruling23_small_pool")
        db_path = os.path.join(d, "store.sqlite")
        out_path = os.path.join(d, "refs.json")
        ledger_path = os.path.join(d, "ledger.jsonl")

        first_items = [_yt_item(i, f"Busy dad routine first {i}", views=50_000 + i * 1_000) for i in range(2)]
        wide_items = [_yt_item(100, "Busy dad routine wide 100", views=60_000)]
        events = []
        yt_calls = []

        def yt_fn(db, wide=False):
            events.append("yt_wide" if wide else "yt_normal")
            return (copy.deepcopy(wide_items), []) if wide else (copy.deepcopy(first_items), [])

        def paid_items(platform, tag, limit, call_no):
            events.append(f"paid:{platform}:{tag}")
            t = int(time.time())
            short = "ig" if platform == "instagram" else "tt"
            count = 1 if call_no == 1 else 6
            out = []
            for i in range(count):
                auth = f"paid_r23_{call_no}_{i}"
                url = (
                    f"https://instagram.com/reel/r23_{call_no}_{i}"
                    if platform == "instagram"
                    else f"https://tiktok.com/@{auth}/video/r23_{call_no}_{i}"
                )
                cap = f"Busy dad home workout paid {call_no} {i}"
                out.append({
                    "id": f"{short}:r23_{call_no}_{i}",
                    "kind": "video",
                    "platform": platform,
                    "url": url,
                    "title": cap[:120],
                    "text": cap,
                    "author": auth,
                    "published_at": t - (3 + i) * 86_400,
                    "duration": 21.0,
                    "enriched_at": t,
                    "extra": {},
                    "niches": ["busy dad fitness"],
                    "metrics": {
                        "views": 180_000 + i * 5_000,
                        "likes": 4_500 + i * 100,
                        "comments": 50 + i,
                        "shares": 20 + i,
                        "saves": 30 + i,
                    },
                })
            return out

        prov = _FakeSearchProvider(
            platforms=("instagram", "tiktok"),
            max_cost=50_000,
            actual_charge=40_000,
            items_fn=paid_items,
        )
        rc, data = self._run_niche(
            db_path=db_path,
            out_path=out_path,
            ledger_path=ledger_path,
            yt_calls=yt_calls,
            yt_fn=yt_fn,
            provider=prov,
            tags=("dadfit", "homeworkout"),
            queries=("dad workout",),
            k=3,
            max_usd=2.0,
            free_only=False,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 3)
        self.assertEqual(yt_calls, [False, True])
        self.assertGreaterEqual(len(prov.calls), 2)
        self.assertEqual(events[0], "yt_normal")
        self.assertEqual(events[1], "yt_wide")
        self.assertEqual(events.count("yt_wide"), 1)
        paid_indices = [idx for idx, ev in enumerate(events) if ev.startswith("paid:")]
        self.assertTrue(paid_indices)
        self.assertLess(events.index("yt_wide"), min(paid_indices))

        wide_dec_idx = self._assert_wide_decision(data["decisions"], expected_pool=2, k=3)
        paid_dec_indices = [
            idx for idx, dec in enumerate(data["decisions"])
            if dec.get("action") == "search" and dec.get("platform") in ("instagram", "tiktok")
        ]
        self.assertTrue(paid_dec_indices)
        self.assertLess(wide_dec_idx, min(paid_dec_indices))

        old_path = D.DB_PATH
        D.DB_PATH = db_path
        try:
            db = D.connect()
            try:
                self.assertEqual(niche.check(db, data), [])
            finally:
                db.close()
        finally:
            D.DB_PATH = old_path

    def test_ruling_23_full_pool_never_asks_wide(self):
        for count in (9, 10):
            with self.subTest(pool_size=count):
                d = self._run_dir(f"ruling23_full_{count}")
                yt_items = [_yt_item(i, f"Busy dad full pool workout {i}", views=50_000 + i * 1_000) for i in range(count)]
                yt_calls = []
                prov = _FakeSearchProvider(fail_if_called=True)
                rc, data = self._run_niche(
                    db_path=os.path.join(d, "store.sqlite"),
                    out_path=os.path.join(d, "refs.json"),
                    ledger_path=os.path.join(d, "ledger.jsonl"),
                    yt_items=yt_items,
                    yt_calls=yt_calls,
                    provider=prov,
                    tags=("dadfit",),
                    queries=("dad workout",),
                    k=3,
                    max_usd=2.0,
                    free_only=False,
                )
                self.assertEqual(rc, 0)
                self.assertEqual(data["status"], "ok")
                self.assertEqual(len(data["references"]), 3)
                self.assertEqual(yt_calls, [False])
                self.assertEqual(prov.calls, [])
                yt_decs = [dec for dec in data["decisions"] if dec.get("platform") == "youtube"]
                self.assertEqual(yt_decs, [])

    def test_ruling_23_free_only_still_asks_wide(self):
        d = self._run_dir("ruling23_free_only")
        first_items = [_yt_item(i, f"Busy dad free first {i}", views=40_000 + i * 1_000) for i in range(2)]
        wide_items = [_yt_item(100 + i, f"Busy dad free wide {i}", views=120_000 + i * 5_000) for i in range(3)]
        yt_calls = []
        prov = _FakeSearchProvider(fail_if_called=True)
        rc, data = self._run_niche(
            db_path=os.path.join(d, "store.sqlite"),
            out_path=os.path.join(d, "refs.json"),
            ledger_path=os.path.join(d, "ledger.jsonl"),
            yt_items=first_items,
            yt_wide_items=wide_items,
            yt_calls=yt_calls,
            provider=prov,
            tags=("dadfit",),
            queries=("dad workout",),
            k=4,
            free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(yt_calls, [False, True])
        self.assertEqual(prov.calls, [])
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)
        self._assert_wide_decision(data["decisions"], expected_pool=2, k=4)
        wide_ids = {it["id"] for it in wide_items}
        ref_ids = {ref["id"] for ref in data["references"]}
        self.assertTrue(ref_ids & wide_ids)

    def test_ruling_23_wide_on_niche_videos_recommended_and_stop_paid_search(self):
        d = self._run_dir("ruling23_wide_stops_paid")
        db_path = os.path.join(d, "store.sqlite")
        first_items = [_yt_item(i, f"Busy dad small first {i}", views=40_000 + i * 1_000) for i in range(2)]
        wide_items = [
            _yt_item(200 + i, f"Busy dad breakout wide {i}", views=160_000 + i * 5_000, channel_median=10_000, channel_count=10)
            for i in range(8)
        ]
        yt_calls = []
        prov = _FakeSearchProvider(fail_if_called=True)
        rc, data = self._run_niche(
            db_path=db_path,
            out_path=os.path.join(d, "refs.json"),
            ledger_path=os.path.join(d, "ledger.jsonl"),
            yt_items=first_items,
            yt_wide_items=wide_items,
            yt_calls=yt_calls,
            provider=prov,
            tags=("dadfit", "homeworkout"),
            queries=("dad workout",),
            k=3,
            max_usd=2.0,
            free_only=False,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(yt_calls, [False, True])
        self.assertEqual(prov.calls, [])
        self.assertEqual(data["spend"]["paid_search_micros_this_run"], 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 3)
        self._assert_wide_decision(data["decisions"], expected_pool=2, k=3)
        paid_decs = [
            dec for dec in data["decisions"]
            if dec.get("action") == "search" and dec.get("platform") in ("instagram", "tiktok")
        ]
        self.assertEqual(paid_decs, [])

        wide_ids = {it["id"] for it in wide_items}
        ref_ids = {ref["id"] for ref in data["references"]}
        self.assertTrue(ref_ids <= wide_ids)

        old_path = D.DB_PATH
        D.DB_PATH = db_path
        try:
            db = D.connect()
            try:
                self.assertEqual(niche.check(db, data), [])
            finally:
                db.close()
        finally:
            D.DB_PATH = old_path

    def test_ruling_23_wide_round_exception_does_not_stop_run(self):
        # Case A: free_only run still succeeds with first-round items when wide raises
        d_free = self._run_dir("ruling23_wide_raises_free")
        db_free = os.path.join(d_free, "store.sqlite")
        first_free = [_yt_item(i, f"Busy dad steady workout {i}", views=50_000 + i * 1_000) for i in range(4)]
        yt_calls_free = []

        def yt_raise_free(db, wide=False):
            if wide:
                raise RuntimeError("wide youtube failed")
            return copy.deepcopy(first_free), []

        rc_f, data_f = self._run_niche(
            db_path=db_free,
            out_path=os.path.join(d_free, "refs.json"),
            ledger_path=os.path.join(d_free, "ledger.jsonl"),
            yt_calls=yt_calls_free,
            yt_fn=yt_raise_free,
            tags=("dadfit",),
            queries=("dad workout",),
            k=6,
            free_only=True,
        )
        self.assertEqual(rc_f, 0)
        self.assertEqual(yt_calls_free, [False, True])
        # Ruling 43: pool 4 < k 6, so the wide round runs (and raises); the 4 first-round references stay.
        self.assertEqual(data_f["status"], "partial")
        self.assertEqual(len(data_f["references"]), 4)

        old_path = D.DB_PATH
        D.DB_PATH = db_free
        try:
            db = D.connect()
            try:
                self.assertEqual(niche.check(db, data_f), [])
            finally:
                db.close()
        finally:
            D.DB_PATH = old_path

        # Case B: paid-enabled run continues into paid search when wide raises
        d_paid = self._run_dir("ruling23_wide_raises_paid")
        db_paid = os.path.join(d_paid, "store.sqlite")
        first_paid = [_yt_item(1, "Busy dad single first", views=50_000)]
        yt_calls_paid = []

        def yt_raise_paid(db, wide=False):
            if wide:
                raise RuntimeError("wide youtube exploded")
            return copy.deepcopy(first_paid), []

        prov = _FakeSearchProvider(max_cost=50_000, actual_charge=40_000)
        rc_p, data_p = self._run_niche(
            db_path=db_paid,
            out_path=os.path.join(d_paid, "refs.json"),
            ledger_path=os.path.join(d_paid, "ledger.jsonl"),
            yt_calls=yt_calls_paid,
            yt_fn=yt_raise_paid,
            provider=prov,
            tags=("dadfit",),
            queries=("dad workout",),
            k=3,
            max_usd=2.0,
            free_only=False,
        )
        self.assertEqual(rc_p, 0)
        self.assertEqual(yt_calls_paid, [False, True])
        self.assertGreaterEqual(len(prov.calls), 1)
        self.assertEqual(data_p["status"], "ok")
        self.assertEqual(len(data_p["references"]), 3)

        D.DB_PATH = db_paid
        try:
            db = D.connect()
            try:
                self.assertEqual(niche.check(db, data_p), [])
            finally:
                db.close()
        finally:
            D.DB_PATH = old_path

    def test_ruling_23_healthy_wide_result_cached_across_second_run(self):
        d = self._run_dir("ruling23_wide_cache")
        db_path = os.path.join(d, "store.sqlite")
        ledger_path = os.path.join(d, "ledger.jsonl")
        # 2 first-round + 4 wide-round = 6 < 3*3 = 9, so run 2 also triggers the wide lookup and must hit cache.
        first_items = [_yt_item(i, f"Busy dad cached first {i}", views=40_000 + i * 1_000) for i in range(2)]
        wide_items = [_yt_item(300 + i, f"Busy dad cached wide {i}", views=150_000 + i * 5_000) for i in range(4)]
        wide_ids = {it["id"] for it in wide_items}
        yt_calls = []

        rc1, data1 = self._run_niche(
            db_path=db_path,
            out_path=os.path.join(d, "refs_1.json"),
            ledger_path=ledger_path,
            yt_items=first_items,
            yt_wide_items=wide_items,
            yt_errors=[],
            yt_wide_errors=[],
            yt_calls=yt_calls,
            tags=("dadfit",),
            queries=("dad workout",),
            k=3,
            free_only=True,
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(yt_calls, [False, True])
        self.assertEqual(data1["status"], "ok")
        self.assertEqual(len(data1["references"]), 3)
        self.assertTrue({ref["id"] for ref in data1["references"]} <= wide_ids)

        rc2, data2 = self._run_niche(
            db_path=db_path,
            out_path=os.path.join(d, "refs_2.json"),
            ledger_path=ledger_path,
            yt_items=first_items,
            yt_wide_items=wide_items,
            yt_errors=[],
            yt_wide_errors=[],
            yt_calls=yt_calls,
            tags=("dadfit",),
            queries=("dad workout",),
            k=3,
            free_only=True,
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(yt_calls, [False, True])
        self.assertEqual(data2["status"], "ok")
        self.assertEqual(len(data2["references"]), 3)
        self.assertTrue({ref["id"] for ref in data2["references"]} <= wide_ids)

        old_path = D.DB_PATH
        D.DB_PATH = db_path
        try:
            db = D.connect()
            try:
                self.assertEqual(niche.check(db, data2), [])
            finally:
                db.close()
        finally:
            D.DB_PATH = old_path

    def test_ruling_25_and_26_evals_holds_each_final_judgement_of_a_run(self):
        d = self._run_dir("ruling25_26_evals")
        db_path = os.path.join(d, "store.sqlite")
        ledger_path = os.path.join(d, "ledger.jsonl")

        # 8 videos:
        # yt:0..yt:5 and yt:7 pass numeric gate; yt:6 fails numeric gate (views=250) and is never judged.
        # yt:0 carries a distinctive view count (731492) to verify views are never sent to judge prompts (Ruling 25).
        yt_items = [
            _yt_item(0, "Alpha busy dad bodyweight routine", views=731_492),
            _yt_item(1, "Bravo dad morning mobility circuit", views=55_000),
            _yt_item(2, "Charlie ambiguous dad clip escalated strong", views=60_000),
            _yt_item(3, "Delta weak clip escalated then rejected", views=58_000),
            _yt_item(4, "Echo baking pie recipe off niche", views=52_000),
            _yt_item(5, "Foxtrot dad stretch with invented stat", views=54_000),
            _yt_item(6, "Golf low views ungated clip", views=250),
            _yt_item(7, "Hotel uncertain clip omitted by strong", views=56_000),
        ]
        judge_prompts = []
        desc_i = [0]

        def chat_run1(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
            if stage == "describe":
                desc_i[0] += 1
                return _default_describe_reply(desc_i[0])
            text = _content_text(content)
            if stage in ("judge", "judge_strong"):
                judge_prompts.append((stage, text, str(system or "")))
            sections = _parse_batch_sections(content)
            out = []
            if stage == "judge":
                for bid, chunk in sections:
                    low = chunk.lower()
                    if "alpha" in low:
                        out.append({"id": bid, "relevance": 5, "sure": 0.95, "reason": "Direct fit for busy dads"})
                    elif "bravo" in low:
                        out.append({"id": bid, "relevance": 4, "sure": 0.9, "reason": "Helpful dad mobility routine"})
                    elif "charlie" in low:
                        out.append({"id": bid, "relevance": 3, "sure": 0.5, "reason": "Unsure from caption alone"})
                    elif "delta" in low:
                        out.append({"id": bid, "relevance": 2, "sure": 0.5, "reason": "Loosely related caption"})
                    elif "echo" in low:
                        out.append({"id": bid, "relevance": 0, "sure": 0.95, "reason": "Baking tutorial off niche"})
                    elif "foxtrot" in low:
                        out.append({"id": bid, "relevance": 4, "sure": 0.9, "reason": "Claims 888999 reps"})
                    elif "hotel" in low:
                        out.append({"id": bid, "relevance": 3, "sure": 0.5, "reason": "Light guess kept on omit"})
                return json.dumps(out)
            if stage == "judge_strong":
                for bid, chunk in sections:
                    low = chunk.lower()
                    if "charlie" in low:
                        out.append({"id": bid, "relevance": 5, "sure": 0.95, "reason": "Strong frame match for dads"})
                    elif "delta" in low:
                        out.append({"id": bid, "relevance": 1, "sure": 0.9, "reason": "Weak off-topic gym vlog"})
                    # Hotel is intentionally omitted from strong reply so its final judgement stays light.
                return json.dumps(out)
            return "{}"

        rc1, data1 = self._run_niche(
            db_path=db_path,
            out_path=os.path.join(d, "refs_1.json"),
            ledger_path=ledger_path,
            yt_items=yt_items,
            yt_wide_items=[],
            chat_fn=chat_run1,
            k=4,
            free_only=True,
        )
        self.assertEqual(rc1, 0)
        self.assertIn(data1["status"], ("ok", "partial"))

        # Ruling 25: views are never part of the judge or judge_strong prompt
        self.assertTrue(any(st == "judge" for st, _, _ in judge_prompts))
        self.assertTrue(any(st == "judge_strong" for st, _, _ in judge_prompts))
        for stage, body, sys_txt in judge_prompts:
            combined = body + "\n" + sys_txt
            self.assertNotIn("731492", combined, msg=f"raw views leaked into {stage} prompt")
            self.assertNotIn("731,492", combined, msg=f"formatted views leaked into {stage} prompt")

        # Ruling 26: evals holds every final judgement of run 1
        old_path = D.DB_PATH
        D.DB_PATH = db_path
        try:
            db = D.connect()
            try:
                self.assertEqual(niche.check(db, data1), [])
                run1_row = db.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()
                self.assertIsNotNone(run1_row)
                run1_id = run1_row["id"]

                eval_rows = db.execute(
                    "SELECT run_id, target_id, app, relevance, reason, angle FROM evals WHERE run_id=?",
                    (run1_id,),
                ).fetchall()
                by_tid = {r["target_id"]: r for r in eval_rows}

                # All 7 gated videos were judged; ungated yt:6 was never judged and is absent
                self.assertEqual(set(by_tid.keys()), {"yt:0", "yt:1", "yt:2", "yt:3", "yt:4", "yt:5", "yt:7"})
                self.assertNotIn("yt:6", by_tid)

                slugs_seen = {r["app"] for r in eval_rows}
                self.assertEqual(len(slugs_seen), 1)
                niche_slug = next(iter(slugs_seen))
                self.assertIsInstance(niche_slug, str)
                self.assertTrue(niche_slug.strip())

                expected_run1 = {
                    "yt:0": (5, "Direct fit for busy dads", "light"),
                    "yt:1": (4, "Helpful dad mobility routine", "light"),
                    "yt:2": (5, "Strong frame match for dads", "strong"),
                    "yt:3": (1, "Weak off-topic gym vlog", "strong"),
                    "yt:4": (0, "Baking tutorial off niche", "light"),
                    "yt:5": (4, "", "light"),
                    "yt:7": (3, "Light guess kept on omit", "light"),
                }
                for tid, (exp_rel, exp_reason, exp_angle) in expected_run1.items():
                    row = by_tid[tid]
                    self.assertEqual(row["run_id"], run1_id)
                    self.assertEqual(row["app"], niche_slug)
                    self.assertEqual(row["relevance"], exp_rel, msg=f"wrong relevance for {tid}")
                    self.assertEqual(row["reason"], exp_reason, msg=f"wrong reason for {tid}")
                    self.assertEqual(row["angle"], exp_angle, msg=f"wrong angle for {tid}")
            finally:
                db.close()
        finally:
            D.DB_PATH = old_path

        # Second run on the same store records its own run_id in evals without altering run 1
        def chat_run2(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
            if stage == "describe":
                desc_i[0] += 1
                return _default_describe_reply(desc_i[0])
            sections = _parse_batch_sections(content)
            return json.dumps([
                {"id": bid, "relevance": 4, "sure": 0.9, "reason": "Run two fit"}
                for bid, _ in sections
            ])

        rc2, data2 = self._run_niche(
            db_path=db_path,
            out_path=os.path.join(d, "refs_2.json"),
            ledger_path=ledger_path,
            yt_items=yt_items,
            yt_wide_items=[],
            chat_fn=chat_run2,
            k=4,
            free_only=True,
        )
        self.assertEqual(rc2, 0)
        D.DB_PATH = db_path
        try:
            db = D.connect()
            try:
                self.assertEqual(niche.check(db, data2), [])
                run2_id = db.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()["id"]
                self.assertGreater(run2_id, run1_id)

                # Run 1 evals remain intact
                r1_after = {
                    r["target_id"]: (r["relevance"], r["reason"], r["angle"])
                    for r in db.execute(
                        "SELECT target_id, relevance, reason, angle FROM evals WHERE run_id=?",
                        (run1_id,),
                    ).fetchall()
                }
                self.assertEqual(r1_after["yt:2"], (5, "Strong frame match for dads", "strong"))
                self.assertEqual(r1_after["yt:4"], (0, "Baking tutorial off niche", "light"))

                # Run 2 evals hold run 2 final judgements
                r2_rows = {
                    r["target_id"]: (r["relevance"], r["reason"], r["angle"])
                    for r in db.execute(
                        "SELECT target_id, relevance, reason, angle FROM evals WHERE run_id=?",
                        (run2_id,),
                    ).fetchall()
                }
                self.assertEqual(set(r2_rows.keys()), {"yt:0", "yt:1", "yt:2", "yt:3", "yt:4", "yt:5", "yt:7"})
                for tid, triple in r2_rows.items():
                    # Ruling 41: relevance 4 is uncertain, so the stronger judge gives the final judgement.
                    self.assertEqual(triple, (4, "Run two fit", "strong"), msg=f"unexpected run 2 eval for {tid}")
            finally:
                db.close()
        finally:
            D.DB_PATH = old_path

    def test_safe_env_isolation(self):
        self.assertEqual(os.environ.get("HOME"), _safe_env.SAFE_HOME)
        self.assertTrue(os.path.isdir(_safe_env.SAFE_HOME))
        self.assertEqual(os.environ.get("LLM_API_KEY"), "test-key")
        for var in _safe_env.STRIP_VARS:
            self.assertNotIn(var, os.environ)
        with mock.patch.dict(os.environ, {"APIFY_TOKEN": "leak", "PUBLIK_API_KEY": "leak"}):
            child_env = _safe_env.subproc_env()
        self.assertEqual(child_env["HOME"], _safe_env.SAFE_HOME)
        self.assertEqual(child_env["LLM_API_KEY"], "test-key")
        for var in _safe_env.STRIP_VARS:
            self.assertNotIn(var, child_env)


if __name__ == "__main__":
    unittest.main()
