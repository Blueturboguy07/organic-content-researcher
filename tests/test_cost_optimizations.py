"""Offline checks for reply caching and description costs."""
import io
import json
import os
import random
import shutil
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch
from urllib.error import HTTPError

from researcher import db as D
from researcher import describe, llm


class ChatCache(unittest.TestCase):
    def setUp(self):
        llm.clear_cache()
        self.addCleanup(llm.clear_cache)
        self.enterContext(patch.object(llm, "USAGE", []))
        self.enterContext(patch.object(llm, "CALL_COUNT", 0))
        self.enterContext(patch.object(llm, "CALL_BUDGET", None))
        self.enterContext(patch.dict(os.environ, {"LLM_COMMAND": "", "LLM_API_KEY": "test"}))
        self.enterContext(patch.object(llm, "model_for", return_value="test-model"))
        self.url = self.enterContext(patch.object(llm.urllib.request, "urlopen", side_effect=lambda *a, **kw: self.reply()))

    @staticmethod
    def reply(text="reply", finish="stop"):
        response = io.BytesIO(json.dumps({
            "choices": [{"message": {"content": text}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 51, "completion_tokens": 7},
        }).encode())
        response.headers = {"x-publik-charge-micros": "103"}
        return response

    def test_parallel_hits_report_billed_usage_and_spare_budget(self):
        llm.set_budget(1)
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(list(pool.map(lambda _: llm.chat("group", "prompt"), range(16))), ["reply"] * 16)
        self.assertEqual((self.url.call_count, llm.call_count(), len(llm.USAGE)), (1, 1, 1))
        self.assertEqual(llm.cache_stats(), {
            "hits": 15, "saved_prompt_tokens": 765, "saved_completion_tokens": 105,
            "saved_tokens": 870, "saved_micros": 1545,
        })
        llm.clear_cache()
        self.assertTrue(all(value == 0 for value in llm.cache_stats().values()))
        with self.assertRaises(llm.BudgetExhausted):
            llm.chat("group", "prompt")

    def test_cache_keys_and_bypasses(self):
        llm.chat("group", "prompt")
        llm.chat("assign", "prompt")
        self.assertEqual(self.url.call_count, 1)
        for kwargs in ({"system": "system"}, {"max_tokens": 1501}, {"temperature": 0.2}):
            llm.chat("group", "prompt", **kwargs)
            llm.chat("group", "prompt", **kwargs)
        for _ in range(2):
            llm.chat("group", "prompt", temperature=0.3)
            llm.chat("group", "prompt", cache=False)
            llm.chat("group", [{"type": "text", "text": "prompt"}])
        llm.chat("group", "different")
        with patch.object(llm, "BASE", "https://different.invalid"), patch.object(llm, "model_for", return_value="test-model"):
            llm.chat("group", "prompt")
        with patch.object(llm, "model_for", return_value="another-model"):
            llm.chat("group", "prompt")
        self.assertEqual(self.url.call_count, 13)

    def test_failures_empty_and_truncated_replies_are_not_cached(self):
        error = HTTPError("https://example.invalid", 400, "error", {}, io.BytesIO(b"bad"))
        self.url.side_effect = [error, self.reply(" "), self.reply("truncated", "length"), self.reply()]
        with self.assertRaises(RuntimeError):
            llm.chat("group", "prompt")
        self.assertEqual(llm.chat("group", "prompt"), " ")
        self.assertEqual(llm.chat("group", "prompt"), "truncated")
        self.assertEqual(llm.chat("group", "prompt"), "reply")
        self.assertEqual(llm.chat("group", "prompt"), "reply")
        self.assertEqual(self.url.call_count, 4)
        self.assertEqual(llm.cache_stats()["hits"], 1)

    def test_lru_moves_hits_to_the_end(self):
        with patch.object(llm, "CACHE_SIZE", 2):
            for prompt in ("a", "b", "a", "c", "a", "b"):
                llm.chat("group", prompt)
        self.assertEqual(self.url.call_count, 4)

    def test_command_cache_is_separate_and_has_no_reported_usage(self):
        llm.chat("group", "prompt")
        reply = subprocess.CompletedProcess([], 0, b"command reply", b"")
        with patch.dict(os.environ, {"LLM_COMMAND": "model-cli"}), patch.object(llm.subprocess, "run", return_value=reply) as run:
            self.assertEqual(llm.chat("group", "prompt"), "command reply")
            self.assertEqual(llm.chat("group", "prompt"), "command reply")
            run.assert_called_once()
        self.assertEqual(llm.cache_stats()["hits"], 1)
        self.assertEqual(llm.cache_stats()["saved_tokens"], 0)
        self.assertEqual(llm.cache_stats()["saved_micros"], 0)


class DescriptionCosts(unittest.TestCase):
    def test_skips_stored_and_ineligible_items_and_keeps_grounded_cta(self):
        text = "Opening line for the caption. Learn more"
        with closing(D.connect(":memory:")) as db:
            db.executemany("INSERT INTO items(id, kind, title, text) VALUES (?, ?, ?, ?)", [
                ("old", "video", "Old", ""), ("article", "article", "Article", ""),
                ("new", "video", "Opening line", text), ("empty", "video", "", ""),
            ])
            db.execute("INSERT INTO descriptions VALUES ('old', '{}', '', 0, 0)")
            with patch.object(describe, "frames_for", return_value=([], "")) as frames, \
                 patch.object(llm, "chat", return_value=json.dumps({"hook_quote": "Opening line", "hook_source": "caption",
                                                                    "cta": "Learn more", "visual": "talking head"})) as chat:
                self.assertEqual(describe.run(db, 1, ids=["old", "article", "new", "empty"]),
                                 ["old", "article", "new", "empty"])
            self.assertCountEqual([c.args[0]["id"] for c in frames.call_args_list], ["new", "empty"])
            chat.assert_called_once()
            prompt = chat.call_args.args[1][0]["text"]
            self.assertIn(text, prompt)
            stored = json.loads(db.execute("SELECT data FROM descriptions WHERE item_id='new'").fetchone()[0])
            self.assertEqual((stored["hook_source"], stored["cta"], stored["_frames"]), ("caption", "Learn more", 0))

    def test_thumbnail_png_passthrough(self):
        image = b"\x89PNG\r\n\x1a\n" + b"x" * 30000
        with patch.object(llm, "chat", return_value='{"visual":"talking head"}') as chat:
            got = describe.classify_thumbnail_visual(image, caption="a " * 650)
        self.assertEqual((got["visual"], got["_source"], got["_frames"]), ("talking head", "thumbnail", 1))
        parts = chat.call_args.args[1]
        self.assertTrue(parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(describe._compact_image(image), image)

    @unittest.skipUnless(shutil.which("jpegtran") and shutil.which("ffmpeg"), "jpegtran and ffmpeg required")
    def test_large_jpeg_is_smaller_with_identical_decoded_pixels(self):
        def ffmpeg(args, data):
            return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", *args], input=data,
                                  capture_output=True, check=True).stdout
        pixels = random.Random(19).randbytes(400 * 400 * 3)
        source = ffmpeg(["-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", "400x400", "-i", "pipe:0",
                         "-frames:v", "1", "-huffman", "default", "-f", "mjpeg", "pipe:1"], pixels)
        compact = describe._compact_image(source)
        args = ["-f", "mjpeg", "-i", "pipe:0", "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        self.assertLess(len(compact), len(source))
        self.assertEqual(ffmpeg(args, compact), ffmpeg(args, source))
        print(f"Lossless JPEG fixture: {len(source):,} → {len(compact):,} bytes")


if __name__ == "__main__":
    unittest.main()
