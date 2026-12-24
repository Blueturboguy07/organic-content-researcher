"""Broad live discovery across many verticals, so the pages are not limited to one niche.

Free first: YouTube Shorts searches and channel catalogs through yt-dlp. A channel catalog holds the misses as
well as the hits, which is what makes hit rates and saturation honest. Paid search (Apify, your own token) is opt-in with
a hard limit for the run and goes through the spend ledger: this week's most liked TikToks for one phrase of each
vertical, and the recent reels of the Instagram creators you name.
Only videos inside the recency window are stored. No LLM.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor

from . import db as D, recency, spend, util, verticals
from .collectors import social, video
from .providers import apify
from .util import config, now

DEFAULT_CHANNELS_PER_VERTICAL = 6


def _store(db, run_id, items, window, now_ts) -> tuple[int, int]:
    """Store the videos inside the window. Returns (stored, too old or undated)."""
    kept = dropped = 0
    for it in items:
        if not recency.is_recent(it.get("published_at"), now_ts, window):
            dropped += 1
            continue
        D.upsert_item(db, run_id, it)
        kept += 1
    db.commit()
    return kept, dropped


def paid_queries(keys, count: int) -> list[str]:
    """`count` search phrases in round order: one for every vertical before a second for any."""
    rounds = max((len(verticals.VERTICALS[k]["queries"]) for k in keys), default=0)
    out = [verticals.VERTICALS[k]["queries"][n] for n in range(rounds) for k in keys if n < len(verticals.VERTICALS[k]["queries"])]
    return out[:max(0, count)]


def run(db, *, keys=None, max_age_days=None, max_usd=0.0, tiktok_per_query=0, ig_creators=(), ig_per_creator=5,
        channels=DEFAULT_CHANNELS_PER_VERTICAL, wide=False, free=True, tiktok_accounts=(), queries=(), now_ts=None) -> dict:
    """Collect recent videos across verticals into the store. Returns a report with honest counts and failures."""
    window = recency.clamp_max_age(max_age_days)
    t = now() if now_ts is None else int(now_ts)
    profiles = verticals.profiles(keys)
    chosen = [p.removeprefix("v:") for p in profiles]
    run_id = db.execute("INSERT INTO runs(started_at,status,stats) VALUES(?,?,?)",
                        (t, "running", json.dumps({"kind": "discover"}))).lastrowid
    db.commit()
    report = {"run_id": run_id, "verticals": chosen, "max_age_days": window, "stored": 0, "too_old_or_undated": 0,
              "by_source": {}, "spent_usd": 0.0, "failures": []}

    if queries:  # the caller's own phrases, in place of the built-in ones
        profiles = {"q": {"label": "Search", "youtube_queries": [str(q) for q in queries], "youtube_hashtags": [], "tiktok_accounts": []}}
    if free:
        old = util.APPS_OVERRIDE
        util.APPS_OVERRIDE = profiles
        try:
            items, fails = video.youtube(db, channels_per_niche=channels, wide=wide, max_age_days=window, now_ts=t)
        except RuntimeError as ex:
            items, fails = [], [str(ex)]
        finally:
            util.APPS_OVERRIDE = old
        kept, dropped = _store(db, run_id, items, window, t)
        report["by_source"]["youtube"] = kept
        report["stored"] += kept
        report["too_old_or_undated"] += dropped
        report["failures"] += fails

    if tiktok_accounts:  # free: the platform lists the newest videos of an account with their numbers, misses included
        old = util.APPS_OVERRIDE
        util.APPS_OVERRIDE = {"t": {"label": "TikTok", "tiktok_accounts": list(tiktok_accounts)}}
        try:
            items, fails = video.tiktok()
        except RuntimeError as ex:
            items, fails = [], [str(ex)]
        finally:
            util.APPS_OVERRIDE = old
        kept, dropped = _store(db, run_id, [dict(it, niches=[]) for it in items], window, t)
        report["by_source"]["tiktok accounts"] = kept
        report["stored"] += kept
        report["too_old_or_undated"] += dropped
        report["failures"] += fails

    if max_usd > 0:
        s = config()["social"]
        cap = round(min(max_usd, s["max_usd_per_run"]) * 1_000_000)
        ledger = spend.Ledger(social.LEDGER_PATH, round(s["max_usd_total"] * 1_000_000), cap)
        left = cap
        jobs = []
        if tiktok_per_query > 0:
            fits = left // (tiktok_per_query * apify.PRICE_MICROS["tiktok"])
            phrases = paid_queries(chosen, min(len(chosen), fits))
            left -= len(phrases) * tiktok_per_query * apify.PRICE_MICROS["tiktok"]
            jobs.append(("tiktok", lambda: apify.tiktok_recent_search(
                phrases, tiktok_per_query, ledger=ledger, max_age_days=window, now_ts=t)))
        if ig_creators and ig_per_creator > 0:
            fits = left // (ig_per_creator * apify.PRICE_MICROS["instagram"])
            handles = list(ig_creators)[:fits]
            if len(handles) < len(ig_creators):
                report["failures"].append(f"{len(ig_creators) - len(handles)} Instagram creators left out by the spend limit")
            jobs.append(("instagram", lambda: apify.instagram_recent_reels(
                handles, ig_per_creator, ledger=ledger, max_age_days=window, now_ts=t)))
        with ThreadPoolExecutor(2) as pool:
            running = [(name, pool.submit(fn)) for name, fn in jobs]
        for name, fut in running:
            try:
                items, micros = fut.result()
            except Exception as ex:
                report["failures"].append(f"{name}: {ex}")
                continue
            kept, dropped = _store(db, run_id, items, window, t)
            report["by_source"][name] = kept
            report["stored"] += kept
            report["too_old_or_undated"] += dropped
            report["spent_usd"] = round(report["spent_usd"] + micros / 1_000_000, 4)

    from . import measure
    measure.videos(db, run_id)
    db.execute("UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?",
               (now(), "pass" if report["stored"] else "fail", json.dumps({"kind": "discover", **report}), run_id))
    db.commit()
    return report


def cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher discover", description=__doc__.split("\n")[0])
    p.add_argument("--verticals", default="", help="Comma-separated. Default: all (" + ", ".join(verticals.VERTICALS) + ")")
    p.add_argument("--days", type=float, default=recency.DEFAULT_MAX_AGE_DAYS,
                   help=f"Recency window in days (default {recency.DEFAULT_MAX_AGE_DAYS}, hard cap {recency.HARD_MAX_AGE_DAYS})")
    p.add_argument("--channels", type=int, default=DEFAULT_CHANNELS_PER_VERTICAL, help="Channels to read for each vertical")
    p.add_argument("--wide", action="store_true", help="Read up to 60 channels instead, most viewed first")
    p.add_argument("--queries", default="", help="Free: comma-separated YouTube Shorts phrases to search instead of the built-in ones")
    p.add_argument("--tiktok-accounts", default="", help="Free: comma-separated TikTok handles, newest 20 videos of each")
    p.add_argument("--max-usd", type=float, default=0.0, help="Paid search limit for this run (default 0: free sources only)")
    p.add_argument("--tiktok-per-query", type=int, default=0, help="Paid: TikToks for one phrase of each vertical")
    p.add_argument("--ig-creators", default="", help="Paid: comma-separated Instagram handles to read")
    p.add_argument("--ig-per-creator", type=int, default=5, help="Paid: reels for each Instagram creator")
    p.add_argument("--paid-only", action="store_true", help="Skip the free YouTube round")
    try:
        ns = p.parse_args(argv)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2
    db = D.connect()
    try:
        rep = run(db, keys=[k for k in ns.verticals.split(",") if k.strip()] or None, max_age_days=ns.days, max_usd=ns.max_usd,
                  tiktok_per_query=ns.tiktok_per_query, ig_per_creator=ns.ig_per_creator,
                  ig_creators=[h.strip() for h in ns.ig_creators.split(",") if h.strip()],
                  channels=ns.channels, wide=ns.wide, free=not ns.paid_only,
                  queries=[q.strip() for q in ns.queries.split(",") if q.strip()],
                  tiktok_accounts=[h.strip() for h in ns.tiktok_accounts.split(",") if h.strip()])
    except ValueError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    finally:
        db.close()
    print(f"Stored {rep['stored']} videos from the last {rep['max_age_days']:g} days across {len(rep['verticals'])} verticals "
          f"({', '.join(f'{k} {v}' for k, v in rep['by_source'].items()) or 'no source'}). "
          f"Left out {rep['too_old_or_undated']} older or undated. Spent ${rep['spent_usd']:.2f}.")
    for f in rep["failures"][:8]:
        print("  note:", f)
    return 0 if rep["stored"] else 1
