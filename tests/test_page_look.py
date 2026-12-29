"""Research page rules UI14 to UI20 of docs/INVARIANTS.md, used the way a person uses the page.

_page_look_dom.js opens the HTML in node, moves a mouse, taps, presses keys and lets time pass. Expected values come from
the rules and the fixtures, never from the page code. UI15 also asks a headless Chrome what is under each point of a card.
"""
from __future__ import annotations

from tests import _page as P

import atexit
import base64
import contextlib
import html as html_lib
import http.client
import http.server
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from hypothesis import HealthCheck, example, given, settings, strategies as st

from researcher import app as app_mod, db as D, edit_styles as E, niche_page, refresh
from tests._page import NOW, needs_node, words

HELPER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_page_look_dom.js")
HTTP = "http://127.0.0.1:8765/niche-research.html"
REST = 3000  # ms. A "rest" of the mouse, far longer than any pause a page would wait for.
PLATFORMS = ("youtube", "instagram", "tiktok")
PREFIX = {"youtube": "yt", "instagram": "ig", "tiktok": "tt"}
HOSTS = {"youtube": ("www.youtube-nocookie.com", "youtube-nocookie.com"), "tiktok": ("www.tiktok.com", "tiktok.com"), "instagram": ("www.instagram.com", "instagram.com")}
SAFE = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"


def seeded(n):
    return settings(max_examples=n, derandomize=True, deadline=None, database=None, suppress_health_check=list(HealthCheck))


class Node:
    """One node process for the whole module. tearDownModule ends it, and the next run starts a new one."""
    proc = None

    @classmethod
    def run(cls, html, steps, **job):
        if cls.proc is None or cls.proc.poll() is not None:
            cls.proc = subprocess.Popen([P.NODE, HELPER], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf8", env=P._safe_env.subproc_env())
            atexit.register(cls.proc.kill)
        cls.proc.stdin.write(json.dumps({"now": NOW, "url": HTTP, **job, "html": html, "steps": steps}) + "\n")
        cls.proc.stdin.flush()
        line = cls.proc.stdout.readline()
        if not line:
            raise AssertionError("node stopped")
        answer = json.loads(line)
        if not answer["ok"]:
            raise AssertionError("the page failed: " + answer["error"][:1500])
        return answer["out"]

    @classmethod
    def stop(cls):
        """Ends the helper and waits for it, so that later tests of the same process find no child and no open pipe."""
        proc, cls.proc = cls.proc, None
        if proc is None:
            return
        atexit.unregister(proc.kill)
        with contextlib.suppress(BrokenPipeError):
            proc.stdin.close()  # the helper ends when its input does
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def tearDownModule():
    Node.stop()


def step(do, **kw):
    return {"do": do, **kw}


LOOK = step("look")


def click(act, iid=None, **kw):
    return step("click", act=act, **kw) if iid is None else step("click", act=act, id=str(iid), **kw)


def view(name):
    return click("view", name)


def choose(key, value):
    return step("choose", key=key, value=value)


def wait(ms=REST):
    return step("wait", ms=ms)


def hover(iid=None, **kw):
    return step("hover", **kw) if iid is None else step("hover", id=iid, **kw)


def yid(i):
    return "yt:" + f"Ab_-{i:07d}"


def tid(i):
    return "tt:" + f"{7_000_000_000_000_000_000 + i}"


def iid_(i):
    return "ig:" + f"Cx{i:06d}"


def vid(i, platform, **kw):
    ident = kw.pop("ident", {"youtube": yid, "tiktok": tid, "instagram": iid_}[platform](i))
    return P.video(ident, platform=platform, **{"url": f"https://www.{platform}.com/watch/{i}", "title": "About " + words(i), "author": words(500 + i), **kw})


def mixed(n=6):
    return [vid(i, PLATFORMS[i % 3], vertical=("money", "food")[i % 2]) for i in range(n)]


def page_of(videos, formats=None, styles=None, **kw):
    formats = [P.film_format("one", videos)] if formats is None else formats
    styles = [P.edit_style("s", "talking_head_selfie", videos)] if styles is None else styles
    return P.page_html(videos, formats, styles, videos, **kw)


def silent(player):
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(player["src"]).query)
    return player["muted"] or "1" in query.get("mute", []) + query.get("muted", []) or any("mute" in m.lower() and "unmute" not in m.lower() for m in player["posted"])


# ---------------------------------------------------------------------------------------------- UI14

def fmt(i, kind, beats, score, platform="tiktok", sat_level="active"):
    """One format with its own words. kind is proven, unproven or older (no evidence)."""
    v = vid(i, platform, views=60_000 + i * 1000)
    blueprint = {"hook_template": f"Open with {words(3000 + i)}", "visual_structure": "Face, then proof", "beats": [f"Do {words(4000 + 20 * i + b)}" for b in range(beats)], "payoff": "The new total"}
    proof = {"proven": True, "unproven": P.evidence_of(hits=4, checked=7, creators=4, hit_creators=2), "older": None}[kind]
    f = P.film_format(f"f{i}", [v], sat=P.saturation_of(level=sat_level), score=score, evidence=proof, blueprint=blueprint)
    return f, {"id": f"f{i}", "kind": kind, "hook": blueprint["hook_template"], "beats": blueprint["beats"], "platform": platform}


@needs_node
class UI14BestOne(unittest.TestCase):
    def check(self, snap, facts, where):
        shown = snap["cards"]
        by_id = {f["id"]: f for f in facts}
        first_proven = bool(shown) and by_id[shown[0]["id"]]["kind"] == "proven"
        if any(by_id[c["id"]]["kind"] == "proven" for c in shown):
            self.assertTrue(first_proven, f"{where}: a proven format is shown, but the first card is not proven")
        every_beat = [b for f in facts for b in f["beats"]]
        for k, card in enumerate(shown):
            if k == 0 and first_proven:
                mine = by_id[card["id"]]
                at = card["text"].find(mine["hook"])
                self.assertGreaterEqual(at, 0, f"{where}: the first card does not show its hook: {card['text']}")
                for beat in mine["beats"]:
                    at = card["text"].find(beat, at + 1)
                    self.assertGreaterEqual(at, 0, f"{where}: beat {beat!r} is missing or out of order: {card['text']}")
                self.assertEqual([b for b in every_beat if b in card["text"]], mine["beats"], where)
            else:
                self.assertEqual([b for b in every_beat if b in card["text"]], [], f"{where}: card {k} ({card['id']}) shows beats")

    @seeded(30)
    @given(st.lists(st.tuples(st.sampled_from(("proven", "proven", "unproven", "older")), st.integers(0, 7), st.sampled_from(PLATFORMS), st.sampled_from(("emerging", "active", "crowded"))), min_size=1, max_size=5),
           st.lists(st.one_of(st.tuples(st.just("sort"), st.sampled_from(("best", "crowd", "views", "newest"))), st.tuples(st.just("plat"), st.sampled_from(("all",) + PLATFORMS)),
                              st.tuples(st.just("crowd"), st.sampled_from(("all", "emerging", "active", "crowded")))), max_size=4))
    def test_UI14_only_the_first_proven_card_has_the_beats(self, specs, choices):
        specs = sorted(specs, key=lambda s: s[0] != "proven")  # as the engine writes them: proven first, best score first
        made = [fmt(i, kind, beats, 95.0 - i * 7, platform, level) for i, (kind, beats, platform, level) in enumerate(specs)]
        formats, facts = [m[0] for m in made], [m[1] for m in made]
        videos = [f["examples"][0] for f in formats]
        have = {v["platform"] for v in videos}
        choices = [c for c in choices if not (c[0] == "plat" and c[1] not in have | {"all"})]
        steps = [LOOK]
        for key, value in choices:
            steps += [choose(key, value), LOOK]
        out = Node.run(page_of(videos, formats, []), steps)
        # Before any choice the order is the best one: the proven format with the top score is first.
        if specs[0][0] == "proven":
            self.assertEqual(out[0]["cards"][0]["id"], "f0")
        for k, snap in enumerate(out):
            self.check(snap, facts, f"after {choices[:k]}")

    def test_UI14_no_proven_format_shows_no_beats(self):
        made = [fmt(0, "unproven", 4, 1.0), fmt(1, "older", 3, 50.0)]
        out = Node.run(page_of([m[0]["examples"][0] for m in made], [m[0] for m in made], []), [LOOK, choose("sort", "views"), LOOK, choose("sort", "newest"), LOOK])
        for snap in out:
            self.assertEqual(len(snap["cards"]), 2)
            self.check(snap, [m[1] for m in made], "nothing proven")

    def test_UI14_nine_beats_in_order_without_a_click(self):
        made = [fmt(0, "proven", 9, 90.0), fmt(1, "proven", 9, 80.0)]
        snap = Node.run(page_of([m[0]["examples"][0] for m in made], [m[0] for m in made], []), [LOOK])[0]
        self.assertFalse(snap["drawer"]["open"])
        self.check(snap, [m[1] for m in made], "as opened")
        self.assertEqual(sum(b in snap["cards"][0]["text"] for b in made[0][1]["beats"]), 9)


# ---------------------------------------------------------------------------------------------- UI15

CHROME = next((p for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", shutil.which("google-chrome"), shutil.which("chromium"), shutil.which("chrome")) if p and os.path.exists(p)), None)

PROBE = """<script>
(function () {
  var out = [];
  [].forEach.call(document.querySelectorAll('#results [data-format]:not([data-act])'), function (card) {
    var fid = card.getAttribute('data-format'), bad = [], n = 0, videos = 0, pos = [0.02, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.98];
    pos.forEach(function (fy) { pos.forEach(function (fx) {
      card.scrollIntoView({ block: 'start' });
      var r = card.getBoundingClientRect(), x = r.left + 4 + fx * (r.width - 8), y = r.top + 4 + fy * (r.height - 8);
      window.scrollBy(0, y - window.innerHeight / 2);
      r = card.getBoundingClientRect(); x = r.left + 4 + fx * (r.width - 8); y = r.top + 4 + fy * (r.height - 8);
      var el = document.elementFromPoint(x, y), hit = el && el.closest('[data-act]');
      n++;
      if (hit && card.contains(hit) && hit.dataset.act === 'video') videos++;
      else if (hit && card.contains(hit) && hit.dataset.act === 'format' && hit.dataset.id === fid) { /* the card */ }
      else if (el && card.contains(el.closest('a[data-source]'))) videos++;
      else bad.push([fx, fy, el ? el.tagName + '.' + el.className : null]);
    }); });
    var r = card.getBoundingClientRect();
    out.push({ id: fid, points: n, videos: videos, bad: bad.slice(0, 6), nbad: bad.length, w: Math.round(r.width), h: Math.round(r.height) });
  });
  var pre = document.createElement('pre'); pre.id = 'probe'; pre.textContent = btoa(JSON.stringify(out)); document.body.appendChild(pre);
})();
</script>"""


def dump_dom(path, size, profile):
    """The document after the scripts ran. Headless Chrome may stay open after it printed it, so it is ended then."""
    out = profile + ".html"
    with open(out, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--use-mock-keychain", "--password-store=basic", "--disable-sync", "--disable-extensions",
                                 "--disable-background-networking", "--disable-component-update", "--force-prefers-reduced-motion", "--host-resolver-rules=MAP * ~NOTFOUND",
                                 "--user-data-dir=" + profile, "--window-size=" + size, "--dump-dom", "file://" + path], stdout=fh, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        end = time.monotonic() + 30
        while True:
            with open(out, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            if text.rstrip().endswith("</html>") or proc.poll() is not None or time.monotonic() > end:
                return text
            time.sleep(0.1)
    finally:
        # macOS says EPERM, not ESRCH, when the group holds only an ended process that was not waited for yet.
        with contextlib.suppress(ProcessLookupError, PermissionError, AttributeError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.kill()
        proc.wait()


@needs_node
class UI15WholeCard(unittest.TestCase):
    @seeded(25)
    @given(st.lists(st.tuples(st.sampled_from(("proven", "unproven", "older")), st.integers(0, 4), st.integers(1, 5)), min_size=1, max_size=5), st.sampled_from(("best", "crowd", "views", "newest")), st.sampled_from(("all",) + PLATFORMS))
    def test_UI15_one_control_for_each_card(self, specs, sort, platform):
        formats, videos = [], []
        for i, (kind, beats, n) in enumerate(specs):
            own = [vid(i * 10 + k, PLATFORMS[(i + k) % 3]) for k in range(n)]
            f = fmt(i * 10, kind, beats, 90.0 - i)[0]
            formats.append({**f, "format_id": f"f{i}", "format_label": "Format " + words(i), "examples": own})
            videos += own
        platform = platform if platform in {v["platform"] for v in videos} else "all"
        html = page_of(videos, formats, [])
        setup = [choose("sort", sort), choose("plat", platform)]
        snap = Node.run(html, setup + [LOOK])[0]
        self.assertTrue(snap["cards"] or platform != "all")
        self.assertEqual(snap["looseControls"], 0)
        for card in snap["cards"]:
            self.assertEqual(card["controls"], [card["id"]])
        for card in snap["cards"]:
            after = Node.run(html, setup + [click("format", card["id"]), LOOK])[0]
            self.assertTrue(after["drawer"]["open"])
            self.assertIn("Format " + words(int(card["id"][1:])), after["drawer"]["text"])

    @unittest.skipUnless(CHROME, "no Chrome, so there is no layout to ask")
    def test_UI15_the_control_covers_the_card_and_videos_open_themselves(self):
        made = [fmt(0, "proven", 5, 90.0), fmt(1, "proven", 3, 80.0), fmt(2, "proven", 0, 70.0), fmt(3, "unproven", 3, 1.0), fmt(4, "older", 3, 60.0)]
        formats = []
        for i, (f, _) in enumerate(made):
            formats.append({**f, "examples": [vid(i * 10 + k, PLATFORMS[k % 3]) for k in range(1 + i % 4)]})
        html = page_of([v for f in formats for v in f["examples"]], formats, [])
        at = html.rindex("</body>")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            path = os.path.join(td, "page.html")
            with open(path, "w", encoding="utf-8") as fh:
                # The page is read at the time of the fixtures, not at the time of the test run.
                clock = f"<script>Date.now = function () {{ return {NOW * 1000}; }};</script>"
                head = html.index("<script")
                fh.write(html[:head] + clock + html[head:at] + PROBE + html[at:])
            for size in ("1280,900", "600,900"):
                dom = dump_dom(path, size, os.path.join(td, "profile" + size[:3]))
                found = re.search(r'<pre id="probe">([^<]*)</pre>', dom)
                self.assertIsNotNone(found, "the probe did not run: " + dom[-500:])
                cards = json.loads(base64.b64decode(html_lib.unescape(found.group(1))))
                self.assertEqual(sorted(c["id"] for c in cards), ["f0", "f1", "f2", "f3", "f4"])
                for c in cards:
                    self.assertEqual(c["nbad"], 0, f"window {size}, card {c['id']} ({c['w']}x{c['h']}): {c['nbad']} of {c['points']} points do not open it, for example {c['bad']}")
                    self.assertGreater(c["videos"] + c["points"] - c["nbad"], 0)
                    self.assertGreater(c["points"] - c["videos"], 0, "the card is only videos")


# ---------------------------------------------------------------------------------------------- UI16

@needs_node
class UI16PlatformInOneClick(unittest.TestCase):
    def check(self, snap, have, in_force, videos):
        radios = snap["radios"]
        self.assertEqual(snap["platControls"], len(radios), "a platform choice is not a radio input")
        self.assertEqual({r["type"] for r in radios}, {"radio"})
        self.assertEqual(len({r["name"] for r in radios}), 1, "the radios are not one group")
        self.assertEqual(sorted(r["value"] for r in radios), sorted({"all"} | have))
        self.assertEqual([r["value"] for r in radios if r["on"]], [in_force])
        self.assertEqual(sorted(snap["videos"]), sorted(v["id"] for v in videos if in_force in ("all", v["platform"])))

    @seeded(30)
    @given(st.lists(st.sampled_from(PLATFORMS), min_size=1, max_size=7), st.lists(st.integers(0, 3), max_size=5))
    def test_UI16_one_radio_for_each_platform_with_a_video(self, platforms, picks):
        videos = [vid(i, p, author=words(i)) for i, p in enumerate(platforms)]
        have = set(platforms)
        options = ["all"] + [p for p in PLATFORMS if p in have]
        chosen = [options[p % len(options)] for p in picks]
        steps = [view("videos"), LOOK]
        for c in chosen:
            steps += [choose("plat", c), LOOK]
        out = Node.run(P.page_html(videos, [], [], videos), steps)
        for in_force, snap in zip(["all"] + chosen, out):
            self.check(snap, have, in_force, videos)

    def test_UI16_videos_that_are_only_in_a_format_or_a_style_count(self):
        a, b, c = vid(1, "youtube"), vid(2, "instagram"), vid(3, "tiktok")
        snap = Node.run(P.page_html([a], [P.film_format("f", [b])], [P.edit_style("s", c["footage"], [c])], [c]), [LOOK])[0]
        self.assertEqual(sorted(r["value"] for r in snap["radios"]), ["all", "instagram", "tiktok", "youtube"])

    def test_UI16_a_platform_with_no_video_has_no_choice(self):
        videos = [vid(1, "tiktok"), vid(2, "tiktok")]
        snap = Node.run(page_of(videos), [view("videos"), LOOK])[0]
        self.check(snap, {"tiktok"}, "all", videos)

    def test_UI16_the_checked_one_is_still_the_truth_after_the_window_changes(self):
        """The chosen platform has nothing in 3 days: the checked radio must still be the filter in force."""
        videos = [vid(1, "tiktok", age=1), vid(2, "youtube", age=10)]
        out = Node.run(P.page_html(videos, [], [], videos), [view("videos"), choose("plat", "youtube"), click("days", 3), LOOK, click("days", 14), LOOK])
        for snap, near in zip(out, (videos[:1], videos)):
            on = [r["value"] for r in snap["radios"] if r["on"]]
            self.assertEqual(len(on), 1, snap["radios"])
            self.assertEqual(sorted(snap["videos"]), sorted(v["id"] for v in near if on[0] in ("all", v["platform"])), f"checked: {on[0]}")

    def test_UI16_a_made_up_address_still_has_one_checked(self):
        videos = mixed(3)
        for address in ("#videos&plat=vimeo", "#plat=%3Cb%3E", "#videos?platform=nothing"):
            snap = Node.run(page_of(videos), [view("videos"), LOOK], hash=address)[0]
            self.check(snap, set(PLATFORMS), "all", videos)


# ---------------------------------------------------------------------------------------------- UI17

FORMS = {"youtube": (SAFE, 11, 11), "tiktok": ("0123456789", 15, 22), "instagram": (SAFE, 5, 20)}


def has_exact_form(ident, platform):
    """The rule, written again: yt: and 11 characters, tt: and 15 to 22 digits, ig: and 5 to 20 characters."""
    alphabet, low, high = FORMS[platform]
    head, sep, body = ident.partition(":")
    return sep == ":" and head == PREFIX[platform] and low <= len(body) <= high and all(c in alphabet for c in body)


def unclear_form(ident, platform):
    """Right prefix and length, but with characters that no real id has. The rule says "characters" and does not say which."""
    _, low, high = FORMS[platform]
    head, sep, body = ident.partition(":")
    return platform != "tiktok" and sep == ":" and head == PREFIX[platform] and low <= len(body) <= high and not has_exact_form(ident, platform)


@st.composite
def nearly_ids(draw):
    """(id, platform): ids that fit, and ids that are one step away from fitting."""
    platform = draw(st.sampled_from(PLATFORMS))
    alphabet, low, high = FORMS[platform]
    length = draw(st.sampled_from((low - 1, low, low, high, high, high + 1, (low + high) // 2)))
    body = draw(st.text(alphabet, min_size=length, max_size=length))
    head = PREFIX[platform]
    change = draw(st.sampled_from(("none", "none", "none", "prefix", "case", "bad_char", "markup", "no_colon", "space")))
    if change == "prefix":
        head = draw(st.sampled_from([p for p in ("yt", "tt", "ig", "fb", "") if p != head]))
    elif change == "case":
        head = head.upper()
    elif change in ("bad_char", "markup") and body:
        bad = draw(st.sampled_from(('"', "'", "<", ">", "&", "/", "?", "#", " ", ".", "%", "\\", "\u0661", "\uff11", "=") if change == "bad_char" else ('"><img src=x>', "</script>", "' on=1 ")))
        at = draw(st.integers(0, len(body) - 1))
        body = body[:at] + bad + body[at + 1:]
    elif change == "space":
        body = body + " "
    return (head + ("" if change == "no_colon" else ":") + body, platform)


@needs_node
class UI17SafePlayers(unittest.TestCase):
    def check_frame(self, player, ident, platform):
        url = urllib.parse.urlsplit(player["src"])
        self.assertEqual((player["tag"], url.scheme), ("iframe", "https"), player)
        self.assertIn(url.netloc, HOSTS[platform], player["src"])
        body = ident.partition(":")[2]
        where = urllib.parse.unquote(url.path).split("/") + [v for values in urllib.parse.parse_qs(url.query).values() for v in values]
        self.assertIn(body, where, f"the frame of {ident!r} is {player['src']}")
        self.assertNotIn("..", url.path)

    @seeded(40)
    @given(st.lists(nearly_ids(), min_size=1, max_size=5, unique_by=lambda x: x[0]))
    @example([("yt:abcdefghij", "youtube"), ("yt:abcdefghijk", "youtube"), ("yt:abcdefghijkl", "youtube"), ("tt:" + "1" * 14, "tiktok"), ("tt:" + "1" * 15, "tiktok")])
    @example([("tt:" + "2" * 22, "tiktok"), ("tt:" + "2" * 23, "tiktok"), ("ig:abcd", "instagram"), ("ig:abcde", "instagram"), ("ig:" + "a" * 21, "instagram")])
    @example([("yt:abcdefghijk", "tiktok"), ("tt:" + "3" * 19, "youtube"), ("ig:abcdefg", "youtube")])
    @example([('yt:ab"><b>cde', "youtube"), ("yt:../../../ab", "youtube"), ("ig:a/../../x", "instagram"), ("ig:abc?x=1#y", "instagram")])
    def test_UI17_a_frame_only_for_the_exact_form_and_of_the_clicked_video(self, ids):
        videos = [vid(i, platform, ident=ident, thumbnail_url=f"thumbs/{i}.jpg") for i, (ident, platform) in enumerate(ids)]
        html = P.page_html(videos, [], [], videos)
        first = Node.run(html, [view("videos"), LOOK])[0]
        self.assertEqual(first["players"], [], "a frame is there before anything was opened")
        shown = [(i, p) for i, p in ids if i in first["videos"]]
        for ident, platform in ids:
            if has_exact_form(ident, platform):
                self.assertIn((ident, platform), shown)
        steps = [view("videos")]
        for ident, _ in shown:
            steps += [click("video", ident), LOOK, step("close"), LOOK]
        out = Node.run(html, steps)
        for (ident, platform), opened, closed in zip(shown, out[::2], out[1::2]):
            self.assertTrue(opened["drawer"]["open"])
            self.assertEqual((closed["drawer"]["open"], closed["players"]), (False, []), f"a closed panel has a frame: {ident!r}")
            self.assertEqual(opened["parseErrors"], [])
            if has_exact_form(ident, platform):
                self.assertEqual(len(opened["players"]), 1, f"{ident!r}: {opened['players']}")
                self.check_frame(opened["players"][0], ident, platform)
                self.assertGreaterEqual(opened["drawer"]["source"], 0)
                self.assertGreater(opened["drawer"]["frame"], opened["drawer"]["source"], "the frame is not after the source link")
            elif unclear_form(ident, platform):
                self.assertLessEqual(len(opened["players"]), 1)
                for player in opened["players"]:
                    self.check_frame(player, ident, platform)
            else:
                self.assertEqual(opened["players"], [], f"{ident!r} on {platform} has a frame")

    def test_UI17_a_page_opened_as_a_file_has_no_frame(self):
        videos = mixed(3)
        html = page_of(videos)
        for url in (P.FILE_URL, "file:///C:/Users/someone/out/niche-research.html", "file://server/share/niche-research.html"):
            steps = [view("videos"), hover(videos[0]["id"]), wait(), LOOK]
            for v in videos:
                steps += [click("video", v["id"]), wait(), LOOK, step("close")]
            steps += [view("film"), click("format", "one"), LOOK, click("video", videos[0]["id"], nth=0), wait(), LOOK]
            for snap in Node.run(html, steps, url=url):
                self.assertEqual(snap["players"], [], url)
                self.assertNotIn("iframe", snap["tags"])

    def test_UI17_every_way_to_close_removes_the_frame(self):
        videos = mixed(3)
        for how in ("button", "backdrop", "escape"):
            for v in videos:
                opened, closed = Node.run(page_of(videos), [view("videos"), click("video", v["id"]), LOOK, step("leave", to="backdrop"), step("close", how=how), step("leave"), wait(), LOOK])
                self.assertEqual(len(opened["players"]), 1)
                self.assertEqual((closed["drawer"]["open"], closed["players"]), (False, []), how)

    def test_UI17_the_frame_follows_the_clicked_video_inside_a_format(self):
        videos = [vid(1, "youtube"), vid(2, "youtube"), vid(3, "tiktok")]
        for v in videos:
            listed, opened, back = Node.run(page_of(videos), [click("format", "one"), LOOK, click("video", v["id"]), LOOK, click("back"), LOOK])
            self.assertEqual(listed["players"], [], "the panel of a format was not asked for a video")
            self.assertEqual(len(opened["players"]), 1)
            self.check_frame(opened["players"][0], v["id"], v["platform"])
            self.assertEqual(back["players"], [])


# ---------------------------------------------------------------------------------------------- UI18

def plays(ident, platform):
    return platform in ("youtube", "tiktok") and has_exact_form(ident, platform)


@needs_node
class UI18RestToWatch(unittest.TestCase):
    def videos(self):
        return [vid(1, "youtube"), vid(2, "tiktok"), vid(3, "instagram"), vid(4, "youtube"), vid(5, "tiktok"), vid(6, "youtube", ident="yt:short")]

    def one(self, snap, v):
        self.assertEqual(len(snap["players"]), 1, f"{v['id']}: {snap['players']}")
        player = snap["players"][0]
        self.assertIn(v["id"].partition(":")[2], player["src"])
        self.assertIn(urllib.parse.urlsplit(player["src"]).netloc, HOSTS[v["platform"]])
        self.assertTrue(player["src"].startswith("https://"))
        self.assertTrue(silent(player), f"this player has sound: {player['src']}")

    @seeded(60)
    @given(st.lists(st.tuples(st.one_of(st.none(), st.integers(0, 5)), st.sampled_from((0, 20, REST)), st.integers(0, 5)), min_size=1, max_size=8), st.sampled_from(("videos", "film")))
    def test_UI18_at_most_one_silent_player_wherever_the_mouse_goes(self, walk, where):
        videos = self.videos()
        listed = Node.run(page_of(videos, styles=[]), [view(where), LOOK])[0]["videos"]
        covers = [v for v in videos if v["id"] in listed]
        self.assertGreaterEqual(len(covers), 3)
        walk = [(None if t is None else t % len(covers), dwell, part) for t, dwell, part in walk]
        videos = covers
        steps = [view(where), step("leave")]
        for target, dwell, part in walk:
            move = step("leave") if target is None else hover(videos[target]["id"], part=part)
            steps += [move, wait(dwell), LOOK]
        out = Node.run(page_of(videos, styles=[]), steps)
        current, rested = None, 0
        for (target, dwell, _), snap in zip(walk, out):
            rested = rested + dwell if target == current else dwell
            current = target
            self.assertLessEqual(len(snap["players"]), 1, snap["players"])
            if target is None or not plays(videos[target]["id"], videos[target]["platform"]):
                self.assertEqual(snap["players"], [], f"a player runs with the mouse on {target}, walk {walk}")
            elif rested >= REST:
                self.one(snap, videos[target])
            else:
                for player in snap["players"]:
                    self.assertIn(videos[target]["id"].partition(":")[2], player["src"], "the player of another cover still runs")

    def test_UI18_it_stops_when_the_mouse_leaves(self):
        videos = self.videos()
        for where in ("videos", "film", "edit"):
            for to in ("title", "window", "backdrop"):
                on, off, later = Node.run(page_of(videos), [view(where), hover(videos[0]["id"]), wait(), LOOK, step("leave", to=to), LOOK, wait(), LOOK])
                self.one(on, videos[0])
                self.assertEqual((off["players"], later["players"]), ([], []), f"{where}, leave to {to}")

    def test_UI18_moving_on_the_cover_is_not_leaving_it(self):
        videos = self.videos()
        steps = [view("videos"), hover(videos[0]["id"], part=0), wait(), LOOK]
        for part in (1, 2, 3, 4, 5, 6, 7, 0):
            steps += [hover(videos[0]["id"], part=part), wait(50), LOOK]
        for snap in Node.run(page_of(videos), steps):
            self.one(snap, videos[0])

    def test_UI18_a_pass_over_is_not_a_rest_and_a_late_start_never_happens(self):
        videos = self.videos()
        steps = [view("videos")]
        for v in videos * 2:
            steps += [hover(v["id"]), wait(10), LOOK]
        steps += [step("leave"), LOOK, wait(), LOOK]
        out = Node.run(page_of(videos), steps)
        for snap in out[:-2]:
            self.assertEqual(snap["players"], [], "a player started 10 ms after the mouse came over a cover")
        self.assertEqual((out[-2]["players"], out[-1]["players"]), ([], []), "a player started after the mouse had left")

    def test_UI18_instagram_does_not_play(self):
        videos = self.videos()
        snap = Node.run(page_of(videos), [view("videos"), hover(videos[2]["id"]), wait(20_000), LOOK])[0]
        self.assertEqual(snap["players"], [])

    def test_UI18_not_with_reduced_motion(self):
        videos = self.videos()
        steps = [view("videos")]
        for v in videos:
            steps += [hover(v["id"]), wait(), LOOK]
        for snap in Node.run(page_of(videos), steps, reducedMotion=True):
            self.assertEqual(snap["players"], [])

    def test_UI18_not_by_touch(self):
        videos = self.videos()
        for touch_screen_only in (True, False):  # False: a laptop with a touch screen, where the media queries say mouse
            steps = [view("videos")]
            for v in videos[:2]:
                steps += [step("hold", act="video", id=v["id"]), wait(), LOOK, step("leave", to="window")]
            for snap in Node.run(page_of(videos), steps, touch=touch_screen_only):
                self.assertEqual(snap["players"], [], f"touch only: {touch_screen_only}")
        closed = Node.run(page_of(videos), [view("videos"), click("video", videos[0]["id"]), step("close"), wait(), LOOK], touch=True)[0]
        self.assertEqual(closed["players"], [], "a tap, then closing the panel, left a player running")

    def test_UI18_a_click_on_a_playing_cover_leaves_only_the_panel(self):
        videos = self.videos()
        opened, closed = Node.run(page_of(videos), [view("videos"), hover(videos[0]["id"]), wait(), click("video", videos[0]["id"]), step("leave", to="backdrop"), wait(), LOOK,
                                                    step("close"), step("leave"), wait(), LOOK])
        self.assertEqual([p["drawer"] for p in opened["players"]], [True], opened["players"])
        self.assertEqual(closed["players"], [])

    def test_UI18_covers_inside_a_panel_have_at_most_one_player(self):
        videos = self.videos()
        steps = [click("format", "one")]
        for v in videos[:4]:
            steps += [hover(v["id"], sel='#drawer [data-act="video"]'), wait(), LOOK]
        steps += [step("leave", to="window"), wait(), LOOK]
        out = Node.run(page_of(videos), steps)
        for v, snap in zip(videos, out[:-1]):
            self.assertLessEqual(len(snap["players"]), 1, snap["players"])
            if snap["players"]:
                self.assertTrue(plays(v["id"], v["platform"]))
                self.one(snap, v)
        self.assertEqual(out[-1]["players"], [])


# ---------------------------------------------------------------------------------------------- UI19

def busy_page():
    videos = mixed(9)
    formats = [P.film_format("fa", videos[:5]), P.film_format("fb", videos[2:8], score=60.0, sat=P.saturation_of(level="crowded")), P.film_format("fc", videos[6:], score=40.0)]
    for f in formats:
        f["verticals"] = [{"key": "money", "count": 3}, {"key": "food", "count": 3}] if f["format_id"] != "fc" else [{"key": "money", "count": 3}]
    styles = [P.edit_style("sa", "talking_head_selfie", videos[:5]), P.edit_style("sb", "screen_demo", videos[3:])]
    return videos, P.page_html(videos, formats, styles, videos)


ACTION = st.fixed_dictionaries({"kind": st.sampled_from(("filter", "filter", "panel", "panel", "view")), "n": st.integers(0, 200), "m": st.integers(0, 10),
                                "how": st.sampled_from(("button", "backdrop", "escape")), "keyboard": st.booleans()})


@needs_node
class UI19PlaceIsKept(unittest.TestCase):
    @seeded(60)
    @given(st.lists(ACTION, min_size=1, max_size=8))
    def test_UI19_the_used_control_has_the_focus_again(self, actions):
        _, html = busy_page()
        out = Node.run(html, [step("use", **a) for a in actions])
        for k, (action, result) in enumerate(zip(actions, out)):
            if result["kind"] in ("view", "none"):
                continue
            if result["kind"] == "panel":
                self.assertTrue(result["opened"], result)
                self.assertFalse(result["open"], result)
            if result["exists"]:
                self.assertTrue(result["focused"], f"step {k} {action}: used {result['used']}, the focus is on {result['focus']}")

    def used(self, *actions, html=None):
        return Node.run(html or busy_page()[1], [step("use", **a) for a in actions])

    def test_UI19_each_filter_and_topic_control_keeps_the_focus(self):
        views = ({"kind": "view", "n": 0}, {"kind": "view", "n": 1}, {"kind": "view", "n": 2})
        lost = []
        for v in views:
            for n in range(30):  # more than the page has, so each one is used
                for m in (1, 2):
                    r = self.used(v, {"kind": "filter", "n": n, "m": m})[-1]
                    if r["exists"] and not r["focused"]:
                        lost.append((v["n"], r["used"], r["focus"]))
        self.assertEqual(lost, [], f"(view, control used, control with the focus): {lost[:4]}")

    def test_UI19_the_same_video_in_two_cards_gives_focus_to_the_one_used(self):
        a, b = vid(1, "tiktok"), vid(2, "youtube")
        html = page_of([a, b], [P.film_format("fa", [a, b]), P.film_format("fb", [a, b], score=50.0)], [])
        for how in ("button", "backdrop", "escape"):
            steps, after = [], []
            for card in ("fb", "fa"):
                sel = f'#results [data-format="{card}"] [data-act="video"]'
                steps += [step("click", sel=sel, id=a["id"]), step("close", how=how), wait(500), LOOK]
                after.append(card)
            for card, snap in zip(after, Node.run(html, steps)):
                self.assertEqual((snap["focus"]["act"], snap["focus"]["id"], snap["focus"]["card"]), ("video", a["id"], card), how)

    def test_UI19_back_from_a_video_and_then_close_returns_to_the_card(self):
        a, b = vid(1, "tiktok"), vid(2, "youtube")
        out = Node.run(page_of([a, b]), [click("format", "one"), click("video", a["id"]), click("back"), step("close", how="escape"), wait(500), LOOK])[0]
        self.assertEqual((out["drawer"]["open"], out["focus"]["act"], out["focus"]["id"]), (False, "format", "one"))

    def test_UI19_an_opener_that_is_gone_does_not_break_the_page(self):
        videos, html = busy_page()
        out = Node.run(html, [click("format", "fa"), click("go-edit"), wait(500), LOOK, click("view", "film"), LOOK])
        self.assertEqual((out[0]["drawer"]["open"], out[0]["parseErrors"], out[0]["players"]), (False, [], []))
        self.assertTrue(out[1]["cards"])

    def test_UI19_a_filter_that_empties_the_page_keeps_its_focus(self):
        _, html = busy_page()
        snap = Node.run(html, [choose("crowd", "saturated"), wait(500), LOOK])[0]
        self.assertEqual(snap["cards"], [])
        self.assertEqual((snap["focus"] or {}).get("key"), "crowd", snap["focus"])


# ---------------------------------------------------------------------------------------------- UI20

SETUP_WORD = "Organic content researcher"
FILES = ("windows.json", "niche-research.html", "formats.json", "hot-now.html")


def still(body):
    """The page without its clock times: two requests in two different seconds are still the same page."""
    return re.sub(r"\b1[6-9]\d{8}(\.\d+)?\b", "TIME", body)


class UI20OpensAtOnce(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._td.cleanup)
        for target, name, value in ((D, "DB_PATH", os.path.join(cls._td.name, "store.sqlite")), (app_mod, "OUT", os.path.join(cls._td.name, "out"))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            cls.addClassCleanup(patch.stop)
        os.makedirs(app_mod.OUT, exist_ok=True)
        D.connect().close()

        class Quiet(app_mod.Handler):
            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **kw: Quiet(*a, directory=app_mod.OUT, **kw))
        cls.port = server.server_address[1]
        port = mock.patch.object(app_mod.Handler, "port", cls.port)
        port.start()
        cls.addClassCleanup(port.stop)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{self.port}"})
            resp = conn.getresponse()
            body = resp.read().decode("utf-8")
        finally:
            conn.close()
        return resp.status, resp.headers.get("content-type"), resp.headers.get("cache-control"), body

    @contextlib.contextmanager
    def output(self, files):
        with tempfile.TemporaryDirectory() as out:
            for name, text in files.items():
                with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
                    fh.write(text)
            with mock.patch.object(app_mod, "OUT", out):
                yield out

    def page(self, path):
        status, kind, cache, body = self.get(path)
        self.assertEqual((status, kind, cache), (200, "text/html; charset=utf-8", "no-store"), path)
        return body

    @seeded(40)
    @given(st.fixed_dictionaries({}, optional={name: st.sampled_from(("{}", "<!doctype html><title>x</title>", "", "not json")) for name in FILES}),
           st.sampled_from(("", "?", "?days=7", "?x=%3Cb%3E")))
    def test_UI20_slash_is_the_research_page_exactly_when_windows_json_is_there(self, files, query):
        if "windows.json" in files:  # refresh writes both
            files = {"niche-research.html": "<!doctype html><title>research</title><p>the research page</p>", **files}
        with self.output(files):
            root, setup = self.page("/" + query), self.page("/setup" + query)
            self.assertIn(SETUP_WORD, setup)
            if "windows.json" in files:
                self.assertEqual(still(root), still(self.page("/niche-research.html" + query)))
                self.assertNotEqual(root, setup)
            else:
                self.assertEqual(still(root), still(setup))

    def test_UI20_the_answer_changes_when_a_refresh_writes_the_files(self):
        with self.output({}) as out:
            self.assertEqual(still(self.page("/")), still(self.page("/setup")))
            for name, text in (("niche-research.html", "<!doctype html><p>fresh research</p>"), ("windows.json", "{}")):
                with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
                    fh.write(text)
            self.assertEqual(still(self.page("/")), still(self.page("/niche-research.html")))
            self.assertNotEqual(self.page("/"), self.page("/setup"))
            self.assertIn(SETUP_WORD, self.page("/setup"))
            os.remove(os.path.join(out, "windows.json"))
            self.assertEqual(still(self.page("/")), still(self.page("/setup")))

    def test_UI20_all_three_on_the_files_of_a_real_refresh(self):
        real = page_of(mixed(3))
        with self.output({"windows.json": "{}", "niche-research.html": real}):
            self.assertEqual(still(self.page("/")), still(self.page("/niche-research.html")))
            self.assertIn('data-act="view"', self.page("/"))
            self.assertNotIn('data-act="view"', self.page("/setup"))
            self.assertIn(SETUP_WORD, self.page("/setup"))


# ---------------------------------------------------------------------------------------------- UI21

COVER_PROBE = """<script>
(function () {
  var out = [];
  ['film', 'edit', 'videos'].forEach(function (view) {
    var tab = document.querySelector('[data-act="view"][data-id="' + view + '"]');
    if (tab) tab.click();
    [].forEach.call(document.querySelectorAll('#results [data-act="video"]'), function (cover, k) {
      var bad = null, n = 0;
      for (var i = 0; i <= 8; i++) for (var j = 0; j <= 8; j++) {
        cover.scrollIntoView({ block: 'center', inline: 'center' });
        var r = cover.getBoundingClientRect();
        if (r.width < 24 || r.height < 24) { bad = bad || ['too small', r.width, r.height]; continue; }
        // Each point is brought to the middle of the window, away from any bar that stays at an edge.
        window.scrollBy(0, r.top + 8 + j / 8 * (r.height - 16) - window.innerHeight / 2);
        r = cover.getBoundingClientRect();
        var el = document.elementFromPoint(r.left + 8 + i / 8 * (r.width - 16), r.top + 8 + j / 8 * (r.height - 16));
        n++;
        if (!el || !(el === cover || cover.contains(el))) bad = bad || [i, j, el ? el.tagName + '.' + el.className : null];
      }
      out.push({ view: view, k: k, id: cover.dataset.id, points: n, bad: bad });
    });
  });
  var pre = document.createElement('pre'); pre.id = 'probe'; pre.textContent = btoa(JSON.stringify(out)); document.body.appendChild(pre);
})();
</script>"""


def film_of(sizes, kinds):
    """Formats with their own videos. Returns (formats, {video id: url})."""
    formats, urls = [], {}
    for i, (n, kind) in enumerate(zip(sizes, kinds)):
        own = [vid(i * 10 + k, PLATFORMS[(i + k) % 3]) for k in range(n)]
        formats.append({**fmt(i * 10, kind, 3, 90.0 - i)[0], "format_id": f"f{i}", "format_label": "Format " + words(i), "examples": own})
        urls.update({v["id"]: v["url"] for v in own})
    return formats, urls


@needs_node
class UI21CoverOpensVideo(unittest.TestCase):
    @seeded(30)
    @given(st.lists(st.tuples(st.integers(1, 6), st.sampled_from(("proven", "proven", "unproven", "older"))), min_size=1, max_size=4),
           st.sampled_from(("film", "edit", "videos")), st.lists(st.integers(0, 100), min_size=1, max_size=4))
    def test_UI21_a_cover_opens_the_panel_of_its_video(self, specs, where, picks):
        specs = sorted(specs, key=lambda s: s[1] != "proven")
        formats, urls = film_of([s[0] for s in specs], [s[1] for s in specs])
        videos = [v for f in formats for v in f["examples"]]
        html = page_of(videos, formats)
        first = Node.run(html, [view(where), LOOK])[0]
        covers = [c["id"] for c in first["covers"]]
        self.assertTrue(covers, f"the {where} view shows no cover")
        for n in picks:
            at = n % len(covers)
            snap = Node.run(html, [view(where), step("click", act="video", sel='#results [data-act="video"]', nth=at), LOOK])[0]
            self.assertTrue(snap["drawer"]["open"], f"{where}: cover {at} ({covers[at]}) opened nothing")
            self.assertEqual(snap["drawerSource"], [urls[covers[at]]], f"{where}: cover {at} ({covers[at]}) opened another panel: {snap['drawer']['text'][:120]}")

    def test_UI21_the_rest_of_a_film_card_opens_its_format(self):
        formats, _ = film_of([4, 2, 3], ["proven", "proven", "unproven"])
        html = page_of([v for f in formats for v in f["examples"]], formats)
        for i in range(3):
            snap = Node.run(html, [click("format", f"f{i}"), LOOK])[0]
            self.assertEqual(snap["drawerSource"] == [] or len(snap["drawer"]["videos"]) > 1, True)
            self.assertIn("Format " + words(i), snap["drawer"]["text"])
            self.assertEqual(snap["drawer"]["videos"], [v["id"] for v in formats[i]["examples"]][:len(snap["drawer"]["videos"])])

    @unittest.skipUnless(CHROME, "no Chrome, so there is no layout to ask")
    def test_UI21_no_other_element_lies_over_a_cover(self):
        formats, _ = film_of([6, 4, 2, 1], ["proven", "proven", "unproven", "older"])
        for f in formats[:2]:
            f["examples"][0]["thumbnail_url"] = "https://img.invalid/a.jpg"
        videos = [v for f in formats for v in f["examples"]]
        html = page_of(videos, formats)
        at, head = html.rindex("</body>"), html.index("<script")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            path = os.path.join(td, "page.html")
            with open(path, "w", encoding="utf-8") as fh:
                clock = f"<script>Date.now = function () {{ return {NOW * 1000}; }};</script>"
                fh.write(html[:head] + clock + html[head:at] + COVER_PROBE + html[at:])
            for size in ("1280,900", "600,900"):
                dom = dump_dom(path, size, os.path.join(td, "profile" + size[:3]))
                found = re.search(r'<pre id="probe">([^<]*)</pre>', dom)
                self.assertIsNotNone(found, "the probe did not run: " + dom[-500:])
                covers = json.loads(base64.b64decode(html_lib.unescape(found.group(1))))
                self.assertEqual({c["view"] for c in covers}, {"film", "edit", "videos"})
                self.assertEqual([c for c in covers if c["bad"] or not c["points"]][:5], [], f"window {size}: something lies over a cover")


# ---------------------------------------------------------------------------------------------- UI22 and the match view

SAID = {"me talking to camera": "talking_head_selfie", "screen recording of my app": "screen_demo", "desk vlog of my day": "desk_vlog",
        "a podcast interview": "interview", "my new budgeting idea": None, "zqab": None}
TILES = ("talking_head_selfie", "screen_demo", "desk_vlog", "interview", "handheld_pov", "side_by_side")


@needs_node
class Served(unittest.TestCase):
    """The page as the app serves it, with the app answering its questions. Temp folders, one local port."""

    @classmethod
    def setUpClass(cls):
        cls.now = int(time.time())
        td = tempfile.TemporaryDirectory()
        cls.addClassCleanup(td.cleanup)
        for target, name, value in ((D, "DB_PATH", os.path.join(td.name, "store.sqlite")), (app_mod, "OUT", os.path.join(td.name, "out"))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            cls.addClassCleanup(patch.stop)
        db = D.connect()
        cls.addClassCleanup(db.close)
        for i in range(36):
            P.store_video(db, f"tt:{i}", f"maker{i % 9}", 0.4 + i * 0.3, 60_000 + 9_000 * i, "3 mistakes killing your savings", now=cls.now,
                                visual=("talking head", "screen recording or app demo")[i % 2], captions="word_by_word" if i % 4 else "headline_only")
        cls.store_more(db)
        db.commit()
        refresh.build(db, app_mod.OUT, now_ts=cls.now, copy_thumbs=False)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **kw: app_mod.Handler(*a, directory=app_mod.OUT, **kw))
        port = mock.patch.object(app_mod.Handler, "port", server.server_address[1])
        port.start()
        cls.addClassCleanup(port.stop)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.site = f"http://127.0.0.1:{server.server_address[1]}"
        cls.html = cls.get("/niche-research.html")
        cls.footage = {r["id"]: r["footage"] for r in json.loads(cls.get("/api/edit-styles"))["references"]}

    @classmethod
    def store_more(cls, db):
        """For a class that needs more in the store than the clips above."""

    @classmethod
    def get(cls, path):
        conn = http.client.HTTPConnection("127.0.0.1", int(cls.site.rsplit(":", 1)[1]), timeout=10)
        try:
            conn.request("GET", path)
            return conn.getresponse().read().decode("utf-8")
        finally:
            conn.close()

    def run_page(self, steps):
        return Node.run(self.html, [view("edit"), *steps], server=self.site, url=self.site + "/niche-research.html", now=self.now)

    def say(self, words_):
        return [step("fill", field="q-about", value=words_), step("submit")]

    def check_footage(self, snap, kind, why):
        self.assertEqual(snap["pressed"], [kind] if kind else [], why)
        # Only these two kinds have clips here. For another kind the app may offer the nearest edit it has.
        if kind in ("talking_head_selfie", "screen_demo"):
            self.assertTrue(snap["videos"], why + ": no clips")
            self.assertEqual({self.footage[i] for i in snap["videos"]} - {kind}, set(), why + ": clips of another kind of footage are shown")


class UI22NewestWords(Served):
    @seeded(40)
    @given(st.lists(st.one_of(st.tuples(st.just("tap"), st.sampled_from(TILES)), st.tuples(st.just("say"), st.sampled_from(sorted(SAID))), st.tuples(st.just("again"), st.just(None))), min_size=1, max_size=6))
    @example([("tap", "screen_demo"), ("say", "me talking to camera"), ("again", None)])
    @example([("tap", "screen_demo"), ("say", "zqab"), ("again", None)])
    @example([("say", "me talking to camera"), ("tap", "screen_demo"), ("again", None)])
    def test_UI22_the_newest_of_words_and_tile_decides(self, moves):
        steps, sent, done = [], None, []
        for kind, value in moves:
            if kind == "tap":
                steps += [click("footage", value), LOOK]
            elif kind == "say":
                if value == sent:
                    continue  # the same words a second time is the move "again"
                sent = value
                steps += self.say(value) + [LOOK]
            elif sent is None:
                continue
            else:
                steps += [step("submit"), LOOK]
            done.append((kind, value))
        if not done:
            return
        force, from_words = None, False
        for k, ((kind, value), snap) in enumerate(zip(done, self.run_page(steps))):
            why = f"after {done[:k + 1]}"
            if kind == "tap":
                if value == force:
                    # A tap on the tile already chosen may keep it or take the choice back: the rule does not say.
                    self.assertIn(snap["pressed"], ([], [value]), why)
                    force = (snap["pressed"] or [None])[0]
                else:
                    force = value
                from_words = False
            elif kind == "say" and SAID[value]:
                force, from_words = SAID[value], True
            elif kind == "say" and from_words:
                # Words without a kind after words with one: the rule names only a chosen tile, so nothing is claimed.
                force = (snap["pressed"] or [None])[0]
            self.check_footage(snap, force, why)

    def test_UI22_words_typed_after_a_tile_decide_and_enter_sends_them(self):
        for words_, kind in SAID.items():
            tile = "screen_demo" if kind != "screen_demo" else "talking_head_selfie"
            snap = self.run_page([click("footage", tile), step("fill", field="q-about", value=words_), step("enter", field="q-about"), LOOK])[0]
            self.check_footage(snap, kind or tile, f"tile {tile}, then {words_!r} and Enter")


    @seeded(20)
    @given(st.sampled_from(("talking_head_selfie", "screen_demo")), st.lists(st.one_of(st.tuples(st.just("q-sec"), st.sampled_from(("8", "12", "45", "90", ""))),
           st.tuples(st.just("q-talk"), st.sampled_from(("1", "0", "")))), min_size=1, max_size=4))
    @example("talking_head_selfie", [("q-sec", "12")])
    @example("talking_head_selfie", [("q-talk", "0")])
    @example("screen_demo", [("q-sec", "8"), ("q-talk", "1"), ("q-sec", "")])
    def test_UI22_a_new_choice_of_seconds_or_speech_counts_at_once(self, tile, choices):
        chosen, steps, meant = {"q-sec": "", "q-talk": ""}, [click("footage", tile)], []
        for field, value in choices:
            if chosen[field] == value:
                continue  # not a new choice
            chosen[field] = value
            steps += [step("fill", field=field, value=value), wait(), LOOK]
            meant.append(dict(chosen))
        if not meant:
            return
        for k, (snap, now_chosen) in enumerate(zip(self.run_page(steps), meant)):
            why = f"{tile}, then {choices} without Match, at choice {k + 1}"
            asked = urllib.parse.parse_qs(urllib.parse.urlsplit(snap["asked"][-1]).query)
            self.assertEqual((asked.get("seconds", [""])[0], asked.get("speech", [""])[0]), (now_chosen["q-sec"], now_chosen["q-talk"]), why)
            # What the same choices show when the Match button is pressed.
            pressed = self.run_page([click("footage", tile), step("fill", field="q-sec", value=now_chosen["q-sec"]), step("fill", field="q-talk", value=now_chosen["q-talk"]),
                                     step("submit"), wait(), LOOK])[0]
            self.assertEqual((snap["results"], snap["videos"]), (pressed["results"], pressed["videos"]), why)

    def test_UI22_words_typed_but_not_sent_are_still_new_after_a_topic_press(self):
        topics = [t for t in self.run_page([LOOK])[0]["topics"] if t != "all"]
        self.assertTrue(topics, "no topic to press")
        for words_, kind in SAID.items():
            if not kind:
                continue
            tile = "screen_demo" if kind != "screen_demo" else "talking_head_selfie"
            with self.subTest(words=words_, tile=tile):
                out = self.run_page([click("footage", tile), wait(), step("type", field="q-about", value=words_), step("tap", act="topic", id=topics[0]), wait(),
                                     step("submit"), wait(), LOOK, click("footage", tile), wait(), step("submit"), wait(), LOOK])
                pressed, sent, again = out
                self.assertTrue(pressed["clicked"], "the topic press was lost")
                self.check_footage(sent, kind, "the words were typed after the tile and sent with Match: they are the newest")
                self.assertEqual(sent["ask"]["q-about"], words_)
                self.check_footage(again, tile, "the same words sent again keep the tile chosen after them")

    def test_UI22_new_seconds_change_what_is_shown(self):
        """A guard for the test above: the choice of seconds is something a person can see."""
        before, after = self.run_page([click("footage", "talking_head_selfie"), LOOK, step("fill", field="q-sec", value="12"), wait(), LOOK])
        self.assertNotEqual(before["results"], after["results"])


class UI23CopyInTheMatchView(Served):
    def test_UI23_the_copy_of_a_match_has_every_step_shown(self):
        asked = self.say("me talking to camera") + [LOOK]
        cards = self.run_page(asked)[0]["styles"]
        self.assertTrue(cards)
        for card in cards:
            snap = self.run_page(self.say("me talking to camera") + [step("click", act="copy", sel=f'#results [data-style="{card["id"]}"] [data-act="copy"]'), LOOK])[0]
            self.assertEqual(len(snap["clips"]), 1)
            for one in card["steps"]:
                self.assertIn(one, snap["clips"][0])
            self.assertLessEqual(len(re.findall(r"https?://\S+", snap["clips"][0])), 3)


# ---------------------------------------------------------------------------------------------- UI23

def loose(alphabet="abc XYZ 019 &<>\"'%#é"):
    """Words with the signs that HTML would have to escape."""
    return st.text(alphabet, min_size=1, max_size=14).map(lambda t: "q " + " ".join(t.split()) + " q")


@needs_node
class UI23Copy(unittest.TestCase):
    def check_text(self, text, urls, data):
        links = re.findall(r"https?://\S+", text)
        self.assertLessEqual(len(links), 3, text)
        self.assertLessEqual(set(links), set(urls), text)
        for given_words in sorted(data, key=len, reverse=True):
            text = text.replace(given_words, " ")
        self.assertIsNone(re.search(r"<|>|&#?\w+;", text), "there is HTML in the copied text: " + text)

    @seeded(40)
    @given(loose(), loose(), loose(), st.lists(loose(), min_size=1, max_size=7), loose(), st.integers(1, 7))
    def test_UI23_the_copy_of_a_format_is_its_whole_plan_in_plain_text(self, name, hook, screen, beats, payoff, n):
        beats = [f"{k}) {b}" for k, b in enumerate(beats)]  # each beat its own words, so their order can be read
        videos = [vid(k, PLATFORMS[k % 3]) for k in range(n)]
        f = P.film_format("one", videos, format_label=name, blueprint={"hook_template": hook, "visual_structure": screen, "beats": beats, "payoff": payoff})
        before, after = Node.run(page_of(videos, [f]), [click("format", "one"), LOOK, click("copy", sel='#drawer [data-act="copy"]'), LOOK])
        mine = [c for c in before["copies"] if c["drawer"]]
        self.assertEqual(len(mine), 1, "the panel of a format has one copy control")
        self.assertEqual(before["clips"], [], "nothing is copied before the click")
        self.assertEqual(len(after["clips"]), 1, after["clips"])
        text = after["clips"][0]
        for part in (name, hook, screen, payoff):
            self.assertIn(part, text)
        at = -1
        for beat in beats:
            at = text.find(beat, at + 1)
            self.assertGreaterEqual(at, 0, f"beat {beat!r} is missing or out of order in: {text}")
        self.check_text(text, [v["url"] for v in videos], [name, hook, screen, payoff, *beats])
        said = [c for c in after["copies"] if c["drawer"]]
        self.assertNotEqual((said[0]["label"], said[0]["name"]), (mine[0]["label"], mine[0]["name"]), "the control does not say that it is done")

    @seeded(30)
    @given(st.lists(st.tuples(st.integers(1, 6), st.lists(loose(), min_size=1, max_size=6)), min_size=1, max_size=3), st.data())
    def test_UI23_the_copy_of_an_edit_is_its_name_and_steps(self, specs, data):
        styles, refs = [], []
        for i, (n, steps) in enumerate(specs):
            own = [vid(i * 10 + k, PLATFORMS[(i + k) % 3]) for k in range(n)]
            mechanics = [{"key": f"k{j}", "label": "Part", "value": "v", "step": f"{j}. {text}", "basis": "seen", "support": n, "of": n} for j, text in enumerate(steps)]
            styles.append(P.edit_style(words(i), "talking_head_selfie", own, mechanics=mechanics))
            refs += own
        html = page_of(refs, [], styles)
        first = Node.run(html, [view("edit"), LOOK])[0]
        self.assertEqual([c["id"] for c in first["styles"]], [s["style_id"] for s in styles])
        self.assertEqual(sorted(c["card"] for c in first["copies"]), sorted(s["style_id"] for s in styles), "every card has one copy control")
        k = data.draw(st.integers(0, len(styles) - 1))
        card, style = first["styles"][k], styles[k]
        snap = Node.run(html, [view("edit"), step("click", act="copy", sel=f'#results [data-style="{style["style_id"]}"] [data-act="copy"]'), LOOK])[0]
        self.assertEqual(len(snap["clips"]), 1, snap["clips"])
        text = snap["clips"][0]
        self.assertIn(style["label"], text)
        self.assertEqual(len(card["steps"]), len(style["mechanics"]), card["steps"])
        for shown in card["steps"]:
            self.assertIn(shown, text, "a step is shown but not copied")
        urls = [r["url"] for r in refs if r["id"] in style["reference_ids"]]
        self.check_text(text, urls, [style["label"], *card["steps"], *(m["step"] for m in style["mechanics"])])
        labels = {c["card"]: c["label"] for c in snap["copies"]}
        before = {c["card"]: c["label"] for c in first["copies"]}
        self.assertNotEqual(labels[style["style_id"]], before[style["style_id"]], "the control does not say that it is done")
        self.assertEqual({a: b for a, b in labels.items() if a != style["style_id"]}, {a: b for a, b in before.items() if a != style["style_id"]}, "another card says it was copied")

    def test_UI23_a_name_with_signs_is_copied_with_those_very_signs(self):
        videos = [vid(i, PLATFORMS[i % 3]) for i in range(3)]
        for name in ("Before & after", "Under < 10 seconds", "Q&A <live> &amp; more"):
            with self.subTest(name=name):
                html = page_of(videos, [], [P.edit_style("signs", "talking_head_selfie", videos, label=name)])
                snap = Node.run(html, [view("edit"), step("click", act="copy", sel='#results [data-style="signs"] [data-act="copy"]'), LOOK])[0]
                self.assertEqual(len(snap["clips"]), 1, snap["clips"])
                self.assertIn(name, snap["clips"][0])
                self.assertNotRegex(snap["clips"][0].replace(name, " "), r"&#?\w+;", "there is an escaped sign in the copied text")

    def test_UI23_it_copies_from_a_file_and_never_says_done_when_it_was_not(self):
        html = page_of(mixed(5))
        from_file = Node.run(html, [click("format", "one"), click("copy"), LOOK], url=P.FILE_URL)[0]
        self.assertEqual(len(from_file["clips"]), 1)
        before, after = Node.run(html, [click("format", "one"), LOOK, click("copy"), wait(100), LOOK], clipboard="refused")
        self.assertEqual(after["clips"], [])
        self.assertNotIn("copied", after["copies"][0]["label"].lower(), "the clipboard refused, and the control says it is copied")


# ---------------------------------------------------------------------------------------------- UI24

@needs_node
class UI24OneStepBack(unittest.TestCase):
    @seeded(50)
    @given(st.integers(0, 40), st.lists(st.one_of(st.tuples(st.just("deeper"), st.integers(0, 9)), st.tuples(st.just("deeper"), st.integers(0, 9)), st.tuples(st.just("escape"), st.just(0))), min_size=1, max_size=10))
    def test_UI24_escape_goes_back_one_panel_and_closes_the_first(self, opener, moves):
        _, html = busy_page()
        openers = len(Node.run(html, [LOOK])[0]["videos"])
        start = step("click", act="video", sel='#results [data-act="video"], #results [data-act="format"]', nth=opener % (openers + 3))
        steps = [start, LOOK]
        for kind, n in moves:
            steps += [step("deeper", n=n), LOOK] if kind == "deeper" else [step("close", how="escape"), LOOK]
        steps += [step("close", how="escape"), LOOK] * (len(moves) + 1)
        out = iter(Node.run(html, steps))
        first = next(out)
        self.assertTrue(first["drawer"]["open"])
        shown, earlier = first["drawer"]["text"], []
        trail = [shown[:30]]

        def escape():
            nonlocal shown
            snap = next(out)
            if earlier:
                shown = earlier.pop()
                self.assertTrue(snap["drawer"]["open"], f"Escape closed a panel that was opened from another one: {trail}")
                self.assertEqual(snap["drawer"]["text"], shown, f"Escape did not show the earlier panel: {trail}")
            else:
                self.assertFalse(snap["drawer"]["open"], f"Escape did not close the first panel: {trail}")

        for kind, _n in moves:
            if kind == "deeper":
                clicked, snap = next(out)["clicked"], next(out)
                if clicked and snap["drawer"]["text"] != shown:
                    earlier.append(shown)
                    shown = snap["drawer"]["text"]
                    trail.append(shown[:30])
            elif not earlier and not shown:
                next(out)
            else:
                was_last = not earlier
                escape()
                trail.append("Escape")
                if was_last:
                    return  # the panel is closed; nothing is left to open from
        while earlier:
            escape()
        escape()

    def test_UI24_after_close_a_new_panel_is_a_first_panel(self):
        _, html = busy_page()
        opener = step("click", act="format", sel='#results [data-act="format"]')
        out = Node.run(html, [opener, step("deeper", n=0), click("close", sel='#drawer [data-act="close"]'), opener, step("close", how="escape"), LOOK])
        self.assertFalse(out[-1]["drawer"]["open"], "Escape showed a panel from before the last close")


# ---------------------------------------------------------------------------------------------- UI25

PICK = st.one_of(st.tuples(st.just("plat"), st.sampled_from(PLATFORMS)), st.tuples(st.just("crowd"), st.sampled_from(("emerging", "active", "crowded", "saturated"))),
                 st.tuples(st.just("arch"), st.sampled_from(("talking_head", "screen_demo"))), st.tuples(st.just("mode"), st.sampled_from(("cross", "series"))),
                 st.tuples(st.just("topic"), st.sampled_from(("money", "food"))), st.tuples(st.just("days"), st.sampled_from(("3", "7", "14"))))


def sparse_page():
    """Few videos of different ages, platforms and topics, so that some choices together leave nothing."""
    videos = [vid(1, "tiktok", vertical="money", age=1.0), vid(2, "youtube", vertical="food", age=5.0), vid(3, "instagram", vertical="money", age=12.0)]
    formats = [P.film_format(f"f{i}", [v], sat=P.saturation_of(level=level), verticals=[{"key": v["vertical"], "count": 1}])
               for i, (v, level) in enumerate(zip(videos, ("active", "emerging", "crowded")))]
    styles = [P.edit_style(f"s{i}", "talking_head_selfie", [v], verticals=[v["vertical"]]) for i, v in enumerate(videos)]
    return page_of(videos, formats, styles)


@needs_node
class UI25NoDeadEnd(unittest.TestCase):
    emptied = 0

    def chosen(self, picks):
        return [click("topic", value, optional=True) if key == "topic" else click("days", value, optional=True) if key == "days" else step("choose", key=key, value=value, optional=True) for key, value in picks]

    def check(self, where, picks):
        html = sparse_page()
        before = Node.run(html, [view(where)] + self.chosen(picks) + [LOOK])[0]
        now_on = before["filters"]
        in_force = [v for _, v in now_on["radios"] if v != "all"] + [v for k, v in now_on["selects"].items() if k in ("crowd", "arch", "mode") and v != "all"] + [t for t in now_on["topics"] if t != "all"]
        if not before["empties"] or not in_force:
            return
        type(self).emptied += 1
        why = f"{where} view with {picks}"
        self.assertEqual(before["emptyResets"], 1, why + ": an empty result with a filter has one control to reset")
        after = Node.run(html, [view(where)] + self.chosen(picks) + [click("reset", sel='#results .empty [data-act="reset"]'), LOOK])[0]
        left = after["filters"]
        self.assertEqual([v for _, v in left["radios"] if v != "all"], [], why)
        self.assertEqual({k: v for k, v in left["selects"].items() if k in ("crowd", "arch", "mode") and v != "all"}, {}, why)
        self.assertEqual([t for t in left["topics"] if t != "all"], [], why)
        # The same window with no filter at all, on a page nobody touched.
        fresh = Node.run(html, [view(where)] + [click("days", d, optional=True) for d in left["days"]] + [LOOK])[0]
        self.assertEqual((after["videos"], after["cardCount"]), (fresh["videos"], fresh["cardCount"]), why + ": a filter is still in force after reset")

    @seeded(120)
    @given(st.sampled_from(("film", "edit", "videos")), st.lists(PICK, min_size=1, max_size=4))
    @example("film", [("crowd", "saturated")])
    @example("film", [("plat", "tiktok"), ("crowd", "emerging")])
    @example("videos", [("plat", "instagram"), ("topic", "food")])
    @example("edit", [("plat", "instagram"), ("topic", "food")])
    @example("videos", [("days", "3"), ("plat", "youtube")])
    def test_UI25_every_empty_result_with_a_filter_can_be_reset(self, where, picks):
        self.check(where, picks)

    def test_UI25_the_examples_really_are_empty(self):
        """A guard for the test above: these choices do leave nothing, so it is not passing on full pages."""
        html = sparse_page()
        for where, picks in (("film", [("crowd", "saturated")]), ("videos", [("days", "3"), ("plat", "youtube")])):
            snap = Node.run(html, [view(where)] + self.chosen(picks) + [LOOK])[0]
            self.assertEqual(snap["empties"], 1, f"{where} {picks}")


# ---------------------------------------------------------------------------------------------- ES6 on the page

LENGTH = r"(?:Use all \d+(?:\.\d+)? seconds\.|Cut down to about \d+ seconds(?: from your \d+(?:\.\d+)? seconds)?\.)"
CADENCE = r"Change the picture about every [\d.]+ seconds\.(?: That is about \d+ cuts?\.| At this length that is one shot\.)?"
# (typical length, seconds a shot, raw footage): around the edge r = typical + 1, a half to round, one shot, no length.
LENGTHS = ((30, 2.5, None), (30, 2.5, 12), (30, 2.5, 30), (30, 2.5, 31), (30, 2.5, 32), (30.5, 2.5, 90), (31.5, 2.5, 90), (30, 40, 90), (30, 2.5, 30.5), (30.5, 2.5, 31.5),
           (30, 2.5, 11.25), (30, 2.5, 12.345), (30, 2.5, 90.5))


def style_cards(typical, shot, raw):
    """The text of the style card after the footage tile was pressed: from a file, and with the server answering."""
    v, w = P.video("tt:a"), P.video("tt:b", age=5, author="other")
    style = P.edit_style("s", v["footage"], [v, w], typical_seconds=typical, median_shot_seconds=shot)
    answer = {"status": "ok", "footage": v["footage"], "matches": [{"fit": "exact", "style_id": "s", "proven": True, "reasons": ["2 creators"],
                                                                    "plan": E.edit_plan(style, raw), "references": [v, w]}]}
    html = P.page_html([], [], [style], [v, w])
    steps = [P.click("view", "edit")] + ([{"do": "fill", "field": "q-sec", "value": str(raw)}] if raw else []) + [P.click("footage", v["footage"]), P.look()]
    from_file = P.open_page(html, *steps, url=P.FILE_URL)[0]
    served = P.open_page(html, *steps, url=HTTP, answers={"/api/edit-match": {"status": 200, "body": answer}})[0]
    if raw and not any("/api/edit-match" in a for a in served["asked"]):
        raise AssertionError("the served page did not ask its server, so this compares nothing")
    return {"file": from_file["styles"][0]["text"], "server": served["styles"][0]["text"]}


@needs_node
class ES6OnThePage(unittest.TestCase):
    cards = {}

    def card(self, case):
        if case not in self.cards:
            self.cards[case] = style_cards(*case)
        return self.cards[case]

    def said(self, pattern, text):
        found = re.findall(pattern, text)
        self.assertEqual(len(found), 1, text)
        return found[0]

    def same_from_a_file(self, pattern, cases):
        for case in cases:
            with self.subTest(typical=case[0], shot=case[1], raw=case[2]):
                card = self.card(case)
                self.assertEqual(self.said(pattern, card["file"]), self.said(pattern, card["server"]), "file page and server differ")

    def test_ES6_a_file_names_the_same_length_as_the_server(self):
        self.same_from_a_file(LENGTH, LENGTHS)

    def test_ES6_a_file_counts_the_cuts_as_the_server_does(self):
        self.same_from_a_file(CADENCE, ((30, 2.5, None), (30, 2.5, 6), (30, 2.5, 3), (30, 40, 90), (30, 40, None)))

    def test_ES6_the_timeline_and_the_length_step_name_the_same_seconds(self):
        for case in LENGTHS:
            for how, text in self.card(case).items():
                with self.subTest(typical=case[0], shot=case[1], raw=case[2], page=how):
                    drawn = self.said(r"\b\d+ shots? (\d+(?:\.\d+)?)s\b", text)
                    step_says = re.search(r"(?:Use all|Cut down to about) (\d+(?:\.\d+)?) seconds", text)
                    self.assertIsNotNone(step_says, text)
                    self.assertEqual(drawn, step_says.group(1), "timeline seconds and length step seconds")

    def test_ES6_the_cuts_are_one_less_than_the_shots_of_the_timeline(self):
        for case in ((30, 2.5, None), (30, 2.5, 5), (30, 2.5, 6.25), (30, 2.5, 3.75), (30, 2.5, 11.25), (30, 2.5, 1.25), (30, 40, 90), (31, 4, None)):
            with self.subTest(typical=case[0], shot=case[1], raw=case[2]):
                text = self.card(case)["server"]
                shots = int(self.said(r"\b(\d+) shots? \d+(?:\.\d+)?s\b", text))
                typical, shot, raw = case
                target = raw if raw and raw <= typical + 1 else math.floor(typical + 0.5)
                self.assertEqual(shots, max(1, math.floor(target / shot + 0.5)), "shots are target / shot rounded half up")
                cuts = re.search(r"That is about (\d+) cuts?\.", text)
                if shots == 1:
                    self.assertIsNone(cuts, text)
                    self.assertIn("At this length that is one shot.", text)
                else:
                    self.assertIsNotNone(cuts, text)
                    self.assertEqual(int(cuts.group(1)), shots - 1, text)


# ---------------------------------------------------------------------------------------------- UI11

SEEN_PROBE = """<script>
(function () {
  var a = document.getElementById('hot-now'), seen = false;
  if (a) { var r = a.getBoundingClientRect(); seen = a.getClientRects().length > 0 && r.width > 0 && r.height > 0 && getComputedStyle(a).visibility !== 'hidden' && getComputedStyle(a).opacity !== '0'; }
  var pre = document.createElement('pre'); pre.id = 'probe'; pre.textContent = btoa(JSON.stringify({ link: !!a, seen: seen })); document.body.appendChild(pre);
})();
</script>"""


class UI11Seen(unittest.TestCase):
    @unittest.skipUnless(CHROME, "no Chrome, so there is no style sheet to apply")
    def test_UI11_the_hot_now_link_is_seen_only_when_the_page_exists(self):
        with tempfile.TemporaryDirectory() as td:
            for exists in (True, False):
                page = niche_page.build_niche_html([], hot_now=exists)
                path = os.path.join(td, f"p{int(exists)}.html")
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(page.replace("</body>", SEEN_PROBE + "</body>"))
                for size in ("1280,800", "500,800"):
                    with self.subTest(hot_now=exists, window=size):
                        dom = dump_dom(path, size, os.path.join(td, f"profile{int(exists)}{size[:3]}"))
                        found = re.search(r'<pre id="probe">([^<]*)</pre>', dom)
                        self.assertIsNotNone(found, "the probe did not run")
                        got = json.loads(base64.b64decode(found.group(1)))
                        self.assertEqual(got["seen"], exists, got)


# ---------------------------------------------------------------------------------------------- UI22, a click right after typing


def typed(field, value):
    return step("type", field=field, value=value)


def tap(act, iid=None, **kw):
    return step("tap", act=act, **kw) if iid is None else step("tap", act=act, id=str(iid), **kw)


@needs_node
class UI22ClickAfterTypingFromAFile(unittest.TestCase):
    def test_UI22_the_press_counts_and_the_typed_value_stays(self):
        html = sparse_page()
        for field, value, shown in (("q-sec", "20", "q-sec"), ("q-about", "me talking", "q-about")):
            for before in ([], [click("footage", "talking_head_selfie")]):
                for act, iid in (("footage", "screen_demo"), ("topic", "food")):
                    with self.subTest(field=field, tile_first=bool(before), press=act):
                        pressed, after = Node.run(html, [view("edit"), *before, typed(field, value), tap(act, iid), wait(500), LOOK], url=P.FILE_URL)
                        self.assertTrue(pressed["clicked"], "the control was replaced under the finger")
                        self.assertEqual(after["pressed"] if act == "footage" else after["filters"]["topics"], [iid])
                        self.assertEqual(after["ask"][shown], value)


class UI22ClickAfterTyping(Served):
    def press(self, field, value, control, before="talking_head_selfie"):
        out = self.run_page([click("footage", before), wait(500), LOOK, typed(field, value), control, wait(500), LOOK])
        return out

    def test_UI22_a_footage_tile_or_topic_pressed_right_after_typing_counts(self):
        for field, value in (("q-sec", "20"), ("q-about", "something nice")):
            topics = self.run_page([LOOK])[0]["topics"]
            other = [t for t in topics if t != "all"]
            controls = [("footage", "screen_demo")] + ([("topic", other[0])] if other else [])
            for act, iid in controls:
                with self.subTest(field=field, press=act):
                    _, pressed, after = self.press(field, value, tap(act, iid))
                    self.assertTrue(pressed["clicked"], "the control was replaced under the finger")
                    self.assertEqual(after["pressed"] if act == "footage" else after["filters"]["topics"], [iid])
                    self.assertEqual(after["ask"][field], value)

    def test_UI22_a_control_in_the_results_pressed_right_after_typing_is_not_lost(self):
        """New seconds bring a new answer from the server while the finger is still down."""
        with self.subTest(press="copy"):
            _, pressed, after = self.press("q-sec", "8", tap("copy", sel='#results [data-act="copy"]'))
            self.assertTrue(pressed["clicked"], "the copy control was replaced under the finger")
            self.assertEqual(len(after["clips"]), 1)
            self.assertEqual(after["ask"]["q-sec"], "8")
            self.assertTrue(any("8" in a for a in after["asked"] if "edit-match" in a), "the new seconds were never asked: nothing could have replaced the control")
        with self.subTest(press="cover"):
            _, pressed, after = self.press("q-sec", "8", tap("video", sel='#results [data-act="video"]'))
            self.assertTrue(pressed["clicked"], "the cover was replaced under the finger")
            self.assertTrue(after["drawer"]["open"])


# ---------------------------------------------------------------------------------------------- UI24, focus and the browser's Back

OPEN_FORMAT = step("click", act="format", sel='#results [data-act="format"]')
BROWSER_BACK = step("browserBack")
ON_PAGE_CLOSE = {"button": click("close", sel='#drawer [data-act="close"]'), "backdrop": step("close", how="backdrop"), "escape": step("close", how="escape")}


def deeper_video(n):
    return step("click", act="video", sel='#drawer [data-act="video"]', nth=n)


@needs_node
class UI24BrowserBackAndFocus(unittest.TestCase):
    def test_UI24_after_going_back_the_control_that_opened_the_panel_has_the_focus(self):
        _, html = busy_page()
        ways = {"Escape": step("close", how="escape"), "Back on the page": click("back", sel='#drawer [data-act="back"]'), "Back of the browser": BROWSER_BACK}
        for n in (0, 3):
            for how, back in ways.items():
                with self.subTest(video=n, how=how):
                    first, deep, after = Node.run(html, [OPEN_FORMAT, LOOK, deeper_video(n), LOOK, back, wait(700), LOOK])
                    self.assertNotEqual(deep["drawer"]["text"], first["drawer"]["text"], "no second panel was opened")
                    self.assertEqual(after["drawer"]["text"], first["drawer"]["text"])
                    focus = after["focus"] or {}
                    self.assertEqual((focus.get("act"), focus.get("id"), focus.get("drawer")), ("video", first["drawer"]["videos"][n], True),
                                     "the focus is not on the control in the panel that opened the later panel")

    def test_UI24_the_browser_back_closes_one_panel_and_stays_on_the_page(self):
        _, html = busy_page()
        start, opened, after = Node.run(html, [LOOK, OPEN_FORMAT, LOOK, BROWSER_BACK, LOOK])
        self.assertFalse(start["drawer"]["open"])
        self.assertTrue(opened["drawer"]["open"])
        self.assertFalse(after["left"], "Back left the page while a panel was open")
        self.assertFalse(after["drawer"]["open"])
        self.assertEqual((after["focus"]["act"], after["focus"]["id"], after["focus"]["drawer"]), ("format", "fa", False))

    def test_UI24_the_browser_back_takes_two_panels_one_at_a_time(self):
        _, html = busy_page()
        first, deep, one, two = Node.run(html, [OPEN_FORMAT, LOOK, deeper_video(1), LOOK, BROWSER_BACK, LOOK, BROWSER_BACK, LOOK])
        self.assertNotEqual(deep["drawer"]["text"], first["drawer"]["text"])
        self.assertEqual((one["drawer"]["open"], one["drawer"]["text"], one["left"]), (True, first["drawer"]["text"], False))
        self.assertEqual((two["drawer"]["open"], two["left"]), (False, False))

    @seeded(30)
    @given(st.lists(st.tuples(st.sampled_from(("button", "backdrop", "escape", "browser")), st.booleans()), min_size=1, max_size=5))
    @example([("button", False)])
    @example([("button", True), ("browser", True), ("backdrop", False)])
    def test_UI24_after_panels_closed_in_any_way_back_still_closes_the_next_one(self, rounds):
        """Each round opens a panel (two when told) and closes it on the page or with the browser's Back."""
        _, html = busy_page()
        steps = []
        for how, two in rounds:
            steps += [OPEN_FORMAT] + ([deeper_video(0)] if two else [])
            if how == "browser":
                steps += [BROWSER_BACK] * (2 if two else 1)
            elif how == "escape":
                steps += [ON_PAGE_CLOSE["escape"], wait(100)] * (2 if two else 1)
            else:
                steps += [ON_PAGE_CLOSE[how]]
            steps += [wait(700), LOOK]
        steps += [OPEN_FORMAT, LOOK, BROWSER_BACK, LOOK]
        *closed, opened, after = Node.run(html, steps)
        for snap in closed:
            self.assertEqual((snap["drawer"]["open"], snap["left"]), (False, False), rounds)
        self.assertTrue(opened["drawer"]["open"])
        self.assertEqual((after["drawer"]["open"], after["left"]), (False, False), rounds)

    def test_UI24_the_browser_back_does_not_bring_back_a_closed_panel(self):
        _, html = busy_page()
        for how, close_it in ON_PAGE_CLOSE.items():
            for two in (False, True):
                if how == "escape" and two:
                    continue  # one Escape shows the earlier panel, which is not closing
                with self.subTest(how=how, panels=1 + two):
                    closed, after = Node.run(html, [OPEN_FORMAT] + ([deeper_video(0)] if two else []) + [close_it, wait(700), LOOK, BROWSER_BACK, LOOK])
                    self.assertFalse(closed["drawer"]["open"])
                    self.assertFalse(after["drawer"]["open"], "a panel that was closed on the page came back")


    def test_UI24_after_a_close_one_back_does_what_it_does_when_no_panel_was_opened(self):
        _, html = busy_page()
        # A second panel is opened from the panel of a format; the panel of a clip leads to no other.
        starts = {"the first view": ([], OPEN_FORMAT, (False, True)), "the Edit Style view": ([view("edit")], step("click", act="video", sel='#results [data-act="video"]'), (False,))}

        def done(snap):
            # A page that was left has nothing more to show.
            return (True,) if snap["left"] else (False, snap["drawer"]["open"], snap["results"])

        for where, (before, opening, depths) in starts.items():
            plain = Node.run(html, [*before, BROWSER_BACK, LOOK])[0]
            for how, close_it in ON_PAGE_CLOSE.items():
                for two in depths:
                    for times in (1, 3):
                        with self.subTest(start=where, how=how, panels=1 + two, times=times):
                            # One Escape for each panel: the first one of two only shows the earlier panel.
                            closing = [close_it, wait(100)] * (2 if two and how == "escape" else 1)
                            one_round = [opening, *([deeper_video(0)] if two else []), LOOK, *closing, wait(700), LOOK]
                            *looks, after = Node.run(html, [*before, *one_round * times, BROWSER_BACK, LOOK])
                            self.assertEqual([s["drawer"]["open"] for s in looks], [True, False] * times, "the panel did not open and close")
                            self.assertEqual(done(after), done(plain), "one press of Back after the close does something else than with no panel")


# ---------------------------------------------------------------------------------------------- UI25, what stays at reset

OWN = {"tile": [], "words": [typed("q-about", "me talking")], "seconds": [step("fill", field="q-sec", value="20")], "speech": [step("fill", field="q-talk", value="1")]}
ASKED = {"words": ("q-about", "me talking"), "seconds": ("q-sec", "20"), "speech": ("q-talk", "1")}
# Each leaves no talking head edit on sparse_page().
EMPTYING = {
    "topic and platform": [click("topic", "money"), step("choose", key="plat", value="youtube")],
    "topic and days": [click("topic", "food"), click("days", "3")],
}
RESET = click("reset", sel='#results .empty [data-act="reset"]')


@needs_node
class UI25ResetKeepsWhatThePersonSaid(unittest.TestCase):
    def rest(self, snap):
        self.assertEqual(snap["filters"], {"radios": [["plat", "all"]], "selects": {}, "topics": ["all"], "days": ["14"]})

    def one_reset(self, snap):
        self.assertEqual((snap["empties"], snap["emptyResets"], snap["resets"]), (1, 1, 1), "an empty page has exactly one reset control")

    def run_file(self, steps):
        return Node.run(sparse_page(), [view("edit"), *steps], url=P.FILE_URL)

    def said(self, names, tile):
        """What the person says about the footage; the tile pressed last takes the fields in."""
        steps = []
        for name in names:
            steps += OWN[name]
        return steps + [click("footage", tile)]

    def test_UI25_with_a_filter_in_force_the_footage_stays(self):
        for names in ((), ("words",), ("seconds",), ("speech",), ("words", "seconds", "speech")):
            for how, filters in EMPTYING.items():
                with self.subTest(said=names, filters=how):
                    before, after = self.run_file([*self.said(names, "talking_head_selfie"), *filters, LOOK, RESET, wait(300), LOOK])
                    self.one_reset(before)
                    self.rest(after)
                    self.assertEqual(after["pressed"], ["talking_head_selfie"], "the footage tile was cleared")
                    for name in names:
                        field, value = ASKED[name]
                        self.assertEqual(after["ask"][field], value, name + " was cleared")
                    self.assertEqual(after["empties"], 0)

    def test_UI25_when_only_the_footage_is_in_force_it_is_cleared(self):
        for names in ((), ("words",), ("seconds",), ("speech",), ("words", "seconds", "speech")):
            with self.subTest(said=names):
                before, after = self.run_file([*self.said(names, "screen_demo"), LOOK, RESET, wait(300), LOOK])
                self.one_reset(before)
                self.assertEqual(after["pressed"], [])
                self.assertEqual(after["ask"], {"q-about": "", "q-sec": "", "q-talk": ""})
                self.rest(after)
                self.assertEqual((after["empties"], len(after["styles"])), (0, 3))

    def test_UI25_a_second_reset_clears_the_footage_that_is_still_empty(self):
        steps = [*self.said(("words", "seconds"), "screen_demo"), step("choose", key="plat", value="instagram"), LOOK, RESET, wait(300), LOOK, RESET, wait(300), LOOK]
        before, first, second = self.run_file(steps)
        self.one_reset(before)
        self.rest(first)
        self.assertEqual((first["pressed"], first["ask"]["q-about"], first["ask"]["q-sec"]), (["screen_demo"], "me talking", "20"))
        self.one_reset(first)
        self.assertEqual((second["pressed"], second["ask"]["q-about"], second["ask"]["q-sec"]), ([], "", ""))
        self.assertEqual((second["empties"], len(second["styles"])), (0, 3))


class UI25ResetAsksAgain(Served):
    @classmethod
    def store_more(cls, db):
        # Instagram has only screen recordings, so "talking head on Instagram" is an empty result.
        for i in range(4):
            P.store_video(db, f"ig:{i}", f"other{i}", 1.0 + i, 90_000, "3 mistakes killing your savings", now=cls.now,
                          visual="screen recording or app demo", captions="headline_only", platform="instagram")

    def test_UI25_a_reset_that_changes_the_period_asks_for_the_edits_again(self):
        ways = {"tile": [click("footage", "talking_head_selfie")],
                "words and seconds": [step("fill", field="q-sec", value="20"), *self.say("me talking to camera")]}
        reset = click("reset", sel='#results .empty [data-act="reset"]')
        for how, said in ways.items():
            with self.subTest(said=how):
                rest, short, empty, after = self.run_page([*said, wait(500), LOOK, click("days", "3"), wait(500), LOOK,
                                                           step("choose", key="plat", value="instagram"), wait(500), LOOK, reset, wait(800), LOOK])
                self.assertNotEqual(short["styleVideos"], rest["styleVideos"], "the two periods give the same answer, so nothing can be seen")
                self.assertEqual((empty["empties"], empty["emptyResets"]), (1, 1), empty["results"])
                new = after["asked"][len(empty["asked"]):]
                self.assertTrue(new, "the edits were not asked for again")
                path, _, query = new[-1].partition("?")
                got = urllib.parse.parse_qs(query)
                before = urllib.parse.parse_qs(rest["asked"][-1].partition("?")[2])
                self.assertEqual(path, "/api/edit-match")
                self.assertEqual(got, before, "not the question for the kept footage with the period at rest")
                self.assertEqual(got["days"], ["14"])
                self.assertEqual(after["filters"]["days"], ["14"])
                self.assertEqual((after["styles"], after["styleVideos"]), (rest["styles"], rest["styleVideos"]), "the page does not show the new answer")


# ---------------------------------------------------------------------------------------------- "See this edit" and the numbers note


def one_style(platforms, ages=None, **kw):
    ages = ages or [1.0 + 3 * i for i in range(len(platforms))]
    videos = [vid(i, p, age=a) for i, (p, a) in enumerate(zip(platforms, ages))]
    return videos, page_of(videos, None, [P.edit_style("big", "talking_head_selfie", videos, **kw)])


@needs_node
class SeeThisEdit(unittest.TestCase):
    def test_UI27_see_this_edit_marks_the_card_of_the_videos_style(self):
        videos = [vid(i, "tiktok", age=1.0 + i) for i in range(6)]
        html = page_of(videos, None, [P.edit_style(sid, "talking_head_selfie", own) for sid, own in (("one", videos[:3]), ("two", videos[3:]))])
        plain = Node.run(html, [view("edit"), LOOK])[0]["styleMarks"]
        self.assertEqual(plain["one"], plain["two"], "a card is marked before anything was chosen")
        for sid, other, video in (("one", "two", videos[1]), ("two", "one", videos[5])):
            with self.subTest(style=sid):
                snap = Node.run(html, [view("videos"), step("click", act="video", sel='#results [data-act="video"]', id=video["id"]),
                                       click("go-style", sel='#drawer [data-act="go-style"]'), wait(300), LOOK])[0]
                self.assertNotEqual(snap["styleMarks"][sid], plain[sid], "the card of this video is not marked")
                self.assertEqual(snap["styleMarks"][other], plain[other], "another card is marked")
                self.assertEqual(snap["styleVideos"][sid][0], video["id"])

    def test_UI27_the_marked_card_shows_that_very_video_first(self):
        videos, html = one_style(["youtube", "instagram", "tiktok", "tiktok", "tiktok", "youtube"], ages=[1, 3, 5, 7, 9, 11])
        earlier = {"nothing": [], "another tile": [view("edit"), click("footage", "screen_demo")], "a platform": [view("edit"), step("choose", key="plat", value="tiktok")]}
        for how, before in earlier.items():
            for k, video in enumerate(videos):
                if how == "a platform" and video["platform"] != "tiktok":
                    continue
                with self.subTest(earlier=how, video=k):
                    snap = Node.run(html, [*before, view("videos"), step("click", act="video", sel='#results [data-act="video"]', id=video["id"]),
                                           click("go-style", sel='#drawer [data-act="go-style"]'), wait(700), LOOK])[0]
                    self.assertFalse(snap["drawer"]["open"])
                    self.assertEqual(snap["scrolled"], "big", "the page did not go to the card of this edit")
                    self.assertEqual(snap["styleVideos"]["big"][0], video["id"])


@needs_node
class NumbersAreForAllClips(unittest.TestCase):
    NOTE = r"Numbers are for all (\d+) clips"

    def note(self, html, filters):
        snap = Node.run(html, [view("edit"), *filters, LOOK], url=P.FILE_URL)[0]
        self.assertEqual(len(snap["styles"]), 1, snap["results"])
        return re.findall(self.NOTE, snap["styles"][0]["text"])

    @seeded(40)
    @given(st.lists(st.sampled_from(PLATFORMS), min_size=1, max_size=7), st.data())
    @example(["tiktok"] * 5, None)
    @example(["tiktok", "youtube"], None)
    def test_UI28_the_card_says_so_only_when_the_platform_hides_some_clips(self, platforms, data):
        chosen = "tiktok" if data is None else data.draw(st.sampled_from(sorted(set(platforms))))
        _, html = one_style(platforms, ages=[1.0 + i for i in range(len(platforms))])
        self.assertEqual(self.note(html, []), [], "no filter is in force")
        hidden = any(p != chosen for p in platforms)
        self.assertEqual(self.note(html, [step("choose", key="plat", value=chosen, optional=True)]), [str(len(platforms))] if hidden else [], f"{platforms} with {chosen}")

    @seeded(40)
    @given(st.lists(st.sampled_from(("money", "food")), min_size=1, max_size=7), st.data())
    @example(["food", "money", "money", "money", "money"], None)
    @example(["money"] * 5, None)
    def test_UI28_the_card_says_so_only_when_the_topic_hides_some_clips(self, topics, data):
        chosen = topics[0] if data is None else data.draw(st.sampled_from(sorted(set(topics))))
        videos = [vid(i, "tiktok", vertical=t, age=1.0 + i) for i, t in enumerate(topics)]
        html = page_of(videos, None, [P.edit_style("big", "talking_head_selfie", videos, verticals=sorted(set(topics)))])
        self.assertEqual(self.note(html, []), [], "no filter is in force")
        hidden = any(t != chosen for t in topics)
        self.assertEqual(self.note(html, [click("topic", chosen, optional=True)]), [str(len(topics))] if hidden else [], f"{topics} with {chosen}")

    def test_UI28_N_counts_only_the_clips_inside_the_window(self):
        _, html = one_style(["tiktok", "tiktok", "tiktok", "youtube", "youtube"], ages=[1, 2, 20, 2.5, 30])
        self.assertEqual(self.note(html, []), [], "clips outside the window are not hidden by a filter")
        self.assertEqual(self.note(html, [step("choose", key="plat", value="tiktok")]), ["3"])


if __name__ == "__main__":
    unittest.main()
