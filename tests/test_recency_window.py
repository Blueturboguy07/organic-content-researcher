"""Recency rules RC1 to RC3 and RC5 of docs/INVARIANTS.md: 14 days by default, never more than 21, unknown is not recent."""
try:
    from tests import _safe_env
except ImportError:
    import _safe_env

import contextlib
import datetime
import inspect
import io
import json
import math
import os
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock

if _safe_env.ROOT not in sys.path:
    sys.path.insert(0, _safe_env.ROOT)

from hypothesis import given, settings, strategies as st  # noqa: E402
from researcher import (__main__ as main, db as D, discover, edit_cli, edit_probe, edit_styles, formats, niche,  # noqa: E402
                        recency, refresh)
from researcher.collectors import video  # noqa: E402
from researcher.providers import apify, instagram_public  # noqa: E402

PURE = settings(derandomize=True, deadline=None, max_examples=200)
LISTS = settings(derandomize=True, deadline=None, max_examples=80)
DAY = 86400


def utc(y, m, d, hour=12):
    return int(datetime.datetime(y, m, d, hour, tzinfo=datetime.timezone.utc).timestamp())


NOW = utc(2026, 12, 22)
TITLES = ("3 mistakes killing your savings", "How to set up a home studio tutorial")


STORE = settings(derandomize=True, deadline=None, max_examples=10)


def film(iid, author, published_at, views=200_000, title=TITLES[0]):
    """A video with everything the format and the edit engine ask for."""
    return {
        "id": iid, "platform": "tiktok", "url": f"https://www.tiktok.com/@{author}/video/{iid}", "author": author,
        "title": title, "text": "", "visual": "talking head", "views": views, "author_followers": 10_000,
        "published_at": published_at, "duration": 30.0, "numbers": {"views": views},
        "desc": {"visual": "talking head", "is_original_creator": True, "_frames": 6,
                 "edit": {"caption_style": "word_by_word", "hook_edit": "result_first", "overlays": [], "setting": "desk"}},
        "edit_signals": {"duration_seconds": 30, "has_audio": True, "cut_count": 14, "cuts_in_first_3s": 2,
                         "avg_shot_seconds": 2.0, "first_cut_seconds": 1.0, "loudness_lufs": -14, "silence_ratio": 0.02},
    }


def shown_ids(items, now, days):
    """{surface: ids} for each function that shows videos. days=None means that the caller says nothing."""
    kw = {} if days is None else {"max_age_days": days}
    doc = edit_styles.build(items, now_ts=now, **kw)
    match = edit_styles.match(doc, footage="talking_head_selfie", now_ts=now)
    return {
        "formats": [e["id"] for f in formats.discover_formats(items, now_ts=now, **kw)["formats"] for e in f["examples"]],
        "build": [r["id"] for r in doc["references"]],
        "match": [r["id"] for m in match["matches"] for r in m["references"]],
        "recent": [r["id"] for r in refresh.recent_videos(items, now_ts=now, **kw)["references"]],
    }


class RecencyRules(unittest.TestCase):
    @PURE
    @given(d=st.one_of(st.none(), st.integers(1, 5000), st.floats(min_value=0, exclude_min=True, allow_infinity=False),
                       st.sampled_from((13.99, 14, 20.99, 21, 21.01, 1e300))))
    def test_RC1_window(self, d):
        got = recency.clamp_max_age(d)
        self.assertEqual(got, 14 if d is None else d if d < 21 else 21)

    @PURE
    @given(d=st.one_of(st.integers(max_value=0), st.floats(max_value=0), st.booleans(), st.text(max_size=4),
                       st.sampled_from((math.nan, math.inf, -math.inf, "14", [14], {}, b"7"))))
    def test_RC1_not_a_window(self, d):
        with self.assertRaises(ValueError):
            recency.clamp_max_age(d)

    @PURE
    @given(t=st.one_of(st.none(), st.integers(max_value=0), st.floats(max_value=0),
                       st.sampled_from((math.nan, math.inf, -math.inf))), days=st.floats(0.1, 21))
    def test_RC2_unknown_is_not_recent(self, t, days):
        self.assertFalse(recency.is_recent(t, NOW))
        self.assertFalse(recency.is_recent(t, NOW, days))
        item = film("x", "a", t)
        for name, ids in shown_ids([item, film("y", "b", t), film("z", "c", t)], NOW, None).items():
            self.assertEqual(ids, [], name)

    @LISTS
    @given(data=st.data(), days=st.one_of(st.none(), st.sampled_from((3, 7, 14, 21, 30, 60, 365)), st.floats(0.5, 90)),
           wait=st.floats(0, 25))
    def test_RC3_nothing_old_is_shown(self, data, days, wait):
        ages = data.draw(st.lists(st.one_of(st.none(), st.sampled_from((0, 13.9, 14.1, 20.9, 21.1, 22)), st.floats(0, 40)),
                                  max_size=14))
        items = [film(f"v{i}", f"c{i % 5}", None if a is None else NOW - round(a * DAY), title=TITLES[i % 2])
                 for i, a in enumerate(ages)]
        window = 14 if days is None else min(days, 21)
        age = {it["id"]: math.inf if it["published_at"] is None else (NOW - it["published_at"]) / DAY for it in items}
        for name, ids in shown_ids(items, NOW, days).items():
            for i in ids:
                self.assertLessEqual(age[i], window, name)
        # Every one of these videos qualifies as an edit reference, so age is the only reason to leave one out.
        built = shown_ids(items, NOW, days)["build"]
        self.assertEqual(sorted(built), sorted(i for i, a in age.items() if a <= window))
        # The same library, opened later: ages count from the match, not from the build.
        doc = edit_styles.build(items, now_ts=NOW, **({} if days is None else {"max_age_days": days}))
        later = edit_styles.match(doc, footage="talking_head_selfie", now_ts=NOW + wait * DAY)
        for m in later["matches"]:
            self.assertTrue(m["references"])
            for r in m["references"]:
                self.assertLessEqual(age[r["id"]] + wait, window + 1e-6)

    def test_future_or_just_posted_counts_as_age_zero(self):
        self.assertEqual(recency.age_days(NOW + 3600, NOW), 0)
        self.assertTrue(recency.is_recent(NOW, NOW))
        self.assertIsNone(recency.age_days(None, NOW))

    def test_zero_is_unknown_even_when_the_clock_is_near_zero(self):
        self.assertIsNone(recency.age_days(0, DAY))
        self.assertFalse(recency.is_recent(0, DAY))
        self.assertTrue(recency.is_recent(1, DAY))

    def test_edges_of_the_window(self):
        self.assertTrue(recency.is_recent(NOW - 14 * DAY, NOW))
        self.assertFalse(recency.is_recent(NOW - 14 * DAY - 60, NOW))
        self.assertTrue(recency.is_recent(NOW - 21 * DAY, NOW, 21))
        self.assertFalse(recency.is_recent(NOW - 21 * DAY - 60, NOW, 60))


class NovemberVideo(unittest.TestCase):
    """30 November to 22 December is 22 days: outside every window, however big the hit was."""

    def setUp(self):
        old = utc(2026, 11, 30)
        self.assertEqual((NOW - old) / DAY, 22)
        self.old = [film(f"nov{i}", f"star{i}", old, views=10_000_000) for i in range(4)]
        self.new = [film(f"dec{i}", f"small{i}", NOW - (i + 1) * DAY, views=80_000) for i in range(4)]

    def test_never_shown_by_default_or_when_asked_for_60_days(self):
        for days in (None, 21, 60):
            got = shown_ids(self.old + self.new, NOW, days)
            for name, ids in got.items():
                self.assertEqual(set(ids), {"dec0", "dec1", "dec2", "dec3"}, (name, days))
            for name, ids in shown_ids(self.old, NOW, days).items():
                self.assertEqual(ids, [], (name, days))

    def test_old_hits_do_not_leak_into_the_numbers(self):
        for days in (None, 60):
            kw = {} if days is None else {"max_age_days": days}
            fmt = formats.discover_formats(self.old + self.new, now_ts=NOW, **kw)
            self.assertNotIn("nov", json.dumps(fmt))
            self.assertEqual(fmt["formats"][0]["median_views"], 80_000)
            self.assertEqual(fmt["formats"][0]["saturation"]["videos"], 4)
            doc = edit_styles.build(self.old + self.new, now_ts=NOW, **kw)
            self.assertNotIn("nov", json.dumps(doc))
            self.assertEqual([s["median_views"] for s in doc["styles"]], [80_000])

    def test_a_library_built_when_the_video_was_new_does_not_show_it_today(self):
        doc = edit_styles.build(self.old, now_ts=utc(2026, 12, 1), max_age_days=60)
        self.assertEqual(len(doc["references"]), 4)
        self.assertTrue(edit_styles.match(doc, footage="talking_head_selfie", now_ts=utc(2026, 12, 2))["matches"])
        self.assertEqual(edit_styles.match(doc, footage="talking_head_selfie", now_ts=NOW)["matches"], [])

    def test_shown_age_is_the_age_today(self):
        """RC3: match measures age at the time of the match, so the age a person reads must be that age."""
        doc = edit_styles.build(self.new, now_ts=NOW)
        got = edit_styles.match(doc, footage="talking_head_selfie", now_ts=NOW + 5 * DAY)
        ages = {r["id"]: r["age_days"] for m in got["matches"] for r in m["references"]}
        self.assertEqual(ages, {"dec0": 6, "dec1": 7, "dec2": 8, "dec3": 9})


class OneDefaultEverywhere(unittest.TestCase):
    def setUp(self):
        blocked = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("no network in tests"))
        blocked.start()
        self.addCleanup(blocked.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        db = mock.patch.object(D, "DB_PATH", os.path.join(self.tmp, "store.sqlite"))
        db.start()
        self.addCleanup(db.stop)

    def test_constants(self):
        self.assertEqual((recency.DEFAULT_MAX_AGE_DAYS, recency.HARD_MAX_AGE_DAYS), (14, 21))
        self.assertEqual(recency.AGE_PRESETS, (3, 7, 14, 21))
        for mod in (apify, instagram_public, niche, formats, video):
            self.assertEqual(mod.DEFAULT_MAX_AGE_DAYS, 14, mod.__name__)

    def test_function_defaults(self):
        for fn, name in (
            (formats.discover_formats, "max_age_days"), (formats.discover_formats_from_db, "max_age_days"),
            (edit_styles.build, "max_age_days"), (edit_probe.pick, "max_age_days"),
            (refresh.recent_videos, "max_age_days"), (refresh.build, "max_age_days"),
            (niche.run, "max_age_days"), (video.youtube, "max_age_days"),
            (apify.filter_recent_items, "max_age_days"), (apify.tiktok_hashtag, "recent_days"),
            (apify.tiktok_recent_search, "max_age_days"), (apify.instagram_recent_reels, "max_age_days"),
            (instagram_public.ingest_instagram_reel_urls, "max_age_days"),
        ):
            self.assertEqual(inspect.signature(fn).parameters[name].default, 14, fn.__qualname__)

    def _call(self, target, name, command, *args):
        """The max_age_days that a command passes on."""
        class Stop(Exception):
            pass
        with mock.patch.object(target, name, side_effect=Stop) as fn, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with contextlib.suppress(Stop):
                command(*args)
        fn.assert_called_once()
        return fn.call_args.kwargs["max_age_days"]

    def test_command_line_defaults(self):
        self.assertEqual(self._call(discover, "run", discover.cli, []), 14)
        self.assertEqual(self._call(refresh, "build", refresh.cli, ["--out-dir", self.tmp]), 14)
        self.assertEqual(self._call(edit_styles, "build", edit_cli.styles_cli, ["--out", os.path.join(self.tmp, "e.json")]), 14)
        self.assertEqual(self._call(edit_probe, "pick", edit_probe.cli, ["--out", os.path.join(self.tmp, "p.json")]), 14)
        self.assertEqual(self._call(niche, "run", niche.cli, ["budget coaching", "--free-only"]), 14)
        self.assertEqual(self._call(formats, "discover_formats_from_db", main.formats_cmd,
                                    ["--no-diff", "--out", os.path.join(self.tmp, "f.json")]), 14)
        self.assertEqual(self._call(instagram_public, "ingest_instagram_reel_urls", main.ig_ingest_cmd,
                                    ["https://www.instagram.com/reel/ABC123/"]), 14)

    def _seed(self):
        """Real clock: the commands read it. Three hits of 22 days, three of a few days."""
        t = int(time.time())
        db = D.connect()
        try:
            for i in range(3):
                for name, age, views in (("old", 22 + i, 10_000_000), ("new", 1 + i, 90_000)):
                    it = film(f"tt:{name}{i}", f"{name}_maker{i}", t - age * DAY, views)
                    D.upsert_item(db, 1, dict(it, kind="video", metrics={"views": views, "likes": 500}, extra={}))
                    desc = {k: x for k, x in it["desc"].items() if k != "_frames"}
                    db.execute("INSERT INTO descriptions VALUES(?,?,?,?,?)", (it["id"], json.dumps(desc), "m", 6, t))
                    db.execute("INSERT INTO edit_signals VALUES(?,?,?)", (it["id"], json.dumps(it["edit_signals"]), t))
            db.commit()
        finally:
            db.close()

    @STORE
    @given(data=st.data())
    def test_RC5_windows_are_real(self, data):
        """windows.json holds, for each preset, what the engines give for that window alone."""
        db = D.connect()
        try:
            for table in ("items", "snapshots", "descriptions", "edit_signals"):
                db.execute(f"DELETE FROM {table}")
            for i in range(data.draw(st.integers(6, 24))):
                views = data.draw(st.integers(20_000, 900_000))
                it = film(f"tt:{i}", f"maker{data.draw(st.integers(0, 4))}",
                          NOW - round(data.draw(st.floats(0, 25)) * DAY), views, data.draw(st.sampled_from(TITLES)))
                D.upsert_item(db, 1, dict(it, kind="video", metrics={"views": views}, extra={}, fetched_at=NOW))
                desc = {k: x for k, x in it["desc"].items() if k != "_frames"}
                db.execute("INSERT INTO descriptions VALUES(?,?,?,?,?)", (it["id"], json.dumps(desc), "m", 6, NOW))
                db.execute("INSERT INTO edit_signals VALUES(?,?,?)", (it["id"], json.dumps(it["edit_signals"]), NOW))
            db.commit()
            out = os.path.join(self.tmp, "windows")
            refresh.build(db, out, now_ts=NOW, copy_thumbs=False)
            with open(os.path.join(out, "windows.json"), encoding="utf8") as f:
                windows = json.load(f)["windows"]
            self.assertEqual(set(windows), {"3", "7", "14", "21"})
            for days in (3, 7, 14, 21):
                alone = (formats.discover_formats(formats.load_items_from_db(db), now_ts=NOW, max_age_days=days),
                         edit_styles.build(formats.load_items_from_db(db), now_ts=NOW, max_age_days=days))
                got = windows[str(days)]
                self.assertEqual([got["formats"], got["edit_styles"]], json.loads(json.dumps(alone)), days)
        finally:
            db.close()

    def _assert_only_new(self, path):
        with open(path, encoding="utf8") as f:
            raw = f.read()
        self.assertIn("tt:new0", raw, path)
        self.assertNotIn("tt:old", raw, path)

    def test_commands_that_ask_for_60_days_still_write_no_old_video(self):
        self._seed()
        for extra in ([], ["--days", "60"]):
            for name, cmd, args in (("f.json", main.formats_cmd, ["--no-diff"]), ("e.json", edit_cli.styles_cli, [])):
                path = os.path.join(self.tmp, name)
                with contextlib.redirect_stdout(io.StringIO()):
                    cmd(args + ["--out", path] + extra)
                self._assert_only_new(path)

    def test_refresh_writes_no_old_video(self):
        self._seed()
        db = D.connect()
        try:
            for days in (14, 60):
                out = os.path.join(self.tmp, f"out{days}")
                refresh.build(db, out, max_age_days=days, copy_thumbs=False)
                for name in ("formats.json", "edit_styles.json"):
                    self._assert_only_new(os.path.join(out, name))
                for folder, _, files in os.walk(out):
                    for name in files:
                        with open(os.path.join(folder, name), encoding="utf8") as f:
                            self.assertNotIn("tt:old", f.read(), name)
        finally:
            db.close()

    def test_measuring_list_holds_recent_hits_only(self):
        items = [dict(film(f"o{i}", f"o{i}", NOW - 22 * DAY, 10_000_000), edit_signals=None) for i in range(3)]
        items += [dict(film("n", "n", NOW - DAY), edit_signals=None), dict(film("u", "u", None), edit_signals=None)]
        for kw in ({}, {"max_age_days": 60}):
            self.assertEqual([x["id"] for x in edit_probe.pick(items, NOW, **kw)], ["n"])


if __name__ == "__main__":
    unittest.main()
