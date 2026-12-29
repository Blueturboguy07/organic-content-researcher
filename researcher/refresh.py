"""Build every page output from the store in one step: formats, edit styles, recent videos and the page itself."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import db as D, edit_styles, formats, niche_page, recency, thumbs, verticals
from .util import ROOT, now

OUT = os.path.join(ROOT, "out")
MAX_RECENT = 160
MAX_PER_CREATOR = 3


def write_json(path: str, doc: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _small_creator_hit(n: dict) -> bool:
    """A small account whose video travelled at least twice as far as its following."""
    fol = n.get("author_followers")
    return bool(fol and fol < 100_000 and (n.get("views_to_followers") or 0) >= 2)


def recent_videos(items, *, now_ts, max_age_days=recency.DEFAULT_MAX_AGE_DAYS, min_views=formats.FORMAT_MIN_VIEWS,
                  limit=MAX_RECENT, per_creator=MAX_PER_CREATOR, fingerprints=None) -> dict:
    """A references/1 pack of recent hits, taking the best of every vertical in turn, so no topic or creator fills it."""
    window = recency.clamp_max_age(max_age_days)
    lanes: dict[str, list[dict]] = {}
    used: dict[str, int] = {}
    excluded = 0
    fps = fingerprints if fingerprints is not None else {}
    for it in sorted(items, key=lambda i: (-(i.get("views") or 0), str(i.get("id")))):
        if (it.get("views") or 0) < min_views or not recency.is_recent(it.get("published_at"), now_ts, window):
            continue
        fp = fps.get(it["id"]) or formats.extract_format_fingerprint(it)
        fps[it["id"]] = fp
        if fp["excluded"]:
            excluded += 1
            continue
        who = str(it.get("author") or it["id"]).lower()
        if used.get(who, 0) >= per_creator:
            continue
        used[who] = used.get(who, 0) + 1
        vert = verticals.of_item(it)
        desc = it.get("desc") or {}
        lanes.setdefault(vert, []).append({
            "id": it["id"], "platform": it["platform"], "url": it["url"], "author": it["author"], "title": it["title"],
            "thumbnail_url": formats._extract_thumbnail(it), "published_at": it["published_at"], "duration": it.get("duration"),
            "content_type": fp["archetype"] if fp["verified"] else "", "format_key": fp["format_key"] if fp["verified"] else None,
            "format_verified_by": fp["format_verified_by"], "vertical": vert, "footage": edit_styles.footage_type(it),
            "hook_quote": desc.get("hook_quote") or "", "what_happens": desc.get("what_happens") or "",
            "numbers": {**it["numbers"], "small_creator_breakout": _small_creator_hit(it["numbers"])},
        })
    order = [k for k in (*verticals.VERTICALS, verticals.GENERAL) if k in lanes]
    refs = []
    while len(refs) < limit and any(lanes[k] for k in order):
        for k in order:
            if lanes[k] and len(refs) < limit:
                refs.append(lanes[k].pop(0))
    return {"schema": "references/1", "niche": "All topics", "generated_at": int(now_ts), "max_age_days": window,
            "status": "ok" if refs else "not_enough_evidence", "rejected": {"excluded_format": excluded}, "references": refs}


def build(db, out_dir: str = OUT, *, now_ts=None, max_age_days=recency.DEFAULT_MAX_AGE_DAYS, copy_thumbs=True) -> dict:
    """Write the default window to formats.json, edit_styles.json and recent_videos.json, and every preset to windows.json.

    A 3 day format is measured on 3 days of videos. It is not the 14 day answer with rows hidden.
    """
    t = now() if now_ts is None else int(now_ts)
    items = formats.load_items_from_db(db)
    seen: dict = {}

    def one(days):
        return (formats.discover_formats(items, now_ts=t, max_age_days=days, fingerprints=seen),
                edit_styles.build(items, now_ts=t, max_age_days=days),
                recent_videos(items, now_ts=t, max_age_days=days, fingerprints=seen))

    fdoc, edoc, vdoc = one(max_age_days)
    windows = {str(d): dict(zip(("formats", "edit_styles", "videos"), one(d))) for d in recency.AGE_PRESETS}
    covers = 0
    if copy_thumbs:
        shown = []
        for f, e, v in [(fdoc, edoc, vdoc)] + [tuple(w.values()) for w in windows.values()]:
            shown += [x for c in f["formats"] for x in c["examples"]] + e["references"] + v["references"]
        covers = thumbs.cache(shown, out_dir)
    write_json(os.path.join(out_dir, "formats.json"), fdoc)
    write_json(os.path.join(out_dir, "edit_styles.json"), edoc)
    write_json(os.path.join(out_dir, "recent_videos.json"), vdoc)
    write_json(os.path.join(out_dir, "windows.json"), {"schema": niche_page.WINDOWS_SCHEMA, "generated_at": t, "windows": windows})
    packs, fd, ed = niche_page.load_workspace(out_dir, now_ts=t)
    page = niche_page.write_niche_page(packs, os.path.join(out_dir, "niche-research.html"), formats_doc=fd, edit_doc=ed,
                                       windows=niche_page.load_windows(out_dir, now_ts=t))
    return {"formats": len(fdoc["formats"]), "edit_styles": len(edoc["styles"]), "edit_references": len(edoc["references"]),
            "videos": len(vdoc["references"]), "covers": covers, "page": page}


def cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher refresh", description=__doc__)
    p.add_argument("--days", type=float, default=recency.DEFAULT_MAX_AGE_DAYS,
                   help=f"Recency window (default {recency.DEFAULT_MAX_AGE_DAYS}, hard cap {recency.HARD_MAX_AGE_DAYS})")
    p.add_argument("--out-dir", default=OUT)
    try:
        ns = p.parse_args(argv)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2
    db = D.connect()
    try:
        r = build(db, ns.out_dir, max_age_days=ns.days)
    except ValueError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    finally:
        db.close()
    print(f"{r['formats']} film formats, {r['edit_styles']} edit styles from {r['edit_references']} clips, "
          f"{r['videos']} recent videos, {r['covers']} covers -> {r['page']}")
    return 0
