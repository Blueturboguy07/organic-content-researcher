"""Free Instagram reading (IG1 to IG6) and one platform edit styles (ES10), written from docs/INVARIANTS.md only.

The web here is a small model of Instagram: creators, posts, counts, private accounts, login walls and refusals. Each test
keeps its own account of what the rules allow and compares the real store with it. Nothing opens a connection.
"""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import contextlib
import copy
import hashlib
import io
import json
import os
import re
import socket
import statistics
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import urllib.response
from collections import Counter
from email.message import Message
from unittest import mock

from hypothesis import HealthCheck, assume, example, given, settings, strategies as st  # noqa: E402

from researcher import (db as D, edit_styles as E, evidence, formats, instagram_feed as F, mcp_server as M,  # noqa: E402
                        measure)
from researcher.providers import apify  # noqa: E402
from tests import _page as P  # noqa: E402
from tests.test_edit_styles import clip  # noqa: E402

NOW = 1797940800  # 2026-12-22 12:00:00 UTC
HOUR, DAY = 3600, 86400
FRESH = 20 * HOUR
ADDRESS = re.compile(r"https://www\.instagram\.com/(?:[A-Za-z0-9._]+/embed/|reel/[A-Za-z0-9_-]+/embed/captioned/)")
LOGIN = "<!DOCTYPE html><html><head><title>Login</title></head><body><form>Log in to Instagram</form></body></html>"


def prop(n):
    return settings(max_examples=n, derandomize=True, deadline=None, database=None, suppress_health_check=list(HealthCheck))


def refuse(*a, **k):
    raise AssertionError("IG1: a paid provider or the network was used")


GUARDS = [mock.patch.object(socket.socket, "connect", refuse), mock.patch.object(socket, "getaddrinfo", refuse)]
GUARDS += [mock.patch.object(apify, name, refuse) for name, f in vars(apify).items()
           if name.startswith("instagram") and callable(f)]


def setUpModule():
    for g in GUARDS:
        g.start()


def tearDownModule():
    for g in reversed(GUARDS):
        g.stop()


# ---- the model of Instagram

def page(doc):
    return ('<!DOCTYPE html><html><body><script>requireLazy([],function(){s.handle({"a":1,"contextJSON":'
            + json.dumps(json.dumps(doc)) + ',"b":2});});</script></body></html>')


def post(owner, *, co=(), video=True, date=NOW - DAY, views=1000, reel_date=False, likes=7):
    return {"owner": owner, "co": list(co), "video": video, "date": date, "views": views, "reel_date": reel_date, "likes": likes}


class Web:
    """creators: handle -> "public" | "private" | "login" | "missing". posts: code -> post()."""

    def __init__(self, posts=None, states=None, refuse_at=None, slow=0.0, refuse_url=None):
        self.posts = dict(posts or {})
        self.states = dict(states or {})
        for p in self.posts.values():
            for h in [p["owner"], *p["co"]]:
                self.states.setdefault(h, "public")
        self.refuse_at = dict(refuse_at or {})  # number of the call, from 0 -> status
        self.refuse_url = dict(refuse_url or {})  # address -> status
        self.slow = slow
        self.lock = threading.Lock()
        self.calls, self.answers, self.events = [], [], []  # asked, (url, status, had content), ("ask"|"answer", number)
        self.running = self.most = 0

    def listing(self, handle):
        """The up to six newest posts that a profile page shows."""
        mine = [c for c, p in self.posts.items() if handle == p["owner"] or handle in p["co"]]
        return sorted(mine, key=lambda c: (-(self.posts[c]["date"] or 0), c))[:6]

    def node(self, code):
        p = self.posts[code]
        return {"shortcode_media": {
            "shortcode": code, "__typename": "GraphVideo" if p["video"] else "GraphImage", "is_video": p["video"],
            "taken_at_timestamp": p["date"], "edge_liked_by": {"count": p["likes"]},
            "edge_media_to_caption": {"edges": [{"node": {"text": f"caption of {code}"}}]},
            "coauthor_producers": [{"username": h} for h in p["co"]], "owner": {"username": p["owner"]},
            "display_url": f"https://cdn.example/{code}.jpg"}}

    def render(self, url):
        reel = re.fullmatch(r"https://www\.instagram\.com/reel/([^/]+)/embed/captioned/", url)
        if reel:
            p = self.posts.get(reel.group(1))
            if p is None:
                return 200, LOGIN
            return 200, page({"gql_data": {"shortcode_media": {
                "video_view_count": p["views"], "video_duration": 12.5, "video_url": "https://cdn.example/v.mp4",
                "edge_liked_by": {"count": p["likes"]},
                "clips_music_attribution_info": {"artist_name": "A", "song_name": "S", "uses_original_audio": True},
                "taken_at_timestamp": p["date"] if p["reel_date"] else None}}})
        prof = re.fullmatch(r"https://www\.instagram\.com/([^/]+)/embed/", url)
        handle = prof.group(1) if prof else None
        if self.states.get(handle) != "public":
            return 200, LOGIN
        codes = self.listing(handle)
        return 200, page({"context": {"username": handle, "followers_count": 1234, "posts_count": len(codes),
                                      "graphql_media": [self.node(c) for c in codes]}})

    def get(self, url):
        with self.lock:
            number = len(self.calls)
            self.calls.append(url)
            self.events.append(("ask", number))
            self.running += 1
            self.most = max(self.most, self.running)
        try:
            if self.slow:
                time.sleep(self.slow)
            status, html = self.render(url)
            refusal = self.refuse_at.get(number, self.refuse_url.get(url))
            if refusal:
                status, html = refusal, "no"
            with self.lock:
                self.answers.append((url, status, status == 200 and "contextJSON" in html))
                self.events.append(("answer", number))
            return status, html
        finally:
            with self.lock:
                self.running -= 1

    def asked_reels(self):
        return [m.group(1) for u in self.calls if (m := re.search(r"/reel/([^/]+)/embed", u))]

    def asked_profiles(self):
        return [m.group(1) for u in self.calls if "/reel/" not in u and (m := re.search(r"instagram\.com/([^/]+)/embed/$", u))]


def profile_url(handle):
    return f"https://www.instagram.com/{handle}/embed/"


def reel_url(code):
    return f"https://www.instagram.com/reel/{code}/embed/captioned/"


def said_stopped(report):
    return any("stop" in f.lower() for f in report["failures"])


def line_for(report, handle):
    return any(re.search(rf"(?<![\w.]){re.escape(handle)}(?![\w.])", f) for f in report["failures"])


def collect(db, web, handles, **kw):
    kw.setdefault("now_ts", NOW)
    kw.setdefault("workers", 1)
    return F.collect(db, handles, get=web.get, pause=0, **kw)


@contextlib.contextmanager
def store():
    db = D.connect(":memory:")
    try:
        yield db
    finally:
        db.close()


def rows(db):
    """code -> what the store holds: author, date, extra, every count in order of time."""
    out = {}
    for r in db.execute("SELECT * FROM items WHERE platform='instagram'"):
        code = r["id"].split(":", 1)[1]
        snaps = [s["views"] for s in db.execute("SELECT views FROM snapshots WHERE item_id=? AND views IS NOT NULL "
                                                "ORDER BY fetched_at, run_id", (r["id"],))]
        out[code] = {"author": r["author"], "date": r["published_at"], "extra": json.loads(r["extra"] or "{}"),
                     "counts": snaps, "url": r["url"]}
    return out


def marks(db):
    return {r["handle"]: r["read_at"] for r in db.execute("SELECT * FROM instagram_reads")}


RUN_IDS = iter(range(10_000, 10**9))


def paid(db, code, owner, views, at, date=NOW - DAY):
    """What a paid source writes for the same reel: a count, and no free_views."""
    D.upsert_item(db, next(RUN_IDS), {
        "id": f"ig:{code}", "kind": "video", "platform": "instagram", "url": f"https://www.instagram.com/reel/{code}/",
        "title": f"caption of {code}", "text": "", "author": owner, "published_at": date, "fetched_at": at,
        "metrics": {"views": views}, "extra": {}})
    db.commit()


def window(days):
    return (14 if days is None else min(days, 21)) * DAY


# ---- generated worlds

OWNERS = ("ana", "ben", "cy.d", "dee_2")
EXTRA_PEOPLE = ("eve", "fay")
STATES = st.sampled_from(("public",) * 5 + ("private", "login", "missing"))
COUNTS = st.one_of(st.integers(1, 200_000), st.sampled_from((12_499, 12_500, 49_999, 50_000, 900)))
DATES = st.one_of(st.integers(0, 13 * 24).map(lambda h: NOW - h * HOUR),
                  st.sampled_from((NOW - 14 * DAY, NOW - 14 * DAY - 1, NOW - 21 * DAY, NOW - 40 * DAY, None, NOW - DAY)))


@st.composite
def worlds(draw, most=10):
    posts = {}
    for i in range(draw(st.integers(1, most))):
        owner = draw(st.sampled_from(OWNERS))
        posts[f"C{i}x_-"] = post(
            owner, co=draw(st.sampled_from(((), (), (), ("eve",), (OWNERS[0],), ("fay", "eve")))),
            video=draw(st.sampled_from((True, True, True, True, False))), date=draw(DATES),
            views=draw(st.one_of(COUNTS, COUNTS, COUNTS, st.sampled_from((None, 0, -5, True, [], {}, "many")))),
            reel_date=draw(st.booleans()))
        posts[f"C{i}x_-"]["co"] = [c for c in posts[f"C{i}x_-"]["co"] if c != owner]
    states = {h: draw(STATES) for h in OWNERS + EXTRA_PEOPLE}
    return posts, states


def is_count(v):
    return type(v) is int and v > 0


class Rounds(unittest.TestCase):
    """collect run several times on a moving clock, against an account kept from the text of IG2, IG4 and IG6."""

    met = Counter()

    def round(self, db, web, model, now, days):
        handles = [h for h in web.states]
        before = dict(model)
        start = len(web.calls)
        items_before = set(rows(db))
        report = collect(db, web, handles, now_ts=now, max_age_days=days)
        asked = Counter(re.findall(r"/reel/([^/]+)/embed", " ".join(web.calls[start:])))
        shown, written, countless, stale = Counter(), set(), set(), Counter()
        for h in handles:
            if web.states[h] != "public":
                continue
            for code in web.listing(h):
                p = web.posts[code]
                if not p["video"]:
                    self.met["photo"] += 1
                    continue
                shown[code] += 1
                if p["date"] is None or now - p["date"] > window(days):
                    if p["date"] is not None:
                        stale[code] += 1
                    self.met["old or undated"] += 1
                    self.met["undated"] += p["date"] is None
                    self.met["edge age"] += p["date"] is not None and now - p["date"] == window(days) + 1
                    continue
                self.met["edge age"] += now - p["date"] == window(days)
                old = before.get(code)
                if old and now - old["at"] <= FRESH and code not in written:
                    self.assertNotIn(code, asked, f"IG2: {code} stored {(now - old['at']) / HOUR} h ago was read again")
                    self.met["skipped as fresh"] += 1
                    self.met["exactly 20 h"] += now - old["at"] == FRESH
                    continue
                self.assertEqual(asked[code], 1, f"IG2: {code} is due and was read {asked[code]} times in one round")
                if not is_count(p["views"]):
                    countless.add(code)
                    continue
                if code in written:
                    self.met["on two profiles"] += 1
                    continue
                written.add(code)
                c, k = p["views"], old and old["k"]
                free = c if k is None or c > k else old["free"]
                self.met["paid count higher than free"] += bool(k and k > c)
                self.met["free count higher"] += bool(k and c > k)
                self.met["free count equal"] += bool(k and c == k)
                self.met["free count equal to an ordinary count"] += bool(k and c == k and old["free"] != c)
                self.met["stored lower than the highest"] += bool(old and old["newest"] < k <= k and c <= k)
                newest = c if k is None else max(k, c)
                model[code] = {"k": newest, "newest": newest, "free": free, "at": now, "owner": p["owner"], "date": p["date"]}
        got = rows(db)
        self.assertEqual(set(got), set(model), "IG6: the stored reels")
        for code, want in model.items():
            have = got[code]
            why = f"{code}: {have} want {want}"
            self.assertEqual((have["author"], have["date"]), (want["owner"], want["date"]), why)
            self.assertEqual(have["counts"][-1], want["newest"], f"IG4 newest count. {why}")
            self.assertEqual(max(have["counts"]), want["k"], f"IG4 highest count. {why}")
            self.assertEqual(have["extra"].get("free_views"), want["free"], f"IG4 free_views. {why}")
        read = marks(db)
        for h in handles:
            if web.states[h] == "public":
                self.assertEqual(read.get(h), now, f"IG3: {h} was reached and is not marked")
                self.met["public without posts"] += not web.listing(h)
        self.assertEqual(report["new"], len(set(got) - items_before))
        self.assertEqual(report["stored"], len(written), report)
        self.assertEqual(report["no_views"], len(countless), (report, countless))
        self.assertLessEqual(report["too_old_or_undated"], sum(stale.values()), "IG6: a post without a date was counted")
        self.assertEqual(report["profiles"], sum(web.states[h] == "public" for h in handles), report)
        self.met["no count"] += bool(countless)

    def run_rounds(self, data, world):
        posts, states = world
        web = Web(posts, states)
        model, now = {}, NOW
        with store() as db:
            for n in range(data.draw(st.integers(1, 3), label="rounds")):
                if n:
                    now += data.draw(st.sampled_from((600, FRESH - 1, FRESH, FRESH + 1, 30 * HOUR, 100 * HOUR)), label="later")
                    for code, p in web.posts.items():
                        if data.draw(st.booleans(), label="count changes"):
                            p["views"] = data.draw(st.one_of(COUNTS, COUNTS, st.sampled_from((None, 0))), label="new count")
                        if code in model and data.draw(st.integers(0, 3), label="paid") == 0:
                            was = model[code]
                            if data.draw(st.booleans(), label="the free page will show the paid count"):
                                # a higher paid count, old enough to be read again, then the very same number on the free page
                                views = was["k"] + data.draw(st.sampled_from((1, 1000)), label="more plays")
                                at = max(was["at"] + 60, now - 25 * HOUR)
                                p["views"] = views
                            else:
                                views = data.draw(st.one_of(COUNTS, st.just(was["newest"]), st.just(was["newest"] + 1000)),
                                                  label="paid count")
                                at = max(was["at"] + 60, now - data.draw(st.sampled_from((60, 25 * HOUR)), label="paid age"))
                            paid(db, code, p["owner"], views, at, p["date"])
                            model[code] = dict(was, k=max(was["k"], views), newest=views, at=at)
                            self.met["paid wrote"] += 1
                    if data.draw(st.booleans(), label="a new post"):
                        web.posts[f"New_{n}"] = post("ana", date=now - HOUR, views=data.draw(COUNTS, label="count of the new post"))
                        web.states["ana"] = "public"
                self.round(db, web, model, now, data.draw(st.sampled_from((None, None, 3, 14, 21, 60)), label="days"))

    def test_IG4_IG6_rounds_against_the_model(self):
        self.met.clear()

        @prop(90)
        @given(data=st.data(), world=worlds())
        def check(data, world):
            self.run_rounds(data, world)

        check()
        for name in ("undated", "old or undated", "edge age", "skipped as fresh", "exactly 20 h", "on two profiles", "paid wrote",
                     "paid count higher than free", "free count higher", "free count equal", "free count equal to an ordinary count",
                     "no count", "photo",
                     "public without posts"):
            self.assertGreater(self.met[name], 0, f"{name} never happened: {self.met}")


class Examples(unittest.TestCase):
    def test_IG6_one_reel_as_stored(self):
        web = Web({"Cab12": post("ana", co=["bo"], views=900)})
        with store() as db:
            report = collect(db, web, ["ana"])
            r = db.execute("SELECT * FROM items").fetchone()
            self.assertEqual((r["platform"], r["author"], r["published_at"], r["duration"]), ("instagram", "ana", NOW - DAY, 12.5))
            self.assertIn("/reel/Cab12", r["url"])
            self.assertEqual(rows(db)["Cab12"]["counts"], [900])
            self.assertEqual((report["profiles"], report["stored"], report["new"], report["no_views"]), (1, 1, 1, 0))
            self.assertEqual(marks(db), {"ana": NOW})

    def test_IG6_parsers_on_real_shapes(self):
        web = Web({"Cab12": post("ana", co=["bo"], views=900, likes=4)})
        followers, posts = F.parse_profile(web.render("https://www.instagram.com/ana/embed/")[1])
        self.assertEqual(followers, 1234)
        p = posts[0]
        self.assertEqual((p["code"], p["published_at"], p["text"], p["likes"], p["author"], p["thumb"]),
                         ("Cab12", NOW - DAY, "caption of Cab12", 4, "ana", "https://cdn.example/Cab12.jpg"))
        self.assertEqual(list(p["coauthors"]), ["bo"])
        reel = F.parse_reel(web.render("https://www.instagram.com/reel/Cab12/embed/captioned/")[1])
        self.assertEqual((reel["views"], reel["duration"], reel["video_url"], reel["likes"]), (900, 12.5, "https://cdn.example/v.mp4", 4))
        self.assertEqual(reel["music"], {"artist": "A", "song": "S", "original": True})
        for empty in ("", LOGIN):
            self.assertIsNone(F.parse_profile(empty))
            self.assertIsNone(F.parse_reel(empty))

    def test_IG4_a_free_count_equal_to_the_stored_one(self):
        def read_again(first, shown):
            """`first` stores the reel; more than 20 hours later the free page shows `shown`."""
            web = Web({"Reel1": post("ana", views=shown)})
            with store() as db:
                first(db)
                collect(db, web, ["ana"], now_ts=NOW + FRESH + 60)
                self.assertEqual(web.asked_reels()[-1], "Reel1")
                got = rows(db)["Reel1"]
            return got["counts"][-1], got["extra"].get("free_views")

        def from_paid(count):
            return lambda db: paid(db, "Reel1", "ana", count, NOW)

        def from_free(db):
            collect(db, Web({"Reel1": post("ana", views=40_000)}), ["ana"])
            self.assertEqual(rows(db)["Reel1"]["extra"].get("free_views"), 40_000)

        # "at least" means that the newest count is the free_views
        self.assertEqual(read_again(from_paid(40_000), 40_000), (40_000, None), "equal to a paid count: ordinary")
        self.assertEqual(read_again(from_free, 40_000), (40_000, 40_000), "the same free count again: still at least")
        self.assertEqual(read_again(from_paid(39_999), 40_000), (40_000, 40_000), "one above a paid count: at least")

    def test_IG2_around_twenty_hours(self):
        for later, again in ((FRESH - 1, False), (FRESH + 1, True)):
            web = Web({"Reel1": post("ana", views=500)})
            with store() as db:
                collect(db, web, ["ana"])
                web.posts["Reel1"]["views"] = 700
                collect(db, web, ["ana"], now_ts=NOW + later)
                self.assertEqual(web.asked_reels().count("Reel1"), 1 + again, f"stored {later} s ago")
                self.assertEqual(rows(db)["Reel1"]["counts"][-1], 700 if again else 500)

    def test_IG2_exactly_twenty_hours_is_within_the_last_twenty_hours(self):
        web = Web({"Reel1": post("ana", views=500)})
        with store() as db:
            collect(db, web, ["ana"])
            collect(db, web, ["ana"], now_ts=NOW + FRESH)
        self.assertEqual(web.asked_reels().count("Reel1"), 1, "stored exactly 20 h ago and read again")

    def test_IG2_a_reel_on_two_profiles_is_read_once(self):
        web = Web({"Shared": post("ana", co=["eve"], views=500)})
        with store() as db:
            collect(db, web, ["ana", "eve"])
        self.assertEqual(web.asked_reels(), ["Shared"], "the reel was stored from the first profile and read again")

    def test_IG2_a_reel_on_two_profiles_is_read_once_with_three_workers(self):
        people = [f"m{i}" for i in range(6)]
        posts = {f"Both_{i}": post(people[i], co=[people[(i + 1) % 6], people[(i + 2) % 6]], views=None if i % 3 == 0 else 100 + i)
                 for i in range(6)}
        for workers in (1, 3):
            for slow in (0.0, 0.004):
                web = Web(posts, slow=slow)
                with store() as db:
                    report = collect(db, web, people, workers=workers)
                    self.assertEqual(Counter(web.asked_reels()), Counter(list(posts)), (workers, slow))
                    self.assertEqual((report["stored"], report["no_views"], len(rows(db))), (4, 2, 4), report)

    def test_IG3_a_page_without_content_is_marked_only_when_the_round_goes_on(self):
        for state in ("private", "missing", "login"):
            for refused in (False, True):
                web = Web({"Reel1": post("ana")}, {"shut": state, "last": "public"},
                          refuse_url={profile_url("last"): 429} if refused else None)
                with store() as db:
                    report = collect(db, web, ["ana", "shut", "last"])
                    self.assertEqual(set(marks(db)), {"ana"} if refused else {"ana", "shut", "last"}, (state, refused))
                self.assertEqual(report["profiles"], 1 if refused else 2, report)
                self.assertTrue(line_for(report, "shut"), report)
                self.assertEqual(said_stopped(report), refused, report)

    def test_IG3_a_refused_reel_on_two_profiles_leaves_both_unmarked(self):
        for attempt in range(10):  # which of the two profiles gets to the reel first is up to the threads
            web = Web({"Shared": post("ana", co=["eve"])}, slow=0.001 * (attempt % 3),
                      refuse_url={reel_url("Shared"): 429})
            with store() as db:
                report = collect(db, web, ["ana", "eve"], workers=3)
                read = marks(db)
            self.assertEqual(web.asked_reels(), ["Shared"], attempt)
            self.assertEqual((read, report["profiles"]), ({}, 0), (attempt, report))
            self.assertTrue(said_stopped(report), report)

    def test_IG2_a_worker_in_its_pause_asks_nothing_after_a_refusal(self):
        """Two workers have their answer at once and are pausing when the third is refused a moment later."""
        people = [f"p{i}" for i in range(6)]
        posts = {f"Wait_{i}_{n}": post(h) for i, h in enumerate(people) for n in range(3)}
        web = Web(posts, refuse_url={profile_url("p0"): 429})

        def get(url):
            if url == profile_url("p0"):
                time.sleep(0.06)
            return web.get(url)

        with store() as db:
            report = F.collect(db, people, get=get, pause=0.25, workers=3, now_ts=NOW)
        refusal = web.calls.index(profile_url("p0"))
        at = web.events.index(("answer", refusal))
        self.assertGreaterEqual(sum(kind == "answer" for kind, _ in web.events[:at]), 2, "nobody was pausing yet")
        self.assertEqual([web.calls[n] for kind, n in web.events[at:] if kind == "ask"], [])
        self.assertTrue(said_stopped(report), report)

    def test_IG3_the_eighth_empty_page_has_its_line_too(self):
        handles = [f"h{i:02d}" for i in range(9)]
        web = Web(states={h: "login" for h in handles})
        with store() as db:
            report = collect(db, web, handles)
        self.assertEqual(web.asked_profiles(), handles[:8])
        self.assertEqual([h for h in handles[:8] if not line_for(report, h)], [], report["failures"])

    def test_IG3_a_profile_stopped_between_its_reels_is_not_marked(self):
        posts = {"Bob_1": post("bob"), **{f"Ana_{i}": post("ana", date=NOW - DAY - i) for i in range(4)}}
        for workers in (1, 3):
            for i in range(4):  # each of her reels in turn is the refused one, the last one included
                web = Web(posts, slow=0.002, refuse_url={reel_url(f"Ana_{i}"): 429})
                with store() as db:
                    report = collect(db, web, ["bob", "ana"], workers=workers)
                    read = marks(db)
                self.assertIn(f"Ana_{i}", web.asked_reels())
                self.assertNotIn("ana", read, (workers, i))
                self.assertEqual(report["profiles"], len(read), report)
                self.assertTrue(said_stopped(report), report)
                if workers == 1:
                    self.assertEqual((set(read), report["profiles"]), ({"bob"}, 1), i)

    def test_IG6_a_post_without_a_date_is_counted_nowhere(self):
        undated = {"Nod_1": post("ana", date=None), "Nod_2": post("ana", date=None, views=None),
                   "Nod_3": post("ana", date=None, views=0), "Nod_4": post("ana", date=None, video=False)}
        with store() as db:
            report = collect(db, Web(undated), ["ana"])
            self.assertEqual(rows(db), {})
        self.assertEqual({k: report[k] for k in ("profiles", "stored", "new", "no_views", "too_old_or_undated")},
                         {"profiles": 1, "stored": 0, "new": 0, "no_views": 0, "too_old_or_undated": 0}, report)

    def test_IG2_a_reel_that_a_paid_source_stored_is_fresh_too(self):
        web = Web({"Reel1": post("ana", views=500)})
        with store() as db:
            paid(db, "Reel1", "ana", 9000, NOW - 5 * HOUR)
            collect(db, web, ["ana"])
            self.assertEqual(web.asked_reels(), [])
            self.assertEqual(rows(db)["Reel1"]["counts"], [9000])
            self.assertNotIn("free_views", rows(db)["Reel1"]["extra"])

    def test_IG2_at_most_300_profiles_each_handle_once(self):
        for unique in (299, 300, 301, 450):
            handles = [f"p{i:03d}" for i in range(unique)]
            web = Web(states={h: "public" for h in handles})
            with store() as db:
                report = collect(db, web, handles[:5] + handles + handles[:40], workers=3)
                asked = web.asked_profiles()
                self.assertEqual(len(asked), len(set(asked)), "a handle was read twice")
                self.assertEqual(len(asked), min(unique, 300))
                self.assertEqual(report["profiles"], min(unique, 300))
                self.assertEqual(len(marks(db)), min(unique, 300))

    def test_IG2_eight_empty_pages_in_a_row(self):
        def run(pattern):
            handles = [f"h{i:02d}" for i in range(len(pattern))]
            web = Web(states={h: "public" if c == "g" else "login" for h, c in zip(handles, pattern)})
            with store() as db:
                report = collect(db, web, handles)
            return len(web.calls), report["failures"]

        for pattern, calls, stopped in (("e" * 7 + "g" + "e" * 7 + "g", 16, False), ("e" * 8 + "gg", 8, True),
                                        ("g" + "e" * 9, 9, True), ("e" * 7 + "g", 8, False)):
            got, failures = run(pattern)
            self.assertEqual(got, calls, pattern)
            self.assertEqual(any("stop" in f.lower() for f in failures), stopped, (pattern, failures))

    def test_IG2_each_refusal_stops_and_keeps_what_was_stored(self):
        for status in (401, 403, 429):
            web = Web({"Reel1": post("ana"), "Reel2": post("ben")})
            with store() as db:
                collect(db, web, ["ana", "ben"])
                before = rows(db)
                again = Web(web.posts, refuse_at={0: status})
                report = collect(db, again, ["ana", "ben", "cy"], now_ts=NOW + 30 * HOUR)
                self.assertEqual(len(again.calls), 1, status)
                self.assertTrue(any("stop" in f.lower() for f in report["failures"]), report["failures"])
                self.assertEqual(rows(db), before)
                self.assertEqual(set(marks(db).values()), {NOW}, "a profile of the stopped round is marked")

    def test_IG2_one_server_error_does_not_stop(self):
        web = Web({"Reel1": post("ana"), "Reel2": post("ben")}, refuse_at={0: 500})
        with store() as db:
            report = collect(db, web, ["ana", "ben"])
            self.assertEqual(set(web.asked_profiles()), {"ana", "ben"})
            self.assertFalse(any("stop" in f.lower() for f in report["failures"]), report)
            self.assertEqual(set(rows(db)), {"Reel2"})


class Bounded(unittest.TestCase):
    def test_IG2_nothing_new_after_a_refusal(self):
        met = Counter()

        @prop(600)
        @given(world=worlds(), kind=st.sampled_from(("reel", "profile", "reel", "profile", "past")), pick=st.integers(0, 40),
               status=st.sampled_from((401, 403, 429)), workers=st.sampled_from((1, 1, 3)), before=st.booleans())
        def check(world, kind, pick, status, workers, before):
            posts, states = world
            states = dict(states, **{h: "public" for h in OWNERS})

            def start(db):
                if before:
                    collect(db, Web(posts, states), list(states), now_ts=NOW - 30 * HOUR)

            with store() as db:  # the same round with nothing refused: which pages are there to refuse
                start(db)
                dry = Web(posts, states)
                collect(db, dry, list(states))
            wanted = [i for i, u in enumerate(dry.calls) if kind != "past" and ("/reel/" in u) == (kind == "reel")]
            where = wanted[pick % len(wanted)] if wanted else len(dry.calls) + pick
            with store() as db:
                start(db)
                had = rows(db)
                web = Web(posts, states, refuse_at={where: status}, slow=0.002 if workers > 1 else 0)
                report = collect(db, web, list(states), workers=workers)
                have, read = rows(db), marks(db)
            for code, r in had.items():
                self.assertEqual(have[code]["counts"][:len(r["counts"])], r["counts"], "a stored count was lost")
            refused = len(web.calls) > where
            said = any("stop" in f.lower() for f in report["failures"])
            self.assertEqual(said, refused, (web.calls, report["failures"]))
            if refused:
                after = web.events[web.events.index(("answer", where)):]
                late = [e for e in after if e[0] == "ask"]
                self.assertLessEqual(len(late), workers - 1, "a page was asked for after the refusal")
                met["refused"] += 1
                met["refused on a reel"] += "/reel/" in web.calls[where]
                met["refused on a profile"] += "/reel/" not in web.calls[where]
            good = {u for u, _, content in web.answers if content}
            reels = {re.search(r"/reel/([^/]+)/", u).group(1) for u in good if "/reel/" in u}
            for h, at in read.items():
                if at != NOW:
                    continue
                self.assertIn(h, web.asked_profiles(), "IG3: marked but never asked")
                if states[h] != "public":
                    continue
                self.assertIn(f"https://www.instagram.com/{h}/embed/", good, "IG3: marked but its page was refused")
                due = {c for c in web.listing(h) if web.posts[c]["video"] and web.posts[c]["date"] is not None
                       and NOW - web.posts[c]["date"] <= window(None)}
                self.assertEqual(due - reels, set(), f"IG3: {h} is marked and not all of its reels were read")
                met["marked in a stopped round"] += refused
            met["not refused"] += not refused
            self.assertEqual(report["profiles"], sum(at == NOW and states[h] == "public" for h, at in read.items()), report)
            if refused:
                self.assertEqual([h for h, at in read.items() if at == NOW and states[h] != "public"], [],
                                 "IG3: a page without content is marked in a stopped round")
            met["unmarked"] += refused and any(read.get(h) != NOW for h in states)

            met["refused on a shared reel, several workers"] += (
                refused and workers > 1 and "/reel/" in web.calls[where]
                and any(web.calls[where] == reel_url(c) and len({p["owner"], *p["co"]} & set(states)) > 1 for c, p in posts.items()))

        check()
        for name in ("refused on a shared reel, several workers", "not refused", "refused", "refused on a reel", "refused on a profile", "marked in a stopped round", "unmarked"):
            self.assertGreater(met[name], 0, f"{name} never happened: {met}")

    def test_IG2_eight_in_a_row_on_any_order_of_pages(self):
        met = Counter()
        runs = st.lists(st.tuples(st.sampled_from((1, 2, 6, 7, 8, 9)), st.booleans()), min_size=1, max_size=4)

        @prop(60)
        @given(runs=runs, empty=st.sampled_from(("login", "missing")))
        def check(runs, empty):
            flags = [good for n, good in runs for _ in range(n)]
            handles = [f"h{i:02d}" for i in range(len(flags))]
            web = Web(states={h: "public" if g else empty for h, g in zip(handles, flags)})
            with store() as db:
                report = collect(db, web, handles)
                read = marks(db)
            streak, stop = 0, None
            for i, (_, _, content) in enumerate(web.answers):
                streak = 0 if content else streak + 1
                if streak == 8:
                    stop = i
                    break
            if stop is None:
                self.assertEqual(sorted(web.asked_profiles()), handles)
                met["no stop"] += 1
                met["seven in a row"] += any(n == 7 and not g for n, g in runs)
            else:
                self.assertEqual(len(web.calls), stop + 1, "a page was asked for after 8 empty ones")
                met["stop"] += 1
                for h in handles:
                    if h not in web.asked_profiles():
                        self.assertNotIn(h, read)
            self.assertEqual(any("stop" in f.lower() for f in report["failures"]), stop is not None, report["failures"])

        check()
        self.assertTrue(met["stop"] and met["no stop"] and met["seven in a row"], met)

    def test_IG3_who_is_marked_and_counted(self):
        met = Counter()
        states = st.lists(st.sampled_from(("public", "public", "private", "missing", "login")), min_size=1, max_size=14)

        @prop(60)
        @given(states=st.one_of(states, states.map(lambda x: x + ["login"] * 8 + ["public"])),
               kind=st.sampled_from((None, "reel", "profile")), pick=st.integers(0, 40), workers=st.sampled_from((1, 3)))
        def check(states, kind, pick, workers):
            people = {f"h{i:02d}": state for i, state in enumerate(states)}
            posts = {f"Own_{h}_{n}": post(h, views=100 + n) for h, state in people.items() if state == "public" for n in range(2)}
            # the refused page is one of this world's own reels or profile pages, so that both are surely met
            pages = [reel_url(c) for c in posts] if kind == "reel" else [profile_url(h) for h in people] if kind else []
            web = Web(posts, people, slow=0.001 if workers > 1 else 0,
                      refuse_url={pages[pick % len(pages)]: 403} if pages else None)
            with store() as db:
                report = collect(db, web, list(people), workers=workers)
                read = marks(db)
            stopped = said_stopped(report)
            content = {u for u, _, ok in web.answers if ok}
            asked = {u for u, _, _ in web.answers}
            finished = {h for h, state in people.items() if state == "public" and profile_url(h) in content
                        and all(reel_url(f"Own_{h}_{n}") in content for n in range(2))}
            empty = {h for h, state in people.items() if state != "public" and profile_url(h) in asked}
            self.assertEqual(report["profiles"], len(finished), (report, finished))
            self.assertEqual(set(read), finished if stopped else finished | empty, (people, stopped, report))
            streak, eighth = 0, None  # the page that stopped the round has its own test
            for url, _, ok in web.answers:
                streak = 0 if ok else streak + 1
                if streak == 8:
                    eighth = url
                    break
            for h in empty:
                if (profile_url(h), 200, False) in web.answers and profile_url(h) != eighth:
                    self.assertTrue(line_for(report, h), f"IG3: no line for {h}: {report}")
            met["stopped"] += stopped
            met["went on"] += not stopped
            met["empty page, stopped"] += stopped and bool(empty)
            met["empty page, went on"] += not stopped and bool(empty)
            met["stopped by empty pages"] += stopped and all(status == 200 for _, status, _ in web.answers)
            met["profile cut between its reels"] += any(
                profile_url(h) in content and h not in finished for h, state in people.items() if state == "public")

        check()
        for name in ("stopped", "went on", "empty page, stopped", "empty page, went on", "stopped by empty pages",
                     "profile cut between its reels"):
            self.assertGreater(met[name], 0, f"{name} never happened: {met}")

    def test_IG2_at_most_workers_pages_at_once(self):
        seen = set()

        @prop(8)
        @given(workers=st.integers(1, 5), people=st.integers(6, 12))
        def check(workers, people):
            posts = {f"Wide_{i}": post(f"m{i % people}", views=10 + i) for i in range(2 * people)}
            web = Web(posts, slow=0.004)
            with store() as db:
                collect(db, web, list(web.states), workers=workers)
                self.assertEqual(len(rows(db)), len(posts))
            self.assertLessEqual(web.most, workers)
            seen.add(web.most)

        check()
        self.assertGreater(max(seen), 1, "the pages were never read side by side, so the bound was not tried")


JUNK = st.recursive(
    st.one_of(st.none(), st.booleans(), st.integers(-10**20, 10**20), st.floats(), st.text(max_size=6),
              st.sampled_from(("", "a/b", "../../x", "https://evil.example/", "x?y=1#z", "@q", "GraphVideo"))),
    lambda kids: st.one_of(st.lists(kids, max_size=3), st.dictionaries(st.text(max_size=4), kids, max_size=3)), max_leaves=6)
PATHS = (("context",), ("context", "followers_count"), ("context", "graphql_media"), ("context", "username"),
         ("context", "graphql_media", 0), ("context", "graphql_media", 0, "shortcode_media"),
         *(("context", "graphql_media", 0, "shortcode_media", k) for k in (
             "shortcode", "__typename", "is_video", "taken_at_timestamp", "edge_liked_by", "edge_media_to_caption",
             "coauthor_producers", "owner", "display_url")),
         ("context", "graphql_media", 0, "shortcode_media", "owner", "username"),
         ("context", "graphql_media", 0, "shortcode_media", "coauthor_producers", 0),
         ("context", "graphql_media", 0, "shortcode_media", "edge_media_to_caption", "edges"),
         ("gql_data",), ("gql_data", "shortcode_media"),
         *(("gql_data", "shortcode_media", k) for k in (
             "video_view_count", "video_duration", "video_url", "edge_liked_by", "clips_music_attribution_info",
             "taken_at_timestamp")),
         ("gql_data", "shortcode_media", "clips_music_attribution_info", "artist_name"))


def spoil(doc, path, value):
    at = doc
    for key in path[:-1]:
        try:
            at = at[key]
        except (KeyError, IndexError, TypeError):
            return
    try:
        at[path[-1]] = value
    except (IndexError, TypeError):
        pass


class Junk(unittest.TestCase):
    def test_IG6_parsers_never_raise(self):
        @prop(250)
        @given(whole=JUNK, path=st.sampled_from(PATHS), value=JUNK, text=st.text(max_size=80), cut=st.integers(0, 600))
        def check(whole, path, value, text, cut):
            web = Web({"Cab12": post("ana", co=["bo"])})
            pages = [text, '"contextJSON":' + text, page(whole), page({"context": whole}), page({"gql_data": whole}),
                     '<script>{"contextJSON":' + json.dumps(whole) + "}</script>", page({})[:cut]]
            for url in ("https://www.instagram.com/ana/embed/", "https://www.instagram.com/reel/Cab12/embed/captioned/"):
                good = web.render(url)[1]
                pages.append(good[:cut])
                inner = json.loads(json.JSONDecoder().raw_decode(good, good.index('"contextJSON":') + 14)[0])
                spoil(inner, path, value)
                pages.append(page(inner))
            for html in pages:
                got = F.parse_profile(html)
                self.assertTrue(got is None or (len(got) == 2 and isinstance(got[1], list)), got)
                reel = F.parse_reel(html)
                self.assertTrue(reel is None or isinstance(reel, dict), reel)
            for html in (text, LOGIN):
                self.assertIsNone(F.parse_profile(html))
                self.assertIsNone(F.parse_reel(html))

        check()

    def test_IG6_a_page_with_an_empty_document_has_no_data(self):
        self.assertIsNone(F.parse_reel(page({})))
        self.assertIsNone(F.parse_profile(page({})))

    def test_IG1_IG6_junk_pages_keep_to_the_address_and_the_rules(self):
        met = Counter()

        @prop(150)
        @given(path=st.sampled_from(PATHS), value=JUNK, handles=st.lists(st.one_of(
            st.sampled_from(("ana", "bo", "cy.d")), st.sampled_from(("a/../b", "https://evil.example", "x?y", "", "a b", "@ana"))),
            min_size=1, max_size=5))
        def check(path, value, handles):
            web = Web({"Cab12": post("ana", co=["bo"], views=800), "Dd_-3": post("cy.d", views=90_000)})

            def get(url):
                status, html = web.get(url)
                if "contextJSON" in html:
                    inner = json.loads(json.JSONDecoder().raw_decode(html, html.index('"contextJSON":') + 14)[0])
                    spoil(inner, path, value)
                    html = page(inner)
                return status, html

            with store() as db, mock.patch.dict(os.environ, {"APIFY_TOKEN": "sentinel", "PUBLIK_API_KEY": "sentinel"}):
                F.collect(db, handles, get=get, pause=0, workers=2, now_ts=NOW)
                got = rows(db)
                counts = db.execute("SELECT views FROM snapshots").fetchall()
                dates = db.execute("SELECT published_at FROM items").fetchall()
            for url in web.calls:
                self.assertRegex(url, ADDRESS.pattern + r"\Z", "IG1: a different address was asked for")
                self.assertNotIn("/../", url)
            for v, in counts:
                self.assertTrue(v is not None and v > 0, f"IG6: stored the count {v!r} for {path}={value!r}")
            for d, in dates:
                self.assertTrue(isinstance(d, (int, float)) and 0 <= NOW - d <= 14 * DAY or d > NOW,
                                f"IG6: stored the date {d!r} for {path}={value!r}")
            met["spoiled and stored"] += bool(got)
            met["asked"] += bool(web.calls)
            met["bad handle"] += any(not re.fullmatch(r"[A-Za-z0-9._]+", h) for h in handles)

        check()
        self.assertTrue(all(met[k] for k in ("spoiled and stored", "asked", "bad handle")), met)


class Transport(unittest.TestCase):
    """The real fetch and the command, with the web put in place of urllib."""

    def setUp(self):
        self.seen = []

    @contextlib.contextmanager
    def net(self, web):
        seen = self.seen

        def opened(opener, request, data=None, *a, **k):
            if isinstance(request, str):
                request = urllib.request.Request(request, data)
            seen.append((request.full_url, {**request.headers, **request.unredirected_hdrs, **dict(opener.addheaders)},
                         request.data))
            status, html = web.get(request.full_url)
            if status != 200:
                raise urllib.error.HTTPError(request.full_url, status, "no", Message(), io.BytesIO(b"no"))
            return urllib.response.addinfourl(io.BytesIO(html.encode()), Message(), request.full_url, 200)

        with mock.patch.object(urllib.request.OpenerDirector, "open", opened):
            yield

    def check_requests(self):
        self.assertTrue(self.seen)
        for url, headers, data in self.seen:
            self.assertRegex(url, ADDRESS.pattern + r"\Z")
            self.assertIsNone(data)
            self.assertFalse({h.lower() for h in headers} & {"cookie", "authorization", "x-api-key", "x-ig-app-id"}, headers)
            self.assertNotIn("sentinel", url + repr(headers))

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                return F.cli(list(argv))
            except SystemExit as e:
                return e.code

    @contextlib.contextmanager
    def home(self):
        keys = {"APIFY_TOKEN": "sentinel", "PUBLIK_API_KEY": "sentinel", "SEARCH_API_KEY": "sentinel"}
        with tempfile.TemporaryDirectory() as td, mock.patch.object(D, "DB_PATH", os.path.join(td, "s.sqlite")), \
                mock.patch.dict(os.environ, keys), mock.patch.object(time, "sleep", lambda s: None):
            yield

    def stored(self):
        db = D.connect()
        try:
            return rows(db), marks(db)
        finally:
            db.close()

    def test_IG1_the_real_fetch_sends_no_login(self):
        web = Web({"Reel1": post("ana")})
        with self.net(web), self.home():
            status, html = F.fetch("https://www.instagram.com/ana/embed/")
            self.assertEqual(status, 200)
            self.assertIsNotNone(F.parse_profile(html))
        self.check_requests()

    def test_IG1_command_reads_named_accounts_for_free(self):
        now = int(time.time())
        web = Web({"Reel1": post("ana", date=now - 5 * DAY), "Reel2": post("ben", date=now - DAY)})
        with self.net(web), self.home():
            self.assertEqual(self.cli("--accounts", "ana,ben", "--days", "3"), 0)
            got, read = self.stored()
        self.assertEqual((set(got), set(read)), ({"Reel2"}, {"ana", "ben"}))
        self.check_requests()

    def test_IG3_command_without_accounts_takes_whose_turn_it_is(self):
        now = int(time.time())
        web = Web({"Reel1": post("ana", date=now - DAY, views=10), "Reel2": post("ben", date=now - DAY, views=90)})
        with self.net(web), self.home():
            db = D.connect()
            paid(db, "Reel1", "ana", 10, now - 30 * HOUR, now - DAY)
            paid(db, "Reel2", "ben", 90, now - 30 * HOUR, now - DAY)
            db.close()
            self.assertEqual(self.cli("--limit", "1"), 0)
        self.assertEqual(web.asked_profiles(), ["ben"])
        self.check_requests()

    def test_IG3_command_ends_with_0_iff_a_profile_was_counted(self):
        now = int(time.time())
        for states, refused, names, code in (
                ({"ana": "login", "ben": "private"}, None, "ana,ben", 1),
                ({"ana": "missing"}, None, "ana", 1),
                ({"ana": "login", "ben": "public"}, None, "ana,ben", 0),
                ({"ana": "public", "ben": "public"}, "ben", "ana,ben", 0),  # one finished before the stop
                ({"ana": "login", "ben": "public"}, "ben", "ana,ben", 1),
                ({"cy": "public"}, "reel", "cy", 1)):  # stopped between the page and its reel
            posts = {"Reel1": post("cy", date=now - DAY)} if "cy" in states else {}
            url = reel_url("Reel1") if refused == "reel" else profile_url(refused)
            with self.net(Web(posts, states, refuse_url={url: 429})), self.home():
                self.assertEqual(self.cli("--accounts", names), code, (states, refused))

    def test_IG2_command_exit_codes(self):
        with self.net(Web(states={"ana": "public"}, refuse_at={0: 429})), self.home():
            self.assertEqual(self.cli("--accounts", "ana"), 1, "no profile was reached")
        with self.net(Web(states={"ana": "public"})), self.home():
            self.assertEqual(self.cli("--accounts", "ana", "--limit", "300"), 0)
            self.assertEqual(self.cli("--accounts", "ana", "--limit", "1"), 0)
            asked = len(self.seen)
            for bad in (("--limit", "0"), ("--limit", "301"), ("--limit", "-1"), ("--limit", "many"), ("--days", "0"),
                        ("--days", "-2"), ("--days", "soon"), ("--nonsense",)):
                self.assertEqual(self.cli("--accounts", "ana", *bad), 2, bad)
            self.assertEqual(len(self.seen), asked, "a wrong argument still read pages")


# ---- IG3: whose turn

@st.composite
def turns(draw):
    posts = {}
    for i in range(draw(st.integers(1, 9))):
        owner = draw(st.sampled_from(("ana", "ben", "cy", "dee")))
        co = draw(st.sampled_from(((), ("eve",), ("fay",), ("eve", "gus"), ("ben",))))
        posts[f"Turn_{i}"] = post(owner, co=[c for c in co if c != owner],
                              views=draw(st.sampled_from((100, 100, 49_999, 50_000, 50_000, 80_000, 900_000))))
    paid_counts = draw(st.dictionaries(st.sampled_from(sorted(posts)), st.sampled_from((10, 49_999, 50_000, 120_000)), max_size=4))
    reads = draw(st.dictionaries(st.sampled_from(("ana", "ben", "cy", "dee", "eve", "fay", "gus", "stranger")),
                                 st.sampled_from((NOW - 3 * DAY, NOW - DAY, NOW)), max_size=6))
    return posts, paid_counts, reads


class WhoseTurn(unittest.TestCase):
    def test_IG3_order_and_members(self):
        met = Counter()

        @prop(100)
        @given(turn=turns(), limit=st.integers(0, 9))
        # ben's own reel has 100 views; the 49,999 of the reel he only helped on does not count for him, so cy comes first
        @example(turn=({"Turn_a": post("ben", views=100), "Turn_b": post("ana", co=["ben"], views=49_999),
                        "Turn_c": post("cy", views=500)}, {}, {}), limit=9)
        def check(turn, limit):
            posts, paid_counts, reads = turn
            with store() as db:
                # six posts a page: give every reel its own round so that each one is read
                for code, p in posts.items():
                    one = Web({code: p})
                    collect(db, one, [p["owner"]])
                for code, views in paid_counts.items():
                    paid(db, code, posts[code]["owner"], views, NOW + 60)
                D.upsert_item(db, 1, {"id": "tiktok:1", "kind": "video", "platform": "tiktok", "url": "u", "author": "tiktoker",
                                      "metrics": {"views": 10**7}})
                db.execute("DELETE FROM instagram_reads")
                db.executemany("INSERT INTO instagram_reads VALUES(?,?)", list(reads.items()))
                db.commit()
                got = F.creators(db, limit)
            top, low = {}, {}  # k: the videos the handle made or qualifies with
            for code, p in posts.items():
                k = max(p["views"], paid_counts.get(code, 0))
                top[p["owner"]] = max(top.get(p["owner"], 0), k)
                for h in p["co"]:
                    if k >= 50_000:
                        top[h] = max(top.get(h, 0), k)
                        met["co-author at exactly 50000"] += k == 50_000
                    else:
                        low[h] = max(low.get(h, 0), k)
                        met["co-author below the line"] += k == 49_999
                met["a later lower count"] += paid_counts.get(code, 10**9) < p["views"]
            met["a low co-authored video counts for nothing"] += any(low[h] > top[h] for h in low if h in top)
            want = sorted(top, key=lambda h: (h in reads, reads.get(h, 0), -top[h], h))
            self.assertEqual(got, want[:limit], (top, reads))
            met["cut by the limit"] += len(want) > limit
            met["tie on k"] += any(a != b and top[a] == top[b] and reads.get(a) == reads.get(b) for a in top for b in top)
            met["co-author only"] += any(h in ("eve", "fay", "gus") for h in want)

        check()
        for name in ("co-author at exactly 50000", "co-author below the line", "a later lower count", "cut by the limit",
                     "tie on k", "co-author only", "a low co-authored video counts for nothing"):
            self.assertGreater(met[name], 0, f"{name} never happened: {met}")

    def test_IG3_marks_and_order_after_rounds(self):
        web = Web({"Reel_A": post("ana", views=10), "Reel_B": post("ben", views=70_000, co=["eve"]), "Reel_C": post("cy", views=500)},
                  {"nothing": "public"})
        with store() as db:
            collect(db, web, ["ana"], now_ts=NOW - DAY)
            collect(db, web, ["ben", "nothing"])
            self.assertEqual(marks(db), {"ana": NOW - DAY, "ben": NOW, "nothing": NOW})
            paid(db, "Reel_C", "cy", 500, NOW)
            self.assertEqual(F.creators(db, 10), ["eve", "cy", "ana", "ben"])


# ---- IG4: the hit line

Z_M = st.sampled_from((50_000, 50_001, 80_000))


def film(iid, author, views, free, *, platform="instagram", key="a", original=True, age=2.0):
    return {"id": iid, "platform": platform, "url": f"https://www.instagram.com/reel/{iid}/", "author": author,
            "title": "My week", "text": "", "visual": "talking head", "views": views, "likes": 3, "author_followers": 9000,
            "duration": 30.0, "extra": {} if free is None else {"free_views": free}, "published_at": NOW - int(age * DAY),
            "structure": {"key": key, "name": f"Format {key}", "hook": "Show both plates", "on_screen": "One table",
                          "beats": ["Show one", "Show two"], "payoff": "Named", "test": "Two are compared"},
            "desc": {"visual": "talking head", "is_original_creator": original, "_frames": 4}}


def undecided(it, m):
    x = it["views"]
    return it["extra"].get("free_views") == x and x < m <= 4 * x


def creator_rate(rows_, m):
    by = {}
    for it in rows_:
        by.setdefault((it["platform"], it["author"]), []).append(it["views"] >= m)
    return sum(sum(v) / len(v) for v in by.values()) / len(by)


@st.composite
def pools(draw):
    m = draw(Z_M)
    quarter = -(-m // 4)
    near = st.sampled_from((quarter - 1, quarter, quarter + 1, m // 4, m - 1, m, m + 1, 10, 3 * m))
    out = []
    for i in range(draw(st.integers(1, 28))):
        platform = draw(st.sampled_from(("instagram",) * 3 + ("tiktok",)))
        x = draw(st.one_of(near, st.integers(1, 200_000)))
        free = None
        if platform == "instagram":
            free = draw(st.sampled_from((x, x, x, None, x - 1)))
        original = draw(st.sampled_from((True, True, True, False)))
        out.append(film(f"ig{i}_{draw(st.integers(0, 999))}", draw(st.sampled_from(("u", "v", "w", "x", "y", "z"))), x, free,
                        platform=platform, key=draw(st.sampled_from(("a", "a", "b"))) if original else "",
                        original=original, age=draw(st.floats(0.1, 13))))
    return m, out


class HitLine(unittest.TestCase):
    def test_IG4_a_count_that_is_only_a_floor(self):
        met = Counter()

        @prop(120)
        @given(pool=pools())
        def check(pool):
            m, items = pool
            plain = [dict(it, extra={}) for it in items]
            sample = evidence.fair_sample(items, NOW)
            self.assertEqual(sample, evidence.fair_sample(plain, NOW), "IG4: F(V) depends on the kind of count")
            doc = formats.discover_formats(items, now_ts=NOW, min_views=m)
            inside = [it for it in items if it["id"] in sample]
            checked = [it for it in inside if not undecided(it, m)]
            for p in {it["platform"] for it in inside}:
                mine = [it for it in inside if it["platform"] == p]
                read = [it for it in checked if it["platform"] == p]
                self.assertAlmostEqual(doc["coverage"][p], len(read) / len(mine), delta=0.00051, msg=f"coverage m={m} {items}")
                own = [it for it in read if it["desc"]["is_original_creator"]]
                self.assertEqual(p in doc["ordinary_hit_rate"], bool(own), (p, doc["ordinary_hit_rate"], own))
                if own:
                    self.assertAlmostEqual(doc["ordinary_hit_rate"][p], creator_rate(own, m), delta=0.000051)
            by_id = {it["id"]: it for it in items}
            for f in doc["formats"]:
                ids = [e["id"] for e in f["examples"]]
                self.assertLessEqual(set(ids), {it["id"] for it in checked if it["views"] >= m})
                key, = {by_id[i]["structure"]["key"] for i in ids}
                mine = [it for it in checked if it["structure"]["key"] == key]
                self.assertEqual((f["evidence"]["checked"], f["evidence"]["hits"]),
                                 (len(mine), sum(it["views"] >= m for it in mine)), (key, m))
                met["format shown"] += 1
                met["format shown beside an undecided video"] += any(undecided(it, m) and it["structure"]["key"] == key for it in inside)
            for it in inside:
                x, floor = it["views"], it["extra"].get("free_views") == it["views"]
                met["x = m/4"] += floor and 4 * x == m
                met["x = m"] += floor and x == m
                met["just under m/4"] += floor and 0 < m - 4 * x <= 4
            met["undecided"] += any(undecided(it, m) for it in inside)
            met["more than five of one creator"] += len(sample) < len(items)

        check()
        for name in ("x = m/4", "x = m", "just under m/4", "undecided", "format shown",
                     "format shown beside an undecided video", "more than five of one creator"):
            self.assertGreater(met[name], 0, f"{name} never happened: {met}")

    def test_IG4_the_edges_through_the_store(self):
        """One creator, four reels read from free pages, then a paid source counts the one at m/4 again."""
        def rate(counts, paid_count=None):
            posts = {f"Edge_{i}": post("ana", views=v, date=NOW - (i + 1) * DAY) for i, v in enumerate(counts)}
            with store() as db:
                collect(db, Web(posts), ["ana"])
                if paid_count:
                    paid(db, "Edge_0", "ana", paid_count, NOW + 60)
                for code in posts:
                    db.execute("INSERT INTO descriptions VALUES(?,?,?,?,?)", (
                        f"ig:{code}", json.dumps({"visual": "talking head", "is_original_creator": True}), "m", 4, NOW))
                db.commit()
                doc = formats.discover_formats(formats.load_items_from_db(db), now_ts=NOW + 120)
            return doc["coverage"]["instagram"], doc["ordinary_hit_rate"].get("instagram")

        counts = (12_500, 12_499, 49_999, 50_000)
        self.assertEqual(rate(counts), (0.5, 0.5))  # 12499 misses, 50000 hits, the two between are not checked
        self.assertEqual(rate(counts, 13_000), (0.75, 0.3333))
        self.assertEqual(rate(counts, 12_500), (0.5, 0.5))  # the same count from a paid source stays "at least"


# ---- IG5: like with like

@st.composite
def channels(draw):
    out = []
    for who in ("ana", "ben"):
        for basis, scale in (("floor", 1), ("plain", draw(st.sampled_from((1, 40))))):
            for _ in range(draw(st.one_of(st.integers(0, 7), st.sampled_from((4, 5, 6))))):
                x = draw(st.one_of(st.integers(1, 40), st.integers(100, 100_000))) * scale
                free = x if basis == "floor" else draw(st.sampled_from((None, max(1, x // 3))))
                out.append((who, x, free))
    return draw(st.permutations(out))


class LikeWithLike(unittest.TestCase):
    def test_IG5_usual_views_of_one_basis(self):
        met = Counter()

        @prop(60)
        @given(reels=channels())
        def check(reels):
            assume(reels)
            with store() as db:
                for i, (who, x, free) in enumerate(reels):
                    D.upsert_item(db, 1, {
                        "id": f"ig:L{i}", "kind": "video", "platform": "instagram", "url": f"https://www.instagram.com/reel/L{i}/",
                        "title": "20 min home workout", "text": "workout routine", "author": who, "published_at": NOW - (i + 1) * HOUR,
                        "fetched_at": NOW, "metrics": {"views": x}, "extra": {} if free is None else {"free_views": free}})
                db.commit()
                with mock.patch("time.time", return_value=float(NOW)):
                    measure.videos(db, 1)
                parts = {r["item_id"]: json.loads(r["parts"]) for r in db.execute("SELECT * FROM scores")}
                loaded = {it["id"]: it for it in formats.load_items_from_db(db)}
            for i, (who, x, free) in enumerate(reels):
                floor = free == x
                same = [(j, v) for j, (w, v, f) in enumerate(reels) if w == who and (f == v) == floor]
                other = [v for w, v, f in reels if w == who and (f == v) != floor]
                got, p = loaded[f"ig:L{i}"]["numbers"].get("outlier"), parts[f"ig:L{i}"]
                why = f"{who} x={x} floor={floor} same={[v for _, v in same]} other={other} parts={p}"
                if len(same) >= 5:
                    median = statistics.median(v for _, v in same)
                    self.assertIsNotNone(got, why)
                    self.assertAlmostEqual(got, x / max(median, 100), delta=0.001, msg=why)
                    self.assertAlmostEqual(p["baseline_median"], median, delta=0.51, msg=why)
                    self.assertEqual(p["baseline_n"], len(same), why)
                    met["floor basis" if floor else "plain basis"] += 1
                    met["beside the other basis"] += bool(other)
                else:
                    self.assertIsNone(got, why)
                    met["too few of its own basis"] += len(same) + len(other) >= 5
                kind = p.get("archetype_baseline_median")
                if kind is not None:
                    allowed = [statistics.median(v for _, v in same)]
                    if len(same) > 1:
                        allowed.append(statistics.median(v for j, v in same if j != i))
                    self.assertTrue(any(abs(kind - a) <= 0.51 for a in allowed), f"one kind of video, {why}")
                    self.assertLessEqual(p["archetype_baseline_n"], len(same), why)
                    met["one kind"] += bool(other)

        check()
        for name in ("floor basis", "plain basis", "beside the other basis", "too few of its own basis", "one kind"):
            self.assertGreater(met[name], 0, f"{name} never happened: {met}")


# ---- ES10: one platform

PLATFORMS = ("instagram", "tiktok", "youtube")


def on(platform, it):
    return dict(it, platform=platform)


SHOTS = st.lists(st.fixed_dictionaries({
    "platform": st.sampled_from(PLATFORMS), "author": st.sampled_from(("ana", "ben", "cy", "dee")),
    "age": st.one_of(st.integers(0, 2), st.integers(0, 13), st.floats(0, 25)), "views": st.one_of(st.integers(50_000, 2_000_000), st.just(49_999)),
    "visual": st.sampled_from(("talking head",) * 5 + ("screen recording or app demo", "vlog or day in the life")),
    "captions": st.sampled_from(("word_by_word", "phrase_blocks", "none")), "shot": st.one_of(st.just(2.0), st.just(2.0), st.just(2.0), st.floats(0.4, 12), st.none()),
    "seconds": st.one_of(st.just(30.0), st.just(30.0), st.floats(5, 90)), "frames": st.sampled_from((0, 6, 6, 6)),
    "scale": st.sampled_from((1, 1, 7)),
}), min_size=4, max_size=16).map(lambda rs: [shot_on(i, dict(r)) for i, r in enumerate(rs)])


def shot_on(i, r):
    """Each platform has its own size of numbers, so that a count or a median that mixes two of them shows."""
    platform, scale = r.pop("platform"), r.pop("scale")
    factor = {"instagram": 1, "tiktok": 3, "youtube": 9}[platform]
    if r["views"] >= 50_000:
        r["views"] *= factor * scale
    r["seconds"] = r["seconds"] * {"instagram": 1, "tiktok": 1.5, "youtube": 2}[platform]
    return on(platform, clip(f"s{i}", **r))


def by_id(refs):
    return sorted(refs, key=lambda r: r["id"])


class OnePlatform(unittest.TestCase):
    def test_ES10_one_platform(self):
        met = Counter()

        @prop(100)
        @given(items=SHOTS, days=st.sampled_from((3, 7, 14, 21)))
        def check(items, days):
            doc = E.build(items, now_ts=NOW, max_age_days=days)
            kept = copy.deepcopy(doc)
            self.assertEqual(E.only(doc, None), kept)
            home = {i: s["style_id"] for s in doc["styles"] for i in s["reference_ids"]}
            for p in PLATFORMS:
                part = E.only(doc, p)
                alone = E.build([it for it in items if it["platform"] == p], now_ts=NOW, max_age_days=days)
                self.assertEqual(by_id(part["references"]), by_id(r for r in doc["references"] if r["platform"] == p))
                self.assertEqual(part["styles"], alone["styles"])
                for s in part["styles"]:
                    mine = [r for r in part["references"] if r["id"] in s["reference_ids"]]
                    self.assertEqual({r["platform"] for r in mine}, {p})
                    self.assertEqual(s["creator_count"], len({r["author"] for r in mine}))
                    self.assertEqual(s["median_views"], statistics.median_low([r["views"] for r in mine]) if len(mine) % 2
                                     else s["median_views"])
                    self.assertTrue(all(m["support"] <= m["of"] == len(mine) for m in s["mechanics"]), s["mechanics"])
                for s in part["styles"]:
                    for i in s["reference_ids"]:
                        self.assertEqual(s["style_id"], home[i], "a style changed its id on one platform")
                    whole = next(x for x in doc["styles"] if x["style_id"] == s["style_id"])
                    met["a style cut to a part"] += len(s["reference_ids"]) < len(whole["reference_ids"])
                    met["proof lost on one platform"] += whole["proven"] and not s["proven"]
                met["platform without clips"] += bool(doc["references"]) and not part["references"]
            self.assertEqual(doc, kept, "only() changed its input")

        check()
        for name in ("a style cut to a part", "proof lost on one platform", "platform without clips"):
            self.assertGreater(met[name], 0, f"{name} never happened: {met}")

    def test_ES10_every_count_of_the_document_is_of_one_platform(self):
        """The counts beside the styles too: the answer for p is the document made from the clips of p alone."""
        mixed = [on("instagram", clip("a", "ana")), on("tiktok", clip("b", "ben")), on("tiktok", clip("c", "cy")),
                 on("youtube", clip("d", "dee"))]

        @prop(60)
        @given(items=SHOTS, days=st.sampled_from((3, 7, 14, 21)))
        @example(items=mixed, days=14)
        def check(items, days):
            doc = E.build(items, now_ts=NOW, max_age_days=days)
            for p in PLATFORMS:
                part = E.only(doc, p)
                alone = E.build([it for it in items if it["platform"] == p], now_ts=NOW, max_age_days=days)
                self.assertEqual({k["key"]: k["references"] for k in part["footage_types"]},
                                 {k["key"]: k["references"] for k in alone["footage_types"]}, f"clips of each footage type, {p}")
                self.assertEqual({k: part["stats"][k] for k in ("references", "styles")},
                                 {k: alone["stats"][k] for k in ("references", "styles")}, f"stats, {p}")
                self.assertEqual(set(part["stats"]), {"references", "styles"}, f"keys of stats, {p}")

        check()

    def test_ES10_how_to_edit_gives_the_numbers_of_the_asked_platform(self):
        """One edit, made on three platforms with numbers that cannot be taken for each other."""
        made = {"instagram": (2, 60_000, 20.0), "tiktok": (3, 900_000, 60.0), "youtube": (1, 300_000, 40.0)}
        items = [on(p, clip(f"{p}{i}", f"{p}{i}", views=views, seconds=seconds))
                 for p, (people, views, seconds) in made.items() for i in range(people)]
        windows = {str(d): {"formats": P.formats_doc([], days=d, now=NOW), "videos": P.pack([], days=d, now=NOW),
                            "edit_styles": E.build(items, now_ts=NOW, max_age_days=d)} for d in P.PRESETS}
        self.assertEqual(len(windows["14"]["edit_styles"]["styles"]), 1, "the clips must make one edit")
        with tempfile.TemporaryDirectory() as td, mock.patch.object(D, "DB_PATH", os.path.join(td, "s.sqlite")):
            with open(os.path.join(td, "windows.json"), "w", encoding="utf8") as fh:
                json.dump({"schema": "windows/1", "generated_at": NOW, "windows": windows}, fh)
            research = M.Research(td, lambda: NOW + 60)
            ids = set()
            for p, (people, views, seconds) in made.items():
                edit, = research.call("how_to_edit", {"footage": "talking_head_selfie", "platform": p})["edits"]
                ids.add(edit["id"])
                self.assertEqual({v["platform"] for v in edit["examples"]}, {p})
                self.assertEqual({v["views"] for v in edit["examples"]}, {views})
                why, steps = " ".join(edit["why"]), " ".join(s["do"] for s in edit["steps"])
                self.assertRegex(why, rf"\b{people} creators?\b")
                self.assertRegex(why, rf"\b{views // 1000}K median views\b")
                self.assertEqual(edit["target_seconds"], seconds, p)
                self.assertRegex(steps, rf"about {int(seconds)} seconds")
                self.assertRegex(steps, rf"about {int(seconds / 2) - 1} cuts", p)  # a change every 2 seconds
                self.assertEqual(edit["evidence"], "proven" if people > 1 else "unproven", p)
            self.assertEqual(len(ids), 1, "the same edit has one id on every platform")
            edit, = research.call("how_to_edit", {"footage": "talking_head_selfie", "platform": "all"})["edits"]
            self.assertRegex(" ".join(edit["why"]), r"\b6 creators\b")
            self.assertNotIn(edit["target_seconds"], (20.0,))

    def test_ES10_the_answer_names_platform_all(self):
        for elsewhere in ("tiktok", "youtube"):
            items = [on(elsewhere, clip("a", "ana")), on(elsewhere, clip("b", "ben")),
                     on("instagram", clip("c", "cy", visual="screen recording or app demo"))]
            windows = {str(d): {"formats": P.formats_doc([], days=d, now=NOW), "videos": P.pack([], days=d, now=NOW),
                                "edit_styles": E.build(items, now_ts=NOW, max_age_days=d)} for d in P.PRESETS}
            with tempfile.TemporaryDirectory() as td, mock.patch.object(D, "DB_PATH", os.path.join(td, "s.sqlite")):
                with open(os.path.join(td, "windows.json"), "w", encoding="utf8") as fh:
                    json.dump({"schema": "windows/1", "generated_at": NOW, "windows": windows}, fh)
                research = M.Research(td, lambda: NOW + 60)
                out = research.call("how_to_edit", {"footage": "talking_head_selfie"})  # instagram when not said
                self.assertRegex(out.get("note") or "", r"\ball\b", out)
                every = research.call("how_to_edit", {"footage": "talking_head_selfie", "platform": "all"})
                shown = [v["platform"] for e in every["edits"] for v in e["examples"]]
                self.assertIn(elsewhere, shown)
                for e in out["edits"]:
                    self.assertEqual({v["platform"] for v in e["examples"]}, {"instagram"})


if __name__ == "__main__":
    unittest.main()
