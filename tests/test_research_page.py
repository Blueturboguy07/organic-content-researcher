"""Research page rules UI1 to UI13, RC4 and RC5 of docs/INVARIANTS.md.

The page is a script, so these tests run it: _page_dom.js opens the HTML in node, clicks like a person and reports what
is on the screen. Expected values come from the rules and from the fixtures, never from the page code.
"""
from __future__ import annotations

from tests import _page as P

import copy
import datetime
import json
import math
import os
import random
import re
import tempfile
import unittest

from researcher import db as D, edit_styles, formats, niche_page, refresh, saturation
from tests._page import DAY, NOW, PRESETS, VIEWS, click, look, needs_node, open_page, open_pages, squash, words

SEED = 20261222
FOOTAGE = tuple(edit_styles.FOOTAGE_TYPES)
OPEN_TEXT = "Open Source Video \u2197"
UNPROVEN, NOTHING = "Not proven yet", "Nothing proven here"
NOT_CHECKED = "the misses were not checked"
LEVELS = {"emerging": "Emerging", "active": "Active", "crowded": "Crowded", "saturated": "Saturated"}
HOSTILE = ("<b>bold</b> claim", "</script><script>alert(1)</script>", "\"><img src=x onerror=alert(1)>", "it's \"quoted\" & 'single'", "' onmouseover='alert(1)", "</li></ol><h2>Proven</h2>",
           "&lt;i&gt; &amp;amp;", "</p></article></section>", "<!-- gone", "${alert(1)}`", "a < b > c", "\\u003cb\\u003e \\")


def age_of(v, now=NOW):
    """Age in days by the rules: an unknown time has no age."""
    t = v["published_at"]
    return None if not t or t <= 0 else max(0.0, (now - t) / DAY)


def is_fresh(v, days, now=NOW):
    a = age_of(v, now)
    return a is not None and a <= days


def random_video(rng, i, **kw):
    """Every text of video i holds words(...) that no other video has. No text holds a digit."""
    handle = rng.choice(("{}", "@{}", "{} Studio")).format(words(1000 + i))
    platform = rng.choice(("youtube", "instagram", "tiktok"))
    shot = rng.choice((None, 0.8, 2.5, 7.1))
    v = {
        "platform": platform, "author": handle, "title": "About " + words(i), "views": round(10 ** rng.uniform(4.7, 7.2)),
        "age": rng.choice((rng.uniform(0, 1), rng.uniform(0, 14), rng.uniform(0, 25))),
        "hook_quote": rng.choice(("", "Listen " + words(2000 + i))), "what_happens": rng.choice(("", "They show " + words(3000 + i))),
        "footage": rng.choice(FOOTAGE), "vertical": rng.choice(("money", "food", "general")),
        "thumbnail_url": rng.choice((None, "thumbs/" + words(4000 + i) + ".jpg")),
        "edit": {"measured": {} if shot is None else {"avg_shot_seconds": shot, "cut_count": 9}, "seen": {"caption_style": "phrase_blocks"}},
    }
    return P.video("id:" + words(i), **{**v, **kw})


def random_proof(rng):
    """The evidence of a format on a real page: proven, checked with too little proof, or an older file without evidence."""
    return rng.choice((True, True, P.evidence_of(hits=4, checked=7, creators=4, hit_creators=2), None))


def random_page(rng, n=9, **kw):
    """(videos, formats, styles, packed) for one page. Styles hold the videos of one kind of footage."""
    vids = [random_video(rng, i, **kw) for i in range(rng.randint(2, n))]
    fmts = [P.film_format("fmt" + words(5000 + i), rng.sample(vids, rng.randint(1, min(5, len(vids)))), score=rng.uniform(0, 100), evidence=random_proof(rng)) for i in range(rng.randint(1, 4))]
    kinds = {}
    for v in vids:
        kinds.setdefault((v["footage"], rng.randint(0, 1)), []).append(v)
    styles = [P.edit_style("sty" + words(6000 + i), k[0], group) for i, (k, group) in enumerate(sorted(kinds.items()))]
    return vids, fmts, styles, [v for v in vids if rng.random() < 0.7]


def ids_of(vids):
    return [v["id"] for v in vids]


@needs_node
class PageRules(unittest.TestCase):
    """One generated check for each rule, always with the same seed."""

    def every_drawer(self, seed):
        """(video, all videos, drawer, focus, now) for each video control of each view, also inside the format drawers."""
        rng = random.Random(seed)
        jobs, worlds = [], []
        for _ in range(8):
            vids, fmts, styles, packed = random_page(rng)
            wait = rng.choice((0, 0, 0.3, 4))
            steps = [click("days", 21)]
            for view in VIEWS:
                steps += [click("view", view), {"do": "each", "act": "video"}]
            steps += [click("view", "film"), {"do": "each", "act": "format", "inner": True}]
            jobs.append({"html": P.page_html(packed, fmts, styles, vids), "now": NOW + wait * DAY, "steps": steps})
            worlds.append((vids, fmts, NOW + wait * DAY))
        for (vids, fmts, now), out in zip(worlds, open_pages(jobs)):
            by_id = {v["id"]: v for v in vids}
            for seen in out:
                for x in seen:
                    if x["id"] in by_id:
                        yield by_id[x["id"]], vids, fmts, x, now

    def test_UI1_source_first(self):
        n = 0
        for v, _, _, x, _ in self.every_drawer(SEED + 1):
            n += 1
            first = x["drawer"]["first"]
            self.assertTrue(x["drawer"]["open"])
            self.assertEqual((first["tag"], first["href"], first["source"], first["target"], first["text"]), ("a", v["url"], v["id"], "_blank", OPEN_TEXT))
            self.assertEqual(x["focus"], first)
        self.assertGreater(n, 100)

    def test_UI2_right_video(self):
        n = 0
        for v, vids, fmts, x, now in self.every_drawer(SEED + 2):
            n += 1
            text = x["drawer"]["text"]
            above = text.split(OPEN_TEXT)[0]
            for part in (v["title"], v["author"], P.PLATFORM_NAMES[v["platform"]]):
                self.assertIn(part, above)
            views, err = P.shown_views(above)
            self.assertLessEqual(abs(views - v["views"]), err, above)
            age, err = P.shown_age(above)
            self.assertLessEqual(abs(age - age_of(v, now)), err, above)
            for other in vids:
                if other is not v:
                    for part in (other["title"], other["author"].lstrip("@"), other["hook_quote"], other["what_happens"], other["url"], other["id"], other["thumbnail_url"]):
                        self.assertFalse(part and part in x["drawer"]["html"], f"{part} is in the drawer of {v['id']}")
            self.assertFalse({"table", "dl", "meter", "progress"} & set(x["drawer"]["tags"]))
            self.assertFalse({"meter", "nums", "parts", "crowd"} & set(x["drawer"]["classes"]))
            # No number is left when the views, the age and the measured shot length are taken away.
            rest = re.sub(r"\d+(\.\d+)? ?[KM]? views|\d+ ?[dh] ago", "", text)
            shot = v["edit"]["measured"].get("avg_shot_seconds")
            if shot is not None:
                self.assertIn(f"{shot}s", rest)
                rest = rest.replace(f"{shot}s", "")
            self.assertNotRegex(rest, r"\d")
        self.assertGreater(n, 100)

    def test_UI3_real_windows(self):
        rng = random.Random(SEED + 3)
        jobs, wanted = [], []
        for _ in range(12):
            vids = [random_video(rng, i) for i in range(14)]
            windows, want = {}, {}
            for p in PRESETS:
                near = [v for v in vids if is_fresh(v, p)]
                picks = [rng.sample(near, rng.randint(1, min(4, len(near)))) for _ in range(rng.randint(0, 3))] if near else []
                fmts = [P.film_format(f"f{p}x{i}", vs, median_hit_views=p * 1_000_000 + i * 100_000) for i, vs in enumerate(picks)]
                styles = [P.edit_style(f"s{p}x{i}", vs[0]["footage"], vs, median_views=p * 1_000_000) for i, vs in enumerate(picks[1:])]
                windows[p] = {"formats_doc": P.formats_doc(fmts, p), "edit_doc": P.edit_doc(styles, near, p), "videos": [P.pack(near, p)] if near else []}
                want[p] = ({f["format_id"] for f in fmts}, {s["style_id"] for s in styles})
            steps = []
            for view in ("film", "edit"):
                steps += [click("view", view), look()]
                for p in PRESETS:
                    steps += [click("days", p), look()]
                steps.append(click("days", 14))
            base = windows[14]
            jobs.append({"html": niche_page.build_niche_html(base["videos"], formats_doc=base["formats_doc"], edit_doc=base["edit_doc"], windows=windows), "steps": steps})
            wanted.append(want)
        for want, out in zip(wanted, open_pages(jobs)):
            for k, days in enumerate((14, *PRESETS)):
                film, edit = out[k], out[5 + k]
                self.assertEqual({f["id"] for f in film["formats"]}, want[days][0], days)
                self.assertEqual({s["id"] for s in edit["styles"]}, want[days][1], days)
                for card in film["formats"]:
                    self.assertTrue([x for x in card["terms"].values() if re.fullmatch(rf"{days}(\.\d)?M", x)], card["terms"])
                for card in edit["styles"]:
                    self.assertIn(f"{days}M median views", card["text"])
                self.assertEqual([d["days"] for d in film["days"] if d["on"]], [str(days)])

    def test_UI4_nothing_old(self):
        rng = random.Random(SEED + 4)
        jobs, worlds = [], []
        for _ in range(14):
            vids, fmts, styles, packed = random_page(rng, 12)
            for v in vids:
                if rng.random() < 0.15:
                    v["published_at"] = rng.choice((None, 0, -5, "", "soon"))
            now = NOW + rng.choice((0, 0, 1.5, 9, 14, 30)) * DAY
            windows = None
            if rng.random() < 0.5:
                windows = {p: {"formats_doc": P.formats_doc(fmts, p), "edit_doc": P.edit_doc(styles, vids, p), "videos": [P.pack(packed, p)]} for p in PRESETS}
            steps = [look()]
            for p in PRESETS:
                steps += [click("days", p), click("view", "film"), look(), {"do": "each", "act": "format"}, click("view", "videos"), look(), click("view", "edit"), look()]
                for f in FOOTAGE[:3]:
                    steps += [click("footage", f), look()]
                steps.append(click("footage", FOOTAGE[2]))
            jobs.append({"html": P.page_html(packed, fmts, styles, vids, windows), "now": now, "steps": steps})
            worlds.append((vids, fmts, styles, packed, now))
        for (vids, fmts, styles, packed, now), out in zip(worlds, open_pages(jobs)):
            for v in vids:
                v["ok"] = {p: isinstance(v["published_at"], int) and is_fresh(v, p, now) for p in PRESETS}
            by_id = {v["id"]: v for v in vids}
            self.assertTrue(all(by_id[i]["ok"][14] for i in out[0]["videos"]))
            for k, p in enumerate(PRESETS):
                film, drawers, videos, edit, *matched = out[1 + 7 * k: 8 + 7 * k]
                for snap in (film, videos, edit, *matched, *(d["drawer"] for d in drawers)):
                    self.assertTrue(all(by_id[i]["ok"][p] for i in snap["videos"]), p)
                    for a in re.finditer(r"(\d+)d ago", snap.get("results") or snap.get("text", "")):
                        self.assertLessEqual(int(a.group(1)), p)
                # Nothing recent is lost either.
                self.assertEqual({f["id"] for f in film["formats"]}, {f["format_id"] for f in fmts if any(e["ok"][p] for e in f["examples"])})
                self.assertEqual({s["id"] for s in edit["styles"]}, {s["style_id"] for s in styles if any(by_id[i]["ok"][p] for i in s["reference_ids"])})
                self.assertEqual(sorted(videos["videos"]), sorted({v["id"] for v in packed + [e for f in fmts for e in f["examples"]] if v["ok"][p]}))
                self.assertEqual(videos["count"][-1].split()[0], str(len(videos["videos"])))

    def test_UI5_two_jobs(self):
        rng = random.Random(SEED + 5)
        jobs, worlds = [], []
        for _ in range(8):
            vids, fmts, styles, packed = random_page(rng, age=1.0)
            film_words, edit_words = [], []
            for i, f in enumerate(fmts):
                f["blueprint"] = {"hook_template": "Hook " + words(7000 + i), "visual_structure": "Shoot " + words(7100 + i),
                                  "beats": ["First " + words(7200 + i), "Then " + words(7300 + i)], "payoff": "End " + words(7400 + i)}
                film_words += [words(k + i) for k in (7000, 7100, 7200, 7300, 7400)] + [f["format_label"], f["format_id"]]
            film_words += [v["hook_quote"] for v in vids if v["hook_quote"]]
            for i, s in enumerate(styles):
                for j, m in enumerate(s["mechanics"]):
                    m["step"] = "Do " + words(8000 + 10 * i + j)
                    edit_words.append(words(8000 + 10 * i + j))
                edit_words += [s["label"], s["style_id"]]
            jobs.append({"html": P.page_html(packed, fmts, styles, vids), "steps": [
                look(), {"do": "each", "act": "format"}, click("view", "edit"), look(), click("footage", styles[0]["footage"]), look()]})
            worlds.append((fmts, styles, film_words, edit_words))
        for (fmts, styles, film_words, edit_words), (film, drawers, edit, matched) in zip(worlds, open_pages(jobs)):
            self.assertEqual((len(film["formats"]), len(film["styles"])), (len(fmts), 0))
            self.assertEqual((len(edit["formats"]), len(edit["styles"])), (0, len(styles)))
            self.assertGreaterEqual(len(matched["styles"]), 1)
            for text in [film["results"]] + [d["drawer"]["html"] for d in drawers]:
                self.assertFalse([w for w in edit_words if w in text])
                self.assertNotRegex(text, r"(?i)caption|cut rhythm|\bLUFS\b|silence")
            for text in [c["html"] for c in edit["styles"] + matched["styles"]]:
                self.assertFalse([w for w in film_words if w in text])
            for f, c in zip(sorted(fmts, key=lambda f: f["format_id"]), sorted(film["formats"], key=lambda c: c["id"])):
                self.assertIn(f["blueprint"]["hook_template"], c["text"])
            for s, c in zip(sorted(styles, key=lambda s: s["style_id"]), sorted(edit["styles"], key=lambda c: c["id"])):
                self.assertTrue(all(m["step"] in c["text"] for m in s["mechanics"]))

    def test_UI6_only_web_links(self):
        rng = random.Random(SEED + 6)
        bad = ["javascript:alert(1)", "JaVaScRiPt:alert(1)//https://ok.com", " javascript:alert(1)", "java\nscript:alert(1)", "data:text/html,<script>alert(1)</script>",
               "vbscript:x", "file:///etc/passwd", "//evil.example/x", "/niche", "ftp://host/x", "blob:https://x", "", "www.tiktok.com/v/1", "httpss://x", "javascript:https://x.com"]
        good = ["https://www.tiktok.com/@a/video/1?x=1&y=2", "http://example.com/v", "HTTPS://WWW.TIKTOK.COM/v/2", "https://x.com/\"onclick=\"alert(1)"]
        jobs, worlds = [], []
        for _ in range(8):
            vids, fmts, styles, _ = random_page(rng, age=1.0)
            for v in vids:
                v["url"] = rng.choice(bad + good)
            vids.append(random_video(rng, 90, age=1.0, url=bad[len(jobs)]))
            vids.append(random_video(rng, 91, age=1.0, url=bad[len(jobs) + 7]))
            fmts.append(P.film_format("all", vids))
            steps = [click("view", "videos"), look(), {"do": "each", "act": "video"}, click("view", "film"), look(), {"do": "each", "act": "format"}, click("view", "edit"), look(), {"do": "each", "act": "video"}]
            jobs.append({"html": P.page_html(vids, fmts, styles, vids), "steps": steps})
            worlds.append({v["id"]: v["url"] for v in vids})
        for urls, out in zip(worlds, open_pages(jobs)):
            allowed = {u for u in urls.values() if u in good}
            for snap in (out[0], out[2], out[4]):
                self.assertLessEqual(set(snap["hrefs"]) - P.STATIC_HREFS, allowed)
            for x in out[1] + out[5]:
                self.assertEqual([a["href"] for a in x["drawer"]["links"]], [urls[x["id"]]] if urls[x["id"]] in good else [])
                self.assertNotRegex(x["drawer"]["html"], r"(?i)href=\"\s*(java|data|vb|file|blob|ftp|//)")
            for x in out[3]:
                for a in x["drawer"]["links"]:
                    self.assertEqual(a["href"], urls[a["source"]])
                    self.assertIn(a["href"], good)

    def test_UI7_data_is_not_code(self):
        rng = random.Random(SEED + 7)
        nasty = ["</script><script>alert(1)</script>", "\"><img src=x onerror=alert(1)>", "' onmouseover='alert(1)", "<!--<script>", "--></style><b>x", "&lt;i&gt; &#60;b&#62;", "${alert(1)}`",
                 "\\\";alert(1);//", "\\u003cb\\u003e", "line\u2028break", "__JS__ __DATA__ __CSS__", "</SCRIPT ><svg onload=alert(1)>", "</title><script>alert(1)</script>", "]]><a href=javascript:alert(1)>", "\\", "</button></article></section><h1>x</h1>"]
        plain = "word"
        jobs, titles = [], []
        for n in range(8):
            state = rng.getstate()
            for evil in (False, True):
                rng.setstate(state)
                t = random.Random(n)
                s = lambda: (nasty[t.randrange(len(nasty))] + " z") if evil else plain + " z"
                vids, fmts, styles, _ = random_page(rng, age=1.0)
                for i, v in enumerate(vids):
                    v.update(title=nasty[(n + i) % len(nasty)] if evil else plain, author=s(), hook_quote=s(), what_happens=s(), thumbnail_url=s(), url="https://x.com/" + s(), vertical="money", content_type=s(), platform="youtube")
                for f in fmts:
                    f.update(format_label=s(), archetype=s(), format_key=s(), blueprint={"hook_template": s(), "visual_structure": s(), "beats": [s(), s()], "payoff": s()}, saturation={**f["saturation"], "why": s()}, repeatability_mode="cross" + s())
                    if f.get("evidence", {}).get("reasons"):
                        f["evidence"]["reasons"] = [s(), s()]
                for y in styles:
                    y.update(label=s())
                    for m in y["mechanics"]:
                        m.update(step=s(), label=s(), value=s())
                if evil:  # the ids are data too
                    new = {v["id"]: v["id"] + nasty[(n + i) % len(nasty)] for i, v in enumerate(vids)}
                    for v in vids:
                        v["id"] = new[v["id"]]
                    for i, y in enumerate(styles):
                        y["reference_ids"] = [new[i] for i in y["reference_ids"]]
                        y["style_id"] += nasty[(n + i) % len(nasty)]
                    for i, f in enumerate(fmts):
                        f["format_id"] += nasty[(n + i) % len(nasty)]
                titles.append({v["id"]: v["title"] for v in vids})
                jobs.append({"html": P.page_html(vids, fmts, styles, vids, title="Research " + (nasty[(n + 12) % len(nasty)].replace("__", "") if evil else plain)), "steps": [
                    look(True), click("format"), look(True), click("video", **{"in": "#drawer"}), look(True), click("view", "videos"), look(True), {"do": "each", "act": "video"},
                    click("view", "edit"), look(True), click("footage", styles[0]["footage"]), look(True), click("video", **{"in": "#results"}), look(True), click("go-style"), look(True)]})
        outs = open_pages(jobs)
        for calm, evil, shown in zip(outs[::2], outs[1::2], titles[1::2]):
            for a, b in zip(calm, evil):
                if isinstance(a, list):
                    self.assertEqual({x["id"] for x in b}, set(shown))
                    for x in b:  # the text is shown as it was written
                        self.assertTrue(x["drawer"]["text"].startswith(squash(shown[x["id"]])), x["drawer"]["text"][:200])
                    continue
                self.assertEqual(b["shape"], a["shape"])
                self.assertEqual((b["alerts"], b["handlers"], b["scripts"], b["parseErrors"]), ([], [], 1, []))

    def test_UI8_works_as_a_file(self):
        rng = random.Random(SEED + 8)
        jobs, worlds = [], []
        for n in range(16):
            vids, fmts, styles, packed = random_page(rng, 6)
            now, days, raw = NOW + rng.choice((0, 0, 5)) * DAY, rng.choice(PRESETS), rng.choice((None, 4, 12, 30, 95))
            for s in styles:
                s["typical_seconds"] = rng.choice((8.4, 21.7, 30.0, 58.6))
            steps = [click("view", "edit"), click("days", days)] + ([{"do": "fill", "field": "q-sec", "value": str(raw)}] if raw else [])
            for f in FOOTAGE:
                steps += [click("footage", f), look()]
            # Half of them: a server page whose server is gone.
            jobs.append({"html": P.page_html(packed, fmts, styles, vids), "now": now, "steps": steps, "url": P.FILE_URL if n % 2 else "http://127.0.0.1:9/niche-research.html"})
            worlds.append((vids, styles, now, days, raw, n % 2))
        kinds = {"exact": 0, "close": 0, "none": 0}
        for (vids, styles, now, days, raw, is_file), out in zip(worlds, open_pages(jobs)):
            by_id = {v["id"]: v for v in vids}
            live = {s["style_id"]: s for s in styles if any(is_fresh(by_id[i], days, now) for i in s["reference_ids"])}
            for f, snap in zip(FOOTAGE, out):
                exact = {i for i, s in live.items() if s["footage"] == f}
                close = {i for i, s in live.items() if s["footage"] in edit_styles.RELATED[f]}
                kinds["exact" if exact else "close" if close else "none"] += 1
                self.assertEqual({c["id"] for c in snap["styles"]}, exact or close, f)
                self.assertEqual("closest kind" in snap["results"], bool(close) and not exact)
                for c in snap["styles"]:
                    self.assertTrue(c["videos"])
                    self.assertTrue(all(is_fresh(by_id[i], days, now) and by_id[i]["footage"] == live[c["id"]]["footage"] for i in c["videos"]))
                    self.assertTrue(all(m["step"] in c["text"] for m in live[c["id"]]["mechanics"]))
                    typical = live[c["id"]]["typical_seconds"]
                    said = re.findall(r"Use all \d+ seconds\.|Cut down to about \d+ seconds(?: from your \d+ seconds)?", c["text"])
                    self.assertEqual(len(said), 1, c["text"])
                    if raw and raw <= typical + 1:
                        self.assertEqual(said[0], f"Use all {raw} seconds.")
                    else:
                        half_up = math.floor(typical + 0.5)
                        self.assertIn(said[0], [f"Cut down to about {half_up} seconds"] + ([f"Cut down to about {half_up} seconds from your {raw} seconds"] if raw else []))
                        self.assertTrue(not raw or 0 < half_up <= raw)
                if not exact and not close:
                    self.assertIn("No recent edit to copy", snap["results"])
                if is_file:
                    self.assertEqual(snap["asked"], [])
        self.assertGreater(min(kinds.values()), 5, kinds)

    def test_UI9_misses_are_honest(self):
        rng = random.Random(SEED + 9)
        jobs, worlds = [], []
        for _ in range(12):
            fmts, facts = [], {}
            for i in range(5):
                miss, checked = rng.random() < 0.5, rng.random() < 0.75
                rows = [{"creator": f"c{rng.randint(0, 9)}", "views": rng.randint(50_000, 900_000) if not miss or rng.random() < 0.6 else rng.randint(100, 49_999), "age_days": rng.uniform(0, 13)} for _ in range(rng.randint(3, 30))]
                sat = saturation.measure(rows, window_days=14, min_views=50_000)
                # The evidence counts the fair sample only, so its numbers are not the numbers of the saturation.
                seen_rows = rng.sample(rows, rng.randint(max(1, len(rows) * 2 // 3), len(rows)))
                per = {}
                for r in seen_rows:
                    per.setdefault(r["creator"], []).append(r["views"] >= 50_000)
                hits, hit = sum(map(sum, per.values())), sum(map(any, per.values()))
                proof = P.evidence_of(hits, len(seen_rows), len(per), hit, rate=sum(sum(x) / len(x) for x in per.values()) / len(per)) if checked else None
                facts[f"f{i}"] = (hit, len(per), checked and hits < len(seen_rows), checked)
                fmts.append(P.film_format(f"f{i}", [random_video(rng, i, age=1.0)], sat=sat, evidence=proof, hit_rate_50k=sum(r["views"] >= 50_000 for r in rows) / len(rows)))
            jobs.append({"html": P.page_html([], fmts), "steps": [look(), {"do": "each", "act": "format"}]})
            worlds.append(facts)
        seen, no_miss = set(), []
        for facts, (film, drawers) in zip(worlds, open_pages(jobs)):
            self.assertEqual({c["id"] for c in film["formats"]}, set(facts))
            for c in film["formats"]:
                x, y, missed, checked = facts[c["id"]]
                seen.add((missed, checked))
                shown = c["terms"].get("Creators past 50K")
                if missed:
                    self.assertEqual(shown, f"{x} of {y}")
                    continue
                self.assertNotRegex(c["text"], r"100 ?%")
                if checked:
                    no_miss.append(shown)
                else:
                    self.assertNotRegex(c["text"], r"\d+ of \d+")
                    self.assertNotRegex(shown or "", r"\d")
            for d in drawers:
                if not facts[d["id"]][2]:
                    self.assertNotRegex(d["drawer"]["text"], r"100 ?%")
                    self.assertNotIn("Creators who miss", d["drawer"]["text"])
        self.assertEqual(seen, {(True, True), (False, True), (False, False)})
        self.assertGreater(len(no_miss), 5)
        self.assertEqual([x for x in no_miss if re.search(r"\d", x or "")], [], "no miss was observed, so there is no x of y")

    def test_UI10_filters_hold(self):
        rng = random.Random(SEED + 10)
        jobs, worlds = [], []
        for _ in range(16):
            vids = [random_video(rng, i, age=rng.uniform(0, 13), footage="interview") for i in range(12)]
            styles = [P.edit_style("sty" + words(i), "interview", vids[3 * i:3 * i + 3]) for i in range(4)]
            plat, topic = rng.choice([v["platform"] for v in vids]), rng.choice([v["vertical"] for v in vids])
            jobs.append({"html": P.page_html([], [], styles, vids), "steps": [
                click("view", "edit"), click("footage", "interview"), look(), {"do": "choose", "key": "plat", "value": plat}, look(), click("topic", topic), look()]})
            worlds.append((styles, {v["id"]: v for v in vids}, plat, topic))
        gone = 0
        for (styles, by_id, plat, topic), out in zip(worlds, open_pages(jobs)):
            passes = (lambda v: True, lambda v: v["platform"] == plat, lambda v: v["platform"] == plat and v["vertical"] == topic)
            for ok, snap in zip(passes, out):
                want = {s["style_id"]: {i for i in s["reference_ids"] if ok(by_id[i])} for s in styles}
                gone += sum(not x for x in want.values())
                self.assertEqual({c["id"]: set(c["videos"]) for c in snap["styles"]}, {k: x for k, x in want.items() if x})
                self.assertEqual(snap["count"][-1].split()[0], str(len(snap["styles"])))
        self.assertGreater(gone, 10)

    def mixed_formats(self, rng, n):
        """n formats, each (format, fact). fact: kind, first reason, counts, level, the values that the sorts use, topic, blueprint."""
        out = []
        base, ages = rng.sample(range(60, 990), n), rng.sample(range(1, 13), n)
        scores, crowd = rng.sample(range(100), n), rng.sample(range(100), n)
        text = lambda: rng.choice((rng.choice(HOSTILE) + " " + words(rng.randint(0, 500)), "say " + words(rng.randint(0, 500))))
        mix = rng.choice((("proven", "unproven", "bare"), ("proven",), ("unproven", "bare")))
        for i in range(n):
            kind, topic = rng.choice(mix), ("money", "food")[i % 2]
            creators = rng.randint(5, 30)
            hit_creators, checked = rng.randint(3, creators), rng.randint(creators + 7, 60)
            hits = rng.randint(hit_creators, checked - 3)
            level = rng.choice(tuple(LEVELS))
            blueprint = {"hook_template": text(), "visual_structure": text(), "beats": [text() for _ in range(rng.randint(2, 9))], "payoff": text()}
            sat = P.saturation_of(hits=checked, videos=checked + 5, creators=creators + 3, hit_creators=creators + 1, level=level, score=float(crowd[i]))
            proof = {**P.evidence_of(hits, checked, creators, hit_creators), "status": "proven", "reasons": []}
            reasons = []
            if kind == "unproven":
                reasons = [text() + " " + words(600 + 2 * i), "second " + words(601 + 2 * i)][:rng.randint(1, 2)]
                proof.update(status="unproven", reasons=reasons)
            elif kind == "bare":
                reasons = [NOT_CHECKED]
                proof = rng.choice((None, {}, {k: x for k, x in proof.items() if k not in ("checked", "misses")}, {**proof, "checked": None, "misses": None}))
            vids = [P.video(f"tt:{i}x{j}", age=ages[i] + j * 0.1, author=f"{words(i)}{j}", vertical=topic) for j in range(rng.randint(1, 3))]
            f = P.film_format(f"f{i}", vids, sat=sat, evidence=None, score=float(scores[i]), verticals=[{"key": topic, "count": len(vids)}], median_views=base[i] * 1000, blueprint=blueprint)
            if proof is not None or rng.random() < 0.5:
                f["evidence"] = proof
            # Half of the unproven ones are as the engine writes them (EV5). The others still have a score and a level, as in an older file.
            if kind == "unproven" and rng.random() < 0.5:
                f.update(opportunity_score=None, saturation={**sat, "level": "unproven", "score": None})
            out.append((f, {"id": f["format_id"], "kind": kind, "reasons": reasons, "counts": (hits, checked, hit_creators, creators), "level": level, "topic": topic, "blueprint": blueprint,
                            "best": -scores[i], "crowd": crowd[i], "views": -base[i], "newest": ages[i]}))
        return out

    def assert_no_crowding(self, text, html):
        for level in LEVELS.values():
            self.assertNotRegex(text, rf"\b{level}\b")
        self.assertNotRegex(text + html, r"(?i)\d ?/ ?100|\d of 100|crowding|how crowded")

    def test_UI12_proof_is_shown(self):
        rng = random.Random(SEED + 12)
        sorts, jobs, worlds = ("best", "crowd", "views", "newest"), [], []
        for _ in range(12):
            made = self.mixed_formats(rng, rng.randint(2, 8))
            asks = [("best", "all", "all")] + [(s, "all", "all") for s in sorts] + [("best", x, "all") for x in LEVELS] + [("best", "all", t) for t in ("money", "food")]
            asks += [(rng.choice(sorts), rng.choice(("all", *LEVELS)), rng.choice(("money", "food"))) for _ in range(3)]
            steps = [look(True)]
            for s, x, t in asks[1:]:
                steps += [{"do": "choose", "key": "crowd", "value": "all"}, click("topic", t), {"do": "choose", "key": "sort", "value": s}, {"do": "choose", "key": "crowd", "value": x}, look()]
            jobs.append({"html": P.page_html([], [f for f, _ in made]), "steps": steps + [click("reset"), {"do": "each", "act": "format"}]})
            worlds.append(([fact for _, fact in made], asks))
        met = dict.fromkeys(("proven", "unproven", "bare", "nothing proven", "all proven", "both", "empty"), 0)
        claims = []
        for (facts, asks), (*snaps, drawers) in zip(worlds, open_pages(jobs)):
            self.assertEqual((snaps[0]["alerts"], snaps[0]["handlers"], snaps[0]["scripts"], snaps[0]["parseErrors"]), ([], [], 1, []))
            by_id = {x["id"]: x for x in facts}
            for (sort, crowd, topic), snap in zip(asks, snaps):
                here = [x for x in facts if topic in ("all", x["topic"])]
                proven = [x["id"] for x in sorted(here, key=lambda x: x[sort]) if x["kind"] == "proven" and crowd in ("all", x["level"])]
                waiting = {x["id"] for x in here if x["kind"] != "proven"} if crowd == "all" else set()
                shown = [c["id"] for c in snap["formats"]]
                # All proven ones come first, in the order that was asked for. Then the others, under their own heading.
                self.assertEqual(shown[:len(proven)], proven, (sort, crowd, topic))
                self.assertEqual((len(shown) - len(proven), set(shown[len(proven):])), (len(waiting), waiting))
                self.assertEqual(snap["count"], [f"{len(shown)} format" + "s" * (len(shown) != 1)])
                filled = [s for s in snap["sections"] if s["formats"]]
                self.assertEqual([s["formats"] for s in filled], [x for x in (proven, shown[len(proven):]) if x])
                self.assertEqual([s["heading"] for s in snap["sections"] if s["heading"] == UNPROVEN], [UNPROVEN] * bool(waiting))
                if waiting:
                    self.assertEqual(filled[-1]["heading"], UNPROVEN)
                if proven:
                    self.assertNotEqual(filled[0]["heading"], UNPROVEN)
                    self.assertNotIn(NOTHING, snap["results"])
                elif waiting:
                    self.assertLess(-1, snap["results"].find(NOTHING))
                    self.assertLess(snap["results"].find(NOTHING), snap["results"].find(UNPROVEN))
                else:
                    self.assertRegex(snap["results"], "(?i)no film format|nothing proven here")  # it says that there is nothing, whatever the reason
                met["nothing proven" if waiting and not proven else "all proven" if proven and not waiting else "both" if proven else "empty"] += 1
                for c in snap["formats"]:
                    x = by_id[c["id"]]
                    met[x["kind"]] += 1
                    hits, checked, hit_creators, creators = x["counts"]
                    said = re.findall(r"(?<!\d)(\d+) of (\d+) videos checked passed 50K", c["text"])
                    if x["kind"] == "proven":
                        self.assertEqual(said, [(str(hits), str(checked))])
                        self.assertEqual([p for p in c["chips"] if p.split()[0] in LEVELS.values() or p == UNPROVEN], [f"{LEVELS[x['level']]} {x['crowd']}/100"])
                        self.assertNotIn("Not proven", c["text"])
                    else:
                        self.assertIn(UNPROVEN, c["chips"])
                        self.assertIn(squash(x["reasons"][0]), c["text"])
                        self.assertFalse([r for r in x["reasons"][1:] if r in c["text"]])
                        self.assert_no_crowding(c["text"], c["html"])
                        self.assertTrue(set(said) <= ({(str(hits), str(checked))} if x["kind"] == "unproven" else set()), said)
                    if x["kind"] == "bare":
                        claims += re.findall(r"\d+ of \d+|\d+ ?%", c["text"])
                    else:
                        self.assertEqual(c["terms"]["Creators past 50K"], f"{hit_creators} of {creators}")
            self.assertEqual({d["id"] for d in drawers}, set(by_id))
            for d in drawers:
                if by_id[d["id"]]["kind"] == "proven":
                    self.assertNotIn(UNPROVEN, d["drawer"]["text"])
                else:
                    self.assertIn(UNPROVEN, d["drawer"]["text"])
                    self.assert_no_crowding(d["drawer"]["text"], d["drawer"]["html"])
        self.assertGreater(min(met.values()), 10, met)
        self.assertEqual(claims, [], "nobody checked the misses, so no count and no rate is on the card")

    def test_EV7_the_card_names_the_typical_hit_and_the_typical_video(self):
        """Three medians that differ. Each one that is known stands under its own name, and an older file has only median_views."""
        rng = random.Random(SEED + 7000)
        jobs, worlds = [], []
        for _ in range(12):
            fmts, want = [], {}
            for i in range(6):
                hit, everything, field = rng.sample(range(60, 990), 3)
                old, known = rng.random() < 0.4, rng.random() < 0.6
                sat = P.saturation_of(field_median_views=field * 1000 if known else None)
                kw = {"evidence": None} if old else {"median_hit_views": hit * 1000, "evidence": rng.choice((True, P.evidence_of(hits=4, checked=7, creators=4, hit_creators=2)))}
                fmts.append(P.film_format(f"f{i}", [P.video(f"tt:{i}")], sat=sat, median_views=everything * 1000, **kw))
                want[f"f{i}"] = (f"{everything if old else hit}K", f"{field}K" if known else None)
            jobs.append({"html": P.page_html([], fmts), "steps": [look()]})
            worlds.append(want)
        for want, (film,) in zip(worlds, open_pages(jobs)):
            self.assertEqual({c["id"]: (c["terms"].get("Typical hit"), c["terms"].get("Typical video")) for c in film["formats"]}, want)
        self.assertEqual({(x[1] is None) for w in worlds for x in w.values()}, {True, False})

    def test_UI13_filmable(self):
        rng = random.Random(SEED + 13)
        jobs, worlds = [], []
        for _ in range(16):
            made = self.mixed_formats(rng, rng.randint(1, 8))
            jobs.append({"html": P.page_html([], [f for f, _ in made]), "steps": [look(), {"do": "each", "act": "format"}, click("format"), look(True)]})
            worlds.append({x["id"]: x for _, x in made})
        lengths, kinds = set(), set()
        for facts, (film, drawers, last) in zip(worlds, open_pages(jobs)):
            self.assertEqual((last["alerts"], last["handlers"], last["scripts"], last["parseErrors"]), ([], [], 1, []))
            self.assertEqual([d["id"] for d in drawers], [c["id"] for c in film["formats"]])
            self.assertEqual({d["id"] for d in drawers}, set(facts))
            for d in drawers:
                x, text = facts[d["id"]], d["drawer"]["text"]
                plan = {k: [squash(t) for t in v] if k == "beats" else squash(v) for k, v in x["blueprint"].items()}
                self.assertEqual(d["drawer"]["numbered"], [plan["beats"]])
                at = 0  # a person reads them in the order of the shoot, each one with its name
                for name, part in (("Hook", plan["hook_template"]), ("On screen", plan["visual_structure"]), *((None, b) for b in plan["beats"]), ("Payoff", plan["payoff"])):
                    found = re.compile((rf"\b{name}\b\W{{0,3}}" if name else "") + re.escape(part)).search(text, at)
                    self.assertIsNotNone(found, f"{name or 'beat'} {part!r} is not after place {at} in: {text[:900]}")
                    at = found.end()
                lengths.add(len(plan["beats"]))
                kinds.add(x["kind"])
        self.assertEqual((lengths, kinds), (set(range(2, 10)), {"proven", "unproven", "bare"}))


@needs_node
class PeopleUseThePage(unittest.TestCase):
    """What a person does with it, and the inputs that go wrong in real life."""

    def two(self):
        """One format, one edit style, both with the same two videos."""
        v, w = P.video("tt:a", title="Pay the card twice a month"), P.video("tt:b", title="Freeze your credit", age=5, author="other")
        return P.page_html([v, w], [P.film_format("f", [v, w])], [P.edit_style("s", v["footage"], [v, w])], [v, w])

    def test_UI1_open_one_video_and_come_back(self):
        in_drawer = {"in": "#drawer"}
        start, first, closed, inner, back, gone = open_page(
            self.two(), look(), click("video", "tt:b", inner=True), look(), {"do": "key", "key": "Escape"}, look(),
            click("format", "f"), click("video", "tt:a", **in_drawer), look(), click("back"), look(), {"do": "click", "sel": "#backdrop"}, look())
        self.assertFalse(start["drawer"]["open"])
        self.assertIn("Freeze your credit", first["drawer"]["text"])
        self.assertEqual((first["focus"]["source"], first["focus"]["text"], first["drawer"]["backdrop"]), ("tt:b", OPEN_TEXT, True))
        # Escape closes it, and the keyboard is back on the control that opened it.
        self.assertEqual((closed["drawer"]["open"], closed["focus"]["act"], closed["focus"]["dataId"]), (False, "video", "tt:b"))
        self.assertEqual(inner["focus"]["source"], "tt:a")
        self.assertIn("back", [a["act"] for a in inner["drawer"]["acts"]])
        self.assertEqual(sorted(back["drawer"]["videos"]), ["tt:a", "tt:b"])
        self.assertNotIn("back", [a["act"] for a in back["drawer"]["acts"]])
        self.assertEqual((gone["drawer"]["open"], gone["drawer"]["backdrop"], gone["drawer"]["text"]), (False, False, ""))

    def test_UI1_tab_stays_in_the_drawer(self):
        up, down, middle = open_page(self.two(), click("video", "tt:a"), {"do": "key", "key": "Tab", "shift": True}, look(), {"do": "key", "key": "Tab"}, look(),
                                     {"do": "focus", "act": "format", "in": "#drawer"}, {"do": "key", "key": "Tab"}, look())
        self.assertEqual(up["focus"]["act"], "close")
        self.assertEqual(down["focus"]["source"], "tt:a")
        self.assertEqual(middle["focus"]["act"], "format")  # the browser moves on by itself in the middle

    def test_UI1_UI2_a_video_that_is_only_in_edit_style(self):
        lone, other = P.video("ig:lone", platform="instagram", author="@nia", title="One take kitchen tour", views=2_340_000, age=6), P.video("tt:x")
        html = P.page_html([other], [P.film_format("f", [other])], [P.edit_style("s", lone["footage"], [lone])], [lone])
        film, seen = open_page(html, look(), click("view", "edit"), {"do": "each", "act": "video"})
        self.assertEqual(film["videos"], ["tt:x"])
        self.assertEqual([x["id"] for x in seen], ["ig:lone"])
        self.assertEqual(seen[0]["focus"]["href"], lone["url"])
        for part in ("One take kitchen tour", "@nia", "Instagram", "2.3M views", "6d ago"):
            self.assertIn(part, seen[0]["drawer"]["text"])
        self.assertNotIn("Film this format", seen[0]["drawer"]["text"])

    def test_UI2_one_take_and_measured_shots(self):
        def with_cuts(iid, **m):
            v = P.video(iid)
            return {**v, "edit": {"measured": m, "seen": {}}}
        vids = [with_cuts("tt:one", avg_shot_seconds=31.0, cut_count=0), with_cuts("tt:cut", avg_shot_seconds=1.84, cut_count=16), with_cuts("tt:none")]
        seen = open_page(P.page_html(vids, [], [P.edit_style("s", vids[0]["footage"], vids)], vids), click("view", "videos"), {"do": "each", "act": "video"})[0]
        text = {x["id"]: x["drawer"]["text"] for x in seen}
        self.assertRegex(text["tt:one"], "(?i)one take")
        self.assertNotIn("a shot", text["tt:one"])
        self.assertIn("1.8s a shot", text["tt:cut"])
        self.assertNotRegex(text["tt:none"], "(?i)a shot|one take")

    def test_UI3_preset_14_is_real_when_refresh_used_another_window(self):
        """`refresh --days 3` writes formats.json for 3 days. The 14d button must still show what 14 days measured."""
        def docs(days, name):
            v = P.video("tt:" + name, age=1)
            return P.formats_doc([P.film_format(name, [v])], days), P.edit_doc([P.edit_style(name, v["footage"], [v])], [v], days)
        three, fourteen = docs(3, "three"), docs(14, "fourteen")
        windows = {d: {"formats_doc": f, "edit_doc": e, "videos": []} for d, (f, e) in ((3, three), (14, fourteen))}
        film, edit = open_page(niche_page.build_niche_html([], formats_doc=three[0], edit_doc=three[1], windows=windows), look(), click("view", "edit"), look())
        self.assertEqual([d["days"] for d in film["days"] if d["on"]], ["14"])
        self.assertEqual([f["id"] for f in film["formats"]], ["fourteen"])
        self.assertEqual([s["id"] for s in edit["styles"]], ["fourteen"])

    def test_UI2_a_video_of_today_says_how_many_hours(self):
        for age, want in ((5 / 24, "5h ago"), (0, "just now"), (1.2, "1d ago")):
            snap = open_page(P.page_html([P.video("tt:a", age=age)]), click("view", "videos"), click("video"), look())[0]
            self.assertIn(want, snap["drawer"]["text"])

    def test_UI3_which_document_the_14_day_button_shows(self):
        """The given document wins only when it covers 14 days and is not older than the measured one."""
        v = P.video("tt:a", age=1)
        def docs(name, days, made):
            return P.formats_doc([P.film_format(name, [v])], days, made), P.edit_doc([P.edit_style(name, v["footage"], [v])], [v], days, made)
        mf, me = docs("measured", 14, NOW - 3600)
        cases = [((14, NOW), "given"), ((14, NOW - 3600), "given"), ((14, NOW - 7200), "measured"), ((21, NOW), "measured"), ((3, NOW), "measured")]
        jobs = []
        for (days, made), _ in cases:
            f, e = docs("given", days, made)
            jobs.append({"html": niche_page.build_niche_html([], formats_doc=f, edit_doc=e, windows={14: {"formats_doc": mf, "edit_doc": me, "videos": []}}), "steps": [look(), click("view", "edit"), look()]})
        for (_, want), (film, edit) in zip(cases, open_pages(jobs)):
            self.assertEqual(([f["id"] for f in film["formats"]], [s["id"] for s in edit["styles"]]), ([want], [want]))

    def test_UI3_recent_videos_of_a_longer_window(self):
        """An 18 day old video is only in the 21 day results. It is on the page when 21 days are asked for, and only then."""
        new, old = P.video("tt:new", age=1), P.video("tt:old", age=18)
        blank = {"formats_doc": P.formats_doc([]), "edit_doc": P.edit_doc([], [])}
        windows = {14: {**blank, "videos": [P.pack([new])]}, 21: {**blank, "videos": [P.pack([new, old], 21)]}}
        short, long = open_page(niche_page.build_niche_html([P.pack([new])], windows=windows), click("view", "videos"), look(), click("days", 21), look())
        self.assertEqual((short["videos"], sorted(long["videos"])), (["tt:new"], ["tt:new", "tt:old"]))

    def test_UI4_a_file_opened_two_weeks_later(self):
        vids = [P.video(f"tt:{a}", age=a, title=f"Day {a}") for a in (1, 6, 8, 13)]
        html = P.page_html(vids, [P.film_format("f", vids)], [P.edit_style("s", vids[0]["footage"], vids)], vids)
        steps = [look(), click("view", "edit"), look(), click("view", "videos"), look()]
        steps += [click("days", 21), look(), click("view", "edit"), look(), click("view", "film"), look()]
        out = open_page(html, *steps, now=NOW + 14 * DAY)
        for snap in out[:3]:
            self.assertEqual((snap["videos"], snap["formats"], snap["styles"]), ([], [], []))
            self.assertEqual(snap["count"][-1].split()[0], "0")
            self.assertIn("14 days old", snap["results"])  # it says why it is empty
        for snap in out[3:]:
            self.assertEqual(sorted(snap["videos"]), ["tt:1", "tt:6"])
            self.assertIn("15d ago", snap["results"])

    def test_UI4_edges_of_the_window(self):
        vids = [P.video("tt:in", age=14), P.video("tt:out", published_at=NOW - 14 * DAY - 60), P.video("tt:soon", age=-2)]
        self.assertEqual(sorted(open_page(P.page_html(vids), click("view", "videos"), look())[0]["videos"]), ["tt:in", "tt:soon"])

    def test_no_data_at_all(self):
        for html in (niche_page.build_niche_html([]), niche_page.build_niche_html([], formats_doc=None, edit_doc=None, windows={}), P.page_html()):
            steps = []
            for view in VIEWS:
                steps += [click("view", view), look()] + [s for d in PRESETS for s in (click("days", d), look())]
            steps += [click("view", "edit"), click("footage", "interview"), look(), {"do": "fill", "field": "q-about", "value": "me at my desk"}, {"do": "submit"}, look()]
            for snap in open_page(html, *steps):
                self.assertEqual((snap["videos"], snap["formats"], snap["styles"], snap["parseErrors"]), ([], [], [], []))
                self.assertRegex(snap["results"], "(?i)no (film format|edit style|video|recent edit)")
                self.assertNotRegex(snap["results"] + snap["bar"], r"NaN|undefined|null|Infinity")

    def test_UI6_a_javascript_link_is_not_a_link(self):
        v = P.video("tt:bad", url="javascript:alert(document.cookie)", title="Free money")
        snap, seen = open_page(P.page_html([v], [P.film_format("f", [v])]), look(True), {"do": "each", "act": "video"})
        self.assertNotIn("javascript:", re.sub(r"(?s)<script>.*?</script>", "", snap["html"]))
        self.assertIn("Free money", seen[0]["drawer"]["text"])
        self.assertEqual(seen[0]["drawer"]["links"], [])
        self.assertNotIn("javascript:", seen[0]["drawer"]["html"])

    def test_UI7_a_title_that_closes_the_script(self):
        title = "How I use </script><script>alert(1)</script> in HTML"
        v = P.video("tt:x", title=title)
        html = P.page_html([v])
        self.assertEqual(len(re.findall(r"(?i)</script", html)), 1)
        snap, seen = open_page(html, click("view", "videos"), look(True), {"do": "each", "act": "video"})
        self.assertIn(title, snap["results"])
        self.assertIn(title, seen[0]["drawer"]["text"])
        self.assertEqual((snap["alerts"], snap["scripts"], snap["parseErrors"]), ([], 1, []))

    def test_UI7_markup_in_a_number_field(self):
        """Any formats/1 or edit_styles/1 file in the output folder is read, so a field that should be a number can hold text."""
        evil, v = "<img src=x onerror=alert(1)>", P.video("tt:a")
        old = P.film_format("old", [v], evidence=None, creator_count=evil)
        del old["saturation"]
        proof, few = P.evidence_of(), P.evidence_of(hits=4, checked=7, creators=4, hit_creators=2)
        with_sat = lambda key, **kw: P.film_format("f", [v], saturation={**P.saturation_of(), key: evil}, **kw)
        row = {"key": "captions", "label": "Captions", "value": "none", "step": "No captions.", "basis": "seen"}
        pages = {
            "creator_count of a format": ([old], []),
            **{f"{key} of a saturation, {name}": ([with_sat(key, **kw)], []) for key in ("videos", "hit_creators", "creators", "score", "level") for name, kw in (("proven", {}), ("no evidence", {"evidence": None}))},
            **{f"{key} of the evidence, {e['status']}": ([P.film_format("f", [v], evidence={**e, key: evil})], []) for e in (proof, few) for key in ("checked", "hits", "misses", "creators", "hit_creators", "hit_rate", "ordinary_rate", "reasons")},
            "status of the evidence": ([P.film_format("f", [v], evidence={**proof, "status": evil})], []),
            "beats that are one text": ([P.film_format("f", [v], blueprint={"hook_template": "Hook", "visual_structure": "Face", "beats": evil, "payoff": "End"})], []),
            "creator_count of a style": ([], [P.edit_style("s", v["footage"], [v], creator_count=evil, proven=True)]),
            "support of a mechanic": ([], [P.edit_style("s", v["footage"], [v], mechanics=[{**row, "support": evil, "of": 2}])]),
        }
        outs = open_pages([{"html": P.page_html([], f, s, [v]), "steps": [look(True), *([click("format"), look(True), click("close")] if f else []), click("view", "edit"), look(True)]} for f, s in pages.values()])
        added = [name for name, out in zip(pages, outs) if any(snap["handlers"] for snap in out)]
        self.assertEqual(added, [])

    def test_UI8_a_platform_filter_does_not_open_the_footage_gate(self):
        """ES5: talking head edits exist, so an answer from vlogs marked "close" is wrong, whatever the platform filter says."""
        talk = P.video("yt:talk", platform="youtube", footage="talking_head_selfie")
        vlog = P.video("tt:vlog", platform="tiktok", footage="desk_vlog")
        html = P.page_html([], [], [P.edit_style("talk", "talking_head_selfie", [talk]), P.edit_style("vlog", "desk_vlog", [vlog])], [talk, vlog])
        snap = open_page(html, click("view", "edit"), {"do": "choose", "key": "plat", "value": "tiktok"}, click("footage", "talking_head_selfie"), look())[0]
        self.assertNotIn("vlog", [s["id"] for s in snap["styles"]])
        self.assertNotIn("No recent hit uses exactly this footage", snap["results"])

    def test_UI8_a_topic_filter_does_not_open_the_footage_gate(self):
        talk, vlog = P.video("tt:talk", footage="talking_head_selfie", vertical="money"), P.video("tt:vlog", footage="desk_vlog", vertical="food")
        html = P.page_html([], [], [P.edit_style("talk", "talking_head_selfie", [talk]), P.edit_style("vlog", "desk_vlog", [vlog])], [talk, vlog])
        snap, back = open_page(html, click("view", "edit"), click("topic", "food"), click("footage", "talking_head_selfie"), look(), click("topic", "all"), look())
        self.assertEqual((snap["styles"], snap["videos"]), ([], []))
        self.assertNotIn("closest kind", snap["results"])
        self.assertEqual([s["id"] for s in back["styles"]], ["talk"])

    def test_a_new_window_asks_again_and_reset_starts_over(self):
        new, old = P.video("tt:new", age=1), P.video("tt:old", age=18)
        html = P.page_html([], [], [P.edit_style("new", new["footage"], [new]), P.edit_style("old", new["footage"], [old])], [new, old])
        short, long, clean = open_page(html, click("view", "edit"), {"do": "fill", "field": "q-about", "value": "me talking"}, click("footage", new["footage"]), look(), click("days", 21), look(), click("reset"), look())
        self.assertEqual([s["id"] for s in short["styles"]], ["new"])
        self.assertEqual(sorted(s["id"] for s in long["styles"]), ["new", "old"])
        # The window was a filter in force, so it goes back to rest and what was said about the footage stays (UI25).
        self.assertEqual(([f["id"] for f in clean["footage"] if f["on"]], clean["ask"], [d["days"] for d in clean["days"] if d["on"]]),
                         ([new["footage"]], {"about": "me talking", "seconds": "", "speech": ""}, ["14"]))
        self.assertEqual([s["id"] for s in clean["styles"]], ["new"])
        self.assertNotIn("reset", clean["bar"].lower())

    def test_a_late_answer_does_not_replace_a_newer_one(self):
        """Two questions, and the server is slow on the first. The answer to the second stays on the screen."""
        v, w = P.video("tt:a"), P.video("tt:b", footage="interview")
        html = P.page_html([], [], [P.edit_style("s", v["footage"], [v]), P.edit_style("i", "interview", [w])], [v, w])
        answer = lambda sid, r, wait: {"status": 200, "wait": wait, "body": {"status": "ok", "footage": r["footage"], "matches": [{"fit": "exact", "style_id": sid, "proven": False, "reasons": ["1 creator"], "plan": {"steps": []}, "references": [r]}]}}
        say = lambda text, **kw: ({"do": "fill", "field": "q-about", "value": text, **kw}, {"do": "submit", **kw})
        snap = open_page(html, click("view", "edit"), *say("me talking", hurry=True), *say("a podcast", hurry=True), {"do": "key", "key": "Shift"}, look(), url="http://127.0.0.1:8765/niche-research.html", answers={"/api/edit-match": [answer("s", v, 150), answer("i", w, 0)]})[0]
        self.assertEqual((len(snap["asked"]), [s["id"] for s in snap["styles"]]), (2, ["i"]))

    def test_UI8_raw_footage_shorter_than_the_edit(self):
        v = P.video("tt:a")
        html = P.page_html([], [], [P.edit_style("s", v["footage"], [v], typical_seconds=45.0)], [v])
        out = open_page(html, click("view", "edit"), {"do": "fill", "field": "q-sec", "value": "12"}, click("footage", v["footage"]), look(),
                        {"do": "fill", "field": "q-sec", "value": "90"}, {"do": "submit"}, look())
        self.assertIn("Use all 12 seconds.", out[0]["results"])
        self.assertNotIn("Cut down", out[0]["results"])
        self.assertIn("Cut down to about 45 seconds", out[1]["results"])
        self.assertEqual(out[1]["ask"]["seconds"], "90")

    def test_the_server_answers_when_there_is_one(self):
        """The words and the length go to the local API, and its answer is shown with the reasons and the plan."""
        v, w = P.video("tt:a"), P.video("tt:b", footage="interview")
        html = P.page_html([], [], [P.edit_style("s", v["footage"], [v]), P.edit_style("i", "interview", [w])], [v, w])
        answer = {"status": "ok", "footage": "interview", "matches": [{"score": 80, "fit": "close", "style_id": "i", "proven": False, "reasons": ["includes money videos like yours"],
                  "plan": {"target_seconds": 40, "steps": [{"key": "length", "label": "Length", "step": "Cut down to about 40 seconds from your 90 seconds."}]}, "references": [w]}]}
        fill = [{"do": "fill", "field": "q-about", "value": "two people & a dog"}, {"do": "fill", "field": "q-sec", "value": "90"}, {"do": "fill", "field": "q-talk", "value": "0"}]
        url = "http://127.0.0.1:8765/niche-research.html"
        steps = [click("view", "edit"), click("days", 7), *fill, {"do": "submit"}, look()]
        snap = open_page(html, *steps, url=url, answers={"/api/edit-match": {"status": 200, "body": answer}})[0]
        self.assertEqual(len(snap["asked"]), 1)
        path, _, query = snap["asked"][0].partition("?")
        self.assertEqual(path, "/api/edit-match")
        for part in ("days=7", "about=two+people+%26+a+dog", "seconds=90", "speech=0"):
            self.assertIn(part, query.split("&"))
        self.assertEqual([(s["id"], s["videos"]) for s in snap["styles"]], [("i", ["tt:b"])])
        for part in ("from your 90 seconds", "money videos like yours", "One creator so far"):
            self.assertIn(part, snap["styles"][0]["text"])
        self.assertIn("closest kind", snap["results"])
        self.assertEqual([f["id"] for f in snap["footage"] if f["on"]], ["interview"])
        ask = open_page(html, *steps, url=url, answers={"/api/edit-match": {"status": 200, "body": {"status": "need_footage_type", "footage": None, "matches": []}}})[0]
        self.assertEqual((ask["styles"], ask["videos"]), ([], []))
        self.assertIn("Which kind of footage", ask["results"])

    def test_UI10_the_next_words_are_read_again(self):
        """The footage type that the server read from the first words is not sent with the second words."""
        v = P.video("tt:a")
        html = P.page_html([], [], [P.edit_style("s", v["footage"], [v])], [v])
        body = {"status": "ok", "footage": "talking_head_selfie", "inferred": True, "matches": [{"fit": "exact", "style_id": "s", "proven": False, "reasons": ["1 creator"], "plan": {"steps": []}, "references": [v]}]}
        say = lambda text: ({"do": "fill", "field": "q-about", "value": text}, {"do": "submit"}, look())
        first, second = open_page(html, click("view", "edit"), *say("me talking to camera"), *say("a screen recording"), url="http://127.0.0.1:8765/niche-research.html", answers={"/api/edit-match": {"status": 200, "body": body}})
        self.assertEqual([s["id"] for s in first["styles"]], ["s"])
        self.assertEqual(len(second["asked"]), 2)
        self.assertIn("about=a+screen+recording", second["asked"][1])
        self.assertNotIn("footage=", second["asked"][1])

    def test_UI11_no_dead_link(self):
        for there in (True, False):
            snap = open_page(niche_page.build_niche_html([], hot_now=there), look())[0]
            self.assertEqual("hot-now" in snap["hidden"], not there)

    def test_UI8_words_without_a_footage_type_in_a_file(self):
        """ES7: no type given and none known, so it asks. It does not present every edit as an answer."""
        v = P.video("tt:a")
        snap = open_page(P.page_html([], [], [P.edit_style("s", v["footage"], [v])], [v]), click("view", "edit"), {"do": "fill", "field": "q-about", "value": "something nice"}, {"do": "submit"}, look())[0]
        self.assertEqual((snap["styles"], snap["asked"]), ([], []))
        self.assertIn("Which kind of footage", snap["results"])

    def test_UI9_a_saturated_format(self):
        # 60 creators, most of them new, a third gets through, and views fall to a tenth.
        rows = [{"creator": f"c{i}", "views": (90_000 if i < 20 else 9_000) if i % 5 == 0 else 60_000 if i < 20 else 900, "age_days": 9 if i % 5 == 0 else 3} for i in range(60)]
        full = saturation.measure(rows, window_days=14, min_views=50_000)
        self.assertEqual(full["level"], "saturated")
        # 6 creators, all of them get through, and a quarter of the videos miss.
        openly = saturation.measure([{"creator": f"c{i % 6}", "views": 900 if i < 3 else 90_000, "age_days": 9} for i in range(12)], window_days=14, min_views=50_000)
        self.assertEqual(openly["level"], "emerging")
        lucky = saturation.measure([{"creator": f"c{i}", "views": 90_000, "age_days": 2} for i in range(3)], window_days=14, min_views=50_000)
        v = P.video("tt:a")
        fmts = [P.film_format("full", [v], sat=full, score=saturation.opportunity(80, full)), P.film_format("open", [v], sat=openly, score=saturation.opportunity(80, openly)),
                P.film_format("lucky", [v], sat=lucky, evidence=None, score=99.0)]  # an older file: 3 hits, and nobody looked for misses
        self.assertEqual([f.get("evidence", {}).get("status") for f in fmts], ["proven", "proven", None])
        snap, drawer, only, least = open_page(P.page_html([], fmts), look(), click("format", "full"), look(), click("close"), {"do": "choose", "key": "crowd", "value": "saturated"}, look(),
                                              click("reset"), {"do": "choose", "key": "sort", "value": "crowd"}, look())
        self.assertEqual([f["id"] for f in snap["formats"]], ["open", "full", "lucky"])  # the crowded one ranks lower, the one without proof has no rank
        card = snap["formats"][1]
        self.assertIn(f"Saturated {round(full['score'])}/100", card["chips"])
        self.assertEqual(card["terms"]["Creators past 50K"], "20 of 60")
        self.assertIn(f"Emerging {round(openly['score'])}/100", snap["formats"][0]["chips"])
        self.assertEqual(snap["formats"][0]["terms"]["Creators past 50K"], "6 of 6")
        self.assertNotIn("Emerging", snap["formats"][2]["text"])
        self.assertNotRegex(snap["formats"][2]["terms"].get("Creators past 50K", ""), r"\d")
        self.assertIn("Creators who miss", drawer["drawer"]["text"])
        self.assertEqual([f["id"] for f in only["formats"]], ["full"])
        self.assertEqual([f["id"] for f in least["formats"]], ["open", "full", "lucky"])

    def test_UI9_a_format_file_without_saturation_does_not_claim_a_perfect_hit_rate(self):
        """An older formats file has only hits in it. Nobody looked at the misses, so 100% is not known."""
        f = P.film_format("f", [P.video(f"tt:{i}") for i in range(3)], hit_rate_50k=1.0, evidence=None)
        del f["saturation"]
        card = open_page(P.page_html([], [f]), look())[0]["formats"][0]
        self.assertNotRegex(card["text"], r"100 ?%")

    def test_UI12_a_page_of_an_older_file(self):
        """Nothing in it was checked. It says so, and the formats stay on the page as ideas, without a rank."""
        vids = [P.video("tt:a"), P.video("tt:b")]
        fmts = [P.film_format("best", vids[:1], evidence=None, score=99.0), P.unproven_format("few", vids[1:], "only 4 creators post it", "only 3 misses were seen")]
        everything, crowded, back = open_page(P.page_html([], fmts), look(), {"do": "choose", "key": "crowd", "value": "active"}, look(), {"do": "choose", "key": "crowd", "value": "all"}, look())
        for snap in (everything, back):
            self.assertIn(NOTHING, snap["results"])
            self.assertEqual([(s["heading"], sorted(s["formats"])) for s in snap["sections"] if s["formats"]], [(UNPROVEN, ["best", "few"])])
            text = {c["id"]: c["text"] for c in snap["formats"]}
            self.assertIn(NOT_CHECKED, text["best"])
            self.assertIn("only 4 creators post it", text["few"])
            self.assertNotIn("only 3 misses were seen", text["few"])
        self.assertEqual((crowded["formats"], crowded["count"]), ([], ["0 formats"]))

    def test_UI13_an_older_blueprint_has_no_empty_parts(self):
        """Older files have a hook and a picture only. The drawer shows these two, and no empty list or name without a text."""
        old = {"hook_template": "Say the mistake first", "visual_structure": "Face, then proof"}
        plans = [old, {**old, "beats": [], "payoff": ""}, {**old, "beats": None, "payoff": None}]
        fmts = [P.film_format(f"f{i}", [P.video(f"tt:{i}")], blueprint=b) for i, b in enumerate(plans)]
        seen = open_page(P.page_html([], fmts), {"do": "each", "act": "format"})[0]
        self.assertEqual(len(seen), 3)
        for x in seen:
            self.assertEqual(x["drawer"]["numbered"], [])
            self.assertRegex(x["drawer"]["text"], r"Hook\W{0,3}Say the mistake first On screen\W{0,3}Face, then proof")
            self.assertNotRegex(x["drawer"]["text"], "Payoff|undefined|null|NaN")

    def test_filters_counts_and_reset(self):
        money = [P.video("yt:m", platform="youtube", views=300_000, age=4), P.video("tt:n", views=90_000, age=1)]
        food = [P.video("tt:f", vertical="food", views=700_000, age=2)]
        food[0]["numbers"]["outlier"] = 40
        html = P.page_html(money + food, [P.film_format("m", money), P.film_format("f", food, verticals=[{"key": "food", "count": 1}])])
        out = open_page(html, look(), click("topic", "food"), look(), click("reset"), {"do": "choose", "key": "plat", "value": "youtube"}, look(), click("reset"),
                        click("view", "videos"), look(), {"do": "choose", "key": "sort", "value": "newest"}, look(), {"do": "choose", "key": "sort", "value": "times"}, look())
        start, topic, plat, most, newest, breakout = out
        self.assertEqual([v["text"].split()[-6:] for v in start["views"]][0][-1], "next")
        self.assertEqual((len(start["formats"]), start["count"]), (2, ["2 formats"]))
        self.assertEqual(([f["id"] for f in topic["formats"]], topic["count"]), (["f"], ["1 format"]))
        self.assertEqual([(f["id"], f["videos"]) for f in plat["formats"]], [("m", ["yt:m"])])
        self.assertEqual((most["videos"], most["count"]), (["tt:f", "yt:m", "tt:n"], ["3 videos"]))
        self.assertEqual(newest["videos"], ["tt:n", "tt:f", "yt:m"])
        self.assertEqual(breakout["videos"][0], "tt:f")

    def test_from_a_format_to_its_edit_and_from_a_video_to_its_edit(self):
        by_format, by_video = open_page(self.two(), click("format", "f"), click("go-edit"), look(), click("reset"), click("view", "videos"), click("video", "tt:b"), click("go-style"), look())
        self.assertEqual([f["id"] for f in by_format["footage"] if f["on"]], ["talking_head_selfie"])
        self.assertEqual(([s["id"] for s in by_format["styles"]], by_format["hash"]), (["s"], "#edit"))
        self.assertEqual((by_video["title"], by_video["scrolledTo"], by_video["drawer"]["open"]), (by_format["title"], "s", False))

    def test_the_address_opens_the_view(self):
        titles = {}
        for view in VIEWS:
            snap = open_page(self.two(), look(), hash="#" + view)[0]
            titles[view] = snap["title"]
            self.assertEqual(([v["id"] for v in snap["views"] if v["on"]], snap["hash"]), ([view], "#" + view))
        self.assertEqual(len(set(titles.values())), 3)
        odd, moved = open_page(self.two(), look(), click("video", "tt:a"), {"do": "hash", "value": "#videos"}, look(), hash="#nothing")
        self.assertEqual(odd["title"], titles["film"])
        self.assertEqual((moved["title"], moved["drawer"]["open"]), (titles["videos"], False))

    def test_theme_is_remembered_and_a_broken_cover_is_replaced(self):
        first, dark = open_page(self.two(), look(), click("theme"), look())
        self.assertEqual((first["theme"], dark["theme"]), ("light", "dark"))
        self.assertEqual(open_page(self.two(), look(), storage={"ocr-theme": "dark"})[0]["theme"], "dark")
        v = P.video("tt:a", thumbnail_url="thumbs/gone.jpg")
        snap = open_page(P.page_html([v]), click("view", "videos"), {"do": "broken", "sel": "#results img"}, look(True))[0]
        self.assertNotIn("thumbs/gone.jpg", snap["html"].split("<script>")[0])


class RecentGate(unittest.TestCase):
    def test_RC4_page_gate(self):
        rng = random.Random(SEED + 40)
        iso = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        old = fresh = future = 0
        for _ in range(150):
            now = NOW + rng.choice((0, 0.5, 3, 14)) * DAY
            vids = []
            for i in range(rng.randint(1, 12)):
                v = random_video(rng, i, age=rng.uniform(-1, 26))
                v["age_days"] = 0.1  # what the file says is not the age today
                if rng.random() < 0.2:  # dated after the now of this trial, from a second to two days
                    v["published_at"] = int(now) + rng.randint(1, 2 * DAY)
                v["real"] = v["published_at"]
                if rng.random() < 0.3:
                    v["real"], v["published_at"] = rng.choice(((None, None), (None, 0), (None, -3), (None, math.nan), (None, math.inf), (None, "soon"), (None, ""), (v["real"], iso(v["real"])), (v["real"], v["real"] * 1000)))
                vids.append(v)
            days = {k: rng.choice((None, 3, 7, 14, 21, 30, 400)) for k in ("pack", "formats", "edit")}
            limit = {k: min(d or 14, 21) for k, d in days.items()}
            ok = {k: {v["id"] for v in vids if v["real"] is not None and v["real"] <= now and (now - v["real"]) / DAY <= w} for k, w in limit.items()}
            some = lambda: rng.sample(vids, rng.randint(1, len(vids)))
            fmts = [P.film_format(f"f{i}", some()) for i in range(3)]
            fmts[0]["episodes"] = fmts[0].pop("examples")  # the older name of the list
            for f in fmts:
                if rng.random() < 0.8:
                    f["evidence"] = P.evidence_of(rng.randint(0, 9), rng.randint(9, 40), 8, rng.randint(0, 8), note=words(rng.randint(0, 99)))
                else:
                    del f["evidence"]
                f["blueprint"] = {"hook_template": rng.choice(HOSTILE), "visual_structure": rng.choice(HOSTILE), "beats": rng.choices(HOSTILE, k=rng.randint(0, 6)), "payoff": rng.choice(HOSTILE)}
            says = {f["format_id"]: copy.deepcopy([f.get("evidence", "none"), f["blueprint"]]) for f in fmts}
            styles = [P.edit_style(f"s{i}", "interview", some()) for i in range(3)]
            docs = ([P.pack(some(), days["pack"]) for _ in range(2)], P.formats_doc(fmts, days["formats"]), P.edit_doc(styles, vids, days["edit"]))
            before = repr(docs)
            packs, fdoc, edoc = niche_page.gate_recent(*docs, now)
            self.assertEqual(repr(docs), before)
            got = [ids_of(p["references"]) for p in packs]
            self.assertEqual(got, [x for x in ([i for i in ids_of(p["references"]) if i in ok["pack"]] for p in docs[0]) if x])
            listed = lambda f: ids_of(f.get("examples") or f.get("episodes"))
            want = {f["format_id"]: [i for i in listed(f) if i in ok["formats"]] for f in fmts}
            self.assertEqual({f["format_id"]: listed(f) for f in fdoc["formats"]}, {k: x for k, x in want.items() if x})
            for f in fdoc["formats"]:  # fewer videos to show, but the proof and the structure stay as they were measured
                self.assertEqual([f.get("evidence", "none"), f["blueprint"]], says[f["format_id"]])
            self.assertEqual(set(ids_of(edoc["references"])), ok["edit"])
            want = {s["style_id"]: [i for i in s["reference_ids"] if i in ok["edit"]] for s in styles}
            self.assertEqual({s["style_id"]: s["reference_ids"] for s in edoc["styles"]}, {k: x for k, x in want.items() if x})
            by_id = {v["id"]: v for v in vids}
            for v in [r for p in packs for r in p["references"]] + [r for f in fdoc["formats"] for r in f.get("examples") or f["episodes"]] + edoc["references"]:
                self.assertAlmostEqual(v["age_days"], (now - by_id[v["id"]]["real"]) / DAY, delta=0.051)
            for s in edoc["styles"]:
                makers = {by_id[i]["author"].lower() for i in s["reference_ids"]}
                self.assertEqual((s["creator_count"], s["proven"]), (len(makers), len(makers) >= 2))  # ES4 after the gate
            ahead = sum(v["real"] is not None and v["real"] > now for v in vids)
            future += ahead
            old += len(vids) - len(ok["edit"]) - ahead
            fresh += len(ok["edit"])
        self.assertGreater(min(old, fresh), 100)
        self.assertGreater(future, 100)

    def test_RC4_a_video_dated_after_now_is_not_shown(self):
        later, at_now, before = (P.video(name, age=minutes / 1440) for name, minutes in (("later", -5), ("at_now", 0), ("before", 5)))
        self.assertEqual([v["published_at"] - NOW for v in (later, at_now, before)], [300, 0, -300])
        vids, groups = [later, at_now, before], {"all": [later, at_now, before], "only_later": [later]}
        packs, fdoc, edoc = niche_page.gate_recent(
            [P.pack(vids), P.pack([later])],
            P.formats_doc([P.film_format(k, g) for k, g in groups.items()]),
            P.edit_doc([P.edit_style(k, "interview", g) for k, g in groups.items()], vids), NOW)
        self.assertEqual([i for p in packs for i in ids_of(p["references"])], ["at_now", "before"])
        self.assertEqual({f["format_id"]: ids_of(f["examples"]) for f in fdoc["formats"]}, {"all": ["at_now", "before"]})
        self.assertEqual({s["style_id"]: s["reference_ids"] for s in edoc["styles"]}, {"all": ["at_now", "before"]})
        self.assertEqual(ids_of(edoc["references"]), ["at_now", "before"])

    def test_RC4_an_asked_window_wins_and_never_passes_21(self):
        vids = [P.video(f"v{a}", age=a) for a in (2, 5, 10, 18, 22)]
        for asked, want in ((3, 1), (7, 2), (14, 3), (21, 4), (90, 4)):
            packs, fdoc, edoc = niche_page.gate_recent([P.pack(vids, 21)], P.formats_doc([P.film_format("f", vids)], 21), P.edit_doc([P.edit_style("s", "interview", vids)], vids, 21), NOW, asked)
            self.assertEqual([len(packs[0]["references"]), len(fdoc["formats"][0]["examples"]), len(edoc["styles"][0]["reference_ids"])], [want] * 3)
        self.assertEqual(niche_page.gate_recent([], None, None, NOW), ([], None, None))

    def test_RC4_old_files_on_disk(self):
        """load_workspace and load_windows gate at the time of reading, not at the time of writing."""
        vids = [P.video(f"v{a}", age=a) for a in (1, 6, 12)]
        fdoc, edoc = P.formats_doc([P.film_format("f", vids)]), P.edit_doc([P.edit_style("s", "interview", vids)], vids)
        with tempfile.TemporaryDirectory() as out:
            entry = {"formats": fdoc, "edit_styles": edoc, "videos": P.pack(vids)}
            for name, doc in (("formats", fdoc), ("edit_styles", edoc), ("recent_videos", P.pack(vids)), ("windows", {"schema": "windows/1", "generated_at": NOW, "windows": {str(p): entry for p in PRESETS}})):
                refresh.write_json(os.path.join(out, name + ".json"), doc)
            for wait, by_preset, plain in ((0, {3: 1, 7: 2, 14: 3, 21: 3}, 3), (5, {3: 0, 7: 1, 14: 2, 21: 3}, 2), (21, {3: 0, 7: 0, 14: 0, 21: 0}, 0)):
                now = NOW + wait * DAY
                packs, f, e = niche_page.load_workspace(out, now)
                self.assertEqual([sum(len(p["references"]) for p in packs), sum(len(x["examples"]) for x in f["formats"]), len(e["references"])], [plain] * 3)
                windows = niche_page.load_windows(out, now)
                self.assertEqual(set(windows), set(PRESETS))
                for p, n in by_preset.items():
                    w = windows[p]
                    self.assertEqual([sum(len(x["references"]) for x in w["videos"]), sum(len(x["examples"]) for x in w["formats_doc"]["formats"]), len(w["edit_doc"]["references"]), len(w["edit_doc"]["styles"])], [n, n, n, int(n > 0)], (wait, p))

    def test_files_that_are_missing_or_broken(self):
        with tempfile.TemporaryDirectory() as out:
            self.assertEqual(niche_page.load_windows(out, NOW), {})
            self.assertEqual(niche_page.load_workspace(out, NOW), ([], None, None))
            for raw in ("{", "[]", '{"schema": "windows/9", "windows": {"14": {}}}', '{"schema": "windows/1", "windows": []}'):
                with open(os.path.join(out, "windows.json"), "w", encoding="utf8") as f:
                    f.write(raw)
                self.assertEqual(niche_page.load_windows(out, NOW), {})


TITLES = ("3 mistakes killing your savings", "How to set up a home studio tutorial", "Stop doing this with your money", "I tried this for 30 days")
VISUALS = ("talking head", "screen recording or app demo", "vlog or day in the life", "podcast or interview clip")


class RefreshWritesRealWindows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = os.path.join(tmp.name, "out")
        before = D.DB_PATH
        D.DB_PATH = os.path.join(tmp.name, "store.sqlite")
        self.addCleanup(setattr, D, "DB_PATH", before)
        self.db = D.connect()
        self.addCleanup(self.db.close)

    def fill(self, rng, n):
        for table in ("items", "snapshots", "descriptions", "edit_signals"):
            self.db.execute(f"DELETE FROM {table}")
        for i in range(n):
            P.store_video(self.db, f"tt:{i}", f"maker{rng.randint(0, 5)}", rng.uniform(0, 24), rng.randint(20_000, 900_000), rng.choice(TITLES),
                          visual=rng.choice(VISUALS[:2] * 2 + VISUALS), shot=rng.choice((1.0, 2.0, 8.0)))
        self.db.commit()

    def engines(self, days):
        """What the two engines say about this window alone, with nothing shared."""
        return json.loads(json.dumps([formats.discover_formats(formats.load_items_from_db(self.db), now_ts=NOW, max_age_days=days),
                                      edit_styles.build(formats.load_items_from_db(self.db), now_ts=NOW, max_age_days=days)]))

    def test_RC5_windows_are_real(self):
        rng = random.Random(SEED + 50)
        sizes = set()
        for _ in range(8):
            self.fill(rng, rng.randint(12, 45))
            refresh.build(self.db, self.out, now_ts=NOW, copy_thumbs=False)
            with open(os.path.join(self.out, "windows.json"), encoding="utf8") as f:
                doc = json.load(f)
            self.assertEqual((doc["schema"], doc["generated_at"], set(doc["windows"])), ("windows/1", NOW, {str(p) for p in PRESETS}))
            for p in PRESETS:
                got, want = doc["windows"][str(p)], self.engines(p)
                self.assertEqual([got["formats"], got["edit_styles"]], want, p)
                self.assertTrue(all((NOW - v["published_at"]) / DAY <= p and v["numbers"]["views"] >= 50_000 for v in got["videos"]["references"]))
                sizes.add((p, len(want[0]["formats"])))
            for name, k in (("formats.json", 0), ("edit_styles.json", 1)):
                with open(os.path.join(self.out, name), encoding="utf8") as f:
                    self.assertEqual(json.load(f), self.engines(14)[k])
            with open(os.path.join(self.out, "recent_videos.json"), encoding="utf8") as f:
                self.assertEqual(json.load(f), doc["windows"]["14"]["videos"])
        self.assertGreater(len(sizes), 6)  # the windows did differ

    def test_RC5_a_format_of_three_days_is_not_fourteen_days_with_rows_hidden(self):
        for i in range(4):
            P.store_video(self.db, f"tt:new{i}", f"n{i}", 1 + i * 0.5, 100_000, TITLES[0])
            P.store_video(self.db, f"tt:old{i}", f"o{i}", 9 + i, 900_000, TITLES[0])
        self.db.commit()
        refresh.build(self.db, self.out, now_ts=NOW, copy_thumbs=False)
        with open(os.path.join(self.out, "windows.json"), encoding="utf8") as f:
            w = json.load(f)["windows"]
        self.assertEqual([(f["median_views"], f["creator_count"]) for f in w["3"]["formats"]["formats"]], [(100_000, 4)])
        self.assertEqual([(f["median_views"], f["creator_count"]) for f in w["14"]["formats"]["formats"]], [(500_000, 8)])

    def test_recent_videos_are_not_filled_by_one_creator_or_by_reposts(self):
        for i in range(8):
            P.store_video(self.db, f"tt:busy{i}", "busy", 1 + i, 800_000 + i, TITLES[0])
        P.store_video(self.db, "tt:other", "other", 2, 60_000, TITLES[1])
        P.store_video(self.db, "tt:meme", "memes", 2, 5_000_000, "Funniest meme compilation of the week")
        self.db.commit()
        self.assertTrue(next(formats.extract_format_fingerprint(i) for i in formats.load_items_from_db(self.db) if i["id"] == "tt:meme")["excluded"])
        got = refresh.recent_videos(formats.load_items_from_db(self.db), now_ts=NOW)["references"]
        self.assertEqual(sorted(v["id"] for v in got), ["tt:busy5", "tt:busy6", "tt:busy7", "tt:other"])

    @needs_node
    def test_RC5_the_page_belongs_to_the_time_of_the_refresh(self):
        """now_ts decides, not the clock of the computer: a refresh as of last spring has the videos of last spring."""
        then = NOW - 250 * DAY
        for i in range(4):
            P.store_video(self.db, f"tt:{i}", f"m{i}", 1 + i, 90_000, TITLES[0], now=then)
        self.db.commit()
        refresh.build(self.db, self.out, now_ts=then, copy_thumbs=False)
        with open(os.path.join(self.out, "niche-research.html"), encoding="utf8") as f:
            html = f.read()
        film, edit, videos = open_page(html, look(), click("view", "edit"), look(), click("view", "videos"), look(), now=then)
        self.assertEqual((len(film["formats"]), len(edit["styles"]), sorted(videos["videos"])), (1, 1, [f"tt:{i}" for i in range(4)]))
        self.assertEqual(open_page(html, click("view", "videos"), look())[0]["videos"], [])

    def shown_on_the_page(self):
        with open(os.path.join(self.out, "niche-research.html"), encoding="utf8") as f:
            html = f.read()
        out = open_page(html, *[s for p in PRESETS for s in (click("days", p), click("view", "film"), look(), click("view", "edit"), look())])
        return {p: ([f["id"] for f in out[2 * k]["formats"]], sorted(s["id"] for s in out[2 * k + 1]["styles"])) for k, p in enumerate(PRESETS)}

    def expected_on_the_page(self):
        want = {}
        for p in PRESETS:
            fdoc, edoc = self.engines(p)
            want[p] = ([f["format_id"] for f in fdoc["formats"]], sorted(s["style_id"] for s in edoc["styles"]))
        return want

    @needs_node
    def test_UI3_the_written_page_shows_the_engines_answer_for_each_window(self):
        self.fill(random.Random(SEED + 51), 60)
        refresh.build(self.db, self.out, now_ts=NOW, copy_thumbs=False)
        want = self.expected_on_the_page()
        self.assertGreater(len({repr(x) for x in want.values()}), 2)
        self.assertEqual(self.shown_on_the_page(), want)

    @needs_node
    def test_UI3_refresh_for_3_days_keeps_the_14_day_button_real(self):
        self.fill(random.Random(SEED + 51), 60)
        refresh.build(self.db, self.out, now_ts=NOW, max_age_days=3, copy_thumbs=False)
        self.assertEqual(self.shown_on_the_page(), self.expected_on_the_page())


if __name__ == "__main__":
    unittest.main()
