"""Truth, grounding, CLI validation, result check, and collector behaviour tests (Rulings 27 to 30)."""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import atexit
import contextlib
import copy
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="truth_db_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "truth.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from hypothesis import given, settings, strategies as st  # noqa: E402
from researcher import (  # noqa: E402
    account,
    db as D,
    decide,
    describe,
    links,
    llm,
    measure,
    niche,
    providers,
    publik,
    search_cache,
    spend,
    util,
)
from researcher.collectors import social, video as video_collectors  # noqa: E402
from researcher.providers import SearchProvider, get_provider  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=60)
NL = chr(10)
TAB = chr(9)


class _NoNetworkTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()

        def _block_network(*args, **kwargs):
            raise AssertionError("network connection is forbidden in tests")

        def _forbid(name):
            def _fail(*args, **kwargs):
                raise AssertionError(f"{name} must never be called in tests")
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


def _fresh_db(tmpdir, name="store.sqlite"):
    path = os.path.join(tmpdir, name)
    old = D.DB_PATH
    D.DB_PATH = path
    try:
        return D.connect()
    finally:
        D.DB_PATH = old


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
        return NL.join(parts)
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
    return [(bid, NL.join(chunks[bid])) for bid in order]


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


def _default_describe_reply(idx=0):
    fmts = ("demo", "tutorial", "talking_head", "listicle")
    return json.dumps({
        "hook_quote": "",
        "hook_source": "none",
        "hook_type": "statement",
        "structure": ["Shows home workout move"],
        "format_label": fmts[idx % len(fmts)],
        "format_visual": "living room",
        "what_happens": "Creator demonstrates a short home workout.",
        "onscreen_text": [],
        "cta": "",
    })


def _yt_item(
    idx, text, author=None, views=50_000, likes=1200, comments=35, shares=10, saves=25,
    channel_median=10_000, channel_count=8, age_days=5, now_ts=None, niche_tag="busy dad fitness",
    include_fetched_at=False,
):
    t = int(time.time()) if now_ts is None else now_ts
    it = {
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
    if include_fetched_at:
        it["fetched_at"] = t
    return it


def _vid(
    vid="tt:1", platform="tiktok", url="https://tiktok.com/@alice/video/1",
    author="alice", title=None, text="Busy dad 15 min home workout", views=50_000,
    likes=1200, comments=40, shares=10, saves=20, outlier=8.0, baseline_n=12,
    age_days=5.0, published_at=1_759_500_000, fetched_at=1_760_000_000, perf=0.8,
):
    return {
        "id": vid, "platform": platform, "url": url, "author": author,
        "title": text[:120] if title is None else title, "text": text,
        "published_at": published_at, "fetched_at": fetched_at,
        "views": views, "likes": likes, "comments": comments, "shares": shares, "saves": saves,
        "outlier": outlier, "baseline_n": baseline_n, "age_days": age_days, "perf": perf,
    }


def _j(relevance=5, sure=0.9, reason="fits busy dad fitness", source="strong"):
    return {"relevance": relevance, "sure": sure, "reason": reason, "source": source}


def _parse_human_number(tok):
    s = tok.strip().replace(",", "").lower()
    mult = 1.0
    if s.endswith("k"):
        mult = 1_000.0
        s = s[:-1]
    elif s.endswith("m"):
        mult = 1_000_000.0
        s = s[:-1]
    return float(s) * mult


def _resolve_factor_and_base(why_it_works, actual_median):
    """Extract (factor, base) from the outlier clause of why_it_works.

    If the multiplier phrase names an explicit view count or floor number (e.g.
    "a floor of 100 views", "median of 101 views"), use that number; if it names
    the median without repeating the number (e.g. "the median of this channel's
    last 19 Shorts"), the named base is actual_median.
    """
    head = why_it_works.split(";", 1)[0]
    m_fac = re.search(r"(\d+(?:\.\d+)?)x\b", head, re.I)
    if not m_fac:
        return None, None
    factor = float(m_fac.group(1))
    after_x = head[m_fac.end():]
    base_phrase = re.split(r"\b(?:since|because)\b", after_x, maxsplit=1, flags=re.I)[0]

    # 1. Explicit view count ("100 views", "101-view")
    m_views = re.search(r"(\d[\d,]*(?:\.\d+)?[kKmM]?)[-\s]*views?\b", base_phrase, re.I)
    if m_views:
        return factor, _parse_human_number(m_views.group(1))

    # 2. Explicit number right after "floor" or "median" (not a count of Shorts/videos)
    m_med = re.search(
        r"(?:floor|median)(?:\s+of)?\s+(\d[\d,]*(?:\.\d+)?[kKmM]?)\b(?!\s*(?:other\s+)?(?:shorts?|videos?))",
        base_phrase,
        re.I,
    )
    if m_med:
        return factor, _parse_human_number(m_med.group(1))

    # 3. Names the channel/account median directly without repeating its numeric value
    if not re.search(r"\bfloor\b", base_phrase, re.I) and re.search(
        r"\b(?:median|usual|typical|baseline|shorts?|other\s+videos?)\b", base_phrase, re.I
    ):
        return factor, float(actual_median)

    return factor, None


def _run_niche_isolated(
    db_path,
    out_path,
    ledger_path,
    yt_items=None,
    tt_items=None,
    yt_errors=None,
    tt_errors=None,
    yt_calls=None,
    tt_calls=None,
    chat_fn=None,
    provider=None,
    tags=("dadfit",),
    queries=("dad workout",),
    accounts=(),
    niche_arg="busy dad fitness",
    k=4,
    max_usd=1.0,
    free_only=True,
    links_ok_fn=None,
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
        return copy.deepcopy(yt_list), list(yt_err_list)

    def fake_tt(*args, **kwargs):
        if tt_calls is not None:
            tt_calls.append((args, kwargs))
        return copy.deepcopy(tt_list), list(tt_err_list)

    def fake_frames(item, *args, **kwargs):
        return [], ""

    def fake_get_provider(env=None, *args, **kwargs):
        return provider

    env_updates = {"OCR_DB": db_path, "LLM_API_KEY": "test-key"}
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


# =============================================================================
# Ruling 27: Outlier floor of 100 when median < 100 (YouTube and TikTok)
# =============================================================================

class Ruling27OutlierFloorTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="ruling27_")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def test_medians_5_99_100_101_measure_videos_and_build_result_and_factor_base_law(self):
        run_now = 1_760_000_000
        views = 4_230
        yt_count = 19
        tt_other_count = 7
        medians = (5, 99, 100, 101)

        db = _fresh_db(self._tmp, "r27.sqlite")
        try:
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (run_now - 30,))
            db.execute("INSERT INTO source_status VALUES(1,'youtube',1,4,NULL)")
            db.execute("INSERT INTO source_status VALUES(1,'tiktok',1,32,NULL)")

            target_meta = {}
            for m in medians:
                yt_id = f"yt:med_{m}"
                yt_url = f"https://youtube.com/shorts/med_{m}"
                with mock.patch("time.time", return_value=float(run_now)):
                    D.upsert_item(db, 1, {
                        "id": yt_id,
                        "kind": "video",
                        "platform": "youtube",
                        "url": yt_url,
                        "title": f"Busy dad routine yt {m}",
                        "text": f"Busy dad routine yt {m}",
                        "author": f"yt_ch_{m}",
                        "published_at": run_now - 3 * 86_400,
                        "fetched_at": run_now,
                        "duration": 22.0,
                        "extra": {"channel_median": m, "channel_count": yt_count},
                        "niches": ["dads"],
                        "metrics": {"views": views, "likes": 210, "comments": 18, "shares": 5, "saves": 12},
                    })
                target_meta[yt_id] = ("youtube", m, yt_count, yt_url, f"yt_ch_{m}")

                tt_id = f"tt:med_{m}"
                tt_author = f"tt_acc_{m}"
                tt_url = f"https://tiktok.com/@{tt_author}/video/{m}"
                with mock.patch("time.time", return_value=float(run_now)):
                    D.upsert_item(db, 1, {
                        "id": tt_id,
                        "kind": "video",
                        "platform": "tiktok",
                        "url": tt_url,
                        "title": f"Busy dad routine tt {m}",
                        "text": f"Busy dad routine tt {m}",
                        "author": tt_author,
                        "published_at": run_now - 3 * 86_400,
                        "fetched_at": run_now,
                        "duration": 19.0,
                        "extra": {},
                        "niches": ["dads"],
                        "metrics": {"views": views, "likes": 210, "comments": 18, "shares": 5, "saves": 12},
                    })
                    for j in range(tt_other_count):
                        D.upsert_item(db, 1, {
                            "id": f"tt:base_{m}_{j}",
                            "kind": "video",
                            "platform": "tiktok",
                            "url": f"https://tiktok.com/@{tt_author}/video/base_{m}_{j}",
                            "title": f"Baseline video {j}",
                            "text": f"Baseline video {j}",
                            "author": tt_author,
                            "published_at": run_now - (6 + j) * 86_400,
                            "fetched_at": run_now,
                            "duration": 18.0,
                            "extra": {},
                            "niches": ["dads"],
                            "metrics": {"views": m, "likes": 1, "comments": 0, "shares": 0, "saves": 0},
                        })
                target_meta[tt_id] = ("tiktok", m, tt_other_count, tt_url, tt_author)
            db.commit()

            with mock.patch("time.time", return_value=float(run_now)):
                measure.videos(db, 1)

            # 1. Verify scores written by researcher.measure.videos
            videos = []
            for idx, (iid, (platform, m, expected_n, url, author)) in enumerate(target_meta.items()):
                row = db.execute("SELECT perf, parts FROM scores WHERE run_id=1 AND item_id=?", (iid,)).fetchone()
                self.assertIsNotNone(row, msg=f"missing score row for {iid}")
                parts = json.loads(row["parts"])
                expected_base = max(m, 100)
                expected_outlier = views / expected_base

                with self.subTest(layer="measure", platform=platform, median=m):
                    self.assertIsNotNone(parts.get("outlier"))
                    self.assertAlmostEqual(parts["outlier"], expected_outlier, delta=0.1)
                    self.assertEqual(parts.get("baseline_n"), expected_n)
                    basis = parts.get("outlier_basis") or ""
                    self.assertTrue(basis, msg=f"empty outlier_basis for {iid}")

                    if m < 100:
                        self.assertIn("views / 100", basis.lower())
                        self.assertIn("median", basis.lower())
                        self.assertIn(f"only {m}", basis)
                        self.assertIn(str(expected_n), basis)
                        if platform == "youtube":
                            self.assertIn("short", basis.lower())
                            self.assertNotIn("other shorts", basis.lower())
                        else:
                            self.assertIn("other videos", basis.lower())
                    else:
                        self.assertNotIn("only ", basis.lower())
                        self.assertNotIn("floor", basis.lower())
                        self.assertNotIn("because", basis.lower())
                        if m == 101:
                            self.assertNotIn("views / 100", basis.lower())

                fmts = ("demo", "tutorial", "talking_head", "listicle")
                db.execute(
                    "INSERT INTO descriptions VALUES(?,?,?,?,?)",
                    (iid, json.dumps({
                        "hook_quote": "", "hook_source": "none", "hook_type": "statement",
                        "structure": ["Shows home workout"], "format_label": fmts[idx % len(fmts)],
                        "format_visual": "home", "what_happens": "Shows a home workout.",
                        "onscreen_text": [], "cta": "",
                    }), "m", 1, run_now),
                )
                db.execute("INSERT INTO link_checks VALUES(?,1,200,?)", (url, run_now))
                videos.append(_vid(
                    iid, platform=platform, url=url, author=author,
                    text=f"Busy dad routine {platform} {m}", views=views,
                    likes=210, comments=18, shares=5, saves=12,
                    outlier=parts["outlier"], baseline_n=parts["baseline_n"],
                    age_days=parts["age_days"], published_at=run_now - 3 * 86_400,
                    fetched_at=run_now, perf=row["perf"],
                ))
            db.commit()

            # 2. Pass measured videos through niche.build_result and check wording + mathematical law
            js = {v["id"]: _j(5, 0.95, "fits busy dad fitness", "strong") for v in videos}
            links_ok = {v["id"]: True for v in videos}
            links_by_url = {v["url"]: True for v in videos}
            rec = decide.recommend(videos, js, links_ok, k=8, min_refs=3, min_authors=2)
            self.assertEqual(rec["status"], "ok")
            self.assertEqual(len(rec["references"]), 8)

            spend_info = {
                "paid_search_micros_this_run": 0,
                "paid_search_micros_total": 0,
                "cap_micros": 25_000_000,
                "llm_calls": 1,
            }
            decisions = [{"action": "stop", "platform": None, "tag": None, "why": "enough"}]
            result = niche.build_result(
                db, 1, "busy dad fitness", rec, js, links_by_url, spend_info, decisions, run_now,
            )
            self.assertEqual(niche.check(db, result), [])
            self.assertEqual(len(result["references"]), 8)

            for ref in result["references"]:
                iid = ref["id"]
                platform, m, expected_n, _, _ = target_meta[iid]
                expected_base = max(m, 100)
                why = ref["reason"]["why_it_works"]
                basis = ref["numbers"]["outlier_basis"] or ""

                with self.subTest(layer="build_result", platform=platform, median=m):
                    self.assertAlmostEqual(ref["numbers"]["outlier"], views / expected_base, delta=0.1)
                    if m < 100:
                        self.assertIn("floor", why.lower())
                        self.assertIn("100", why)
                        self.assertIn(f"only {m}", why)
                        self.assertIn("views / 100", basis.lower())
                    else:
                        self.assertNotIn("floor", why.lower())
                        self.assertNotIn(f"only {m}", why)
                        self.assertNotIn("only ", basis.lower())

                    if platform == "youtube":
                        self.assertNotIn("other shorts", why.lower())

                    # Law: factor in why_it_works times the base named in the same sentence equals views within rounding
                    factor, named_base = _resolve_factor_and_base(why, m)
                    self.assertIsNotNone(factor, msg=f"no factor in why_it_works: {why!r}")
                    self.assertIsNotNone(named_base, msg=f"no base named in why_it_works: {why!r}")
                    self.assertAlmostEqual(
                        named_base, float(expected_base), delta=0.5,
                        msg=f"wrong base {named_base} for median={m} in {why!r}",
                    )
                    self.assertLessEqual(
                        abs(factor * named_base - views),
                        0.1 * named_base + 1.0,
                        msg=f"law failed: {factor} * {named_base} != {views} in {why!r}",
                    )
        finally:
            db.close()


# =============================================================================
# Ruling 28: Grounded numbers in describe (what_happens, beats, hook_source)
# =============================================================================

class Ruling28GroundedNumbersTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="ruling28_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _run_dir(self, label):
        type(self)._seq += 1
        d = os.path.join(self._tmp, f"{label}_{self._seq}")
        os.makedirs(d, exist_ok=True)
        return d

    def test_grounded_numbers_hand_values(self):
        # Boundary 20 vs 21 (small counts <= 20 allowed without source; > 20 must be grounded)
        self.assertTrue(decide.grounded_numbers("Shows 3 exercises", ""))
        self.assertTrue(decide.grounded_numbers("Does 20 reps", ""))
        self.assertFalse(decide.grounded_numbers("Does 21 reps", ""))
        self.assertTrue(decide.grounded_numbers("Does 21 reps", "Complete 21 reps daily"))
        self.assertFalse(decide.grounded_numbers("Does 21 reps", "Complete 210 reps daily"))

        # Comma equivalence ("1,200" against "1200" and "1.2k")
        self.assertTrue(decide.grounded_numbers("Hit 1,200 views", "Reached 1200 views"))
        self.assertTrue(decide.grounded_numbers("Hit 1200 views", "Reached 1,200 views"))
        self.assertTrue(decide.grounded_numbers("Hit 1,200 views", "Reached 1.2k views"))
        self.assertFalse(decide.grounded_numbers("Hit 1,200 views", "Reached 100 views"))
        self.assertFalse(decide.grounded_numbers("Hit 1,200 views", ""))

        # Percentage (even when small, % must be grounded)
        self.assertFalse(decide.grounded_numbers("Boosts reach by 40%", ""))
        self.assertTrue(decide.grounded_numbers("Boosts reach by 40%", "Saw 40% higher reach"))
        self.assertFalse(decide.grounded_numbers("Only 5% faster", ""))
        self.assertTrue(decide.grounded_numbers("Only 5% faster", "Measured 5% faster"))

        # Multiplier x (even when small, x must be grounded)
        self.assertFalse(decide.grounded_numbers("Grew 3x overnight", ""))
        self.assertTrue(decide.grounded_numbers("Grew 3x overnight", "Account saw 3x growth"))
        self.assertTrue(decide.grounded_numbers("Grew 3X overnight", "Account saw 3x growth"))

        # k and m suffixes (even when small, k/m must be grounded)
        self.assertFalse(decide.grounded_numbers("Walks 5k steps", ""))
        self.assertTrue(decide.grounded_numbers("Walks 5k steps", "Walk 5000 steps a day"))
        self.assertFalse(decide.grounded_numbers("Reached 2m viewers", ""))
        self.assertTrue(decide.grounded_numbers("Reached 2m viewers", "Over 2,000,000 viewers"))

        # Combination: small count + grounded large number passes; small count + ungrounded large fails
        self.assertTrue(decide.grounded_numbers("3 exercises for 21 days", "Try this 21 days plan"))
        self.assertFalse(decide.grounded_numbers("3 exercises for 21 days", "Try this 3 exercises plan"))
        self.assertTrue(decide.grounded_numbers("No numbers at all", ""))
        self.assertTrue(decide.grounded_numbers("", ""))

    @PURE
    @given(n=st.integers(min_value=0, max_value=20))
    def test_hypothesis_small_plain_counts_0_to_20_always_allowed(self, n):
        self.assertTrue(decide.grounded_numbers(f"Creator shows {n} moves", ""))

    @PURE
    @given(
        tok=st.one_of(
            st.integers(min_value=21, max_value=99_999).map(str),
            st.integers(min_value=1_000, max_value=999_999).map(lambda n: f"{n:,}"),
            st.integers(min_value=1, max_value=100).map(lambda n: f"{n}%"),
            st.integers(min_value=2, max_value=50).map(lambda n: f"{n}x"),
            st.integers(min_value=1, max_value=99).map(lambda n: f"{n}k"),
            st.integers(min_value=1, max_value=99).map(lambda n: f"{n}m"),
        ),
        small=st.integers(min_value=1, max_value=20),
        extra_words=st.from_regex(r"[a-z ]{0,25}", fullmatch=True),
    )
    def test_hypothesis_grounded_numbers_law(self, tok, small, extra_words):
        claim = f"Does {small} moves and claims {tok} outcome"
        # Ungrounded against numberless text -> False
        self.assertFalse(decide.grounded_numbers(claim, extra_words))
        # Grounded when the token appears in source_text -> True
        src = f"{extra_words} real {tok} source"
        self.assertTrue(decide.grounded_numbers(claim, src))
        # Monotonicity: appending more context never breaks grounding
        self.assertTrue(decide.grounded_numbers(claim, f"{src} extra 999 context"))

    def test_describe_check_what_happens_structure_and_hook_source(self):
        db = _fresh_db(self._tmp, "desc_check.sqlite")
        try:
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,0,'running')")
            D.upsert_item(db, 1, {
                "id": "tt:check1",
                "kind": "video",
                "platform": "tiktok",
                "url": "https://tiktok.com/@coach/video/1",
                "title": "Lost 30 lbs with 40% less effort",
                "text": "Real caption with 1200 steps and 30 lbs goal",
                "author": "coach_sam",
                "published_at": 1_759_000_000,
                "niches": ["dads"],
                "metrics": {"views": 50_000},
            })
            db.commit()
            item = db.execute("SELECT * FROM items WHERE id='tt:check1'").fetchone()

            # 1. Ungrounded what_happens -> "" and logged
            for bad_what in (
                "Performs 45 pushups in a row",
                "Burns 2,500 calories fast",
                "Delivers 75% faster progress",
                "Gets 3x stronger in a week",
                "Hits 5k views easily",
            ):
                with self.subTest(bad_what=bad_what):
                    before_logs = db.execute("SELECT COUNT(*) FROM grounding_log WHERE run_id=1").fetchone()[0]
                    d = {"what_happens": bad_what, "structure": [], "_frames": 0}
                    fixed = describe._check(db, 1, item, d)
                    after_logs = db.execute("SELECT COUNT(*) FROM grounding_log WHERE run_id=1").fetchone()[0]
                    self.assertEqual(d["what_happens"], "")
                    self.assertGreaterEqual(fixed, 1)
                    self.assertGreater(after_logs, before_logs)

            # 2. Small counts (<= 20) and grounded numbers from title/text are kept
            d_ok = {
                "what_happens": "Demonstrates 3 exercises, 20 reps, 1,200 steps, 30 lbs and 40% less effort",
                "structure": ["3 exercises warmup", "Walk 1,200 steps", "Goal of 30 lbs"],
                "hook_quote": "Real caption with 1200 steps",
                "hook_source": "caption",
                "_frames": 0,
            }
            self.assertEqual(describe._check(db, 1, item, d_ok), 0)
            self.assertIn("3 exercises", d_ok["what_happens"])
            self.assertEqual(len(d_ok["structure"]), 3)
            self.assertEqual(d_ok["hook_source"], "caption")

            # 3. Frame text counts ONLY when _frames > 0
            d_frames_yes = {
                "what_happens": "Holds a 45 second plank on screen",
                "structure": ["45 second plank hold", "3 deep breaths"],
                "onscreen_text": ["45 second plank"],
                "hook_quote": "45 second plank",
                "hook_source": "frame",
                "_frames": 3,
            }
            self.assertEqual(describe._check(db, 1, item, d_frames_yes), 0)
            self.assertEqual(d_frames_yes["what_happens"], "Holds a 45 second plank on screen")
            self.assertEqual(d_frames_yes["structure"], ["45 second plank hold", "3 deep breaths"])
            self.assertEqual(d_frames_yes["hook_source"], "frame")

            d_frames_no = {
                "what_happens": "Holds a 45 second plank on screen",
                "structure": ["3 deep breaths", "45 second plank hold"],
                "onscreen_text": ["45 second plank"],
                "hook_quote": "45 second plank",
                "hook_source": "frame",
                "_frames": 0,
            }
            fixed_nf = describe._check(db, 1, item, d_frames_no)
            self.assertGreaterEqual(fixed_nf, 2)
            self.assertEqual(d_frames_no["what_happens"], "")
            self.assertEqual(d_frames_no["structure"], ["3 deep breaths"])
            self.assertEqual(d_frames_no["hook_quote"], "")
            self.assertEqual(d_frames_no["hook_source"], "none")

            # 4. structure drops only ungrounded beats while keeping good ones in order
            before_logs = db.execute("SELECT COUNT(*) FROM grounding_log WHERE run_id=1").fetchone()[0]
            d_beats = {
                "what_happens": "Simple routine.",
                "structure": [
                    "Shows 3 exercises",
                    "Burns 500 calories fast",
                    "Walks 1,200 steps",
                    "Promises 3x growth",
                    "Gains 80% strength",
                    "Ends with calm stretch",
                ],
                "_frames": 0,
            }
            fixed_b = describe._check(db, 1, item, d_beats)
            after_logs = db.execute("SELECT COUNT(*) FROM grounding_log WHERE run_id=1").fetchone()[0]
            self.assertEqual(
                d_beats["structure"],
                ["Shows 3 exercises", "Walks 1,200 steps", "Ends with calm stretch"],
            )
            self.assertGreaterEqual(fixed_b, 3)
            self.assertGreater(after_logs, before_logs)

            # 5. Removed hook_quote sets hook_source to "none" (ruling 32: no frames, so no frame quote)
            for src_kind, nframes in (("caption", 0), ("frame", 0)):
                with self.subTest(hook_source=src_kind, frames=nframes):
                    d_hook = {
                        "hook_quote": "invented quote nobody ever said",
                        "hook_source": src_kind,
                        "onscreen_text": ["unrelated text"] if nframes else [],
                        "_frames": nframes,
                    }
                    fixed_h = describe._check(db, 1, item, d_hook)
                    self.assertGreaterEqual(fixed_h, 1)
                    self.assertEqual(d_hook["hook_quote"], "")
                    self.assertEqual(d_hook["hook_source"], "none")

            # 6. Ruling 32: with frames, a quote marked "frame" is kept even when onscreen_text does not repeat it
            d_hook_kept = {
                "hook_quote": "Stop doing this one thing",
                "hook_source": "frame",
                "onscreen_text": ["unrelated text"],
                "_frames": 3,
            }
            describe._check(db, 1, item, d_hook_kept)
            self.assertEqual(d_hook_kept["hook_quote"], "Stop doing this one thing")
            self.assertEqual(d_hook_kept["hook_source"], "frame")
        finally:
            db.close()

    def _r33_item(self, label):
        db = _fresh_db(self._tmp, f"r33_{label}.sqlite")
        db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,0,'running')")
        D.upsert_item(db, 1, {
            "id": "tt:r33",
            "kind": "video",
            "platform": "tiktok",
            "url": "https://tiktok.com/@coach/video/33",
            "title": "Lost 30 lbs with 40% less effort",
            "text": "Real caption with 1200 steps and 30 lbs goal",
            "author": "coach_sam",
            "published_at": 1_759_000_000,
            "niches": ["dads"],
            "metrics": {"views": 50_000},
        })
        db.commit()
        item = db.execute("SELECT * FROM items WHERE id='tt:r33'").fetchone()
        return db, item

    def test_ruling33_decimal_numbers_always_need_a_source(self):
        self.assertFalse(decide.grounded_numbers("Took 3.5 minutes", ""))
        self.assertTrue(decide.grounded_numbers("Took 3.5 minutes", "3.5 minutes"))
        self.assertTrue(decide.grounded_numbers("Took 3 minutes", ""))

    def test_ruling33_frame_quote_numbers_are_a_source_when_frames_present(self):
        db, item = self._r33_item("frames_yes")
        try:
            d = {
                "what_happens": "Shows a 50% banner",
                "structure": ["Shows a 50% banner", "Ends with calm stretch"],
                "hook_quote": "50% off today",
                "hook_source": "frame",
                "onscreen_text": [],
                "_frames": 4,
            }
            describe._check(db, 1, item, d)
            self.assertEqual(d["hook_quote"], "50% off today")
            self.assertEqual(d["hook_source"], "frame")
            self.assertIn("Shows a 50% banner", d["what_happens"])
            self.assertIn("Shows a 50% banner", d["structure"])
            self.assertIn("Ends with calm stretch", d["structure"])
        finally:
            db.close()

    def test_ruling33_frame_quote_removed_without_frames(self):
        db, item = self._r33_item("frames_no")
        try:
            d = {
                "what_happens": "Shows a 50% banner",
                "structure": ["Shows a 50% banner", "Ends with calm stretch"],
                "hook_quote": "50% off today",
                "hook_source": "frame",
                "onscreen_text": [],
                "_frames": 0,
            }
            fixed = describe._check(db, 1, item, d)
            self.assertGreaterEqual(fixed, 1)
            self.assertEqual(d["hook_quote"], "")
            self.assertEqual(d["hook_source"], "none")
            self.assertEqual(d["what_happens"], "")
            self.assertEqual(d["structure"], ["Ends with calm stretch"])
        finally:
            db.close()

    def test_ruling33_blank_onscreen_entries_never_match_caption_quote(self):
        quote = "Secret move nobody shows"
        db, item = self._r33_item("blank_onscreen")
        try:
            for onscreen in ([""], ["  "], ["", "unrelated words"]):
                with self.subTest(onscreen_text=onscreen):
                    d = {
                        "hook_quote": quote,
                        "hook_source": "caption",
                        "onscreen_text": list(onscreen),
                        "_frames": 3,
                    }
                    describe._check(db, 1, item, d)
                    self.assertEqual(d["hook_quote"], "")
                    self.assertEqual(d["hook_source"], "none")
            d_real = {
                "hook_quote": quote,
                "hook_source": "caption",
                "onscreen_text": ["", quote],
                "_frames": 3,
            }
            describe._check(db, 1, item, d_real)
            self.assertEqual(d_real["hook_quote"], quote)
            self.assertEqual(d_real["hook_source"], "frame")
        finally:
            db.close()

    def test_niche_run_with_lying_describe_model(self):
        d = self._run_dir("lying_describe")
        db_path = os.path.join(d, "store.sqlite")
        out_path = os.path.join(d, "refs.json")
        ledger_path = os.path.join(d, "ledger.jsonl")

        yt_items = [
            _yt_item(i, f"Busy dad 30 min home workout routine {i}", views=50_000 + i * 1_000)
            for i in range(4)
        ]
        fmts = ("demo", "tutorial", "talking_head", "listicle")
        desc_i = [0]

        def chat_lying_describe(stage, content, *args, **kwargs):
            if stage == "describe":
                idx = desc_i[0]
                desc_i[0] += 1
                return json.dumps({
                    "hook_quote": "fabricated hook quote nobody wrote",
                    "hook_source": "caption",
                    "hook_type": "statement",
                    "structure": [
                        "Shows 3 exercises",
                        "Burns 500 calories fast",
                        "Delivers 3x faster gains",
                        "Completes 30 min circuit",
                    ],
                    "format_label": fmts[idx % len(fmts)],
                    "format_visual": "living room",
                    "what_happens": "Creator burns 500 calories with 40% more power",
                    "onscreen_text": [],
                    "cta": "",
                })
            sections = _parse_batch_sections(content)
            return json.dumps([
                {"id": bid, "relevance": 5, "sure": 0.95, "reason": "fits busy dad fitness"}
                for bid, _ in sections
            ])

        rc, data = _run_niche_isolated(
            db_path=db_path, out_path=out_path, ledger_path=ledger_path,
            yt_items=yt_items, chat_fn=chat_lying_describe, k=4, free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)
        self.assertGreater(desc_i[0], 0)

        for ref in data["references"]:
            self.assertEqual(ref["what_happens"], "")
            self.assertEqual(ref["beats"], ["Shows 3 exercises", "Completes 30 min circuit"])
            self.assertEqual(ref["hook"]["quote"], "")
            self.assertEqual(ref["hook"]["source"], "none")

        self.assertTrue(data["grounding"], msg="expected grounding issues logged in result")

        db = _fresh_db(d, "store.sqlite")
        try:
            self.assertEqual(niche.check(db, data), [])
        finally:
            db.close()

    def test_niche_run_with_old_lying_description_already_in_store(self):
        d = self._run_dir("old_lying_store")
        db_path = os.path.join(d, "store.sqlite")
        out_path = os.path.join(d, "refs.json")
        ledger_path = os.path.join(d, "ledger.jsonl")

        now_ts = int(time.time())
        yt_items = [
            _yt_item(i, f"Busy dad morning stretch routine {i}", views=50_000 + i * 1_000, now_ts=now_ts)
            for i in range(4)
        ]

        # Pre-populate store with old lying descriptions (both frames=3 and frames=0)
        db_pre = _fresh_db(d, "store.sqlite")
        try:
            db_pre.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'ok')", (now_ts - 86_400,))
            fmts = ("demo", "tutorial", "talking_head", "listicle")
            for idx, it in enumerate(yt_items):
                D.upsert_item(db_pre, 1, it)
                if idx % 2 == 0:
                    # frames=3: onscreen_text "25 min timer" IS grounded, 950/4x/fake hook are NOT
                    old_desc = {
                        "hook_quote": "old invented quote never written",
                        "hook_source": "caption",
                        "hook_type": "question",
                        "structure": ["Shows 3 stretches", "25 min timer on screen", "Burns 950 calories", "Promises 4x speed"],
                        "format_label": fmts[idx % len(fmts)],
                        "format_visual": "mat",
                        "what_happens": "Old cached lie claiming 950 calories and 80% fat loss",
                        "onscreen_text": ["25 min timer"],
                        "cta": "",
                    }
                    frames = 3
                else:
                    # frames=0: onscreen_text "750 reps" is NOT grounded because frames == 0
                    old_desc = {
                        "hook_quote": "750 reps challenge",
                        "hook_source": "frame",
                        "hook_type": "statement",
                        "structure": ["Shows 2 exercises", "750 reps challenge"],
                        "format_label": fmts[idx % len(fmts)],
                        "format_visual": "mat",
                        "what_happens": "Claims 750 reps challenge from frame",
                        "onscreen_text": ["750 reps challenge"],
                        "cta": "",
                    }
                    frames = 0
                db_pre.execute(
                    "INSERT INTO descriptions VALUES(?,?,?,?,?)",
                    (it["id"], json.dumps(old_desc), "old-model", frames, now_ts - 86_400),
                )
            db_pre.commit()
        finally:
            db_pre.close()

        describe_called = []

        def chat_no_describe(stage, content, *args, **kwargs):
            if stage == "describe":
                describe_called.append(content)
                return _default_describe_reply(len(describe_called))
            sections = _parse_batch_sections(content)
            return json.dumps([
                {"id": bid, "relevance": 5, "sure": 0.95, "reason": "fits busy dad fitness"}
                for bid, _ in sections
            ])

        rc, data = _run_niche_isolated(
            db_path=db_path, out_path=out_path, ledger_path=ledger_path,
            yt_items=yt_items, chat_fn=chat_no_describe, k=4, free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)
        self.assertEqual(describe_called, [], msg="expected existing stored descriptions to be reused")

        by_id = {r["id"]: r for r in data["references"]}
        for idx, it in enumerate(yt_items):
            ref = by_id[it["id"]]
            self.assertEqual(ref["what_happens"], "")
            self.assertEqual(ref["hook"]["quote"], "")
            self.assertEqual(ref["hook"]["source"], "none")
            joined_beats = " ".join(ref["beats"])
            for lie in ("950", "4x", "80%", "750"):
                self.assertNotIn(lie, joined_beats)
            if idx % 2 == 0:
                self.assertEqual(ref["beats"], ["Shows 3 stretches", "25 min timer on screen"])
            else:
                self.assertEqual(ref["beats"], ["Shows 2 exercises"])

        db = _fresh_db(d, "store.sqlite")
        try:
            self.assertEqual(niche.check(db, data), [])
        finally:
            db.close()


# =============================================================================
# Ruling 29: niche.cli(argv) validation, stderr, exit codes, no run row/fetch
# =============================================================================

class Ruling29CliValidationTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="ruling29_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _case_dir(self, label):
        type(self)._seq += 1
        d = os.path.join(self._tmp, f"{label}_{self._seq}")
        os.makedirs(d, exist_ok=True)
        return d

    def _call_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = niche.cli(list(argv))
            except SystemExit as ex:
                rc = ex.code if isinstance(ex.code, int) else (1 if ex.code else 0)
        return rc, out.getvalue(), err.getvalue()

    def _assert_no_run_row(self, db_path):
        if not os.path.exists(db_path):
            return
        con = sqlite3.connect(db_path)
        try:
            has_runs = con.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'"
            ).fetchone()
            if has_runs:
                count = con.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
                self.assertEqual(count, 0, msg=f"expected no run row in {db_path}, found {count}")
        finally:
            con.close()

    def _assert_clean_one_line_error(self, rc, expected_rc, out, err, db_path):
        self.assertEqual(rc, expected_rc, msg=f"expected exit {expected_rc}, got {rc}; stderr={err!r}")
        self.assertNotIn("Traceback", err)
        self.assertNotIn("Traceback", out)
        lines = [ln for ln in err.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1, msg=f"expected exactly one stderr line, got {err!r}")
        self._assert_no_run_row(db_path)
        return lines[0]

    def _clean_env(self, db_path, home_dir, extra=None):
        env = dict(os.environ)
        env["HOME"] = home_dir
        if os.name == "nt":
            env["USERPROFILE"] = home_dir
        env["OCR_DB"] = db_path
        for var in (
            "LLM_API_KEY",
            "LLM_COMMAND",
            "PUBLIK_API_KEY",
            "APIFY_TOKEN",
            "SEARCH_API_KEY",
            "SEARCH_PROVIDER",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
        ):
            env.pop(var, None)
        if extra:
            env.update(extra)
        return env

    def _forbid_fetch_stack(self, stack, db_path, env, forbid_llm=True, chat_fn=None):
        def _forbid(name):
            def _fail(*args, **kwargs):
                raise AssertionError(f"{name} must not be called")
            return _fail

        stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
        stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
        stack.enter_context(mock.patch.object(video_collectors, "youtube", side_effect=_forbid("video.youtube")))
        stack.enter_context(mock.patch.object(video_collectors, "tiktok", side_effect=_forbid("video.tiktok")))
        stack.enter_context(mock.patch.object(social, "search_one", side_effect=_forbid("social.search_one")))
        stack.enter_context(mock.patch.object(links, "check_many", side_effect=_forbid("links.check_many")))
        stack.enter_context(mock.patch.object(describe, "frames_for", side_effect=_forbid("describe.frames_for")))
        stack.enter_context(mock.patch.object(urllib.request, "urlopen", side_effect=_forbid("urlopen")))
        if forbid_llm:
            stack.enter_context(mock.patch.object(llm, "chat", side_effect=_forbid("llm.chat")))
        elif chat_fn is not None:
            stack.enter_context(mock.patch.object(llm, "chat", side_effect=chat_fn))

    def test_max_usd_nan_inf_negative_exit_2_no_run_no_fetch(self):
        for bad_val in ("nan", "inf", "-inf", "-1"):
            with self.subTest(max_usd=bad_val):
                d = self._case_dir(f"max_usd_{bad_val}")
                db_path = os.path.join(d, "store.sqlite")
                out_path = os.path.join(d, "refs.json")
                home_dir = os.path.join(d, "home")
                os.makedirs(home_dir, exist_ok=True)
                env = self._clean_env(db_path, home_dir, extra={"LLM_API_KEY": "test-key"})
                with contextlib.ExitStack() as stack:
                    self._forbid_fetch_stack(stack, db_path, env, forbid_llm=True)
                    rc, out, err = self._call_cli([
                        "busy dad fitness", "--tags", "dadfit", "--max-usd", bad_val, "--out", out_path,
                    ])
                self._assert_clean_one_line_error(rc, 2, out, err, db_path)

    def test_k_below_three_exit_2_no_run_no_fetch(self):
        # Ruling 31: --k must be at least 3 (min_refs); smaller values are refused before any run row or fetch.
        for bad_k in ("0", "1", "2", "-1"):
            with self.subTest(k=bad_k):
                d = self._case_dir(f"k_{bad_k}")
                db_path = os.path.join(d, "store.sqlite")
                out_path = os.path.join(d, "refs.json")
                home_dir = os.path.join(d, "home")
                os.makedirs(home_dir, exist_ok=True)
                env = self._clean_env(db_path, home_dir, extra={"LLM_API_KEY": "test-key"})
                with contextlib.ExitStack() as stack:
                    self._forbid_fetch_stack(stack, db_path, env, forbid_llm=True)
                    rc, out, err = self._call_cli([
                        "busy dad fitness", "--tags", "dadfit", "--k", bad_k, "--out", out_path,
                    ])
                self._assert_clean_one_line_error(rc, 2, out, err, db_path)

    def test_unknown_app_exit_2_no_run_no_fetch(self):
        d = self._case_dir("unknown_app")
        db_path = os.path.join(d, "store.sqlite")
        out_path = os.path.join(d, "refs.json")
        home_dir = os.path.join(d, "home")
        os.makedirs(home_dir, exist_ok=True)
        env = self._clean_env(db_path, home_dir, extra={"LLM_API_KEY": "test-key"})
        with contextlib.ExitStack() as stack:
            self._forbid_fetch_stack(stack, db_path, env, forbid_llm=True)
            rc, out, err = self._call_cli([
                "busy dad fitness", "--app", "no_such_app_slug_xyz", "--free-only", "--out", out_path,
            ])
        line = self._assert_clean_one_line_error(rc, 2, out, err, db_path)
        self.assertIn("no_such_app_slug_xyz", line)

    def test_search_provider_unknown_and_apify_without_key_exit_2_no_run_no_fetch(self):
        cases = [
            ("unknown", {"SEARCH_PROVIDER": "unknown_vendor_xyz"}),
            ("apify_missing_key", {"SEARCH_PROVIDER": "apify"}),
            ("apify_spaces_key", {"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": "   " + TAB + "  "}),
        ]
        for label, extra in cases:
            with self.subTest(case=label):
                d = self._case_dir(f"prov_{label}")
                db_path = os.path.join(d, "store.sqlite")
                out_path = os.path.join(d, "refs.json")
                home_dir = os.path.join(d, "home")
                os.makedirs(home_dir, exist_ok=True)
                env = self._clean_env(db_path, home_dir, extra={"LLM_API_KEY": "test-key", **extra})
                with contextlib.ExitStack() as stack:
                    self._forbid_fetch_stack(stack, db_path, env, forbid_llm=True)
                    rc, out, err = self._call_cli([
                        "busy dad fitness", "--tags", "dadfit", "--out", out_path,
                    ])
                self._assert_clean_one_line_error(rc, 2, out, err, db_path)

    def test_bad_search_provider_with_free_only_goes_on(self):
        cases = [
            ("unknown_free", {"SEARCH_PROVIDER": "unknown_vendor_xyz"}),
            ("apify_nokey_free", {"SEARCH_PROVIDER": "apify"}),
            ("apify_spaces_free", {"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": "   "}),
        ]
        for label, extra in cases:
            with self.subTest(case=label):
                d = self._case_dir(label)
                db_path = os.path.join(d, "store.sqlite")
                out_path = os.path.join(d, "refs.json")
                home_dir = os.path.join(d, "home")
                os.makedirs(home_dir, exist_ok=True)
                # Also exercise outer-space stripping on LLM_API_KEY
                env = self._clean_env(db_path, home_dir, extra={"LLM_API_KEY": "  test-key  ", **extra})
                yt_items = [
                    _yt_item(i, f"Busy dad free workout {i}", views=50_000 + i * 1_000)
                    for i in range(9)
                ]
                desc_i = [0]

                def chat_ok(stage, content, *args, **kwargs):
                    if stage == "describe":
                        desc_i[0] += 1
                        return _default_describe_reply(desc_i[0])
                    sections = _parse_batch_sections(content)
                    return json.dumps([
                        {"id": bid, "relevance": 5, "sure": 0.95, "reason": "fits busy dad fitness"}
                        for bid, _ in sections
                    ])

                ledger_path = os.path.join(d, "ledger.jsonl")
                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.dict(os.environ, env, clear=True))
                    stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
                    if hasattr(social, "LEDGER_PATH"):
                        stack.enter_context(mock.patch.object(social, "LEDGER_PATH", ledger_path))
                    if hasattr(niche, "LEDGER_PATH"):
                        stack.enter_context(mock.patch.object(niche, "LEDGER_PATH", ledger_path))
                    stack.enter_context(mock.patch.object(
                        video_collectors, "youtube",
                        side_effect=lambda db, wide=False: (copy.deepcopy(yt_items), []),
                    ))
                    stack.enter_context(mock.patch.object(video_collectors, "tiktok", return_value=([], [])))
                    stack.enter_context(mock.patch.object(llm, "chat", side_effect=chat_ok))
                    stack.enter_context(mock.patch.object(links, "check_many", side_effect=_make_links_fake()))
                    stack.enter_context(mock.patch.object(describe, "frames_for", return_value=([], "")))
                    rc, out, err = self._call_cli([
                        "busy dad fitness",
                        "--tags", "dadfit",
                        "--queries", "dad workout",
                        "--k", "3",
                        "--free-only",
                        "--out", out_path,
                    ])

                self.assertEqual(rc, 0, msg=f"expected --free-only to succeed; stderr={err!r}")
                self.assertTrue(os.path.isfile(out_path))
                with open(out_path, encoding="utf8") as f:
                    data = json.load(f)
                self.assertEqual(data["status"], "ok")
                self.assertEqual(len(data["references"]), 3)
                db = _fresh_db(d, "store.sqlite")
                try:
                    self.assertEqual(niche.check(db, data), [])
                finally:
                    db.close()

    def test_llm_api_key_of_spaces_counts_as_missing(self):
        for blank in ("   ", TAB + "  " + NL):
            with self.subTest(blank=repr(blank)):
                d = self._case_dir("spaces_llm_key")
                db_path = os.path.join(d, "store.sqlite")
                out_path = os.path.join(d, "refs.json")
                home_dir = os.path.join(d, "home")
                os.makedirs(home_dir, exist_ok=True)
                env = self._clean_env(db_path, home_dir, extra={"LLM_API_KEY": blank})
                with contextlib.ExitStack() as stack:
                    self._forbid_fetch_stack(stack, db_path, env, forbid_llm=True)
                    rc, out, err = self._call_cli([
                        "busy dad fitness", "--tags", "dadfit", "--free-only", "--out", out_path,
                    ])
                line = self._assert_clean_one_line_error(rc, 1, out, err, db_path)
                self.assertTrue(
                    any(tok in line for tok in ("LLM_API_KEY", "LLM_COMMAND", "signin")),
                    msg=f"expected missing-key guidance in stderr, got {line!r}",
                )

    def test_outer_spaces_trimmed_from_provider_keys(self):
        p = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": "  tok_trimmed_123  "})
        self.assertIsInstance(p, SearchProvider)
        self.assertEqual(p.name, "apify")
        self.assertNotIn("tok_trimmed_123", repr(p))

        # Spaces-only key counts as missing
        with self.assertRaises(RuntimeError):
            get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": "   " + TAB + " "})

    def test_model_gives_junk_when_search_words_needed_exit_1_no_run_no_fetch(self):
        for label, junk_reply in (
            ("prose", "Sorry, I cannot generate search words right now."),
            ("empty_json", "{}"),
            ("empty_lists", json.dumps({"youtube_hashtags": [], "youtube_queries": [], "social_hashtags": []})),
        ):
            with self.subTest(reply=label):
                d = self._case_dir(f"junk_profile_{label}")
                db_path = os.path.join(d, "store.sqlite")
                out_path = os.path.join(d, "refs.json")
                home_dir = os.path.join(d, "home")
                os.makedirs(home_dir, exist_ok=True)
                env = self._clean_env(db_path, home_dir, extra={"LLM_API_KEY": "test-key"})
                llm_calls = []

                def junk_chat(*args, **kwargs):
                    llm_calls.append(args)
                    return junk_reply

                with contextlib.ExitStack() as stack:
                    self._forbid_fetch_stack(stack, db_path, env, forbid_llm=False, chat_fn=junk_chat)
                    rc, out, err = self._call_cli([
                        "busy dad fitness", "--free-only", "--out", out_path,
                    ])
                self._assert_clean_one_line_error(rc, 1, out, err, db_path)
                self.assertGreaterEqual(len(llm_calls), 1)


# =============================================================================
# Ruling 30: niche.check for each fault alone on a previously good result
# =============================================================================

class Ruling30NicheCheckSingleFaultTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="ruling30_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _build_good_fixture(
        self,
        name,
        n=5,
        k=5,
        authors=None,
        formats=None,
        relevances=None,
        fits=None,
        titles=None,
        texts=None,
        onscreen_texts=None,
        frames_list=None,
    ):
        type(self)._seq += 1
        db = _fresh_db(self._tmp, f"{name}_{self._seq}.sqlite")
        run_now = 1_760_000_000
        db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (run_now - 60,))
        db.execute("INSERT INTO source_status VALUES(1,'tiktok',1,?,NULL)", (n,))

        authors = authors or [f"author_{i}" for i in range(n)]
        formats = formats if formats is not None else ["demo", "tutorial", "talking_head", "listicle", "vlog"][:n]
        relevances = relevances or [5] * n
        fits = fits or ["fits busy dad fitness"] * n
        titles = titles or [f"Title 15 min routine {i}" for i in range(n)]
        texts = texts or [f"Body caption with 30 days workout {i}" for i in range(n)]
        onscreen_texts = onscreen_texts or [[] for _ in range(n)]
        frames_list = frames_list or [2] * n

        videos = []
        js = {}
        fmt_map = {}
        for i in range(n):
            iid = f"tt:r30_{i}"
            url = f"https://tiktok.com/@{authors[i].lower()}/video/{100 + i}"
            v = _vid(
                iid, platform="tiktok", url=url, author=authors[i],
                title=titles[i], text=texts[i],
                views=60_000 + i * 2_000, likes=1_500 + i * 50, comments=30 + i,
                shares=10 + i, saves=20 + i, outlier=6.0 + i * 0.2, baseline_n=10,
                age_days=4.0, published_at=run_now - 4 * 86_400, fetched_at=run_now,
                perf=0.8,
            )
            videos.append(v)
            js[iid] = _j(relevance=relevances[i], sure=0.9, reason=fits[i], source="strong")
            fmt_map[iid] = formats[i]

            D.upsert_item(db, 1, {
                "id": iid, "kind": "video", "platform": "tiktok", "url": url,
                "title": titles[i], "text": texts[i], "author": authors[i],
                "published_at": v["published_at"], "fetched_at": run_now, "duration": 20.0,
                "extra": {}, "niches": ["dads"],
                "metrics": {m: v[m] for m in ("views", "likes", "comments", "shares", "saves")},
            })
            parts = {
                "outlier": v["outlier"], "outlier_basis": "median of 10 other videos of the account",
                "baseline_n": 10, "age_days": 4.0, "pace": round(v["views"] / 4.0, 2), "engagement": 0.03,
            }
            db.execute("INSERT INTO scores VALUES(1,?,?,?)", (iid, v["perf"], json.dumps(parts)))
            db.execute(
                "INSERT INTO descriptions VALUES(?,?,?,?,?)",
                (iid, json.dumps({
                    "hook_quote": "", "hook_source": "none", "hook_type": "statement",
                    "structure": ["Shows home move"], "format_label": formats[i],
                    "format_visual": "studio", "what_happens": "Shows a home workout.",
                    "onscreen_text": onscreen_texts[i], "cta": "",
                }), "m", frames_list[i], run_now),
            )
            db.execute("INSERT INTO link_checks VALUES(?,1,200,?)", (url, run_now))
        db.commit()

        links_ok = {v["id"]: True for v in videos}
        links_by_url = {v["url"]: True for v in videos}
        rec = decide.recommend(videos, js, links_ok, k=k, formats=fmt_map, min_refs=3, min_authors=2)
        spend_info = {
            "paid_search_micros_this_run": 0,
            "paid_search_micros_total": 0,
            "cap_micros": 25_000_000,
            "llm_calls": 1,
        }
        decisions = [{"action": "stop", "platform": None, "tag": None, "why": "enough"}]
        result = niche.build_result(
            db, 1, "busy dad fitness", rec, js, links_by_url, spend_info, decisions, run_now,
        )
        return db, result

    def test_relevance_below_4_in_references_caught_and_4_allowed(self):
        # Ruling 37: references are strong only (relevance 4 or 5). Relevance 3 goes to loosely_related, so
        # the good fixture uses 4 and 5 and a 3 in references must be caught (ruling 40).
        db, good = self._build_good_fixture("rel4", n=3, k=3, relevances=[4, 4, 5])
        try:
            self.assertEqual(niche.check(db, good), [])
            for bad_rel in (3, 2, 1, 0, -1, None):
                with self.subTest(relevance=bad_rel):
                    bad = copy.deepcopy(good)
                    bad["references"][0]["reason"]["relevance"] = bad_rel
                    self.assertTrue(
                        niche.check(db, bad),
                        msg=f"expected niche.check to reject relevance={bad_rel!r}",
                    )
            self.assertEqual(niche.check(db, good), [])
        finally:
            db.close()

    def test_more_than_2_references_of_one_author_caught_case_insensitive(self):
        # Control: 2 references of same author (mixed case) pass
        db, good = self._build_good_fixture(
            "author_cap", n=5, k=5, authors=["Alice", "alice", "bob", "carol", "dave"],
        )
        try:
            self.assertEqual(niche.check(db, good), [])

            # Fault alone: make a 3rd reference share author "ALICE" (both in result AND in DB so no author mismatch)
            bad = copy.deepcopy(good)
            target_id = bad["references"][2]["id"]
            bad["references"][2]["author"] = "ALICE"
            db.execute("UPDATE items SET author='ALICE' WHERE id=?", (target_id,))
            db.commit()

            self.assertTrue(
                niche.check(db, bad),
                msg="expected niche.check to reject 3 references of one author (case-insensitive)",
            )
        finally:
            db.close()

    def test_more_than_4_references_of_one_non_empty_format_caught_empty_allowed(self):
        # Control 1: 4 of "talking_head" + 1 of "tutorial" passes
        db, good = self._build_good_fixture(
            "fmt_cap", n=5, k=5,
            formats=["talking_head", "talking_head", "talking_head", "talking_head", "tutorial"],
        )
        try:
            self.assertEqual(niche.check(db, good), [])

            # Fault alone: change 5th format label to "talking_head" (both in result and DB description)
            bad = copy.deepcopy(good)
            target = next(r for r in bad["references"] if r["format"]["label"] == "tutorial")
            target["format"]["label"] = "talking_head"
            row = db.execute("SELECT data FROM descriptions WHERE item_id=?", (target["id"],)).fetchone()
            desc_data = json.loads(row["data"])
            desc_data["format_label"] = "talking_head"
            db.execute("UPDATE descriptions SET data=? WHERE item_id=?", (json.dumps(desc_data), target["id"]))
            db.commit()

            self.assertTrue(
                niche.check(db, bad),
                msg="expected niche.check to reject 5 references of one non-empty format label",
            )
        finally:
            db.close()

        # Control 2: 5 references with empty format label "" MUST pass
        db_empty, good_empty = self._build_good_fixture(
            "fmt_empty", n=5, k=5, formats=["", "", "", "", ""],
        )
        try:
            self.assertEqual(niche.check(db_empty, good_empty), [])
        finally:
            db_empty.close()

    def test_ungrounded_number_in_reason_fit_caught_and_all_four_sources_allowed(self):
        # Positive controls: number grounded in (0) title, (1) text, (2) author, (3) frame onscreen_text
        db, good = self._build_good_fixture(
            "fit_sources",
            n=4,
            k=4,
            authors=["coach_a", "coach_b", "coach42", "coach_d"],
            titles=["15 min dad stretch", "Simple title", "Another title", "Fourth title"],
            texts=["plain body", "Plan lasts 30 days", "plain body", "plain body"],
            onscreen_texts=[[], [], [], ["75 second hold"]],
            frames_list=[0, 0, 0, 3],
            fits=[
                "Great 15 min routine",
                "Clear 30 days plan",
                "By coach 42 for dads",
                "Shows 75 second hold",
            ],
        )
        try:
            self.assertEqual(niche.check(db, good), [])

            for bad_fit in (
                "Promises 999 reps",
                "Boosted reach by 40%",
                "Saw 3x higher views",
                "Includes 7 secret moves",
            ):
                with self.subTest(bad_fit=bad_fit):
                    bad = copy.deepcopy(good)
                    bad["references"][0]["reason"]["fit"] = bad_fit
                    self.assertTrue(
                        niche.check(db, bad),
                        msg=f"expected niche.check to reject ungrounded fit={bad_fit!r}",
                    )
            self.assertEqual(niche.check(db, good), [])
        finally:
            db.close()

    def test_status_mismatch_with_reference_count_caught(self):
        # Good 3-ref result (status="ok")
        db3, good_ok = self._build_good_fixture("status3", n=3, k=3)
        try:
            self.assertEqual(good_ok["status"], "ok")
            self.assertEqual(len(good_ok["references"]), 3)
            self.assertEqual(niche.check(db3, good_ok), [])

            # Control: 3 refs with status="partial" is valid
            good_partial = copy.deepcopy(good_ok)
            good_partial["status"] = "partial"
            self.assertEqual(niche.check(db3, good_partial), [])

            # Fault: 3 refs with status="not_enough_evidence"
            bad_nee = copy.deepcopy(good_ok)
            bad_nee["status"] = "not_enough_evidence"
            self.assertTrue(niche.check(db3, bad_nee))

            # Fault: 3 refs with unknown status
            bad_unknown = copy.deepcopy(good_ok)
            bad_unknown["status"] = "great"
            self.assertTrue(niche.check(db3, bad_unknown))

            # Fault: 2 refs (< min_refs 3) with status="ok" or "partial"
            for st_val in ("ok", "partial"):
                with self.subTest(refs=2, status=st_val):
                    bad_two = copy.deepcopy(good_ok)
                    bad_two["status"] = st_val
                    bad_two["references"] = bad_two["references"][:2]
                    self.assertTrue(niche.check(db3, bad_two))
        finally:
            db3.close()

        # Good 0-ref result (status="not_enough_evidence")
        db0, good_zero = self._build_good_fixture("status0", n=2, k=3)
        try:
            self.assertEqual(good_zero["status"], "not_enough_evidence")
            self.assertEqual(good_zero["references"], [])
            self.assertEqual(niche.check(db0, good_zero), [])

            for st_val in ("ok", "partial"):
                with self.subTest(refs=0, status=st_val):
                    bad_zero = copy.deepcopy(good_zero)
                    bad_zero["status"] = st_val
                    self.assertTrue(niche.check(db0, bad_zero))
        finally:
            db0.close()


# =============================================================================
# Previously unchecked behaviours (social.jobs, social.collect, fetched_at, free cache)
# =============================================================================

def _make_social_cfg(
    apps,
    enabled=True,
    instagram_hashtags_per_app=1,
    tiktok_hashtags_per_app=1,
    limit=10,
    max_usd_per_run=5.0,
    max_usd_total=25.0,
    search_ttl_hours=24,
):
    return {
        "apps": apps,
        "social": {
            "enabled": enabled,
            "instagram_hashtags_per_app": instagram_hashtags_per_app,
            "tiktok_hashtags_per_app": tiktok_hashtags_per_app,
            "limit": limit,
            "max_usd_per_run": max_usd_per_run,
            "max_usd_total": max_usd_total,
            "search_ttl_hours": search_ttl_hours,
        },
    }


class _ScriptedSocialProvider(SearchProvider):
    def __init__(self, platforms=("instagram", "tiktok"), costs=None, outcomes=None, omit_fetched_at=False):
        self.name = "scripted"
        self.platforms = tuple(platforms)
        self._costs = dict(costs or {"instagram": 50_000, "tiktok": 100_000})
        self._outcomes = dict(outcomes or {})
        self._omit_fetched_at = omit_fetched_at
        self.calls = []

    def max_cost_micros(self, platform, limit):
        return self._costs[platform]

    def search(self, platform, tag, limit):
        self.calls.append((platform, tag, limit))
        key = (platform, tag)
        if key in self._outcomes:
            out = self._outcomes[key]
            if isinstance(out, BaseException):
                raise out
            if callable(out):
                return out(platform, tag, limit)
            return copy.deepcopy(out), self._costs[platform]
        short = "ig" if platform == "instagram" else "tt"
        url = (
            f"https://instagram.com/reel/{tag}_1"
            if platform == "instagram"
            else f"https://tiktok.com/@author/video/{tag}_1"
        )
        it = {
            "id": f"{short}:{tag}:1",
            "kind": "video",
            "platform": platform,
            "url": url,
            "title": f"title {tag}",
            "text": f"text {tag}",
            "author": "author",
            "published_at": 1_759_000_000,
            "duration": 20.0,
            "extra": {},
            "niches": [],
            "metrics": {"views": 50_000, "likes": 1_000, "comments": 20, "shares": 5, "saves": 10},
        }
        if not self._omit_fetched_at:
            it["fetched_at"] = int(time.time())
        return [it], self._costs[platform]


class UncheckedBehavioursTests(_NoNetworkTestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="unchecked_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def _fresh_paths(self, label):
        type(self)._seq += 1
        d = os.path.join(self._tmp, f"{label}_{self._seq}")
        os.makedirs(d, exist_ok=True)
        return d, os.path.join(d, "ledger.jsonl"), os.path.join(d, "store.sqlite")

    @contextlib.contextmanager
    def _patch_social(self, cfg, provider, ledger_path, db_path):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
            stack.enter_context(mock.patch.object(social, "config", return_value=cfg))
            if hasattr(social, "LEDGER_PATH"):
                stack.enter_context(mock.patch.object(social, "LEDGER_PATH", ledger_path))
            stack.enter_context(mock.patch.object(providers, "get_provider", return_value=provider))
            if hasattr(social, "get_provider"):
                stack.enter_context(mock.patch.object(social, "get_provider", return_value=provider))
            yield

    def test_instagram_count_smaller_than_tiktok_gives_no_extra_instagram_search(self):
        cfg = _make_social_cfg(
            apps={
                "app_a": {"social_hashtags": ["t1", "t2", "t3"]},
                "app_b": {"social_hashtags": ["t4", "t5", "t6"]},
            },
            instagram_hashtags_per_app=1,
            tiktok_hashtags_per_app=3,
            max_usd_per_run=10.0,
        )
        prov = _ScriptedSocialProvider(platforms=("instagram", "tiktok"))
        _, ledger, db_path = self._fresh_paths("ig_lt_tt")
        with self._patch_social(cfg, prov, ledger, db_path):
            todo, wanted = social.jobs(["app_a", "app_b"], prov)

        self.assertEqual(
            todo,
            [
                ("instagram", "t1", ["app_a"]),
                ("tiktok", "t1", ["app_a"]),
                ("instagram", "t4", ["app_b"]),
                ("tiktok", "t4", ["app_b"]),
                ("tiktok", "t2", ["app_a"]),
                ("tiktok", "t5", ["app_b"]),
                ("tiktok", "t3", ["app_a"]),
                ("tiktok", "t6", ["app_b"]),
            ],
        )
        self.assertEqual(wanted, 8)
        ig_jobs = [j for j in todo if j[0] == "instagram"]
        self.assertEqual(len(ig_jobs), 2)

        # Also instagram_hashtags_per_app=0, tiktok_hashtags_per_app=2 -> zero instagram searches
        cfg_zero_ig = _make_social_cfg(
            apps={"app_a": {"social_hashtags": ["t1", "t2"]}},
            instagram_hashtags_per_app=0,
            tiktok_hashtags_per_app=2,
            max_usd_per_run=10.0,
        )
        with self._patch_social(cfg_zero_ig, prov, ledger, db_path):
            todo0, wanted0 = social.jobs(["app_a"], prov)
        self.assertEqual(todo0, [("tiktok", "t1", ["app_a"]), ("tiktok", "t2", ["app_a"])])
        self.assertEqual(wanted0, 2)

    def test_jobs_with_no_provider_uses_5000_ig_and_10000_tt_micros_per_result(self):
        apps = {"app1": {"social_hashtags": ["t1", "t2"]}}
        _, ledger, db_path = self._fresh_paths("jobs_no_prov")

        # limit=10 -> instagram = 50_000 micros ($0.05), tiktok = 100_000 micros ($0.10)
        cases = [
            (10, 0.049, []),
            (10, 0.050, [("instagram", "t1", ["app1"])]),
            (10, 0.149, [("instagram", "t1", ["app1"]), ("instagram", "t2", ["app1"])]),
            (10, 0.150, [("instagram", "t1", ["app1"]), ("tiktok", "t1", ["app1"])]),
            (1, 0.004, []),
            (1, 0.005, [("instagram", "t1", ["app1"])]),
            (1, 0.015, [("instagram", "t1", ["app1"]), ("tiktok", "t1", ["app1"])]),
        ]
        for limit, max_usd, expected_todo in cases:
            with self.subTest(limit=limit, max_usd=max_usd):
                cfg = _make_social_cfg(
                    apps=apps,
                    instagram_hashtags_per_app=2,
                    tiktok_hashtags_per_app=2,
                    limit=limit,
                    max_usd_per_run=max_usd,
                )
                with self._patch_social(cfg, None, ledger, db_path):
                    todo, wanted = social.jobs(["app1"])
                self.assertEqual(todo, expected_todo)
                self.assertEqual(wanted, 4)

    def test_collect_stops_asking_after_spend_limit_even_if_later_search_is_cheaper(self):
        # Order from jobs(): (ig, t1)=60k, (tt, t1)=120k, (ig, t2)=60k, (tt, t2)=120k.
        # Total cap = 150k:
        #   1. (ig, t1) succeeds -> committed = 60k, remaining = 90k
        #   2. (tt, t1) needs 120k > 90k -> raises SpendLimit
        #   3. (ig, t2) needs only 60k <= 90k, so if collect did NOT stop on SpendLimit it would call provider again!
        cfg = _make_social_cfg(
            apps={"a": {"social_hashtags": ["t1", "t2"]}},
            instagram_hashtags_per_app=2,
            tiktok_hashtags_per_app=2,
            max_usd_per_run=1.0,
            max_usd_total=0.15,
        )
        _, ledger, db_path = self._fresh_paths("stop_on_spend_limit")
        prov = _ScriptedSocialProvider(
            platforms=("instagram", "tiktok"),
            costs={"instagram": 60_000, "tiktok": 120_000},
        )
        with self._patch_social(cfg, prov, ledger, db_path):
            items, fails = social.collect(["a"])

        self.assertEqual(prov.calls, [("instagram", "t1", 10)])
        self.assertEqual({it["id"] for it in items}, {"ig:t1:1"})
        self.assertEqual(spend.Ledger(ledger, 150_000).committed(), 60_000)
        self.assertEqual(spend.Ledger(ledger, 150_000).spent(), 60_000)
        self.assertGreaterEqual(len(fails), 1)

    def test_collect_no_provider_and_no_hashtags_told_apart_by_error_text(self):
        _, ledger1, db1 = self._fresh_paths("err_no_prov")
        cfg_tags = _make_social_cfg({"a": {"social_hashtags": ["t1"]}}, enabled=True)
        with self._patch_social(cfg_tags, None, ledger1, db1):
            with self.assertRaises(RuntimeError) as cm_prov:
                social.collect(["a"])
        msg_prov = str(cm_prov.exception)

        _, ledger2, db2 = self._fresh_paths("err_no_tags")
        prov = _ScriptedSocialProvider()
        cfg_notags = _make_social_cfg({"a": {"social_hashtags": [], "youtube_hashtags": []}}, enabled=True)
        with self._patch_social(cfg_notags, prov, ledger2, db2):
            with self.assertRaises(RuntimeError) as cm_tags:
                social.collect(["a"])
        msg_tags = str(cm_tags.exception)

        self.assertNotEqual(msg_prov.strip().lower(), msg_tags.strip().lower())
        low_prov = msg_prov.lower()
        low_tags = msg_tags.lower()
        self.assertTrue(
            any(tok in low_prov for tok in ("provider", "key", "publik", "apify", "token", "search_provider")),
            msg=f"no-provider error should explain missing provider/key, got {msg_prov!r}",
        )
        self.assertNotIn("hashtag", low_prov)
        self.assertTrue(
            any(tok in low_tags for tok in ("hashtag", "tag", "search", "job")),
            msg=f"no-hashtags error should explain missing hashtags/searches, got {msg_tags!r}",
        )
        self.assertNotIn("provider", low_tags)
        self.assertNotIn("key", low_tags)

    def test_provider_item_without_fetched_at_gets_search_time_live_and_cached(self):
        d, ledger_path, _ = self._fresh_paths("missing_fetched_at")
        db = _fresh_db(d, "store.sqlite")
        try:
            t1 = 1_760_000_000
            t2 = t1 + 1_200
            ledger = spend.Ledger(ledger_path, total_cap_micros=500_000)

            # Provider returns two items: one without fetched_at key, one with fetched_at=None
            def make_items_without_ts(platform, tag, limit):
                return [
                    {
                        "id": f"ig:{tag}:missing",
                        "kind": "video",
                        "platform": platform,
                        "url": f"https://instagram.com/reel/{tag}_missing",
                        "title": "missing key",
                        "text": "missing key",
                        "author": "a1",
                        "published_at": t1 - 86_400,
                        "metrics": {"views": 20_000},
                    },
                    {
                        "id": f"ig:{tag}:none",
                        "kind": "video",
                        "platform": platform,
                        "url": f"https://instagram.com/reel/{tag}_none",
                        "title": "none value",
                        "text": "none value",
                        "author": "a2",
                        "published_at": t1 - 86_400,
                        "fetched_at": None,
                        "metrics": {"views": 25_000},
                    },
                ], 50_000

            prov = _ScriptedSocialProvider(
                platforms=("instagram", "tiktok"),
                outcomes={("instagram", "notime"): make_items_without_ts},
            )

            # 1. Live search at t1 stamps fetched_at = t1
            with mock.patch("time.time", return_value=float(t1)):
                live_items, cached1, charge1 = social.search_one(
                    db, prov, ledger, "instagram", "notime", 5, ["dads"], 3600,
                )
            self.assertFalse(cached1)
            self.assertEqual(charge1, 50_000)
            self.assertEqual(len(live_items), 2)
            for it in live_items:
                self.assertEqual(it.get("fetched_at"), t1)

            # 2. Cached search at t2 keeps fetched_at = t1
            with mock.patch("time.time", return_value=float(t2)):
                cached_items, cached2, charge2 = social.search_one(
                    db, prov, ledger, "instagram", "notime", 5, ["dads"], 3600,
                )
            self.assertTrue(cached2)
            self.assertEqual(charge2, 0)
            self.assertEqual(len(prov.calls), 1)
            for it in cached_items:
                self.assertEqual(it.get("fetched_at"), t1)

            # 3. Direct raw cache entry lacking fetched_at also gets cache time t1 on hit at t2
            raw_cached = [{
                "id": "tt:rawcache:1",
                "kind": "video",
                "platform": "tiktok",
                "url": "https://tiktok.com/@a/video/raw1",
                "title": "raw cached",
                "text": "raw cached",
                "author": "a",
                "published_at": t1 - 86_400,
                "metrics": {"views": 30_000},
            }]
            search_cache.put(db, "tiktok", "rawtag", 5, raw_cached, t1)
            with mock.patch("time.time", return_value=float(t2)):
                hit_items, cached3, charge3 = social.search_one(
                    db, prov, ledger, "tiktok", "rawtag", 5, ["dads"], 3600,
                )
            self.assertTrue(cached3)
            self.assertEqual(charge3, 0)
            self.assertEqual(len(hit_items), 1)
            self.assertEqual(hit_items[0].get("fetched_at"), t1)
        finally:
            db.close()

    def test_cached_free_source_keeps_first_fetch_time_and_never_makes_velocity(self):
        d, ledger_path, db_path = self._fresh_paths("free_cache_no_vel")
        out1 = os.path.join(d, "refs_1.json")
        out2 = os.path.join(d, "refs_2.json")

        t1 = 1_760_000_000
        t2 = t1 + 1_800
        # 9 items with k=3 -> pool=9 >= 3*3 so only one YouTube round runs and is cached as healthy
        yt_items = [
            _yt_item(
                i, f"Busy dad cached free workout {i}",
                views=50_000 + i * 1_000, channel_median=10_000, channel_count=10,
                age_days=5, now_ts=t1, include_fetched_at=False,
            )
            for i in range(9)
        ]
        yt_calls = []

        # Run 1 at t1
        with mock.patch("time.time", return_value=float(t1)):
            rc1, data1 = _run_niche_isolated(
                db_path=db_path, out_path=out1, ledger_path=ledger_path,
                yt_items=yt_items, yt_calls=yt_calls, k=3, free_only=True,
            )
        self.assertEqual(rc1, 0)
        self.assertEqual(data1["status"], "ok")
        self.assertEqual(len(data1["references"]), 3)
        self.assertEqual(yt_calls, [False])
        for ref in data1["references"]:
            self.assertEqual(ref["fetched_at"], t1)

        # Run 2 at t2 (within cache TTL): hits cache, keeps t1, never makes a velocity
        with mock.patch("time.time", return_value=float(t2)):
            rc2, data2 = _run_niche_isolated(
                db_path=db_path, out_path=out2, ledger_path=ledger_path,
                yt_items=yt_items, yt_calls=yt_calls, k=3, free_only=True,
            )
        self.assertEqual(rc2, 0)
        self.assertEqual(data2["status"], "ok")
        self.assertEqual(len(data2["references"]), 3)
        self.assertEqual(yt_calls, [False], msg="second run should use cached free source")
        self.assertGreaterEqual(data2["generated_at"], t2)

        db = _fresh_db(d, "store.sqlite")
        try:
            self.assertEqual(niche.check(db, data2), [])
            run2_id = db.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()["id"]
            self.assertGreaterEqual(run2_id, 2)

            for ref in data2["references"]:
                iid = ref["id"]
                self.assertEqual(
                    ref["fetched_at"], t1,
                    msg=f"cached reference {iid} must keep first fetched_at={t1}, got {ref['fetched_at']}",
                )
                self.assertIsNone(ref["numbers"].get("velocity"))

                # Every stored snapshot of this item must have fetched_at == t1 (never t2)
                snaps = db.execute(
                    "SELECT fetched_at FROM snapshots WHERE item_id=?", (iid,),
                ).fetchall()
                self.assertTrue(snaps)
                for s in snaps:
                    self.assertEqual(s["fetched_at"], t1)

                # Score parts for run 2 must have no velocity
                score_row = db.execute(
                    "SELECT parts FROM scores WHERE run_id=? AND item_id=?", (run2_id, iid),
                ).fetchone()
                self.assertIsNotNone(score_row)
                parts = json.loads(score_row["parts"])
                self.assertIsNone(parts.get("velocity"), msg=f"unexpected velocity in parts for {iid}: {parts!r}")
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
