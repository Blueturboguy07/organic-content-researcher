"""How recent Instagram talking reels use sound: music level, which effects, and on what.

The measurements are made elsewhere. This file takes them in and sums up the recent ones.
"""
from __future__ import annotations

import argparse
import calendar
import json
import math
import os
import re
import statistics
import sys
import time
from collections import Counter

from . import recency, refresh

SCHEMA = "sound-habits/1"
FILE = "sounds.json"
MIN_REELS, MIN_CREATORS = 10, 5  # fewer say nothing about a habit
KIND_REELS, KIND_CREATORS = 3, 3
KINDS = (("whoosh", r"whoosh|swoosh|swish"), ("riser", r"riser"), ("pop", r"\bpop"), ("chime", r"chime|ding\b|bell|notification"),
         ("click", r"click|\btap\b"), ("boom", r"boom|impact|\bhit\b|thud|bass drop"))
ON = {"speech moment": "a spoken moment, nothing new on screen", "drawn_graphic": "a drawn graphic", "full_clip": "a full clip", "screenshot": "a screenshot",
      "text_pop": "a text pop", "text": "a text pop", "list": "a list line", "full_picture": "a full picture", "title": "a title", "cutout": "a cutout", "zoom": "a zoom",
      "number": "a number", "cut": "a cut", "logo": "a logo", "sticker": "a sticker", "meme": "a meme"}
_CODE = re.compile(r"[A-Za-z0-9_-]{5,20}")


def kind_of(name) -> str:
    """The kind of an effect from its name. The first kind that fits, else "other"."""
    return next((k for k, rx in KINDS if re.search(rx, str(name or "").lower())), "other")


def _num(v):
    try:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
    except OverflowError:
        return None


def _day(text):
    """The start of that day, so a reel never counts as newer than it is."""
    try:
        return calendar.timegm(time.strptime(str(text), "%Y-%m-%d"))
    except ValueError:
        return None


def take_in(reels, events) -> list[dict]:
    """One row for each measured reel with a known day and length. `reels`: code, creator, day. `events`: what was measured in it."""
    known = {r["reel"]: r for r in reels if isinstance(r, dict) and isinstance(r.get("reel"), str)}
    out = {}
    for m in events:
        code = m.get("reel") if isinstance(m, dict) else None
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            continue
        out.pop(code, None)  # the last row of a reel counts
        r = known.get(code) or {}
        who = r["creator"].strip().lstrip("@").lower() if isinstance(r.get("creator"), str) else ""
        day, length = _day(r.get("posted")), _num(m.get("length_s"))
        if day is None or not length or length <= 0 or not who:
            continue
        found = m.get("events") if isinstance(m.get("events"), list) else []
        found = [e for e in found if isinstance(e, dict)]
        out[code] = {
            "id": f"ig:{code}", "url": f"https://www.instagram.com/reel/{code}/", "author": who, "published_at": day, "seconds": length,
            "music": m.get("music") is True, "music_db": _num(m.get("music_db_vs_voice")) if m.get("music") is True else None,
            "memes": sum(1 for e in found if e.get("kind") == "meme"),
            "effects": [{"kind": kind_of(e.get("name")), "at": _num(e.get("start_s")), "on": e["on_kind"] if isinstance(e.get("on_kind"), str) and e["on_kind"] in ON else None,
                         "feeling": re.findall(r"[a-z]{4,20}", str(e.get("feeling") or "").lower())[:4], "db": _num(e.get("level_db_vs_voice"))}
                        for e in found if e.get("kind") == "effect" and _num(e.get("start_s")) is not None and 0 <= e["start_s"] <= length],
        }
    return sorted(out.values(), key=lambda r: r["id"])


def _under(values):
    """Whole dB under the voice, the middle value. None when nothing was measured."""
    got = [v for v in values if v is not None]
    return round(-statistics.median(got)) if got else None


def summary(rows, *, now_ts, days=recency.DEFAULT_MAX_AGE_DAYS) -> dict | None:
    """The habits of the reels of the last 21 days. None when there are too few. The example links are at most `days` old."""
    rows = [r for r in rows or [] if recency.can_show(r["published_at"], now_ts, recency.HARD_MAX_AGE_DAYS)]
    people = {r["author"] for r in rows}
    if len(rows) < MIN_REELS or len(people) < MIN_CREATORS:
        return None
    ages = [recency.age_days(r["published_at"], now_ts) for r in rows]
    kinds = []
    for kind, _ in KINDS:
        hits = [(r, e) for r in rows for e in r["effects"] if e["kind"] == kind]
        reels, who = {r["id"] for r, _ in hits}, {r["author"] for r, _ in hits}
        if len(reels) < KIND_REELS or len(who) < KIND_CREATORS:
            continue
        on = Counter(e["on"] for _, e in hits if e["on"])
        felt = Counter(w for _, e in hits for w in set(e["feeling"]))
        seen, examples = set(), []
        for r, e in sorted(hits, key=lambda h: (-h[0]["published_at"], h[0]["id"], h[1]["at"])):
            if r["author"] not in seen and recency.can_show(r["published_at"], now_ts, days):
                seen.add(r["author"])
                examples.append({"id": r["id"], "url": r["url"], "creator": r["author"], "platform": "instagram",
                                 "age_days": round(recency.age_days(r["published_at"], now_ts), 1), "at_second": math.floor(e["at"] * 10) / 10})
        kinds.append({"kind": kind, "times": len(hits), "reels": len(reels), "creators": len(who),
                      "used_on": [{"on": ON[k], "times": n} for k, n in sorted(on.items(), key=lambda x: (-x[1], x[0]))[:3]],
                      "feeling": [w for w, n in sorted(felt.items(), key=lambda x: (-x[1], x[0])) if n > 1][:3],
                      "db_under_voice": _under(e["db"] for _, e in hits), "examples": examples[:2]})
    kinds.sort(key=lambda k: (-k["times"], k["kind"]))
    return {"platform": "instagram", "reels": len(rows), "creators": len(people), "newest_days": round(min(ages), 1), "oldest_days": round(max(ages), 1),
            "music": {"reels": sum(1 for r in rows if r["music"]), "db_under_voice": _under(r["music_db"] for r in rows)},
            "effects": {"per_minute": round(statistics.median(len(r["effects"]) * 60 / r["seconds"] for r in rows), 1), "reels": sum(1 for r in rows if r["effects"])},
            "meme_pictures": {"times": sum(r["memes"] for r in rows), "reels": sum(1 for r in rows if r["memes"])}, "kinds": kinds,
            "note": "A chosen set of talking reels, not a random one. A model named the effects and feelings, and nobody listened to check. "
                    "Quiet effects under music may be missing. The level of an effect includes the music under it."}


def stored(out_dir=refresh.OUT, *, now_ts, days=recency.DEFAULT_MAX_AGE_DAYS) -> dict | None:
    """The summary of what was taken in. None when there is nothing, too little, or a damaged file."""
    try:
        with open(os.path.join(out_dir, FILE), encoding="utf8") as fh:
            doc = json.load(fh)
        return summary(doc["reels"], now_ts=now_ts, days=days) if doc["schema"] == SCHEMA else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return None


def text(s) -> list[str]:
    m, lines = s["music"], [f"Sound in {s['reels']} Instagram talking reels of {s['creators']} creators, {s['newest_days']:g} to {s['oldest_days']:g} days old. {s['note']}"]
    lines.append(f"   Music: in {m['reels']} of {s['reels']}" + (f", about {m['db_under_voice']} dB under the voice." if m["db_under_voice"] is not None else "."))
    lines.append(f"   Effects: in {s['effects']['reels']} of {s['reels']}, {s['effects']['per_minute']:g} a minute in the middle reel.")
    lines.append(f"   Meme pictures: {s['meme_pictures']['times']} in {s['meme_pictures']['reels']} of {s['reels']} reels.")
    for k in s["kinds"]:
        on = ", ".join(f"{u['on']} ({u['times']})" for u in k["used_on"])
        lines.append(f"   {k['kind']}: {k['times']} times in {k['reels']} reels" + (f". On: {on}" if on else "") + (f". Feels: {', '.join(k['feeling'])}" if k["feeling"] else "")
                     + (f". Peak {k['db_under_voice']} dB under the voice" if (k["db_under_voice"] or 0) > 0 else ""))
        lines += [f"   - {v['creator']} at {v['at_second']:g}s, {v['age_days']:g}d ago: {v['url']}" for v in k["examples"]]
    return lines


def _lines(path):
    with open(path, encoding="utf8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher sounds", description=__doc__.split("\n")[0])
    p.add_argument("folder", help="Folder with reels.jsonl and events.jsonl")
    p.add_argument("--out-dir", default=refresh.OUT)
    try:
        ns = p.parse_args(argv)
        rows = take_in(_lines(os.path.join(ns.folder, "reels.jsonl")), _lines(os.path.join(ns.folder, "events.jsonl")))
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2
    except (OSError, ValueError) as ex:
        print(f"could not read the measurements: {ex}", file=sys.stderr)
        return 2
    if not rows:
        print("no measured reel with a day and a length in that folder. Nothing was changed.", file=sys.stderr)
        return 1
    os.makedirs(ns.out_dir, exist_ok=True)
    path = os.path.join(ns.out_dir, FILE)
    with open(path + ".tmp", "w", encoding="utf8") as fh:
        json.dump({"schema": SCHEMA, "reels": rows}, fh)
    os.replace(path + ".tmp", path)
    s = summary(rows, now_ts=time.time())
    print(f"Took in {len(rows)} reels. " + (f"{s['reels']} are recent enough to use." if s else "Too few are recent enough to use."))
    return 0
