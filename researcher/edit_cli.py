"""Command line for Edit Style: `edit-styles` builds the library, `match-edit` matches raw footage against it."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import db as D, edit_probe, edit_styles, formats, recency
from .refresh import write_json
from .util import ROOT, now

DEFAULT_DOC = os.path.join(ROOT, "out", "edit_styles.json")


def load_doc(path: str = DEFAULT_DOC) -> dict | None:
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("schema") == edit_styles.SCHEMA else None


def _parse(parser, argv):
    try:
        return parser.parse_args(argv), None
    except SystemExit as ex:
        return None, ex.code if isinstance(ex.code, int) else 2


def styles_cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher edit-styles", description="Build the edit style library from the store.")
    p.add_argument("--days", type=float, default=recency.DEFAULT_MAX_AGE_DAYS)
    p.add_argument("--min-views", type=int, default=edit_styles.MIN_VIEWS)
    p.add_argument("--out", default=DEFAULT_DOC)
    ns, code = _parse(p, argv)
    if ns is None:
        return code
    db = D.connect()
    try:
        doc = edit_styles.build(formats.load_items_from_db(db), now_ts=now(), max_age_days=ns.days, min_views=ns.min_views)
    except ValueError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    finally:
        db.close()
    write_json(ns.out, doc)
    print(f"{len(doc['styles'])} edit styles from {len(doc['references'])} clips (last {doc['max_age_days']:g} days) -> {ns.out}")
    for s in doc["styles"]:
        print(f"  {edit_styles.FOOTAGE_TYPES[s['footage']]['label']:<24} {s['label']:<38} {s['creator_count']} creators  {s['median_views'] // 1000}K median")
    return 0


def match_cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher match-edit", description="Find edits that worked on footage like yours.")
    p.add_argument("file", nargs="?", help="Your raw video. Its length and sound are measured on this computer. Nothing is uploaded")
    p.add_argument("--footage", choices=list(edit_styles.FOOTAGE_TYPES), help="Kind of footage. Default: read from --about")
    p.add_argument("--about", default="", help="What the footage is, in your words")
    p.add_argument("--seconds", type=float, default=None, help="Length of the raw footage")
    p.add_argument("--no-speech", action="store_true", help="Nobody speaks in the footage")
    p.add_argument("--k", type=int, default=3)
    p.add_argument("--styles", default=DEFAULT_DOC, help="edit_styles/1 file")
    p.add_argument("--json", dest="as_json", action="store_true")
    ns, code = _parse(p, argv)
    if ns is None:
        return code
    doc = load_doc(ns.styles)
    if doc is None:
        print("error: no edit styles yet. Run `python3 -m researcher refresh` first.", file=sys.stderr)
        return 2
    seconds, speech = ns.seconds, False if ns.no_speech else None
    if ns.file:
        try:
            sig = edit_probe.measure_file(ns.file)
        except Exception as ex:
            print(f"error: could not measure {ns.file}: {ex}", file=sys.stderr)
            return 2
        seconds = seconds or sig.get("duration_seconds") or None
        if speech is None and not sig.get("has_audio"):
            speech = False
    try:
        res = edit_styles.match(doc, footage=ns.footage, about=ns.about, seconds=seconds, has_speech=speech, now_ts=now(), k=ns.k)
    except ValueError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    if ns.as_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res["status"] == "ok" else 1
    print(res["why"])
    for i, m in enumerate(res["matches"], 1):
        print(f"\n{i}. {m['label']}  ({m['score']:g}/100, {m['fit']} footage match)")
        print("   Why: " + "; ".join(m["reasons"]))
        for st in m["plan"]["steps"]:
            print(f"   {st['label'] + ':':<20}{st['step']}  [{st['basis']}]")
        for r in m["references"]:
            print(f"   {r['views']:>10,}  {r['age_days']:>4}d  @{r['author'].lstrip('@')}  {r['url']}")
    return 0 if res["status"] == "ok" else 1
