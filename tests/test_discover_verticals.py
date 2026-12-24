"""Topic verticals, broad discovery and the two paid recent searches. No network: the collectors or HTTP are replaced."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import datetime
import email.message
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import given, settings, strategies as st  # noqa: E402
from researcher import db as D, discover, spend, verticals  # noqa: E402
from researcher.collectors import social, video  # noqa: E402
from researcher.providers import apify  # noqa: E402
try:
    from tests.test_account_ceiling import answer_limits
except ImportError:
    from test_account_ceiling import answer_limits

PURE = settings(derandomize=True, deadline=None, max_examples=80)
RUNS = settings(derandomize=True, deadline=None, max_examples=25)
NOW = 1797940800  # 2026-12-22 12:00:00 UTC
DAY = 86400
TOKEN = "apify_api_SECRETtoken123"
TT, IG = 5_000, 2_600  # micro-USD an item: $0.005 a TikTok, $0.0026 a reel


# Real topic words that are one word long
STRONG = sorted({w for x in verticals.VERTICALS.values() for w in x["words"] if " " not in w} - verticals.WEAK_WORDS)
ONE_WORD = sorted({w for x in verticals.VERTICALS.values() for w in x["words"] if " " not in w})
# (part, longer): a topic word written inside a longer topic word, such as "pain" in "paint"
NESTED = [(a, b) for a in ONE_WORD for b in ONE_WORD if a != b and a in b]
NESTED_WORDS = sorted({w for pair in NESTED for w in pair})
LONGER = {b for _, b in NESTED}  # the words that have another topic word inside them


class ClassifyTests(unittest.TestCase):
    def test_everyday_captions(self):
        for text, want in (
            ("3 budgeting rules that fixed my debt", "money"),
            ("Easy chicken pasta recipe for dinner", "food"),
            ("My skincare routine: serum, then SPF", "beauty"),
            ("Full body WORKOUT, no gym", "fitness"),
            ("Puppy training for new dog parents", "family"),
            ("Packing hacks for a long flight to Japan", "travel"),
            ("#homeworkout", "fitness"),
            ("", "general"), (None, "general"), ("   ", "general"),
            ("look at this", "general"),
            ("#fyp #viral #foryou #explorepage #trending", "general"),
        ):
            self.assertEqual(verticals.classify(text), want, text)

    def test_only_whole_words_count(self):
        # abs in abstract, ai in said, cat in catalog, app in happy, tax in taxi
        self.assertEqual(verticals.classify("She said the abstract catalog made the taxi driver happy"), "general")

    def test_distinct_words_win_and_ties_go_to_list_order(self):
        self.assertEqual(verticals.classify("gym gym gym gym recipe dinner"), "food")
        self.assertEqual(verticals.classify("recipe gym"), "fitness")
        self.assertLess(list(verticals.VERTICALS).index("fitness"), list(verticals.VERTICALS).index("food"))

    @PURE
    @given(weak=st.sets(st.sampled_from(sorted(verticals.WEAK_WORDS)), max_size=8),
           strong=st.sets(st.sampled_from(STRONG), max_size=3), rnd=st.randoms(use_true_random=False))
    def test_TP3_weak_words(self, weak, strong, rnd):
        """Words are kept apart by a filler, so every match is one of the drawn words."""
        said = sorted(weak | strong)
        rnd.shuffle(said)
        found = {k: {w for w in said if w in x["words"]} for k, x in verticals.VERTICALS.items()}
        counts = {k: len(ws) for k, ws in found.items() if ws - verticals.WEAK_WORDS}
        want = max(counts, key=counts.get) if counts else "general"  # max keeps the first in list order
        self.assertEqual(verticals.classify(" zzz ".join(said)), want, said)

    def test_weak_words_of_people(self):
        for text, want in (("The best app and website, code included", "general"),  # three weak words of one topic
                           ("My brand got new customers after launch", "general"), ("Paint the plants", "general"),
                           ("#tools #website", "general"), ("#school #math", "general"),
                           ("Sauce on bread for my dog", "family"),  # two weak food words lose to one real word
                           ("Chicken with sauce for my dog", "food"),  # with a real word, the weak ones count again
                           ("Film the edit in CapCut", "creator")):
            self.assertEqual(verticals.classify(text), want, text)

    @PURE
    @given(said=st.lists(st.tuples(st.sampled_from(NESTED_WORDS), st.booleans()), min_size=1, max_size=5, unique_by=lambda x: x[0]),
           longer=st.sampled_from(sorted({b for _, b in NESTED})), around=st.sampled_from(("qq", "zzv", "my", "2027")))
    def test_TP4_whole_tag_words(self, said, longer, around):
        """A tag that is a longer topic word says that word and no shorter word inside it. Other drawn words are plain."""
        words = [w for w, _ in said]
        found = {k: {w for w in words if w in x["words"]} for k, x in verticals.VERTICALS.items()}
        counts = {k: len(ws) for k, ws in found.items() if ws - verticals.WEAK_WORDS}
        want = max(counts, key=counts.get) if counts else "general"
        text = " zzz ".join(f"#{w}" if tag and w in LONGER else w for w, tag in said)
        self.assertEqual(verticals.classify(text), want, text)
        # With other letters in the tag, the longer word may count or not, but the part inside it never does
        for tag in (f"#{around}{longer}", f"#{longer}{around}"):
            self.assertIn(verticals.classify(tag), {"general", verticals.classify(longer)}, tag)

    def test_TP4_real_hashtags(self):
        for text, want in (
            ("#paint", "general"),  # not "pain": paint alone is a weak word
            ("#spraypaint #fyp", "general"),
            ("#plants", "general"),
            ("#homework", "education"),  # not "home"
            ("#backpain", "wellness"), ("#kneepain #fyp", "wellness"),
            ("#paint #pain", "wellness"),  # a tag of its own still counts
            ("#homeworkout", "fitness"), ("#homeworkouts", "fitness"),
        ):
            self.assertEqual(verticals.classify(text), want, text)

    def test_TP4_the_longer_word_itself_still_counts(self):
        for text, want in (("#cookies", "food"), ("#recipes #fyp", "food"), ("#gardening", "home"), ("#exercises", "fitness"),
                           ("#hairstyle", "beauty"), ("#studying", "education"),
                           ("Weekend project #paint #diy", "home"), ("#gym", "fitness"), ("#dog", "family"),
                           ("#backpainfrompainting", "wellness")):  # "pain" is also there outside "paint"
            with self.subTest(text=text):
                self.assertEqual(verticals.classify(text), want)

    def test_own_text_first_then_the_search(self):
        self.assertEqual(verticals.of_item({"title": "Easy pasta recipe", "niches": ["v:fitness"]}), "food")
        self.assertEqual(verticals.of_item({"title": "wait for it", "niches": ["v:travel"]}), "travel")
        self.assertEqual(verticals.of_item({"title": "wait for it", "niches": ["publik", "nope"]}), "general")
        self.assertEqual(verticals.of_item({}), "general")

    @PURE
    @given(text=st.text(max_size=60))
    def test_always_a_known_name(self, text):
        self.assertIn(verticals.classify(text), [*verticals.VERTICALS, "general"])

    def test_profiles(self):
        self.assertEqual(len(verticals.profiles()), 12)
        got = verticals.profiles([" Money ", "food"])
        self.assertEqual(len(got), 2)
        self.assertEqual({p["label"] for p in got.values()}, {"Money", "Food"})
        for p in verticals.profiles().values():
            self.assertTrue(p["youtube_queries"] and p["youtube_hashtags"])
        with self.assertRaises(ValueError) as cm:
            verticals.profiles(["money", "astrology"])
        self.assertIn("astrology", str(cm.exception))


class PaidQueryOrder(unittest.TestCase):
    @PURE
    @given(keys=st.lists(st.sampled_from(list(verticals.VERTICALS)), min_size=1, unique=True), n=st.integers(0, 60))
    def test_every_vertical_before_a_second_for_any(self, keys, n):
        got = discover.paid_queries(keys, n)
        owner = {q: k for k in keys for q in verticals.VERTICALS[k]["queries"]}
        self.assertEqual(len(got), min(n, len(owner)))
        self.assertEqual(len(set(got)), len(got))
        used = dict.fromkeys(keys, 0)
        for q in got:
            used[owner[q]] += 1
            # Nobody is more than one phrase ahead while a vertical still has phrases left
            waiting = [used[k] for k in keys if used[k] < len(verticals.VERTICALS[k]["queries"])]
            self.assertLessEqual(max(used.values()) - min(waiting, default=max(used.values())), 1)

    def test_first_round_in_order(self):
        self.assertEqual(discover.paid_queries(["money", "food"], 3),
                         [verticals.VERTICALS["money"]["queries"][0], verticals.VERTICALS["food"]["queries"][0],
                          verticals.VERTICALS["money"]["queries"][1]])


def item(iid, age, platform="youtube", views=90_000):
    return {"id": iid, "kind": "video", "platform": platform, "url": f"https://example.com/{iid}", "title": "Budgeting tips",
            "text": "", "author": f"by_{iid}", "published_at": None if age is None else NOW - round(age * DAY),
            "duration": 30.0, "fetched_at": NOW, "metrics": {"views": views, "likes": 10}, "extra": {}, "niches": ["v:money"]}


class _Store(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.ledger_path = os.path.join(self.tmp, "ledger.jsonl")
        for p in (mock.patch.object(socket.socket, "connect", side_effect=AssertionError("no network in tests")),
                  mock.patch.object(D, "DB_PATH", os.path.join(self.tmp, "store.sqlite")),
                  mock.patch.object(social, "LEDGER_PATH", self.ledger_path),
                  mock.patch.dict(os.environ, {"APIFY_TOKEN": TOKEN})):
            p.start()
            self.addCleanup(p.stop)
        self.db = D.connect()
        self.addCleanup(self.db.close)

    def ids(self):
        return {r["id"] for r in self.db.execute("SELECT id FROM items")}

    def ledger_text(self):
        if not os.path.exists(self.ledger_path):
            return ""
        with open(self.ledger_path, encoding="utf8") as f:
            return f.read()


class DiscoverRun(_Store):
    def go(self, yt=(), tt=(), ig=(), yt_fails=(), **kw):
        """Run with the three sources replaced. A source given as an exception raises it."""
        def answer(x, wrap):
            return {"side_effect": x} if isinstance(x, Exception) else {"return_value": wrap(list(x))}
        with mock.patch.object(video, "youtube", **answer(yt, lambda x: (x, list(yt_fails)))) as self.yt, \
                mock.patch.object(apify, "tiktok_recent_search", **answer(tt, lambda x: (x, len(x) * TT))) as self.tt, \
                mock.patch.object(apify, "instagram_recent_reels", **answer(ig, lambda x: (x, len(x) * IG))) as self.ig:
            return discover.run(self.db, now_ts=NOW, **kw)

    def test_old_and_undated_videos_are_not_stored(self):
        rep = self.go(yt=[item("yt:new", 2), item("yt:edge", 13.9), item("yt:old", 14.1), item("yt:undated", None)],
                      tt=[item("tt:new", 1, "tiktok"), item("tt:old", 22, "tiktok")],
                      ig=[item("ig:undated", None, "instagram")],
                      max_usd=1.0, tiktok_per_query=2, ig_creators=("nia",))
        self.assertEqual(self.ids(), {"yt:new", "yt:edge", "tt:new"})
        self.assertEqual((rep["stored"], rep["too_old_or_undated"], rep["max_age_days"]), (3, 4, 14))
        self.assertEqual(rep["by_source"], {"youtube": 2, "tiktok": 1, "instagram": 0})
        # 2 TikToks at $0.005 and 1 reel at $0.0026
        self.assertAlmostEqual(rep["spent_usd"], 0.0126, places=6)

    def test_asking_for_60_days_gives_21(self):
        rep = self.go(yt=[item("yt:20", 20), item("yt:22", 22)], max_age_days=60)
        self.assertEqual((self.ids(), rep["max_age_days"]), ({"yt:20"}, 21))
        self.assertEqual(self.yt.call_args.kwargs["max_age_days"], 21)

    def test_no_paid_call_without_a_budget(self):
        rep = self.go(yt=[item("yt:new", 2)], max_usd=0, tiktok_per_query=8, ig_creators=("nia", "omar"))
        self.tt.assert_not_called()
        self.ig.assert_not_called()
        self.assertEqual((rep["spent_usd"], self.ledger_text(), rep["stored"]), (0, "", 1))

    def test_nothing_is_spent_unless_asked(self):
        self.go(yt=[item("yt:new", 2)])
        self.tt.assert_not_called()
        self.ig.assert_not_called()
        self.go(max_usd=1.0)  # a budget alone names nothing to buy
        self.tt.assert_not_called()
        self.ig.assert_not_called()

    def test_one_item_each_is_a_valid_order(self):
        self.go(keys=["money"], max_usd=1.0, tiktok_per_query=1, ig_creators=("nia",), ig_per_creator=1)
        self.tt.assert_called_once()
        self.ig.assert_called_once()

    def test_the_run_is_recorded_as_pass_only_when_something_was_stored(self):
        for videos, want in (([item("yt:new", 2)], "pass"), ([item("yt:old", 30)], "fail")):
            rep = self.go(yt=videos)
            row = self.db.execute("SELECT status, finished_at FROM runs WHERE id=?", (rep["run_id"],)).fetchone()
            self.assertEqual(row["status"], want)
            self.assertIsNotNone(row["finished_at"])

    def test_provider_errors_are_reported_and_lose_nothing(self):
        paid = {"max_usd": 1.0, "tiktok_per_query": 2, "ig_creators": ("nia",)}
        rep = self.go(yt=[item("yt:new", 2)], tt=RuntimeError("actor is down"), ig=[item("ig:new", 1, "instagram")], **paid)
        self.assertEqual(self.ids(), {"yt:new", "ig:new"})
        self.assertTrue(any("tiktok" in f and "actor is down" in f for f in rep["failures"]), rep["failures"])
        rep = self.go(yt=[item("yt:two", 2)], tt=spend.SpendLimit("total spend limit reached"),
                      ig=spend.NotCharged("HTTP 402"), **paid)
        self.assertIn("yt:two", self.ids())
        self.assertEqual((rep["stored"], rep["spent_usd"], len(rep["failures"])), (1, 0, 2))

    def test_free_source_errors_do_not_stop_the_paid_part(self):
        rep = self.go(yt=RuntimeError("yt-dlp missing"), tt=[item("tt:new", 1, "tiktok")], max_usd=1.0, tiktok_per_query=2)
        self.assertEqual(self.ids(), {"tt:new"})
        self.assertTrue(any("yt-dlp missing" in f for f in rep["failures"]))
        rep = self.go(yt=[item("yt:new", 1)], yt_fails=["channel x: feed failed"])
        self.assertIn("channel x: feed failed", rep["failures"])

    def test_unknown_vertical_reads_nothing(self):
        with self.assertRaises(ValueError):
            self.go(keys=["astrology"])
        self.yt.assert_not_called()

    @RUNS
    @given(usd=st.floats(0.001, 1.9), per_query=st.integers(0, 40), creators=st.integers(0, 60), per_creator=st.integers(0, 30))
    def test_the_paid_limit_is_never_exceeded(self, usd, per_query, creators, per_creator):
        self.go(max_usd=usd, tiktok_per_query=per_query, ig_creators=[f"c{i}" for i in range(creators)],
                ig_per_creator=per_creator, free=False)
        cost = 0
        for fn, unit in ((self.tt, TT), (self.ig, IG)):
            for call in fn.call_args_list:
                cost += len(list(call.args[0])) * call.args[1] * unit
        self.assertLessEqual(cost, round(usd * 1_000_000))

    def test_the_limit_leaves_creators_out_and_says_so(self):
        # $0.10 holds 1 phrase x 8 x $0.005 = $0.04, then $0.06 holds 4 creators x 5 x $0.0026 = $0.052
        rep = self.go(keys=["money"], max_usd=0.10, tiktok_per_query=8, ig_creators=[f"c{i}" for i in range(9)], ig_per_creator=5)
        self.assertEqual(len(self.tt.call_args.args[0]), 1)
        self.assertEqual(self.ig.call_args.args[0], ["c0", "c1", "c2", "c3"])
        self.assertTrue(any(f.startswith("5 ") for f in rep["failures"]), rep["failures"])

    def test_real_ledger_holds_the_limit_when_every_row_is_billed(self):
        """The real provider functions with HTTP replaced by an actor that returns as many rows as it may."""
        def http(req, *a, **kw):
            body = json.loads(req.data)
            n = len(body.get("searchQueries") or body["username"]) * (body.get("resultsPerPage") or body["resultsLimit"])
            return Reply([tt_row(str(i)) if "searchQueries" in body else ig_row(f"C{i}") for i in range(n)])
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(http)):
            rep = discover.run(self.db, now_ts=NOW, free=False, max_usd=0.5, tiktok_per_query=6,
                               ig_creators=[f"c{i}" for i in range(50)])
        spent = spend.Ledger(self.ledger_path, 25_000_000).spent()
        # 12 phrases x 6 x $0.005 = $0.36, then $0.14 holds 10 creators x 5 x $0.0026 = $0.13
        self.assertEqual(spent, 490_000)
        self.assertAlmostEqual(rep["spent_usd"], 0.49, places=6)
        self.assertEqual(rep["by_source"], {"tiktok": 72, "instagram": 50})


class Reply:
    def __init__(self, rows, status=200):
        self.raw, self.status, self.headers = json.dumps(rows).encode(), status, {}

    def getcode(self):
        return self.status

    def read(self, *a):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def iso(age):
    return datetime.datetime.fromtimestamp(NOW - age * DAY, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def tt_row(vid, age=2):
    return {"id": vid, "webVideoUrl": f"https://www.tiktok.com/@u{vid}/video/{vid}", "text": "Budget tips",
            "createTimeISO": iso(age), "authorMeta": {"name": f"u{vid}", "fans": 900}, "videoMeta": {"duration": 21},
            "playCount": 70_000, "diggCount": 900, "commentCount": 9, "shareCount": 3, "collectCount": 4}


def ig_row(code, age=2):
    return {"shortCode": code, "url": f"https://www.instagram.com/reel/{code}/", "caption": "Budget tips", "timestamp": iso(age),
            "ownerUsername": f"u{code}", "videoDuration": 20.0, "videoPlayCount": 80_000, "likesCount": 900, "commentsCount": 9}


class RecentSearches(_Store):
    CASES = (
        ("tiktok", lambda led, **kw: apify.tiktok_recent_search(["budget tips", "save money"], 3, ledger=led, now_ts=NOW, **kw),
         tt_row, TT),
        ("instagram", lambda led, **kw: apify.instagram_recent_reels(["@nia", "omar"], 3, ledger=led, now_ts=NOW, **kw),
         ig_row, IG),
    )

    def setUp(self):
        super().setUp()
        self.ledger = spend.Ledger(self.ledger_path, 1_000_000)

    def call(self, fn, answer, **kw):
        """(result, requests)"""
        seen = []

        def http(req, *a, **k):
            seen.append(req)
            if isinstance(answer, Exception):
                raise answer
            return Reply(answer)
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(http)):
            try:
                return fn(self.ledger, **kw), seen
            except Exception as ex:
                return ex, seen

    def test_only_recent_items_come_back_and_every_row_is_paid(self):
        for name, fn, row, unit in self.CASES:
            with self.subTest(name):
                before = self.ledger.spent()
                (items, micros), seen = self.call(fn, [row("1"), row("2", 13), row("3", 15), row("4", 40)])
                self.assertEqual(len(seen), 1)
                self.assertEqual([round((NOW - i["published_at"]) / DAY) for i in items], [2, 13])
                self.assertEqual({i["platform"] for i in items}, {name})
                self.assertEqual(micros, 4 * unit)
                self.assertEqual(self.ledger.spent() - before, 4 * unit)
                self.assertEqual(self.ledger.committed(), self.ledger.spent())

    def test_the_real_clock_is_used_when_no_time_is_given(self):
        rows = [tt_row("1"), tt_row("2")]
        for r, days in zip(rows, (2, 16)):
            r["createTimeISO"] = datetime.datetime.fromtimestamp(time.time() - days * DAY, datetime.timezone.utc).isoformat()
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(Reply(rows))):
            items, _ = apify.tiktok_recent_search(["budget tips"], 3, ledger=self.ledger)
        self.assertEqual(len(items), 1)

    def test_the_platform_is_asked_for_recent_videos_only(self):
        _, seen = self.call(self.CASES[0][1], [])
        body = json.loads(seen[0].data)
        self.assertEqual(body["searchQueries"], ["budget tips", "save money"])
        self.assertEqual(body["resultsPerPage"], 3)
        # The actor's input page names the filter videoSearchDateFilter. searchDatePosted is its older name (2 = this week).
        self.assertTrue(body.get("videoSearchDateFilter") == "PAST_WEEK" or str(body.get("searchDatePosted")) == "2", body)
        for days, text in ((None, "14 days"), (3, "3 days")):
            _, seen = self.call(self.CASES[1][1], [], **({} if days is None else {"max_age_days": days}))
            body = json.loads(seen[0].data)
            self.assertEqual((body["username"], body["resultsLimit"]), (["nia", "omar"], 3))
            self.assertEqual(body["onlyPostsNewerThan"], text)

    def test_the_platform_itself_is_told_the_limit(self):
        for name, fn, _, unit in self.CASES:
            with self.subTest(name):
                _, seen = self.call(fn, [])
                q = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[0].full_url).query)
                self.assertEqual(q["maxItems"], ["6"])
                self.assertAlmostEqual(float(q["maxTotalChargeUsd"][0]), 6 * unit / 1_000_000, places=6)

    def test_the_given_time_is_used_and_not_the_clock(self):
        then = NOW - 200 * DAY
        with mock.patch("urllib.request.urlopen", side_effect=answer_limits(Reply([tt_row("1", 203), tt_row("2", 2)]))):
            items, _ = apify.tiktok_recent_search(["budget tips"], 3, ledger=self.ledger, now_ts=then)
        self.assertEqual(items[0]["published_at"], NOW - 203 * DAY)
        self.assertEqual(items[0]["fetched_at"], then)

    def test_token_only_in_the_header(self):
        for name, fn, row, _ in self.CASES:
            with self.subTest(name):
                (items, _), seen = self.call(fn, [row("1")])
                req = seen[0]
                self.assertEqual(req.get_header("Authorization"), f"Bearer {TOKEN}")
                self.assertNotIn(TOKEN, req.full_url)
                self.assertNotIn(TOKEN.encode(), req.data)
                self.assertEqual([k for k, x in req.header_items() if TOKEN in x], ["Authorization"])
                self.assertNotIn(TOKEN, json.dumps(items))
        self.assertTrue(self.ledger_text())
        self.assertNotIn(TOKEN, self.ledger_text())

    def test_errors(self):
        def http_error(code):
            err = urllib.error.HTTPError("https://api.apify.com", code, "no", email.message.Message(),
                                         io.BytesIO(f'{{"error": {{"message": "bad token {TOKEN}"}}}}'.encode()))
            self.addCleanup(err.close)
            return err
        for name, fn, _, unit in self.CASES:
            with self.subTest(name):
                before = self.ledger.committed()
                ex, _ = self.call(fn, http_error(401))
                self.assertIsInstance(ex, spend.NotCharged)
                self.assertNotIsInstance(ex, apify.AccountLimit, "the paid request must have been sent")
                self.assertNotIn(TOKEN, str(ex))
                self.assertEqual(self.ledger.committed(), before)
                # After a server error nobody knows the bill, so the whole reservation (2 x 3 items) stays counted
                ex, _ = self.call(fn, http_error(500))
                self.assertIsInstance(ex, RuntimeError)
                self.assertNotIsInstance(ex, spend.NotCharged)
                self.assertNotIn(TOKEN, str(ex))
                self.assertEqual(self.ledger.committed() - before, 6 * unit)
        self.assertNotIn(TOKEN, self.ledger_text())

    def test_no_call_over_the_limit_or_for_nothing(self):
        small = spend.Ledger(os.path.join(self.tmp, "small.jsonl"), 15_599)  # 6 reels cost 15,600
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not call")):
            for _, fn, _, _ in self.CASES:
                with self.assertRaises(spend.SpendLimit):
                    fn(small)
            self.assertEqual(apify.tiktok_recent_search(["", "  "], 3, ledger=self.ledger, now_ts=NOW), ([], 0))
            self.assertEqual(apify.instagram_recent_reels([], 3, ledger=self.ledger, now_ts=NOW), ([], 0))
        self.assertEqual((small.committed(), self.ledger.committed()), (0, 0))


if __name__ == "__main__":
    unittest.main()
