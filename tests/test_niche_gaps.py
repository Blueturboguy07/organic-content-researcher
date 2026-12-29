"""Tests for uncovered niche behaviours B1 to B14 from docs/DECISION_LAYER.md and docs/INVARIANTS.md.

Written from the specification only (including the 17 December amendments to rulings 42 and 47).
Reuses the fakes and helpers of tests/test_language_mark.py, tests/test_niche_strong.py,
tests/test_niche_behaviour.py and tests/test_rulings.py. Expected values are worked out by hand.
"""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import contextlib
import copy
import json
import sqlite3
import threading
import time
import unittest
from unittest import mock

try:
    from tests import test_rulings as R
    from tests import test_niche_strong as S
    from tests import test_niche_behaviour as B
    from tests import test_language_mark as LM
except ImportError:
    import test_rulings as R
    import test_niche_strong as S
    import test_niche_behaviour as B
    import test_language_mark as LM

from researcher import db as D, decide, niche  # noqa: E402


def _judge_and_profile_chat(light, strong, *, phrases=S.PHRASES, profile_prompts=None, on_strong=None):
    """Wrap S.make_judge_chat so the 'profile' stage logs prompts and returns `phrases`."""
    base = S.make_judge_chat(light, strong)

    def chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
        if stage == "profile":
            prompt_text = chr(10).join((R._content_text(content), str(system or "")))
            if profile_prompts is not None:
                profile_prompts.append(prompt_text)
            chosen = phrases(prompt_text) if callable(phrases) else phrases
            return json.dumps({"youtube_queries": list(chosen)})
        if stage == "judge_strong" and on_strong is not None:
            on_strong()
        return base(stage, content, max_tokens=max_tokens, system=system, retries=retries)

    return chat


class NicheGapsTests(LM._LangBase):
    """Specification tests for behaviours B1 to B14."""

    def test_b1_foreign_mark_five_caps_strong_pool_and_runs_wide(self):
        """Covers B1, B2, B4, B5 (rulings 16, 42, 43, 47).

        Hand values for Run 2 (k = 3, 3k = 9):
        - yt:hi5 has stored mark 'hi' and model relevance 5 (sure = 0.9) -> decision relevance min(5, 3) = 3.
        - yt:en1, yt:en2 have mark 'en' and model relevance 5 (sure = 0.9) -> decision relevance 5.
        - Strong pool after first free round = 2 (< 9) -> precise round runs with 'strong pool 2 < 9'.
        - Precise round returns [] -> strong pool remains 2 (< 3) -> wide round runs with 'strong pool 2 < 3'.
        - Confidence for yt:hi5 (views = 100,000, channel_median = 10,000, baseline_n = 20, sure = 0.9, eff rel = 3):
          plain = 0.5 * (20/24) + 0.2 * (log10(100_001)/6) + 0.3 * (0.9 * 3/5)
                = 0.416667 + 0.166667 + 0.162000 = 0.745333 -> capped at 0.74 ('medium').
        """
        d = self._run_dir("b1_foreign_pool_five")
        db_path = self._paths(d)[0]

        v_hi = LM._yt_short("hi5", "hifive", views=100_000)
        table = {"hifive": (5, 0.9), "enfive": (5, 0.9)}

        # Run 1 stores platform_language = "hi" on yt:hi5.
        rc1, _ = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake({v_hi["url"]: {"language": "hi"}}),
            yt_fn=S.make_yt([v_hi], precise=[], wide_original=[]),
            chat_fn=_judge_and_profile_chat(table, table, phrases=()),
            tags=("dadfit_b1_r1",),
            queries=("dad workout b1 r1",),
            k=3,
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(LM._extra_of(db_path, "yt:hi5").get("platform_language"), "hi")

        # Run 2 on the same store uses distinct tags and queries (ruling 16) so the free cache misses.
        v_en1 = LM._yt_short("en1", "enfive", views=50_000)
        v_en2 = LM._yt_short("en2", "enfive", views=50_000)
        yt_calls2 = []
        mark_calls2 = []

        rc2, data2 = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake(
                {v_en1["url"]: {"language": "en"}, v_en2["url"]: {"language": "en"}},
                calls=mark_calls2,
            ),
            yt_fn=S.make_yt([v_hi, v_en1, v_en2], precise=[], wide_original=[], log=yt_calls2),
            chat_fn=_judge_and_profile_chat(table, table, phrases=S.PHRASES),
            tags=("dadfit_b1_r2",),
            queries=("dad workout b1 r2",),
            k=3,
        )
        self.assertEqual(rc2, 0)

        # First free round, precise round with phrases, then wide round with original Run 2 query.
        self.assertEqual([c[0] for c in yt_calls2], [False, True, True])
        self.assertEqual(yt_calls2[1][1]["youtube_queries"], list(S.PHRASES))
        self.assertIn("dad workout b1 r2", yt_calls2[2][1].get("youtube_queries") or [])

        precise = S._precise_decisions(data2)
        self.assertEqual(len(precise), 1)
        self.assertEqual(
            precise[0],
            {
                "action": "search",
                "platform": "youtube",
                "tag": "busy dad stretch routine; dad home workout",
                "why": "free, precise: strong pool 2 < 9",
            },
        )

        wide = S._wide_decisions(data2)
        self.assertEqual(len(wide), 1)
        self.assertEqual(
            wide[0],
            {
                "action": "search",
                "platform": "youtube",
                "tag": "",
                "why": "free, wider: strong pool 2 < 3",
            },
        )
        self.assertLess(data2["decisions"].index(precise[0]), data2["decisions"].index(wide[0]))

        # yt:hi5 already had platform_language in extra, so only the two English Shorts are read in Run 2.
        self.assertEqual({url for _, _, url in mark_calls2}, {v_en1["url"], v_en2["url"]})
        self.assertEqual(
            LM._lang_sources(data2),
            [{"source": "youtube language", "ok": True, "count": 2, "error": ""}],
        )

        # Effective relevance is 3 (not 4 and not 5): 2 strong < min_refs (3) -> not_enough_evidence.
        self.assertEqual(data2["status"], "not_enough_evidence")
        self.assertEqual(data2["references"], [])
        self.assertEqual([r["id"] for r in data2["loosely_related"]], ["yt:hi5"])
        hi_entry = data2["loosely_related"][0]
        self.assertEqual(hi_entry["reason"]["relevance"], 3)
        self.assertEqual(hi_entry["reason"]["model_relevance"], 5)
        self.assertEqual(hi_entry["language_mark"], "hi")
        self.assertEqual(hi_entry["confidence"]["value"], LM.CONF_CAP)
        self.assertEqual(hi_entry["confidence"]["level"], "medium")
        self.assertEqual(
            hi_entry["confidence"]["limited_by"],
            ["relevance 3 is only loosely related", "the platform marks the language as hi"],
        )
        self.assertEqual(
            data2["why"],
            "only 2 strong references, 2 accounts: not enough evidence; 1 loosely related listed apart",
        )

        # Stored judgement keeps the model's raw 5.
        run_id2 = self._run_id(d)
        con = self._con(d)
        try:
            j_row = con.execute(
                "SELECT relevance, source FROM judgements WHERE run_id=? AND item_id=?",
                (run_id2, "yt:hi5"),
            ).fetchone()
            self.assertEqual(j_row, (5, "strong"))
        finally:
            con.close()

        self.assertEqual(self._check(d, data2), [])

    def test_b3_foreign_mark_four_is_too_broad_and_outside_strong_pool(self):
        """Covers B3 (rulings 16, 42 amended 17 December, 43, 47).

        Hand values:
        - yt:hi4 has stored mark 'hi' and model relevance 4 (sure = 0.9) -> decision relevance min(4, 3) = 3.
        - Run 2 (2 English Shorts at relevance 5 + yt:hi4 at relevance 4, k = 3): strong pool = 2 < 9,
          precise round runs ('strong pool 2 < 9'), then wide round runs ('strong pool 2 < 3').
        - Run 3 adds 8 English Shorts of relevance 3 with views = 90,000 (> yt:hi4's 40,000). Under amended
          ruling 42, good examples take at most 8 strong videos (only 2 exist, so room remains if yt:hi4 were
          treated as strong 4), while too-broad examples take at most 8 videos of decision relevance 2 or 3
          ordered by views high to low. Because yt:hi4 has decision relevance 3, it ranks 9th among too-broad
          videos and its title is excluded from the 'profile' prompt.
        """
        d = self._run_dir("b3_foreign_four")
        db_path = self._paths(d)[0]

        v_hi = LM._yt_short("hi4", "hifour", views=40_000)
        v_en1 = LM._yt_short("en1", "enfive", views=50_000)
        v_en2 = LM._yt_short("en2", "enfive", views=50_000)
        table = {"hifour": (4, 0.9), "enfive": (5, 0.9), "enthree": (3, 0.9)}

        # Run 1 stores platform_language = "hi" on yt:hi4.
        rc1, _ = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake({v_hi["url"]: {"language": "hi"}}),
            yt_fn=S.make_yt([v_hi], precise=[], wide_original=[]),
            chat_fn=_judge_and_profile_chat(table, table, phrases=()),
            tags=("dadfit_b3_r1",),
            queries=("dad workout b3 r1",),
            k=3,
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(LM._extra_of(db_path, "yt:hi4").get("platform_language"), "hi")

        # Run 2: exact 3-Short setup (yt:hi4 rated 4, yt:en1 & yt:en2 rated 5, k = 3).
        yt_calls2 = []
        rc2, data2 = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake({}),
            yt_fn=S.make_yt([v_hi, v_en1, v_en2], precise=[], wide_original=[], log=yt_calls2),
            chat_fn=_judge_and_profile_chat(table, table, phrases=S.PHRASES),
            tags=("dadfit_b3_r2",),
            queries=("dad workout b3 r2",),
            k=3,
        )
        self.assertEqual(rc2, 0)
        self.assertEqual([c[0] for c in yt_calls2], [False, True, True])
        self.assertEqual(S._precise_decisions(data2)[0]["why"], "free, precise: strong pool 2 < 9")
        self.assertEqual(S._wide_decisions(data2)[0]["why"], "free, wider: strong pool 2 < 3")
        self.assertEqual([r["id"] for r in data2["loosely_related"]], ["yt:hi4"])
        self.assertEqual(data2["loosely_related"][0]["reason"]["relevance"], 3)
        self.assertEqual(data2["loosely_related"][0]["reason"]["model_relevance"], 4)
        self.assertEqual(self._check(d, data2), [])

        # Run 3: 8 higher-view (90,000) English relevance-3 Shorts crowd out yt:hi4 (40,000) from the 8
        # too-broad slots in the 'profile' prompt, proving yt:hi4 is classified as relevance 3 rather than 4.
        broad_en = [LM._yt_short(f"br{i}", "enthree", views=90_000) for i in range(1, 9)]
        phrases3 = ["dad mobility drill", "quick dad stretch"]
        prompts3 = []
        yt_calls3 = []

        rc3, data3 = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake({}),
            yt_fn=S.make_yt(
                [v_hi, v_en1, v_en2] + broad_en,
                precise=[],
                wide_original=[],
                log=yt_calls3,
                phrases=phrases3,
            ),
            chat_fn=_judge_and_profile_chat(table, table, phrases=phrases3, profile_prompts=prompts3),
            tags=("dadfit_b3_r3",),
            queries=("dad workout b3 r3",),
            k=3,
        )
        self.assertEqual(rc3, 0)
        self.assertEqual(len(prompts3), 1)
        prompt = prompts3[0]
        self.assertIn(v_en1["title"], prompt)
        self.assertIn(v_en2["title"], prompt)
        for b_item in broad_en:
            self.assertIn(b_item["title"], prompt)
        self.assertNotIn(v_hi["title"], prompt)
        self.assertEqual(S._precise_decisions(data3)[0]["why"], "free, precise: strong pool 2 < 9")
        self.assertEqual(S._wide_decisions(data3)[0]["why"], "free, wider: strong pool 2 < 3")
        self.assertEqual(self._check(d, data3), [])

    def test_b6_profile_good_examples_take_top_eight_by_score(self):
        """Covers B6 (ruling 42 amended 17 December).

        Hand scores (all age_days = 5 -> recency = 0.5 + 0.5 * 0.5**(5/21) = 0.923993; baseline_n = 20):
        - yt:a1..yt:a8: relevance 4, views = 25,000, median = 10,000 -> outlier = 2.5,
          lift = log2(2.5) * 20/24 = 1.101607, strength = 0.5 + 0.5 * (1.101607/5) = 0.610161,
          score = (4/5)**2 * 0.610161 * 0.923993 = 0.3608.
        - yt:z9: relevance 5, views = 200,000, median = 10,000 -> outlier = 20.0,
          lift = log2(20) * 20/24 = 3.601607, strength = 0.5 + 0.5 * (3.601607/5) = 0.860161,
          score = 1.0 * 0.860161 * 0.923993 = 0.7948 (> 0.3608).
        With k = 4 (3k = 12), pool = 9 < 12 triggers 'profile'. Top 8 by score (ties by id) are
        yt:z9 and yt:a1..yt:a7; yt:a8 ranks 9th and is left out.
        """
        d = self._run_dir("b6_profile_top8_score")
        low_eight = [LM._yt_short(f"a{i}", "fourlow", views=25_000) for i in range(1, 9)]
        top_z9 = LM._yt_short("z9", "fivehigh", views=200_000)
        items = low_eight + [top_z9]

        table = {"fourlow": (4, 0.9), "fivehigh": (5, 0.9)}
        prompts = []
        yt_calls = []

        # Condition usable phrases on yt:z9's title appearing in the profile prompt.
        def phrases_if_z9(prompt_text):
            return S.PHRASES if top_z9["title"] in prompt_text else []

        rc, data = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake({}),
            yt_fn=S.make_yt(items, precise=[], wide_original=[], log=yt_calls),
            chat_fn=_judge_and_profile_chat(table, table, phrases=phrases_if_z9, profile_prompts=prompts),
            k=4,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(prompts), 1)
        prompt = prompts[0]

        self.assertIn(top_z9["title"], prompt)
        for item in low_eight[:7]:
            self.assertIn(item["title"], prompt)
        self.assertNotIn(low_eight[7]["title"], prompt)

        # Precise round ran because yt:z9's title was in the prompt; pool 9 >= k (4) skips wide round.
        self.assertEqual([c[0] for c in yt_calls], [False, True])
        precise = S._precise_decisions(data)
        self.assertEqual(len(precise), 1)
        self.assertEqual(precise[0]["why"], "free, precise: strong pool 9 < 12")
        self.assertEqual(precise[0]["tag"], "busy dad stretch routine; dad home workout")
        self.assertEqual(S._wide_decisions(data), [])

        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)
        self.assertEqual(data["references"][0]["id"], "yt:z9")
        self.assertEqual(self._check(d, data), [])

    def test_b7_video_losing_gate_in_later_round_gets_no_mark_read(self):
        """Covers B7, B8 (ruling 47 and decide.gate).

        Hand values (k = 3, 3k = 9):
        - Round 1: yt:v1 has views = 150,000 and extra = {} -> outlier is None, passes 'views only' gate
          (views >= 100,000) and gets light judgement relevance 5. Strong pool = 1 < 9.
        - Round 2 (precise): yt:v1 arrives with channel_median = 100,000 and channel_count = 20 ->
          outlier = 150,000 / 100,000 = 1.5 < 2.0, so yt:v1 now fails decide.gate while retaining its
          judgement of 5; yt:g1..yt:g3 (views = 50,000, median = 10,000, count = 20 -> outlier = 5.0 >= 2)
          pass the gate with relevance 5.
        - Language marks are read only for gated YouTube videos with final relevance >= 3: yt:g1..yt:g3 (3 reads),
          never yt:v1.
        """
        d = self._run_dir("b7_ungated_in_round2")
        db_path = self._paths(d)[0]

        v1_round1 = R._yt_item("v1", "Busy dad routine enfive clip v1", views=150_000, age_days=5)
        v1_round1["extra"] = {}

        v1_round2 = copy.deepcopy(v1_round1)
        v1_round2["extra"] = {"channel_median": 100_000, "channel_count": 20}

        gated_three = [LM._yt_short(f"g{i}", "enfive", views=50_000) for i in range(1, 4)]
        table = {"enfive": (5, 0.9)}
        mark_calls = []

        rc, data = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake({}, calls=mark_calls),
            yt_fn=S.make_yt([v1_round1], precise=[v1_round2] + gated_three, wide_original=[]),
            chat_fn=_judge_and_profile_chat(table, table, phrases=S.PHRASES),
            k=3,
        )
        self.assertEqual(rc, 0)

        # Confirm yt:v1 actually received a relevance-5 judgement in Round 1 yet was rejected by the gate.
        run_id = self._run_id(d)
        con = self._con(d)
        try:
            v1_j = con.execute(
                "SELECT relevance, source FROM judgements WHERE run_id=? AND item_id=?",
                (run_id, "yt:v1"),
            ).fetchone()
            self.assertEqual(v1_j, (5, "light"))
        finally:
            con.close()
        self.assertEqual(data["rejected"], {"outlier < 2": 1})

        # Only yt:g1, yt:g2, yt:g3 may be passed to util.ytdlp_json.
        expected_urls = {g["url"] for g in gated_three}
        self.assertEqual(len(mark_calls), 3)
        self.assertEqual({url for _, _, url in mark_calls}, expected_urls)
        self.assertNotIn(v1_round1["url"], {url for _, _, url in mark_calls})
        for arg_list, timeout, url in mark_calls:
            self.assertEqual(arg_list, ["--skip-download", url])
            self.assertEqual(timeout, 60)

        self.assertEqual(
            LM._lang_sources(data),
            [{"source": "youtube language", "ok": True, "count": 3, "error": ""}],
        )
        self.assertNotIn("platform_language", LM._extra_of(db_path, "yt:v1"))
        self.assertEqual(data["status"], "ok")
        self.assertEqual(sorted(r["id"] for r in data["references"]), ["yt:g1", "yt:g2", "yt:g3"])
        self.assertEqual(self._check(d, data), [])

    def test_b9_non_object_mark_reply_is_failed_read(self):
        """Covers B9 (ruling 16, ruling 47 amended 17 December).

        Amended ruling 47: an answer that is not a JSON object (null, a list, a number) is a failed read:
        nothing is stored in items.extra, sources reports ok=False with the failed count, and a later run
        on the same store retries those items.
        """
        d = self._run_dir("b9_non_object_mark")
        db_path = self._paths(d)[0]

        v_null = LM._yt_short("null1", "enfive", views=50_000)
        v_list = LM._yt_short("list1", "enfive", views=50_000)
        v_num = LM._yt_short("num1", "enfive", views=50_000)
        v_en1 = LM._yt_short("en1", "enfive", views=50_000)
        v_en2 = LM._yt_short("en2", "enfive", views=50_000)
        items = [v_null, v_list, v_num, v_en1, v_en2]
        table = {"enfive": (5, 0.9)}

        # Run 1: null, list, and number replies fail (3 failed, 2 succeeded).
        resp1 = {
            v_null["url"]: None,
            v_list["url"]: ["unexpected"],
            v_num["url"]: 42,
            v_en1["url"]: {"language": "en"},
            v_en2["url"]: {"language": "en"},
        }
        calls1 = []
        rc1, data1 = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake(resp1, calls=calls1),
            yt_fn=S.make_yt(items, precise=[], wide_original=[]),
            chat_fn=_judge_and_profile_chat(table, table, phrases=()),
            tags=("dadfit_b9_r1",),
            queries=("dad workout b9 r1",),
            k=3,
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(data1["status"], "ok")
        self.assertEqual(len(data1["references"]), 3)
        self.assertEqual({url for _, _, url in calls1}, {v["url"] for v in items})
        self.assertEqual(
            LM._lang_sources(data1),
            [{"source": "youtube language", "ok": False, "count": 2, "error": "3 reads failed"}],
        )
        for failed_id in ("yt:null1", "yt:list1", "yt:num1"):
            self.assertNotIn("platform_language", LM._extra_of(db_path, failed_id))
        self.assertEqual(LM._extra_of(db_path, "yt:en1").get("platform_language"), "en")
        self.assertEqual(LM._extra_of(db_path, "yt:en2").get("platform_language"), "en")

        # Run 2 on the same store (distinct search words) retries only the 3 failed items and stores "hi".
        resp2 = {
            v_null["url"]: {"language": "hi"},
            v_list["url"]: {"language": "hi"},
            v_num["url"]: {"language": "hi"},
        }
        calls2 = []
        rc2, data2 = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake(resp2, calls=calls2),
            yt_fn=S.make_yt(items, precise=[], wide_original=[]),
            chat_fn=_judge_and_profile_chat(table, table, phrases=()),
            tags=("dadfit_b9_r2",),
            queries=("dad workout b9 r2",),
            k=3,
        )
        self.assertEqual(rc2, 0)
        self.assertEqual({url for _, _, url in calls2}, {v_null["url"], v_list["url"], v_num["url"]})
        self.assertEqual(
            LM._lang_sources(data2),
            [{"source": "youtube language", "ok": True, "count": 3, "error": ""}],
        )
        for retried_id in ("yt:null1", "yt:list1", "yt:num1"):
            self.assertEqual(LM._extra_of(db_path, retried_id).get("platform_language"), "hi")

        # Now only 2 English Shorts remain strong (< min_refs = 3), and the 3 Hindi Shorts are loose.
        self.assertEqual(data2["status"], "not_enough_evidence")
        self.assertEqual(data2["references"], [])
        self.assertEqual(
            sorted(r["id"] for r in data2["loosely_related"]),
            ["yt:list1", "yt:null1", "yt:num1"],
        )
        self.assertEqual(
            data2["why"],
            "only 2 strong references, 2 accounts: not enough evidence; 3 loosely related listed apart",
        )
        self.assertEqual(self._check(d, data2), [])

    def test_b10_language_mark_reads_at_most_four_at_a_time(self):
        """Covers B10 (ruling 47: '4 at a time').

        With k = 3 and 8 eligible YouTube Shorts (8 <= 3k = 9), all 8 URLs are read concurrently with
        peak in-flight concurrency strictly above 1 and at most 4.
        """
        d = self._run_dir("b10_four_at_a_time")
        items = [LM._yt_short(f"c{i}", "enfive", views=50_000 + i * 1_000) for i in range(8)]
        table = {"enfive": (5, 0.9)}

        lock = threading.Lock()
        in_flight = [0]
        peak = [0]
        calls = []

        def concurrent_ytdlp(args, timeout=60, *rest, **kwargs):
            arg_list = list(args)
            url = next((a for a in arg_list if isinstance(a, str) and "://" in a), arg_list[-1] if arg_list else "")
            with lock:
                in_flight[0] += 1
                if in_flight[0] > peak[0]:
                    peak[0] = in_flight[0]
                calls.append((arg_list, timeout, url))
            try:
                time.sleep(0.06)
                return {"language": "en"}
            finally:
                with lock:
                    in_flight[0] -= 1

        rc, data = self._run_yt_items(
            d,
            items,
            ytdlp_fn=concurrent_ytdlp,
            k=3,
            chat=S.make_judge_chat(table, table),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 3)
        self.assertEqual(len(calls), 8)
        self.assertEqual({url for _, _, url in calls}, {v["url"] for v in items})
        for arg_list, timeout, url in calls:
            self.assertEqual(arg_list, ["--skip-download", url])
            self.assertEqual(timeout, 60)

        self.assertGreater(peak[0], 1)
        self.assertLessEqual(peak[0], 4)
        self.assertEqual(
            LM._lang_sources(data),
            [{"source": "youtube language", "ok": True, "count": 8, "error": ""}],
        )
        self.assertEqual(self._check(d, data), [])

    def test_b11_writing_language_mark_preserves_existing_extra_fields(self):
        """Covers B11, B12, B13 (rulings 16, 39, 47, and decide.gate).

        Hand values:
        - Run 1: 3 YouTube Shorts with views = 50,000, channel_median = 10,000, channel_count = 20 ->
          outlier = 50,000 / 10,000 = 5.0, baseline_n = 20, confidence = 0.843 ('high').
          Writing platform_language = 'en' preserves channel_median and channel_count in items.extra.
        - Run 2 (distinct search words): re-observes the same 3 Shorts with extra = {} and views = 50,000
          (< 100,000 'views only' threshold). Preserved channel_median = 10,000 and channel_count = 20
          yield outlier = 5.0 >= 2 and baseline_n = 20 >= 5, so status is 'ok' with all 3 references.
        - Also checks that SQL NULL or '' in items.extra before mark storage succeeds and writes
          {'platform_language': 'en'} without crashing.
        """
        d = self._run_dir("b11_preserve_extra")
        db_path = self._paths(d)[0]

        run1_items = [LM._yt_short(f"p{i}", "enfive", views=50_000) for i in range(3)]
        table = {"enfive": (5, 0.9)}

        rc1, data1 = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake({}),
            yt_fn=S.make_yt(run1_items, precise=[], wide_original=[]),
            chat_fn=_judge_and_profile_chat(table, table, phrases=()),
            tags=("dadfit_b11_r1",),
            queries=("dad workout b11 r1",),
            k=3,
        )
        self.assertEqual(rc1, 0)
        self.assertEqual(data1["status"], "ok")
        self.assertEqual(len(data1["references"]), 3)
        for i in range(3):
            self.assertEqual(
                LM._extra_of(db_path, f"yt:p{i}"),
                {"channel_median": 10_000, "channel_count": 20, "platform_language": "en"},
            )

        # Run 2 on the same store (distinct search words): items arrive with extra = {} and views = 50,000.
        run2_items = []
        for it in run1_items:
            stripped = copy.deepcopy(it)
            stripped["extra"] = {}
            run2_items.append(stripped)

        calls2 = []
        rc2, data2 = self._run_with_marks(
            d,
            ytdlp_fn=LM._make_ytdlp_fake({}, calls=calls2),
            yt_fn=S.make_yt(run2_items, precise=[], wide_original=[]),
            chat_fn=_judge_and_profile_chat(table, table, phrases=()),
            tags=("dadfit_b11_r2",),
            queries=("dad workout b11 r2",),
            k=3,
        )
        self.assertEqual(rc2, 0)
        self.assertEqual(calls2, [])
        self.assertEqual(LM._lang_sources(data2), [])
        self.assertEqual(data2["status"], "ok")
        self.assertEqual(sorted(r["id"] for r in data2["references"]), ["yt:p0", "yt:p1", "yt:p2"])
        self.assertEqual(data2["why"], "3 strong references from 3 accounts")
        for ref in data2["references"]:
            self.assertEqual(ref["language_mark"], "en")
            self.assertEqual(ref["numbers"]["outlier"], 5.0)
            self.assertEqual(ref["numbers"]["baseline_n"], 20)
            self.assertEqual(ref["numbers"]["baseline_median"], 10_000)
            self.assertEqual(ref["confidence"]["value"], LM.CONF_STD_5)
            self.assertEqual(ref["confidence"]["level"], "high")
        self.assertEqual(self._check(d, data2), [])

        # Sub-case: stored items.extra is SQL NULL or "" right before language marks are read.
        d_null = self._run_dir("b11_null_or_empty_extra")
        db_null_path = self._paths(d_null)[0]
        views_only_items = []
        for i in range(3):
            it = R._yt_item(f"n{i}", f"Busy dad routine enfive clip n{i}", views=150_000, age_days=5)
            it["extra"] = {}
            views_only_items.append(it)

        opened_cons = []
        orig_connect = D.connect

        def tracking_connect(*args, **kwargs):
            con = orig_connect(*args, **kwargs)
            opened_cons.append(con)
            return con

        did_corrupt = [False]

        def set_null_and_empty_extra():
            if did_corrupt[0] or not opened_cons:
                return
            did_corrupt[0] = True
            target = opened_cons[-1]
            try:
                target.execute("UPDATE items SET extra=NULL WHERE id=?", ("yt:n0",))
                target.execute("UPDATE items SET extra='' WHERE id=?", ("yt:n1",))
                target.commit()
            except sqlite3.ProgrammingError:
                con = sqlite3.connect(db_null_path)
                try:
                    con.execute("UPDATE items SET extra=NULL WHERE id=?", ("yt:n0",))
                    con.execute("UPDATE items SET extra='' WHERE id=?", ("yt:n1",))
                    con.commit()
                finally:
                    con.close()

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(D, "connect", side_effect=tracking_connect))
            if hasattr(niche, "connect"):
                stack.enter_context(mock.patch.object(niche, "connect", side_effect=tracking_connect))
            rc_n, data_n = self._run_with_marks(
                d_null,
                ytdlp_fn=LM._make_ytdlp_fake({}),
                yt_fn=S.make_yt(views_only_items, precise=[], wide_original=[]),
                chat_fn=_judge_and_profile_chat(table, table, phrases=(), on_strong=set_null_and_empty_extra),
                tags=("dadfit_b11_null",),
                queries=("dad workout b11 null",),
                k=3,
            )
        self.assertEqual(rc_n, 0)
        self.assertTrue(did_corrupt[0])
        self.assertEqual(data_n["status"], "ok")
        self.assertEqual(LM._extra_of(db_null_path, "yt:n0"), {"platform_language": "en"})
        self.assertEqual(LM._extra_of(db_null_path, "yt:n1"), {"platform_language": "en"})
        self.assertEqual(self._check(d_null, data_n), [])

    def test_b14_three_strong_references_across_two_authors_is_ok(self):
        """Covers B14 (decide.recommend contract, invariant R4, ruling 37, ruling 44).

        Hand values (k = 3, max_per_author = 2, min_refs = 3, min_authors = 2):
        - 2 Shorts from 'ch_a' and 1 Short from 'ch_b' (all gated, mark 'en', relevance 5, sure = 0.9):
          3 == k references pass from 2 >= min_authors accounts -> status 'ok',
          why = '3 strong references from 2 accounts', confidence = 0.843 ('high').
        """
        # 1. Pure decide.recommend check.
        vids = [
            LM._full_video(vid="yt:a1", author="ch_a", views=50_000, outlier=5.0, age_days=5.0, mark="en"),
            LM._full_video(vid="yt:a2", author="ch_a", views=50_000, outlier=5.0, age_days=5.0, mark="en"),
            LM._full_video(vid="yt:b1", author="ch_b", views=50_000, outlier=5.0, age_days=5.0, mark="en"),
        ]
        js = {v["id"]: R._j(relevance=5, sure=0.9, source="strong") for v in vids}
        links_ok = {v["id"]: True for v in vids}
        formats = {"yt:a1": "demo", "yt:a2": "tutorial", "yt:b1": "talking_head"}

        rec_pure = decide.recommend(vids, js, links_ok, k=3, formats=formats)
        self.assertEqual(rec_pure["status"], "ok")
        self.assertEqual([r["id"] for r in rec_pure["references"]], ["yt:a1", "yt:a2", "yt:b1"])
        self.assertEqual(rec_pure["why"], "3 strong references from 2 accounts")
        self.assertEqual(rec_pure["loosely_related"], [])
        self.assertEqual(rec_pure["rejected"], {})

        # 2. Full niche run (k = 3, --free-only) and --recompute on that run.
        d = self._run_dir("b14_two_authors_ok")
        items = [
            R._yt_item("a1", "Busy dad routine enfive clip a1", author="ch_a", views=50_000, channel_median=10_000, channel_count=20, age_days=5),
            R._yt_item("a2", "Busy dad routine enfive clip a2", author="ch_a", views=50_000, channel_median=10_000, channel_count=20, age_days=5),
            R._yt_item("b1", "Busy dad routine enfive clip b1", author="ch_b", views=50_000, channel_median=10_000, channel_count=20, age_days=5),
        ]
        table = {"enfive": (5, 0.9)}

        rc, data = self._run_yt_items(
            d,
            items,
            ytdlp_fn=LM._make_ytdlp_fake({}),
            k=3,
            chat=S.make_judge_chat(table, table),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 3)
        self.assertEqual([r["id"] for r in data["references"]], ["yt:a1", "yt:a2", "yt:b1"])
        self.assertEqual(data["why"], "3 strong references from 2 accounts")
        for ref in data["references"]:
            self.assertEqual(ref["confidence"]["value"], LM.CONF_STD_5)
            self.assertEqual(ref["confidence"]["level"], "high")
        self.assertEqual(self._check(d, data), [])

        run_id = self._run_id(d)
        rc_rec, rec_data, _out, err = self._recompute(d, extra_argv=[str(run_id)])
        self.assertEqual(rc_rec, 0, msg=err)
        self.assertEqual(rec_data["status"], "ok")
        self.assertEqual(len(rec_data["references"]), 3)
        self.assertEqual(rec_data["why"], "3 strong references from 2 accounts")
        self.assertEqual(rec_data["references"], data["references"])
        self.assertEqual(self._check(d, rec_data), [])


if __name__ == "__main__":
    unittest.main()
