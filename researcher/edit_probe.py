"""Measure how a real video was edited: cuts, first cut, shot length, pauses, loudness.

The clip is downloaded at low resolution to a temporary folder, measured with ffmpeg and deleted. The numbers go to
the store table `edit_signals`. They are measurements, never model output. The two steps can run on different
computers: `--out` writes a file and touches no store, `--load` reads that file into the store.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

from . import db as D, recency, why_viral
from .util import now

KEEP = ("duration_seconds", "is_vertical", "has_audio", "cut_times", "cut_count", "cuts_per_10s", "cuts_in_first_3s",
        "avg_shot_seconds", "loudness_lufs", "lra_lu", "silence_ratio")
MAX_CLIP_SECONDS = 185
WORKERS = 4


def compact(signals: dict) -> dict:
    """The measured fields the edit engine uses, plus the time of the first cut."""
    out = {k: signals.get(k) for k in KEEP}
    cuts = out.get("cut_times") or []
    out["first_cut_seconds"] = cuts[0] if cuts else None
    out["cut_times"] = cuts[:120]
    return out


def measure_file(path: str) -> dict:
    return compact(why_viral.extract_ffmpeg_signals(path))


def measure_url(url: str, timeout: int = 90) -> dict:
    """Download one public clip to a temporary folder, measure it, delete it."""
    if not str(url).startswith(("https://", "http://")):
        raise ValueError("url must start with http:// or https://")
    with tempfile.TemporaryDirectory(prefix="edit_probe_") as tmp:
        cmd = ["yt-dlp", "--no-update", "-q", "--no-warnings", "--no-playlist", "--match-filter", f"duration<=?{MAX_CLIP_SECONDS}",
               "-f", "b[height<=640]/bv*[height<=640]+ba/b/w", "-o", os.path.join(tmp, "clip.%(ext)s"), "--", str(url)]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        files = [f for f in os.listdir(tmp) if f.startswith("clip.") and not f.endswith(".part")]
        if not files:
            raise RuntimeError(((p.stderr or "").strip().splitlines() or ["no clip"])[-1][:200])
        return measure_file(os.path.join(tmp, files[0]))


def pick(items, now_ts, *, max_age_days=recency.DEFAULT_MAX_AGE_DAYS, min_views=50_000, limit=60, platform=None) -> list[dict]:
    """The recent hits without a measurement, most views first, at most 2 for each creator. `platform`: only this one."""
    per: dict[str, int] = {}
    out = []
    for it in sorted(items, key=lambda i: -(i.get("views") or 0)):
        who = str(it.get("author") or "").lower()
        if platform not in (None, it.get("platform")) or (it.get("views") or 0) < min_views or it.get("edit_signals") or per.get(who, 0) >= 2:
            continue
        if not recency.is_recent(it.get("published_at"), now_ts, max_age_days):
            continue
        per[who] = per.get(who, 0) + 1
        out.append(it)
        if len(out) >= limit:
            break
    return out


def clip_url(item: dict) -> str:
    """Where the clip can be downloaded. Instagram shows a post page only to people who are signed in, so its stored file link is used."""
    extra = item.get("extra")
    link = extra.get("video_url") if item.get("platform") == "instagram" and isinstance(extra, dict) else None
    return link if isinstance(link, str) and link.startswith("https://") else str(item.get("url") or "")


def measure_many(targets: list[dict], workers: int = WORKERS) -> tuple[dict[str, dict], list[str]]:
    """{id: signals} for targets with id and url, plus the failures."""
    def one(t):
        try:
            return t["id"], measure_url(clip_url(t)), None
        except Exception as ex:
            return t["id"], None, f"{t['id']}: {type(ex).__name__}: {ex}"

    done, fails = {}, []
    with ThreadPoolExecutor(max(1, workers)) as ex:
        for iid, sig, err in ex.map(one, targets):
            if err:
                fails.append(err[:240])
            else:
                done[iid] = sig
    return done, fails


def save(db, signals: dict[str, dict]) -> int:
    known = {r[0] for r in db.execute("SELECT id FROM items")}
    rows = [(iid, json.dumps(s), now()) for iid, s in signals.items() if iid in known and isinstance(s, dict)]
    db.executemany("INSERT OR REPLACE INTO edit_signals(item_id, data, measured_at) VALUES(?,?,?)", rows)
    db.commit()
    return len(rows)


def cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher edit-probe", description=__doc__.split("\n")[0])
    p.add_argument("--limit", type=int, default=40, help="Clips to measure (default 40)")
    p.add_argument("--days", type=float, default=recency.DEFAULT_MAX_AGE_DAYS)
    p.add_argument("--platform", choices=("instagram", "tiktok", "youtube"), help="Only this platform. Default: all")
    p.add_argument("--targets", help="JSON list of {id, url} to measure instead of the store's recent hits")
    p.add_argument("--out", help="Write the measurements to this JSON file and leave the store alone")
    p.add_argument("--load", help="Load a file made with --out into the store")
    try:
        ns = p.parse_args(argv)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2
    if ns.load:
        with open(ns.load, encoding="utf-8") as fh:
            signals = json.load(fh)
        db = D.connect()
        try:
            print(f"Loaded {save(db, signals)} measured edits.")
        finally:
            db.close()
        return 0
    if ns.targets:
        with open(ns.targets, encoding="utf-8") as fh:
            targets = json.load(fh)
    else:
        from . import formats
        db = D.connect()
        try:
            targets = pick(formats.load_items_from_db(db), now(), max_age_days=ns.days, limit=ns.limit, platform=ns.platform)
        finally:
            db.close()
    signals, fails = measure_many(targets)
    if ns.out:
        with open(ns.out, "w", encoding="utf-8") as fh:
            json.dump(signals, fh)
    else:
        db = D.connect()
        try:
            save(db, signals)
        finally:
            db.close()
    print(f"Measured {len(signals)} of {len(targets)} clips.")
    for f in fails[:8]:
        print("  note:", f, file=sys.stderr)
    return 0 if signals or not targets else 1
