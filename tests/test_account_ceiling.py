"""S8 and S9: a paid Apify call never authorizes more than was reserved, and never passes the live account ceiling.

`answer_limits` is the fake urlopen that the other test modules use for every paid Apify call.
"""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import email.message
import importlib.util
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from decimal import Decimal
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import example, given, settings, strategies as st  # noqa: E402
from researcher import db as D, spend, util  # noqa: E402
from researcher.collectors import social  # noqa: E402
from researcher.providers import apify  # noqa: E402

ACCOUNT_URL = "https://api.apify.com/v2/users/me/limits"


class BrokenRule(BaseException):
    """Not an Exception, so that no `except Exception` in the product can hide it from the test."""


class Reply:
    def __init__(self, payload, status=200):
        self.raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.status = self.code = status
        self.headers = email.message.Message()

    def getcode(self):
        return self.status

    def read(self, amt=None):
        return self.raw if amt is None else self.raw[:amt]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def usage_reply(usd):
    """`usd`: a number, or a Decimal that is written into the JSON digit by digit."""
    text = f"{usd:f}" if isinstance(usd, Decimal) else json.dumps(usd)
    return Reply(b'{"data": {"current": {"monthlyUsageUsd": ' + text.encode() + b"}}}")


def answer_limits(paid, usage=0.0):
    """A urlopen that answers the account read with `usage` USD and gives every other request to `paid`.

    `usage` is a number, or a function that gives the reply itself (or raises). `paid` is a function like urlopen, an
    exception to raise, or a reply. Each paid Apify request must come after an
    account read of its own (S9), and that read must be a plain GET with the token in its header only.
    """
    lock, unused = threading.Lock(), [0]

    def urlopen(req, *args, **kwargs):
        url = req if isinstance(req, str) else req.full_url
        if url.split("?")[0].rstrip("/") == ACCOUNT_URL:
            token = (req.get_header("Authorization") or "").removeprefix("Bearer ")
            if req.get_method() != "GET" or req.data or not token or token in url:
                raise BrokenRule(f"the account read must be a GET with a Bearer header: {req.get_method()} {url}")
            with lock:
                unused[0] += 1
            return usage(req) if callable(usage) else usage_reply(usage)
        if url.startswith("https://api.apify.com/"):
            with lock:
                if not unused[0]:
                    raise BrokenRule(f"paid request without its own account read before it: {url}")
                unused[0] -= 1
        if callable(paid):
            return paid(req, *args, **kwargs)
        if isinstance(paid, BaseException):
            raise paid
        return paid

    return urlopen


RUNS = settings(derandomize=True, deadline=None, max_examples=150)
PARALLEL = settings(derandomize=True, deadline=None, max_examples=15)
TOKEN = "apify_ceiling_secret_tok_4455"
IG, TT = 2_600, 5_000  # micro-USD an item
FLOOR = 500_000  # F of S8
MICRO = Decimal(1_000_000)
BELOW = "max-total-charge-usd-below-minimum: Minimum allowed value is 0.50"
BIG = 10**9


def fresh_apify():
    """The module without the calls of other tests. Calls with an unknown outcome keep their room in the process."""
    spec = importlib.util.spec_from_file_location("researcher.providers.apify", apify.__file__)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rows_for(url, k):
    if "tiktok" in url:
        return [{"id": f"{i}", "webVideoUrl": f"https://www.tiktok.com/@u{i}/video/{i}", "text": "tip",
                 "createTimeISO": "2026-12-20T10:00:00.000Z", "authorMeta": {"name": f"u{i}"}, "playCount": 9} for i in range(k)]
    return [{"shortCode": f"C{i}", "url": f"https://www.instagram.com/reel/C{i}/", "caption": "tip", "ownerUsername": f"u{i}",
             "timestamp": "2026-12-20T10:00:00.000Z", "videoPlayCount": 9} for i in range(k)]


def authorized(req):
    """The charge limit in a paid request, in micro-USD."""
    got = urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query).get("maxTotalChargeUsd", [])
    if len(got) != 1:
        raise BrokenRule(f"one charge limit expected: {req.full_url}")
    return Decimal(got[0]) * MICRO


# Every way to buy from Apify: (name, price of one item, call(module, database, ledger, items))
WAYS = (
    ("search instagram", IG, lambda m, db, led, n: social.search_one(db, m.ApifyProvider(TOKEN), led, "instagram", "fit", n, ["n"], 0)),
    ("search tiktok", TT, lambda m, db, led, n: social.search_one(db, m.ApifyProvider(TOKEN), led, "tiktok", "fit", n, ["n"], 0)),
    ("instagram_hashtag", IG, lambda m, db, led, n: m.instagram_hashtag("fit", n, ledger=led, token=TOKEN)),
    ("tiktok_hashtag", TT, lambda m, db, led, n: m.tiktok_hashtag("fit", n, ledger=led, token=TOKEN)),
    ("instagram_creator_reels", IG, lambda m, db, led, n: m.instagram_creator_reels("ana", n, ledger=led, token=TOKEN)),
    ("tiktok_creator_videos", TT, lambda m, db, led, n: m.tiktok_creator_videos("ana", n, ledger=led, token=TOKEN)),
    ("tiktok_recent_search", TT, lambda m, db, led, n: m.tiktok_recent_search(["fit"], n, ledger=led, token=TOKEN)),
    ("instagram_recent_reels", IG, lambda m, db, led, n: m.instagram_recent_reels(["ana"], n, ledger=led, token=TOKEN)),
    ("feed instagram", IG, lambda m, db, led, n: m.fetch_creator_feed("instagram", "ana", n, ledger=led, token=TOKEN)),
    ("feed tiktok", TT, lambda m, db, led, n: m.fetch_creator_feed("tiktok", "ana", n, ledger=led, token=TOKEN)),
)
WAY = st.integers(0, len(WAYS) - 1)
ITEMS = st.one_of(st.integers(1, 40), st.sampled_from([99, 100, 101, 192, 193, 250]))  # both sides of F for both prices


class RecordingLedger(spend.Ledger):
    """The real ledger. It also writes down what was accepted, in one list with the requests."""

    def __init__(self, *args):
        super().__init__(*args)
        self.events = []

    def reserve(self, max_micros, note=""):
        rid = super().reserve(max_micros, note)
        self.events.append(("reserve", rid, max_micros))
        return rid

    def settle(self, rid, charge_micros):
        super().settle(rid, charge_micros)
        self.events.append(("settle", rid, charge_micros))


class _Paid(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ceiling_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for p in (mock.patch.object(socket.socket, "connect", side_effect=AssertionError("no network in tests")),
                  mock.patch("time.sleep", return_value=None)):
            p.start()
            self.addCleanup(p.stop)
        with mock.patch.object(D, "DB_PATH", os.path.join(self.tmp, "store.sqlite")):
            self.db = D.connect()
        self.addCleanup(self.db.close)
        self.count = 0

    def http_error(self, req, code, message):
        raw = json.dumps({"error": {"type": message.split(":")[0], "message": message}}).encode()
        err = urllib.error.HTTPError(req.full_url, code, message, email.message.Message(), io.BytesIO(raw))
        self.addCleanup(err.close)
        return err

    def ledger(self, total=BIG, run=None):
        self.count += 1
        return RecordingLedger(os.path.join(self.tmp, f"{self.count}.jsonl"), total, run)

    def buy(self, mod, way, led, n, paid, usage, ceiling=4.85):
        """The error of one call, or None. `ceiling` is social.max_usd_account; "absent" takes the key away."""
        social_cfg = dict(util.config()["social"], max_usd_account=ceiling)
        if ceiling == "absent":
            del social_cfg["max_usd_account"]
        with mock.patch.object(mod, "config", side_effect=lambda: {"social": social_cfg}), \
                mock.patch("urllib.request.urlopen", side_effect=answer_limits(paid, usage)):
            try:
                WAYS[way][2](mod, self.db, led, n)
            except Exception as ex:
                self.assertNotIn(TOKEN, str(ex))
                return ex
        return None


class NeverMoreThanReserved(_Paid):
    @RUNS
    @given(way=WAY, n=ITEMS, before=st.sampled_from([0, 1, 70_000]), run_cap=st.booleans(),
           cap_room=st.sampled_from([-FLOOR, -1, 0, 1, BIG]), account_room=st.sampled_from([-1, 0, 1, 4_000_000]),
           minimum=st.sampled_from([0, FLOOR, FLOOR, FLOOR, FLOOR + 1]), outcome=st.sampled_from(["rows", 500, 401]))
    @example(way=0, n=15, before=0, run_cap=False, cap_room=0, account_room=0, minimum=FLOOR, outcome="rows")
    @example(way=0, n=15, before=0, run_cap=False, cap_room=-1, account_room=1, minimum=FLOOR, outcome="rows")
    @example(way=6, n=8, before=1, run_cap=True, cap_room=-1, account_room=1, minimum=FLOOR, outcome="rows")
    @example(way=6, n=8, before=1, run_cap=True, cap_room=0, account_room=-1, minimum=FLOOR, outcome="rows")
    @example(way=1, n=100, before=0, run_cap=False, cap_room=0, account_room=0, minimum=FLOOR + 1, outcome="rows")
    def test_S8_never_more_than_reserved(self, way, n, before, run_cap, cap_room, account_room, minimum, outcome):
        """The actor refuses every limit under `minimum`. The caps leave max(m, F) + room, seen from what is spent before."""
        m = n * WAYS[way][1]
        need = max(m, FLOOR)
        cap = max(before, before + need + cap_room)
        used = max(0, 4_850_000 - need - account_room if account_room < 4_000_000 else 0)
        led = self.ledger(BIG, cap) if run_cap else self.ledger(cap)
        if before:
            led.reserve(before)
        del led.events[:]

        def paid(req, *a, **kw):
            limit = authorized(req)
            led.events.append(("post", None, limit))
            if limit < minimum:
                raise self.http_error(req, 400, BELOW)
            if outcome != "rows":
                raise self.http_error(req, outcome, "no")
            return Reply(rows_for(req.full_url, min(n, 3)))

        ex = self.buy(fresh_apify(), way, led, n, paid, Decimal(used) / MICRO)

        # What the spec says about this case, step by step
        posts, want, open_micros = [], None, 0
        for amount in ([m] if m >= FLOOR else [m, FLOOR]):
            if before + amount > cap:
                want = spend.SpendLimit
            elif used + amount > 4_850_000:
                want = "AccountLimit"
            else:
                posts.append(amount)
                if amount < minimum:
                    want = spend.NotCharged
                    if amount < FLOOR:
                        continue
                    break
                want = {"rows": None, 401: spend.NotCharged, 500: RuntimeError}[outcome]
                open_micros = amount if outcome == 500 else 0
            break
        self.assertEqual([e[2] for e in led.events if e[0] == "post"], posts)
        if want is None:
            self.assertIsNone(ex)
        elif isinstance(want, str):
            self.assertEqual(type(ex).__name__, want)
            self.assertIsInstance(ex, spend.NotCharged)
        else:
            self.assertIsInstance(ex, want)
            self.assertEqual(isinstance(ex, spend.NotCharged), want is spend.NotCharged)

        # Each request has a reservation of its own, open at that time and equal to the limit it authorizes
        waiting, used_ids = {}, set()
        for kind, rid, micros in led.events:
            if kind == "reserve":
                self.assertEqual(waiting, {}, "a new reservation while the first is not settled")
                waiting[rid] = micros
            elif kind == "settle":
                self.assertLessEqual(micros, waiting.pop(rid))
                last = micros
            else:
                (rid, reserved), = waiting.items()
                self.assertEqual(micros, reserved)
                self.assertNotIn(rid, used_ids)
                used_ids.add(rid)
        if len(posts) == 2 or want in (spend.SpendLimit, "AccountLimit"):
            first = [e[2] for e in led.events if e[0] == "settle"][:1]
            self.assertEqual(first, [0] if posts or want == "AccountLimit" else [])
        self.assertEqual(sum(waiting.values()), open_micros)
        if want is None:
            self.assertEqual(led.committed(), before + last)
            self.assertGreater(last, 0)
        else:
            self.assertEqual(led.committed(), before + open_micros)

    def test_S8_below_minimum_at_the_floor_ends_there(self):
        """m is not under F, so no second request. 100 TikToks cost exactly F. A reel costs 2,600 micros, which never gives
        500,000: 193 reels (501,800) are the first at or over it, and 192 (499,200) the last under it."""
        for way, (name, unit, _) in enumerate(WAYS):
            for n in (-(-FLOOR // unit), (FLOOR - 1) // unit):
                with self.subTest(name, n=n):
                    mod, led, posts = fresh_apify(), self.ledger(), []

                    def paid(req, *a, **kw):
                        posts.append(authorized(req))
                        raise self.http_error(req, 400, BELOW)

                    ex = self.buy(mod, way, led, n, paid, 0.0)
                    self.assertIs(type(ex), spend.NotCharged)
                    want = [n * unit] if n * unit >= FLOOR else [n * unit, FLOOR]
                    self.assertEqual(posts, want)
                    self.assertEqual([e[0::2] for e in led.events], [x for m in want for x in (("reserve", m), ("settle", 0))])
                    self.assertEqual((led.committed(), led.spent()), (0, 0))

    def test_a_provider_without_a_ledger_does_not_try_again_by_itself(self):
        mod, sent = fresh_apify(), []

        def paid(req, *a, **kw):
            sent.append(authorized(req))
            raise self.http_error(req, 400, BELOW)
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(paid)):
            with self.assertRaises(mod.BelowMinimum) as cm:
                mod.ApifyProvider(TOKEN).search("instagram", "fit", 15)
        self.assertEqual(sent, [39_000])
        self.assertEqual(cm.exception.floor_micros, FLOOR)
        self.assertIsInstance(cm.exception, spend.NotCharged)


# Paid answers that arrive and still do not tell what was charged: (status, body)
UNREADABLE = ((202, b"[]"), (202, b""), (204, b""), (200, b""), (200, b"{bad"), (200, b"null"), (200, b'{"error": "x"}'), (200, b'"text"'),
              (201, b"7"))
STEP = st.tuples(WAY, st.integers(1, 60), st.sampled_from(["rows", "empty", 401, 500, 503, "timeout", "reset", *UNREADABLE]),
                 st.one_of(st.sampled_from([-2, -1, 0, 1, 2]), st.integers(-9_000_000, 9_000_000)))
UNKNOWN = (500, 503, "timeout", "reset", *UNREADABLE)


class LiveAccount(_Paid):
    def test_the_ceiling_is_4_85_when_nobody_changes_it(self):
        self.assertEqual(util.SOCIAL_DEFAULTS["max_usd_account"], 4.85)
        self.assertEqual(apify.LIMITS_URL, ACCOUNT_URL)
        self.assertTrue(issubclass(apify.AccountLimit, spend.NotCharged))

    @RUNS
    @given(steps=st.lists(STEP, min_size=1, max_size=6), ceiling=st.sampled_from([4.85, 1.1, 0.3, 29.0]))
    @example(steps=[(0, 5, "rows", 0), (0, 5, "rows", 1)], ceiling=4.85)
    @example(steps=[(1, 5, 500, 0), (1, 5, "rows", 0), (1, 5, "rows", 1)], ceiling=4.85)
    @example(steps=[(0, 24, "rows", 0)], ceiling=1.1)  # 1.0376 USD used: as a float, times 10^6, it is a bit over 1037600
    @example(steps=[(4, 7, "timeout", -2), (6, 3, 401, 0), (6, 3, "rows", 2)], ceiling=1.1)
    def test_S9_live_account(self, steps, ceiling):
        """Before each call the account shows A - W - m plus some half micros, so the edge is hit from both sides.
        Other projects spend on the same account, so the number is free to go up and down between two calls."""
        mod, led, waiting = fresh_apify(), self.ledger(), 0
        for way, n, outcome, halves in steps:
            m = n * WAYS[way][1]
            used = max(Decimal(0), Decimal(str(ceiling)) * MICRO - waiting - m + Decimal(halves) / 2)
            allowed = used + waiting + m <= Decimal(str(ceiling)) * MICRO
            before, posts = led.committed(), []

            def paid(req, *a, **kw):
                posts.append(authorized(req))
                if outcome in ("timeout", "reset"):
                    raise TimeoutError("timed out") if outcome == "timeout" else urllib.error.URLError(ConnectionResetError())
                if outcome in UNREADABLE:
                    return Reply(outcome[1], outcome[0])
                if outcome not in ("rows", "empty"):
                    raise self.http_error(req, outcome, "no")
                return Reply(rows_for(req.full_url, n if outcome == "rows" else 0))

            ex = self.buy(mod, way, led, n, paid, used / MICRO, ceiling)
            self.assertEqual(posts, [m] if allowed else [], f"used {used}, waiting {waiting}, this call {m}, ceiling {ceiling}")
            if not allowed:
                self.assertIsInstance(ex, mod.AccountLimit)
                self.assertEqual(led.committed(), before)
                self.assertEqual(led.events[-1][0::2], ("settle", 0))
            elif outcome in UNKNOWN:
                self.assertIsInstance(ex, RuntimeError)
                self.assertNotIsInstance(ex, spend.NotCharged)
                self.assertEqual(led.committed(), before + m)
                waiting += m
            elif outcome == 401:
                self.assertIsInstance(ex, spend.NotCharged)
                self.assertNotIsInstance(ex, mod.AccountLimit)
                self.assertEqual(led.committed(), before)
            else:
                self.assertIsNone(ex)

    def test_S9_an_answer_that_cannot_be_read_keeps_its_room(self):
        """There is room for one call of 10 items and for one micro less than two of them."""
        for way in range(len(WAYS)):
            m = 10 * WAYS[way][1]
            for status, body in UNREADABLE:
                with self.subTest(WAYS[way][0], status=status, body=body):
                    mod, led, posts = fresh_apify(), self.ledger(), []

                    def paid(req, *a, **kw):
                        posts.append(authorized(req))
                        return Reply(body, status)

                    used = Decimal(4_850_000 - 2 * m + 1) / MICRO
                    first = self.buy(mod, way, led, 10, paid, used)
                    self.assertIsInstance(first, RuntimeError)
                    self.assertNotIsInstance(first, spend.NotCharged)
                    second = self.buy(mod, way, led, 10, paid, used)
                    self.assertIsInstance(second, mod.AccountLimit)
                    self.assertEqual(posts, [m])
                    self.assertEqual((led.committed(), led.spent()), (m, 0))

    def refused_unsent(self, usage, ceiling=4.85):
        for way in range(len(WAYS)):
            mod, led, posts = fresh_apify(), self.ledger(), []
            ex = self.buy(mod, way, led, 2, lambda req, *a, **kw: (posts.append(req), Reply(rows_for(req.full_url, 1)))[1],
                          usage, ceiling)
            self.assertEqual(posts, [], WAYS[way][0])
            self.assertIsInstance(ex, mod.AccountLimit, WAYS[way][0])
            self.assertEqual([e[0::2] for e in led.events], [("reserve", 2 * WAYS[way][1]), ("settle", 0)])
            self.assertEqual((led.committed(), led.spent()), (0, 0))

    def test_S9_usage_that_cannot_be_read(self):
        def fail(error):
            def usage(req):
                raise error(req)
            return usage
        for name, error in (
            ("timeout", lambda req: TimeoutError("timed out")),
            ("no route", lambda req: urllib.error.URLError(OSError("no route"))),
            *((f"HTTP {c}", lambda req, c=c: self.http_error(req, c, f"no, {TOKEN}")) for c in (400, 401, 403, 404, 429, 500, 503)),
        ):
            with self.subTest(name):
                self.refused_unsent(fail(error))
        good = '{"data": {"current": {"monthlyUsageUsd": %s}}}'
        for raw in (
            "", "{not json", "null", "[]", "1.0", '"0"', "{}", '{"data": null}', '{"data": []}', '{"data": {}}',
            '{"data": {"current": null}}', '{"data": {"current": 0}}', '{"data": {"current": {}}}',
            '{"data": {"current": {"monthlyUsageUSD": 0}}}', '{"data": {"limits": {"monthlyUsageUsd": 0}}}',
            '{"data": {"monthlyUsageUsd": 0}}', '{"monthlyUsageUsd": 0}',
            *(good % x for x in ("null", "true", "false", '"0"', '"1.23"', '""', "[]", "[0]", "{}", "NaN", "Infinity", "-Infinity",
                                 "1e999", "-1e999", "-1", "-0.01", "-0.0000001")),
        ):
            with self.subTest(raw):
                self.refused_unsent(lambda req: Reply(raw.encode()))

    def test_S9_ceiling_that_is_not_a_number(self):
        for ceiling in ("absent", None, float("nan"), float("inf"), "4.85", "", True, [4.85]):
            with self.subTest(repr(ceiling)):
                self.refused_unsent(0.0, ceiling)

    @PARALLEL
    @given(sizes=st.lists(st.integers(1, 120), min_size=2, max_size=8), share=st.floats(0.05, 1.1))
    @example(sizes=[100] * 6, share=0.5)
    def test_S9_calls_at_the_same_time(self, sizes, share):
        """Every call that is sent stays open until all others are sent or refused, so all of them need room together."""
        total = sum(sizes) * TT
        room = int(total * share)
        mod, led, cond = fresh_apify(), self.ledger(), threading.Condition()
        sent, refused, late = [], [], []

        def paid(req, *a, **kw):
            with cond:
                sent.append(int(authorized(req)))
                cond.notify_all()
                if not cond.wait_for(lambda: len(sent) + len(refused) == len(sizes), 10):
                    late.append(req)
            return Reply([])

        def one(n):
            try:
                mod.tiktok_recent_search(["fit"], n, ledger=led, token=TOKEN)
            except mod.AccountLimit:
                with cond:
                    refused.append(n * TT)
                    cond.notify_all()

        used = Decimal(1_000_000) / MICRO
        cfg = {"social": {"max_usd_account": float(used + room / MICRO)}}
        with mock.patch.object(mod, "config", side_effect=lambda: cfg), \
                mock.patch("urllib.request.urlopen", side_effect=answer_limits(paid, used)):
            threads = [threading.Thread(target=one, args=(n,), daemon=True) for n in sizes]
            for t in threads:
                t.start()
            for t in threads:
                t.join(20)
        self.assertEqual(late, [], "calls waited for each other")
        self.assertEqual(sorted(sent + refused), sorted(n * TT for n in sizes))
        self.assertLessEqual(sum(sent), room)
        for m in refused:
            self.assertGreater(sum(sent) + m, room, "refused although it had room")
        self.assertEqual(led.committed(), 0)

    def test_S9_a_call_that_ends_during_the_read_of_another_is_not_lost(self):
        """Call B reads the account, then call A ends and is billed, then B gets its old number. A is in neither the
        number nor the running calls, unless the provider looks at both together. Only one of the two has room."""
        mod, led = fresh_apify(), self.ledger()
        n, bill = 100, 100 * TT
        account, a_sent, b_reads = {"used": 4_000_000}, threading.Event(), threading.Event()
        errors = {}

        def usage(req):
            seen = account["used"]
            if threading.current_thread() is b:
                b_reads.set()
                a.join(1.0)
            return usage_reply(Decimal(seen) / MICRO)

        def paid(req, *args, **kw):
            if threading.current_thread() is a:
                a_sent.set()
                b_reads.wait(10)
            account["used"] += bill
            return Reply(rows_for(req.full_url, n))

        def one(name):
            try:
                mod.tiktok_recent_search(["fit"], n, ledger=led, token=TOKEN)
            except Exception as ex:
                errors[name] = ex

        a, b = (threading.Thread(target=one, args=(x,), daemon=True) for x in "ab")
        cfg = {"social": {"max_usd_account": 4.85}}
        with mock.patch.object(mod, "config", side_effect=lambda: cfg), \
                mock.patch("urllib.request.urlopen", side_effect=answer_limits(paid, usage)):
            a.start()
            self.assertTrue(a_sent.wait(10))
            b.start()
            a.join(20)
            b.join(20)
        self.assertLessEqual(account["used"], 4_850_000)
        self.assertNotIn("a", errors)
        self.assertIsInstance(errors.get("b"), mod.AccountLimit)


if __name__ == "__main__":
    unittest.main()
