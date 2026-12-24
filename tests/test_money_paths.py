"""Tests for multi-process ledger exclusion, damaged ledger lines, ledger validation, social.jobs/collect, and providers.get_provider."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import atexit
import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from unittest import mock

_MOD_TMP = tempfile.mkdtemp(prefix="money_paths_")
atexit.register(shutil.rmtree, _MOD_TMP, True)
os.environ["OCR_DB"] = os.path.join(_MOD_TMP, "money_paths.sqlite")
ROOT = _safe_env.ROOT
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from researcher import account, db as D, spend  # noqa: E402
from researcher.collectors import social  # noqa: E402
from researcher.providers import SearchProvider, get_provider  # noqa: E402
try:
    from tests.test_account_ceiling import answer_limits
except ImportError:
    from test_account_ceiling import answer_limits

NL = chr(10)
TAB = chr(9)
BNL = bytes([10])
BCRLF = bytes([13, 10])


class _NoNetworkTestCase(unittest.TestCase):
    def setUp(self):
        super().setUp()

        def _block_network(*args, **kwargs):
            raise AssertionError("network connection is forbidden in tests")

        patcher = mock.patch.object(socket.socket, "connect", side_effect=_block_network)
        patcher.start()
        self.addCleanup(patcher.stop)


class _FakeHTTPResp:
    def __init__(self, payload_bytes, status=200):
        self._buf = io.BytesIO(payload_bytes)
        self.status = status

    def read(self):
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _discover_ledger_schema(tmp_dir, seq):
    """Write one real reserve + settle through Ledger API and inspect the actual JSON keys."""
    path = os.path.join(tmp_dir, f"schema_probe_{seq}.jsonl")
    led = spend.Ledger(path, 1_000_000)
    rid = led.reserve(12_345, note="schema-probe-note")
    led.settle(rid, 6_789)
    with open(path, "rb") as f:
        lines = f.read().splitlines(keepends=True)
    if len(lines) != 2:
        raise AssertionError(f"expected 2 JSONL lines from reserve+settle, got {len(lines)}")
    res_obj = json.loads(lines[0].decode("utf8"))
    set_obj = json.loads(lines[1].decode("utf8"))
    if not isinstance(res_obj, dict) or not isinstance(set_obj, dict):
        raise AssertionError("ledger lines must be JSON objects")

    id_key = next((k for k, v in res_obj.items() if v == rid), None)
    micros_key = next(
        (k for k, v in res_obj.items() if v == 12_345 and not isinstance(v, bool)),
        None,
    )
    op_key = None
    for cand in ("op", "action", "kind", "type", "event"):
        if cand in res_obj and cand in set_obj and res_obj[cand] != set_obj[cand]:
            op_key = cand
            break
    if op_key is None:
        for k, v in res_obj.items():
            if (
                k not in (id_key, micros_key)
                and isinstance(v, str)
                and isinstance(set_obj.get(k), str)
                and v != set_obj.get(k)
                and v != "schema-probe-note"
            ):
                op_key = k
                break

    note_key = next((k for k, v in res_obj.items() if v == "schema-probe-note"), None)
    if not id_key or not micros_key or not op_key:
        raise AssertionError(
            f"could not discover ledger schema keys from reserve={res_obj!r}, settle={set_obj!r}"
        )
    return {
        "id_key": id_key,
        "micros_key": micros_key,
        "op_key": op_key,
        "note_key": note_key,
        "reserve_obj": res_obj,
        "settle_obj": set_obj,
    }


class LedgerMultiProcessLockTests(_NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="mp_lock_")
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def _run_contending_processes(self, path, cap, m, n_procs, attempts_per_proc, tag):
        go_file = os.path.join(self._tmp, f"go_{tag}")
        script = """import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from researcher import spend
path = sys.argv[2]
cap = int(sys.argv[3])
m = int(sys.argv[4])
attempts = int(sys.argv[5])
proc_idx = int(sys.argv[6])
rdy = sys.argv[7]
go = sys.argv[8]
led = spend.Ledger(path, cap)
with open(rdy, 'w', encoding='utf8') as f:
    f.write('ready')
deadline = time.monotonic() + 20
while not os.path.exists(go) and time.monotonic() < deadline:
    time.sleep(0.001)
rids = []
refused = 0
for k in range(attempts):
    try:
        rid = led.reserve(m, note=f'p{proc_idx}_{k}')
        rids.append(rid)
    except spend.SpendLimit:
        refused += 1
print(json.dumps({'granted': len(rids), 'refused': refused, 'rids': rids}))
"""
        procs = []
        ready_files = []
        try:
            for i in range(n_procs):
                rdy = os.path.join(self._tmp, f"rdy_{tag}_{i}")
                ready_files.append(rdy)
                procs.append(subprocess.Popen(
                    [
                        sys.executable, "-c", script, ROOT,
                        path, str(cap), str(m), str(attempts_per_proc), str(i), rdy, go_file,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    env=_safe_env.subproc_env(),
                ))
            deadline = time.monotonic() + 15
            while not all(os.path.exists(r) for r in ready_files) and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertTrue(
                all(os.path.exists(r) for r in ready_files),
                msg="timed out waiting for worker processes to become ready",
            )
            with open(go_file, "w", encoding="utf8") as f:
                f.write("go")
            outputs = []
            for p in procs:
                out, err = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0, msg=f"worker failed (rc={p.returncode}): {err}")
                self.assertEqual(err.strip(), "", msg=f"unexpected worker stderr: {err}")
                outputs.append(json.loads(out.strip()))
            return outputs
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.wait()

    def test_multiprocess_many_small_reservations_under_cap(self):
        path = os.path.join(self._tmp, "contend_many.jsonl")
        m = 100
        cap = 1_550
        n_procs = 6
        attempts = 20
        expected_successes = cap // m
        expected_committed = expected_successes * m

        # Demand (6 * 20 * 100 = 12_000) is far above cap (1_550).
        outputs = self._run_contending_processes(path, cap, m, n_procs, attempts, "many")

        total_granted = sum(o["granted"] for o in outputs)
        all_rids = [rid for o in outputs for rid in o["rids"]]
        for o in outputs:
            self.assertEqual(o["granted"] + o["refused"], attempts)

        self.assertEqual(total_granted, expected_successes)
        self.assertEqual(len(all_rids), expected_successes)
        self.assertEqual(len(set(all_rids)), expected_successes)

        # Ledger file must stay intact and readable as JSON Lines
        with open(path, "rb") as f:
            raw = f.read()
        self.assertTrue(raw.endswith(BNL))
        lines = raw.splitlines()
        self.assertEqual(len(lines), expected_successes)
        for line in lines:
            parsed = json.loads(line.decode("utf8"))
            self.assertIsInstance(parsed, dict)

        fresh = spend.Ledger(path, cap)
        self.assertEqual(fresh.committed(), expected_committed)
        self.assertEqual(fresh.spent(), 0)
        self.assertEqual(fresh.remaining(), cap - expected_committed)
        with self.assertRaises(spend.SpendLimit):
            fresh.reserve(m, note="one_too_many")

    def test_two_processes_cannot_both_get_last_money(self):
        path = os.path.join(self._tmp, "last_money.jsonl")
        m = 100
        cap = 350
        # Pre-reserve 200 so only 150 remains: exactly one reservation of 100 fits.
        seed_led = spend.Ledger(path, cap)
        seed_led.reserve(200, note="seed")

        outputs = self._run_contending_processes(path, cap, m, n_procs=6, attempts_per_proc=3, tag="last")
        total_granted = sum(o["granted"] for o in outputs)
        self.assertEqual(total_granted, 1)

        fresh = spend.Ledger(path, cap)
        self.assertEqual(fresh.committed(), 300)
        self.assertEqual(fresh.remaining(), 50)


class LedgerDamagedLineTests(_NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="damaged_ledger_")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self._seq = 0
        self._schema = _discover_ledger_schema(self._tmp, 0)

    def _new_good_ledger(self, label):
        self._seq += 1
        path = os.path.join(self._tmp, f"{label}_{self._seq}.jsonl")
        led = spend.Ledger(path, 1_000_000)
        rid = led.reserve(12_345, note="good")
        with open(path, "rb") as f:
            raw = f.read()
        obj = json.loads(raw.decode("utf8"))
        return path, rid, raw, obj

    def _assert_gate_closed(self, path, rid, msg=""):
        led = spend.Ledger(path, 1_000_000)
        for name, fn in (
            ("reserve", lambda: led.reserve(100, note="after")),
            ("committed", lambda: led.committed()),
            ("spent", lambda: led.spent()),
            ("remaining", lambda: led.remaining()),
            ("settle", lambda: led.settle(rid, 100)),
        ):
            with self.assertRaises(spend.SpendLimit, msg=f"{msg}: {name}() did not fail closed"):
                fn()

    def _write_json_line(self, path, obj):
        with open(path, "wb") as f:
            f.write((json.dumps(obj) + NL).encode("utf8"))

    def test_missing_last_newline(self):
        path, rid, raw, _ = self._new_good_ledger("no_newline")
        self.assertTrue(raw.endswith(BNL))
        with open(path, "wb") as f:
            f.write(raw.rstrip(BCRLF))
        self._assert_gate_closed(path, rid, "missing last newline")

    def test_non_utf8_bytes(self):
        path, rid, raw, _ = self._new_good_ledger("non_utf8")
        # Keep trailing newline so only UTF-8 decoding is damaged
        damaged = raw[:-1] + bytes([0xFF, 0xFE, 10])
        with open(path, "wb") as f:
            f.write(damaged)
        self._assert_gate_closed(path, rid, "non-UTF-8 bytes")

    def test_line_that_is_not_json(self):
        for label, payload in (
            ("plain_text", b"not json at all" + BNL),
            ("truncated_json", b'{"op": "reserve"' + BNL),
        ):
            with self.subTest(case=label):
                path, rid, _, _ = self._new_good_ledger(label)
                with open(path, "wb") as f:
                    f.write(payload)
                self._assert_gate_closed(path, rid, label)

    def test_json_value_not_an_object(self):
        for label, payload in (
            ("array", b"[1, 2, 3]" + BNL),
            ("string", b'"hello"' + BNL),
            ("number", b"123" + BNL),
            ("null", b"null" + BNL),
            ("bool", b"true" + BNL),
        ):
            with self.subTest(case=label):
                path, rid, _, _ = self._new_good_ledger(f"non_obj_{label}")
                with open(path, "wb") as f:
                    f.write(payload)
                self._assert_gate_closed(path, rid, f"non-object JSON ({label})")

    def test_id_missing_empty_or_non_text(self):
        id_key = self._schema["id_key"]

        # Missing id
        with self.subTest(case="missing_id"):
            path, rid, _, obj = self._new_good_ledger("missing_id")
            del obj[id_key]
            self._write_json_line(path, obj)
            self._assert_gate_closed(path, rid, "missing id")

        # Empty id and non-text ids
        for label, bad_id in (
            ("empty_str", ""),
            ("int_id", 123),
            ("none_id", None),
            ("bool_id", True),
            ("list_id", ["r1"]),
            ("dict_id", {"id": "r1"}),
        ):
            with self.subTest(case=label):
                path, rid, _, obj = self._new_good_ledger(f"bad_id_{label}")
                obj[id_key] = bad_id
                self._write_json_line(path, obj)
                self._assert_gate_closed(path, rid, f"bad id ({label})")

    def test_micros_negative_float_bool_text_or_missing(self):
        micros_key = self._schema["micros_key"]

        # Missing micros
        with self.subTest(case="missing_micros"):
            path, rid, _, obj = self._new_good_ledger("missing_micros")
            del obj[micros_key]
            self._write_json_line(path, obj)
            self._assert_gate_closed(path, rid, "missing micros")

        for label, bad_micros in (
            ("negative_1", -1),
            ("negative_500", -500),
            ("float_frac", 10.5),
            ("float_whole", 10.0),
            ("bool_true", True),
            ("bool_false", False),
            ("text_num", "100"),
            ("text_zero", "0"),
        ):
            with self.subTest(case=label):
                path, rid, _, obj = self._new_good_ledger(f"bad_micros_{label}")
                obj[micros_key] = bad_micros
                self._write_json_line(path, obj)
                self._assert_gate_closed(path, rid, f"bad micros ({label})")

    def test_second_reserve_with_same_id(self):
        path, rid, raw, _ = self._new_good_ledger("dup_reserve")
        with open(path, "ab") as f:
            f.write(raw)
        self._assert_gate_closed(path, rid, "second reserve with same id")

    def test_settle_for_unknown_id(self):
        path, rid, raw, _ = self._new_good_ledger("settle_unknown")
        bad_settle = dict(self._schema["settle_obj"])
        bad_settle[self._schema["id_key"]] = "unknown-rid-never-reserved"
        with open(path, "wb") as f:
            f.write(raw)
            f.write((json.dumps(bad_settle) + NL).encode("utf8"))
        self._assert_gate_closed(path, rid, "settle for unknown id")

    def test_second_settle_for_same_id(self):
        self._seq += 1
        path = os.path.join(self._tmp, f"dup_settle_{self._seq}.jsonl")
        led = spend.Ledger(path, 1_000_000)
        rid = led.reserve(12_345, note="good")
        led.settle(rid, 5_000)
        with open(path, "rb") as f:
            lines = f.read().splitlines(keepends=True)
        self.assertEqual(len(lines), 2)
        with open(path, "ab") as f:
            f.write(lines[1])
        self._assert_gate_closed(path, rid, "second settle for same id")

    def test_unknown_operation(self):
        op_key = self._schema["op_key"]
        for bad_op in ("refund", "unknown_op", ""):
            with self.subTest(op=bad_op):
                path, rid, _, obj = self._new_good_ledger(f"bad_op_{bad_op or 'empty'}")
                obj[op_key] = bad_op
                self._write_json_line(path, obj)
                self._assert_gate_closed(path, rid, f"unknown op {bad_op!r}")


class LedgerPathAndValidationTests(_NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="ledger_val_")
        self.addCleanup(shutil.rmtree, self._tmp, True)

    def test_bare_filename_in_current_folder(self):
        orig_cwd = os.getcwd()
        os.chdir(self._tmp)
        try:
            led = spend.Ledger("bare_ledger.jsonl", 50_000)
            rid = led.reserve(1_000, note="cwd")
            led.settle(rid, 700)
            self.assertTrue(os.path.isfile(os.path.join(self._tmp, "bare_ledger.jsonl")))
            self.assertEqual(led.committed(), 700)
            self.assertEqual(led.spent(), 700)
            self.assertEqual(led.remaining(), 49_300)

            fresh = spend.Ledger("bare_ledger.jsonl", 50_000)
            self.assertEqual(fresh.committed(), 700)
            self.assertEqual(fresh.spent(), 700)
        finally:
            os.chdir(orig_cwd)

    def test_nonexistent_parent_folder(self):
        nested = os.path.join(self._tmp, "missing_a", "missing_b", "ledger.jsonl")
        self.assertFalse(os.path.exists(os.path.dirname(nested)))
        led = spend.Ledger(nested, 50_000)
        rid = led.reserve(2_000, note="nested")
        led.settle(rid, 1_500)
        self.assertTrue(os.path.isfile(nested))
        self.assertEqual(led.committed(), 1_500)
        self.assertEqual(led.spent(), 1_500)

    def test_negative_or_non_integer_cap_raises_value_error(self):
        path = os.path.join(self._tmp, "cap_check.jsonl")
        for bad_total in (-1, -100, 1.5, 100.0, "100", True, False, None):
            with self.subTest(total_cap=bad_total):
                with self.assertRaises(ValueError):
                    spend.Ledger(path, bad_total)
        for bad_run in (-1, -50, 1.5, 10.0, "100", True, False):
            with self.subTest(run_cap=bad_run):
                with self.assertRaises(ValueError):
                    spend.Ledger(path, 100_000, run_cap_micros=bad_run)

        # Zero caps are valid integers
        z_led = spend.Ledger(path, 0, run_cap_micros=0)
        self.assertEqual(z_led.remaining(), 0)

    def test_settle_empty_or_non_text_id_raises_value_error(self):
        path = os.path.join(self._tmp, "settle_id_val.jsonl")
        led = spend.Ledger(path, 50_000)
        rid = led.reserve(1_000, note="valid")
        for bad_id in ("", None, 123, 4.5, True, False, ["r1"], {"id": "r1"}):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValueError):
                    led.settle(bad_id, 500)
        # Ledger remains intact and valid reservation can still be settled
        self.assertEqual(led.committed(), 1_000)
        led.settle(rid, 600)
        self.assertEqual(led.committed(), 600)
        self.assertEqual(led.spent(), 600)

    def test_long_note_truncated_to_200_and_missing_note_is_fine(self):
        path = os.path.join(self._tmp, "notes.jsonl")
        led = spend.Ledger(path, 50_000)
        long_note = "N" * 500
        led.reserve(1_000, note=long_note)
        led.reserve(1_000)
        led.reserve(1_000, note="")

        with open(path, "r", encoding="utf8") as f:
            lines = [json.loads(ln) for ln in f.read().splitlines()]
        self.assertEqual(len(lines), 3)

        first = lines[0]
        note_candidates = [v for v in first.values() if isinstance(v, str) and v.startswith("NNN")]
        self.assertEqual(len(note_candidates), 1, msg=f"could not locate note field in {first!r}")
        self.assertEqual(len(note_candidates[0]), 200)
        self.assertEqual(note_candidates[0], "N" * 200)

        # A ledger line with the note key omitted altogether is still valid
        no_note_path = os.path.join(self._tmp, "no_note_key.jsonl")
        stripped = dict(first)
        for k in list(stripped.keys()):
            if stripped[k] == "N" * 200 or k == "note":
                del stripped[k]
        with open(no_note_path, "w", encoding="utf8") as f:
            f.write(json.dumps(stripped) + NL)
        fresh = spend.Ledger(no_note_path, 50_000)
        self.assertEqual(fresh.committed(), 1_000)
        self.assertEqual(fresh.spent(), 0)


class _ScriptedProvider(SearchProvider):
    """Fake SearchProvider for testing researcher.collectors.social.jobs and collect."""

    def __init__(
        self,
        platforms=("instagram", "tiktok"),
        costs=None,
        charges=None,
        outcomes=None,
    ):
        self.name = "fake"
        self.platforms = tuple(platforms)
        self._costs = dict(costs or {"instagram": 100_000, "tiktok": 200_000})
        self._charges = dict(charges or {})
        self._outcomes = dict(outcomes or {})
        self.calls = []

    def max_cost_micros(self, platform, limit):
        val = self._costs[platform]
        return val(limit) if callable(val) else int(val)

    def search(self, platform, tag, limit):
        self.calls.append((platform, tag, limit))
        key = (platform, tag)
        outcome = self._outcomes.get(key)
        if outcome is None:
            outcome = self._outcomes.get(tag)
        if isinstance(outcome, BaseException):
            raise outcome
        if callable(outcome):
            return outcome(platform, tag, limit)
        charge = self._charges.get(key, self._charges.get(platform, self.max_cost_micros(platform, limit)))
        if outcome is not None:
            return outcome, charge
        short = "ig" if platform == "instagram" else "tt"
        item = {
            "id": f"{short}:{tag}:1",
            "kind": "video",
            "platform": platform,
            "url": f"https://{platform}.example/{tag}/1",
            "title": f"{tag} clip",
            "text": f"{tag} clip",
            "author": f"auth_{tag}",
            "published_at": 1_759_000_000,
            "duration": 20.0,
            "extra": {},
            "metrics": {"views": 50_000, "likes": 1_000},
        }
        return [item], charge


def _make_social_cfg(
    apps,
    *,
    enabled=True,
    instagram_hashtags_per_app=2,
    tiktok_hashtags_per_app=1,
    limit=10,
    max_usd_per_run=5.0,
    max_usd_total=25.0,
    search_ttl_hours=24,
):
    return {
        "apps": apps,
        "social": {
            "enabled": enabled,
            "instagram_hashtags_per_app": instagram_hashtags_per_app,
            "tiktok_hashtags_per_app": tiktok_hashtags_per_app,
            "limit": limit,
            "max_usd_per_run": max_usd_per_run,
            "max_usd_total": max_usd_total,
            "search_ttl_hours": search_ttl_hours,
        },
    }


class SocialJobsAndCollectTests(_NoNetworkTestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="social_paths_")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self._seq = 0

    def _fresh_paths(self, label):
        self._seq += 1
        ledger = os.path.join(self._tmp, f"{label}_{self._seq}.jsonl")
        db_path = os.path.join(self._tmp, f"{label}_{self._seq}.sqlite")
        return ledger, db_path

    @contextlib.contextmanager
    def _patch_social(self, cfg, provider, ledger_path, db_path):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(social, "config", side_effect=lambda: cfg))
            stack.enter_context(mock.patch.object(social, "LEDGER_PATH", ledger_path))
            stack.enter_context(mock.patch.object(social, "get_provider", side_effect=lambda *a, **kw: provider))
            stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
            yield

    def test_jobs_round_robin_merge_precedence_counts_and_platforms(self):
        cfg = _make_social_cfg(
            apps={
                "zeta": {
                    "social_hashtags": ["shared", "z_second", "z_third"],
                    "youtube_hashtags": ["yt_ignored_z"],
                },
                "alpha": {
                    "youtube_hashtags": ["a_first", "shared", "a_third"],
                },
            },
            instagram_hashtags_per_app=2,
            tiktok_hashtags_per_app=1,
            max_usd_per_run=10.0,
        )
        prov = _ScriptedProvider(platforms=("instagram", "tiktok"))
        ledger, db_path = self._fresh_paths("jobs_rr")
        with self._patch_social(cfg, prov, ledger, db_path):
            todo, wanted = social.jobs(["zeta", "alpha"], prov)

        # Round 0: zeta's 1st (shared: ig, tt) and alpha's 1st (a_first: ig, tt)
        # Round 1: zeta's 2nd (z_second: ig only) and alpha's 2nd (shared: ig only, merged with zeta)
        # social_hashtags won over youtube_hashtags for zeta; alpha fell back to youtube_hashtags; 3rd tags unused.
        self.assertEqual(
            todo,
            [
                ("instagram", "shared", ["alpha", "zeta"]),
                ("tiktok", "shared", ["zeta"]),
                ("instagram", "a_first", ["alpha"]),
                ("tiktok", "a_first", ["alpha"]),
                ("instagram", "z_second", ["zeta"]),
            ],
        )
        self.assertEqual(wanted, 5)

        # Provider with only instagram skips tiktok completely
        prov_ig = _ScriptedProvider(platforms=("instagram",))
        with self._patch_social(cfg, prov_ig, ledger, db_path):
            todo_ig, wanted_ig = social.jobs(["zeta", "alpha"], prov_ig)
        self.assertEqual(
            todo_ig,
            [
                ("instagram", "shared", ["alpha", "zeta"]),
                ("instagram", "a_first", ["alpha"]),
                ("instagram", "z_second", ["zeta"]),
            ],
        )
        self.assertEqual(wanted_ig, 3)

        # Provider with no platforms skips everything
        prov_empty = _ScriptedProvider(platforms=())
        with self._patch_social(cfg, prov_empty, ledger, db_path):
            todo_empty, wanted_empty = social.jobs(["zeta", "alpha"], prov_empty)
        self.assertEqual(todo_empty, [])
        self.assertEqual(wanted_empty, 0)

    def test_jobs_budget_exact_limit_and_cheaper_later_fits(self):
        # instagram costs $0.40, tiktok costs $1.00
        apps = {"app1": {"social_hashtags": ["t1", "t2"]}}
        prov = _ScriptedProvider(
            platforms=("instagram", "tiktok"),
            costs={"instagram": 400_000, "tiktok": 1_000_000},
        )
        ledger, db_path = self._fresh_paths("jobs_budget")

        # Exact limit: $1.40 allows ig t1 ($0.40) + tt t1 ($1.00) = $1.40 exactly, skips t2
        cfg_exact = _make_social_cfg(
            apps, instagram_hashtags_per_app=2, tiktok_hashtags_per_app=2, max_usd_per_run=1.40,
        )
        with self._patch_social(cfg_exact, prov, ledger, db_path):
            todo_exact, wanted_exact = social.jobs(["app1"], prov)
        self.assertEqual(todo_exact, [("instagram", "t1", ["app1"]), ("tiktok", "t1", ["app1"])])
        self.assertEqual(wanted_exact, 4)

        # Cheaper later search fits: $0.80 allows ig t1 ($0.40), skips tt t1 ($1.00), then fits ig t2 ($0.40)
        cfg_skip = _make_social_cfg(
            apps, instagram_hashtags_per_app=2, tiktok_hashtags_per_app=2, max_usd_per_run=0.80,
        )
        with self._patch_social(cfg_skip, prov, ledger, db_path):
            todo_skip, wanted_skip = social.jobs(["app1"], prov)
        self.assertEqual(todo_skip, [("instagram", "t1", ["app1"]), ("instagram", "t2", ["app1"])])
        self.assertEqual(wanted_skip, 4)

    def test_collect_runtime_errors_with_clear_text(self):
        # 1. Disabled in config
        ledger, db_path = self._fresh_paths("disabled")
        prov = _ScriptedProvider()
        cfg_off = _make_social_cfg({"a": {"social_hashtags": ["t1"]}}, enabled=False)
        with self._patch_social(cfg_off, prov, ledger, db_path):
            with self.assertRaises(RuntimeError) as cm:
                social.collect(["a"])
        self.assertTrue(str(cm.exception).strip())
        self.assertEqual(prov.calls, [])

        # 2. No provider
        ledger, db_path = self._fresh_paths("no_prov")
        cfg_ok = _make_social_cfg({"a": {"social_hashtags": ["t1"]}}, enabled=True)
        with self._patch_social(cfg_ok, None, ledger, db_path):
            with self.assertRaises(RuntimeError) as cm:
                social.collect(["a"])
        self.assertTrue(str(cm.exception).strip())

        # 3. No hashtags
        ledger, db_path = self._fresh_paths("no_tags")
        prov = _ScriptedProvider()
        cfg_empty = _make_social_cfg({"a": {"social_hashtags": [], "youtube_hashtags": []}}, enabled=True)
        with self._patch_social(cfg_empty, prov, ledger, db_path):
            with self.assertRaises(RuntimeError) as cm:
                social.collect(["a"])
        self.assertTrue(str(cm.exception).strip())
        self.assertEqual(prov.calls, [])

        # 4. No items at all
        ledger, db_path = self._fresh_paths("no_items")
        prov_empty = _ScriptedProvider(
            platforms=("instagram",),
            outcomes={("instagram", "t1"): []},
        )
        cfg_one = _make_social_cfg(
            {"a": {"social_hashtags": ["t1"]}},
            instagram_hashtags_per_app=1,
            tiktok_hashtags_per_app=0,
        )
        with self._patch_social(cfg_one, prov_empty, ledger, db_path):
            with self.assertRaises(RuntimeError) as cm:
                social.collect(["a"])
        self.assertTrue(str(cm.exception).strip())

    def test_collect_not_charged_402_first_stops_all_later_is_only_fail(self):
        cfg = _make_social_cfg(
            {"a": {"social_hashtags": ["t1", "t2", "t3"]}},
            instagram_hashtags_per_app=3,
            tiktok_hashtags_per_app=0,
            max_usd_per_run=5.0,
            max_usd_total=25.0,
        )

        # First search raises NotCharged with HTTP 402 -> stops immediately after one call
        ledger1, db1 = self._fresh_paths("402_first")
        prov1 = _ScriptedProvider(
            platforms=("instagram",),
            costs={"instagram": 100_000},
            outcomes={("instagram", "t1"): spend.NotCharged("HTTP 402: insufficient balance")},
        )
        with self._patch_social(cfg, prov1, ledger1, db1):
            with self.assertRaises(RuntimeError) as cm:
                social.collect(["a"])
        self.assertIn("402", str(cm.exception))
        self.assertEqual(len(prov1.calls), 1)
        self.assertEqual(spend.Ledger(ledger1, 25_000_000).committed(), 0)

        # Later search (2nd) raises NotCharged with HTTP 402 -> only a fail, 1st and 3rd succeed
        ledger2, db2 = self._fresh_paths("402_later")
        prov2 = _ScriptedProvider(
            platforms=("instagram",),
            costs={"instagram": 100_000},
            outcomes={("instagram", "t2"): spend.NotCharged("HTTP 402: insufficient balance")},
        )
        with self._patch_social(cfg, prov2, ledger2, db2):
            items, fails = social.collect(["a"])
        self.assertEqual(len(prov2.calls), 3)
        self.assertEqual({it["id"] for it in items}, {"ig:t1:1", "ig:t3:1"})
        self.assertEqual(len(fails), 1)
        self.assertTrue("t2" in fails[0] or "402" in fails[0])
        self.assertEqual(spend.Ledger(ledger2, 25_000_000).committed(), 200_000)

    def test_collect_spend_limit_keeps_fetched_and_reports_every_remaining_search(self):
        # 4 searches scheduled by jobs() (max_usd_per_run=1.0), but max_usd_total=0.20 allows only 2
        cfg = _make_social_cfg(
            {"a": {"social_hashtags": ["t1", "t2", "t3", "t4"]}},
            instagram_hashtags_per_app=4,
            tiktok_hashtags_per_app=0,
            max_usd_per_run=1.0,
            max_usd_total=0.20,
        )
        ledger, db_path = self._fresh_paths("spend_limit")
        prov = _ScriptedProvider(platforms=("instagram",), costs={"instagram": 100_000})
        with self._patch_social(cfg, prov, ledger, db_path):
            items, fails = social.collect(["a"])

        self.assertEqual(len(prov.calls), 2)
        self.assertEqual({it["id"] for it in items}, {"ig:t1:1", "ig:t2:1"})
        self.assertEqual(spend.Ledger(ledger, 200_000).committed(), 200_000)
        joined_fails = NL.join(fails)
        self.assertGreaterEqual(len(fails), 2, msg=f"expected both remaining searches in fails, got {fails!r}")
        self.assertIn("t3", joined_fails)
        self.assertIn("t4", joined_fails)

    def test_collect_other_error_is_one_fail_and_rest_continues(self):
        cfg = _make_social_cfg(
            {"a": {"social_hashtags": ["t1", "t2", "t3"]}},
            instagram_hashtags_per_app=3,
            tiktok_hashtags_per_app=0,
            max_usd_per_run=5.0,
            max_usd_total=25.0,
        )
        ledger, db_path = self._fresh_paths("other_err")
        prov = _ScriptedProvider(
            platforms=("instagram",),
            costs={"instagram": 100_000},
            outcomes={("instagram", "t2"): OSError("connection reset by peer")},
        )
        with self._patch_social(cfg, prov, ledger, db_path):
            items, fails = social.collect(["a"])
        self.assertEqual(len(prov.calls), 3)
        self.assertEqual({it["id"] for it in items}, {"ig:t1:1", "ig:t3:1"})
        self.assertEqual(len(fails), 1)

        # Even if the first search raises a non-402 error, later searches still run
        ledger2, db2 = self._fresh_paths("other_err_first")
        prov2 = _ScriptedProvider(
            platforms=("instagram",),
            costs={"instagram": 100_000},
            outcomes={("instagram", "t1"): RuntimeError("HTTP 500 temporary fault")},
        )
        with self._patch_social(cfg, prov2, ledger2, db2):
            items2, fails2 = social.collect(["a"])
        self.assertEqual(len(prov2.calls), 3)
        self.assertEqual({it["id"] for it in items2}, {"ig:t2:1", "ig:t3:1"})
        self.assertEqual(len(fails2), 1)

    def test_collect_items_carry_all_requesting_app_niches(self):
        cfg = _make_social_cfg(
            {
                "zeta": {"social_hashtags": ["shared"]},
                "alpha": {"social_hashtags": ["shared"]},
            },
            instagram_hashtags_per_app=1,
            tiktok_hashtags_per_app=0,
        )
        ledger, db_path = self._fresh_paths("niches")
        prov = _ScriptedProvider(platforms=("instagram",), costs={"instagram": 50_000})
        with self._patch_social(cfg, prov, ledger, db_path):
            items, fails = social.collect(["zeta", "alpha"])
        self.assertEqual(fails, [])
        self.assertEqual(len(items), 1)
        self.assertEqual(sorted(items[0]["niches"]), ["alpha", "zeta"])

    def test_collect_ttl_within_pays_nothing_and_after_pays_again(self):
        cfg = _make_social_cfg(
            {"a": {"social_hashtags": ["t1"]}},
            instagram_hashtags_per_app=1,
            tiktok_hashtags_per_app=0,
            search_ttl_hours=2,
        )
        ledger, db_path = self._fresh_paths("ttl")
        prov = _ScriptedProvider(platforms=("instagram",), costs={"instagram": 50_000})
        t0 = 1_760_000_000

        with self._patch_social(cfg, prov, ledger, db_path):
            with mock.patch("time.time", return_value=float(t0)):
                items1, fails1 = social.collect(["a"])
            self.assertEqual(fails1, [])
            self.assertEqual(len(items1), 1)
            self.assertEqual(len(prov.calls), 1)
            self.assertEqual(spend.Ledger(ledger, 25_000_000).spent(), 50_000)

            # Within TTL (1 hour < 2 hours): cached, pays nothing
            with mock.patch("time.time", return_value=float(t0 + 3600)):
                items2, fails2 = social.collect(["a"])
            self.assertEqual(fails2, [])
            self.assertEqual(len(items2), 1)
            self.assertEqual(len(prov.calls), 1)
            self.assertEqual(spend.Ledger(ledger, 25_000_000).committed(), 50_000)
            self.assertEqual(spend.Ledger(ledger, 25_000_000).spent(), 50_000)

            # At/past TTL (2 hours >= 2 hours): expired, pays again
            with mock.patch("time.time", return_value=float(t0 + 7200)):
                items3, fails3 = social.collect(["a"])
            self.assertEqual(fails3, [])
            self.assertEqual(len(items3), 1)
            self.assertEqual(len(prov.calls), 2)
            self.assertEqual(spend.Ledger(ledger, 25_000_000).spent(), 100_000)

    def test_collect_names_searches_left_out_by_run_limit_in_fails(self):
        cfg = _make_social_cfg(
            {"a": {"social_hashtags": ["t1", "t2", "t3"]}},
            instagram_hashtags_per_app=3,
            tiktok_hashtags_per_app=0,
            max_usd_per_run=1.0,
            max_usd_total=25.0,
        )
        ledger, db_path = self._fresh_paths("run_limit_fails")
        # Each search costs $0.60 -> only t1 fits under $1.00; t2 and t3 are left out
        prov = _ScriptedProvider(platforms=("instagram",), costs={"instagram": 600_000})
        with self._patch_social(cfg, prov, ledger, db_path):
            items, fails = social.collect(["a"])
        self.assertEqual(len(prov.calls), 1)
        self.assertEqual({it["id"] for it in items}, {"ig:t1:1"})
        self.assertTrue(fails, msg="expected run-limit omissions to be reported in fails")
        joined = " ".join(fails).lower()
        self.assertTrue(
            any(tok in joined for tok in ("left out", "limit", "max_usd_per_run", "t2", "t3")),
            msg=f"expected run-limit omission notice in fails, got {fails!r}",
        )


class Ruling35CollectTests(_NoNetworkTestCase):
    """Ruling 35: refused searches in social.collect, the left-out line, and social.jobs with no provider."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.mkdtemp(prefix="ruling35_")
        self.addCleanup(shutil.rmtree, self._tmp, True)
        self._seq = 0

    def _fresh_paths(self, label):
        self._seq += 1
        ledger = os.path.join(self._tmp, f"{label}_{self._seq}.jsonl")
        db_path = os.path.join(self._tmp, f"{label}_{self._seq}.sqlite")
        return ledger, db_path

    @contextlib.contextmanager
    def _patch_social(self, cfg, provider, ledger_path, db_path):
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(social, "config", side_effect=lambda: cfg))
            stack.enter_context(mock.patch.object(social, "LEDGER_PATH", ledger_path))
            stack.enter_context(mock.patch.object(social, "get_provider", side_effect=lambda *a, **kw: provider))
            stack.enter_context(mock.patch.object(D, "DB_PATH", db_path))
            yield

    def _three_search_cfg(self, **overrides):
        opts = dict(
            instagram_hashtags_per_app=3,
            tiktok_hashtags_per_app=0,
            max_usd_per_run=5.0,
            max_usd_total=25.0,
        )
        opts.update(overrides)
        return _make_social_cfg({"a": {"social_hashtags": ["t1", "t2", "t3"]}}, **opts)

    def test_first_search_refused_401_402_403_503_raises_text_and_asks_once(self):
        cfg = self._three_search_cfg()
        for status in (401, 402, 403, 503):
            text = f"HTTP {status}: refused by the service"
            with self.subTest(status=status):
                ledger, db_path = self._fresh_paths(f"first_{status}")
                prov = _ScriptedProvider(
                    platforms=("instagram",),
                    costs={"instagram": 100_000},
                    outcomes={("instagram", "t1"): spend.NotCharged(text)},
                )
                with self._patch_social(cfg, prov, ledger, db_path):
                    with self.assertRaises(RuntimeError) as cm:
                        social.collect(["a"])
                self.assertIn(text, str(cm.exception))
                self.assertEqual(len(prov.calls), 1)

    def test_later_search_refused_401_402_403_503_is_only_a_fail_and_round_goes_on(self):
        cfg = self._three_search_cfg()
        for status in (401, 402, 403, 503):
            text = f"HTTP {status}: refused by the service"
            with self.subTest(status=status):
                ledger, db_path = self._fresh_paths(f"later_{status}")
                prov = _ScriptedProvider(
                    platforms=("instagram",),
                    costs={"instagram": 100_000},
                    outcomes={("instagram", "t2"): spend.NotCharged(text)},
                )
                with self._patch_social(cfg, prov, ledger, db_path):
                    items, fails = social.collect(["a"])
                self.assertEqual(len(prov.calls), 3)
                self.assertEqual({it["id"] for it in items}, {"ig:t1:1", "ig:t3:1"})
                self.assertTrue(any(text in f for f in fails), msg=f"expected {text!r} in fails, got {fails!r}")

    def test_first_search_not_charged_404_or_429_is_only_a_fail_and_round_goes_on(self):
        cfg = self._three_search_cfg()
        for status in (404, 429):
            text = f"HTTP {status}: not found or rate limited"
            with self.subTest(status=status):
                ledger, db_path = self._fresh_paths(f"first_other_{status}")
                prov = _ScriptedProvider(
                    platforms=("instagram",),
                    costs={"instagram": 100_000},
                    outcomes={("instagram", "t1"): spend.NotCharged(text)},
                )
                with self._patch_social(cfg, prov, ledger, db_path):
                    items, fails = social.collect(["a"])
                self.assertEqual(len(prov.calls), 3)
                self.assertEqual({it["id"] for it in items}, {"ig:t2:1", "ig:t3:1"})
                self.assertEqual(len(fails), 1)
                self.assertTrue(any(text in f for f in fails), msg=f"expected {text!r} in fails, got {fails!r}")

    def test_left_out_line_exact_text_and_count_and_absent_when_all_fit(self):
        # Each search costs $0.60 and max_usd_per_run is $1.00: only the first search fits.
        cases = [
            (["t1", "t2", "t3"], 2),
            (["t1", "t2", "t3", "t4"], 3),
        ]
        for tags, n_left_out in cases:
            with self.subTest(wanted=len(tags), left_out=n_left_out):
                cfg = _make_social_cfg(
                    {"a": {"social_hashtags": tags}},
                    instagram_hashtags_per_app=len(tags),
                    tiktok_hashtags_per_app=0,
                    max_usd_per_run=1.0,
                    max_usd_total=25.0,
                )
                ledger, db_path = self._fresh_paths(f"left_out_{len(tags)}")
                prov = _ScriptedProvider(platforms=("instagram",), costs={"instagram": 600_000})
                with self._patch_social(cfg, prov, ledger, db_path):
                    todo, wanted = social.jobs(["a"], prov)
                    items, fails = social.collect(["a"])
                self.assertEqual(wanted - len(todo), n_left_out)
                self.assertEqual(len(prov.calls), 1)
                self.assertEqual(
                    fails,
                    [f"{n_left_out} searches left out by the spend limit (social.max_usd_per_run)"],
                )

        # Everything fits: no left-out line at all.
        cfg_fit = _make_social_cfg(
            {"a": {"social_hashtags": ["t1", "t2"]}},
            instagram_hashtags_per_app=2,
            tiktok_hashtags_per_app=0,
            max_usd_per_run=5.0,
            max_usd_total=25.0,
        )
        ledger, db_path = self._fresh_paths("all_fit")
        prov_fit = _ScriptedProvider(platforms=("instagram",), costs={"instagram": 100_000})
        with self._patch_social(cfg_fit, prov_fit, ledger, db_path):
            items, fails = social.collect(["a"])
        self.assertEqual(len(prov_fit.calls), 2)
        self.assertFalse(any("left out" in f for f in fails), msg=f"unexpected left-out line in {fails!r}")
        self.assertEqual(fails, [])

    def test_jobs_without_provider_asks_get_provider_and_plans_with_its_cost(self):
        cfg = self._three_search_cfg(max_usd_per_run=1.0)
        ledger, db_path = self._fresh_paths("jobs_get_provider")

        # get_provider() gives a provider whose search costs $0.60: only one of three fits in $1.00.
        dear = _ScriptedProvider(platforms=("instagram",), costs={"instagram": 600_000})
        with self._patch_social(cfg, dear, ledger, db_path):
            with mock.patch.object(social, "get_provider", return_value=dear) as gp:
                todo, wanted = social.jobs(["a"])
        gp.assert_called()
        self.assertEqual(todo, [("instagram", "t1", ["a"])])
        self.assertEqual(wanted, 3)

        # A different get_provider() answer with a $0.10 search: all three fit, so the plan follows that provider.
        cheap = _ScriptedProvider(platforms=("instagram",), costs={"instagram": 100_000})
        with self._patch_social(cfg, cheap, ledger, db_path):
            with mock.patch.object(social, "get_provider", return_value=cheap) as gp2:
                todo2, wanted2 = social.jobs(["a"])
        gp2.assert_called()
        self.assertEqual(
            todo2,
            [("instagram", "t1", ["a"]), ("instagram", "t2", ["a"]), ("instagram", "t3", ["a"])],
        )
        self.assertEqual(wanted2, 3)


class ProviderSelectionAndBaseTests(_NoNetworkTestCase):
    def test_search_provider_any_case_and_surrounding_spaces(self):
        with mock.patch.object(account, "publik_key", return_value="pub_key_case_test"):
            for raw in ("  APIFY  ", TAB + "ApIfY" + NL, " apify "):
                with self.subTest(raw=raw):
                    p = get_provider({"SEARCH_PROVIDER": raw, "APIFY_TOKEN": "tok_case_1"})
                    self.assertIsInstance(p, SearchProvider)
                    self.assertEqual(p.name, "apify")

            for raw in ("  PUBLIK  ", TAB + "PuBlIk" + NL, " publik "):
                with self.subTest(raw=raw):
                    p = get_provider({"SEARCH_PROVIDER": raw, "PUBLIK_API_KEY": "pk_case_1"})
                    self.assertIsInstance(p, SearchProvider)
                    self.assertEqual(p.name, "publik")

            for raw in ("  NONE  ", TAB + "NoNe" + NL, " none "):
                with self.subTest(raw=raw):
                    self.assertIsNone(get_provider({"SEARCH_PROVIDER": raw, "APIFY_TOKEN": "tok_ignored"}))

            with self.assertRaises(ValueError):
                get_provider({"SEARCH_PROVIDER": "  unknown_prov  "})

    def test_none_wins_over_present_tokens_and_keys(self):
        with mock.patch.object(account, "publik_key", return_value="stored_pk_123"):
            env = {
                "SEARCH_PROVIDER": "none",
                "APIFY_TOKEN": "apify_tok_123",
                "SEARCH_API_KEY": "search_key_123",
                "PUBLIK_API_KEY": "env_pk_123",
            }
            self.assertIsNone(get_provider(env))
            env_upper = dict(env, SEARCH_PROVIDER="  NONE  ")
            self.assertIsNone(get_provider(env_upper))

    def test_apify_without_token_and_publik_without_key_are_runtime_errors(self):
        with mock.patch.object(account, "publik_key", return_value=None):
            with self.assertRaises(RuntimeError) as cm_a:
                get_provider({"SEARCH_PROVIDER": "apify"})
            self.assertTrue(str(cm_a.exception).strip())

            with self.assertRaises(RuntimeError) as cm_p:
                get_provider({"SEARCH_PROVIDER": "publik"})
            self.assertTrue(str(cm_p.exception).strip())

    def test_apify_token_wins_over_search_api_key(self):
        winner = "apify_winner_tok_111"
        loser = "search_loser_tok_222"
        for env in (
            {"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": winner, "SEARCH_API_KEY": loser},
            {"APIFY_TOKEN": winner, "SEARCH_API_KEY": loser},
        ):
            with self.subTest(explicit=("SEARCH_PROVIDER" in env)):
                with mock.patch.object(account, "publik_key", return_value=None):
                    prov = get_provider(env)
                self.assertEqual(prov.name, "apify")
                captured = []

                def fake_urlopen(req, *args, **kwargs):
                    captured.append(req)
                    return _FakeHTTPResp(b"[]")

                with mock.patch.object(urllib.request, "urlopen", side_effect=answer_limits(fake_urlopen)):
                    prov.search("instagram", "dadfit", 2)

                self.assertEqual(len(captured), 1)
                auth = captured[0].get_header("Authorization") or captured[0].headers.get("Authorization") or ""
                self.assertIn(winner, auth)
                self.assertNotIn(loser, auth)
                self.assertNotIn(loser, captured[0].full_url)

    def test_empty_or_blank_tokens_count_as_missing(self):
        with mock.patch.object(account, "publik_key", return_value=None):
            for env in (
                {"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": ""},
                {"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": "   " + TAB + NL + " "},
                {"SEARCH_PROVIDER": "apify", "SEARCH_API_KEY": ""},
                {"SEARCH_PROVIDER": "apify", "SEARCH_API_KEY": "   "},
                {"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": "  ", "SEARCH_API_KEY": TAB},
            ):
                with self.subTest(env=env):
                    with self.assertRaises(RuntimeError):
                        get_provider(env)

            # Blank APIFY_TOKEN falls back to valid SEARCH_API_KEY
            prov = get_provider({"SEARCH_PROVIDER": "apify", "APIFY_TOKEN": "   ", "SEARCH_API_KEY": "fallback_tok_77"})
            self.assertEqual(prov.name, "apify")
            captured = []
            with mock.patch.object(urllib.request, "urlopen", side_effect=answer_limits(lambda req, *a, **kw: (captured.append(req), _FakeHTTPResp(b"[]"))[1])):
                prov.search("instagram", "dadfit", 1)
            auth = captured[0].get_header("Authorization") or captured[0].headers.get("Authorization") or ""
            self.assertIn("fallback_tok_77", auth)

            # Auto-detect ignores blank tokens
            self.assertIsNone(get_provider({"APIFY_TOKEN": "", "SEARCH_API_KEY": "   "}))

        # Blank apify tokens with a publik key present fall back to publik
        with mock.patch.object(account, "publik_key", return_value="pub_fallback_ok"):
            p = get_provider({"APIFY_TOKEN": "   ", "SEARCH_API_KEY": ""})
            self.assertIsNotNone(p)
            self.assertEqual(p.name, "publik")

    def test_empty_publik_api_key_in_env_gives_no_publik_provider(self):
        # Even when account.publik_key() would return a stored key, an explicit empty/blank PUBLIK_API_KEY in env disables publik
        with mock.patch.object(account, "publik_key", return_value="stored_publik_key_999"):
            self.assertIsNone(get_provider({"PUBLIK_API_KEY": ""}))
            self.assertIsNone(get_provider({"PUBLIK_API_KEY": "   " + TAB + " "}))
            with self.assertRaises(RuntimeError):
                get_provider({"SEARCH_PROVIDER": "publik", "PUBLIK_API_KEY": ""})
            with self.assertRaises(RuntimeError):
                get_provider({"SEARCH_PROVIDER": "publik", "PUBLIK_API_KEY": "   "})
            # Contrast: when PUBLIK_API_KEY is absent from env, stored key is used
            p = get_provider({})
            self.assertIsNotNone(p)
            self.assertEqual(p.name, "publik")

    def test_base_class_methods_raise_not_implemented(self):
        base = SearchProvider()
        with self.assertRaises(NotImplementedError):
            base.max_cost_micros("instagram", 10)
        with self.assertRaises(NotImplementedError):
            base.search("instagram", "dadfit", 10)


if __name__ == "__main__":
    unittest.main()
