"""Paid Instagram reels and TikTok videos for hashtags, through a search provider, cache and spend ledger. No LLM."""
import os
from .. import db as D, search_cache, spend
from ..providers import get_provider
from ..util import ROOT, config, now

PRICE_USD = {"instagram": 0.005, "tiktok": 0.01}
LEDGER_PATH = os.path.join(ROOT, "out", "spend_ledger.jsonl")


def jobs(slugs, provider=None):
    """One (platform, hashtag) search for each app in turn, so a small budget still covers every app."""
    cfg = config()
    s = cfg["social"]
    if provider is None:
        try:
            provider = get_provider()
        except (RuntimeError, ValueError):
            provider = None
    rounds = []
    for n in range(max(s["instagram_hashtags_per_app"], s["tiktok_hashtags_per_app"])):
        for slug in slugs:
            tags = cfg["apps"][slug].get("social_hashtags") or cfg["apps"][slug].get("youtube_hashtags") or []
            if n < len(tags):
                if n < s["instagram_hashtags_per_app"]:
                    rounds.append(("instagram", tags[n], slug))
                if n < s["tiktok_hashtags_per_app"]:
                    rounds.append(("tiktok", tags[n], slug))
    merged = {}
    for platform, tag, slug in rounds:
        merged.setdefault((platform, tag), []).append(slug)
    cap_micros = round(s["max_usd_per_run"] * 1_000_000)
    todo, spent, wanted = [], 0, 0
    for (p, t), ns in merged.items():  # in round order, until the spend limit
        if provider is not None:
            if p not in provider.platforms:
                continue
            cost = provider.max_cost_micros(p, s["limit"])
        else:
            cost = round(s["limit"] * PRICE_USD[p] * 1_000_000)
        wanted += 1
        if spent + cost > cap_micros:
            continue
        spent += cost
        todo.append((p, t, sorted(set(ns))))
    return todo, wanted


def search_one(db, provider, ledger, platform, tag, limit, niches, ttl):
    """Check cache first; on miss, run a paid search under the ledger and cache the result.
    Returns (items, from_cache, charge_micros). Cached items carry fetched_at and keep their ids unchanged."""
    niches_list = list(niches or [])
    hit = search_cache.get(db, platform, tag, limit, ttl, now())
    if hit is not None:
        cached_items, cached_at = hit
        out = []
        for it in cached_items[:limit]:
            copy = dict(it)
            if copy.get("fetched_at") is None:
                copy["fetched_at"] = cached_at
            copy["niches"] = list(niches_list)
            out.append(copy)
        return out, True, 0

    max_micros = provider.max_cost_micros(platform, limit)
    charged = [0]

    def _run(**kw):
        res, c = provider.search(platform, tag, limit, **kw)
        charged[0] = c
        return res, c

    note = f"{provider.name}:{platform}:{tag}:{limit}"
    try:
        raw_items = spend.paid_call(ledger, max_micros, _run, note=note)
    except spend.NotCharged as ex:
        floor = ex.floor_micros
        if not floor or floor <= max_micros:
            raise
        # The provider wants a higher charge limit. Reserve that amount first, or stop at the spend limit.
        raw_items = spend.paid_call(ledger, floor, lambda: _run(authorized_micros=floor), note=note + " (actor minimum)")
    fetch_t = now()
    stored = []
    for it in (raw_items or [])[:limit]:
        copy = dict(it)
        if copy.get("fetched_at") is None:
            copy["fetched_at"] = fetch_t
        copy["niches"] = []
        stored.append(copy)
    search_cache.put(db, platform, tag, limit, stored, fetch_t)
    out = [dict(it, niches=list(niches_list)) for it in stored]
    return out, False, charged[0]


def collect(slugs):
    s = config()["social"]
    if not s.get("enabled"):
        raise RuntimeError("off in config (social.enabled)")
    provider = get_provider()
    if provider is None:
        raise RuntimeError("no search provider: set APIFY_TOKEN, SEARCH_API_KEY, or sign in with publik")
    todo, wanted = jobs(slugs, provider=provider)
    if not todo:
        raise RuntimeError("no hashtags in the app profiles")
    ledger = spend.Ledger(
        LEDGER_PATH,
        round(s["max_usd_total"] * 1_000_000),
        round(s["max_usd_per_run"] * 1_000_000),
    )
    ttl = s["search_ttl_hours"] * 3600
    out, fails = [], []
    db = D.connect()
    try:
        for i, (platform, tag, niches) in enumerate(todo):
            try:
                items, _, _ = search_one(db, provider, ledger, platform, tag, s["limit"], niches, ttl)
            except spend.SpendLimit as ex:
                for p2, t2, _ in todo[i:]:
                    fails.append(f"{p2} #{t2}: spend limit ({ex})")
                break
            except spend.NotCharged as ex:
                if i == 0 and any(f"HTTP {c}" in str(ex) for c in (401, 402, 403, 503)):
                    raise RuntimeError(str(ex)) from None
                fails.append(str(ex))
            except Exception as ex:
                fails.append(str(ex))
            else:
                out.extend(items)
    finally:
        db.close()
    if wanted > len(todo):
        fails.append(f"{wanted - len(todo)} searches left out by the spend limit (social.max_usd_per_run)")
    if not out:
        raise RuntimeError("no posts: " + "; ".join(fails[:3]))
    return out, fails
