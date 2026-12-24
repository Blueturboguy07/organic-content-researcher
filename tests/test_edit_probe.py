"""Which link a clip is downloaded from, and what yt-dlp is told about its length. No network: the download is replaced."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import os
import socket
import subprocess
import sys
import unittest
from collections import Counter
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

try:
    import yt_dlp  # noqa: E402
except ModuleNotFoundError:  # optional: only the tests that read a command line with it need it
    yt_dlp = None
from hypothesis import example, given, settings, strategies as st  # noqa: E402
from researcher import edit_probe  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=300)
POST = "https://www.instagram.com/reel/Abc/"
FILE = "https://cdn.example/abc.mp4?sig=1"
SIGNALS = {"duration_seconds": 12.0, "cut_count": 3}
MISSING = object()

LINKS = st.sampled_from([MISSING, None, "", FILE, "https://", "http://cdn.example/a.mp4", " " + FILE, "//cdn.example/a.mp4", "abc.mp4",
                         "see " + FILE, 5, True, 1.5, [FILE], {"url": FILE}, FILE.encode()])
EXTRAS = st.one_of(st.builds(lambda v: {"thumb": "https://cdn.example/t.jpg", **({} if v is MISSING else {"video_url": v})}, LINKS),
                   st.sampled_from([MISSING, None, [], [FILE], ["video_url"], 7, 0, True, FILE, "video_url", {}]))


class ClipUrl(unittest.TestCase):
    @PURE
    @given(platform=st.sampled_from(["instagram", "instagram", "tiktok", "youtube", "", None, MISSING]),
           url=st.sampled_from([POST, "https://www.tiktok.com/@a/video/1", "", None, MISSING]), extra=EXTRAS)
    @example(platform="instagram", url=POST, extra={"video_url": FILE})
    @example(platform="instagram", url=MISSING, extra={"video_url": FILE})
    @example(platform="tiktok", url=POST, extra={"video_url": FILE})
    @example(platform="tiktok", url=MISSING, extra={"video_url": FILE})
    def test_clip_url(self, platform, url, extra):
        item = {k: v for k, v in (("id", "x"), ("platform", platform), ("url", url), ("extra", extra)) if v is not MISSING}
        want = url if isinstance(url, str) else ""
        if platform == "instagram" and isinstance(extra, dict):
            link = extra.get("video_url")
            if isinstance(link, str) and link[:8] == "https://":
                want = link
        self.assertEqual(edit_probe.clip_url(item), want)

    def test_measure_many_downloads_that_link(self):
        targets = [
            {"id": "ig:file", "platform": "instagram", "url": POST, "extra": {"video_url": FILE}},
            {"id": "ig:post", "platform": "instagram", "url": POST + "2", "extra": {"video_url": "http://cdn.example/old.mp4"}},
            {"id": "tt:1", "platform": "tiktok", "url": "https://www.tiktok.com/@a/video/1", "extra": {"video_url": FILE + "&tt"}},
            {"id": "yt:1", "platform": "youtube", "url": "https://www.youtube.com/shorts/1"},
            {"id": "ig:gone", "platform": "instagram", "url": POST + "3", "extra": {"video_url": FILE + "&gone"}},
        ]
        asked = []

        def measure(url, *args, **kwargs):
            asked.append(url)
            if url.endswith("gone"):
                raise RuntimeError("the link is too old")
            return dict(SIGNALS, title=url)

        with mock.patch.object(edit_probe, "measure_url", side_effect=measure):
            signals, failures = edit_probe.measure_many(targets)
        links = {"ig:file": FILE, "ig:post": POST + "2", "tt:1": "https://www.tiktok.com/@a/video/1", "yt:1": "https://www.youtube.com/shorts/1"}
        self.assertEqual(sorted(asked), sorted([*links.values(), FILE + "&gone"]))
        self.assertEqual(signals, {k: dict(SIGNALS, title=v) for k, v in links.items()})
        self.assertEqual(len(failures), 1)
        self.assertIn("ig:gone", failures[0])


NOW = 1797940800
DAY = 86400
PLATFORMS = ("instagram", "tiktok", "youtube")


def hit(iid, platform, author, views, age=2.0, measured=False):
    return {"id": iid, "platform": platform, "url": f"https://www.{platform}.com/v/{iid}", "author": author, "title": "My week",
            "text": "", "visual": "talking head", "views": views, "author_followers": 8_000, "duration": 30.0, "extra": {},
            "published_at": None if age is None else NOW - round(age * DAY), "numbers": {"views": views},
            "desc": {"visual": "talking head", "is_original_creator": True, "_frames": 6},
            "edit_signals": dict(SIGNALS) if measured else None}


def due(items, platform, days, floor, limit):
    """"The recent hits without a measurement, most views first, at most 2 for each creator. `platform`: only this one." """
    out, taken = [], {}
    for it in sorted(items, key=lambda x: -(x["views"] or 0)):
        recent = it["published_at"] is not None and NOW - it["published_at"] <= days * DAY
        if it["edit_signals"] is None and recent and (it["views"] or 0) >= floor and platform in (None, it["platform"]):
            who = it["platform"], it["author"]
            if taken.get(who, 0) < 2:
                taken[who] = taken.get(who, 0) + 1
                out.append(it["id"])
    return out[:limit]


@st.composite
def mixed(draw):
    rows = draw(st.lists(st.tuples(st.sampled_from(PLATFORMS), st.sampled_from(("ana", "ben", "cy")),
                                   st.one_of(st.integers(50, 5_000), st.sampled_from((49, 50, None))),
                                   st.sampled_from((0, 1, 2, 7, 13.9, 14, 14.1, 20, 30, None)),
                                   st.sampled_from((False, False, False, True))),
                         max_size=30, unique_by=lambda r: r[2] if r[2] and r[2] > 50 else object()))
    # the same handle on two platforms can be two people; the text of pick does not say, so each platform has its own
    return [hit(f"c{i}", p, f"{p}-{who}", None if v is None else v * 1000, age, seen) for i, (p, who, v, age, seen) in enumerate(rows)]


class Pick(unittest.TestCase):
    def test_pick_one_platform_or_every_platform(self):
        met = Counter()

        @settings(derandomize=True, deadline=None, max_examples=200)
        @given(items=mixed(), days=st.sampled_from((3, 14, 21)), limit=st.integers(1, 8))
        def check(items, days, limit):
            for platform in (None, *PLATFORMS):
                got = [x["id"] for x in edit_probe.pick(items, NOW, max_age_days=days, min_views=50_000, limit=limit, platform=platform)]
                self.assertEqual(got, due(items, platform, days, 50_000, limit), (platform, days, limit))
                everywhere = due(items, None, days, 50_000, limit)
                by_id = {it["id"]: it for it in items}
                met["limit counts the asked platform only"] += bool(platform) and got != [
                    i for i in everywhere if by_id[i]["platform"] == platform]
                met["limit reached"] += len(got) == limit
                met["a third of one creator"] += len(due(items, platform, days, 50_000, 99)) < sum(
                    due([it], platform, days, 50_000, 1) != [] for it in items)

        check()
        for name in ("limit counts the asked platform only", "limit reached", "a third of one creator"):
            self.assertGreater(met[name], 0, f"{name} never happened: {met}")

    def test_pick_a_mixed_list_for_each_platform(self):
        items = [hit("t1", "tiktok", "tt-a", 900_000), hit("t2", "tiktok", "tt-b", 800_000), hit("t3", "tiktok", "tt-c", 700_000),
                 hit("i1", "instagram", "ig-a", 300_000), hit("i2", "instagram", "ig-a", 200_000), hit("i3", "instagram", "ig-a", 100_000),
                 hit("i4", "instagram", "ig-b", 60_000), hit("i5", "instagram", "ig-c", 500_000, measured=True),
                 hit("i6", "instagram", "ig-d", 500_000, age=20), hit("y1", "youtube", "yt-a", 50_000)]
        for platform, limit, want in (("instagram", 3, ["i1", "i2", "i4"]), ("tiktok", 2, ["t1", "t2"]), ("youtube", 3, ["y1"]),
                                      (None, 5, ["t1", "t2", "t3", "i1", "i2"]), (None, 60, ["t1", "t2", "t3", "i1", "i2", "i4", "y1"])):
            got = edit_probe.pick(items, NOW, limit=limit, platform=platform)
            self.assertEqual([x["id"] for x in got], want, platform)


@unittest.skipIf(yt_dlp is None, "the optional package yt-dlp is not installed")
class LengthFilter(unittest.TestCase):
    def download(self, url, info):
        """measure_url against a downloader that reads its command line with yt-dlp's own parser and obeys the length
        filter. Returns (signals or error, the file that was measured)."""
        measured = []

        def run(cmd, **kwargs):
            opts = yt_dlp.parse_options(list(cmd)[1:])
            self.assertEqual(opts.urls, [url])
            refuse = opts.ydl_opts.get("match_filter")
            if refuse is None or refuse({"id": "abc", "title": "abc", **info}) is None:
                path = opts.ydl_opts["outtmpl"]["default"] % {"id": "abc", "title": "abc", "ext": "mp4"}
                with open(path, "wb") as f:
                    f.write(b"clip")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def measure(path):
            self.assertTrue(os.path.isfile(path))
            measured.append(path)
            return dict(SIGNALS)

        with mock.patch.object(socket.socket, "connect", side_effect=AssertionError("no network in tests")), \
                mock.patch("subprocess.run", side_effect=run), mock.patch.object(edit_probe, "measure_file", side_effect=measure):
            try:
                return edit_probe.measure_url(url), measured
            except RuntimeError as ex:
                return ex, measured

    def test_unknown_length_passes_and_a_longer_known_one_does_not(self):
        top = edit_probe.MAX_CLIP_SECONDS
        for name, info, ok in (("unknown", {}, True), ("none", {"duration": None}, True), ("short", {"duration": 12}, True),
                               ("limit", {"duration": top}, True), ("over", {"duration": top + 1}, False),
                               ("an hour", {"duration": 3600}, False)):
            with self.subTest(name):
                got, measured = self.download(FILE, info)
                if ok:
                    self.assertEqual({k: got[k] for k in SIGNALS}, SIGNALS)
                    self.assertEqual(len(measured), 1)
                    self.assertFalse(os.path.exists(measured[0]), "the clip is deleted after it was measured")
                else:
                    self.assertIsInstance(got, RuntimeError)
                    self.assertEqual(measured, [])


if __name__ == "__main__":
    unittest.main()
