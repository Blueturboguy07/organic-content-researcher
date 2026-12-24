"""RC6 and RC7: the asked window reaches the YouTube collector, and the search reads recent Shorts only. No network."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import contextlib
import datetime
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
import urllib.parse
from decimal import Decimal
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

try:
    from tests import test_rulings as R
    from tests.test_sources import _feed_xml, _shorts_page_html
except ImportError:
    import test_rulings as R
    from test_sources import _feed_xml, _shorts_page_html

from hypothesis import example, given, settings, strategies as st  # noqa: E402
from researcher import db as D, describe, links, llm, niche, providers  # noqa: E402
from researcher.collectors import video  # noqa: E402

LABELS = settings(derandomize=True, deadline=None, max_examples=200)
SEARCHES = settings(derandomize=True, deadline=None, max_examples=80)
RUNS = settings(derandomize=True, deadline=None, max_examples=6)
SHORTS_FILTER = "EgIQCQ=="  # "type: Shorts" of the YouTube search page
NOW = 1_797_940_800  # 2026-12-22 12:00:00 UTC
DAY = 86_400
MIDNIGHT = NOW - DAY // 2
TIMES = st.one_of(st.builds(lambda d, s: MIDNIGHT - d * DAY + s, st.integers(0, 700), st.integers(-2, 2)),
                  st.integers(1_600_000_000, 1_900_000_000))
STATUS = st.sampled_from([200, 200, 200, 429, 500])

# (words for the views, the number they mean)
UNITS = (("", 1), ("K", 10**3), ("M", 10**6), (" million", 10**6), (" billion", 10**9))


@st.composite
def views_label(draw):
    if draw(st.integers(0, 9)) == 0:
        return draw(st.sampled_from([("No views", 0), ("1 view", 1)]))
    unit, size = draw(st.sampled_from(UNITS))
    if size == 1:
        n = draw(st.integers(2, 999_999))
        return (f"{n:,} views", n)
    tenths = draw(st.integers(10, 9_999))
    text = f"{tenths // 10}" if tenths % 10 == 0 else f"{tenths // 10}.{tenths % 10}"
    return (f"{text}{unit} views", int(Decimal(tenths) / 10 * size))


# (words, the least and the most that the youngest possible age can be, in days). Only a month has room between the two:
# the shortest has 28 days, and the youngest possible age is not over 30 days a month, because 30-day months exist.
@st.composite
def age_label(draw):
    unit, days, most = draw(st.sampled_from((
        ("second", 0, 59), ("minute", 0, 59), ("hour", 0, 23), ("day", 1, 13), ("week", 7, 4), ("month", 30, 11), ("year", 365, 9))))
    n = draw(st.integers(1, most))
    text = f"{n} {unit}{'' if n == 1 else 's'} ago"
    if unit == "month":
        return text, 28 * n, 30 * n
    if not days:
        age = n / {"second": 86_400, "minute": 1_440, "hour": 24}[unit]
        return text, age, age
    return text, days * n, days * n


# Titles that look like a label themselves
TITLES = st.sampled_from([
    "Budget tips", "How I got 5 million views, 3 days ago", "1 view, 2 weeks ago", "Day 7, 12K views, 1 hour ago", "2 months ago",
    'He said "3 weeks ago" \\ caf\u00e9, 10, 20', "", "views", "9 days ago - play Short"])
LABEL = st.tuples(TITLES, views_label(), st.one_of(st.none(), age_label()))


def label_text(title, views, age):
    return f"{title}, {views[0]}{', ' + age[0] if age else ''} - play Short"


def vid_id(i):
    return f"vid{i:08d}"


class _NoNetwork(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="shorts_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("no network in tests"))
        p.start()
        self.addCleanup(p.stop)


class ShortsSearch(_NoNetwork):
    def test_labels_as_the_page_writes_them(self):
        for text, views, age in (
            ("Easy pasta, 1.2K views, 2 months ago - play Short", 1_200, (56, 60)),
            ("Easy pasta, 5K views, 1 year ago - play Short", 5_000, (365, 365)),
            ("Easy pasta, 3.4M views, 2 weeks ago - play Short", 3_400_000, (14, 14)),
            ("Easy pasta, 1.5 million views, 13 days ago - play Short", 1_500_000, (13, 13)),
            ("Easy pasta, 1 view, 1 day ago - play Short", 1, (1, 1)),
            ("Easy pasta, 987 views, 1 week ago - play Short", 987, (7, 7)),
            ("Easy pasta, 12K views - play Short", 12_000, None),
            ("3 days ago, 12K views - play Short", 12_000, None),
        ):
            with self.subTest(text):
                got = video.shorts_page_items(_shorts_page_html([(vid_id(1), text)]))
                self.assertEqual(list(got), [vid_id(1)])
                self.assertEqual(got[vid_id(1)]["views"], views)
                if age is None:
                    self.assertIsNone(got[vid_id(1)]["age_days"])
                else:
                    self.assertTrue(age[0] <= got[vid_id(1)]["age_days"] <= age[1], got)

    @LABELS
    @given(labels=st.lists(LABEL, max_size=8), as_bytes=st.booleans())
    def test_RC7_labels(self, labels, as_bytes):
        html = _shorts_page_html([(vid_id(i), label_text(*x)) for i, x in enumerate(labels)])
        got = video.shorts_page_items(html.encode() if as_bytes else html)
        self.assertEqual(set(got), {vid_id(i) for i in range(len(labels))})
        for i, (_, views, age) in enumerate(labels):
            self.assertEqual(got[vid_id(i)]["views"], views[1], label_text(*labels[i]))
            if age is None:
                self.assertIsNone(got[vid_id(i)]["age_days"], label_text(*labels[i]))
            else:
                self.assertIsNotNone(got[vid_id(i)]["age_days"], label_text(*labels[i]))
                self.assertGreaterEqual(got[vid_id(i)]["age_days"], age[1] * (1 - 1e-9), label_text(*labels[i]))
                self.assertLessEqual(got[vid_id(i)]["age_days"], age[2] * (1 + 1e-9), label_text(*labels[i]))
        self.assertEqual(video.shorts_page_views(html), {vid_id(i): x[1][1] for i, x in enumerate(labels)})

    @SEARCHES
    @given(pages=st.lists(st.lists(LABEL, max_size=8), min_size=2, max_size=2), days=st.integers(1, 21),
           query=st.sampled_from(["dad workout", "caf\u00e9 & tea", "50% off?", "c#"]), now_ts=TIMES,
           status=st.tuples(STATUS, STATUS))
    @example(pages=[[("a", ("5K views", 5_000), ("2 weeks ago", 14, 14)), ("b", ("6K views", 6_000), ("3 weeks ago", 21, 21))],
                    [("c", ("9K views", 9_000), ("13 days ago", 13, 13)), ("d", ("7K views", 7_000), None)]],
             days=14, query="dad workout", now_ts=NOW, status=(200, 200))
    @example(pages=[[("a", ("5K views", 5_000), ("2 weeks ago", 14, 14)), ("b", ("4K views", 4_000), ("13 days ago", 13, 13))], []],
             days=13, query="dad workout", now_ts=MIDNIGHT, status=(200, 200))
    @example(pages=[[("a", ("5K views", 5_000), None)], []], days=14, query="dad workout", now_ts=MIDNIGHT, status=(429, 200))
    @example(pages=[[], [("a", ("5K views", 5_000), None)]], days=14, query="dad workout", now_ts=MIDNIGHT, status=(429, 200))
    def test_RC7_shorts_search(self, pages, days, query, now_ts, status):
        """A page that YouTube refused is not a page of results, also when Shorts are written in it."""
        asked, want, n = [], {}, 0
        html = []
        for page, code in zip(pages, status):
            entries = []
            for title, views, age in page:
                entries.append((vid_id(n), label_text(title, views, age)))
                if code == 200 and (age is None or age[1] <= days):  # the longest unit inside 21 days is a week, which is exact
                    want[vid_id(n)] = views[1]
                n += 1
            html.append(_shorts_page_html(entries).encode())

        def http(url, *args, **kwargs):
            asked.append(url)
            return status[len(asked) - 1], html[len(asked) - 1]

        got = None
        with mock.patch.object(video, "http", side_effect=http), \
                mock.patch.object(video, "ytdlp_json", side_effect=AssertionError("the search page is read, not yt-dlp")):
            try:
                got = video._shorts_search(query, days, now_ts)
            except RuntimeError as ex:
                self.assertTrue(any(str(c) in str(ex) for c in status if c != 200), ex)

        words = []
        for url in asked:
            parts = urllib.parse.urlsplit(url)
            q = urllib.parse.parse_qs(parts.query)
            self.assertEqual((parts.netloc, parts.path), ("www.youtube.com", "/results"))
            self.assertEqual(q["sp"], [SHORTS_FILTER], url)
            words += q["search_query"]
        since = datetime.datetime.fromtimestamp(now_ts - days * DAY, datetime.timezone.utc)
        self.assertEqual(sorted(words), sorted([query, f"{query} after:{since:%Y-%m-%d}"]))

        if not want and status != (200, 200):
            self.assertIsNone(got, "a refused search is not the same as a search without results")
            return
        self.assertEqual(len(got), len({vid for vid, _ in got}), "a Short came back twice")
        self.assertEqual(dict(got), want)
        self.assertEqual([v for _, v in got], sorted((v for _, v in got), reverse=True))

    def test_without_a_time_the_window_ends_now(self):
        asked = []
        with mock.patch.object(video, "http", side_effect=lambda url, *a, **kw: (asked.append(url), (200, b""))[1]):
            before = time.time()
            self.assertEqual(video._shorts_search("dad workout", 7), [])
            after = time.time()
        days = {f"after%3A{datetime.datetime.fromtimestamp(t - 7 * DAY, datetime.timezone.utc):%Y-%m-%d}" for t in (before, after)}
        self.assertTrue(any(d in url for d in days for url in asked), asked)

    def store(self, name):
        with mock.patch.object(D, "DB_PATH", os.path.join(self.tmp, name)):
            db = D.connect()
        self.addCleanup(db.close)
        return db

    def test_a_refused_search_is_reported_with_its_reason(self):
        cfg = {"apps": {"fit": {"youtube_queries": ["dad workout"]}}}
        with mock.patch.object(video, "_cfg", return_value=cfg), mock.patch.object(video, "http", return_value=(429, b"")):
            channels, fails = video._search_channels(self.store("refused.sqlite"), max_age_days=14, now_ts=NOW)
        self.assertEqual(channels, {})
        self.assertEqual(len(fails), 1)
        self.assertIn("dad workout", fails[0])
        self.assertIn("429", fails[0])

    def test_wide_search_reads_20_new_channels_after_the_6_of_the_first_round(self):
        """Ruling 23. 40 channels, most viewed first. A Short whose channel is not known takes no place."""
        cfg = {"apps": {"fit": {"youtube_channels": [], "youtube_hashtags": [], "youtube_queries": ["dad workout"]}}}
        search = _shorts_page_html(
            [(vid_id(900 + i), f"no channel, {990 - i}K views - play Short") for i in range(3)]
            + [(vid_id(i), f"clip, {900 - i}K views, 2 days ago - play Short") for i in range(40)]).encode()
        read = []

        def http(url, *args, **kwargs):
            if "/results?" in url:
                return 200, search
            if "oembed" in url:
                n = int(urllib.parse.unquote(url)[-8:])
                return (404, b"") if n >= 900 else (200, json.dumps({"author_url": f"https://www.youtube.com/@chan{n:02d}"}).encode())
            if "feeds/videos.xml" in url:
                day = datetime.datetime.fromtimestamp(NOW - 2 * DAY, datetime.timezone.utc).isoformat()
                return 200, _feed_xml([{"id": vid_id(100 + int(url[-2:])), "published": day, "views": 5_000, "likes": 10}])
            return 200, _shorts_page_html([]).encode()

        def ytdlp(args, timeout=120):
            url = next(a for a in args if isinstance(a, str) and a.startswith("http"))
            read.append(url)
            name = url.split("/@")[1].split("/")[0]
            return {"channel": name, "channel_id": f"UC{name}", "channel_follower_count": 10,
                    "entries": [{"id": vid_id(100 + int(name[-2:])), "title": "tip", "duration": 20, "view_count": 5_000}]}

        db = self.store("wide.sqlite")
        db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'running')", (NOW,))
        rounds = []
        with mock.patch.object(video, "_cfg", return_value=cfg), mock.patch.object(video, "http", side_effect=http), \
                mock.patch.object(video, "active_config", return_value=cfg, create=True), \
                mock.patch.object(video, "ytdlp_json", side_effect=ytdlp):
            for wide in (False, True):
                del read[:]
                items, fails = video.youtube(db, wide=wide, max_age_days=14, now_ts=NOW)
                self.assertEqual(fails, [])
                for it in items:
                    D.upsert_item(db, 1, it)
                db.commit()
                rounds.append(sorted(int(u.split("/@chan")[1][:2]) for u in read))
        self.assertEqual(rounds, [list(range(6)), list(range(6, 26))])

    def test_a_short_on_both_pages_comes_back_once(self):
        html = _shorts_page_html([(vid_id(1), "a, 5K views, 2 days ago - play Short")]).encode()
        with mock.patch.object(video, "http", return_value=(200, html)):
            self.assertEqual(video._shorts_search("dad workout", 14, NOW), [(vid_id(1), 5_000)])

    def test_the_collector_reads_channels_inside_its_window_only(self):
        """The whole YouTube collector: a channel found by an old Short is read with 14 days and not with 7.
        Channel n has one Short, n days old."""
        cfg = {"apps": {"fit": {"youtube_channels": [], "youtube_hashtags": [], "youtube_queries": ["dad workout"]}}}
        search = _shorts_page_html([(vid_id(1), "a, 5K views, 6 days ago - play Short"),
                                    (vid_id(2), "b, 90K views, 9 days ago - play Short")]).encode()
        for days, want in ((7, {"chan1"}), (14, {"chan1", "chan2"})):
            with self.subTest(days=days):
                read = set()

                def http(url, *args, **kwargs):
                    if "/results?" in url:
                        self.assertIn(SHORTS_FILTER, urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["sp"])
                        return 200, search
                    if "oembed" in url:
                        n = 1 if vid_id(1) in urllib.parse.unquote(url) else 2
                        return 200, json.dumps({"author_url": f"https://www.youtube.com/@chan{n}"}).encode()
                    if "feeds/videos.xml" in url:
                        n = int(url[-1])
                        day = datetime.datetime.fromtimestamp(NOW - n * DAY, datetime.timezone.utc).isoformat()
                        return 200, _feed_xml([{"id": vid_id(100 + n), "published": day, "views": 5_000, "likes": 10}])
                    return 200, _shorts_page_html([]).encode()

                def ytdlp(args, timeout=120):
                    url = next(a for a in args if isinstance(a, str) and a.startswith("http"))
                    name = url.split("/@")[1].split("/")[0]
                    read.add(name)
                    return {"channel": name, "channel_id": f"UC{name}", "channel_follower_count": 10,
                            "entries": [{"id": vid_id(100 + int(name[-1])), "title": "tip", "duration": 20, "view_count": 5_000}]}

                with mock.patch.object(D, "DB_PATH", os.path.join(self.tmp, f"{days}.sqlite")):
                    db = D.connect()
                try:
                    with mock.patch.object(video, "_cfg", return_value=cfg), mock.patch.object(video, "http", side_effect=http), \
                            mock.patch.object(video, "active_config", return_value=cfg, create=True), \
                            mock.patch.object(video, "ytdlp_json", side_effect=ytdlp):
                        items, fails = video.youtube(db, max_age_days=days, now_ts=NOW)
                finally:
                    db.close()
                self.assertEqual(fails, [])
                self.assertEqual(read, want)
                self.assertEqual({i["id"] for i in items}, {f"yt:{vid_id(100 + int(c[-1]))}" for c in want})


class WindowReachesSource(_NoNetwork):
    def run_niche(self, store, days, k=5, found=(1, 1, 1)):
        """The windows that the YouTube collector was called with, as {round: [days]}. `found`: strong videos of each round.
        The ids of the references are kept in self.references."""
        calls = {"normal": [], "precise": [], "wide": []}
        phrases = ["dad kettlebell routine", "home gym for dads"]

        def youtube(db, channels_per_niche=8, wide=False, *, max_age_days=14, now_ts=None, filter_repost_noise=True):
            app = next(iter(video._cfg()["apps"].values()))
            name = "precise" if app.get("youtube_queries") == phrases else "wide" if wide else "normal"
            calls[name].append(max_age_days)
            self.assertEqual(wide, name != "normal", "the precise round reads wide too (ruling 42)")
            i = {"normal": 0, "precise": 1, "wide": 2}[name]
            items = [R._yt_item(f"{name}{n}", f"Busy dad workout {name} number {n}", age_days=0.5) for n in range(found[i])]
            for item in items:
                item["extra"]["platform_language"] = "en"  # a known mark is not read again (L2)
            return items, []

        def chat(stage, content, *args, **kwargs):
            if stage == "describe":
                return R._default_describe_reply(0)
            if stage == "profile":
                return json.dumps({"youtube_queries": phrases})
            return json.dumps([{"id": b, "relevance": 5, "sure": 0.95, "reason": "fits"} for b, _ in R._parse_batch_sections(content)])

        out = os.path.join(self.tmp, "refs.json")
        with contextlib.ExitStack() as stack:
            for p in (
                mock.patch.dict(os.environ, {"OCR_DB": store}), mock.patch.object(D, "DB_PATH", store),
                mock.patch.object(video, "youtube", new=youtube), mock.patch.object(video, "tiktok", return_value=([], [])),
                mock.patch.object(llm, "chat", side_effect=chat), mock.patch.object(links, "check_many", side_effect=R._make_links_fake()),
                mock.patch.object(describe, "frames_for", return_value=([], "")),
                mock.patch.object(providers, "get_provider", return_value=None),
            ):
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if hasattr(niche, "get_provider"):
                stack.enter_context(mock.patch.object(niche, "get_provider", return_value=None))
            rc = niche.run("busy dad fitness", tags=["dadfit"], queries=["dad workout"], k=k, free_only=True, out_path=out,
                           ledger_path=os.path.join(self.tmp, "ledger.jsonl"), **({} if days is None else {"max_age_days": days}))
        self.assertIn(rc, (0, 3))
        with open(out, encoding="utf8") as f:
            self.references = {x["id"] for x in json.load(f)["references"]}
        return calls

    @RUNS
    @given(first=st.integers(1, 21), second=st.integers(1, 21))
    @example(first=7, second=21)
    @example(first=14, second=13)
    def test_RC6_window_reaches_source(self, first, second):
        """Two runs on one store. The second may use the stored collections of the first only for the same window."""
        store = os.path.join(tempfile.mkdtemp(dir=self.tmp), "store.sqlite")
        self.assertEqual(self.run_niche(store, first), {"normal": [first], "precise": [first], "wide": [first]})
        again = [] if second == first else [second]
        self.assertEqual(self.run_niche(store, second), {"normal": again, "precise": again, "wide": again})
        self.assertEqual(self.run_niche(store, first), {"normal": [], "precise": [], "wide": []})

    def test_no_window_means_14_days(self):
        self.assertEqual(self.run_niche(os.path.join(self.tmp, "none.sqlite"), None), {"normal": [14], "precise": [14], "wide": [14]})

    def test_a_round_that_finds_one_video_counts(self):
        """N7: the wide round runs iff the strong pool after the precise one is below k. One new video is enough to reach k."""
        first = {"yt:normal0", "yt:normal1", "yt:precise0"}
        calls = self.run_niche(os.path.join(self.tmp, "full.sqlite"), 14, k=3, found=(2, 1, 1))
        self.assertEqual(calls, {"normal": [14], "precise": [14], "wide": []})
        self.assertEqual(self.references, first)
        calls = self.run_niche(os.path.join(self.tmp, "short.sqlite"), 14, k=4, found=(2, 1, 1))
        self.assertEqual(calls, {"normal": [14], "precise": [14], "wide": [14]})
        self.assertEqual(self.references, first | {"yt:wide0"})


if __name__ == "__main__":
    unittest.main()
