"""The library of film formats: structures found in the readings, each one something a stranger could film.

Two model steps, both on text only and both without views, likes or account names:

  build    group the structures that readings describe into named formats. A format is a structure (hook, what is on
           screen, beats, payoff), never a topic. A new build adds to the library, and `--fresh` starts it again.
  assign   give every reading one format of the library, or none. Hits and misses go through the same question.

What the code checks: known keys only, no editing advice in a film format (rule F4), no empty structure.
Rules FL1 to FL3 in docs/INVARIANTS.md.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

from . import db as D, format_reader, llm
from .util import now

NONE = "none"
GROUP_SIZE = 260    # readings for each grouping call
ASSIGN_SIZE = 60    # readings for each assignment call
MAX_FORMATS = 70
# Words of the edit, not of the filming. "Cut" alone is not one of them: a cook cuts bread and a tailor cuts cloth.
_EDIT_WORDS = re.compile(
    r"\b(?:(?:jump|quick|fast|hard|smash|match|rapid|snappy)[\s-]?cuts?\b"
    r"|cuts?\s+(?:to\s+(?!(?:the\s+|a\s+)?(?:bone|size|length|fit|shape|quick|edge|line|mark|cent(?:er|re)|core|width|depth)\b)(?:a|an|the|your|black|b-?roll|another)\b"
    r"|fast\b|quickly\b|back\s+(?:to|and\s+forth)\b|(?:between|away\s+to)\s+(?:the\s+)?(?:shots?|angles?|clips?|scenes?|faces?|frames?|speakers?|two)\b"
    r"|(?:on\s+)?(?:every|each)\s+(?:\w+\s+){0,3}(?:seconds?|beats?|shots?|words?|sentences?)\b|on\s+(?:the\s+)?(?:beats?|action)\b"
    r"|(?:out\s+)?(?:the\s+|every\s+|all\s+)?(?:pauses?|silences?|dead\s+air|filler|breaths?)\b)"
    r"|caption(?:s|ed)?\b|subtitles?\b|zoom(?:s|ed|ing)?\b|transitions?\b|overlay(?:s|ed)?\b|voice[\s-]?over\b"
    r"|speed(?:s|ed|ing)?\s+(?:up\s+the\s+(?:clip|footage|video)|ramp)|b-?roll\b|montage\b|sound\s+effects?\b|soundtrack\b"
    r"|(?:add|put|use|set|lay|drop)\s+(?:\w+[\s-]+){0,3}(?:music|songs?|audio|beat)\b|play\s+(?:\w+[\s-]+){0,3}(?:music|songs?|audio|beat)\s+(?:under|over|behind|beneath|throughout|in\s+the\s+background)\b"
    r"|(?:background|trending|upbeat)\s+(?:music|songs?|audio|sounds?)\b)",
    re.IGNORECASE)

BUILD_PROMPT = """Below are structures of real short videos, one per line: number | kind of picture | name | hook | on screen | beats | payoff.
Group them into repeatable FILM FORMATS that several different videos share.

A film format is a structure that a stranger could film tomorrow about another subject. It is never a topic.
Wrong: "Cooking video", "Fitness tips", "Hands-on food". Right: "Finished dish first, then the steps by hand",
"Two versions tested, one winner named", "Stranger on the street answers one money question".
Split a broad kind into the real structures inside it. Two videos belong together only when the hook, the picture and the
order of the beats are the same. Leave out a structure that only one or two lines show, adverts and random moments.
Do not write advice about cutting, captions, zooms, music or transitions. Say only what to film and in what order.
{known}
Reply with one JSON array and nothing else, at most {most} objects, the most common first:
[{{"name": "4 to 8 plain words that show the structure", "hook": "what to film or say in the first 2 seconds, as an instruction",
"on_screen": "who or what to film, from where, in how many places", "beats": ["3 to 5 short filming steps in order"],
"payoff": "what the viewer gets at the end", "test": "how to tell in one look that a video is this format and not a close one",
"lines": [numbers of the lines that are this format]}}]

{lines}"""

MERGE_PROMPT = """These film formats were found in separate groups of videos, so some are the same format in other words.
Merge the ones a creator would film in the same way. Keep the ones that differ in hook, picture or order of beats.
Keep names plain: the structure, never a topic. No advice about cutting, captions, zooms, music or transitions.
Reply with one JSON array and nothing else, at most {most} objects, each with the same fields
(name, hook, on_screen, beats, payoff, test). For a merged format write one clear version.

{formats}"""

ASSIGN_PROMPT = """Give each video below the one film format it follows, or "none".
A video follows a format only when its hook, its picture and the order of its beats match. The same topic is not enough.
When no format clearly fits, answer "none". "none" is a normal answer. Do not force a fit.

Film formats, as key: name. test
{formats}

Videos, as number | kind of picture | structure name | hook | on screen | beats | payoff | what happens
{lines}

Reply with one JSON array and nothing else: [{{"v": number, "key": "a key from the list or none"}}]"""


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name or "").lower()).strip("_")[:60]


def clean_entry(raw) -> dict | None:
    """One library format, or None when it is not something to film. Editing advice is taken out."""
    if not isinstance(raw, dict):
        return None
    f = format_reader.clean_format(raw)
    f["beats"] = [b for b in f["beats"] if not _EDIT_WORDS.search(b)]
    for k in ("hook", "on_screen", "payoff"):
        kept = [s for s in re.split(r"(?<=[.!?])\s+", f[k]) if s and not _EDIT_WORDS.search(s)]
        f[k] = " ".join(kept)
    f["test"] = format_reader._line(raw.get("test"), 240)
    f["key"] = slug(f["name"])
    if not f["key"] or f["key"] == NONE or not f["hook"] or not f["on_screen"] or not f["payoff"] or len(f["beats"]) < 2:
        return None
    return f


def reading_line(n: int, r: dict, what: bool = False) -> str:
    """One reading as text. It holds no views, no likes, no account and no id, so the model cannot know which one was a hit."""
    f = r.get("format") or {}
    cells = [str(n), r.get("visual") or "", f.get("name") or "", f.get("hook") or "", f.get("on_screen") or "",
             "; ".join(f.get("beats") or []), f.get("payoff") or ""]
    if what:
        cells.append(r.get("what_happens") or "")
    return " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells)


def parse_formats(reply: str, taken=()) -> list[dict]:
    """Clean library entries from a reply, one for each key, without the keys in `taken`."""
    data, seen, out = llm.parse_json(reply or ""), set(taken), []
    for raw in data if isinstance(data, list) else []:
        f = clean_entry(raw)
        if f and f["key"] not in seen:
            seen.add(f["key"])
            out.append(f)
    return out


def parse_assignment(reply: str, count: int, keys) -> dict[int, str]:
    """{position: key}. An unknown key counts as none. A video that the reply leaves out stays unassigned."""
    data, known, out = llm.parse_json(reply or ""), set(keys), {}
    for obj in data if isinstance(data, list) else []:
        v = obj.get("v") if isinstance(obj, dict) else None
        if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= count and v - 1 not in out:
            key = obj.get("key")
            out[v - 1] = key if isinstance(key, str) and key in known else NONE
    return out


def usable(r: dict) -> bool:
    """A reading that can name a format: original work with a structure."""
    return bool((r.get("format") or {}).get("name")) and r.get("is_original_creator") is not False


def load_library(db) -> dict[str, dict]:
    return {r["key"]: json.loads(r["data"]) for r in db.execute("SELECT key, data FROM format_library ORDER BY made_at, rowid")}


def load_readings(db) -> dict[str, dict]:
    return {r["item_id"]: json.loads(r["data"]) for r in db.execute("SELECT item_id, data FROM format_readings")}


def build(db, *, fresh: bool = False, log=print) -> list[dict]:
    """Find formats in the readings and store them. Returns the new entries."""
    readings = load_readings(db)
    old = {} if fresh else load_library(db)
    placed = {r["item_id"] for r in db.execute("SELECT item_id FROM format_assignments WHERE key<>?", (NONE,))} if old else set()
    pool = sorted((i for i, r in readings.items() if usable(r) and i not in placed),
                  key=lambda i: (readings[i].get("visual") or "", format_reader.read_order(i)))
    groups = [pool[i:i + GROUP_SIZE] for i in range(0, len(pool), GROUP_SIZE)]
    known = "Already in the library, so do not repeat them: " + "; ".join(f["name"] for f in old.values()) + "\n" if old else ""

    def one(ids):
        lines = "\n".join(reading_line(n, readings[i]) for n, i in enumerate(ids, 1))
        try:
            return parse_formats(llm.chat("group", BUILD_PROMPT.format(known=known, most=24, lines=lines), max_tokens=16000), old)
        except Exception as ex:
            log(f"group of {len(ids)}: {ex}"[:200])
            return []

    with ThreadPoolExecutor(3) as ex:
        found = [f for part in ex.map(one, groups) for f in part]
    log(f"{len(found)} structures in {len(groups)} groups of readings")
    if len(groups) > 1 and found:
        text = json.dumps([{k: v for k, v in f.items() if k != "key"} for f in found], ensure_ascii=False)
        merged = parse_formats(llm.chat("group", MERGE_PROMPT.format(most=MAX_FORMATS, formats=text), max_tokens=24000), old)
        found = merged or found
    new = {f["key"]: f for f in found}
    if not new:
        return []
    t = now()
    if fresh:
        db.execute("DELETE FROM format_library")
        db.execute("DELETE FROM format_assignments")
    else:  # a new format can fit a video that no older format did
        db.execute("DELETE FROM format_assignments WHERE key=?", (NONE,))
    db.executemany("INSERT OR IGNORE INTO format_library(key, data, made_at) VALUES(?,?,?)",
                   [(k, json.dumps(f, ensure_ascii=False), t) for k, f in new.items()])
    db.commit()
    llm.flush_usage(db, None)
    return list(new.values())


def assign(db, *, log=print) -> dict:
    """Give every reading without an assignment a format or none. Work is stored batch by batch."""
    lib, readings = load_library(db), load_readings(db)
    done = {r["item_id"] for r in db.execute("SELECT item_id FROM format_assignments")}
    todo = sorted((i for i in readings if i not in done), key=format_reader.read_order)
    if not lib or not todo:
        return {"asked": 0, "assigned": 0, "problems": []}
    plain = [i for i in todo if not usable(readings[i])]
    _save(db, {i: NONE for i in plain})
    asked = [i for i in todo if usable(readings[i])]
    formats = "\n".join(f"{k}: {f['name']}. {f['test']} Beats: {'; '.join(f['beats'])}" for k, f in lib.items())

    def one(ids):
        lines = "\n".join(reading_line(n, readings[i], what=True) for n, i in enumerate(ids, 1))
        try:
            got = parse_assignment(llm.chat("assign", ASSIGN_PROMPT.format(formats=formats, lines=lines), max_tokens=6000), len(ids), lib)
        except Exception as ex:
            return {}, [str(ex)[:200]]
        return {ids[n]: k for n, k in got.items()}, []

    n, problems = len(plain), []
    with ThreadPoolExecutor(3) as ex:
        for got, bad in ex.map(one, [asked[i:i + ASSIGN_SIZE] for i in range(0, len(asked), ASSIGN_SIZE)]):
            n += _save(db, got)
            problems += bad
            log(f"assigned {n} of {len(todo)}")
    llm.flush_usage(db, None)
    return {"asked": len(todo), "assigned": n, "problems": problems}


def _save(db, got: dict[str, str]) -> int:
    t = now()
    db.executemany("INSERT OR REPLACE INTO format_assignments(item_id, key, assigned_at) VALUES(?,?,?)", [(i, k, t) for i, k in got.items()])
    db.commit()
    return len(got)


def structures(db) -> dict[str, dict]:
    """{item id: its library format, or {"key": ""} when it was checked and follows none}. Unchecked videos are absent."""
    lib = load_library(db)
    return {r["item_id"]: lib.get(r["key"]) or {"key": ""} for r in db.execute("SELECT item_id, key FROM format_assignments")} if lib else {}


def cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher format-library", description=__doc__.split("\n")[0])
    p.add_argument("--build", action="store_true", help="Find formats in the readings and add them to the library")
    p.add_argument("--fresh", action="store_true", help="With --build: drop the old library first")
    p.add_argument("--assign", action="store_true", help="Give every new reading a format of the library, or none")
    p.add_argument("--list", action="store_true", help="Print the library")
    try:
        ns = p.parse_args(argv)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2
    db = D.connect()
    try:
        if ns.build:
            print(f"{len(build(db, fresh=ns.fresh))} new formats in the library.")
        if ns.assign:
            rep = assign(db)
            print(f"Assigned {rep['assigned']} of {rep['asked']} readings.")
            for f in rep["problems"][:8]:
                print("  note:", f, file=sys.stderr)
        if ns.list or not (ns.build or ns.assign):
            for k, f in load_library(db).items():
                print(f"{k}\n  {f['name']}\n  Hook: {f['hook']}\n  On screen: {f['on_screen']}\n  Beats: {'; '.join(f['beats'])}\n  Payoff: {f['payoff']}")
    finally:
        db.close()
    return 0
