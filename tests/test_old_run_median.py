"""Ruling 39: old runs without `baseline_median` read the median from the `outlier_basis` text.

Written from docs/DECISION_LAYER.md (rulings 38, 39, 40, 44, 46) only. Each test stores a niche run with the fakes
of tests/test_niche_strong.py and tests/test_niche_behaviour.py, takes `baseline_median` out of the stored score
parts, writes the wording into `outlier_basis`, runs `niche --recompute` and checks the result.

Hand values: every Short here has views 50,000 and baseline_n 8 (the stored parts), and a judgement of relevance 5
with sure 0.9. Then confidence = 0.5 * 8/12 + 0.2 * min(1, log10(50001) / 6) + 0.3 * 0.9
= 0.333333 + 0.156633 + 0.27 = 0.759966, rounded 0.76, level "high" (ruling 38: 0.75 and up). With a capped
median the value is 0.74, level "medium".
"""
try:
    from tests import _safe_env  # noqa: F401
except ImportError:
    import _safe_env  # noqa: F401

import json
import sqlite3
import unittest

try:
    from tests import test_niche_behaviour as B
except ImportError:
    import test_niche_behaviour as B
try:
    from tests import test_rulings as R
    from tests import test_niche_strong as S
except ImportError:
    import test_rulings as R
    import test_niche_strong as S

from researcher import niche  # noqa: E402

UNCAPPED = 0.76
CAPPED = 0.74


def _wording_a(median):
    """Ruling 39 wording A: the median of the channel's last 30 Shorts, rounded."""
    return f"views / median views of the channel's last 30 Shorts ({median}, rounded)"


def _wording_b(median):
    """Ruling 39 wording B: the floor of 100, with the count 21 and the 100 in the text."""
    return f"views / 100, because the median of the channel's last 21 Shorts is only {median} (rounded)"


class OldRunMedianTests(B._Base):
    def _old_run(self, d):
        """A stored niche run: 5 strong Shorts (relevance 5) and 2 loose ones (relevance 3), k = 4."""
        rc, _ = self._run_items(d, B._strong_and_loose(), k=4)
        self.assertEqual(rc, 0)
        return self._run_id(d)

    def _age(self, d, run_id, basis, keep_median=False, drop_count=False):
        """Make the run old: drop `baseline_median` from the stored score parts (unless keep_median), drop the
        stored `baseline_n` count too when drop_count, and write `basis` into `outlier_basis` of every scored
        video."""
        con = sqlite3.connect(self._paths(d)[0])
        try:
            rows = con.execute("SELECT item_id, parts FROM scores WHERE run_id=?", (run_id,)).fetchall()
            self.assertTrue(rows, msg="the run must have scores")
            for item_id, parts_text in rows:
                parts = json.loads(parts_text)
                if not keep_median:
                    parts.pop("baseline_median", None)
                if drop_count:
                    parts.pop("baseline_n", None)
                parts["outlier_basis"] = basis
                con.execute(
                    "UPDATE scores SET parts=? WHERE run_id=? AND item_id=?",
                    (json.dumps(parts), run_id, item_id),
                )
            con.commit()
        finally:
            con.close()

    def _recompute_run(self, d, run_id, out_name):
        rc, data, out, err = self._recompute(d, extra_argv=[str(run_id)], out_name=out_name)
        self.assertEqual(rc, 0, msg=err)
        self.assertIsNotNone(data)
        return data

    def _all_entries(self, data):
        return list(data["references"]) + list(data["loosely_related"])

    # ----- 1: wording A with 6650 -----

    def test_1_wording_a_6650_is_the_median_and_confidence_is_the_plain_formula(self):
        d = self._run_dir("wording_a_6650")
        run_id = OldRunMedianTests._old_run(self, d)
        self._age(d, run_id, _wording_a(6650))
        data = self._recompute_run(d, run_id, "a6650.json")
        self.assertEqual(data["status"], "ok")
        self.assertEqual(len(data["references"]), 4)
        for e in self._all_entries(data):
            self.assertEqual(e["numbers"]["baseline_median"], 6650, msg=e["id"])
            self.assertEqual(e["numbers"]["outlier_basis"], _wording_a(6650))
        for e in data["references"]:
            # Hand value 0.759966, rounded 0.76, not capped (6650 >= 500). No median reason in limited_by.
            self.assertEqual(e["confidence"]["value"], UNCAPPED, msg=e["id"])
            self.assertEqual(e["confidence"]["level"], "high", msg=e["id"])
            self.assertEqual(e["confidence"]["limited_by"], [], msg=e["id"])
        for e in data["loosely_related"]:
            # Relevance 3 is the only reason; the median does not add one.
            self.assertEqual(e["confidence"]["limited_by"], ["relevance 3 is only loosely related"], msg=e["id"])
        self.assertEqual(self._check(d, data), [])

    # ----- 2: wording A with 499 and 500 -----

    def test_2a_wording_a_499_caps_at_074_and_names_499(self):
        d = self._run_dir("wording_a_499")
        run_id = OldRunMedianTests._old_run(self, d)
        self._age(d, run_id, _wording_a(499))
        data = self._recompute_run(d, run_id, "a499.json")
        self.assertEqual(len(data["references"]), 4)
        for e in data["references"]:
            self.assertEqual(e["numbers"]["baseline_median"], 499, msg=e["id"])
            self.assertEqual(e["confidence"]["value"], CAPPED, msg=e["id"])
            self.assertEqual(e["confidence"]["level"], "medium", msg=e["id"])
            self.assertEqual(e["confidence"]["limited_by"], ["channel median 499 is below 500 views"], msg=e["id"])
        self.assertEqual(self._check(d, data), [])

    def test_2b_wording_a_500_is_not_capped(self):
        d = self._run_dir("wording_a_500")
        run_id = OldRunMedianTests._old_run(self, d)
        self._age(d, run_id, _wording_a(500))
        data = self._recompute_run(d, run_id, "a500.json")
        self.assertEqual(len(data["references"]), 4)
        for e in data["references"]:
            self.assertEqual(e["numbers"]["baseline_median"], 500, msg=e["id"])
            self.assertEqual(e["confidence"]["value"], UNCAPPED, msg=e["id"])
            self.assertEqual(e["confidence"]["level"], "high", msg=e["id"])
            self.assertEqual(e["confidence"]["limited_by"], [], msg=e["id"])
        self.assertEqual(self._check(d, data), [])

    # ----- 3: wording B with 81 -----

    def test_3_wording_b_81_is_the_median_not_21_or_100(self):
        d = self._run_dir("wording_b_81")
        run_id = OldRunMedianTests._old_run(self, d)
        self._age(d, run_id, _wording_b(81))
        data = self._recompute_run(d, run_id, "b81.json")
        self.assertEqual(len(data["references"]), 4)
        for e in data["references"]:
            self.assertEqual(e["numbers"]["baseline_median"], 81, msg=e["id"])
            self.assertEqual(e["numbers"]["outlier_basis"], _wording_b(81))
            self.assertEqual(e["confidence"]["value"], CAPPED, msg=e["id"])
            self.assertEqual(e["confidence"]["level"], "medium", msg=e["id"])
            self.assertEqual(e["confidence"]["limited_by"], ["channel median 81 is below 500 views"], msg=e["id"])
        self.assertEqual(self._check(d, data), [])

    # ----- 4: no readable median, and a stored median that wins -----

    def test_4a_text_without_a_readable_median_gives_none_capped_and_unknown(self):
        d = self._run_dir("no_readable_median")
        run_id = OldRunMedianTests._old_run(self, d)
        # The count 30 is not a median and the text has no number after "is" or in brackets.
        self._age(d, run_id, "views / median views of the channel's last 30 Shorts (not known)")
        data = self._recompute_run(d, run_id, "unreadable.json")
        self.assertEqual(len(data["references"]), 4)
        for e in self._all_entries(data):
            self.assertIsNone(e["numbers"]["baseline_median"], msg=e["id"])
        for e in data["references"]:
            self.assertEqual(e["confidence"]["value"], CAPPED, msg=e["id"])
            self.assertEqual(e["confidence"]["level"], "medium", msg=e["id"])
            self.assertEqual(e["confidence"]["limited_by"], ["channel median unknown"], msg=e["id"])
        self.assertEqual(self._check(d, data), [])

    def test_4b_stored_baseline_median_wins_over_a_different_number_in_the_text(self):
        d = self._run_dir("stored_wins")
        run_id = OldRunMedianTests._old_run(self, d)
        # The run stored baseline_median 10000 (the channel median of the fake Shorts). The text says 6650.
        con = sqlite3.connect(self._paths(d)[0])
        try:
            stored = json.loads(
                con.execute("SELECT parts FROM scores WHERE run_id=? LIMIT 1", (run_id,)).fetchone()[0]
            )
        finally:
            con.close()
        self.assertEqual(stored["baseline_median"], 10000)
        self._age(d, run_id, _wording_a(6650), keep_median=True)
        data = self._recompute_run(d, run_id, "stored_wins.json")
        self.assertEqual(len(data["references"]), 4)
        for e in self._all_entries(data):
            self.assertEqual(e["numbers"]["baseline_median"], 10000, msg=e["id"])
        for e in data["references"]:
            self.assertEqual(e["confidence"]["value"], UNCAPPED, msg=e["id"])
            self.assertEqual(e["confidence"]["level"], "high", msg=e["id"])
            self.assertEqual(e["confidence"]["limited_by"], [], msg=e["id"])
        for e in data["loosely_related"]:
            self.assertEqual(e["confidence"]["limited_by"], ["relevance 3 is only loosely related"], msg=e["id"])
        self.assertEqual(self._check(d, data), [])


ACCOUNTS = ("acc_a", "acc_b", "acc_c")


def _tiktok_wording_a(median):
    """TikTok wording A as stored: the median of 8 other videos of the account, no "rounded"."""
    return f"views / median views of 8 other videos of the account ({median})"


def _tiktok_wording_b(median):
    """TikTok wording B as stored: the floor of 100 with the median of 8 other videos of the account."""
    return f"views / 100, because the median of 8 other videos of the account is only {median}"


class OldRunTikTokAndCountTests(B._Base):
    """TikTok wordings A and B, and the count of videos in YouTube wordings A (30) and B (21) when the stored
    `baseline_n` is absent (ruling 39: the text is the only source)."""

    def _tt_run(self, d):
        """Three accounts, each with one Short of 160,000 views and 8 others of 1,000 views. The stored
        outlier is 160 and baseline_n is 8; the three 160,000 videos are the strong references (judged 5)."""
        items = []
        for acc in ACCOUNTS:
            items.append(R._tt_item(f"{acc}_0", f"Busy dad routine fivemk {acc}", author=acc, views=160000))
            items += [
                R._tt_item(f"{acc}_{i}", f"Busy dad routine onemk {acc} {i}", author=acc, views=1000)
                for i in range(1, 9)
            ]
        yt = S.make_yt([], precise=[], wide_original=[])
        rc, _data = self._run(d, tt_items=items, yt_fn=yt, chat_fn=B._chat(), k=4, accounts=ACCOUNTS)
        self.assertEqual(rc, 0)
        return self._run_id(d)

    def _tt_check(self, d, run_id, out_name, median, value, level, limited):
        data = OldRunMedianTests._recompute_run(self, d, run_id, out_name)
        self.assertEqual(
            sorted(r["id"] for r in data["references"]),
            sorted(f"tt:{acc}_0" for acc in ACCOUNTS),
            msg=data["why"],
        )
        for r in data["references"]:
            self.assertEqual(r["numbers"]["baseline_median"], median, msg=r["id"])
            self.assertEqual(r["numbers"]["baseline_n"], 8, msg=r["id"])
            self.assertEqual(r["confidence"]["value"], value, msg=r["id"])
            self.assertEqual(r["confidence"]["level"], level, msg=r["id"])
            self.assertEqual(r["confidence"]["limited_by"], limited, msg=r["id"])
        self.assertEqual(self._check(d, data), [])

    def _tt_age(self, d, run_id, basis, drop_count):
        OldRunMedianTests._age(self, d, run_id, basis, drop_count=drop_count)

    # ----- 6: TikTok wording A and B, with the stored count and with the count only in the text -----

    def test_6a_tiktok_wording_a_6650_stored_count(self):
        d = self._run_dir("tt_a_6650")
        run_id = self._tt_run(d)
        self._tt_age(d, run_id, _tiktok_wording_a(6650), drop_count=False)
        # Hand value for relevance 5, sure 0.9, baseline_n 8, views 160,000: 0.776804, rounded 0.777, high.
        self._tt_check(d, run_id, "tt_a.json", 6650, 0.777, "high", [])

    def test_6b_tiktok_wording_b_81_is_capped(self):
        d = self._run_dir("tt_b_81")
        run_id = self._tt_run(d)
        self._tt_age(d, run_id, _tiktok_wording_b(81), drop_count=False)
        self._tt_check(d, run_id, "tt_b.json", 81, 0.74, "medium", ["channel median 81 is below 500 views"])

    def test_6c_tiktok_count_only_in_the_text_is_8_for_both_wordings(self):
        for label, basis, median, value, level, limited in (
            ("a", _tiktok_wording_a(6650), 6650, 0.777, "high", []),
            ("b", _tiktok_wording_b(81), 81, 0.74, "medium", ["channel median 81 is below 500 views"]),
        ):
            with self.subTest(wording=label):
                d = self._run_dir(f"tt_count_{label}")
                run_id = self._tt_run(d)
                self._tt_age(d, run_id, basis, drop_count=True)
                self._tt_check(d, run_id, f"tt_count_{label}.json", median, value, level, limited)

    def _drop_stored_channel_count(self, d):
        """The YouTube items keep the channel's video count in items.extra (channel_count). Remove it so that the
        count can only come from the outlier_basis text."""
        con = sqlite3.connect(self._paths(d)[0])
        try:
            rows = con.execute("SELECT id, extra FROM items").fetchall()
            for item_id, extra_text in rows:
                extra = json.loads(extra_text or "{}")
                if "channel_count" in extra:
                    extra.pop("channel_count")
                    con.execute("UPDATE items SET extra=? WHERE id=?", (json.dumps(extra), item_id))
            con.commit()
        finally:
            con.close()

    # ----- 7: YouTube count from the text when no stored count -----

    def test_7a_youtube_wording_a_count_30_from_the_text(self):
        d = self._run_dir("yt_count_30")
        run_id = OldRunMedianTests._old_run(self, d)
        OldRunMedianTests._age(self, d, run_id, _wording_a(6650), drop_count=True)
        self._drop_stored_channel_count(d)
        data = OldRunMedianTests._recompute_run(self, d, run_id, "yt_count_30.json")
        self.assertEqual(len(data["references"]), 4)
        for r in data["references"]:
            self.assertEqual(r["numbers"]["baseline_n"], 30, msg=r["id"])
            self.assertEqual(r["numbers"]["baseline_median"], 6650, msg=r["id"])
            # Hand value: 0.5 * 30/34 + 0.2 * 0.783166 + 0.27 = 0.867809, rounded 0.868, high, not capped.
            self.assertEqual(r["confidence"]["value"], 0.868, msg=r["id"])
            self.assertEqual(r["confidence"]["level"], "high", msg=r["id"])
            self.assertEqual(r["confidence"]["limited_by"], [], msg=r["id"])
        self.assertEqual(self._check(d, data), [])

    def test_7b_youtube_wording_b_count_21_from_the_text(self):
        d = self._run_dir("yt_count_21")
        run_id = OldRunMedianTests._old_run(self, d)
        OldRunMedianTests._age(self, d, run_id, _wording_b(81), drop_count=True)
        self._drop_stored_channel_count(d)
        data = OldRunMedianTests._recompute_run(self, d, run_id, "yt_count_21.json")
        self.assertEqual(len(data["references"]), 4)
        for r in data["references"]:
            self.assertEqual(r["numbers"]["baseline_n"], 21, msg=r["id"])
            self.assertEqual(r["numbers"]["baseline_median"], 81, msg=r["id"])
            self.assertEqual(r["confidence"]["value"], 0.74, msg=r["id"])
            self.assertEqual(r["confidence"]["level"], "medium", msg=r["id"])
            self.assertEqual(r["confidence"]["limited_by"], ["channel median 81 is below 500 views"], msg=r["id"])
        self.assertEqual(self._check(d, data), [])


if __name__ == "__main__":
    unittest.main()
