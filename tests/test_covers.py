"""UI26, covers at hand: written from the rule in docs/INVARIANTS.md and the public names only.

    After thumbs.cache(videos, out), every video whose cover could be read (status 200, an image, at most 3,000,000
    bytes) has thumbnail_url = "thumbs/<name>.jpg" and that file exists in out. Any other video has
    thumbnail_url = None, except a YouTube one, which keeps its address. One id is read at most once, and not at all
    when its file exists; when an id comes with several addresses, the first is read. With ffmpeg at hand, the copy of
    a wide YouTube cover keeps only the middle, 3 wide to 4 high, and any other cover keeps its shape. An image is a
    JPEG, PNG, GIF or WEBP. The result is the number of different ids with a local file.

thumbs.http is replaced by a local fake, and any real connection is refused.
"""

from __future__ import annotations

import tests._safe_env  # noqa: F401

import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from hypothesis import HealthCheck, example, given, settings, strategies as st

from researcher import thumbs
from tests import _page as P

LIMIT = 3_000_000
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 "
GIF = (b"GIF87a\x01\x00\x01\x00\x80\x00\x00", b"GIF89a\x01\x00\x01\x00\x80\x00\x00")
NOT_IMAGES = {
    "a WAV sound": b"RIFF\x24\x00\x00\x00WAVEfmt ",
    "an AVI film": b"RIFF\x24\x00\x00\x00AVI LIST",
    "an animated cursor": b"RIFF\x24\x00\x00\x00ACONanih",
    "a BMP": b"BM\x46\x00\x00\x00\x00\x00\x00\x00\x36\x00\x00\x00",
    "an SVG": b'<svg xmlns="http://www.w3.org/2000/svg"/>',
}


def sized(head, n, mark):
    body = head + mark.encode() + b"\x00"
    return body + b"\x00" * (n - len(body))


# What the far end can answer: (status, the bytes for one video, can the cover be read)
ANSWERS = {
    "jpeg": (200, lambda m: JPEG + m.encode(), True),
    "png": (200, lambda m: PNG + m.encode(), True),
    "webp": (200, lambda m: WEBP + m.encode(), True),
    "just_fits": (200, lambda m: sized(JPEG, LIMIT, m), True),
    "one_too_big": (200, lambda m: sized(JPEG, LIMIT + 1, m), False),
    "not_found": (404, lambda m: JPEG + m.encode(), False),
    "server_error": (500, lambda m: JPEG + m.encode(), False),
    "forbidden": (403, lambda m: b"denied", False),
    "moved": (301, lambda m: b"", False),
    "no_answer": (0, lambda m: b"", False),
    "a_web_page": (200, lambda m: b"<!DOCTYPE html><html><body>Please log in</body></html>", False),
    "some_json": (200, lambda m: b'{"error":"expired"}', False),
    "empty": (200, lambda m: b"", False),
    "no_address": (None, None, False),
}
QUICK = [k for k in ANSWERS if k not in ("just_fits", "one_too_big")]
PLATFORMS = ("youtube", "instagram", "tiktok")

# Ids that a careless file name would mix up: case, punctuation, path signs.
ODD = ("Ab_-0000001", "aB_-0000001", "ab-_0000001", "a.b", "a_b", "a-b", "a:b", "a/b", "../../up", "x" * 60 + "1", "x" * 60 + "2")


def address(platform, n, name):
    if platform == "youtube":
        return f"https://i.ytimg.com/vi/{name}/hqdefault.jpg"
    return f"https://cdn.example.invalid/{platform}/{n}.jpg?sig=a%2Fb&x={n}"


def make(specs):
    """specs: [(platform, answer)]. Returns (videos, facts by id)."""
    videos, facts = [], {}
    for n, (platform, answer, *odd) in enumerate(specs):
        raw = odd[0] if odd else f"v{n:04d}clip"
        iid = {"youtube": "yt:", "instagram": "ig:", "tiktok": "tt:"}[platform] + raw
        url = None if answer == "no_address" else address(platform, n, raw)
        status, body, readable = ANSWERS[answer]
        facts[iid] = {"platform": platform, "url": url, "raw": raw, "answer": answer, "status": status, "body": body(f"#{n}#") if body else None, "ok": readable}
        videos.append(P.video(iid, platform=platform, thumbnail_url=url))
    return videos, facts


class Net:
    """The far end. It knows each address it was given, and a YouTube video under any of its picture addresses."""

    def __init__(self, facts):
        self.facts, self.reads, self.strange, self._lock = facts, [], [], threading.Lock()

    def __call__(self, url, *args, **kwargs):
        owner = next((i for i, f in self.facts.items() if f["url"] == url), None)
        if owner is None:
            owner = next((i for i, f in self.facts.items() if f["platform"] == "youtube" and re.search(r"/vi(?:_webp)?/" + re.escape(f["raw"]) + "/", url)), None)
        with self._lock:
            if owner is None:
                self.strange.append(url)
                return 404, b""
            self.reads.append(owner)
        return self.facts[owner]["status"], self.facts[owner]["body"]


def refuse(*args, **kwargs):
    raise AssertionError("a real network connection was tried")


class Covers(unittest.TestCase):
    def setUp(self):
        for name in ("connect", "connect_ex"):
            patch = mock.patch.object(socket.socket, name, refuse)
            patch.start()
            self.addCleanup(patch.stop)

    def cache(self, videos, out, net):
        with mock.patch.object(thumbs, "http", net):
            return thumbs.cache(videos, out)

    def check(self, videos, facts, out, result):
        files = {}
        for v in videos:
            f, got = facts[v["id"]], v["thumbnail_url"]
            why = f"{v['id']} ({f['answer']})"
            if f["ok"]:
                self.assertRegex(str(got), r"\Athumbs/[^/\\]+\.jpg\Z", why)
                path = os.path.join(out, got)
                self.assertTrue(os.path.isfile(path), f"{why}: {got} is not in the folder")
                with open(path, "rb") as fh:
                    held = fh.read()
                self.assertTrue(held == f["body"], f"{why}: {got} holds another picture: it starts {held[:60]!r}, the cover starts {f['body'][:60]!r}")
                files[v["id"]] = got
            elif f["platform"] == "youtube":
                self.assertEqual(got, f["url"], why + ": a YouTube video keeps its address")
            else:
                self.assertIsNone(got, why)
        self.assertEqual(result, len(files), "the result is the number of different ids with a local file")
        return files


class UI26CoversAtHand(Covers):
    @settings(max_examples=120, derandomize=True, deadline=None, database=None, suppress_health_check=list(HealthCheck))
    @given(st.lists(st.tuples(st.sampled_from(PLATFORMS), st.sampled_from(QUICK)), min_size=0, max_size=8), st.lists(st.integers(0, 100), max_size=5))
    @example([], [])
    @example([("youtube", "not_found"), ("instagram", "not_found"), ("tiktok", "no_address")], [0, 0, 1])
    @example([("instagram", "jpeg"), ("youtube", "png")], [0, 1, 0])
    def test_UI26_each_video_has_its_own_local_cover_or_none(self, specs, again):
        videos, facts = make(specs)
        # The same video can be in a list more than once, each time as its own record.
        videos += [dict(videos[i % len(specs)]) for i in again if specs]
        net = Net(facts)
        with tempfile.TemporaryDirectory() as out:
            result = self.cache(videos, out, net)
            self.check(videos, facts, out, result)
            self.assertEqual(net.strange, [], "an address that no video has was read")
            self.assertEqual(sorted(net.reads), sorted(set(net.reads)), "one id was read more than once")
            self.assertLessEqual({i for i, f in facts.items() if f["ok"]}, set(net.reads))

    @settings(max_examples=60, derandomize=True, deadline=None, database=None, suppress_health_check=list(HealthCheck))
    @given(st.lists(st.tuples(st.sampled_from(PLATFORMS), st.sampled_from(QUICK)), min_size=1, max_size=7), st.lists(st.tuples(st.sampled_from(PLATFORMS), st.sampled_from(QUICK)), max_size=4))
    def test_UI26_a_cover_that_is_on_disk_is_not_read_again(self, first, more):
        videos, facts = make(first + more)
        old = [dict(v) for v in videos[: len(first)]]
        with tempfile.TemporaryDirectory() as out:
            self.cache(old, out, Net(facts))
            # The next day: the same videos as fresh records, and some new ones.
            net = Net(facts)
            result = self.cache(videos, out, net)
            self.check(videos, facts, out, result)
            have = {v["id"] for v in videos[: len(first)] if facts[v["id"]]["ok"]}
            self.assertEqual(set(net.reads) & have, set(), "a video whose file exists was read again")

    def test_UI26_the_file_is_used_even_when_the_far_end_is_gone(self):
        videos, facts = make([(p, "jpeg") for p in PLATFORMS])
        fresh = [dict(v) for v in videos]
        with tempfile.TemporaryDirectory() as out:
            self.assertEqual(self.cache(videos, out, Net(facts)), 3)
            gone = mock.Mock(return_value=(0, b""))
            self.assertEqual(self.cache(fresh, out, gone), 3)
            gone.assert_not_called()
            self.assertEqual([v["thumbnail_url"] for v in fresh], [v["thumbnail_url"] for v in videos])

    def test_UI26_the_size_limit_is_three_million_bytes(self):
        for platform in PLATFORMS:
            videos, facts = make([(platform, "just_fits"), (platform, "one_too_big")])
            with tempfile.TemporaryDirectory() as out:
                result = self.cache(videos, out, Net(facts))
                self.check(videos, facts, out, result)
                self.assertEqual(result, 1)

    def test_UI26_ids_that_look_alike_keep_their_own_covers(self):
        for i, one in enumerate(ODD):
            for two in ODD[i + 1:]:
                videos, facts = make([("youtube", "jpeg", one), ("youtube", "png", two)])
                with self.subTest(one=one, two=two), tempfile.TemporaryDirectory() as top:
                    out = os.path.join(top, "a", "out")
                    os.makedirs(out)
                    result = self.cache(videos, out, Net(facts))
                    self.check(videos, facts, out, result)
                    written = [os.path.relpath(os.path.join(d, n), top) for d, _, names in os.walk(top) for n in names]
                    self.assertEqual([p for p in written if not p.startswith(os.path.join("a", "out", "thumbs") + os.sep)], [], "a file was written outside thumbs/")

    def test_UI26_a_gif_is_an_image_and_another_riff_file_is_not(self):
        cases = [(f"a {head[:6].decode()}", head, True) for head in GIF] + [(name, head, False) for name, head in NOT_IMAGES.items()]
        for what, head, image in cases:
            for n, platform in enumerate(PLATFORMS):
                iid = {"youtube": "yt:", "instagram": "ig:", "tiktok": "tt:"}[platform] + f"kind{n}clip"
                url, body = address(platform, n, f"kind{n}clip"), head + b"\x00" * 40
                video = P.video(iid, platform=platform, thumbnail_url=url)
                with self.subTest(what=what, platform=platform), tempfile.TemporaryDirectory() as out:
                    result = self.cache([video], out, lambda *a, **kw: (200, body))
                    facts = {iid: {"platform": platform, "url": url, "answer": what, "body": body, "ok": image}}
                    self.check([video], facts, out, result)

    def test_UI26_the_first_of_several_addresses_of_one_id_is_read(self):
        for platform, prefix in zip(PLATFORMS, ("yt:", "ig:", "tt:")):
            names = ("first00001", "second0002", "third00003")
            urls = [address(platform, n, name) if platform == "youtube" else f"https://cdn.example.invalid/{name}.jpg" for n, name in enumerate(names)]
            for first_is_good in (True, False):
                reads = []

                def net(url, *args, **kwargs):
                    reads.append(url)
                    good = (names[0] in url) == first_is_good
                    return (200, JPEG + url.encode()) if good else (404, b"")

                videos = [P.video(prefix + "one", platform=platform, thumbnail_url=u) for u in urls]
                with self.subTest(platform=platform, first_is_good=first_is_good), tempfile.TemporaryDirectory() as out:
                    result = self.cache(videos, out, net)
                    self.assertTrue(reads, "nothing was read")
                    self.assertEqual([u for u in reads if names[0] not in u], [], "another address than the first was read")
                    if platform != "youtube":
                        self.assertEqual(reads, [urls[0]])
                    self.assertEqual(result, int(first_is_good))
                    for video, url in zip(videos, urls):
                        if first_is_good:
                            self.assertRegex(str(video["thumbnail_url"]), r"\Athumbs/[^/\\]+\.jpg\Z")
                        else:
                            self.assertEqual(video["thumbnail_url"], url if platform == "youtube" else None)


@unittest.skipIf(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, "ffmpeg is not installed, so the shape of a copy cannot be checked")
class UI26ShapeOfTheCopy(Covers):
    def ffmpeg(self, *args):
        return subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", *args], check=True, capture_output=True, timeout=60).stdout

    def picture(self, folder, width, height, kind):
        """A red picture with a green band where the middle 3 to 4 of a wide picture is."""
        path = os.path.join(folder, f"source.{kind}")
        band = min(width, height * 3 // 4)
        self.ffmpeg("-f", "lavfi", "-i", f"color=c=red:s={width}x{height}", "-vf", f"drawbox=x={(width - band) // 2}:y=0:w={band}:h={height}:color=green:t=fill",
                    "-frames:v", "1", path)
        with open(path, "rb") as fh:
            return fh.read()

    def shape(self, path):
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", path],
                             check=True, capture_output=True, text=True, timeout=60).stdout
        width, height = (int(x) for x in out.strip().split(",")[:2])
        return width, height

    def copy_of(self, platform, body, top):
        iid = {"youtube": "yt:", "instagram": "ig:", "tiktok": "tt:"}[platform] + "shape0001"
        video = P.video(iid, platform=platform, thumbnail_url=address(platform, 1, "shape0001"))
        out = os.path.join(top, "out")
        self.assertEqual(self.cache([video], out, lambda *a, **kw: (200, body)), 1)
        return os.path.join(out, video["thumbnail_url"])

    def test_UI26_with_ffmpeg_a_wide_youtube_cover_comes_out_3_to_4_and_keeps_the_middle(self):
        for width, height, kind in ((640, 360, "jpg"), (1280, 720, "png"), (480, 360, "jpg"), (320, 180, "gif")):
            with self.subTest(size=(width, height), kind=kind), tempfile.TemporaryDirectory() as top:
                path = self.copy_of("youtube", self.picture(top, width, height, kind), top)
                w, h = self.shape(path)
                self.assertAlmostEqual(w / h, 3 / 4, delta=0.015, msg=f"{width}x{height} came out {w}x{h}")
                raw = self.ffmpeg("-i", path, "-f", "rawvideo", "-pix_fmt", "rgb24", "-")
                for x in (4, w // 2, w - 5):
                    red, green, _ = raw[(h // 2 * w + x) * 3:][:3]
                    self.assertGreater(green, red, f"column {x} of {w} is not from the middle of the cover")

    def test_UI26_with_ffmpeg_any_other_cover_keeps_its_shape(self):
        cases = [(p, 640, 360) for p in ("instagram", "tiktok")] + [(p, 360, 640) for p in PLATFORMS] + [("tiktok", 400, 400), ("instagram", 1080, 1350)]
        for platform, width, height in cases:
            with self.subTest(platform=platform, size=(width, height)), tempfile.TemporaryDirectory() as top:
                w, h = self.shape(self.copy_of(platform, self.picture(top, width, height, "jpg"), top))
                self.assertAlmostEqual(w / h, width / height, delta=0.015, msg=f"{width}x{height} came out {w}x{h}")


if __name__ == "__main__":
    unittest.main()
