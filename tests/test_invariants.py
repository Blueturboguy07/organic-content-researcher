"""Property-based invariant tests for docs/INVARIANTS.md (S1-S7, C1-C4, D1-D4, R1-R11, N1-N5, M1-M4, O1-O4)."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import atexit
import copy
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="inv_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "inv.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hypothesis import example, given, settings, strategies as st  # noqa: E402
from researcher import account, db as D, decide, niche, search_cache, spend  # noqa: E402
from researcher.collectors import social  # noqa: E402
from researcher.providers import get_provider  # noqa: E402
try:
    from tests.test_account_ceiling import answer_limits
except ImportError:
    from test_account_ceiling import answer_limits

PURE = settings(derandomize=True, deadline=None, max_examples=80)
FILE = settings(derandomize=True, deadline=None, max_examples=6)
DB_S = settings(derandomize=True, deadline=None, max_examples=6)
CONC = settings(derandomize=True, deadline=None, max_examples=3)

PLATFORMS = ("instagram", "tiktok", "youtube")
LOWER_AUTHORS = ("alice", "bob", "carol", "dave", "erin", "frank")
MIXED_AUTHORS = ("alice", "Alice", "bob", "BOB", "carol", "coach_dan")
FORMATS = (None, "", "talking_head", "split_screen", "listicle", "tutorial")
VIDEO_CODES = ("vid01", "vid02", "vid03", "vid04", "vid05", "vid06")
SHORT_CAPTIONS = ("", "hi", "quick tip", "wow 🔥", "15 reps")
LONG_CAPTION_BASES = (
    "Morning routine for busy dads who train at home",
    "  MORNING ROUTINE for busy dads who train at home  ",
    "Three kettlebell moves you don't need a gym for 💪",
    "  THREE kettlebell moves you don't need a gym for 💪 ",
    "Café protein shake recipe ready in 5 minutes flat",
    "フィットネス初心者でも毎日続けられる5分トレーニング動画",
)


def _norm(s):
    s = (s or "").lower()
    s = s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).strip()


def _fresh_db(tmpdir, name="store.sqlite"):
    path = os.path.join(tmpdir, name)
    old = D.DB_PATH
    D.DB_PATH = path
    try:
        db = D.connect()
        db.execute("PRAGMA synchronous = OFF")
        return db
    finally:
        D.DB_PATH = old


def _clear_db(db):
    rows = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
    for row in rows:
        db.execute(f'DELETE FROM "{row["name"]}"')
    db.commit()


def _url_strategy(codes=VIDEO_CODES):
    code_st = st.sampled_from(codes)
    scheme_st = st.sampled_from(("http", "https"))
    prefix_st = st.sampled_from(("", "www.", "m.", "WWW.", "M."))
    slash_st = st.sampled_from(("", "/"))
    qs_st = st.sampled_from(("", "?utm_source=ig", "?ref=1&t=20", "?si=abc"))
    frag_st = st.sampled_from(("", "#top", "#comments"))
    user_st = st.sampled_from(("alice", "coach_dan", "fitdad"))

    yt_watch = st.builds(
        lambda sc, pr, c, q, fr: f"{sc}://{pr}youtube.com/watch?v={c}" + (f"&{q[1:]}" if q else "") + fr,
        scheme_st, prefix_st, code_st, qs_st, frag_st,
    )
    yt_short = st.builds(
        lambda sc, pr, c, sl, q, fr: f"{sc}://{pr}youtube.com/shorts/{c}{sl}{q}{fr}",
        scheme_st, prefix_st, code_st, slash_st, qs_st, frag_st,
    )
    yt_be = st.builds(
        lambda sc, c, q, fr: f"{sc}://youtu.be/{c}{q}{fr}",
        scheme_st, code_st, qs_st, frag_st,
    )
    ig_direct = st.builds(
        lambda sc, pr, kind, c, sl, q, fr: f"{sc}://{pr}instagram.com/{kind}/{c}{sl}{q}{fr}",
        scheme_st, prefix_st, st.sampled_from(("reel", "reels", "p")), code_st, slash_st, qs_st, frag_st,
    )
    ig_user = st.builds(
        lambda sc, pr, u, kind, c, sl, q, fr: f"{sc}://{pr}instagram.com/{u}/{kind}/{c}{sl}{q}{fr}",
        scheme_st, prefix_st, user_st, st.sampled_from(("reel", "reels", "p")), code_st, slash_st, qs_st, frag_st,
    )
    tt = st.builds(
        lambda sc, pr, u, c, sl, q, fr: f"{sc}://{pr}tiktok.com/@{u}/video/{c}{sl}{q}{fr}",
        scheme_st, prefix_st, user_st, code_st, slash_st, qs_st, frag_st,
    )
    return st.one_of(yt_watch, yt_short, yt_be, ig_direct, ig_user, tt)


@st.composite
def video_list_strategy(draw, min_size=0, max_size=14, authors=LOWER_AUTHORS, unique_urls=False, allow_empty_url=False):
    n = draw(st.integers(min_value=min_size, max_value=max_size))
    out = []
    for i in range(n):
        platform = draw(st.sampled_from(PLATFORMS))
        vid = f"{platform[:2]}:{i:02d}"
        if unique_urls:
            url = "" if (allow_empty_url and draw(st.integers(0, 7)) == 0) else f"https://{platform}.com/video/{i}"
        else:
            url = draw(st.one_of(_url_strategy(), st.just(f"https://{platform}.com/v/{i}")))
        author = draw(st.sampled_from(authors))
        text = draw(st.sampled_from(SHORT_CAPTIONS + LONG_CAPTION_BASES))
        published_at = draw(st.one_of(st.none(), st.integers(min_value=1_700_000_000, max_value=1_790_000_000)))
        fetched_at = draw(st.one_of(st.none(), st.integers(min_value=1_700_000_000, max_value=1_795_000_000)))
        views = draw(st.one_of(
            st.none(),
            st.sampled_from((0, 500, 999, 1000, 5000, 99_999, 100_000, 250_000)),
            st.integers(min_value=0, max_value=2_000_000),
        ))
        likes = draw(st.one_of(st.none(), st.integers(min_value=0, max_value=100_000)))
        comments = draw(st.one_of(st.none(), st.integers(min_value=0, max_value=20_000)))
        shares = draw(st.one_of(st.none(), st.integers(min_value=0, max_value=20_000)))
        saves = draw(st.one_of(st.none(), st.integers(min_value=0, max_value=20_000)))
        outlier = draw(st.one_of(
            st.none(),
            st.sampled_from((0.5, 1.0, 1.99, 2.0, 3.5, 8.0, 25.0)),
            st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False),
        ))
        baseline_n = draw(st.sampled_from((0, 2, 3, 4, 5, 8, 15, 25)))
        age_days = draw(st.one_of(
            st.sampled_from((0.0, 7.0, 21.0, 60.0, 60.1, 90.0)),
            st.floats(min_value=0.0, max_value=120.0, allow_nan=False, allow_infinity=False),
        ))
        perf = draw(st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False))
        out.append({
            "id": vid, "platform": platform, "url": url, "author": author,
            "title": text[:120], "text": text, "published_at": published_at, "fetched_at": fetched_at,
            "views": views, "likes": likes, "comments": comments, "shares": shares, "saves": saves,
            "outlier": outlier, "baseline_n": baseline_n, "age_days": age_days, "perf": perf,
        })
    return out


@st.composite
def judgement_strategy(draw):
    return {
        "relevance": draw(st.integers(min_value=0, max_value=5)),
        "sure": draw(st.one_of(
            st.sampled_from((0.0, 0.3, 0.59, 0.6, 0.85, 1.0)),
            st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
        )),
        "reason": draw(st.sampled_from(("", "fits busy dad fitness niche", "high energy demo"))),
        "source": draw(st.sampled_from(("light", "strong"))),
    }


@st.composite
def decision_world(draw, min_videos=0, max_videos=14):
    videos = draw(video_list_strategy(min_size=min_videos, max_size=max_videos, authors=LOWER_AUTHORS, unique_urls=True, allow_empty_url=True))
    judgements = {}
    links_ok = {}
    formats = {}
    for v in videos:
        vid = v["id"]
        if draw(st.booleans()):
            judgements[vid] = draw(judgement_strategy())
        links_ok[vid] = draw(st.booleans())
        formats[vid] = draw(st.sampled_from(FORMATS))
    return videos, judgements, links_ok, formats


@st.composite
def search_state_strategy(draw):
    k = draw(st.integers(min_value=1, max_value=12))
    pool = draw(st.integers(min_value=0, max_value=40))
    limit = draw(st.integers(min_value=1, max_value=30))
    remaining_micros = draw(st.integers(min_value=0, max_value=500_000))
    n_q = draw(st.integers(min_value=0, max_value=10))
    seen = set()
    queries = []
    for i in range(n_q):
        p = draw(st.sampled_from(("instagram", "tiktok")))
        t = f"tag{i}"
        if (p, t) in seen:
            continue
        seen.add((p, t))
        queries.append({
            "platform": p,
            "tag": t,
            "max_micros": draw(st.one_of(st.just(0), st.integers(min_value=1, max_value=300_000))),
        })
    n_done = draw(st.integers(min_value=0, max_value=6))
    done = []
    for i in range(n_done):
        if queries and draw(st.booleans()):
            q = draw(st.sampled_from(queries))
            p, t = q["platform"], q["tag"]
        else:
            p, t = draw(st.sampled_from(("instagram", "tiktok"))), f"prev{i}"
        found = draw(st.integers(min_value=0, max_value=30))
        passed = draw(st.integers(min_value=0, max_value=found))
        changed = draw(st.integers(min_value=0, max_value=5))
        done.append({"platform": p, "tag": t, "found": found, "passed": passed, "changed": changed})
    return {
        "k": k, "pool": pool, "queries": queries, "done": done,
        "remaining_micros": remaining_micros, "limit": limit,
    }


json_primitives = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1000, max_value=1000),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=40),
)
json_value_strategy = st.recursive(
    json_primitives,
    lambda children: st.lists(children, max_size=5) | st.dictionaries(st.text(max_size=15), children, max_size=5),
    max_leaves=15,
)


class _FakeHTTPResp:
    def __init__(self, body_bytes, status=200):
        self._body = body_bytes
        self.status = status
        self.headers = {}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeProvider:
    name = "fake"
    platforms = ("instagram", "tiktok")

    def __init__(self, cost=50_000, items_fn=None):
        self.cost = cost
        self.items_fn = items_fn
        self.calls = []

    def max_cost_micros(self, platform, limit):
        return self.cost

    def search(self, platform, tag, limit):
        self.calls.append((platform, tag, limit))
        items = self.items_fn(platform, tag, limit) if self.items_fn else [{
            "id": f"ig:{tag}_1", "kind": "video", "platform": platform,
            "url": f"https://instagram.com/reel/{tag}_1",
            "title": f"video for {tag}", "text": f"video for {tag}", "author": "alice",
            "published_at": 1_700_000_000, "duration": 20.0, "extra": {}, "niches": ["n"],
            "metrics": {"views": 50_000, "likes": None, "comments": 10, "shares": 2, "saves": 5},
        }]
        return items, self.cost


def _seed_store_and_build(db, videos, judgements, links_ok, run_now, run_id=1, niche_label="busy dad fitness"):
    db.execute("INSERT INTO runs(id,started_at,status) VALUES(?,?,?)", (run_id, run_now - 60, "running"))
    db.execute("INSERT INTO source_status VALUES(?,?,?,?,?)", (run_id, "tiktok", 1, len(videos), None))
    links_by_url = {}
    for v in videos:
        D.upsert_item(db, run_id, {
            "id": v["id"], "kind": "video", "platform": v["platform"], "url": v["url"],
            "title": v["title"], "text": v["text"], "author": v["author"],
            "published_at": v["published_at"], "duration": 25.0, "extra": {}, "niches": [niche_label],
            "metrics": {
                "views": v["views"], "likes": v["likes"], "comments": v["comments"],
                "shares": v["shares"], "saves": v["saves"],
            },
        })
        db.execute("UPDATE snapshots SET fetched_at=? WHERE item_id=? AND run_id=?", (run_now, v["id"], run_id))
        parts = {
            "outlier": v["outlier"],
            "outlier_basis": "author" if v["outlier"] is not None else None,
            "baseline_n": v["baseline_n"],
            "age_days": v["age_days"],
            "pace": round((v["views"] or 0) / max(v["age_days"], 1.0), 2),
            "engagement": 0.05,
        }
        db.execute("INSERT INTO scores VALUES(?,?,?,?)", (run_id, v["id"], v["perf"], json.dumps(parts)))
        db.execute(
            "INSERT INTO descriptions VALUES(?,?,?,?,?)",
            (v["id"], json.dumps({
                "hook_quote": v["title"][:30], "hook_source": "caption", "hook_type": "statement",
                "structure": ["hook", "demo"], "format_label": "talking_head", "format_visual": "medium shot",
                "what_happens": "creator demonstrates routine",
            }), "m", 2, run_now),
        )
        ok = bool(links_ok.get(v["id"], False))
        links_by_url[v["url"]] = ok
        db.execute(
            "INSERT OR REPLACE INTO link_checks VALUES(?,?,?,?)",
            (v["url"], 1 if ok else 0, 200 if ok else 404, run_now),
        )
    db.commit()
    rec = decide.recommend(videos, judgements, links_ok, k=10, min_refs=3, min_authors=2)
    spend_info = {
        "paid_search_micros_this_run": 0,
        "paid_search_micros_total": 0,
        "cap_micros": 25_000_000,
        "llm_calls": len(judgements),
    }
    decisions = [{"action": "stop", "platform": None, "tag": None, "why": "pool full"}]
    res = niche.build_result(db, run_id, niche_label, rec, judgements, links_by_url, spend_info, decisions, run_now)
    return rec, res


class SpendInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="spend_inv_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _next_path(self, prefix="l", ext=".jsonl"):
        type(self)._seq += 1
        return os.path.join(self._tmp, f"{prefix}_{type(self)._seq}{ext}")

    @FILE
    @given(
        cap=st.integers(min_value=0, max_value=100_000),
        ops=st.lists(
            st.one_of(
                st.tuples(st.just("reserve"), st.integers(min_value=0, max_value=30_000)),
                st.tuples(st.just("settle"), st.integers(min_value=0, max_value=10), st.floats(min_value=0.0, max_value=1.0)),
            ),
            max_size=10,
        ),
    )
    def test_S1_cap(self, cap, ops):
        ledger = spend.Ledger(self._next_path("s1"), cap)
        open_rids = []
        for op in ops:
            if op[0] == "reserve":
                m = op[1]
                try:
                    rid = ledger.reserve(m, note="s1")
                    open_rids.append((rid, m))
                except spend.SpendLimit:
                    pass
            elif open_rids:
                idx = op[1] % len(open_rids)
                rid, m = open_rids.pop(idx)
                charge = int(m * op[2])
                ledger.settle(rid, charge)
            self.assertLessEqual(ledger.committed(), cap)
            self.assertLessEqual(ledger.spent(), ledger.committed())

    @FILE
    @given(
        total_cap=st.integers(min_value=0, max_value=50_000),
        run_cap=st.one_of(st.none(), st.integers(min_value=0, max_value=50_000)),
        prior_other=st.integers(min_value=0, max_value=20_000),
        prior_own=st.integers(min_value=0, max_value=20_000),
        next_m=st.integers(min_value=0, max_value=30_000),
    )
    def test_S2_refusal_is_clean(self, total_cap, run_cap, prior_other, prior_own, next_m):
        path = self._next_path("s2")
        if prior_other <= total_cap:
            other = spend.Ledger(path, total_cap)
            if prior_other > 0:
                other.reserve(prior_other, note="other")
        ledger = spend.Ledger(path, total_cap, run_cap_micros=run_cap)
        own_committed = 0
        if prior_own > 0 and ledger.committed() + prior_own <= total_cap and (run_cap is None or prior_own <= run_cap):
            ledger.reserve(prior_own, note="own")
            own_committed = prior_own
        before = ledger.committed()
        should_fail = (before + next_m > total_cap) or (run_cap is not None and own_committed + next_m > run_cap)
        called = []

        def fn():
            called.append(1)
            return "ok", next_m

        if should_fail:
            with self.assertRaises(spend.SpendLimit):
                spend.paid_call(ledger, next_m, fn, note="s2")
            self.assertEqual(ledger.committed(), before)
            self.assertEqual(called, [])
        else:
            out = spend.paid_call(ledger, next_m, fn, note="s2")
            self.assertEqual(out, "ok")
            self.assertEqual(called, [1])
            self.assertEqual(ledger.committed(), before + next_m)

    @FILE
    @given(
        cap=st.integers(min_value=10_000, max_value=100_000),
        steps=st.lists(
            st.tuples(st.integers(min_value=0, max_value=15_000), st.one_of(st.none(), st.integers(min_value=0, max_value=15_000))),
            max_size=6,
        ),
    )
    def test_S3_nothing_is_forgotten(self, cap, steps):
        path = self._next_path("s3")
        ledger = spend.Ledger(path, cap)
        expected_committed = 0
        expected_spent = 0
        for m, c in steps:
            if ledger.committed() + m <= cap:
                rid = ledger.reserve(m, note="s3")
                expected_committed += m
                if c is not None:
                    ledger.settle(rid, c)
                    expected_committed = expected_committed - m + c
                    expected_spent += c
            fresh = spend.Ledger(path, cap)
            self.assertEqual(fresh.committed(), ledger.committed())
            self.assertEqual(fresh.spent(), ledger.spent())
            self.assertEqual(fresh.committed(), expected_committed)
            self.assertEqual(fresh.spent(), expected_spent)

    @CONC
    @example(m=100, slots=1, extra_frac=0.5, n=4)
    @given(
        m=st.integers(min_value=1, max_value=5_000),
        slots=st.integers(min_value=0, max_value=4),
        extra_frac=st.floats(min_value=0.0, max_value=0.99),
        n=st.integers(min_value=2, max_value=5),
    )
    def test_S4_concurrency(self, m, slots, extra_frac, n):
        cap = slots * m + int(extra_frac * (m - 1))
        expected = min(n, cap // m)
        t_path = self._next_path("s4_t")
        barrier = threading.Barrier(n)
        results = [0] * n
        errors = []

        def worker(idx):
            try:
                led = spend.Ledger(t_path, cap)
                barrier.wait(timeout=10)
                led.reserve(m, note=f"t{idx}")
                results[idx] = 1
            except spend.SpendLimit:
                results[idx] = 0
            except Exception as ex:
                errors.append(ex)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        self.assertEqual(errors, [])
        self.assertEqual(sum(results), expected)
        self.assertEqual(spend.Ledger(t_path, cap).committed(), expected * m)

        n_proc = min(n, 3)
        expected_proc = min(n_proc, cap // m)
        p_path = self._next_path("s4_p")
        seq = type(self)._seq
        go_file = os.path.join(self._tmp, f"go_{seq}")
        script = """import os, sys, time
sys.path.insert(0, sys.argv[1])
from researcher import spend
path, cap, m, rdy, go = sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), sys.argv[5], sys.argv[6]
led = spend.Ledger(path, cap)
with open(rdy, 'w', encoding='utf8'):
    pass
deadline = time.monotonic() + 15
while not os.path.exists(go) and time.monotonic() < deadline:
    time.sleep(0.001)
try:
    led.reserve(m, note='proc')
    print('1')
except spend.SpendLimit:
    print('0')
"""
        procs = []
        ready_files = []
        try:
            for i in range(n_proc):
                rdy = os.path.join(self._tmp, f"rdy_{seq}_{i}")
                ready_files.append(rdy)
                procs.append(subprocess.Popen(
                    [sys.executable, "-c", script, ROOT, p_path, str(cap), str(m), rdy, go_file],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                    env=_safe_env.subproc_env(),
                ))
            deadline = time.monotonic() + 10
            while not all(os.path.exists(r) for r in ready_files) and time.monotonic() < deadline:
                time.sleep(0.001)
            with open(go_file, "w", encoding="utf8"):
                pass
            granted = 0
            for p in procs:
                out, err = p.communicate(timeout=20)
                self.assertEqual(p.returncode, 0, msg=err)
                granted += int(out.strip())
            self.assertEqual(granted, expected_proc)
            self.assertEqual(spend.Ledger(p_path, cap).committed(), expected_proc * m)
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.wait(timeout=5)
                if p.stdout:
                    p.stdout.close()
                if p.stderr:
                    p.stderr.close()

    @FILE
    @given(
        cap=st.integers(min_value=1, max_value=50_000),
        extra=st.integers(min_value=1, max_value=20_000),
        next_m=st.integers(min_value=1, max_value=10_000),
    )
    def test_S5_overcharge_closes_gate(self, cap, extra, next_m):
        ledger = spend.Ledger(self._next_path("s5"), cap)
        rid = ledger.reserve(cap, note="s5")
        ledger.settle(rid, cap + extra)
        self.assertEqual(ledger.committed(), cap + extra)
        self.assertEqual(ledger.remaining(), 0)
        with self.assertRaises(spend.SpendLimit):
            ledger.reserve(next_m, note="blocked")
        self.assertEqual(ledger.committed(), cap + extra)

    @FILE
    @given(
        cap=st.integers(min_value=100, max_value=50_000),
        m=st.integers(min_value=0, max_value=100),
        c1=st.integers(min_value=0, max_value=100),
        c2=st.integers(min_value=0, max_value=100),
    )
    def test_S6_settle_once(self, cap, m, c1, c2):
        ledger = spend.Ledger(self._next_path("s6"), cap)
        rid = ledger.reserve(m, note="s6")
        ledger.settle(rid, c1)
        committed_after = ledger.committed()
        spent_after = ledger.spent()
        with self.assertRaises(ValueError):
            ledger.settle(rid, c2)
        self.assertEqual(ledger.committed(), committed_after)
        self.assertEqual(ledger.spent(), spent_after)

    @FILE
    @given(
        cap=st.integers(min_value=1000, max_value=50_000),
        bad_line=st.sampled_from(("{bad json", "not-json", "[1, 2", '{"op":', "corrupted line")),
        m=st.integers(min_value=0, max_value=500),
    )
    def test_S7_fail_closed(self, cap, bad_line, m):
        path = self._next_path("s7")
        ledger = spend.Ledger(path, cap)
        ledger.reserve(100, note="valid")
        with open(path, "a", encoding="utf8") as f:
            f.write(bad_line.strip() + chr(10))
        for inst in (ledger, spend.Ledger(path, cap)):
            with self.assertRaises(spend.SpendLimit):
                inst.reserve(m, note="after_corrupt")


class CacheInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="cache_inv_")
        cls.db = _fresh_db(cls._tmp, "cache.sqlite")

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        shutil.rmtree(cls._tmp, ignore_errors=True)

    @DB_S
    @given(
        platform=st.sampled_from(("instagram", "tiktok")),
        tag=st.from_regex(r"[a-z][a-z0-9_]{0,12}", fullmatch=True),
        limit=st.integers(min_value=1, max_value=50),
        ttl=st.integers(min_value=1, max_value=86_400),
        t=st.integers(min_value=1_700_000_000, max_value=1_750_000_000),
        frac=st.floats(min_value=0.0, max_value=0.999),
    )
    def test_C1_round_trip(self, platform, tag, limit, ttl, t, frac):
        _clear_db(self.db)
        d = int(frac * ttl)
        if d >= ttl:
            d = ttl - 1
        items = [{"id": f"ig:{tag}", "title": "café 🔥", "metrics": {"views": 1234, "likes": None}}]
        search_cache.put(self.db, platform, tag, limit, items, t)
        got = search_cache.get(self.db, platform, tag, limit, ttl, t + d)
        self.assertEqual(got, (items, t))

    @DB_S
    @given(
        platform=st.sampled_from(("instagram", "tiktok")),
        tag=st.from_regex(r"[a-z][a-z0-9_]{0,10}", fullmatch=True),
        limit=st.integers(min_value=1, max_value=30),
        ttl=st.integers(min_value=1, max_value=10_000),
        t=st.integers(min_value=1_700_000_000, max_value=1_750_000_000),
        d=st.one_of(st.integers(min_value=-10_000, max_value=-1), st.integers(min_value=0, max_value=10_000)),
    )
    def test_C2_expiry(self, platform, tag, limit, ttl, t, d):
        _clear_db(self.db)
        delta = d if d < 0 else ttl + d
        items = [{"id": "tt:1", "title": "x"}]
        search_cache.put(self.db, platform, tag, limit, items, t)
        self.assertIsNone(search_cache.get(self.db, platform, tag, limit, ttl, t + delta))

    @DB_S
    @given(
        platform=st.sampled_from(("instagram", "tiktok")),
        tag=st.from_regex(r"[a-z][a-z0-9_]{0,10}", fullmatch=True),
        stored_m=st.integers(min_value=1, max_value=40),
        asked_n=st.integers(min_value=1, max_value=40),
    )
    def test_C3_enough_results(self, platform, tag, stored_m, asked_n):
        _clear_db(self.db)
        items = [{"id": f"ig:{i}"} for i in range(min(stored_m, 3))]
        t = 1_700_000_000
        search_cache.put(self.db, platform, tag, stored_m, items, t)
        got = search_cache.get(self.db, platform, tag, asked_n, 3600, t + 10)
        if stored_m >= asked_n:
            self.assertEqual(got, (items, t))
        else:
            self.assertIsNone(got)

    @PURE
    @given(
        p1=st.sampled_from(("instagram", "tiktok", "youtube")),
        p2=st.sampled_from(("instagram", "tiktok", "youtube")),
        tag=st.from_regex(r"[A-Za-z0-9][A-Za-z0-9_-]{0,15}", fullmatch=True),
        n=st.integers(min_value=1, max_value=50),
    )
    def test_C4_key(self, p1, p2, tag, n):
        k1 = search_cache.key(p1, tag, n)
        k_var = search_cache.key(p1, "#" + tag.upper() + " ", n)
        self.assertEqual(k1, k_var)
        if p1 != p2:
            self.assertNotEqual(k1, search_cache.key(p2, tag, n))


class DedupeInvariants(unittest.TestCase):
    @PURE
    @given(videos=video_list_strategy(min_size=0, max_size=14, authors=MIXED_AUTHORS, unique_urls=False))
    def test_D1_subset_and_idempotent(self, videos):
        out = decide.dedupe(videos)
        ids_in = [v["id"] for v in videos]
        ids_out = [v["id"] for v in out]
        it = iter(ids_in)
        for oid in ids_out:
            self.assertIn(oid, it)
        self.assertEqual(decide.dedupe(out), out)

    @PURE
    @given(videos=video_list_strategy(min_size=0, max_size=14, authors=MIXED_AUTHORS, unique_urls=False))
    def test_D2_unique(self, videos):
        out = decide.dedupe(videos)
        urls = [decide.canonical_url(v["url"]) for v in out]
        self.assertEqual(len(urls), len(set(urls)))

    @PURE
    @given(videos=video_list_strategy(min_size=0, max_size=14, authors=MIXED_AUTHORS, unique_urls=False))
    def test_D3_cover(self, videos):
        out = decide.dedupe(videos)
        n = len(videos)
        parent = list(range(n))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        by_url = {}
        by_cap = {}
        for i, v in enumerate(videos):
            cu = decide.canonical_url(v["url"])
            if cu in by_url:
                union(i, by_url[cu])
            else:
                by_url[cu] = i
            nc = _norm(v["text"] or v["title"])
            if len(nc) >= 20:
                ck = (v["platform"], (v["author"] or "").lower(), nc)
                if ck in by_cap:
                    union(i, by_cap[ck])
                else:
                    by_cap[ck] = i

        out_ids = {v["id"] for v in out}
        idx_by_id = {v["id"]: i for i, v in enumerate(videos)}
        roots_out = {}
        for w in out:
            r = find(idx_by_id[w["id"]])
            self.assertNotIn(r, roots_out)
            roots_out[r] = w

        def vscore(v):
            return -1 if v["views"] is None else v["views"]

        for i, v in enumerate(videos):
            r = find(i)
            self.assertIn(r, roots_out)
            w = roots_out[r]
            self.assertIn(w["id"], out_ids)
            self.assertGreaterEqual(vscore(w), vscore(v))
            if vscore(w) == vscore(v):
                self.assertLessEqual(w["id"], v["id"])

    @PURE
    @given(
        url=_url_strategy(),
        q_key=st.sampled_from(("utm_medium", "ref", "feature", "igsh", "t")),
        q_val=st.from_regex(r"[a-z0-9]{1,8}", fullmatch=True),
        frag=st.from_regex(r"[a-z0-9_-]{1,8}", fullmatch=True),
    )
    def test_D4_canonical_is_a_projection(self, url, q_key, q_val, frag):
        c1 = decide.canonical_url(url)
        self.assertEqual(decide.canonical_url(c1), c1)
        base = url.split("#", 1)[0]
        sep = "&" if "?" in base else "?"
        mutated = f"{base}{sep}{q_key}={q_val}#{frag}"
        self.assertEqual(decide.canonical_url(mutated), c1)


class DecisionInvariants(unittest.TestCase):
    @PURE
    @given(world=decision_world(), k=st.integers(min_value=1, max_value=12))
    def test_R1_real_only(self, world, k):
        videos, judgements, links_ok, formats = world
        res = decide.recommend(videos, judgements, links_ok, k=k, formats=formats)
        ref_ids = [r["id"] for r in res["references"]]
        self.assertLessEqual(len(ref_ids), k)
        self.assertEqual(len(ref_ids), len(set(ref_ids)))
        self.assertTrue(set(ref_ids).issubset({v["id"] for v in videos}))

    @PURE
    @given(world=decision_world(), k=st.integers(min_value=1, max_value=12))
    def test_R2_gates_hold(self, world, k):
        videos, judgements, links_ok, formats = world
        by_id = {v["id"]: v for v in videos}
        res = decide.recommend(videos, judgements, links_ok, k=k, formats=formats)
        for r in res["references"]:
            v = by_id[r["id"]]
            ok, _ = decide.gate(v)
            self.assertTrue(ok)
            self.assertIs(links_ok.get(r["id"]), True)
            self.assertIn(r["id"], judgements)
            self.assertIn(judgements[r["id"]]["relevance"], (4, 5))  # ruling 37: references are strong only
            min_conf = 0.3 if v["outlier"] is None else 0.5
            self.assertGreaterEqual(r["confidence"], min_conf)

    @PURE
    @given(
        world=decision_world(),
        k=st.integers(min_value=1, max_value=12),
        max_a=st.integers(min_value=1, max_value=4),
        max_f=st.integers(min_value=1, max_value=4),
    )
    def test_R3_caps(self, world, k, max_a, max_f):
        videos, judgements, links_ok, formats = world
        by_id = {v["id"]: v for v in videos}
        res = decide.recommend(
            videos, judgements, links_ok, k=k,
            max_per_author=max_a, max_per_format=max_f, formats=formats,
        )
        acounts = {}
        fcounts = {}
        for r in res["references"]:
            a = (by_id[r["id"]]["author"] or "").lower()
            acounts[a] = acounts.get(a, 0) + 1
            f = formats.get(r["id"])
            if f:
                fcounts[f] = fcounts.get(f, 0) + 1
        for cnt in acounts.values():
            self.assertLessEqual(cnt, max_a)
        for cnt in fcounts.values():
            self.assertLessEqual(cnt, max_f)

    @PURE
    @given(
        world=decision_world(),
        min_refs=st.integers(min_value=1, max_value=5),
        extra_k=st.integers(min_value=0, max_value=6),
        min_authors=st.integers(min_value=1, max_value=4),
    )
    def test_R4_honesty(self, world, min_refs, extra_k, min_authors):
        videos, judgements, links_ok, formats = world
        k = min_refs + extra_k
        by_id = {v["id"]: v for v in videos}
        res = decide.recommend(
            videos, judgements, links_ok, k=k, formats=formats,
            min_refs=min_refs, min_authors=min_authors,
        )
        refs = res["references"]
        status = res["status"]
        self.assertEqual(status == "not_enough_evidence", len(refs) == 0)
        if refs:
            self.assertGreaterEqual(len(refs), min_refs)
            authors = {(by_id[r["id"]]["author"] or "").lower() for r in refs}
            self.assertGreaterEqual(len(authors), min_authors)
        self.assertEqual(status == "ok", len(refs) == k)
        if refs and len(refs) < k:
            self.assertEqual(status, "partial")

    @PURE
    @given(world=decision_world(), k=st.integers(min_value=1, max_value=12))
    def test_R5_partition(self, world, k):
        videos, judgements, links_ok, formats = world
        res = decide.recommend(videos, judgements, links_ok, k=k, formats=formats)
        ref_set = {r["id"] for r in res["references"]}
        loose_set = {r["id"] for r in res["loosely_related"]}
        rej_set = set(res["rejected"].keys())
        # ruling 37: references, loosely_related and rejected partition the videos
        self.assertTrue(ref_set.isdisjoint(rej_set))
        self.assertTrue(ref_set.isdisjoint(loose_set))
        self.assertTrue(loose_set.isdisjoint(rej_set))
        self.assertEqual(ref_set | loose_set | rej_set, {v["id"] for v in videos})

    @PURE
    @given(
        world=decision_world(min_videos=1, max_videos=12),
        data=st.data(),
        k=st.integers(min_value=1, max_value=10),
    )
    def test_R6_order_free(self, world, data, k):
        videos, judgements, links_ok, formats = world
        perm = data.draw(st.permutations(videos))
        r1 = decide.recommend(videos, judgements, links_ok, k=k, formats=formats)
        r2 = decide.recommend(list(perm), judgements, links_ok, k=k, formats=formats)
        self.assertEqual(r1, r2)

    @PURE
    @given(world=decision_world(), k=st.integers(min_value=1, max_value=12))
    def test_R7_sorted(self, world, k):
        videos, judgements, links_ok, formats = world
        res = decide.recommend(videos, judgements, links_ok, k=k, formats=formats)
        refs = res["references"]
        for i in range(len(refs) - 1):
            self.assertGreaterEqual(refs[i]["score"], refs[i + 1]["score"])
            if refs[i]["score"] == refs[i + 1]["score"]:
                self.assertLess(refs[i]["id"], refs[i + 1]["id"])

    @PURE
    @given(
        o1=st.floats(min_value=0.0, max_value=500.0, allow_nan=False, allow_infinity=False),
        o2=st.floats(min_value=0.0, max_value=500.0, allow_nan=False, allow_infinity=False),
        n1=st.integers(min_value=0, max_value=100),
        n2=st.integers(min_value=0, max_value=100),
    )
    def test_R8_monotone_lift(self, o1, o2, n1, n2):
        lo_o, hi_o = (o1, o2) if o1 <= o2 else (o2, o1)
        lo_n, hi_n = (n1, n2) if n1 <= n2 else (n2, n1)
        l_lo_o = decide.lift({"outlier": lo_o, "baseline_n": lo_n})
        l_hi_o = decide.lift({"outlier": hi_o, "baseline_n": lo_n})
        l_hi_n = decide.lift({"outlier": lo_o, "baseline_n": hi_n})
        l_none = decide.lift({"outlier": None, "baseline_n": hi_n})
        self.assertGreaterEqual(l_lo_o, 0.0)
        self.assertGreaterEqual(l_none, 0.0)
        self.assertEqual(l_none, 0.0)
        self.assertLessEqual(l_lo_o, l_hi_o)
        self.assertLessEqual(l_lo_o, l_hi_n)

    @PURE
    @given(
        views=st.one_of(st.none(), st.integers(min_value=0, max_value=50_000_000)),
        outlier=st.one_of(st.none(), st.floats(min_value=0.0, max_value=1000.0, allow_nan=False, allow_infinity=False)),
        baseline_n=st.integers(min_value=0, max_value=100),
        age_days=st.floats(min_value=0.0, max_value=365.0, allow_nan=False, allow_infinity=False),
        rel1=st.integers(min_value=0, max_value=5),
        rel2=st.integers(min_value=0, max_value=5),
        sure1=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
        sure2=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    )
    def test_R9_bounds(self, views, outlier, baseline_n, age_days, rel1, rel2, sure1, sure2):
        v = {
            "id": "tt:1", "platform": "tiktok", "url": "https://tiktok.com/@a/video/1",
            "author": "a", "title": "t", "text": "t", "published_at": 1_700_000_000,
            "fetched_at": 1_700_100_000, "views": views, "likes": None, "comments": None,
            "shares": None, "saves": None, "outlier": outlier, "baseline_n": baseline_n,
            "age_days": age_days, "perf": 0.5,
        }
        lo_r, hi_r = (rel1, rel2) if rel1 <= rel2 else (rel2, rel1)
        lo_s, hi_s = (sure1, sure2) if sure1 <= sure2 else (sure2, sure1)
        j_lo = {"relevance": lo_r, "sure": lo_s, "reason": "", "source": "light"}
        j_hi_s = {"relevance": lo_r, "sure": hi_s, "reason": "", "source": "light"}
        j_hi_r = {"relevance": hi_r, "sure": lo_s, "reason": "", "source": "light"}
        c_none = decide.confidence(v, None)
        c_lo = decide.confidence(v, j_lo)
        c_hi_s = decide.confidence(v, j_hi_s)
        c_hi_r = decide.confidence(v, j_hi_r)
        for c in (c_none, c_lo, c_hi_s, c_hi_r):
            self.assertGreaterEqual(c, 0.0)
            self.assertLessEqual(c, 1.0)
        self.assertLessEqual(c_lo, c_hi_s)
        self.assertLessEqual(c_lo, c_hi_r)
        for j in (j_lo, j_hi_s, j_hi_r):
            sc = decide.score(v, j)
            self.assertGreaterEqual(sc, 0.0)
            self.assertLessEqual(sc, 1.0)

    @PURE
    @given(world=decision_world(min_videos=1, max_videos=12))
    def test_R10_no_evidence_no_recommendation(self, world):
        videos, judgements, _, formats = world
        all_ok = {v["id"]: True for v in videos}
        r_no_j = decide.recommend(videos, {}, all_ok, formats=formats)
        self.assertEqual(r_no_j["references"], [])
        self.assertEqual(r_no_j["status"], "not_enough_evidence")

        all_bad = {v["id"]: False for v in videos}
        r_bad_links = decide.recommend(videos, judgements, all_bad, formats=formats)
        self.assertEqual(r_bad_links["references"], [])
        self.assertEqual(r_bad_links["status"], "not_enough_evidence")

    @PURE
    @given(
        age_days=st.one_of(
            st.sampled_from((0.0, 3.0, 7.0, 14.0, 21.0)),
            st.floats(min_value=0.0, max_value=21.0, allow_nan=False, allow_infinity=False),
        ),
        a_spec=st.one_of(
            st.tuples(
                st.just(None),
                st.just(0),
                st.integers(min_value=100_000, max_value=50_000_000),
            ),
            st.tuples(
                st.one_of(st.just(2.0), st.floats(min_value=2.0, max_value=10_000.0, allow_nan=False, allow_infinity=False)),
                st.integers(min_value=5, max_value=200),
                st.integers(min_value=1_000, max_value=50_000_000),
            ),
        ),
        b_spec=st.one_of(
            st.tuples(
                st.just(None),
                st.just(0),
                st.integers(min_value=100_000, max_value=50_000_000),
            ),
            st.tuples(
                st.one_of(st.just(2.0), st.just(10_000.0), st.floats(min_value=2.0, max_value=10_000.0, allow_nan=False, allow_infinity=False)),
                st.integers(min_value=5, max_value=200),
                st.integers(min_value=1_000, max_value=50_000_000),
            ),
        ),
        sure_a=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
        sure_b=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
    )
    def test_R11_fit_leads(self, age_days, a_spec, b_spec, sure_a, sure_b):
        def _gated(vid, spec):
            out, bn, views = spec
            return {
                "id": vid, "platform": "tiktok", "url": f"https://tiktok.com/@u/video/{vid}",
                "author": "u", "title": "t", "text": "t",
                "published_at": 1_750_000_000, "fetched_at": 1_750_100_000,
                "views": views, "likes": 100, "comments": 10, "shares": 5, "saves": 5,
                "outlier": out, "baseline_n": bn, "age_days": age_days, "perf": 0.5,
            }

        va = _gated("a", a_spec)
        vb = _gated("b", b_spec)
        self.assertTrue(decide.gate(va)[0])
        self.assertTrue(decide.gate(vb)[0])
        ja = {"relevance": 5, "sure": sure_a, "reason": "fits", "source": "strong"}
        jb = {"relevance": 3, "sure": sure_b, "reason": "close", "source": "strong"}
        self.assertGreater(decide.score(va, ja), decide.score(vb, jb))
        self.assertEqual(decide.score(va, None), 0.0)
        self.assertEqual(decide.score(va, {"relevance": 0, "sure": 1.0, "reason": "", "source": "light"}), 0.0)


class NextSearchInvariants(unittest.TestCase):
    @PURE
    @given(state=search_state_strategy())
    def test_N1_affordable(self, state):
        act = decide.next_search(state)
        if act["action"] == "search":
            pair = (act["platform"], act["tag"])
            done_pairs = {(d["platform"], d["tag"]) for d in state["done"]}
            self.assertNotIn(pair, done_pairs)
            matches = [q for q in state["queries"] if (q["platform"], q["tag"]) == pair]
            self.assertTrue(matches)
            self.assertLessEqual(matches[0]["max_micros"], state["remaining_micros"])

    @PURE
    @given(state=search_state_strategy(), extra=st.integers(min_value=0, max_value=20))
    def test_N2_stop_when_full(self, state, extra):
        state = dict(state)
        state["pool"] = 3 * state["k"] + extra
        self.assertEqual(decide.next_search(state)["action"], "stop")

    @PURE
    @given(state=search_state_strategy())
    def test_N3_stop_when_useless(self, state):
        state_all = dict(state)
        platforms = sorted({q["platform"] for q in state["queries"]} | {"instagram", "tiktok"})
        extra_done = []
        for p in platforms:
            extra_done.append({"platform": p, "tag": f"u1_{p}", "found": 10, "passed": 0, "changed": 0})
            extra_done.append({"platform": p, "tag": f"u2_{p}", "found": 10, "passed": 0, "changed": 0})
        state_all["done"] = list(state["done"]) + extra_done
        self.assertEqual(decide.next_search(state_all)["action"], "stop")

        # Stalling instagram alone never chooses instagram, and still explores tiktok when eligible.
        state_ig_stalled = {
            "k": max(1, state["k"]),
            "pool": 0,
            "limit": max(5, state["limit"]),
            "remaining_micros": 200_000,
            "queries": [
                {"platform": "instagram", "tag": "ig_next", "max_micros": 39_000},
                {"platform": "tiktok", "tag": "tt_next", "max_micros": 75_000},
            ],
            "done": [
                {"platform": "instagram", "tag": "ig_1", "found": 15, "passed": 0, "changed": 0},
                {"platform": "instagram", "tag": "ig_2", "found": 15, "passed": 0, "changed": 0},
            ],
        }
        act_tt = decide.next_search(state_ig_stalled)
        self.assertEqual((act_tt["action"], act_tt["platform"], act_tt["tag"]), ("search", "tiktok", "tt_next"))

    @PURE
    @given(state=search_state_strategy())
    def test_N4_terminates(self, state):
        cur = copy.deepcopy(state)
        steps = 0
        max_steps = len(cur["queries"])
        while True:
            act = decide.next_search(cur)
            if act["action"] == "stop":
                break
            steps += 1
            self.assertLessEqual(steps, max_steps)
            cur["done"].append({
                "platform": act["platform"], "tag": act["tag"],
                "found": cur["limit"], "passed": 1, "changed": 1,
            })

    @PURE
    @given(state=search_state_strategy())
    def test_N5_best_value(self, state):
        act = decide.next_search(state)
        if act["action"] != "search":
            return
        done_pairs = {(d["platform"], d["tag"]) for d in state["done"]}
        by_p = {}
        for d in state["done"]:
            by_p.setdefault(d["platform"], []).append(d)
        stalled = {
            p for p, ds in by_p.items()
            if len(ds) >= 2 and (ds[-1].get("changed") or 0) == 0 and (ds[-2].get("changed") or 0) == 0
        }
        self.assertNotIn(act["platform"], stalled)

        def exp_val(platform):
            found_p = sum(d["found"] for d in state["done"] if d["platform"] == platform)
            passed_p = sum(d["passed"] for d in state["done"] if d["platform"] == platform)
            return state["limit"] * (passed_p + 1) / (found_p + 10)

        eligible = []
        for idx, q in enumerate(state["queries"]):
            if (q["platform"], q["tag"]) in done_pairs:
                continue
            if q["max_micros"] > state["remaining_micros"]:
                continue
            if q["platform"] in stalled:
                continue
            ev = exp_val(q["platform"])
            if ev < 0.5:
                continue
            eligible.append((idx, q, ev / max(1, q["max_micros"])))

        chosen_pair = (act["platform"], act["tag"])
        chosen = [e for e in eligible if (e[1]["platform"], e[1]["tag"]) == chosen_pair]
        self.assertTrue(chosen)
        c_idx, _, c_ratio = chosen[0]
        for idx, _, ratio in eligible:
            self.assertGreaterEqual(c_ratio + 1e-12, ratio)
            if abs(ratio - c_ratio) < 1e-12:
                self.assertLessEqual(c_idx, idx)


class ModelInvariants(unittest.TestCase):
    @PURE
    @given(
        reply=st.one_of(
            json_value_strategy,
            st.lists(
                st.fixed_dictionaries({
                    "id": st.sampled_from(("v1", "v2", "invented:99", "", 123, None)),
                    "relevance": st.one_of(st.integers(-5, 10), st.booleans(), st.floats(), st.text(max_size=5), st.none()),
                    "sure": st.one_of(st.floats(), st.integers(-2, 5), st.none(), st.text(max_size=5)),
                    "reason": st.one_of(st.text(max_size=40), st.none(), st.integers()),
                }),
                max_size=8,
            ),
        ),
        asked=st.lists(st.sampled_from(("v1", "v2", "v3", "v4")), min_size=1, max_size=4, unique=True),
    )
    def test_M1_no_invented_ids(self, reply, asked):
        sources = {i: "busy dad workout 15 minutes 3 sets" for i in asked}
        accepted, problems = decide.apply_judgements(reply, asked, sources, "light")
        self.assertIsInstance(accepted, dict)
        self.assertIsInstance(problems, list)
        self.assertTrue(set(accepted.keys()).issubset(set(asked)))

    @PURE
    @given(
        src_nums=st.lists(st.integers(min_value=1, max_value=999), max_size=4),
        invented_num=st.integers(min_value=1000, max_value=99999),
        suffix=st.sampled_from(("", "%", "k", "m", "x", ".5")),
        prefix_txt=st.sampled_from(("Great workout", "Café tip 💪", "  trimmed text  ")),
        use_invented=st.booleans(),
    )
    def test_M2_no_invented_numbers(self, src_nums, invented_num, suffix, prefix_txt, use_invented):
        source_text = "Real caption with " + " and ".join(str(n) for n in src_nums)
        if use_invented:
            reason = f"{prefix_txt} got {invented_num}{suffix} results"
            out = decide.grounded_reason(reason, source_text)
            self.assertEqual(out, "")
            acc, _ = decide.apply_judgements(
                [{"id": "v1", "relevance": 4, "sure": 0.9, "reason": reason}],
                ["v1"], {"v1": source_text}, "light",
            )
            self.assertEqual(acc["v1"]["reason"], "")
        else:
            reason = prefix_txt + ((" using " + str(src_nums[0])) if src_nums else "")
            out = decide.grounded_reason(reason, source_text)
            self.assertLessEqual(len(out), 300)
            self.assertEqual(out, out.strip())
            src_tokens = {t.lower().replace(",", "") for t in re.findall(r"\d[\d,.]*[%xkmXKM]?", source_text)}
            for tok in re.findall(r"\d[\d,.]*[%xkmXKM]?", out):
                self.assertIn(tok.lower().replace(",", ""), src_tokens)

    @PURE
    @given(
        entries=st.lists(
            st.fixed_dictionaries({
                "id": st.sampled_from(("v1", "v2", "v3")),
                "relevance": st.one_of(
                    st.integers(-10, 15),
                    st.sampled_from((0.0, 2.0, 5.0, 2.5, True, False, None, "4", float("nan"), float("inf"))),
                ),
                "sure": st.one_of(
                    st.floats(allow_nan=True, allow_infinity=True),
                    st.integers(-5, 5),
                    st.sampled_from((None, "high", True, False)),
                ),
                "reason": st.sampled_from(("fits niche", "bad 999999 claim", "")),
            }),
            max_size=10,
        ),
    )
    def test_M3_ranges(self, entries):
        asked = ["v1", "v2", "v3"]
        sources = {i: "busy dad fitness routine" for i in asked}
        accepted, _ = decide.apply_judgements(entries, asked, sources, "strong")
        for j in accepted.values():
            self.assertIs(type(j["relevance"]), int)
            self.assertGreaterEqual(j["relevance"], 0)
            self.assertLessEqual(j["relevance"], 5)
            self.assertIsInstance(j["sure"], (int, float))
            self.assertNotIsInstance(j["sure"], bool)
            self.assertTrue(math.isfinite(j["sure"]))
            self.assertGreaterEqual(j["sure"], 0.0)
            self.assertLessEqual(j["sure"], 1.0)

    @PURE
    @given(
        world=decision_world(min_videos=0, max_videos=14),
        k=st.integers(min_value=0, max_value=8),
        cap=st.integers(min_value=0, max_value=12),
    )
    def test_M4_bounded_work(self, world, k, cap):
        videos, judgements, _, _ = world
        by_id = {v["id"]: v for v in videos}
        to_a = decide.to_analyse(videos, judgements, k)
        self.assertLessEqual(len(to_a), 2 * k)
        self.assertEqual(len(to_a), len(set(to_a)))
        for vid in to_a:
            self.assertIn(vid, by_id)
            self.assertTrue(decide.gate(by_id[vid])[0])
            j = judgements.get(vid)
            if j is not None:
                self.assertGreaterEqual(j["relevance"], 2)

        all_ids = [v["id"] for v in videos]
        to_e = decide.to_escalate(all_ids, judgements, cap=cap)
        self.assertLessEqual(len(to_e), cap)
        it = iter(all_ids)
        for vid in to_e:
            self.assertIn(vid, it)
            self.assertTrue(decide.uncertain(judgements.get(vid)))


class ResultInvariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="result_inv_")
        cls.db = _fresh_db(cls._tmp, "result.sqlite")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _next_ledger(self, prefix="l"):
        type(self)._seq += 1
        return os.path.join(self._tmp, f"{prefix}_{type(self)._seq}.jsonl")

    @DB_S
    @given(
        views_list=st.lists(st.integers(min_value=10_000, max_value=500_000), min_size=3, max_size=4),
        likes_list=st.lists(st.one_of(st.none(), st.integers(min_value=0, max_value=50_000)), min_size=3, max_size=4),
        comments_list=st.lists(st.one_of(st.none(), st.integers(min_value=0, max_value=5_000)), min_size=3, max_size=4),
        shares_list=st.lists(st.one_of(st.none(), st.integers(min_value=0, max_value=5_000)), min_size=3, max_size=4),
        saves_list=st.lists(st.one_of(st.none(), st.integers(min_value=0, max_value=5_000)), min_size=3, max_size=4),
    )
    def test_O1_stored_numbers(self, views_list, likes_list, comments_list, shares_list, saves_list):
        _clear_db(self.db)
        n = min(len(views_list), len(likes_list), len(comments_list), len(shares_list), len(saves_list))
        run_now = 1_760_000_000
        videos = []
        judgements = {}
        links_ok = {}
        for i in range(n):
            vid = f"tt:{i}"
            videos.append({
                "id": vid, "platform": "tiktok", "url": f"https://tiktok.com/@{LOWER_AUTHORS[i]}/video/{i}",
                "author": LOWER_AUTHORS[i], "title": LONG_CAPTION_BASES[i % len(LONG_CAPTION_BASES)],
                "text": LONG_CAPTION_BASES[i % len(LONG_CAPTION_BASES)],
                "published_at": run_now - (i + 2) * 86_400, "fetched_at": run_now,
                "views": views_list[i], "likes": likes_list[i], "comments": comments_list[i],
                "shares": shares_list[i], "saves": saves_list[i],
                "outlier": 4.0 + i, "baseline_n": 10, "age_days": float(i + 2), "perf": 0.8,
            })
            judgements[vid] = {"relevance": 5, "sure": 0.9, "reason": "fits niche", "source": "strong"}
            links_ok[vid] = True

        _, res = _seed_store_and_build(self.db, videos, judgements, links_ok, run_now)
        self.assertGreaterEqual(len(res["references"]), 3)
        self.assertEqual(niche.check(self.db, res), [])
        for ref in res["references"]:
            item = self.db.execute("SELECT * FROM items WHERE id=?", (ref["id"],)).fetchone()
            snap = D.latest_snapshot(self.db, ref["id"], run_id=1)
            self.assertEqual(ref["url"], item["url"])
            self.assertEqual(ref["published_at"], item["published_at"])
            self.assertEqual(ref["fetched_at"], snap["fetched_at"])
            nums = ref["numbers"]
            for field in ("views", "likes", "comments", "shares", "saves"):
                self.assertEqual(nums[field], snap[field])
                orig = nums[field]
                try:
                    nums[field] = (orig + 1) if isinstance(orig, int) else 123
                    self.assertTrue(niche.check(self.db, res), msg=f"mutating {field} went undetected")
                finally:
                    nums[field] = orig
            for field in ("age_days", "outlier", "baseline_n", "pace", "engagement"):
                orig = nums.get(field)
                if isinstance(orig, (int, float)) and not isinstance(orig, bool):
                    try:
                        nums[field] = orig + 1
                        self.assertTrue(niche.check(self.db, res), msg=f"mutating {field} went undetected")
                    finally:
                        nums[field] = orig
            orig_url = ref["url"]
            try:
                ref["url"] = "https://tampered.example/fake"
                self.assertTrue(niche.check(self.db, res))
            finally:
                ref["url"] = orig_url

    @DB_S
    @given(
        t1=st.integers(min_value=1_700_000_000, max_value=1_750_000_000),
        delta=st.integers(min_value=1, max_value=3000),
        tag=st.from_regex(r"[a-z]{3,8}", fullmatch=True),
    )
    def test_O2_cached_time(self, t1, delta, tag):
        _clear_db(self.db)
        t2 = t1 + delta
        ttl = delta + 600
        ledger = spend.Ledger(self._next_ledger("o2"), 500_000)
        provider = _FakeProvider(cost=50_000)
        self.db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (t1,))
        self.db.execute("INSERT INTO runs(id,started_at,status) VALUES(2,?,'running')", (t2,))
        with mock.patch("time.time", return_value=float(t1)):
            items1, cached1, charge1 = social.search_one(self.db, provider, ledger, "instagram", tag, 5, ["n"], ttl)
            for it in items1:
                D.upsert_item(self.db, 1, it)
        self.assertFalse(cached1)
        self.assertEqual(charge1, 50_000)

        with mock.patch("time.time", return_value=float(t2)):
            items2, cached2, charge2 = social.search_one(self.db, provider, ledger, "instagram", tag, 5, ["n"], ttl)
            for it in items2:
                D.upsert_item(self.db, 2, it)
        self.assertTrue(cached2)
        self.assertEqual(charge2, 0)
        self.assertEqual(len(provider.calls), 1)
        for it in items2:
            snap = D.latest_snapshot(self.db, it["id"], run_id=2)
            self.assertIsNotNone(snap)
            self.assertEqual(snap["fetched_at"], t1)

    @DB_S
    @given(n=st.integers(min_value=3, max_value=6))
    def test_O3_empty_next_stage_fields(self, n):
        _clear_db(self.db)
        run_now = 1_760_000_000
        videos = []
        judgements = {}
        links_ok = {}
        for i in range(n):
            vid = f"ig:{i}"
            videos.append({
                "id": vid, "platform": "instagram", "url": f"https://instagram.com/reel/r{i}",
                "author": LOWER_AUTHORS[i], "title": f"title {i}", "text": f"caption text {i}",
                "published_at": run_now - 86_400 * 3, "fetched_at": run_now,
                "views": 20_000 + i * 1000, "likes": 500, "comments": 20, "shares": 5, "saves": 10,
                "outlier": 3.5, "baseline_n": 8, "age_days": 3.0, "perf": 0.7,
            })
            judgements[vid] = {"relevance": 4, "sure": 0.9, "reason": "fits niche", "source": "light"}
            links_ok[vid] = True

        _, res = _seed_store_and_build(self.db, videos, judgements, links_ok, run_now)
        self.assertGreaterEqual(len(res["references"]), 3)
        for ref in res["references"]:
            audio = ref["audio"]
            cuts = ref["cuts"]
            self.assertEqual(audio["status"], "not_extracted")
            self.assertEqual(cuts["status"], "not_extracted")
            for k, val in audio.items():
                if k != "status":
                    self.assertIsNone(val)
            for k, val in cuts.items():
                if k != "status":
                    self.assertIsNone(val)
            for k in ("transcript", "music", "speech"):
                self.assertIn(k, audio)
                self.assertIsNone(audio[k])
            for k in ("cut_times", "shot_lengths", "caption_changes"):
                self.assertIn(k, cuts)
                self.assertIsNone(cuts[k])

    @DB_S
    @given(secret=st.from_regex(r"sk-secret-[A-Za-z0-9]{12,24}", fullmatch=True))
    def test_O4_no_secret(self, secret):
        _clear_db(self.db)
        with mock.patch.object(account, "publik_key", return_value=secret):
            p_apify = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": secret})
            p_publik = get_provider({"SEARCH_PROVIDER": "publik"})
            self.assertNotIn(secret, repr(p_apify))
            self.assertNotIn(secret, str(p_apify))
            self.assertNotIn(secret, repr(p_publik))
            self.assertNotIn(secret, str(p_publik))

            with self.assertRaises(RuntimeError) as cm:
                get_provider({"SEARCH_PROVIDER": "apify", "LLM_API_KEY": secret})
            self.assertNotIn(secret, str(cm.exception))

            err = urllib.error.HTTPError("https://api.apify.com/v2/acts", 401, "Unauthorized", {}, io.BytesIO(b"bad auth"))
            try:
                with mock.patch("urllib.request.urlopen", side_effect=answer_limits(err)):
                    try:
                        p_apify.search("instagram", "fitness", 5)
                    except Exception as ex:
                        self.assertNotIn(secret, str(ex))
            finally:
                err.close()

        lpath = self._next_ledger("o4")
        ledger = spend.Ledger(lpath, 50_000_000)
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(_FakeHTTPResp(b"[]"))):
            p_apify = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": secret})
            social.search_one(self.db, p_apify, ledger, "instagram", "fitness", 5, ["n"], 3600)
        with open(lpath, encoding="utf8") as f:
            self.assertNotIn(secret, f.read())

        run_now = 1_760_000_000
        videos = [{
            "id": f"tt:{i}", "platform": "tiktok", "url": f"https://tiktok.com/@{LOWER_AUTHORS[i]}/video/{i}",
            "author": LOWER_AUTHORS[i], "title": "tip", "text": "tip",
            "published_at": run_now - 86_400, "fetched_at": run_now,
            "views": 25_000, "likes": 1000, "comments": 10, "shares": 5, "saves": 5,
            "outlier": 4.0, "baseline_n": 10, "age_days": 1.0, "perf": 0.8,
        } for i in range(3)]
        js = {v["id"]: {"relevance": 5, "sure": 0.9, "reason": "fits", "source": "strong"} for v in videos}
        links = {v["id"]: True for v in videos}
        _, res = _seed_store_and_build(self.db, videos, js, links, run_now)
        self.assertNotIn(secret, json.dumps(res))


if __name__ == "__main__":
    unittest.main()
