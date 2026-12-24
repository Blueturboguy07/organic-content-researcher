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
