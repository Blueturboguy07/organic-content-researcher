"""Generated checks for the contrast and reply-cache invariants."""
import io
import json
import os
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from fractions import Fraction
from math import comb
from statistics import median
from threading import Barrier
from time import sleep
from unittest.mock import patch
from urllib.error import HTTPError

from hypothesis import example, given, settings, strategies as st

import tests._safe_env  # noqa: F401
from researcher import db, evaluate, format_contrast, llm


PROPERTY = settings(derandomize=True, deadline=None, max_examples=60)
HTTP_PROPERTY = settings(derandomize=True, deadline=None, max_examples=20)
FEATURES = (
    "hook_explicit_question",
    "proof_visual_demo_or_screen",
    "sequence_numbered_or_stepwise",
    "response_direct_cta",
)


def post(platform, author, index, views, **fields):
    return {"id": f"{platform}:{author}:{index}", "platform": platform,
            "author": author, "views": views, **fields}


def fisher_probability(a, b, c, d):
    """Enumerate the probability mass of every possible first row."""
    row_size = a + b
    yes, no = a + c, b + d
    denominator = comb(yes + no, row_size)
    probabilities = {
        count: Fraction(comb(yes, count) * comb(no, row_size - count), denominator)
        for count in range(max(0, row_size - no), min(yes, row_size) + 1)
    }
    return sum(p for p in probabilities.values() if p <= probabilities[a])


def teardown(prefix, i, features, *, parsed_ok=True):
    return {"id": f"{prefix}:{i}", "features": features, "parsed_ok": parsed_ok}


def http_reply(text, finish="stop"):
    response = io.BytesIO(json.dumps({
        "choices": [{"message": {"content": text}, "finish_reason": finish}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }).encode())
    response.headers = {}
    return response


@contextmanager
def fake_http(side_effect):
    llm.clear_cache()
    try:
        with patch.dict(os.environ, {"LLM_COMMAND": "", "LLM_API_KEY": "test-key"}), \
             patch.object(llm, "BASE", "https://first.invalid"), \
             patch.object(llm, "model_for", return_value="test-model"), \
             patch.object(llm, "CALL_COUNT", 0), \
             patch.object(llm, "CALL_BUDGET", None), \
             patch.object(llm, "USAGE", []), \
             patch.object(llm.urllib.request, "urlopen", side_effect=side_effect) as urlopen:
            yield urlopen
    finally:
        llm.clear_cache()


class ContrastInvariants(unittest.TestCase):
    @PROPERTY
    @given(scale=st.integers(1, 10000), cap=st.integers(1, 8), reverse=st.booleans())
    def test_CT1_cohorts(self, scale, cap, reverse):
        # Median 10 before scaling. At cap >= 5, both control endpoints must pair.
        groups = {
            ("tiktok", "shared"): [0, 1, 1, 2, 3, 4, 10, 10, 10, 18, 19, 50, 50, 60, 70, 80],
            ("instagram", "shared"): [10, 10, 10, 10, 10, 50],
            ("tiktok", "other"): [20, 20, 20, 20, 20, 100, 120],
            ("instagram", "small"): [0, 1, 1, 1, 1, 5],
        }
        items = [post(*account, i, v * scale)
                 for account, views in groups.items() for i, v in enumerate(views)]
        by_id = {item["id"]: item for item in items}
        if reverse:
            items.reverse()
        for k in (Fraction(5), Fraction(3, 2)):
            ratio_by_id = {}
            expected = Counter()
            for account, views in groups.items():
                positive = [v for v in views if v > 0]
                middle = median([Fraction(v) for v in positive])
                ratios = [v / middle for v in views]
                for i, ratio in enumerate(ratios):
                    ratio_by_id[post(*account, i, 0)["id"]] = ratio
                if len(positive) >= 6:
                    outliers = sum(x >= k for x in ratios)
                    controls = sum(Fraction(2, 5) <= x <= Fraction(9, 5) and x < k
                                   for x in ratios)
                    expected[account] = min(outliers, controls, cap)
            result = format_contrast.select_matched_cohorts(
                items, outlier_mult=float(k), min_posts_per_account=6,
                max_pairs_per_account=cap,
            )
            counts, used = Counter(), set()
            for pair in result["pairs"]:
                outlier = by_id[pair["outlier"]["id"]]
                control = by_id[pair["ordinary"]["id"]]
                account = (outlier["platform"], outlier["author"])
                self.assertEqual((control["platform"], control["author"]), account)
                outlier_ratio = ratio_by_id[outlier["id"]]
                control_ratio = ratio_by_id[control["id"]]
                self.assertGreaterEqual(outlier_ratio, k)
                self.assertTrue(Fraction(2, 5) <= control_ratio <= Fraction(9, 5)
                                and control_ratio < k, pair)
                for item in (outlier, control):
                    self.assertNotIn(item["id"], used)
                    used.add(item["id"])
                counts[account] += 1
            self.assertEqual(counts, expected, f"threshold={k}, cap={cap}")
            self.assertEqual(result["pairs_count"], sum(expected.values()))
            for cohort, member in (("outliers", "outlier"), ("ordinary", "ordinary")):
                self.assertCountEqual(
                    [item["id"] for item in result[cohort]],
                    [pair[member]["id"] for pair in result["pairs"]],
                )

    @PROPERTY
    @given(near=st.integers(1, 364), extra=st.integers(1, 365), reverse=st.booleans())
    def test_CT2_dates(self, near, extra, reverse):
        day = 86400
        published = 1_700_000_000
        outlier = post("tiktok", "creator", "outlier", 500, published_at=published)
        missing = post("tiktok", "creator", "missing", 100)
        for distances in ((near, near + extra), (near, 365 + extra),
                          (365 + extra, 366 + extra)):
            first = post("tiktok", "creator", "past", 100,
                         published_at=published - distances[0] * day)
            second = post("tiktok", "creator", "future", 100,
                          published_at=published + distances[1] * day)
            controls = [first, second, missing]
            if reverse:
                controls.reverse()
            nearest = min(zip((*distances, 365), (first, second, missing)),
                          key=lambda entry: entry[0])[1]
            result = format_contrast.select_matched_cohorts(
                [outlier, *controls], min_posts_per_account=4,
            )
            self.assertEqual([pair["ordinary"]["id"] for pair in result["pairs"]],
                             [nearest["id"]], f"dated distances={distances}, undated=365")

    @PROPERTY
    @given(secrets=st.lists(st.integers(10**10, 10**12), min_size=2, max_size=6, unique=True))
    def test_CT3_blind(self, secrets):
        items = [post("youtube", f"PrivateCreator{secret}", i, secret,
                      title=f"Public title {i}", text=f"Public caption {i}", duration=25)
                 for i, secret in enumerate(secrets)]
        prompt = format_contrast.teardown_prompt(items)
        redacted = [dict(item, author="", views=0) for item in items]
        self.assertEqual(prompt, format_contrast.teardown_prompt(redacted))
        for item in items:
            self.assertNotIn(item["author"], prompt)
            self.assertNotIn(str(item["views"]), prompt)
            self.assertIn(item["title"], prompt)

    @PROPERTY
    @given(table=st.tuples(*[st.integers(0, 90)] * 4))
    @example(table=(0, 0, 0, 0))
    @example(table=(0, 90, 90, 0))
    @example(table=(9, 1, 1, 9))
    def test_CT4_fisher(self, table):
        a, b, c, d = table
        expected = float(fisher_probability(a, b, c, d))
        for cells in (table, (c, d, a, b), (b, a, d, c), (d, c, b, a)):
            actual = format_contrast.fisher_exact_two_sided(*cells)
            self.assertGreater(actual, 0)
            self.assertLessEqual(actual, 1)
            self.assertAlmostEqual(actual / expected, 1.0, places=10, msg=str(cells))

    @PROPERTY
    @given(size=st.integers(10, 12), names=st.permutations(FEATURES))
    def test_CT5_labels(self, size, names):
        fixed, avoid, weak, rare = names
        counts = {fixed: (size, 0), avoid: (0, size), weak: (8, 2), rare: (1, 0)}
        outliers = [teardown("outlier", i, {f: i < n[0] for f, n in counts.items()})
                    for i in range(size)]
        ordinary = [teardown("ordinary", i, {f: i < n[1] for f, n in counts.items()})
                    for i in range(size)]
        ps = {}
        for feature in format_contrast.ALL_FEATURES:
            a, c = counts.get(feature, (0, 0))
            ps[feature] = fisher_probability(a, size - a, c, size - c)
        # BH: use each distinct cutoff and count hypotheses at or below it.
        ordered = sorted(ps.values())
        adjusted = [p * len(ordered) / rank for rank, p in enumerate(ordered, 1)]
        qs = {f: min(value for cutoff, value in zip(ordered, adjusted) if cutoff >= p)
              for f, p in ps.items()}
        self.assertLess(ps[weak], Fraction(1, 20))
        self.assertGreater(qs[weak], Fraction(1, 20))
        for alpha in (0.05, 1.0, 0.000073):
            result = format_contrast.compare_cohorts(outliers, ordinary, fdr_alpha=alpha)
            features = {row["feature"]: row for row in result["features"]}
            self.assertEqual(set(features), set(ps))
            for feature, row in features.items():
                q = float(qs[feature])
                a, c = counts.get(feature, (0, 0))
                expected = (q <= alpha and a > c, q <= alpha and a < c)
                label = row["epistemic_label"]
                self.assertEqual((label == "FIXED", label == "AVOID"), expected,
                                 f"{feature}: yes={a},{c}/{size}, expected q={q}, "
                                 f"actual q={row['fdr_q']}, alpha={alpha}, label={label}")
        for feature, row in features.items():
            self.assertAlmostEqual(row["fdr_q"], float(qs[feature]), places=12, msg=feature)

    @PROPERTY
    @given(out=st.lists(st.booleans(), min_size=1, max_size=15),
           ordinary=st.lists(st.booleans(), min_size=1, max_size=15),
           missing=st.integers(1, 5))
    def test_CT6_missing_is_not_no(self, out, ordinary, missing):
        def record(name, i, yes, parsed_ok):
            entry = teardown(name, i, dict.fromkeys(FEATURES, yes), parsed_ok=parsed_ok)
            entry["layers"] = {"hook": {"status": "seen" if yes else "none_found"}}
            return entry

        def cohort(name, flags):
            return [record(name, i, yes, True) for i, yes in enumerate(flags)]

        clean_outliers = cohort("outlier", out)
        clean_ordinary = cohort("ordinary", ordinary)
        missing_outliers = [record("outlier-missing", i, i % 2 == 0, False) for i in range(missing)]
        missing_ordinary = [record("ordinary-missing", i, i % 2 == 0, False) for i in range(missing)]
        clean = format_contrast.compare_cohorts(clean_outliers, clean_ordinary)
        result = format_contrast.compare_cohorts(missing_outliers + clean_outliers,
                                                  missing_ordinary + clean_ordinary)
        self.assertEqual(result["layer_presence"], clean["layer_presence"])
        clean_by_feature = {row["feature"]: row for row in clean["features"]}
        self.assertEqual((result["n_outliers"], result["n_ordinary"]), (len(out), len(ordinary)))
        for row in result["features"]:
            for name, flags in (("outliers", out), ("ordinary", ordinary)):
                yes = sum(flags) if row["feature"] in FEATURES else 0
                self.assertEqual((row[f"{name}_n"], row[f"{name}_yes"]), (len(flags), yes))
                rate_key = f"{name}_rate"
                self.assertEqual(row[rate_key], clean_by_feature[row["feature"]][rate_key])
                self.assertAlmostEqual(row[rate_key], yes / len(flags), delta=0.00005)

    @PROPERTY
    @given(values=st.permutations((True, False, "true", "false", 1, 0, None, [], {})),
           name=st.sampled_from(FEATURES))
    def test_CT7_strict_yes(self, values, name):
        items = [{"id": f"yt:{i}", "title": f"Clip {i}"} for i in range(len(values))]
        reply = json.dumps([
            {"v": i, "layers": {"hook": {"status": "seen", "seen": "Shows a stopwatch"}},
             "features": {name: value}}
            for i, value in enumerate(values, 1)
        ])
        parsed = format_contrast.parse_six_layer(reply, items)
        for item, value in zip(items, values):
            record = parsed[item["id"]]
            self.assertTrue(record["parsed_ok"])
            self.assertIs(record["features"][name], value is True, repr(value))


class ReplyCacheInvariants(unittest.TestCase):
    @HTTP_PROPERTY
    @given(suffix=st.integers(), workers=st.integers(2, 6),
           temperature=st.sampled_from((0.0, 0.1, 0.2)), max_tokens=st.integers(1, 4096))
    def test_LC1_same_question(self, suffix, workers, temperature, max_tokens):
        start = Barrier(workers)
        prompt = f"Question {suffix}"
        options = {"system": "Facts only", "max_tokens": max_tokens, "temperature": temperature}

        def request(*args, **kwargs):
            sleep(0.01)
            return http_reply("reply")

        def concurrent_chat(_):
            start.wait(timeout=5)
            return llm.chat("group", prompt, **options)

        with fake_http(request) as urlopen:
            with ThreadPoolExecutor(workers) as pool:
                self.assertEqual(list(pool.map(concurrent_chat, range(workers))), ["reply"] * workers)
            self.assertEqual(urlopen.call_count, 1)
            variations = [
                (prompt + "?", options),
                (prompt, dict(options, system="Use plain language")),
                (prompt, dict(options, temperature=0.0 if temperature else 0.2)),
                (prompt, dict(options, max_tokens=max_tokens + 1)),
            ]
            for count, (content, changed) in enumerate(variations, 2):
                llm.chat("group", content, **changed)
                llm.chat("group", content, **changed)
                self.assertEqual(urlopen.call_count, count, (content, changed))
            for count, (key, value) in enumerate(
                (("BASE", "https://second.invalid"), ("model_for", lambda _: "other-model")), 6
            ):
                with patch.object(llm, key, value):
                    llm.chat("group", prompt, **options)
                    llm.chat("group", prompt, **options)
                self.assertEqual(urlopen.call_count, count, key)
            llm.chat("group", prompt, **options)
            self.assertEqual(urlopen.call_count, 7)

    @HTTP_PROPERTY
    @given(order=st.permutations(("error", "empty", "length")), suffix=st.integers(),
           empty=st.sampled_from(("", " ", "\n\t")))
    def test_LC2_only_good_replies(self, order, suffix, empty):
        good = f"Good reply {suffix}"
        partial = f"Cut-off reply {suffix}"
        bad_replies = {
            "error": HTTPError("https://first.invalid", 400, "bad request", {}, io.BytesIO(b"bad")),
            "empty": http_reply(empty),
            "length": http_reply(partial, "length"),
        }
        with fake_http([*(bad_replies[kind] for kind in order), http_reply(good)]) as urlopen:
            for count, kind in enumerate(order, 1):
                if kind == "error":
                    with self.assertRaises(RuntimeError):
                        llm.chat("group", "Question", retries=1)
                else:
                    expected = empty if kind == "empty" else partial
                    self.assertEqual(llm.chat("group", "Question", retries=1), expected)
                self.assertEqual(urlopen.call_count, count, kind)
            for _ in range(2):
                self.assertEqual(llm.chat("group", "Question", retries=1), good)
            self.assertEqual(urlopen.call_count, 4)

    @HTTP_PROPERTY
    @given(relevance=st.integers(1, 5), suffix=st.integers())
    def test_LC3_a_retry_asks_again(self, relevance, suffix):
        reason = f"Relevant example {suffix}"
        valid = json.dumps([{"id": "T01", "relevance": relevance, "reason": reason, "angle": ""}])
        # A nonempty, complete reply is cacheable to chat but unreadable to evaluate.
        with closing(db.connect(":memory:")) as store, \
             fake_http([http_reply(f"Unreadable reply {suffix}"), http_reply(valid)]) as urlopen:
            store.execute("INSERT INTO runs(id,started_at,status) VALUES(1,0,'running')")
            store.execute(
                "INSERT INTO apps VALUES('cue','Cue','t','Cluely','AI',10,1.0,1.0,1,0,?,0,'u')",
                (json.dumps({"what": "w", "audience": "a"}),),
            )
            store.execute("INSERT INTO formats VALUES(1,'fmt:a','A','d','[]','[]',0.5)")
            store.commit()
            evaluate.run(store, 1)
            rows = store.execute(
                "SELECT target_id, relevance, reason FROM evals WHERE run_id=1"
            ).fetchall()
            self.assertEqual((urlopen.call_count, [tuple(row) for row in rows]),
                             (2, [("fmt:a", relevance, reason)]))
