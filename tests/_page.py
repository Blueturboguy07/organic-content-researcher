"""Helpers for the research page tests: build page inputs, then open the page in node and use it like a person."""
from __future__ import annotations

from tests import _safe_env

import json
import math
import os
import re
import shutil
import subprocess
import unittest

from researcher import db as D, niche_page

NODE = shutil.which("node")
DOM = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_page_dom.js")
needs_node = unittest.skipUnless(NODE, "node is not installed, so the script of the page cannot run")

NOW = 1797940800  # 2026-12-22 12:00:00 UTC
DAY = 86400
PRESETS = (3, 7, 14, 21)
VIEWS = ("film", "edit", "videos")
FILE_URL = "file:///Users/someone/out/niche-research.html"
STATIC_HREFS = {"data:,", "/setup", "/hot-now.html"}  # written by the page itself, not by the data
PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok"}


def open_pages(jobs, timeout=100):
    """Run each job in the page stand-in. Returns the list of looks for each job. A page error fails the test."""
    full = [{"now": NOW, "url": FILE_URL, **j} for j in jobs]
    done = subprocess.run([NODE, DOM], input=json.dumps({"jobs": full}), capture_output=True, text=True, timeout=timeout,
                          env=_safe_env.subproc_env(), encoding="utf8")
    if done.returncode:
        raise AssertionError("node failed: " + done.stderr[-2000:])
    out = json.loads(done.stdout)
    bad = [r["error"] for r in out if not r["ok"]]
    if bad:
        raise AssertionError("the page script failed: " + bad[0][:2000])
    return [r["out"] for r in out]


def open_page(html, *steps, **job):
    return open_pages([{"html": html, "steps": list(steps), **job}])[0]


def look(full=False):
    return {"do": "look", "full": full}


def click(act, iid=None, **kw):
    step = {"do": "click", "act": act, **kw}
    if iid is not None:
        step["id"] = str(iid)
    return step


def words(i):
    """A word that is unique for i, has no digit, and is not part of the word of another number."""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(97 + r) + s
    return "zq" + s + "qz"


def video(iid, *, now=NOW, age=2.0, url=None, **kw):
    """A stored recent hit as refresh writes it. Numbers that the drawer must not show have odd values."""
    platform = kw.get("platform", "tiktok")
    v = {
        "id": iid, "platform": platform, "url": f"https://www.{platform}.com/v/{iid}" if url is None else url, "author": "maker",
        "title": "How I plan my week", "thumbnail_url": None, "published_at": None if age is None else int(now - age * DAY),
        "duration": 31.0, "content_type": "talking_head", "vertical": "money", "footage": "talking_head_selfie",
        "hook_quote": "", "what_happens": "", "views": 120_000,
        "numbers": {"likes": 98_765, "comments": 4_321, "outlier": 7.7, "breakout_score": 66.6, "engagement": 0.0813, "author_followers": 55_555},
        "edit": {"measured": {"avg_shot_seconds": 2.5, "cut_count": 11, "cuts_in_first_3s": 1, "silence_ratio": 0.03, "loudness_lufs": -13.7},
                 "seen": {"caption_style": "word_by_word", "hook_edit": "result_first"}, "pace": "brisk"},
        **kw,
    }
    v["numbers"] = {**v["numbers"], "views": v["views"]}
    return v


def saturation_of(hits=9, videos=12, creators=8, hit_creators=6, level="active", score=41.0, **kw):
    return {"schema": "saturation/1", "level": level, "score": score, "confidence": 0.6, "creators": creators, "videos": videos,
            "hits": hits, "hit_creators": hit_creators, "window_days": 14, "rank_multiplier": 1.0,
            "parts": {"supply": 0.5, "entrants": 0.4, "decay": None, "dilution": 1 - hit_creators / creators if hits < videos else None},
            "why": "Several creators posted these.", **kw}


def evidence_of(hits=9, checked=12, creators=8, hit_creators=6, *, rate=None, ordinary=0.2, coverage=0.9, **kw):
    """Evidence with the status that rules EV2 and EV4 give these numbers. Without `rate`, every creator only hits or only misses."""
    p, n, zz = min(hits / checked, hit_creators / creators) if rate is None else rate, creators, 1.28 ** 2
    low = max(0.0, (p + zz / (2 * n) - 1.28 * math.sqrt(p * (1 - p) / n + zz / (4 * n * n))) / (1 + zz / n))
    gates = ((checked >= 12, f"only {checked} videos were checked"), (creators >= 5, f"only {creators} creators post it"),
             (hit_creators >= 3, f"only {hit_creators} creators passed the floor"), (checked - hits >= 3, f"only {checked - hits} misses were seen"),
             (coverage >= 0.5, "too few videos were checked"), (low > ordinary, "it does not beat an ordinary video for sure"))
    reasons = [why for ok, why in gates if not ok]
    return {"status": "unproven" if reasons else "proven", "checked": checked, "hits": hits, "misses": checked - hits, "creators": creators, "hit_creators": hit_creators,
            "hit_rate": round(hits / checked, 4), "creator_hit_rate": round(p, 4), "low": round(low, 4), "ordinary_rate": ordinary, "coverage": coverage, "reasons": reasons, **kw}


def film_format(fid, videos, *, sat=None, score=70.0, evidence=True, **kw):
    """A format as the engine writes it. Its evidence has the numbers of its saturation, so the default one is proven.

    An unproven one has no score and no level (EV5). evidence=None is an older file: a score and a level, but no evidence
    and no median of the hits alone (EV7).
    """
    sat = saturation_of() if sat is None else sat
    if evidence is True:
        evidence = evidence_of(sat["hits"], sat["videos"], sat["creators"], sat["hit_creators"])
    if evidence is not None:
        kw = {"evidence": evidence, "median_hit_views": 150_000, **kw}
        if evidence["status"] != "proven":
            score, sat = None, {**sat, "level": "unproven", "score": None}
    return {
        "format_id": fid, "format_key": "key|" + fid, "format_label": "Format " + fid, "archetype": "talking_head",
        "repeatability_mode": "cross_creator_format", "opportunity_score": score, "consistency_score": score,
        "saturation": sat, "verticals": [{"key": "money", "count": len(videos)}], "hit_rate_50k": 0.75,
        "creator_count": len({v["author"] for v in videos}), "median_views": 120_000, "platforms": sorted({v["platform"] for v in videos}),
        "blueprint": {"hook_template": "Say the mistake first", "visual_structure": "Face, then proof",
                      "beats": ["Name the mistake", "Show the bill", "Do the swap"], "payoff": "The new total"}, "examples": videos, **kw,
    }


def unproven_format(fid, videos, *reasons, **kw):
    """A checked format with too little proof. `reasons` are the texts of the evidence, the first one goes on the card."""
    few = evidence_of(hits=4, checked=7, creators=4, hit_creators=2)
    return film_format(fid, videos, evidence={**few, "reasons": list(reasons) or few["reasons"]}, **kw)


def formats_doc(formats, days=14, now=NOW):
    return {"schema": "formats/1", "generated_at": now, "max_age_days": days, "min_views": 50_000, "formats": formats}


def edit_style(sid, footage, refs, **kw):
    n = len(refs)
    return {
        "style_id": sid, "footage": footage, "pace": "brisk", "caption_family": "spoken", "label": "Edit " + sid,
        "creator_count": len({r["author"] for r in refs}), "proven": n > 1, "median_views": 120_000, "newest_age_days": 1, "typical_seconds": 30.0,
        "median_shot_seconds": 2.5, "verticals": ["money"], "reference_ids": [r["id"] for r in refs],
        "mechanics": [{"key": "cadence", "label": "Cut rhythm", "value": "2.5s a shot", "step": "Change the picture about every 2.5 seconds.", "basis": "measured", "support": n, "of": n},
                      {"key": "captions", "label": "Captions", "value": "word by word", "step": "Caption the speech one or two words at a time.", "basis": "seen", "support": n, "of": n},
                      {"key": "audio", "label": "Sound", "value": "3% silence", "step": "Keep short pauses.", "basis": "measured", "support": n, "of": n}], **kw,
    }


def edit_doc(styles, refs, days=14, now=NOW):
    return {"schema": "edit_styles/1", "generated_at": now, "max_age_days": days, "min_views": 50_000, "footage_types": [], "styles": styles, "references": refs}


def pack(videos, days=14, now=NOW):
    return {"schema": "references/1", "niche": "All topics", "generated_at": now, "max_age_days": days, "status": "ok", "rejected": {}, "references": videos}


def page_html(videos=(), formats=(), styles=(), refs=(), windows=None, **kw):
    return niche_page.build_niche_html([pack(list(videos))] if videos else [], formats_doc=formats_doc(list(formats)),
                                       edit_doc=edit_doc(list(styles), list(refs)), windows=windows, **kw)


def squash(s):
    return re.sub(r"\s+", " ", str(s)).strip()


def shown_views(text):
    """(number, rounding error) of the first "215K views" in a text."""
    m = re.search(r"(\d+(?:\.\d+)?) ?([KM]?) views", text)
    if not m:
        raise AssertionError("no views in: " + text[:300])
    unit = {"": 1, "K": 1e3, "M": 1e6}[m.group(2)]
    return float(m.group(1)) * unit, unit * (0.05 if unit == 1e6 else 0.5) + 1e-6


def shown_age(text):
    """(age in days, rounding error) of the first "4d ago", "5h ago" or "just now"."""
    m = re.search(r"(\d+) ?([dh]) ago|(just now)", text)
    if not m:
        raise AssertionError("no age in: " + text[:300])
    if m.group(3):
        return 0.0, 1 / 24
    return (float(m.group(1)), 0.5 + 1e-6) if m.group(2) == "d" else (float(m.group(1)) / 24, 0.5 / 24 + 1e-6)


def store_video(db, iid, author, age, views, title, *, now=NOW, visual="talking head", shot=2.0, captions="word_by_word", seconds=30.0, **kw):
    """Put one video in a store with everything both engines read: numbers, a description from frames, a measured edit."""
    D.upsert_item(db, 1, {"id": iid, "kind": "video", "platform": "tiktok", "url": f"https://www.tiktok.com/@{author}/video/{iid}", "author": author, "title": title, "text": "", "author_followers": 10_000,
                          "published_at": None if age is None else round(now - age * DAY), "duration": seconds, "metrics": {"views": views}, "extra": {}, "fetched_at": now, **kw})
    desc = {"visual": visual, "is_original_creator": True, "speaker_on_camera": True, "edit": {"caption_style": captions, "hook_edit": "result_first", "overlays": [], "setting": "desk"}}
    db.execute("INSERT OR REPLACE INTO descriptions VALUES(?,?,?,?,?)", (iid, json.dumps(desc), "m", 6, now))
    sig = {"duration_seconds": seconds, "has_audio": True, "cut_count": round(seconds / shot) - 1, "cuts_in_first_3s": 2, "avg_shot_seconds": shot, "first_cut_seconds": 1.0, "loudness_lufs": -14, "silence_ratio": 0.02}
    db.execute("INSERT OR REPLACE INTO edit_signals VALUES(?,?,?)", (iid, json.dumps(sig), now))
