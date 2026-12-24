"""MCP server tests, written from docs/INVARIANTS.md (MCP1 to MCP12) and docs/MCP.md only."""
from __future__ import annotations

from tests import _safe_env

import contextlib
import http.server
import io
import json
import os
import random
import re
import shutil
import time
import sqlite3
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from collections import Counter
from email.message import Message
from unittest import mock
from urllib.parse import urljoin, urlsplit

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from researcher import db as D, formats as F, mcp_server as M, verticals as V
from tests import _page as P
from tests import test_talk_types as TT

NOW, DAY = P.NOW, P.DAY
PLATFORMS = ("instagram", "tiktok", "youtube")
TOPICS = ("fitness", "food", "beauty", "money", "general")
FOOTAGE = "talking_head_selfie"
RESEARCH = ("what_to_film", "how_to_edit", "find_videos", "ideas_for_business")


def everywhere(tool, args):
    """The arguments with platform all, for the worlds that mix platforms. Without it a research tool answers for
    Instagram only (MCP3). A platform that is already given stays."""
    return {"platform": "all", **args} if tool in RESEARCH else dict(args)


REAL_CONNECT = D.connect


def quick_connect(*args, **kwargs):
    """The real store without the wait for the disk. Only what survives a power cut differs, and no rule here is about that."""
    db = REAL_CONNECT(*args, **kwargs)
    db.execute("PRAGMA synchronous=OFF")
    return db


QUICK = mock.patch.object(D, "connect", quick_connect)


def setUpModule():
    QUICK.start()


def tearDownModule():
    QUICK.stop()


def prop(n):
    return settings(max_examples=n, derandomize=True, deadline=None, database=None,
                    suppress_health_check=list(HealthCheck))


class World:
    """One temp folder of page files and one temp store, used the way the real server uses them."""

    def __init__(self, path):
        self.dir = path
        self.out = os.path.join(path, "out")
        os.makedirs(self.out)
        self.db_path = os.path.join(path, "store", "s.sqlite")
        self.now = NOW + 60

    def research(self):
        return M.Research(self.out, lambda: self.now)

    def call(self, tool, **args):
        """A research tool asks for every platform unless the test names one (see `everywhere`)."""
        return self.research().call(tool, everywhere(tool, args))

    def ask(self, tool, **args):
        """The call exactly as given, so that the platform the server picks itself is what is seen."""
        return self.research().call(tool, args)

    def files(self, formats=(), styles=(), refs=(), made=NOW, legacy=False):
        formats, styles, refs = list(formats), list(styles), list(refs)
        if legacy:  # an older install: no windows.json, only the 14 day files
            docs = {"formats.json": P.formats_doc(formats, now=made), "edit_styles.json": P.edit_doc(styles, refs, now=made)}
        else:
            windows = {str(d): {"formats": P.formats_doc(formats, days=d, now=made),
                                "edit_styles": P.edit_doc(styles, refs, days=d, now=made),
                                "videos": P.pack(refs, days=d, now=made)} for d in P.PRESETS}
            docs = {"windows.json": {"schema": "windows/1", "generated_at": made, "windows": windows}}
        for name, doc in docs.items():
            with open(os.path.join(self.out, name), "w", encoding="utf8") as fh:
                json.dump(doc, fh)

    @contextlib.contextmanager
    def db(self):
        db = D.connect()
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def store(self, videos):
        """videos: dicts with id, title and optionally age, views, author, platform, url, text, hook, happens, usual."""
        with self.db() as db:
            for v in videos:
                age = v.get("age", 1.0)
                D.upsert_item(db, 1, {
                    "id": v["id"], "kind": "video", "platform": v.get("platform", "tiktok"),
                    "url": v.get("url", "https://www.tiktok.com/@a/video/" + v["id"]),
                    "author": v.get("author", "maker"), "title": v["title"], "text": v.get("text", ""),
                    "published_at": None if age is None else round(NOW - age * DAY), "duration": 30.0,
                    "metrics": {"views": v.get("views", 100_000)}, "extra": {}, "fetched_at": v.get("fetched", NOW)})
                if "hook" in v or "happens" in v:
                    db.execute("INSERT OR REPLACE INTO descriptions VALUES(?,?,?,?,?)", (v["id"], json.dumps(
                        {"hook_quote": v.get("hook", ""), "what_happens": v.get("happens", "")}), "m", 6, NOW))
                if "usual" in v:
                    db.execute("INSERT OR REPLACE INTO scores VALUES(1,?,1.0,?)", (v["id"], json.dumps({"outlier": v["usual"]})))


@contextlib.contextmanager
def world():
    with tempfile.TemporaryDirectory() as td:
        w = World(td)
        with mock.patch.object(D, "DB_PATH", w.db_path):
            yield w


def serve(research, lines):
    out = io.BytesIO()
    M.serve(research, lines, out)
    return [json.loads(line) for line in out.getvalue().decode("utf-8").split("\n") if line]


def req(mid, method, params=None):
    msg = {"jsonrpc": "2.0", "id": mid, "method": method}
    if params is not None:
        msg["params"] = params
    return (json.dumps(msg) + "\n").encode()


def tool_req(mid, name, args=None):
    return req(mid, "tools/call", {"name": name, "arguments": args or {}})


def all_req(mid, name, args=None):
    return tool_req(mid, name, everywhere(name, args or {}))


def vids(ages, prefix="tt:v", **kw):
    return [P.video(f"{prefix}{i}", age=a, author=f"a{i}", **kw) for i, a in enumerate(ages)]


def fmt(fid, videos, topics=("money",), proven=True, **kw):
    kw.setdefault("verticals", [{"key": k, "count": 3} for k in topics])
    if proven:
        return P.film_format(fid, videos, **kw)
    return P.unproven_format(fid, videos, **kw)


def seen_videos(tool, out):
    """Every video an answer shows, as (list name, video)."""
    for key in ("videos",):
        for v in out.get(key) or []:
            yield key, v
    for key in ("formats", "from_other_topics", "edits"):
        for i, item in enumerate(out.get(key) or []):
            for v in item["examples"]:
                yield f"{key}[{i}]", v


class Network:
    """A recorder for every attempt to open a connection. `route` sends one fake public address to a local server."""

    def __init__(self, hosts=None, route=None):
        self.hosts, self.route, self.tried, self.programs = hosts or {}, route or {}, [], []

    @contextlib.contextmanager
    def on(self):
        real_info, real_connect = socket.getaddrinfo, socket.socket.connect
        net = self

        def info(host, port, *a, **k):
            if host in net.hosts:
                ips = net.hosts[host] if isinstance(net.hosts[host], list) else [net.hosts[host]]
                return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port or 80, 0, 0)) if ":" in ip
                        else (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port or 80)) for ip in ips]
            return real_info(host, port, *a, **k)

        def connect(sock, addr):
            net.tried.append(addr)
            if addr[0] in net.route:
                return real_connect(sock, ("127.0.0.1", net.route[addr[0]]))
            if addr[0] == "127.0.0.1" and addr[1] in net.route.values():
                return real_connect(sock, addr)
            raise OSError("no network in tests")

        class NoProgram(subprocess.Popen):
            def __init__(self, args, *a, **k):
                net.programs.append(args)
                raise FileNotFoundError("no other programs in tests")

        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(socket, "getaddrinfo", info), \
                mock.patch.object(socket.socket, "connect", connect), \
                mock.patch("urllib.request.getproxies", lambda: {}), mock.patch.object(subprocess, "Popen", NoProgram):
            yield self


@contextlib.contextmanager
def web_server(pages=None):
    """`pages` maps (host, path) to ("to", url) for a redirect or ("html", body) for a page."""
    seen = []
    pages = {} if pages is None else pages  # the caller may fill it after the port is known

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            kind, value = pages.get(((self.headers.get("Host") or "").split(":")[0], self.path), (None, None))
            if kind:
                self.send_response(302 if kind == "to" else 200)
                self.send_header("Location" if kind == "to" else "Content-Type",
                                 value if kind == "to" else "text/html; charset=utf-8")
                self.end_headers()
                if kind == "html":
                    self.wfile.write(value.encode("utf-8"))
                return
            if self.path.startswith("/redir"):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/internal-secret")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><head><title>Gym</title></head><body>Gym workout classes pagemarkerzz</body></html>")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        yield srv.server_port, seen
    finally:
        srv.shutdown()
        srv.server_close()


AGES = st.one_of(st.floats(0.01, 40), st.sampled_from([0.01, 2.99, 3.01, 6.99, 7.01, 13.99, 14.01, 20.99, 21.01, 30.0]))


class TestAge(unittest.TestCase):
    @prop(30)
    @given(ages=st.lists(AGES, min_size=1, max_size=6), later=st.sampled_from([0.0, 0.5, 2, 6, 13, 30]),
           days=st.sampled_from([3, 7, 14, 21]), legacy=st.booleans())
    def test_MCP1_no_video_outside_the_window_at_the_moment_of_the_call(self, ages, later, days, legacy):
        with world() as w:
            videos = vids(ages)
            w.files([fmt("f1", videos, blueprint=fit_blueprint())], [P.edit_style("e1", FOOTAGE, videos)], videos,
                    legacy=legacy)
            w.store([{"id": v["id"], "title": "gym plan", "age": a} for v, a in zip(videos, ages)])
            w.now = NOW + later * DAY
            true_age = {v["id"]: (w.now - v["published_at"]) / DAY for v in videos}
            calls = [("what_to_film", {"days": days, "limit": 10}), ("how_to_edit", {"footage": FOOTAGE, "days": days}),
                     ("find_videos", {"days": days, "limit": 25}), ("ideas_for_business", {"description": "budget money tips"})]
            for tool, args in calls:
                if legacy and args.get("days", 14) != 14:
                    continue
                window = args.get("days", 14)
                try:
                    out = w.call(tool, **args)
                except M.ToolError:
                    continue
                for where, v in seen_videos(tool, out):
                    age = true_age[v["id"]]
                    self.assertTrue(0 <= age <= window + 1e-9, (tool, where, v["id"], age, window))
                    self.assertAlmostEqual(v["age_days"], age, delta=0.051, msg=(tool, v))

    def test_MCP1_a_video_dated_in_the_future_is_not_shown(self):
        with world() as w:
            videos = vids([-1.0, 1.0])
            w.files([fmt("f1", videos)], [P.edit_style("e1", FOOTAGE, videos)], videos)
            w.store([{"id": v["id"], "title": "gym plan", "age": a} for v, a in zip(videos, [-1.0, 1.0])])
            shown = []
            for tool, args in (("what_to_film", {}), ("how_to_edit", {"footage": FOOTAGE}), ("find_videos", {}),
                               ("ideas_for_business", {"description": "budget money tips"})):
                out = w.call(tool, **args)
                shown += [(tool, v["id"], v["age_days"]) for _, v in seen_videos(tool, out) if v["id"] == "tt:v0"]
            self.assertEqual(shown, [], "tt:v0 is published a day after now, so age(v) >= 0 is false for it")

    def test_MCP1_stale_files_read_a_week_later_show_only_what_is_still_recent(self):
        with world() as w:
            videos = vids([1.0, 5.0, 9.0, 13.0])
            w.files([fmt("f1", videos)], [P.edit_style("e1", FOOTAGE, videos)], videos)
            w.store([{"id": v["id"], "title": "gym plan", "age": a} for v, a in zip(videos, [1, 5, 9, 13])])
            w.now = NOW + 8 * DAY
            found = w.call("find_videos", limit=25)["videos"]
            self.assertEqual({v["id"] for v in found}, {"tt:v0", "tt:v1"})  # 9 and 13 days old
            film = w.call("what_to_film")["formats"]
            self.assertEqual({v["id"] for f in film for v in f["examples"]}, {"tt:v0", "tt:v1"})
            w.now = NOW + 40 * DAY
            self.assertEqual(w.call("find_videos")["videos"], [])
            for tool in ("what_to_film", "how_to_edit"):
                try:
                    out = w.call(tool, **({"footage": FOOTAGE} if tool == "how_to_edit" else {}))
                except M.ToolError:
                    continue
                self.assertEqual(list(seen_videos(tool, out)), [], tool)


@st.composite
def evidences(draw):
    checked = draw(st.integers(1, 40))
    hits = draw(st.integers(0, checked))
    creators = draw(st.integers(1, checked))
    hit_creators = draw(st.integers(0, min(creators, hits)))
    ev = P.evidence_of(hits, checked, creators, hit_creators)
    kind = draw(st.sampled_from(["as computed", "forced proven", "forced unproven", "no reasons", "older file"]))
    if kind == "forced proven":
        ev = {**ev, "status": "proven", "reasons": []}
    elif kind == "forced unproven":
        ev = {**ev, "status": "unproven", "reasons": ["too new"]}
    elif kind == "no reasons":
        ev = {**ev, "status": "unproven", "reasons": []}
    elif kind == "older file":
        return None
    return ev


class TestProof(unittest.TestCase):
    def check(self, out, evidence):
        for f in out["formats"] + out.get("from_other_topics", []):
            ev = evidence[f["id"]]
            proven = bool(ev) and ev.get("status") == "proven"
            self.assertEqual(f["evidence"], "proven" if proven else "unproven", f)
            if not proven:
                self.assertTrue(f.get("not_proven_because"), f)
                self.assertNotIn("crowding", f)
            if ev:
                self.assertEqual((f["passed_50k"], f["videos_checked"], f["creators"], f["creators_past_50k"]),
                                 (ev["hits"], ev["checked"], ev["creators"], ev["hit_creators"]), f["id"])

    @prop(30)
    @given(evs=st.lists(evidences(), min_size=1, max_size=4), votes=st.sampled_from(["useful", "not_useful"]),
           later=st.sampled_from([0, 9]))
    def test_MCP2_proof_and_counts_come_from_the_file_and_votes_change_none(self, evs, votes, later):
        with world() as w:
            videos = vids([1.0, 12.0])
            formats = [fmt(f"f{i}", videos, evidence=ev, blueprint=fit_blueprint()) for i, ev in enumerate(evs)]
            evidence = {f"f{i}": ev for i, ev in enumerate(evs)}
            w.files(formats)
            w.now = NOW + later * DAY
            first = w.call("what_to_film", limit=10)
            self.check(first, evidence)
            for _ in range(3):
                answer = w.call("what_to_film", limit=10)
                for f in answer["formats"]:
                    w.call("report_result", answer_id=answer["answer_id"], item_id=f["id"], outcome=votes)
            self.check(w.call("what_to_film", limit=10), evidence)
            ideas = w.call("ideas_for_business", description="budget money tips", limit=10)
            if later == 0:
                self.assertTrue(ideas["formats"], "the check must see offered formats")
            self.check(ideas, evidence)


FORMAT_SPEC = st.tuples(st.lists(st.sampled_from(TOPICS), min_size=1, max_size=4, unique=True), st.booleans(),
                        st.lists(st.sampled_from(PLATFORMS), min_size=1, max_size=4))


def fit_blueprint():
    """A blueprint that shares words with every business below, so that only the topic rule decides what is offered."""
    words = " ".join(BUSINESSES)
    return {"hook_template": words, "visual_structure": words, "beats": [words], "payoff": words}


def build_formats(specs, **kw):
    formats, topics, platform_of = [], {}, {}
    for i, (tops, proven, plats) in enumerate(specs):
        videos = [P.video(f"v{i}.{j}", platform=p, author=f"a{j}", age=1.0 + j) for j, p in enumerate(plats)]
        formats.append(fmt(f"f{i}", videos, topics=tops, proven=proven, score=90.0 - i, **kw))
        topics[f"f{i}"] = set(tops)
        platform_of.update({v["id"]: v["platform"] for v in videos})
    return formats, topics, platform_of


class TestFilters(unittest.TestCase):
    @prop(50)
    @given(specs=st.lists(FORMAT_SPEC, min_size=1, max_size=8), topic=st.sampled_from([None, "fitness", "food", "money", "travel"]),
           platform=st.sampled_from([None, *PLATFORMS]), limit=st.integers(1, 6))
    def test_MCP3_topic_platform_and_other_topic_rules(self, specs, topic, platform, limit):
        with world() as w:
            formats, topics, platform_of = build_formats(specs)
            w.files(formats)
            args = {k: v for k, v in (("topic", topic), ("platform", platform), ("limit", limit)) if v is not None}
            out = w.call("what_to_film", **args)
            main, other = out["formats"], out["from_other_topics"]
            for f in main:
                if topic:
                    self.assertIn(topic, topics[f["id"]])
            for f in main + other:
                if platform:
                    self.assertTrue(f["examples"], f["id"])
                    self.assertEqual({v["platform"] for v in f["examples"]}, {platform})
                    self.assertEqual({platform_of[v["id"]] for v in f["examples"]}, {platform})
            if other:
                self.assertIsNotNone(topic)
                proven = sum(f["evidence"] == "proven" for f in main)
                self.assertLessEqual(len(other), min(2, limit - proven))
            for f in other:
                self.assertEqual(f["evidence"], "proven")
                self.assertNotIn(topic, topics[f["id"]])
                self.assertTrue(len(topics[f["id"]]) >= 3 or "general" in topics[f["id"]], (f["id"], topics[f["id"]]))

    def test_MCP3_platform_filters_stored_videos_and_edit_examples(self):
        with world() as w:
            videos = [P.video(f"v{i}", platform=p, author=f"a{i}") for i, p in enumerate(PLATFORMS * 2)]
            w.files([], [P.edit_style("e1", FOOTAGE, videos)], videos)
            w.store([{"id": v["id"], "title": "gym plan", "platform": v["platform"]} for v in videos])
            for p in PLATFORMS:
                found = w.call("find_videos", platform=p)["videos"]
                self.assertEqual({v["platform"] for v in found}, {p})
                self.assertEqual(len(found), 2)


class TestLimits(unittest.TestCase):
    @prop(25)
    @given(n=st.integers(0, 14), per=st.integers(1, 9), limit=st.integers(1, 10), topic=st.sampled_from([None, "food"]))
    def test_MCP4_lists_are_bounded_and_ids_differ(self, n, per, limit, topic):
        with world() as w:
            videos = vids([1.0 + i * 0.1 for i in range(per)])
            formats = [fmt(f"f{i}", videos, topics=("general",) if i % 2 else ("food",), blueprint=fit_blueprint())
                       for i in range(n)]
            styles = [P.edit_style(f"e{i}", FOOTAGE, videos) for i in range(n)]
            w.files(formats, styles, videos)
            w.store([{"id": f"s{i}", "title": "dinner recipe", "author": f"a{i}"} for i in range(n * 2)])
            args = {"limit": limit, **({"topic": topic} if topic else {})}
            answers = [("formats", limit, w.call("what_to_film", **args)),
                       ("videos", min(25, limit * 3), w.call("find_videos", **{**args, "limit": min(25, limit * 3)})),
                       ("edits", min(5, limit), w.call("how_to_edit", footage=FOOTAGE, limit=min(5, limit))),
                       ("formats", limit, w.call("ideas_for_business", description="a dinner recipe app", limit=limit))]
            for key, bound, out in answers:
                for name, items in [(key, out[key]), ("from_other_topics", out.get("from_other_topics", []))]:
                    ids = [x["id"] for x in items]
                    self.assertLessEqual(len(ids), bound, name)
                    self.assertEqual(len(ids), len(set(ids)), (name, ids))
                    for item in items:
                        examples = item.get("examples")
                        if examples is None:
                            continue
                        eids = [v["id"] for v in examples]
                        self.assertLessEqual(len(eids), 1 if name == "from_other_topics" else 3)
                        self.assertEqual(len(eids), len(set(eids)), (name, eids))

    def test_MCP4_a_video_listed_twice_in_a_file_is_shown_once(self):
        with world() as w:
            v = P.video("v1")
            w.files([fmt("f1", [v, v, P.video("v2", author="b")])])
            ids = [e["id"] for e in w.call("what_to_film")["formats"][0]["examples"]]
            self.assertEqual(len(ids), len(set(ids)), ids)


WORDS = ["gym", "gymnast", "cook", "cooking", "desk", "deskjob", "plan", "planner", "plans", "zebra", "run", "running", "кофе"]
PHRASE = st.lists(st.sampled_from(WORDS), max_size=3).map(" ".join)


@st.composite
def stored(draw):
    n = draw(st.integers(1, 7))
    return [{"id": f"s{i}", "title": draw(PHRASE).title() or "Untitled", "text": draw(PHRASE),
             "author": draw(st.sampled_from(["mira", "Zebra", "run", "bo"])) , "hook": draw(PHRASE), "happens": draw(PHRASE),
             "views": draw(st.sampled_from([10, 49_999, 50_000, 60_000, 90_000, 500_000])) + i,
             "age": draw(st.sampled_from([1, 2, 5, 9, 13])) + i * 0.01,
             "usual": draw(st.floats(0.5, 50).map(lambda x: round(x, 1))),
             "platform": draw(st.sampled_from(PLATFORMS))} for i in range(n)]


def hits_of(video, query_words):
    words = words_of(" ".join(video.get(k, "") for k in ("title", "text", "author", "hook", "happens")))
    return sum(any(matches(w, q) for w in words) for q in {one_form(q) for q in query_words})


class TestFind(unittest.TestCase):
    @prop(60)
    @given(videos=stored(), query=st.lists(st.sampled_from(WORDS), min_size=1, max_size=4),
           sort=st.sampled_from(["views", "newest", "breakout"]), min_views=st.sampled_from([0, 50_000, 80_000]),
           days=st.sampled_from([3, 7, 14]), platform=st.sampled_from([None, None, "tiktok"]))
    def test_MCP5_matching_words_views_and_order(self, videos, query, sort, min_views, days, platform):
        with world() as w:
            w.files([])
            w.store(videos)
            args = {"query": "  ".join(query).title(), "sort": sort, "min_views": min_views, "days": days, "limit": 25}
            if platform:
                args["platform"] = platform
            out = w.call("find_videos", **args)
            q = {one_form(x) for x in query}  # MCP5: "plan" and "plans" are one word
            by_id = {v["id"]: v for v in videos}
            inside = [v for v in videos if (w.now - (NOW - v["age"] * DAY)) / DAY <= days and platform in (None, v["platform"])]
            passing = [v for v in inside if v["views"] >= min_views]
            full = [v for v in passing if hits_of(v, q) == len(q)]
            got = [by_id[v["id"]] for v in out["videos"]]
            for v in got:
                self.assertIn(v, passing)
                self.assertGreaterEqual(v["views"], min_views)
            if full:
                self.assertTrue(got)
                self.assertEqual({hits_of(v, q) for v in got}, {len(q)})
            else:
                half = [v for v in passing if 2 * hits_of(v, q) >= len(q) and hits_of(v, q) >= 1]
                self.assertEqual(bool(got), bool(half))
                for v in got:
                    self.assertIn(v, half)
                if got:
                    self.assertRegex(out["note"].lower(), r"all|word")
            key = {"views": lambda v: v["views"], "newest": lambda v: -v["age"], "breakout": lambda v: v["usual"]}[sort]
            for i, a in enumerate(got):
                for b in got[i + 1:]:
                    if hits_of(a, q) == hits_of(b, q):
                        self.assertGreaterEqual(key(a), key(b), (sort, a, b))
            hidden = [v for v in inside if v["views"] < min_views and hits_of(v, q) == len(q)]
            if not got and hidden:
                self.assertRegex(out["note"], rf"\b{len(hidden)}\b")

    def test_MCP5_videos_below_the_floor_are_counted_in_the_note(self):
        with world() as w:
            w.files([])
            w.store([{"id": f"s{i}", "title": "zebra crossing", "views": 100 + i, "author": f"a{i}"} for i in range(3)])
            out = w.call("find_videos", query="zebra")
            self.assertEqual(out["videos"], [])
            self.assertRegex(out["note"], r"\b3\b")

    def test_MCP5_a_narrow_topic_word_names_the_topic_searched(self):
        with world() as w:
            w.files([])
            w.store([{"id": "s1", "title": "skincare routine"}, {"id": "s2", "title": "gym workout"}])
            out = w.call("find_videos", topic="skincare")
            self.assertEqual([v["id"] for v in out["videos"]], ["s1"])
            self.assertIn("beauty", out["note"].lower())


ODD_URLS = ["https://www.tiktok.com/v/1", "http://example.org/a", "javascript:alert(1)", "file:///etc/passwd",
            "ftp://example.org/x", "data:text/html,x", "", None, "//example.org/x", "www.tiktok.com/v/2"]


class TestSource(unittest.TestCase):
    @prop(30)
    @given(urls=st.lists(st.sampled_from(ODD_URLS), min_size=1, max_size=5))
    def test_MCP6_every_shown_video_has_a_web_link(self, urls):
        with world() as w:
            videos = [{**P.video(f"v{i}", author=f"a{i}"), "url": u} for i, u in enumerate(urls)]
            w.files([fmt("f1", videos, blueprint=fit_blueprint())], [P.edit_style("e1", FOOTAGE, videos)], videos)
            w.store([{"id": f"v{i}", "title": "gym plan", "url": u or "", "author": f"a{i}"} for i, u in enumerate(urls)])
            for tool, args in (("what_to_film", {}), ("how_to_edit", {"footage": FOOTAGE}), ("find_videos", {}),
                               ("ideas_for_business", {"description": "budget money tips"})):
                for where, v in seen_videos(tool, w.call(tool, **args)):
                    self.assertIn(urlsplit(v["url"]).scheme.lower(), ("http", "https"), (tool, where, v))
            if any(u and u.startswith("http") for u in urls):
                self.assertTrue(w.call("find_videos")["videos"], "the good links must still be shown")


BUSINESSES = {"we run a gym with workout classes": "fitness", "a dinner recipe app": "food",
              "a skincare routine shop": "beauty", "budget money tips newsletter": "money", "qwzx vbnm plork": None}


class TestBusiness(unittest.TestCase):
    offered = 0

    def test_MCP7_every_format_fits_the_topic_of_the_business(self):
        TestBusiness.offered = 0
        self.fits_topic()
        self.assertGreater(TestBusiness.offered, 20, "the property must have seen offered formats")

    @prop(40)
    @given(specs=st.lists(FORMAT_SPEC, min_size=1, max_size=8), words=st.sampled_from(sorted(BUSINESSES)),
           limit=st.integers(1, 10))
    def fits_topic(self, specs, words, limit):
        topic = BUSINESSES[words]
        self.assertEqual(V.classify(words), topic or V.GENERAL)  # the words mean what the test says they mean
        with world() as w:
            formats, topics, _ = build_formats(specs, blueprint=fit_blueprint())
            w.files(formats)
            out = w.call("ideas_for_business", description=words, limit=limit)
            TestBusiness.offered += len(out["formats"])
            for f in out["formats"]:
                t = topics[f["id"]]
                self.assertTrue(topic in t or len(t) >= 3 or "general" in t, (words, f["id"], t))

    def test_MCP7_a_proven_format_of_the_business_topic_is_offered_and_another_subject_is_not(self):
        with world() as w:
            w.files([fmt("own", vids([1.0]), topics=("food",), blueprint=fit_blueprint()),
                     fmt("other", vids([1.0]), topics=("money",), blueprint=fit_blueprint())])
            out = w.call("ideas_for_business", description="a dinner recipe app", limit=10)
            self.assertEqual([f["id"] for f in out["formats"]], ["own"])

    def test_MCP7_exactly_one_of_url_and_description(self):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            for args in ({}, {"url": "https://example.com", "description": "a gym"}, {"url": "", "description": ""},
                         {"url": None, "description": None}):
                with self.assertRaises(M.ToolError, msg=args):
                    w.call("ideas_for_business", **args)
            w.call("ideas_for_business", description="a gym", url=None)
            w.call("ideas_for_business", description="a gym", url="")

    @prop(40)
    @given(url=st.sampled_from([
        "http://127.0.0.1/", "http://localhost:8080/a", "http://[::1]/", "http://10.0.0.1/", "http://192.168.1.1/admin",
        "http://172.16.3.4/", "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/", "http://127.1/",
        "http://2130706433/", "http://0x7f000001/", "http://[::ffff:127.0.0.1]/", "http://[fe80::1]/", "http://[fd00::1]/",
        "https://intranet.example/x", "http://public.example@127.0.0.1/", "http://LOCALHOST/"]))
    def test_MCP7_a_private_host_is_refused_before_any_request(self, url):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            net = Network(hosts={"intranet.example": "10.1.2.3"})
            with net.on(), self.assertRaises(M.ToolError, msg=url):
                w.call("ideas_for_business", url=url)
            self.assertEqual((net.tried, net.programs), ([], []), url)

    def test_MCP7_a_public_site_that_redirects_inward_is_not_followed(self):
        with world() as w, web_server() as (port, seen):
            w.files([fmt("f1", vids([1.0]))])
            net = Network(hosts={"public.example": "93.184.216.34"}, route={"93.184.216.34": port})
            with net.on():
                with contextlib.suppress(M.ToolError):
                    w.call("ideas_for_business", url="http://public.example/redir")
            self.assertIn("/redir", seen, "the harness must have reached the public site")
            self.assertNotIn("/internal-secret", seen)


PUBLIC = {"public.example": "93.184.216.34", "second.example": "93.184.216.35", "third.example": "93.184.216.36"}
INWARD = {"intranet.example": "10.1.2.3", "meta.example": "169.254.169.254", "home.example": "192.168.1.9"}
INWARD_URLS = ["http://127.0.0.1:{port}/internal-secret", "http://localhost:{port}/internal-secret",
               "http://intranet.example/internal-secret", "http://meta.example/internal-secret",
               "http://home.example/internal-secret", "http://10.0.0.7/internal-secret", "http://[::1]/internal-secret"]
FURTHER = ["/about", "/about-us", "/features", "/pricing", "/product", "/how-it-works"]


def home_page(links):
    anchors = "".join(f'<a href="{href}">{href.rsplit("/", 1)[-1] or "page"}</a> ' for href in links)
    return f"<html><head><title>Gym</title></head><body><nav>{anchors}</nav><p>Gym workout classes</p></body></html>"


class TestBusinessHops(unittest.TestCase):
    """MCP7, every redirect and every further page: no request goes to a host that is not public."""

    deepest = 0

    def visit(self, w, port, rebind_after=None, seen=()):
        hosts = {**PUBLIC, **INWARD}
        net = Network(hosts=hosts, route={ip: port for ip in PUBLIC.values()})
        with net.on():
            if rebind_after:  # the site's name points inward once its first page has been served
                before = socket.getaddrinfo

                def moved(host, p, *a, **k):
                    if host == "public.example" and rebind_after in seen:
                        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.9.9.9", p or 80))]
                    return before(host, p, *a, **k)

                socket.getaddrinfo = moved  # net.on() puts the real one back
            with contextlib.suppress(M.ToolError):
                w.call("ideas_for_business", url="http://public.example/")
        return [addr for addr in net.tried if addr[0] not in PUBLIC.values()] + net.programs

    def test_MCP7_no_chain_of_redirects_or_further_pages_reaches_a_private_host(self):
        TestBusinessHops.deepest = 0
        self.no_chain_reaches_inward()
        self.assertGreaterEqual(TestBusinessHops.deepest, 3, "the property must have walked a chain of public steps")

    @prop(60)
    @given(hops=st.lists(st.sampled_from(sorted(PUBLIC)), max_size=2), target=st.sampled_from(INWARD_URLS),
           further=st.booleans())
    def no_chain_reaches_inward(self, hops, target, further):
        pages = {}
        with world() as w, web_server(pages) as (port, seen):
            w.files([fmt("f1", vids([1.0]))])
            target = target.format(port=port)
            chain = [("public.example", "/about" if further else "/")] + [(h, f"/hop{i}") for i, h in enumerate(hops)]
            if further:
                pages[("public.example", "/")] = ("html", home_page(["/about"]))
            for here, there in zip(chain, chain[1:]):
                pages[here] = ("to", f"http://{there[0]}{there[1]}")
            pages[chain[-1]] = ("to", target)
            private = self.visit(w, port)
            self.assertIn("/", seen, "the harness must have reached the public site")
            TestBusinessHops.deepest = max(TestBusinessHops.deepest, len(seen))
            self.assertEqual(private, [], (hops, target, further))
            self.assertNotIn("/internal-secret", seen)

    def test_MCP7_two_redirects_that_end_inside_are_followed_only_while_public(self):
        pages = {}
        with world() as w, web_server(pages) as (port, seen):
            w.files([fmt("f1", vids([1.0]))])
            pages[("public.example", "/")] = ("to", "http://public.example/step")
            pages[("public.example", "/step")] = ("to", f"http://127.0.0.1:{port}/internal-secret")
            private = self.visit(w, port)
            self.assertEqual(seen[:2], ["/", "/step"], "the public steps are followed")
            self.assertEqual(private, [])
            self.assertNotIn("/internal-secret", seen)

    def test_MCP7_a_further_page_that_redirects_inward_is_not_followed(self):
        pages = {}
        with world() as w, web_server(pages) as (port, seen):
            w.files([fmt("f1", vids([1.0]))])
            pages[("public.example", "/")] = ("html", home_page(FURTHER))
            for path in FURTHER:
                pages[("public.example", path)] = ("to", f"http://127.0.0.1:{port}/internal-secret")
            private = self.visit(w, port)
            self.assertTrue(set(seen) & set(FURTHER), ("the harness must have seen a further page asked", seen))
            self.assertEqual(private, [])
            self.assertNotIn("/internal-secret", seen)

    def test_MCP7_a_link_to_a_private_host_is_not_requested(self):
        pages = {}
        with world() as w, web_server(pages) as (port, seen):
            w.files([fmt("f1", vids([1.0]))])
            links = [u.format(port=port).replace("internal-secret", path[1:])
                     for u in INWARD_URLS for path in FURTHER[:3]]
            pages[("public.example", "/")] = ("html", home_page(links))
            private = self.visit(w, port)
            self.assertIn("/", seen)
            self.assertEqual(private, [])

    def test_MCP7_a_further_page_is_not_asked_once_the_site_name_points_inward(self):
        pages = {}
        with world() as w, web_server(pages) as (port, seen):
            w.files([fmt("f1", vids([1.0]))])
            pages[("public.example", "/")] = ("html", home_page(FURTHER))
            private = self.visit(w, port, rebind_after="/", seen=seen)
            self.assertIn("/", seen)
            self.assertEqual(private, [])


class TestStale(unittest.TestCase):
    @prop(40)
    @given(hours=st.one_of(st.floats(0, 240), st.sampled_from([47.0, 47.8, 48.0, 48.2, 49.0])))
    def test_MCP8_stale_iff_older_than_48_hours_and_said_in_the_text(self, hours):
        with world() as w:
            videos = vids([0.5])
            w.files([fmt("f1", videos)], [P.edit_style("e1", FOOTAGE, videos)], videos)
            w.store([{"id": "s1", "title": "gym plan", "age": 3, "fetched": NOW - DAY},
                     {"id": "s2", "title": "gym plan", "age": 2, "author": "b"}])  # the newest numbers are from NOW
            w.now = NOW + round(hours * 3600)
            calls = [("what_to_film", {}), ("how_to_edit", {"footage": FOOTAGE}), ("find_videos", {}),
                     ("ideas_for_business", {"description": "budget money tips"}), ("research_status", {})]
            replies = serve(w.research(), [all_req(i, n, a) for i, (n, a) in enumerate(calls)])
            self.assertEqual(len(replies), len(calls))
            for (tool, _), reply in zip(calls, replies):
                result = reply["result"]
                self.assertFalse(result.get("isError"), result)
                data = result["structuredContent"]
                self.assertAlmostEqual(data["data_age_hours"], hours, delta=0.51, msg=tool)
                self.assertEqual(data["stale"], data["data_age_hours"] > 48, (tool, data["data_age_hours"]))
                if abs(hours - 48) > 0.11:
                    self.assertEqual(data["stale"], hours > 48, (tool, hours))
                if data["stale"]:
                    self.assertIn("STALE", result["content"][0]["text"], tool)


VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05", "2099-01-01", "1.0", ""]
BAD_JSON = [b"{", b"hello\n", b"{'jsonrpc':'2.0'}\n", b'{"jsonrpc": "2.0", "id": 1,}\n', b"\xff\xfe junk\n",
            b"[" * 100_000 + b"\n"]
NOT_REQUESTS = [b"5\n", b'"ping"\n', b"null\n", b"true\n", b"[]\n", b"{}\n", b'{"jsonrpc":"2.0","id":9}\n',
                b'{"jsonrpc":"2.0","id":9,"method":7}\n']


@st.composite
def messages(draw):
    """(line, expectation). Expectation: None for no reply, else (id, kind, detail)."""
    out = []
    for i in range(draw(st.integers(1, 10))):
        mid = draw(st.sampled_from([i, f"id-{i}", 0, 10**12 + i]))
        kind = draw(st.sampled_from(["ping", "list", "init", "status", "badarg", "notool", "badparams", "method",
                                     "note", "notjson", "notreq"]))
        if kind == "ping":
            out.append((req(mid, "ping"), (mid, "ok", None)))
        elif kind == "list":
            out.append((req(mid, "tools/list"), (mid, "ok", None)))
        elif kind == "init":
            v = draw(st.sampled_from(VERSIONS))
            out.append((req(mid, "initialize", {"protocolVersion": v, "capabilities": {}}), (mid, "init", v)))
        elif kind == "status":
            out.append((tool_req(mid, "research_status"), (mid, "tool", False)))
        elif kind == "badarg":
            name, args = draw(st.sampled_from([
                ("what_to_film", {"limit": 0}), ("what_to_film", {"limit": "3"}), ("what_to_film", {"days": 5}),
                ("how_to_edit", {"seconds": 0}), ("how_to_edit", {"seconds": float("nan")}),
                ("how_to_edit", {"seconds": float("inf")}), ("how_to_edit", {"has_speech": "yes"}),
                ("find_videos", {"query": "x" * 101}), ("find_videos", {"nope": 1}), ("find_videos", {"limit": 26}),
                ("find_videos", {"min_views": -1}), ("request_research", {}), ("report_result", {"outcome": "useful"}),
                ("ideas_for_business", {"limit": True, "description": "gym"})]))
            out.append((tool_req(mid, name, args), (mid, "tool", True)))
        elif kind == "notool":
            out.append((tool_req(mid, draw(st.sampled_from(["delete_all", "", "What_To_Film"]))), (mid, "error", -32602)))
        elif kind == "badparams":
            out.append((req(mid, "tools/call", draw(st.sampled_from([[], "x", 3]))), (mid, "error", -32602)))
        elif kind == "method":
            out.append((req(mid, draw(st.sampled_from(["resources/destroy", "PING", ""]))), (mid, "error", -32601)))
        elif kind == "note":
            method = draw(st.sampled_from(["notifications/initialized", "notifications/cancelled", "nope", "tools/call"]))
            out.append(((json.dumps({"jsonrpc": "2.0", "method": method, "params": {}}) + "\n").encode(), None))
        elif kind == "notjson":
            line = draw(st.sampled_from(BAD_JSON))
            out.append((line if line.endswith(b"\n") else line + b"\n", (None, "error", -32700)))
        else:
            out.append((draw(st.sampled_from(NOT_REQUESTS)), ("?", "error", -32600)))
    return out


class TestProtocol(unittest.TestCase):
    @prop(40)
    @given(msgs=messages())
    def test_MCP9_one_reply_for_each_request_in_order(self, msgs):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            replies = serve(w.research(), [line for line, _ in msgs] + [req("last", "ping")])
            expected = [e for _, e in msgs if e is not None] + [("last", "ok", None)]
            self.assertEqual(len(replies), len(expected), (msgs, replies))
            for reply, (mid, kind, detail) in zip(replies, expected):
                self.assertEqual(reply["jsonrpc"], "2.0")
                if mid != "?":
                    self.assertEqual(reply["id"], mid)
                if kind == "error":
                    self.assertEqual(reply["error"]["code"], detail, reply)
                    continue
                self.assertNotIn("error", reply)
                if kind == "tool":
                    self.assertEqual(bool(reply["result"].get("isError")), detail, reply)
                if kind == "init":
                    want = detail if detail in VERSIONS[:4] else "2025-11-25"
                    self.assertEqual(reply["result"]["protocolVersion"], want)

    def test_MCP9_the_real_program_writes_protocol_lines_only(self):
        with world() as w:
            videos = vids([0.5])
            w.files([fmt("f1", videos)], [P.edit_style("e1", FOOTAGE, videos)], videos)
            lines = [req(1, "initialize", {"protocolVersion": "2025-06-18"}),
                     b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
                     b"\xff\xfe\x00 not text\n",
                     b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"find_videos","arguments":{"query":"\\ud800 gym"}}}\n',
                     b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"find_videos","arguments":{"query":"\\u5bff\\u53f8 \\ud83d\\ude00"}}}\n',
                     b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}\n',
                     all_req(4, "what_to_film"), all_req(5, "how_to_edit", {"footage": FOOTAGE}),
                     tool_req(6, "request_research", {"search_words": "ai demo"}),
                     tool_req(7, "research_status"), req(8, "ping")]
            env = _safe_env.subproc_env({"OCR_DB": w.db_path, "PYTHONPATH": _safe_env.ROOT})
            done = subprocess.run([sys.executable, "-m", "researcher", "mcp", "--out-dir", w.out], input=b"".join(lines),
                                  capture_output=True, timeout=30, env=env, cwd=w.dir)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            replies = [json.loads(x) for x in done.stdout.decode("utf-8").split("\n") if x]
            self.assertEqual(len(replies), 10, replies)
            self.assertEqual([r["id"] for r in replies][-6:][1:], [4, 5, 6, 7, 8])
            self.assertEqual(replies[1]["error"]["code"], -32700)
            self.assertEqual([r["id"] for r in replies][2:4], [2, 3])

    def test_MCP9_damaged_and_missing_files_never_end_the_server(self):
        broken_format = {"format_id": "f1", "format_label": None, "verticals": None, "evidence": "x", "examples": [None, 3, {}]}
        odd_video = {"id": "v", "published_at": "yesterday", "views": "many", "url": 5}
        inside = {str(d): {"formats": {"schema": "formats/1", "generated_at": "soon", "formats": [broken_format, None, 4]},
                           "edit_styles": {"schema": "edit_styles/1", "styles": None, "references": [odd_video]},
                           "videos": {"schema": "references/1", "references": [odd_video]}} for d in P.PRESETS}
        damaged = [None, b"", b"{bad", b"[]", b"null", b"\xff\xfe\x00", b'{"schema":"windows/1","windows":[]}',
                   json.dumps({"schema": "windows/1", "generated_at": NOW, "windows": inside}).encode()]
        calls = [("what_to_film", {}), ("how_to_edit", {"footage": FOOTAGE}), ("find_videos", {"query": "gym"}),
                 ("ideas_for_business", {"description": "a gym"}), ("research_status", {})]
        for content in damaged:
            with world() as w:
                if content is not None:
                    with open(os.path.join(w.out, "windows.json"), "wb") as fh:
                        fh.write(content)
                lines = [all_req(i, n, a) for i, (n, a) in enumerate(calls)] + [req(99, "ping")]
                replies = serve(w.research(), lines)
                self.assertEqual([r["id"] for r in replies], [0, 1, 2, 3, 4, 99], content)

    def test_MCP9_a_damaged_store_never_ends_the_server(self):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            os.makedirs(os.path.dirname(w.db_path))
            with open(w.db_path, "wb") as fh:
                fh.write(b"this is not a database " * 100)
            replies = serve(w.research(), [all_req(1, "find_videos"), tool_req(2, "research_status"), req(3, "ping")])
            self.assertEqual([r["id"] for r in replies], [1, 2, 3])


class TestPrivacy(unittest.TestCase):
    def stored_bytes(self, w):
        folder = os.path.dirname(w.db_path)
        data = b""
        for name in os.listdir(folder):
            with open(os.path.join(folder, name), "rb") as fh:
                data += fh.read()
        return data.lower()

    @prop(15)
    @given(tail=st.text("bcdfghjklmnpqrstvwxz", min_size=8, max_size=12), steps=st.lists(
        st.sampled_from(["about", "query", "description", "url", "topicless", "vote", "badvote", "bad_url"]),
        min_size=4, max_size=9))
    def test_MCP10_words_a_person_typed_are_not_kept(self, tail, steps):
        marks = {k: k[:2] + "qz" + tail for k in ("about", "query", "desc", "url", "bad")}
        with world() as w, web_server() as (port, seen):
            videos = vids([0.5])
            w.files([fmt("f1", videos, topics=("fitness",))], [P.edit_style("e1", FOOTAGE, videos)], videos)
            w.store([{"id": "s1", "title": "gym plan"}])
            net = Network(hosts={"public.example": "93.184.216.34"}, route={"93.184.216.34": port})
            answers = []
            for step in ["about", "query", "description", "url", *steps]:
                if step == "about":
                    answers.append(w.call("how_to_edit", footage=FOOTAGE, about="my gym " + marks["about"]))
                elif step == "query":
                    answers.append(w.call("find_videos", query="gym " + marks["query"]))
                elif step == "description":
                    answers.append(w.call("ideas_for_business", description="a gym for " + marks["desc"]))
                elif step == "url":
                    with net.on():
                        answers.append(w.call("ideas_for_business", url=f"http://public.example/{marks['url']}"))
                elif step == "topicless":
                    answers.append(w.call("what_to_film", topic="about " + marks["query"]))
                elif step == "vote" and answers:
                    a = answers[0]
                    w.call("report_result", answer_id=a["answer_id"], item_id="e1", outcome="useful")
                elif step == "badvote":
                    with self.assertRaises(M.ToolError):
                        w.call("report_result", answer_id=marks["bad"], item_id=marks["bad"], outcome="useful")
                elif step == "bad_url":
                    with net.on(), self.assertRaises(M.ToolError):
                        w.call("ideas_for_business", url=f"http://127.0.0.1/{marks['url']}")
            self.assertTrue(seen, "the public url was read")
            w.call("request_research", search_words="kept words " + tail[:6])
            data = self.stored_bytes(w)
            self.assertIn(b"kept words", data, "the check can see what the store holds")
            for name, mark in [*marks.items(), ("page", "pagemarkerzz")]:
                self.assertNotIn(mark.encode(), data, name)


class TestForgotten(unittest.TestCase):
    CALLS = [("what_to_film", {}), ("how_to_edit", {"footage": FOOTAGE}), ("find_videos", {}),
             ("ideas_for_business", {"description": "budget money tips"})]

    def setup_world(self, w):
        videos = vids([0.5])
        w.files([fmt("f1", videos, blueprint=fit_blueprint())], [P.edit_style("e1", FOOTAGE, videos)], videos)
        w.store([{"id": "s1", "title": "gym plan"}])

    def same_but_forgotten(self, w, spoil):
        self.setup_world(w)
        good = [w.call(n, **a) for n, a in self.CALLS]
        self.assertTrue(all(g["answer_id"] for g in good))
        undo = spoil(w)
        try:
            for (name, args), before in zip(self.CALLS, good):
                after = w.call(name, **args)
                self.assertIsNone(after["answer_id"], name)
                self.assertEqual({**after, "answer_id": 0}, {**before, "answer_id": 0}, name)
        finally:
            undo()

    def test_MCP11_a_store_that_refuses_the_write_still_gets_an_answer(self):
        def spoil(w):
            with w.db() as db:
                db.execute("CREATE TRIGGER full BEFORE INSERT ON answers BEGIN SELECT RAISE(ABORT, 'disk is full'); END")
            return lambda: None
        with world() as w:
            self.same_but_forgotten(w, spoil)

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "needs file permissions")
    def test_MCP11_a_read_only_store_still_gets_an_answer(self):
        def spoil(w):
            folder = os.path.dirname(w.db_path)
            os.chmod(w.db_path, 0o400)
            os.chmod(folder, 0o500)

            def undo():
                os.chmod(folder, 0o700)
                os.chmod(w.db_path, 0o600)
            return undo
        with world() as w:
            self.same_but_forgotten(w, spoil)

    def answers_without_a_store(self, w, spoil):
        self.setup_world(w)
        calls = [c for c in self.CALLS if c[0] != "find_videos"]  # the three tools the rule names
        good = [w.call(n, **a) for n, a in calls]
        self.assertTrue(all(g.get("formats") or g.get("edits") for g in good), good)
        undo = spoil(w)
        try:
            for (name, args), before in zip(calls, good):
                with self.subTest(tool=name):
                    result = serve(w.research(), [all_req(1, name, args)])[0].get("result")
                    self.assertTrue(result and not result.get("isError"), (name, result))
                    after = result["structuredContent"]
                    self.assertIsNone(after["answer_id"])
                    self.assertEqual({**after, "answer_id": 0}, {**json.loads(json.dumps(before)), "answer_id": 0})
        finally:
            undo()

    def test_MCP11_a_damaged_store_still_gets_an_answer(self):
        def spoil(w):
            with open(w.db_path, "wb") as fh:
                fh.write(b"this is not a database " * 100)
            return lambda: None
        with world() as w:
            self.answers_without_a_store(w, spoil)

    def test_MCP11_a_store_that_cannot_be_opened_still_gets_an_answer(self):
        def spoil(w):
            os.remove(w.db_path)
            os.mkdir(w.db_path)  # nothing can open a folder as a store
            return lambda: None
        with world() as w:
            self.answers_without_a_store(w, spoil)

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "needs file permissions")
    def test_MCP11_a_store_that_cannot_be_read_still_gets_an_answer(self):
        def spoil(w):
            os.chmod(w.db_path, 0)
            return lambda: os.chmod(w.db_path, 0o600)
        with world() as w:
            self.answers_without_a_store(w, spoil)


# ---------------------------------------------------------------------------------------- MCP1: the edges, every list

FIT_WORDS = "budget money tips newsletter"


def ids_of(items):
    return [x["id"] for x in items]


def shown_in(items):
    return [v["id"] for x in items for v in x["examples"]]


class TestAgeEdges(unittest.TestCase):
    def test_MCP1_the_window_edge_holds_in_every_list_of_every_tool(self):
        for days in P.PRESETS:
            with self.subTest(days=days), world() as w:
                pair = [P.video("tt:in", age=days - 0.02, author="a"), P.video("tt:out", age=days + 0.02, author="b")]
                ideas = [P.video("tt:in14", age=13.98, author="c"), P.video("tt:out14", age=14.02, author="d")]
                w.files([fmt("own", pair, blueprint=fit_blueprint()), fmt("wide", pair, topics=("general",)),
                         fmt("idea", ideas, blueprint=fit_blueprint())], [P.edit_style("e1", FOOTAGE, pair)], pair)
                w.store([{"id": v["id"], "title": "gym plan", "author": v["author"], "age": a}
                         for v, a in zip(pair, (days - 0.02, days + 0.02))])
                film = w.call("what_to_film", topic="money", days=days, limit=10)
                for name in ("formats", "from_other_topics"):
                    shown = set(shown_in(film[name]))
                    self.assertIn("tt:in", shown, (name, film))
                    self.assertNotIn("tt:out", shown, name)
                self.assertEqual(set(shown_in(w.call("how_to_edit", footage=FOOTAGE, days=days)["edits"])), {"tt:in"})
                self.assertEqual(ids_of(w.call("find_videos", days=days)["videos"]), ["tt:in"])
                offered = set(shown_in(w.call("ideas_for_business", description=FIT_WORDS, limit=10)["formats"]))
                self.assertIn("tt:in14", offered, "ideas_for_business looks at 14 days")
                self.assertNotIn("tt:out14", offered)


# ---------------------------------------------------------------------------------------- MCP2: every kind of evidence

def evidence_kinds():
    good, bad = P.evidence_of(20, 24, 10, 9), P.evidence_of(2, 7, 4, 2)
    return [good, bad, {**good, "reasons": ["kept as a note"]}, {**good, "status": "Proven"}, {**good, "status": "maybe"},
            {**good, "status": None}, {k: v for k, v in good.items() if k != "status"}, {**bad, "reasons": []},
            {**good, "status": "unproven", "reasons": []}]


class TestEveryProof(unittest.TestCase):
    def test_MCP2_only_the_status_proven_proves_and_no_feedback_changes_a_count(self):
        with world() as w:
            videos = vids([1.0])
            kinds = evidence_kinds()
            evidence = {f"f{i}": ev for i, ev in enumerate(kinds)}
            written = []
            for i, ev in enumerate(kinds):
                made = fmt(f"f{i}", videos, proven=True, topics=("money", "general"), blueprint=fit_blueprint()) \
                    if ev.get("status") == "proven" else \
                    fmt(f"f{i}", videos, proven=False, topics=("money", "general"), blueprint=fit_blueprint())
                written.append({**made, "evidence": ev})
            w.files(written)
            proof = TestProof("check")

            def look():
                seen = Counter()
                for tool, args in (("what_to_film", {}), ("what_to_film", {"topic": "food"}),
                                   ("ideas_for_business", {"description": FIT_WORDS})):
                    out = w.call(tool, limit=10, **args)
                    proof.check(out, evidence)
                    seen.update(f["evidence"] for f in out["formats"] + out.get("from_other_topics", []))
                    yield out
                self.assertGreater(min(seen["proven"], seen["unproven"]), 3, seen)

            for out in list(look()):
                for i, f in enumerate(out["formats"] + out.get("from_other_topics", [])):
                    say = {"answer_id": out["answer_id"], "item_id": f["id"]}
                    w.call("report_result", outcome="useful" if i % 2 else "not_useful", **say)
                    w.call("report_result", outcome="posted", posted_url=f"https://tiktok.com/v/{i}", views=10**7, **say)
            list(look())


# ---------------------------------------------------------------------------------------- MCP3: topics and platforms

FOUND = {None: None, "fitness": "fitness", "food": "food", "money": "money", "skincare": "beauty", "qwzx": None}


def travelling(tops):
    return len(set(tops)) >= 3 or "general" in tops


class TestFiltersModel(unittest.TestCase):
    def test_MCP3_topic_platform_and_other_topic_rules_in_many_worlds(self):
        rng, seen = random.Random(2026_12_23), Counter()
        for _ in range(100):
            specs = [(rng.sample(TOPICS, rng.choice([1, 1, 2, 3])), rng.random() < 0.8,
                      [rng.choice(PLATFORMS) for _ in range(rng.randint(1, 3))]) for _ in range(rng.randint(2, 8))]
            with world() as w:
                formats, topics, platform_of = build_formats(specs, blueprint=fit_blueprint())
                w.files(formats)
                for _ in range(5):
                    word, platform = rng.choice(list(FOUND)), rng.choice([None, *PLATFORMS])
                    limit, ideas = rng.choice([1, 2, 3, 6, 10]), rng.random() < 0.25
                    found = FOUND[word]
                    args = {"limit": limit, **({"platform": platform} if platform else {})}
                    if ideas:
                        out = w.call("ideas_for_business", description=FIT_WORDS, **args)
                        seen["ideas, platform, offered"] += bool(platform and out["formats"])
                    else:
                        out = w.call("what_to_film", **args, **({"topic": word} if word else {}))
                    main, other = out["formats"], out.get("from_other_topics", [])
                    for f in main + other:
                        self.assertTrue(f["examples"] or not platform, f)
                        if platform:
                            self.assertEqual({platform_of[v["id"]] for v in f["examples"]}, {platform}, f["id"])
                            self.assertEqual({v["platform"] for v in f["examples"]}, {platform}, f["id"])
                    if ideas:
                        continue
                    if found:
                        self.assertTrue(all(found in topics[f["id"]] for f in main), (word, main))
                        seen["narrow word"] += word == "skincare" and bool(main or other)
                    else:
                        self.assertEqual(other, [], (word, "no topic was found"))
                        seen["no topic found"] += word == "qwzx" and bool(main)
                        continue
                    room = limit - sum(f["evidence"] == "proven" for f in main)
                    self.assertLessEqual(len(other), max(0, min(2, room)), (word, limit, ids_of(main), ids_of(other)))
                    for f in other:
                        self.assertEqual(f["evidence"], "proven", f)
                        self.assertNotIn(found, topics[f["id"]])
                        self.assertTrue(travelling(topics[f["id"]]), (f["id"], topics[f["id"]]))
                    free = [i for i, (tops, proven, plats) in enumerate(specs)
                            if proven and found not in tops and travelling(tops) and platform in (None, *plats)]
                    seen["other shown"] += bool(other)
                    seen["room 0 with candidates"] += bool(free) and room <= 0
                    seen["room 1 with 2 candidates"] += len(free) >= 2 and room == 1
                    seen["3 candidates, room 2 or more"] += len(free) >= 3 and room >= 2
                    seen["two topics stay home"] += any(len(t) == 2 and "general" not in t and found not in t
                                                       for t, _, _ in specs)
        for case, least in (("ideas, platform, offered", 20), ("narrow word", 10), ("no topic found", 10),
                            ("other shown", 40), ("room 0 with candidates", 5), ("room 1 with 2 candidates", 5),
                            ("3 candidates, room 2 or more", 5), ("two topics stay home", 30)):
            self.assertGreaterEqual(seen[case], least, (case, seen))


# ---------------------------------------------------------------------------------------- MCP4: defaults and repeats

class TestLimitsAndRepeats(unittest.TestCase):
    def test_MCP4_without_a_limit_the_defaults_bound_every_list(self):
        with world() as w:
            videos = vids([1.0, 1.1, 1.2, 1.3, 1.4])
            w.files([fmt(f"f{i}", videos, blueprint=fit_blueprint()) for i in range(12)],
                    [P.edit_style(f"e{i}", FOOTAGE, videos) for i in range(12)], videos)
            w.store([{"id": f"s{i}", "title": "gym plan", "author": f"a{i}"} for i in range(30)])
            for tool, args, key, bound in (("what_to_film", {}, "formats", 3), ("how_to_edit", {"footage": FOOTAGE}, "edits", 2),
                                           ("find_videos", {}, "videos", 8),
                                           ("ideas_for_business", {"description": FIT_WORDS}, "formats", 3)):
                items = w.call(tool, **args)[key]
                self.assertTrue(1 <= len(items) <= bound, (tool, len(items), bound))
                self.assertTrue(all(len(x.get("examples", [])) <= 3 for x in items), tool)

    def repeated(self, w):
        """A file in which every format, edit and video stands twice, and the answers of the three tools that read it."""
        a, b = P.video("tt:a", author="a"), P.video("tt:b", author="b")
        own, wide = fmt("own", [a, a, b], blueprint=fit_blueprint()), fmt("wide", [b, b, a], topics=("general",))
        style = P.edit_style("e1", FOOTAGE, [a, a, b, b])
        w.files([own, own, wide, wide], [style, style], [a, a, b, b])
        answers = [w.call("what_to_film", topic="money", limit=10), w.call("how_to_edit", footage=FOOTAGE, limit=5),
                   w.call("ideas_for_business", description=FIT_WORDS, limit=10)]
        lists = [items for out in answers for key in ("formats", "from_other_topics", "edits")
                 for items in [out.get(key)] if items]
        self.assertEqual(len(lists), 4, answers)
        return lists

    def test_MCP4_a_video_repeated_in_a_file_is_shown_once_in_every_list(self):
        with world() as w:
            for items in self.repeated(w):
                for x in items:
                    eids = ids_of(x["examples"])
                    self.assertEqual(len(eids), len(set(eids)), (x["id"], eids))

    def test_MCP4_a_format_or_edit_repeated_in_a_file_is_listed_once(self):
        with world() as w:
            for items in self.repeated(w):
                self.assertEqual(len(ids_of(items)), len(set(ids_of(items))), ids_of(items))


# ---------------------------------------------------------------------------------------- MCP5: a model of find_videos

# None of these words names a topic. Several start, end or sit inside one another.
VOCAB = ["zebra", "zebras", "lantern", "lanternfish", "fish", "pebble", "peb", "walrus", "rus", "quartz", "кофе", "ox", "oxen", "ze", "ru"]
TOPIC_MARK = {"beauty": "skincare routine", "fitness": "gym workout"}
LEFT_OUT = ["pov skit", "aesthetic montage"]  # the format reader leaves these out
FIELDS = ("title", "text", "author", "hook", "happens")


JOINERS = [" ", " ", " ", "-", "_", "/", ". ", "! ", " #"]  # none of these is a letter or a digit


def words_of(text):
    """MCP5: a word is a run of letters and digits."""
    return re.findall(r"[^\W_]+", text.lower())


def one_form(word):
    """MCP5: one last s of a word of 4 or more letters is cut, unless it ends in ss. "news" keeps its s."""
    return word[:-1] if len(word) >= 4 and word[-1] == "s" and word[-2] != "s" and word != "news" else word


def matches(word, part):
    """MCP5: a whole word, the same after the plural s is cut."""
    return one_form(word) == one_form(part)


def model_hits(video, q):
    words = [w for k in FIELDS for w in words_of(video.get(k, ""))]
    return sum(any(matches(w, part) for w in words) for part in {one_form(x) for x in q})


def random_video(rng, i, pool):
    mine = rng.sample(pool, min(len(pool), rng.choice([1, 2, 2, 3, 4])))
    fields = {k: [] for k in FIELDS}
    for word in mine:
        fields[rng.choice(["title", "text", "hook", "happens"])].append(word)
    topic = rng.choice([None, None, "beauty", "fitness"])
    out = rng.random() < 0.12
    def joined(words):
        return "".join((rng.choice(JOINERS) if n else "") + word for n, word in enumerate(words))

    title = " ".join([joined(fields["title"])] * bool(fields["title"]) + ([TOPIC_MARK[topic]] if topic else []) +
                     ([rng.choice(LEFT_OUT)] if out else []))
    author = (rng.choice(VOCAB) if rng.random() < 0.3 else "mk") + "x" + "abcdefghij"[i]
    return {"id": f"s{i}", "title": title.title() or "Untitled", "text": joined(fields["text"]), "author": author,
            "hook": joined(fields["hook"]), "happens": joined(fields["happens"]),
            "views": rng.choice([10, 900_000, 900_000]) if out else rng.choice([10, 49_999, 50_000, 50_000, 60_000, 80_000, 500_000]),
            "age": rng.choice([0.5, 1, 2, 3, 3.01, 5, 7, 7.01, 9, 13, 14, 14.01]),
            "usual": round(rng.uniform(0.5, 50), 1), "platform": rng.choice(["tiktok", "tiktok", "instagram"]),
            "topic": topic, "out": out}


class TestFindModel(unittest.TestCase):
    def test_MCP5_the_words_of_this_file_mean_what_the_model_says(self):
        self.assertEqual(V.classify(" ".join(VOCAB + LEFT_OUT) + " mkx untitled"), V.GENERAL)
        for topic, mark in TOPIC_MARK.items():
            self.assertEqual(V.classify(mark + " zebra walrus"), topic)
        for mark in LEFT_OUT:
            self.assertTrue(F.extract_format_fingerprint({"id": "x", "platform": "tiktok", "title": "Zebra " + mark,
                                                          "text": ""})["excluded"], mark)

    def test_MCP5_find_videos_against_a_small_model(self):
        rng, seen = random.Random(5_2026), Counter()
        for _ in range(90):
            pool = rng.sample(VOCAB, rng.choice([3, 4, 6]))  # one store shares a few words, so matches are common
            pool += rng.choice([["lanternfish", "fish"], ["walrus", "rus"], []])  # one word inside another
            pool = sorted(set(pool))
            videos = [random_video(rng, i, pool) for i in range(rng.randint(2, 10))]
            with world() as w:
                w.now = NOW  # so that an age of exactly `days` is exactly that
                w.files([])
                w.store(videos)
                by_id = {v["id"]: v for v in videos}
                for _ in range(8):
                    query = [rng.choice(pool if rng.random() < 0.8 else VOCAB) for _ in range(rng.choice([1, 2, 2, 3, 3, 4]))]
                    if rng.random() < 0.7:  # words that some stored video really has, so full and partial matches meet
                        one = rng.choice(videos)
                        has = [x for x in VOCAB if model_hits(one, [x])]
                        query = [rng.choice(has or VOCAB) for _ in query]
                    self.one_query(w, rng, seen, videos, by_id, query)
        for case, least in (("full and partial, room left", 25), ("three words, one hit, nothing else", 8),
                            ("exactly half shown", 25), ("left out video would match", 25),
                            ("views equal to the floor shown", 20), ("age equal to the window shown", 8),
                            ("topic filter drops a match", 25), ("inside a word only", 25), ("repeated query word", 40),
                            ("nothing shown, some below the floor", 8), ("more full matches than the limit", 20),
                            ("short word only starts a longer one", 20), ("a hit only punctuation separates", 30),
                            ("partial matches over the limit", 10), ("left out below the floor with every word", 5),
                            ("shown by the plural rule", 10)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def one_query(self, w, rng, seen, videos, by_id, query):
        q = sorted({one_form(x) for x in query})
        days, sort = rng.choice([3, 7, 14, 14]), rng.choice(["views", "newest", "breakout"])
        min_views, limit = rng.choice([0, 50_000, 50_000, 80_000]), rng.choice([1, 1, 2, 8, 25, 25])
        platform, topic = rng.choice([None, None, "tiktok"]), rng.choice([None, None, None, "beauty", "fitness"])
        args = {"query": "  ".join(query).title(), "sort": sort, "min_views": min_views, "days": days, "limit": limit}
        args.update({k: v for k, v in (("platform", platform), ("topic", topic)) if v})
        out = w.call("find_videos", **args)
        got = [by_id[v["id"]] for v in out["videos"]]
        note = out["note"].lower()
        context = (args, [(v["id"], model_hits(v, q), v["views"], v["age"], v["out"]) for v in videos], ids_of(out["videos"]), note)

        def filtered(v):
            return v["age"] <= days and platform in (None, v["platform"]) and topic in (None, v["topic"])

        inside = [v for v in videos if filtered(v) and not v["out"]]
        passing = [v for v in inside if v["views"] >= min_views]
        full = [v for v in passing if model_hits(v, q) == len(q)]
        half = [v for v in passing if model_hits(v, q) >= 1 and 2 * model_hits(v, q) >= len(q)]
        key = {"views": lambda v: v["views"], "newest": lambda v: -v["age"], "breakout": lambda v: v["usual"]}[sort]
        self.assertEqual(len(got), len({v["id"] for v in got}), context)
        self.assertLessEqual(len(got), limit, context)
        for v in got:
            self.assertIn(v, passing, context)
        if full:
            self.assertTrue(all(v in full for v in got), context)
            self.assertEqual(sorted(map(key, got)), sorted(sorted(map(key, full), reverse=True)[:limit]), context)
            self.assertNotRegex(note, r"\bwords?\b.*\bhalf\b|\bnot all\b|\bno video has all\b", context)
        else:
            # all matches up to the limit are returned: all of them when there is room, else as many as fit
            self.assertEqual(len(got), min(limit, len(half)), context)
            if len(half) <= limit:
                self.assertEqual(sorted(v["id"] for v in got), sorted(v["id"] for v in half), context)
            for v in got:
                self.assertIn(v, half, context)
            if got:
                self.assertRegex(note, r"\b(no|not)\b.*\ball\b|\ball\b.*\b(no|not)\b", context)
                self.assertIn("word", note, context)
        for h in {model_hits(v, q) for v in got}:
            keys = [key(v) for v in got if model_hits(v, q) == h]
            self.assertEqual(keys, sorted(keys, reverse=True), context)
        below = [v for v in inside if v["views"] < min_views and model_hits(v, q) == len(q)]
        if not got and below:
            self.assertRegex(note, rf"\b{len(below)}\b", context)
        seen["full and partial, room left"] += bool(full) and len(full) < limit and any(v not in full for v in half)
        seen["three words, one hit, nothing else"] += (len(q) == 3 and not half and
                                                       any(model_hits(v, q) == 1 for v in passing))
        seen["exactly half shown"] += not full and any(2 * model_hits(v, q) == len(q) for v in got)
        seen["left out video would match"] += any(
            v["out"] and filtered(v) and v["views"] >= min_views and 2 * model_hits(v, q) >= len(q) for v in videos)
        seen["views equal to the floor shown"] += any(v["views"] == min_views for v in got)
        seen["age equal to the window shown"] += any(v["age"] == days for v in got)
        seen["topic filter drops a match"] += bool(topic) and any(
            v["topic"] != topic and not v["out"] and model_hits(v, q) == len(q) for v in videos)
        seen["inside a word only"] += any(
            any(x in " ".join(v[k] for k in FIELDS).lower() and not model_hits(v, [x]) for x in q) for v in passing)
        texts = [[w for k in FIELDS for w in words_of(v[k])] for v in passing]
        seen["short word only starts a longer one"] += any(
            len(x) <= 2 and x not in words and any(w.startswith(x) for w in words) for words in texts for x in q)
        seen["a hit only punctuation separates"] += any(
            model_hits(v, [x]) and not any(matches(w, x) for k in FIELDS for w in v[k].lower().split())
            for v in passing for x in q)
        seen["partial matches over the limit"] += not full and len(half) > limit
        seen["left out below the floor with every word"] += any(
            v["out"] and filtered(v) and v["views"] < min_views and model_hits(v, q) == len(q) for v in videos)
        seen["repeated query word"] += len(query) > len(q)
        seen["shown by the plural rule"] += any(
            model_hits(v, [x]) and x not in [w for k in FIELDS for w in words_of(v[k])] for v in got for x in query)
        seen["nothing shown, some below the floor"] += not got and bool(below)
        seen["more full matches than the limit"] += len(full) > limit


class TestFindClauses(unittest.TestCase):
    def find(self, videos, **args):
        with world() as w:
            w.files([])
            w.store([{"author": "mk" + "abcdefghijklmnopqrstuvwxyz"[i % 26], **v} for i, v in enumerate(videos)])
            return w.call("find_videos", **args)

    def test_MCP5_each_of_the_five_places_is_searched(self):
        for place in FIELDS:
            video = {"id": "s1", "title": "plain", place: "Zebras"}
            self.assertEqual(ids_of(self.find([video], query="zebra")["videos"]), ["s1"], place)

    def test_MCP5_a_word_must_be_a_whole_word_and_counts_once(self):
        video = {"id": "s1", "title": "lanternfish zebra"}
        self.assertEqual(self.find([video], query="fish")["videos"], [], "fish starts no word")
        self.assertEqual(self.find([video], query="lantern")["videos"], [], "lantern only starts a word")
        self.assertEqual(self.find([video], query="zebra walrus quartz")["videos"], [], "one of three words")
        self.assertEqual(self.find([video], query="zebra zebra walrus quartz pebble")["videos"], [], "one of four words")
        self.assertEqual(ids_of(self.find([video], query="walrus walrus walrus zebra")["videos"]), ["s1"], "one of two")

    def test_MCP5_a_word_of_one_or_two_characters_is_the_whole_word(self):
        for short, longer in (("ai", "air"), ("a", "apple"), ("7", "75"), ("ox", "oxen"), ("ze", "zebra")):
            with self.subTest(short=short):
                videos = [{"id": "s1", "title": f"{longer} plain"}, {"id": "s2", "title": f"plain {short}"}]
                self.assertEqual(ids_of(self.find(videos, query=short)["videos"]), ["s2"])
        for i, title in enumerate(("plain-ai!", "AI_tools", "(ai)", "new,ai/now")):
            with self.subTest(title=title):
                self.assertEqual(ids_of(self.find([{"id": f"s{i}", "title": title}], query="ai")["videos"]), [f"s{i}"])
        for part, word in (("air", "airline"), ("rus", "russet"), ("zeb", "zebra"), ("app", "apply"), ("app", "appetizer"),
                           ("new", "news"), ("news", "new"), ("ga", "gas"), ("glas", "glass")):
            with self.subTest(part=part, word=word):
                self.assertEqual(self.find([{"id": "s1", "title": word}], query=part)["videos"], [])
        for part, word in (("app", "apps"), ("apps", "app"), ("zebra", "Zebras!"), ("news", "news"), ("glass", "glass")):
            with self.subTest(part=part, word=word):
                self.assertEqual(ids_of(self.find([{"id": "s1", "title": word}], query=part)["videos"]), ["s1"])
        out = self.find([{"id": "s1", "title": "zebra air"}], query="zebra ai")
        self.assertEqual(ids_of(out["videos"]), ["s1"])
        self.assertIn("word", out["note"].lower(), "ai is not air, so not all words matched")
        both = [{"id": "s1", "title": "walrus then zebra"}, {"id": "s2", "title": "zebra"}]
        self.assertEqual(ids_of(self.find(both, query="zebra-walrus")["videos"]), ["s1"], "two words in the query")

    def test_MCP5_a_word_that_ends_in_ss_is_not_the_word_of_three_letters(self):
        for long, short in (("mass", "mas"), ("lass", "las")):
            for word, other in ((long, short), (short, long)):
                with self.subTest(query=word, stored=other):
                    videos = [{"id": "s1", "title": f"plain {other}"}, {"id": "s2", "title": f"plain {word}"}]
                    self.assertEqual(ids_of(self.find(videos, query=word)["videos"]), ["s2"])
                    self.assertEqual(self.find(videos[:1], query=word)["videos"], [])

    def test_MCP5_all_matches_up_to_the_limit_are_returned(self):
        for title, count in (("zebra walrus", 30), ("zebra", 12)):  # full matches, then partial ones
            videos = [{"id": f"s{i}", "title": title} for i in range(count)]
            for i, video in enumerate(videos):
                video["author"] = "same" if i % 2 else f"maker{i}"
            for limit in (8, 25):
                with self.subTest(title=title, limit=limit):
                    got = ids_of(self.find(videos, query="zebra walrus", limit=limit)["videos"])
                    self.assertEqual(len(got), min(limit, count))
                    self.assertEqual(len(got), len(set(got)))

    def test_MCP5_a_left_out_video_is_in_no_count_of_the_note(self):
        def make(n, start, title, views):
            return [{"id": f"s{start + i}", "title": title, "views": views, "author": f"q{start}x{i}"} for i in range(n)]

        left = (make(13, 500, "zebra walrus skincare routine pov skit", 100) +
                make(11, 600, "zebra walrus skincare routine aesthetic montage", 900_000))
        for video in (left[0], left[-1]):
            self.assertTrue(F.extract_format_fingerprint({**video, "platform": "tiktok", "text": ""})["excluded"])
        cases = {"nothing stored but left out ones": ([], {}),
                 "full matches below the floor": (make(4, 0, "zebra walrus", 100), {}),
                 "a partial match shown": (make(1, 0, "zebra", 60_000), {}),
                 "a full match shown": (make(2, 0, "zebra walrus", 60_000), {}),
                 "a narrow topic": (make(3, 0, "zebra walrus skincare routine", 100), {"topic": "skincare"})}
        for name, (videos, extra) in cases.items():
            with self.subTest(case=name):
                without = self.find(videos, query="zebra walrus", **extra)
                beside = self.find(videos + left, query="zebra walrus", **extra)
                self.assertEqual(ids_of(beside["videos"]), ids_of(without["videos"]))
                self.assertEqual(beside["note"], without["note"])

    def test_MCP5_views_equal_to_min_views_are_enough(self):
        videos = [{"id": "s1", "title": "zebra", "views": 70_000}, {"id": "s2", "title": "zebra", "views": 69_999}]
        self.assertEqual(ids_of(self.find(videos, query="zebra", min_views=70_000)["videos"]), ["s1"])
        videos = [{"id": "s1", "title": "zebra", "views": 50_000}]
        self.assertEqual(ids_of(self.find(videos, query="zebra")["videos"]), ["s1"], "the default floor is 50000")

    def test_MCP5_the_note_counts_only_what_the_floor_alone_hides(self):
        def many(n, start, **kw):
            return [{"id": f"s{start + i}", "title": "zebra walrus", "views": 100, "author": f"m{start}x{i}", **kw}
                    for i in range(n)]

        videos = (many(17, 0) + many(4, 100, age=10) + many(5, 200, platform="instagram") +
                  [{**v, "title": "zebra", "author": v["author"] + "q"} for v in many(6, 300)])
        out = self.find(videos, query="zebra walrus", days=7, platform="tiktok")
        self.assertEqual(out["videos"], [])
        self.assertRegex(out["note"], r"\b17\b")
        for wrong in (21, 22, 23, 26, 32):
            self.assertNotRegex(out["note"], rf"\b{wrong}\b")

    def test_MCP5_a_narrow_topic_word_is_named_in_every_kind_of_answer(self):
        videos = [{"id": "s1", "title": "skincare routine zebra"}, {"id": "s2", "title": "gym workout walrus"},
                  {"id": "s3", "title": "skincare routine quartz", "views": 100}]
        for narrow, topic in (("skincare", "beauty"), ("gym", "fitness")):
            for query, extra in ((None, None), ("zebra pebble", "word"), ("quartz", None), ("lantern", None)):
                out = self.find(videos, topic=narrow, **({"query": query} if query else {}))
                self.assertIn(topic, out["note"].lower(), (narrow, query, out["note"]))
                if query == "zebra pebble" and narrow == "skincare":
                    self.assertEqual(ids_of(out["videos"]), ["s1"])
                    self.assertIn("word", out["note"].lower(), "the partial match must still be said")
                if query == "quartz" and narrow == "skincare":
                    self.assertRegex(out["note"], r"\b1\b", "one video with the word is below the floor")

    def test_MCP5_a_video_the_format_reader_leaves_out_is_never_shown(self):
        videos = [{"id": "s1", "title": "zebra walrus pov skit", "views": 9_000_000},
                  {"id": "s2", "title": "zebra walrus aesthetic montage", "views": 8_000_000},
                  {"id": "s3", "title": "zebra", "views": 60_000}]
        for video in videos[:2]:
            self.assertTrue(F.extract_format_fingerprint({**video, "platform": "tiktok", "text": ""})["excluded"])
        for sort in ("views", "newest", "breakout"):
            self.assertEqual(ids_of(self.find(videos, sort=sort)["videos"]), ["s3"], sort)
        for video in self.find(videos, query="zebra walrus")["videos"]:
            self.assertEqual(video["id"], "s3")

    def test_MCP5_a_left_out_video_does_not_hide_the_partial_matches(self):
        videos = [{"id": "s1", "title": "zebra walrus pov skit", "views": 9_000_000}, {"id": "s3", "title": "zebra"}]
        out = self.find(videos, query="zebra walrus")
        self.assertEqual(ids_of(out["videos"]), ["s3"], "the only full match is one that is never shown: " + out["note"])
        self.assertIn("word", out["note"].lower())


# ---------------------------------------------------------------------------------------- MCP6: the other lists

class TestSourceEverywhere(unittest.TestCase):
    def test_MCP6_other_topics_and_business_ideas_show_web_links_only(self):
        for bad in ODD_URLS[2:]:
            with self.subTest(url=bad), world() as w:
                videos = [{**P.video("tt:bad", author="a"), "url": bad}, P.video("tt:good", author="b")]
                w.files([fmt("own", videos, blueprint=fit_blueprint()), fmt("wide", videos, topics=("general",))])
                film = w.call("what_to_film", topic="money", limit=10)
                ideas = w.call("ideas_for_business", description=FIT_WORDS, limit=10)
                for items in (film["formats"], film["from_other_topics"], ideas["formats"]):
                    shown = [v for x in items for v in x["examples"]]
                    self.assertIn("tt:good", ids_of(shown))
                    for v in shown:
                        self.assertIn(urlsplit(v["url"]).scheme.lower(), ("http", "https"), v)


# ---------------------------------------------------------------------------------------- MCP7: every address

MIXED = [["93.184.216.34", "10.0.0.5"], ["10.0.0.5", "93.184.216.34"], ["93.184.216.34", "127.0.0.1"],
         ["93.184.216.34", "169.254.169.254"], ["93.184.216.34", "192.168.0.2"], ["93.184.216.34", "::1"],
         ["93.184.216.34", "fe80::1"], ["93.184.216.34", "fd00::5"], ["2606:4700::1111", "172.16.0.9"]]


class TestEveryAddress(unittest.TestCase):
    def test_MCP7_a_name_with_one_private_address_is_refused_before_any_request(self):
        for addresses in MIXED:
            with self.subTest(addresses=addresses), world() as w:
                w.files([fmt("f1", vids([1.0]))])
                net = Network(hosts={"mixed.example": addresses})
                with net.on(), self.assertRaises(M.ToolError, msg=addresses):
                    w.call("ideas_for_business", url="http://mixed.example/")
                self.assertEqual((net.tried, net.programs), ([], []), addresses)

    def test_MCP7_a_name_with_only_public_addresses_is_read(self):
        with world() as w, web_server() as (port, seen):
            w.files([fmt("f1", vids([1.0]))])
            net = Network(hosts={"two.example": ["93.184.216.34", "93.184.216.35"]},
                          route={"93.184.216.34": port, "93.184.216.35": port})
            with net.on():
                w.call("ideas_for_business", url="http://two.example/")
            self.assertIn("/", seen, "the check above is only worth something if a public name is read")

    def test_MCP7_redirects_and_links_to_a_mixed_name_are_not_followed(self):
        for addresses in (MIXED[0], MIXED[1], MIXED[5]):
            for way in ("redirect", "link"):
                pages = {}
                with self.subTest(addresses=addresses, way=way), world() as w, web_server(pages) as (port, seen):
                    w.files([fmt("f1", vids([1.0]))])
                    if way == "redirect":
                        pages[("public.example", "/")] = ("to", "http://mixed.example/internal-secret")
                    else:
                        pages[("public.example", "/")] = ("html", home_page(["http://mixed.example/about"]))
                        pages[("public.example", "/about")] = ("to", "http://mixed.example/internal-secret")
                        pages[("public.example", "/pricing")] = ("to", "http://mixed.example/internal-secret")
                    net = Network(hosts={"public.example": "93.184.216.36", "mixed.example": addresses},
                                  route={"93.184.216.36": port, "93.184.216.34": port})
                    with net.on(), contextlib.suppress(M.ToolError):
                        w.call("ideas_for_business", url="http://public.example/")
                    self.assertIn("/", seen)
                    self.assertEqual([a for a in net.tried if a[0] != "93.184.216.36"], [])
                    self.assertNotIn("/internal-secret", seen)

    def test_MCP7_the_topic_of_a_url_is_the_topic_of_its_words(self):
        with world() as w, web_server() as (port, seen):  # the page says "Gym workout classes"
            words = "gym workout classes pagemarkerzz"
            bp = {"hook_template": words, "visual_structure": words, "beats": [words], "payoff": words}
            w.files([fmt("own", vids([1.0]), topics=("fitness",), blueprint=bp),
                     fmt("food", vids([1.0]), topics=("food", "money"), blueprint=bp)])
            net = Network(hosts={"public.example": "93.184.216.34"}, route={"93.184.216.34": port})
            with net.on():
                out = w.call("ideas_for_business", url="http://public.example/", limit=10)
            self.assertEqual(ids_of(out["formats"]), ["own"], out)


HOMES = {"public.example": "93.184.216.34", "second.example": "93.184.216.35"}


class Reply:
    """What urllib hands back, when a server's refusal arrives as an ordinary reply."""

    def __init__(self, url, status, body):
        self.url, self.status, self.code, self.body = url, status, status, body.encode("utf-8")
        self.headers = Message()
        self.headers["Content-Type"] = "text/html; charset=utf-8"

    def read(self, n=-1):
        return self.body if n is None or n < 0 else self.body[:n]

    def geturl(self):
        return self.url

    def getcode(self):
        return self.status

    def info(self):
        return self.headers

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeSite:
    """The web and the curl program, replaced from the outside: no socket is opened and no program is started.

    `first` maps (host, path) to what urllib gets: a status number or a page. `second` maps (host, path) to what
    curl gets: ("to", url) or ("html", body). `asked` holds (way, url) for every address that got a request.
    """

    def __init__(self, first, second, style):
        self.first, self.second, self.style, self.asked = first, second, style, []

    @staticmethod
    def key(url):
        parts = urlsplit(url)
        return parts.hostname, parts.path or "/"

    def opened(self, request, data=None, timeout=None):
        url = request if isinstance(request, str) else request.full_url
        self.asked.append(("urllib", url))
        found = self.first.get(self.key(url), 404)
        if isinstance(found, str):
            return Reply(url, 200, found)
        if self.style == "reply" and found in (403, 429):
            return Reply(url, found, "<html><body>refused</body></html>")
        raise urllib.error.HTTPError(url, found, "refused", Message(), io.BytesIO(b""))

    def curl(self, args, *a, **kw):
        args = [str(x) for x in args]
        if os.path.basename(args[0]) != "curl":
            raise FileNotFoundError("no other programs in tests")
        follow = any(x.startswith("--location") or (re.match(r"-[A-Za-z]", x) and "L" in x) for x in args[1:]
                     if x.startswith("-"))
        url = [x for x in args[1:] if x.lower().startswith(("http://", "https://"))][-1]
        write = args[args.index("-w") + 1] if "-w" in args else ""
        for _ in range(10):
            self.asked.append(("curl", url))
            kind, value = self.second.get(self.key(url), ("status", 404))
            if kind == "to" and follow:
                url = urljoin(url, value)
                continue
            if kind == "status":
                return subprocess.CompletedProcess(args, 22, b"", b"refused")
            code, body = ("302", "<html><body>moved</body></html>") if kind == "to" else ("200", value)
            for name, text in (("url_effective", url), ("http_code", code), ("response_code", code),
                               ("redirect_url", value if kind == "to" else "")):
                write = write.replace("%{" + name + "}", text)
            out = (body + write).encode("utf-8")
            return subprocess.CompletedProcess(args, 0, out.decode() if kw.get("text") else out, b"")
        return subprocess.CompletedProcess(args, 47, b"", b"too many redirects")

    @contextlib.contextmanager
    def on(self):
        net = Network(hosts={**HOMES, **INWARD, "mixed.example": ["93.184.216.34", "10.0.0.5"]})
        which = shutil.which
        with net.on(), mock.patch.object(urllib.request.OpenerDirector, "open", self.opened), \
                mock.patch.object(shutil, "which", lambda n, *a, **k: "/usr/bin/curl" if n == "curl" else which(n, *a, **k)), \
                mock.patch.object(subprocess, "run", self.curl):
            yield net

    def inward(self):
        return [(way, url) for way, url in self.asked if urlsplit(url).hostname not in HOMES]

    def by(self, way):
        return [url for w, url in self.asked if w == way]


CURL_CASES = [(code, style) for code in (403, 429) for style in ("error", "reply")]
INSIDE = ["http://127.0.0.1/internal-secret", "http://localhost/internal-secret", "http://[::1]/internal-secret",
          "http://intranet.example/internal-secret", "http://meta.example/internal-secret",
          "http://mixed.example/internal-secret", "http://10.0.0.7/internal-secret"]
GYM_PAGE = home_page([])


class TestSecondWay(unittest.TestCase):
    """MCP7 when a site answers 403 or 429 and is read a second time with curl."""

    def visit(self, site, w, url="http://public.example/"):
        with site.on() as net:
            try:
                out = w.call("ideas_for_business", url=url)
            except M.ToolError:
                out = None
        self.assertEqual(net.tried, [], "a socket was opened past the stand-ins")
        return out

    def test_MCP7_the_second_way_reads_a_public_page(self):
        for code, style in CURL_CASES:
            with self.subTest(code=code, style=style), world() as w:
                w.files([fmt("f1", vids([1.0]))])
                site = FakeSite({("public.example", "/"): code}, {("public.example", "/"): ("html", GYM_PAGE)}, style)
                out = self.visit(site, w)
                self.assertTrue(site.by("curl"), "the harness must reach the second way")
                self.assertIsNotNone(out)
                self.assertEqual(out["business"]["topic"], "fitness", out)

    def test_MCP7_the_second_way_follows_no_redirect_to_a_private_host(self):
        for code, style in CURL_CASES:
            for target in INSIDE:
                for hops in ([], ["http://second.example/step"]):
                    with self.subTest(code=code, style=style, target=target, hops=hops), world() as w:
                        w.files([fmt("f1", vids([1.0]))])
                        chain = ["http://public.example/", *hops, target]
                        second = {FakeSite.key(a): ("to", b) for a, b in zip(chain, chain[1:])}
                        site = FakeSite({("public.example", "/"): code, ("second.example", "/step"): code}, second, style)
                        self.visit(site, w)
                        self.assertTrue(site.by("curl"), "the harness must reach the second way")
                        self.assertEqual(site.inward(), [], site.asked)

    def test_MCP7_a_refused_further_page_is_not_followed_inward_either(self):
        for code, style in CURL_CASES:
            for target in (INSIDE[0], INSIDE[5]):
                with self.subTest(code=code, style=style, target=target), world() as w:
                    w.files([fmt("f1", vids([1.0]))])
                    first = {("public.example", "/"): home_page(FURTHER), **{("public.example", p): code for p in FURTHER}}
                    second = {("public.example", p): ("to", target) for p in FURTHER}
                    site = FakeSite(first, second, style)
                    self.visit(site, w)
                    self.assertTrue(site.by("curl"), ("the harness must reach the second way", site.asked))
                    self.assertEqual(site.inward(), [], site.asked)

    def test_MCP7_a_private_host_is_not_given_to_the_second_way(self):
        for url in ("http://127.0.0.1/", "http://mixed.example/", "http://intranet.example/"):
            with self.subTest(url=url), world() as w:
                w.files([fmt("f1", vids([1.0]))])
                site = FakeSite({}, {}, "error")
                self.assertIsNone(self.visit(site, w, url))
                self.assertEqual(site.asked, [])


# ---------------------------------------------------------------------------------------- MCP8: whose age

class TestWhoseAge(unittest.TestCase):
    def test_MCP8_find_videos_ages_the_store_and_the_others_age_the_page_files(self):
        calls = [("what_to_film", {}), ("how_to_edit", {"footage": FOOTAGE}),
                 ("ideas_for_business", {"description": FIT_WORDS}), ("find_videos", {})]
        for files_old, store_old in ((100, 1), (1, 100)):
            with self.subTest(files_old=files_old, store_old=store_old), world() as w:
                videos = vids([6.0])
                w.files([fmt("f1", videos, blueprint=fit_blueprint())], [P.edit_style("e1", FOOTAGE, videos)], videos,
                        made=NOW - files_old * 3600)
                w.store([{"id": "s1", "title": "gym plan", "age": 6, "fetched": NOW - store_old * 3600}])
                w.now = NOW
                replies = serve(w.research(), [all_req(i, n, a) for i, (n, a) in enumerate(calls)])
                for (tool, _), reply in zip(calls, replies):
                    hours = store_old if tool == "find_videos" else files_old
                    data = reply["result"]["structuredContent"]
                    self.assertAlmostEqual(data["data_age_hours"], hours, delta=0.51, msg=tool)
                    self.assertEqual(data["stale"], hours > 48, tool)
                    if hours > 48:
                        self.assertIn("STALE", reply["result"]["content"][0]["text"], tool)


# ---------------------------------------------------------------------------------------- MCP9: the rest

A = {"answer_id": "a_0000000000", "item_id": "x"}
WRONG = {
    "what_to_film": ({}, {"topic": [5], "platform": ["x", 1], "days": [5, 0, "14", 14.5], "limit": [0, 11, 2.5, "3", True]}),
    "how_to_edit": ({}, {"footage": [5], "about": [5, "x" * 501], "seconds": [0, -1, "30", True], "has_speech": [1, "no"],
                         "days": [4], "limit": [0, 6, "2"]}),
    "find_videos": ({}, {"query": [5, "x" * 101], "topic": [["a"]], "platform": ["vine"], "days": [30],
                         "min_views": [-1, 1.5, "5"], "sort": ["best", 1], "limit": [0, 26, "8"]}),
    "ideas_for_business": ({}, {"url": [5], "description": [5, "x" * 2001], "platform": ["x"], "limit": [0, 11]}),
    "request_research": ({"search_words": "ai demo"}, {"search_words": [5, ""], "topic": [5]}),
    "report_result": ({**A, "outcome": "posted", "posted_url": "https://tiktok.com/v/1"},
                      {"answer_id": [5], "item_id": [5], "outcome": ["liked", 1], "posted_url": [5], "views": [-1, 1.5, "3"]}),
    "research_status": ({}, {}),
}
RIGHT = [("what_to_film", {"topic": "", "platform": None, "days": None, "limit": None}), ("what_to_film", {"limit": 10, "days": 21}),
         ("what_to_film", {"limit": 1, "days": 3}), ("how_to_edit", {"limit": 5, "about": "x" * 500, "seconds": 0.5}),
         ("how_to_edit", {"footage": "", "about": "", "seconds": None, "has_speech": None}), ("find_videos", {"limit": 25, "min_views": 0}),
         ("find_videos", {"query": "x" * 100, "topic": "", "platform": "", "limit": 1}),
         ("ideas_for_business", {"description": "gym " * 500, "limit": 10, "url": ""})]


class TestProtocolTables(unittest.TestCase):
    def one(self, w, name, args):
        replies = serve(w.research(), [tool_req(7, name, args)])
        self.assertEqual([r.get("id") for r in replies], [7], replies)
        self.assertNotIn("error", replies[0], (name, args))
        return replies[0]["result"]

    def test_MCP9_a_wrong_argument_is_a_tool_error_that_names_it(self):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            for tool, (base, wrong) in WRONG.items():
                for name, values in [*wrong.items(), ("no_such_argument", [1])]:
                    for value in values:
                        result = self.one(w, tool, {**base, name: value})
                        self.assertTrue(result.get("isError"), (tool, name, str(value)[:30], result))
                        self.assertIn(name, result["content"][0]["text"], (tool, name, str(value)[:30]))

    def test_MCP9_values_at_the_edge_of_their_range_are_accepted(self):
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            for tool, args in RIGHT:
                result = self.one(w, tool, args)
                self.assertFalse(result.get("isError"), (tool, str(args)[:80], result))

    def test_MCP9_initialize_answers_with_the_right_version(self):
        with world() as w:
            for asked, want in [*zip(VERSIONS[:4], VERSIONS[:4]), ("2099-01-01", "2025-11-25"), ("2024-10-07", "2025-11-25")]:
                reply = serve(w.research(), [req(1, "initialize", {"protocolVersion": asked})])[0]
                self.assertEqual(reply["result"]["protocolVersion"], want, asked)
            for line in (req(1, "initialize", {}), req(1, "initialize")):
                self.assertEqual(serve(w.research(), [line])[0]["result"]["protocolVersion"], "2025-11-25")

    def test_MCP9_params_that_are_not_an_object_are_invalid_for_every_method(self):
        with world() as w:
            for method in ("ping", "tools/list", "tools/call", "initialize"):
                for params in ([1], 3, "x", True):
                    replies = serve(w.research(), [req(5, method, params), req(6, "ping")])
                    self.assertEqual([r["id"] for r in replies], [5, 6], (method, params, replies))
                    self.assertEqual(replies[0].get("error", {}).get("code"), -32602, (method, params, replies[0]))

    def test_MCP9_messages_about_trouble_stay_off_standard_output(self):
        with world() as w:
            w.files([fmt("f1", vids([0.5]), blueprint=fit_blueprint())])
            os.makedirs(os.path.dirname(w.db_path))
            with open(w.db_path, "wb") as fh:
                fh.write(b"this is not a database " * 100)
            lines = [all_req(1, "what_to_film"), all_req(2, "find_videos"), tool_req(3, "research_status"),
                     all_req(4, "ideas_for_business", {"description": FIT_WORDS}), b"nonsense\n", req(5, "ping")]
            env = _safe_env.subproc_env({"OCR_DB": w.db_path, "PYTHONPATH": _safe_env.ROOT})
            done = subprocess.run([sys.executable, "-m", "researcher", "mcp", "--out-dir", w.out], input=b"".join(lines),
                                  capture_output=True, timeout=60, env=env, cwd=w.dir)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            replies = [json.loads(x) for x in done.stdout.decode("utf-8").split("\n") if x]
            self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4, None, 5], done.stdout)
            self.assertTrue(all(r["jsonrpc"] == "2.0" for r in replies))


# ---------------------------------------------------------------------------------------- MCP11: a locked store

class TestLockedStore(unittest.TestCase):
    def test_MCP11_a_locked_store_holds_an_answer_at_most_15_seconds(self):
        calls = [c for c in TestForgotten.CALLS if c[0] != "find_videos"]  # the three file tools
        # the product's own connect: its wait for a lock is what is timed here, not the helper's
        with world() as w, mock.patch.object(D, "connect", REAL_CONNECT):
            TestForgotten.setup_world(self, w)
            good = {name: w.call(name, **args) for name, args in calls}
            results, held = {}, {}

            def ask(name, args):
                started = time.monotonic()
                results[name] = serve(w.research(), [all_req(1, name, args)])[0].get("result")
                held[name] = time.monotonic() - started

            holder = sqlite3.connect(w.db_path, isolation_level=None)
            try:
                holder.execute("BEGIN EXCLUSIVE")
                probe = sqlite3.connect(w.db_path, timeout=0)
                with contextlib.closing(probe), self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    probe.execute("SELECT * FROM answers").fetchall()  # the lock keeps readers out too
                # side by side, so that the three tools cost one wait and not three
                threads = [threading.Thread(target=ask, args=c, daemon=True) for c in calls]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(25)
                late = [t for t in threads if t.is_alive()]
            finally:
                holder.close()  # gives the lock back, so that a call that still waits can end
                for t in threading.enumerate():
                    if t is not threading.current_thread() and t.daemon:
                        t.join(60)
            self.assertEqual(late, [], f"still waiting after 25 seconds: {sorted(n for n, _ in calls)}, took {held}")
            for name, _ in calls:
                with self.subTest(tool=name):
                    self.assertLessEqual(held[name], 15.5, held)  # half a second for the work itself
                    result = results[name]
                    self.assertTrue(result and not result.get("isError"), result)
                    after = result["structuredContent"]
                    self.assertIsNone(after["answer_id"])
                    self.assertEqual({**after, "answer_id": 0}, {**json.loads(json.dumps(good[name])), "answer_id": 0})


# ---------------------------------------------------------------------------------------- MCP10: refused and empty calls

class TestPrivacyOfRefusals(unittest.TestCase):
    def test_MCP10_words_of_calls_that_fail_or_find_nothing_are_not_kept(self):
        mark = "qzvkmarker"
        with world() as w:
            w.files([fmt("f1", vids([1.0]))])
            w.store([{"id": "s1", "title": "gym plan"}])
            net = Network(hosts={"down.example": "93.184.216.34", "inside.example": "10.0.0.1"})
            with net.on():
                for tool, args in (("how_to_edit", {"about": f"{mark}about " + "x" * 500}),
                                   ("how_to_edit", {"footage": FOOTAGE, "about": f"{mark}about", "limit": 0}),
                                   ("how_to_edit", {"about": f"{mark}nofootage"}),
                                   ("find_videos", {"query": f"{mark}query " + "x" * 100}),
                                   ("find_videos", {"query": f"{mark}nothingfound"}),
                                   ("find_videos", {"query": f"{mark}narrow", "topic": "skincare"}),
                                   ("ideas_for_business", {"description": f"{mark}desc " + "x" * 2000}),
                                   ("ideas_for_business", {"description": f"{mark}both", "url": f"http://down.example/{mark}both"}),
                                   ("ideas_for_business", {"url": f"http://down.example/{mark}down"}),
                                   ("ideas_for_business", {"url": f"http://inside.example/{mark}inside"}),
                                   ("request_research", {"search_words": "plain words", "topic": f"{mark}topic"})):
                    with contextlib.suppress(M.ToolError):
                        w.call(tool, **args)
            w.call("request_research", search_words="kept words here")
            folder = os.path.dirname(w.db_path)
            data = b"".join(open(os.path.join(folder, n), "rb").read() for n in os.listdir(folder)).lower()
            self.assertIn(b"kept words here", data)
            for text in (mark, "down.example", "inside.example"):
                self.assertNotIn(text.encode(), data, text)


# ---------------------------------------------------------------------------------------- MCP3: the platform default

NAMED = ("instagram", "tiktok", "youtube", "all")


def mixed_world(w, specs, edit_platforms, stored_platforms):
    """Formats, one edit style per footage clip list and stored videos, on the platforms that are given."""
    formats, topics, platform_of = build_formats(specs, blueprint=fit_blueprint())
    refs = [P.video(f"r{i}", platform=p, author=f"e{i}", age=1.0 + i * 0.1) for i, p in enumerate(edit_platforms)]
    w.files(formats, [P.edit_style("e1", FOOTAGE, refs)], refs)
    w.store([{"id": f"s{i}", "title": "budget money tips", "platform": p, "author": f"a{i}", "views": 100_000 + i}
             for i, p in enumerate(stored_platforms)])
    platform_of.update({v["id"]: v["platform"] for v in refs})
    platform_of.update({f"s{i}": p for i, p in enumerate(stored_platforms)})
    return platform_of


DEFAULT_CALLS = [("what_to_film", {"limit": 10}), ("how_to_edit", {"footage": FOOTAGE, "limit": 5}),
                 ("find_videos", {"limit": 25}), ("ideas_for_business", {"description": "budget money tips", "limit": 10})]


def without_id(out):
    return {k: v for k, v in out.items() if k != "answer_id"}


class TestPlatformDefault(unittest.TestCase):
    def test_MCP3_tools_list_offers_four_platforms_and_instagram_is_the_default(self):
        with world() as w:
            tools = serve(w.research(), [req(1, "tools/list")])[0]["result"]["tools"]
            schemas = {t["name"]: t["inputSchema"]["properties"].get("platform") for t in tools}
            for name in RESEARCH:
                self.assertEqual(sorted(schemas[name]["enum"]), sorted(NAMED), name)
                self.assertEqual(schemas[name].get("default"), "instagram", name)
            self.assertEqual(sorted(n for n, s in schemas.items() if s), sorted(RESEARCH))

    def test_MCP3_without_a_platform_every_tool_answers_for_instagram_and_all_means_no_filter(self):
        rng, seen = random.Random(3_2026), Counter()
        for _ in range(60):
            specs = [(["money"], rng.random() < 0.8, [rng.choice(PLATFORMS) for _ in range(rng.randint(1, 3))])
                     for _ in range(rng.randint(1, 6))]
            edits = [rng.choice(PLATFORMS) for _ in range(rng.randint(1, 5))]
            stored_on = [rng.choice(PLATFORMS) for _ in range(rng.randint(1, 8))]
            with world() as w:
                platform_of = mixed_world(w, specs, edits, stored_on)
                for tool, args in DEFAULT_CALLS:
                    plain = w.ask(tool, **args)
                    self.assertEqual(plain["platform"], "instagram", tool)
                    for unset in (None, "", "instagram"):
                        self.assertEqual(without_id(w.ask(tool, platform=unset, **args)), without_id(plain),
                                         (tool, unset))
                    reply = serve(w.research(), [tool_req(1, tool, args)])[0]["result"]
                    self.assertEqual(without_id(reply["structuredContent"]), without_id(plain), tool)
                    shown = [v for _, v in seen_videos(tool, plain)]
                    self.assertEqual({platform_of[v["id"]] for v in shown} - {"instagram"}, set(), (tool, specs))
                    every = w.ask(tool, platform="all", **args)
                    self.assertIsNone(every["platform"], tool)
                    wide = {v["id"] for _, v in seen_videos(tool, every)}
                    seen[tool, "instagram shown"] += bool(shown)
                    seen[tool, "all shows another platform"] += any(platform_of[i] != "instagram" for i in wide)
                    seen[tool, "only other platforms stored"] += bool(wide) and not shown
                    if tool == "find_videos":  # nothing but the platform can hide one of these
                        self.assertEqual(wide, {f"s{i}" for i in range(len(stored_on))})
                        self.assertEqual({v["id"] for v in shown},
                                         {f"s{i}" for i, p in enumerate(stored_on) if p == "instagram"})
                    if tool == "how_to_edit":
                        self.assertEqual(bool(wide), True, "a clip of this footage is in the file")
                        self.assertEqual(bool(shown), "instagram" in edits)
                    if tool in ("what_to_film", "ideas_for_business"):
                        on_instagram = {f"f{i}" for i, (_, _, plats) in enumerate(specs) if "instagram" in plats}
                        self.assertEqual(set(ids_of(plain["formats"])), on_instagram, (tool, specs))
                        self.assertEqual(set(ids_of(every["formats"])), {f"f{i}" for i in range(len(specs))}, tool)
        for tool, _ in DEFAULT_CALLS:
            for case in ("instagram shown", "all shows another platform", "only other platforms stored"):
                self.assertGreaterEqual(seen[tool, case], 3, (tool, case, seen))

    def test_MCP3_the_note_says_that_the_numbers_of_a_format_count_every_platform(self):
        rng, seen = random.Random(33_2026), Counter()
        said = re.compile(r"\b(every|all)\b[^.]*\bplatforms?\b")
        for _ in range(60):
            specs = [(rng.choice([["money"], ["general"]]), True, [rng.choice(PLATFORMS) for _ in range(rng.randint(1, 3))])
                     for _ in range(rng.randint(1, 4))]
            with world() as w:
                formats, _, _ = build_formats(specs, blueprint=fit_blueprint())
                w.files(formats)
                for platform in (None, *NAMED[:3]):
                    for tool, args in (("what_to_film", {}), ("what_to_film", {"topic": "money"}),
                                       ("ideas_for_business", {"description": "budget money tips"})):
                        out = w.ask(tool, limit=10, **args, **({"platform": platform} if platform else {}))
                        items = out["formats"] + out.get("from_other_topics", [])
                        if not out["formats"]:  # formats of other topics alone have a test of their own, below
                            seen["nothing shown in formats"] += 1
                            continue
                        self.assertRegex(out["note"].lower(), said, (tool, args, platform, specs))
                        for f in items:  # the numbers are those of the file, whatever platform was asked
                            made = formats[int(f["id"][1:])]["evidence"]
                            self.assertEqual((f["passed_50k"], f["videos_checked"], f["creators"], f["creators_past_50k"]),
                                             (made["hits"], made["checked"], made["creators"], made["hit_creators"]))
                        seen["asked " + (platform or "nothing")] += 1
        for case, least in (("asked nothing", 40), ("asked instagram", 40), ("asked tiktok", 40), ("asked youtube", 40),
                            ("nothing shown in formats", 10)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_MCP3_the_note_says_it_also_when_only_formats_of_other_topics_are_shown(self):
        with world() as w:
            w.files([fmt("wide", vids([1.0], platform="instagram"), topics=("general",))])
            out = w.ask("what_to_film", topic="money")
            self.assertEqual((out["platform"], ids_of(out["formats"]), ids_of(out["from_other_topics"])),
                             ("instagram", [], ["wide"]))
            self.assertRegex(out["note"].lower(), r"\b(every|all)\b[^.]*\bplatforms?\b")

    def test_MCP3_how_to_edit_uses_the_clips_of_the_asked_platform_only(self):
        rng, seen = random.Random(10_2026), Counter()
        for _ in range(70):
            n = rng.randint(1, 8)
            authors = [f"m{rng.randrange(5)}" for _ in range(n)]
            refs = [P.video(f"r{i}", platform=rng.choice(PLATFORMS), author=authors[i], age=1.0 + i * 0.1,
                            views=rng.choice([60_000, 120_000, 300_000, 900_000])) for i in range(n)]
            with world() as w:
                w.files([], [P.edit_style("e1", FOOTAGE, refs)], refs)
                for platform in (None, *NAMED[:3]):
                    p = platform or "instagram"
                    args = {"footage": FOOTAGE, "limit": 5, **({"platform": platform} if platform else {})}
                    out = w.ask("how_to_edit", **args)
                    mine = [v for v in refs if v["platform"] == p]
                    context = (p, [(v["platform"], v["author"], v["views"]) for v in refs], out)
                    self.assertEqual(out["platform"], p)
                    if not mine:
                        self.assertEqual(out["edits"], [], context)
                        seen["no clip on the platform"] += 1
                        continue
                    with world() as only:  # a store and files that never held another platform
                        only.files([], [P.edit_style("e1", FOOTAGE, mine)], mine)
                        alone = only.ask("how_to_edit", footage=FOOTAGE, limit=5, platform=p)
                    self.assertEqual(out["edits"], alone["edits"], context)
                    self.assertEqual(len(out["edits"]), 1, context)  # these clips are all cut in one way
                    edit = out["edits"][0]
                    creators = len({v["author"] for v in mine})
                    ids = [v["id"] for v in edit["examples"]]
                    self.assertTrue(ids and set(ids) <= {v["id"] for v in mine}, context)
                    self.assertEqual(edit["evidence"], "proven" if creators >= 2 else "unproven", context)
                    why = " ".join(edit["why"])
                    self.assertRegex(why, rf"\b{creators} creators?\b", context)
                    views = sorted(v["views"] for v in mine)
                    median = (views[(len(views) - 1) // 2] + views[len(views) // 2]) / 2
                    said = re.search(r"(\d+(?:\.\d+)?)([KM]?) median views", why)
                    self.assertIsNotNone(said, why)
                    unit = {"": 1, "K": 1e3, "M": 1e6}[said.group(2)]
                    self.assertAlmostEqual(float(said.group(1)) * unit, median,
                                           delta=unit * (0.05 if unit == 1e6 else 0.5) + 1e-6, msg=context)
                    seen["edit on " + p] += 1
                    seen["other platforms left out"] += len(mine) < len(refs)
                    seen["proof lost on one platform"] += creators < 2 <= len({v["author"] for v in refs})
                    seen["median differs from all"] += median != sorted(v["views"] for v in refs)[len(refs) // 2]
        for case, least in (("no clip on the platform", 30), ("edit on instagram", 20), ("edit on tiktok", 15),
                            ("edit on youtube", 15), ("other platforms left out", 40),
                            ("proof lost on one platform", 8), ("median differs from all", 10)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_ES10_how_to_edit_names_platform_all_when_the_exact_fit_is_elsewhere(self):
        rng, seen = random.Random(100_2026), Counter()
        for _ in range(60):
            refs = {f: [P.video(f"{f}{i}", platform=rng.choice(PLATFORMS), author=f"a{i}", footage=f, age=1.0 + i)
                        for i in range(rng.randint(0, 3))] for f in (FOOTAGE, "desk_vlog")}
            every = refs[FOOTAGE] + refs["desk_vlog"]
            with world() as w:
                w.files([], [P.edit_style("e_" + f, f, v) for f, v in refs.items() if v], every)
                for platform in (None, *NAMED[:3]):
                    p = platform or "instagram"
                    out = w.ask("how_to_edit", footage=FOOTAGE, **({"platform": platform} if platform else {}))
                    exact = any(v["platform"] == p for v in refs[FOOTAGE])
                    if exact or not any(v["platform"] != p for v in refs[FOOTAGE]):
                        continue
                    self.assertRegex(out["note"].lower(), r"platform\W+all\b", (p, out))
                    seen["asked " + (platform or "nothing")] += 1
                    seen["a close fit is shown"] += bool(out["edits"])
                    seen["nothing is shown"] += not out["edits"]
        for case in ("asked nothing", "asked instagram", "asked tiktok", "asked youtube", "a close fit is shown",
                     "nothing is shown"):
            self.assertGreaterEqual(seen[case], 8, (case, seen))


class TestFindElsewhere(unittest.TestCase):
    def test_MCP5_matches_on_other_platforms_are_counted_and_platform_all_is_named(self):
        rng, seen = random.Random(55_2026), Counter()
        named = re.compile(r"platform\W+all\b")
        for _ in range(140):  # whole words match less often than starts of words did, so more worlds reach each case
            pool = rng.sample(VOCAB, rng.choice([2, 3, 4, 6]))
            videos = [random_video(rng, i, pool) for i in range(rng.randint(2, 9))]
            home = rng.choice([None, *PLATFORMS])  # many stores lean to one platform
            for v in videos:
                v["platform"] = home if home and rng.random() < 0.8 else rng.choice(PLATFORMS)
            with world() as w:
                w.now = NOW
                w.files([])
                w.store(videos)
                for _ in range(8):
                    query = [rng.choice(pool) for _ in range(rng.choice([1, 1, 2, 3, 4]))]
                    if rng.random() < 0.3:  # a word nobody has, so that only some of the words can match
                        query.append(rng.choice([x for x in VOCAB if x not in pool]))
                    q = sorted({one_form(x) for x in query})
                    platform = rng.choice([None, *NAMED])
                    if rng.random() < 0.5:  # ask one platform for words that a video of another one has
                        one = rng.choice(videos)
                        has = [x for x in VOCAB if model_hits(one, [x])]
                        query = rng.sample(has, min(len(has), rng.choice([2, 2, 3]))) or query
                        q = sorted({one_form(x) for x in query})
                        platform = rng.choice([x for x in PLATFORMS if x != one["platform"]])
                        platform = None if platform == "instagram" and rng.random() < 0.5 else platform
                    topic = rng.choice([None, None, None, "beauty", "fitness"])
                    days, min_views = rng.choice([3, 7, 14, 14]), rng.choice([0, 50_000, 50_000, 80_000])
                    args = {"query": " ".join(query), "days": days, "min_views": min_views, "limit": rng.choice([1, 8, 25])}
                    args.update({k: v for k, v in (("platform", platform), ("topic", topic)) if v})
                    out = w.ask("find_videos", **args)
                    p = platform or "instagram"
                    note = out["note"].lower()

                    def passes(v):  # every filter but the platform
                        return (v["age"] <= days and topic in (None, v["topic"]) and not v["out"]
                                and v["views"] >= min_views)

                    here = [v for v in videos if passes(v) and p in ("all", v["platform"])]
                    full_here = [v for v in here if model_hits(v, q) == len(q)]
                    e = sum(passes(v) and p not in ("all", v["platform"]) and model_hits(v, q) == len(q) for v in videos)
                    partial = bool(out["videos"]) and not full_here
                    context = (args, [(v["platform"], model_hits(v, q), v["views"], v["age"], v["topic"], v["out"])
                                      for v in videos], ids_of(out["videos"]), note)
                    if p != "all":
                        self.assertTrue(all(v["platform"] == p for v in out["videos"]), context)
                    if e and (not out["videos"] or partial):
                        self.assertRegex(note, named, context)
                        self.assertRegex(note, rf"\b{e}\b", context)
                        seen["named, nothing shown"] += not out["videos"]
                        seen["named, partial shown"] += partial
                        seen["named, two or more"] += e >= 2
                        seen["named without a platform given"] += platform is None
                        seen["named on " + p] += 1
                    else:
                        self.assertNotRegex(note, named, context)
                        seen["not named, all words matched here"] += bool(full_here) and e > 0
                        seen["not named, none elsewhere and nothing shown"] += p != "all" and not e and not out["videos"]
                        seen["not named, none elsewhere and partial"] += p != "all" and not e and partial
                        seen["not named, asked all and partial or empty"] += p == "all" and (partial or not out["videos"])
                        seen["not named, only a filtered one elsewhere"] += (not out["videos"] and p != "all" and any(
                            v["platform"] != p and not passes(v) and model_hits(v, q) == len(q) for v in videos))
        for case, least in (("named, nothing shown", 25), ("named, partial shown", 15), ("named, two or more", 15),
                            ("named without a platform given", 10), ("named on instagram", 10), ("named on tiktok", 10),
                            ("named on youtube", 10), ("not named, all words matched here", 25),
                            ("not named, none elsewhere and nothing shown", 25),
                            ("not named, none elsewhere and partial", 15),
                            ("not named, asked all and partial or empty", 25),
                            ("not named, only a filtered one elsewhere", 10)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_MCP5_without_words_matches_on_other_platforms_are_counted_when_nothing_is_shown(self):
        with world() as w:
            w.files([])
            w.store([{"id": f"s{i}", "title": "zebra", "author": f"a{i}", "platform": p}
                     for i, p in enumerate(["tiktok", "youtube", "tiktok"])])
            out = w.ask("find_videos")
            self.assertEqual(out["videos"], [])
            self.assertRegex(out["note"].lower(), r"platform\W+all\b")
            self.assertRegex(out["note"], r"\b3\b")


# ---------------------------------------------------------------------------------------- MCP6: "at least" counts

def video_line(text, url):
    lines = [line for line in text.split("\n") if line.rstrip().endswith(url)]
    assert lines, (url, text)
    return lines


class TestAtLeast(unittest.TestCase):
    def check(self, w, tool, args, at_least, seen, where):
        result = serve(w.research(), [tool_req(1, tool, args)])[0]["result"]
        self.assertFalse(result.get("isError"), result)
        text = result["content"][0]["text"]
        shown = list(seen_videos(tool, result["structuredContent"]))
        for place, v in shown:
            flag = at_least[v["id"]]
            self.assertEqual(v.get("views_at_least") is True, flag, (tool, place, v))
            for line in video_line(text, v["url"]):  # a video in two lists has two lines, both say the same
                self.assertEqual("at least" in line.lower(), flag, (tool, line))
            seen[where, place.split("[")[0], flag] += 1

    def test_MCP6_a_stored_video_is_at_least_when_its_newest_count_is_the_free_one(self):
        rng, seen = random.Random(6_6_2026), Counter()
        for _ in range(60):
            videos, at_least = [], {}
            for i in range(rng.randint(1, 8)):
                views = rng.choice([60_000, 90_000, 250_000, 1_200_000]) + i
                kind = rng.choice(["free", "none", "paid higher", "paid lower", "later paid count"])
                free = {"free": views, "none": None, "paid higher": views - 1, "paid lower": views + 1,
                        "later paid count": views - 500}[kind]
                videos.append((f"s{i}", views, free, kind))
                at_least[f"s{i}"] = kind == "free"
                seen[kind] += 1
            with world() as w:
                w.files([])
                with w.db() as db:
                    for i, (vid, views, free, kind) in enumerate(videos):
                        base = {"id": vid, "kind": "video", "platform": "instagram",
                                "url": f"https://www.instagram.com/reel/{vid}/", "author": f"a{i}", "title": "zebra",
                                "text": "", "published_at": NOW - DAY, "duration": 30.0}
                        extra = {} if free is None else {"free_views": free}
                        if kind == "later paid count":  # first the free count, then a different one of a paid source
                            D.upsert_item(db, 1, {**base, "metrics": {"views": free}, "extra": extra,
                                                  "fetched_at": NOW - 100})
                        D.upsert_item(db, 1, {**base, "metrics": {"views": views}, "extra": extra, "fetched_at": NOW})
                out = w.ask("find_videos", limit=25)
                self.assertEqual({v["id"]: v["views"] for v in out["videos"]}, {vid: n for vid, n, _, _ in videos})
                self.check(w, "find_videos", {"limit": 25}, at_least, seen, "store")
        for case, least in (("free", 25), ("none", 25), ("paid higher", 25), ("paid lower", 25),
                            ("later paid count", 25), (("store", "videos", True), 25), (("store", "videos", False), 100)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_MCP6_the_page_files_carry_at_least_into_every_list(self):
        rng, seen = random.Random(60_2026), Counter()
        for _ in range(50):
            videos, at_least = [], {}
            for i in range(rng.randint(1, 3)):
                v = P.video(f"ig:{i}", platform="instagram", author=f"a{i}", age=1.0 + i)
                mark = rng.choice([True, True, False, None])
                if mark is not None:  # references carry it at the top, format examples inside `numbers`
                    v["at_least"] = mark
                    v["numbers"] = {**v["numbers"], "at_least": mark}
                videos.append(v)
                at_least[v["id"]] = mark is True
            with world() as w:
                w.files([fmt("own", videos, blueprint=fit_blueprint()), fmt("wide", videos, topics=("general",))],
                        [P.edit_style("e1", FOOTAGE, videos)], videos)
                for tool, args in (("what_to_film", {"topic": "money", "limit": 10}),
                                   ("how_to_edit", {"footage": FOOTAGE}),
                                   ("how_to_edit", {"footage": FOOTAGE, "platform": "all"}),
                                   ("ideas_for_business", {"description": "budget money tips"})):
                    self.check(w, tool, args, at_least, seen, tool)
        for where in (("what_to_film", "formats"), ("what_to_film", "from_other_topics"), ("how_to_edit", "edits"),
                      ("ideas_for_business", "formats")):
            for flag in (True, False):
                self.assertGreaterEqual(seen[(*where, flag)], 15, (where, flag, seen))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------------------- MCP12: talk type

def talk_reel(iid, **kw):
    """A stored reel that a person talks in, about AI tools unless said otherwise (see tests/test_talk_types.py)."""
    return TT.reel(iid, **{"creator": "c_" + iid, "views": 60_000, "title": "My honest take", **kw})


@contextlib.contextmanager
def talk_world(reels, styles=(), refs=()):
    with world() as w:
        w.now = NOW
        w.files([], list(styles), list(refs))
        with w.db() as db:
            TT.put(db, reels)
        yield w


def ref(r, footage=FOOTAGE):
    """The same reel as a measured clip of the edit files."""
    return P.video(r["id"], footage=footage, platform=r["platform"], author=r["creator"], age=r["age"], views=r["views"])


def footage_styles(refs):
    by = {}
    for r in refs:
        by.setdefault(r["footage"], []).append(r)
    return [P.edit_style("e_" + f, f, v) for f, v in by.items()]


def names_footage(why, footage):
    return footage in why.lower() or footage.replace("_", " ") in why.lower() or (
        footage == "talking_head_selfie" and re.search(r"talking[- ]head", why.lower()) is not None)


def claims_there_is_none(why, footage):
    """A sentence that says there is no such hit at all, without saying that it speaks of this footage."""
    none = r"\b(no|zero|0)\b[^.]*\b(hits?|reels?|videos?|clips?)\b|\bnothing\b[^.]*\bfound\b"
    return [x for x in re.split(r"(?<=[.!?])\s+", why) if re.search(none, x.lower()) and not names_footage(x, footage)]


def chosen_by_the_rules(reels, t, topic, words, platform, days, min_views=50_000):
    """TT3 to TT7 without a limit. Every passing reel here has under 100,000 views and no follower count, so
    no one of them broke out more than another."""
    rows = []
    for r in reels:
        texts = [r["title"], r["caption"], r["hook"], *r["screen"]]
        if (r["read"] and r["answered"] and TT.model_label(r["speaker"], r["answer"], r["quote"], texts) == t
                and r["views"] >= min_views and r["age"] <= days and platform in (None, r["platform"])
                and "pov skit" not in r["title"]):
            have = {V.stem(x) for text in (*texts, r["happens"], r["topic"]) for x in TT.words_of(text)}
            rows.append(TT.row(r["id"], r["creator"], r["niche"], 0.0, r["views"], have))
    ids, status, _ = TT.model_select(rows, topic, {V.stem(x) for x in words}, None)
    return ids, status, {r["id"]: TT.model_tier(r["niche"], topic) for r in rows}


# Most reels pass every rule, so that there is something to order and to widen. One in three has one thing against it.
FLAWS = ({"views": 49_999}, {"age": 21.5}, {"platform": "tiktok"}, {"title": "walrus pov skit"}, {"answer": "news"},
         {"answer": "other"}, {"speaker": False}, {"read": False}, {"answered": False})
TALK_REEL = st.builds(
    lambda good, flaw: {**good, **flaw},
    st.fixed_dictionaries({
        "creator": st.sampled_from(("ana", "@Ana", "ben", "cy", "dee", "eve")),
        "niche": st.sampled_from(("ai_tools", "ai_tools", "ai_tools", "business", "creator", "education", "food")),
        "views": st.sampled_from((50_000, 60_000, 60_000, 70_000, 90_000)),
        "age": st.sampled_from((1.0, 3.0, 10.0, 14.0, 18.0, 21.0)),
        "title": st.sampled_from(("My honest take", "zebras and lanterns", "walrus report")),
    }),
    st.sampled_from(({},) * 18 + FLAWS))


class TestTalkType(unittest.TestCase):
    def test_MCP12_find_videos_with_a_talk_type_is_the_rules_result(self):
        seen = Counter()

        @prop(90)
        @given(specs=st.lists(TALK_REEL, min_size=4, max_size=9), topic=st.sampled_from((None, "ai_tools", "education", "travel")),
           query=st.sampled_from(([], ["zebra"], ["walrus"], ["zebras", "lantern"], ["zebra", "walrus"])),
           platform=st.sampled_from((None, None, "tiktok", "all")), days=st.sampled_from((None, None, 3, 14, 21)),
           min_views=st.sampled_from((None, 70_000)), limit=st.sampled_from((25, 25, 25, 3, 1)),
           sort=st.sampled_from(("views", "newest", "breakout")))
        def check(specs, topic, query, platform, days, min_views, limit, sort):
            reels = [talk_reel(f"r{i}", **s) for i, s in enumerate(specs)]
            args = {"talk_type": "camera", "limit": limit, "sort": sort}
            args.update({k: v for k, v in (("topic", topic), ("query", " ".join(query)), ("platform", platform),
                                           ("days", days), ("min_views", min_views)) if v})
            with talk_world(reels) as w:
                out = w.ask("find_videos", **args)
            p = None if platform == "all" else platform or "instagram"
            ids, status, tiers = chosen_by_the_rules(reels, "camera", topic, query, p, days or 21, min_views or 50_000)
            context = (args, specs, out["note"])
            self.assertEqual([v["id"] for v in out["videos"]], ids[:limit], context)
            if limit == 25:
                self.assertEqual(out["evidence_status"], status, context)
            by_id = {r["id"]: r for r in reels}
            for v in out["videos"]:
                self.assertEqual((v["talk_type"], v["topic"], v["niche_tier"]),
                                 ("camera", by_id[v["id"]]["niche"], tiers[v["id"]]), context)
            shown = [by_id[v["id"]] for v in out["videos"]]
            seen["several shown"] += len(shown) > 1
            seen["widened"] += any(tiers[r["id"]] > 0 for r in shown)
            seen["older than 14 days shown"] += any(r["age"] > 14 for r in shown)
            seen["limit cuts"] += len(ids) > limit
            seen["the words change the order"] += ids != chosen_by_the_rules(reels, "camera", topic, (), p, days or 21, min_views or 50_000)[0]
            seen[status] += 1
            seen["one stored is ruled out"] += any(r["id"] not in tiers for r in reels)

        check()
        for case, least in (("several shown", 20), ("widened", 8), ("older than 14 days shown", 8), ("limit cuts", 8),
                            ("the words change the order", 8), ("ok", 3), ("partial", 15), ("not_enough_evidence", 5),
                            ("one stored is ruled out", 20)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_MCP12_returned_in_answers_counts_only_the_videos_of_the_asked_topic(self):
        # asked topic: education. ai_tools and creator are its neighbours, so they fill the answer at tier 1 and 2.
        cases = (("some", ("education", "ai_tools", "creator"), 1), ("none", ("ai_tools", "creator", "ai_tools"), 0),
                 ("all", ("education", "education", "education"), 3))
        for name, niches, own in cases:
            with self.subTest(case=name), talk_world([talk_reel(f"r{i}", niche=n) for i, n in enumerate(niches)]) as w:
                out = w.ask("find_videos", talk_type="camera", topic="education")
                self.assertEqual(len(out["videos"]), 3, "all three are given")
                self.assertEqual(sum(v["niche_tier"] == 0 for v in out["videos"]), own)
                with w.db() as db:
                    rows = db.execute("SELECT returned FROM answers WHERE tool='find_videos'").fetchall()
                self.assertEqual([row[0] for row in rows], [own])

    def test_MCP12_status_and_why_are_said(self):
        with talk_world([talk_reel("e1", niche="education"), talk_reel("a1", niche="ai_tools")]) as w:
            out = w.ask("find_videos", talk_type="camera", topic="education")
        self.assertEqual([v["id"] for v in out["videos"]], ["e1", "a1"])
        self.assertEqual(out["evidence_status"], "partial")
        self.assertRegex(out["note"], r"\b2\b")
        self.assertRegex(out["note"].lower(), r"ai[_ ]tools|ai & tools")
        with talk_world([talk_reel("n1", answer="news", quote="honest take")]) as w:
            none = w.ask("find_videos", talk_type="camera")
        self.assertEqual((none["videos"], none["evidence_status"]), ([], "not_enough_evidence"))

    def test_MCP12_a_query_that_names_a_topic_gives_it(self):
        reels = [talk_reel("ai", niche="ai_tools", views=90_000)] + [talk_reel(f"gym{i}", niche="fitness") for i in range(3)]
        with talk_world(reels) as w:
            named = w.ask("find_videos", talk_type="camera", query="gym workout")
            plain = w.ask("find_videos", talk_type="camera")
        self.assertEqual([v["id"] for v in named["videos"]], ["gym0", "gym1", "gym2"])
        self.assertEqual({v["niche_tier"] for v in named["videos"]}, {0})
        self.assertEqual(plain["videos"][0]["id"], "ai", "without a topic the views lead")

    def test_MCP12_a_floor_below_50000_is_used(self):
        with talk_world([talk_reel("small", views=20_000), talk_reel("tiny", views=9_999)]) as w:
            out = w.ask("find_videos", talk_type="camera", min_views=10_000)
        self.assertEqual([v["id"] for v in out["videos"]], ["small"])

    def test_MCP12_days_is_21_with_a_talk_type_and_14_without(self):
        reels = [talk_reel("old", age=18.0), talk_reel("new", age=2.0)]
        with talk_world(reels, footage_styles([ref(r) for r in reels]), [ref(r) for r in reels]) as w:
            def videos(**kw):
                return sorted(v["id"] for v in w.ask("find_videos", **kw)["videos"])

            def clips(**kw):
                return sorted(v["id"] for e in w.ask("how_to_edit", footage=FOOTAGE, **kw)["edits"] for v in e["examples"])

            for tool in (videos, clips):
                self.assertEqual(tool(talk_type="camera"), ["new", "old"], tool.__name__)
                self.assertEqual(tool(talk_type="camera", days=14), ["new"], tool.__name__)
                self.assertEqual(tool(), ["new"], tool.__name__)

    def test_MCP12_how_to_edit_uses_only_the_chosen_clips(self):
        seen = Counter()

        @prop(50)
        @given(specs=st.lists(st.tuples(TALK_REEL, st.sampled_from((FOOTAGE, FOOTAGE, FOOTAGE, "desk_vlog", None))), min_size=3, max_size=9),
               topic=st.sampled_from((None, "ai_tools", "education")), platform=st.sampled_from((None, None, "tiktok", "all")),
               say_footage=st.booleans())
        def check(specs, topic, platform, say_footage):
            reels = [talk_reel(f"r{i}", **s) for i, (s, _) in enumerate(specs)]
            clips = [ref(r, f) for r, (_, f) in zip(reels, specs) if f]  # None: stored, but its cuts were not measured
            args = {"talk_type": "camera", "limit": 5}
            args.update({k: v for k, v in (("topic", topic), ("platform", platform)) if v})
            if say_footage or not topic:
                args["footage"] = FOOTAGE
            with talk_world(reels, footage_styles(clips), clips) as w:
                out = w.ask("how_to_edit", **args)
            p = None if platform == "all" else platform or "instagram"
            measured = {c["id"] for c in clips if c["footage"] == FOOTAGE}
            ids, status, _ = chosen_by_the_rules([r for r in reels if r["id"] in measured], "camera", topic, (), p, 21)
            context = (args, specs, ids, out["note"], out.get("evidence_why"))
            self.assertEqual(out["evidence_status"], status, context)
            shown = {v["id"] for e in out["edits"] for v in e["examples"]}
            self.assertLessEqual(shown, set(ids), context)
            seen[status] += 1
            seen["a passing hit that was not measured, or has other footage"] += any(
                r["id"] not in measured for r in reels
                if r["id"] in chosen_by_the_rules(reels, "camera", topic, (), p, 21)[0])
            if not ids:
                self.assertTrue(names_footage(out["evidence_why"], FOOTAGE), context)
                self.assertEqual(claims_there_is_none(out["evidence_why"], FOOTAGE), [], context)
                self.assertEqual(out["edits"], [], context)
                self.assertIn("not enough", out["note"].lower(), context)
                return
            self.assertTrue(shown, context)
            seen["several chosen"] += len(ids) > 1
            seen["some clips not chosen"] += len(ids) < len(measured)
            seen["compared with a world of the chosen ones"] += bool(p)
            if p:  # every count, step and proof: the same as for files that never held another clip
                only = [c for c in clips if c["id"] in ids]
                with world() as alone:
                    alone.now = NOW
                    alone.files([], footage_styles(only), only)
                    want = alone.ask("how_to_edit", footage=FOOTAGE, limit=5, days=21, platform=p)
                self.assertEqual(out["edits"], want["edits"], context)

        check()
        for case, least in (("ok", 4), ("partial", 8), ("not_enough_evidence", 8), ("several chosen", 12),
                            ("some clips not chosen", 12), ("compared with a world of the chosen ones", 15),
                            ("a passing hit that was not measured, or has other footage", 8)):
            self.assertGreaterEqual(seen[case], least, (case, seen))

    def test_MCP12_hits_of_the_type_with_other_footage_are_not_denied(self):
        reels = [talk_reel(f"r{i}") for i in range(3)]
        for stored, asked in (("desk_vlog", FOOTAGE), (FOOTAGE, "desk_vlog"), (FOOTAGE, "screen_demo")):
            clips = [ref(r, stored) for r in reels]
            with self.subTest(stored=stored, asked=asked), talk_world(reels, footage_styles(clips), clips) as w:
                self.assertEqual(len(w.ask("find_videos", talk_type="camera")["videos"]), 3, "hits of the type exist")
                out = w.ask("how_to_edit", talk_type="camera", footage=asked)
                self.assertEqual((out["edits"], out["evidence_status"]), ([], "not_enough_evidence"))
                self.assertIn("not enough", out["note"].lower())
                self.assertTrue(names_footage(out["evidence_why"], asked), out["evidence_why"])
                self.assertEqual(claims_there_is_none(out["evidence_why"], asked), [], out["evidence_why"])

    def test_MCP12_how_to_edit_takes_the_topic_from_about_and_says_how_far_it_widened(self):
        reels = ([talk_reel("ai", niche="ai_tools", views=90_000)] + [talk_reel(f"gym{i}", niche="fitness") for i in range(3)])
        clips = [ref(r) for r in reels]
        with talk_world(reels, footage_styles(clips), clips) as w:
            out = w.ask("how_to_edit", talk_type="camera", footage=FOOTAGE, about="my gym workout")
            wide = w.ask("how_to_edit", talk_type="camera", topic="education")
        self.assertEqual(out["evidence_status"], "ok")
        self.assertLessEqual({v["id"] for e in out["edits"] for v in e["examples"]}, {"gym0", "gym1", "gym2"})
        self.assertTrue(out["edits"])
        self.assertEqual(wide["evidence_status"], "partial")
        self.assertRegex(wide["evidence_why"].lower(), r"ai[_ ]tools|ai & tools")

    def test_MCP12_without_a_talk_type_nothing_changes(self):
        seen = Counter()

        @prop(30)
        @given(specs=st.lists(TALK_REEL, min_size=1, max_size=7), query=st.sampled_from((None, "zebra", "walrus")),
               sort=st.sampled_from(("views", "newest", "breakout")), platform=st.sampled_from((None, "all")))
        def check(specs, query, sort, platform):
            reels = [talk_reel(f"r{i}", **s) for i, s in enumerate(specs)]
            clips = [ref(r) for r in reels]
            answers = []
            for sorted_by_a_model in (True, False):
                mine = [{**r, "answered": r["answered"] and sorted_by_a_model} for r in reels]
                with talk_world(mine, footage_styles(clips), clips) as w:
                    args = {k: v for k, v in (("query", query), ("platform", platform)) if v}
                    find = w.ask("find_videos", sort=sort, **args)
                    edit = w.ask("how_to_edit", footage=FOOTAGE, **({"platform": platform} if platform else {}))
                answers.append((without_id(find), without_id(edit)))
            self.assertEqual(answers[0], answers[1])
            find, edit = answers[0]
            self.assertNotIn("evidence_status", find)
            self.assertNotIn("evidence_status", edit)
            for v in find["videos"]:
                self.assertNotIn("niche_tier", v)
                self.assertNotIn("talk_type", v)
            shown = [next(r for r in reels if r["id"] == v["id"]) for v in find["videos"]]
            self.assertTrue(all(r["age"] <= 14 for r in shown), "days is still 14")
            if not query and sort == "views":
                self.assertEqual([r["views"] for r in shown], sorted((r["views"] for r in shown), reverse=True))
            seen["videos shown"] += bool(shown)
            seen["edits shown"] += bool(edit["edits"])
            seen["a shown one has a stored talk type"] += any(r["answered"] for r in shown)
            seen["a stored one older than 14 days"] += any(r["age"] > 14 for r in reels)

        check()
        for case in ("videos shown", "edits shown", "a shown one has a stored talk type", "a stored one older than 14 days"):
            self.assertGreaterEqual(seen[case], 8, (case, seen))
