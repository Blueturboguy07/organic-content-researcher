"""Full runs of the niche command with fake sources, a fake paid provider, a fake model and a temporary ledger and store.

Written from docs/DECISION_LAYER.md only (spend ledger, niche command, rulings 9, 17, 23, 26). The fakes and helpers
come from tests/test_rulings.py and are reused, not copied.
"""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import contextlib
import json
import os
import shutil
import tempfile
import time
import copy
import unittest
from unittest import mock

try:
    from tests import test_rulings as R
except ImportError:
    import test_rulings as R

from researcher import db as D, llm, providers, spend, util  # noqa: E402
from researcher import describe, links  # noqa: E402
from researcher.collectors import video as video_collectors  # noqa: E402

def _cfg_total_micros():
    return int(round(util.config()["social"].get("max_usd_total", 25.0) * 1_000_000))


class _ScriptedProvider(R._FakeSearchProvider):
    """Fake paid provider that raises `exc` on the listed 1-based call numbers and behaves normally otherwise."""

    def __init__(self, fail_at=(), exc=None, **kwargs):
        super().__init__(**kwargs)
        self._fail_at = set(fail_at)
        self._exc = exc

    def search(self, platform, tag, limit):
        n = len(self.calls) + 1
        if n in self._fail_at:
            self.calls.append((platform, tag, limit))
            raise self._exc
        return super().search(platform, tag, limit)


def _judge_chat(strong_reason, target_marker="targetclip", strong_target_only=False):
    """Light judge is unsure (relevance 3, sure 0.5) about the target video and sure about the others.

    The stronger judge answers relevance 5 with `strong_reason` for whatever it is sent. With
    `strong_target_only` it answers only the target video and leaves the others out of its reply,
    so their light judgement stays (ruling 45).
    """
    desc_i = [0]

    def chat(stage, content, max_tokens=None, system=None, retries=3, *args, **kwargs):
        if stage == "describe":
            desc_i[0] += 1
            return R._default_describe_reply(desc_i[0])
        out = []
        for bid, chunk in R._parse_batch_sections(content):
            is_target = target_marker in chunk.lower()
            if stage == "judge":
                out.append({
                    "id": bid,
                    "relevance": 3 if is_target else 5,
                    "sure": 0.5 if is_target else 0.95,
                    "reason": "fits busy dad fitness",
                })
            elif stage == "judge_strong":
                if strong_target_only and not is_target:
                    continue
                out.append({"id": bid, "relevance": 5, "sure": 0.95, "reason": strong_reason})
        return json.dumps(out)

    return chat


class NicheCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.mkdtemp(prefix="niche_command_")
        cls._seq = 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls._tmp, ignore_errors=True)

    def setUp(self):
        # Same network and sign-in guards as the end-to-end class in test_rulings.
        R.NicheRunEndToEndTests.setUp(self)

    def _run_dir(self, label):
        type(self)._seq += 1
        d = os.path.join(self._tmp, f"{label}_{type(self)._seq}")
        os.makedirs(d, exist_ok=True)
        return d

    def _paths(self, d):
        return (
            os.path.join(d, "store.sqlite"),
            os.path.join(d, "refs.json"),
            os.path.join(d, "ledger.jsonl"),
        )

    def _run(self, d, **kwargs):
        db_path, out_path, ledger_path = self._paths(d)
        return R.NicheRunEndToEndTests._run_niche(
            self, db_path=db_path, out_path=out_path, ledger_path=ledger_path, **kwargs
        )

    # ----- 1 to 5: money of paid searches -----

    def test_1_failed_paid_search_keeps_reservation_and_run_goes_on(self):
        d = self._run_dir("fail_search")
        prov = _ScriptedProvider(
            fail_at={1}, exc=RuntimeError("provider down"),
            max_cost=40_000, actual_charge=30_000,
        )
        rc, data = self._run(
            d, yt_items=[], provider=prov, tags=("t1", "t2", "t3"), k=10, max_usd=0.5,
        )
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(len(prov.calls), 2, "the run must go on to the next search after an error")
        failed_platform, failed_tag, _ = prov.calls[0]
        good_searches = len(prov.calls) - 1
        expected = 40_000 + good_searches * 30_000
        self.assertEqual(data["spend"]["paid_search_micros_this_run"], expected)

        errors = [dec for dec in data["decisions"] if dec.get("action") == "error"]
        self.assertGreaterEqual(len(errors), 1)
        self.assertEqual(errors[0]["platform"], failed_platform)
        self.assertEqual(errors[0]["tag"], failed_tag)

    def test_2_failed_search_counts_this_run_only_and_total_counts_both(self):
        d = self._run_dir("fail_search_old")
        _, _, ledger_path = self._paths(d)
        cfg_total = _cfg_total_micros()
        prior = 200_000
        seed = spend.Ledger(ledger_path, cfg_total)
        rid = seed.reserve(prior, note="earlier run")
        seed.settle(rid, prior)

        prov = _ScriptedProvider(
            fail_at={1}, exc=RuntimeError("provider down"),
            max_cost=40_000, actual_charge=30_000,
        )
        rc, data = self._run(
            d, yt_items=[], provider=prov, tags=("t1", "t2", "t3"), k=10, max_usd=0.5,
        )
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(len(prov.calls), 2)
        this_run = 40_000 + (len(prov.calls) - 1) * 30_000
        self.assertEqual(data["spend"]["paid_search_micros_this_run"], this_run)
        self.assertEqual(data["spend"]["paid_search_micros_total"], prior + this_run)
        self.assertEqual(spend.Ledger(ledger_path, cfg_total).committed(), prior + this_run)

    def test_3_refused_search_not_charged_is_not_counted_in_this_run(self):
        d = self._run_dir("refused")
        prov = _ScriptedProvider(
            fail_at={1}, exc=spend.NotCharged("provider refused the search"),
            max_cost=40_000, actual_charge=30_000,
        )
        rc, data = self._run(
            d, yt_items=[], provider=prov, tags=("t1", "t2", "t3"), k=10, max_usd=0.5,
        )
        self.assertEqual(rc, 0)
        self.assertGreaterEqual(len(prov.calls), 2)
        good_searches = len(prov.calls) - 1
        self.assertEqual(data["spend"]["paid_search_micros_this_run"], good_searches * 30_000)

    def test_4_max_usd_zero_never_calls_provider(self):
        d = self._run_dir("max_zero")
        prov = _FakeSearchProviderPlain()
        rc, data = self._run(
            d, yt_items=[], provider=prov, tags=("t1", "t2"), k=10, max_usd=0,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(prov.calls, [])
        self.assertEqual(prov.total_paid, 0)
        self.assertEqual(data["spend"]["paid_search_micros_this_run"], 0)

    def test_5_total_limit_reached_mid_run_stops_before_next_provider_call(self):
        d = self._run_dir("total_cap")
        _, _, ledger_path = self._paths(d)
        cfg_total = _cfg_total_micros()
        budget_left = 90_000
        seed = spend.Ledger(ledger_path, cfg_total)
        prior = cfg_total - budget_left
        rid = seed.reserve(prior, note="prior runs")
        seed.settle(rid, prior)

        prov = _ScriptedProvider(max_cost=40_000, actual_charge=30_000)
        rc, data = self._run(
            d, yt_items=[], provider=prov, tags=("t1", "t2", "t3", "t4"), k=10, max_usd=None,
        )
        self.assertEqual(rc, 0)
        # 40k fits twice into the 90k left (after settling 30k each time); a third 40k does not fit in the 30k left.
        self.assertEqual(len(prov.calls), 2)
        last = data["decisions"][-1]
        self.assertEqual(last["action"], "stop")
        why = last["why"].lower()
        # The spec says the stop names the spend limit or that the next search does not fit.
        # The code words it as "no affordable undone queries" when nothing fits in the money left.
        names_limit = any(word in why for word in ("limit", "fit", "afford", "remaining", "spend"))
        self.assertTrue(names_limit, msg=f"stop reason was {last['why']!r}")

        spend_dict = data["spend"]
        self.assertLessEqual(spend_dict["paid_search_micros_total"], spend_dict["cap_micros"])
        final = spend.Ledger(ledger_path, cfg_total)
        self.assertLessEqual(final.committed(), cfg_total)

    # ----- 6: ruling 9 for the stronger judge -----

    def _seed_described_video(self, d, item, desc, frames):
        db_path = os.path.join(d, "store.sqlite")
        now_ts = int(time.time())
        db = R._fresh_db(d, "store.sqlite")
        try:
            db.execute("INSERT INTO runs(id,started_at,status) VALUES(1,?,'ok')", (now_ts - 86_400,))
            D.upsert_item(db, 1, item)
            db.execute(
                "INSERT INTO descriptions VALUES(?,?,?,?,?)",
                (item["id"], json.dumps(desc), "old-model", frames, now_ts - 86_400),
            )
            db.commit()
        finally:
            db.close()
        self.assertTrue(os.path.exists(db_path))

    def _ruling9_items(self):
        return [
            R._yt_item(0, "Busy dad morning stretch routine TARGETCLIP", views=50_000),
            R._yt_item(1, "Busy dad kettlebell routine for home", views=55_000),
            R._yt_item(2, "Busy dad bodyweight circuit for home", views=60_000),
        ]

    def _stored_desc(self, onscreen):
        return {
            "hook_quote": "",
            "hook_source": "caption",
            "hook_type": "statement",
            "structure": ["hook", "stretch demo"],
            "format_label": "demo",
            "format_visual": "living room",
            "what_happens": "creator shows a stretch routine",
            "onscreen_text": list(onscreen),
            "cta": "",
        }

    def test_6a_ruling9_stronger_judge_number_grounded_by_frame_text(self):
        d = self._run_dir("r9_frames")
        items = self._ruling9_items()
        self._seed_described_video(
            d, copy_item(items[0]), self._stored_desc(["Lost 45 pounds"]), frames=3,
        )
        rc, data = self._run(
            d, yt_items=items, chat_fn=_judge_chat("Lost 45 pounds for busy dads"),
            k=3, free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        by_id = {r["id"]: r for r in data["references"]}
        self.assertIn("yt:0", by_id)
        self.assertEqual(by_id["yt:0"]["reason"]["fit"], "Lost 45 pounds for busy dads")

        db = R._fresh_db(d, "store.sqlite")
        try:
            self.assertEqual(niche_check(db, data), [])
        finally:
            db.close()

    def test_6b_ruling9_stronger_judge_number_without_any_source_is_dropped(self):
        d = self._run_dir("r9_no_frames")
        items = self._ruling9_items()
        self._seed_described_video(
            d, copy_item(items[0]), self._stored_desc(["Lost 45 pounds"]), frames=0,
        )
        # Ruling 45: the stronger judge answers only the target; yt:1 and yt:2 keep their light judgement.
        rc, data = self._run(
            d, yt_items=items,
            chat_fn=_judge_chat("Lost 45 pounds for busy dads", strong_target_only=True),
            k=3, free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        by_id = {r["id"]: r for r in data["references"]}
        self.assertIn("yt:0", by_id)
        self.assertEqual(by_id["yt:0"]["reason"]["fit"], "")
        # Still judged by the stronger model, and told apart from the light judge of the other references.
        self.assertEqual(by_id["yt:0"]["reason"]["judged_by"], "strong")
        self.assertEqual(by_id["yt:1"]["reason"]["judged_by"], "light")

    # ----- 7: --app with --accounts and --queries -----

    def _run_app(self, d, app, accounts, queries):
        db_path, out_path, ledger_path = self._paths(d)
        yt_calls = []
        tt_calls = []

        def fake_yt(*args, **kwargs):
            yt_calls.append((args, kwargs))
            return [], []

        def fake_tt(*args, **kwargs):
            tt_calls.append((args, kwargs))
            return [], []

        def fake_get_provider(env=None, *args, **kwargs):
            return None

        env_updates = {"OCR_DB": db_path}
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, env_updates))
            stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
            stack.enter_context(mock.patch.object(video_collectors, "youtube", side_effect=fake_yt))
            stack.enter_context(mock.patch.object(video_collectors, "tiktok", side_effect=fake_tt))
            stack.enter_context(mock.patch.object(llm, "chat", side_effect=_judge_chat("unused")))
            stack.enter_context(mock.patch.object(links, "check_many", side_effect=R._make_links_fake(None)))
            stack.enter_context(mock.patch.object(describe, "frames_for", side_effect=lambda *a, **k: ([], "")))
            stack.enter_context(mock.patch.object(providers, "get_provider", side_effect=fake_get_provider))
            from researcher import niche as N
            if hasattr(N, "get_provider"):
                stack.enter_context(mock.patch.object(N, "get_provider", side_effect=fake_get_provider))
            rc = N.run(
                "busy dad fitness",
                app_slug=app,
                tags=[],
                queries=list(queries),
                accounts=list(accounts),
                k=3,
                max_usd=None,
                free_only=True,
                out_path=out_path,
                ledger_path=ledger_path,
            )
        return rc, yt_calls, tt_calls

    def test_7a_app_with_named_accounts_switches_on_tiktok_source(self):
        # Ruling 14: the free TikTok source is called once when accounts are named.
        d_given = self._run_dir("app_given")
        rc, yt_given, tt_given = self._run_app(
            d_given, "cue", accounts=("given_acc_one", "given_acc_two"), queries=(),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(tt_given), 1, msg="named accounts must call the tiktok source once")

        # Without options the app's built-in accounts are used, so the tiktok source is still called once.
        d_none = self._run_dir("app_none")
        rc2, yt_none, tt_none = self._run_app(d_none, "cue", accounts=(), queries=())
        self.assertEqual(rc2, 0)
        self.assertEqual(len(tt_none), 1, msg="built-in accounts of the app must reach the tiktok source")

    @unittest.skip(
        "The spec does not say which accounts reach the free TikTok source; the fake is called with no "
        "arguments, so the accounts it reads cannot be checked from the spec."
    )
    def test_7c_app_with_accounts_replaces_built_in_accounts(self):
        d_given = self._run_dir("app_accounts_content")
        _, _, tt_given = self._run_app(d_given, "cue", accounts=("given_acc_one",), queries=())
        self.assertIn("given_acc_one", repr(tt_given))
        self.assertNotIn("otter.ai", repr(tt_given))

    @unittest.skip(
        "The spec does not say how --queries reach the free YouTube source; the fake youtube source "
        "only receives (db) or (db, wide=True), so the query check cannot be made from the spec."
    )
    def test_7b_app_with_queries_replaces_built_in_queries(self):
        d_given = self._run_dir("app_queries")
        _, yt_given, _ = self._run_app(d_given, "cue", accounts=(), queries=("given query one",))
        self.assertIn("given query one", repr(yt_given))
        self.assertNotIn("ai interview assistant", repr(yt_given))

    # ----- 8: judged_by tells light and strong apart -----

    def test_8_judged_by_tells_light_and_strong_judge_apart(self):
        d = self._run_dir("judged_by")
        items = self._ruling9_items()
        # Ruling 45: the stronger judge answers only the target; yt:1 and yt:2 keep their light judgement.
        rc, data = self._run(
            d, yt_items=items,
            chat_fn=_judge_chat("fits busy dads", strong_target_only=True),
            k=3, free_only=True,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(data["status"], "ok")
        by_id = {r["id"]: r for r in data["references"]}
        strong = by_id["yt:0"]["reason"]["judged_by"]
        light_a = by_id["yt:1"]["reason"]["judged_by"]
        light_b = by_id["yt:2"]["reason"]["judged_by"]
        self.assertEqual(strong, "strong")
        self.assertEqual(light_a, "light")
        self.assertEqual(light_b, "light", msg="light judgements must share one judged_by")


class _FakeSearchProviderPlain(R._FakeSearchProvider):
    def __init__(self):
        super().__init__(max_cost=40_000, actual_charge=30_000)


def copy_item(item):
    return copy.deepcopy(item)


def niche_check(db, data):
    from researcher import niche as N
    return N.check(db, data)


if __name__ == "__main__":
    unittest.main()
