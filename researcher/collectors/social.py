"""Instagram reels and TikTok videos for the hashtags of each app, through publik API (POST /social).
This is the paid source: publik charges per result. The numbers are the ones the platform shows. No LLM."""
import calendar, json, time
from concurrent.futures import ThreadPoolExecutor
from .. import account, llm, publik
from ..util import config, now

PRICE_USD = {"instagram": 0.005, "tiktok": 0.01}  # per result; TikTok uses recent=true (last month, most liked). The real charge comes back with each answer.


def _epoch(iso):
    try:
        return calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def jobs(slugs):
    """One (platform, hashtag) search for each app in turn, so a small budget still covers every app."""
    cfg = config()
    s = cfg["social"]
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
    todo, spend = [], 0.0
    for (p, t), ns in merged.items():  # in round order, until the spend limit
        cost = s["limit"] * PRICE_USD[p]
        if spend + cost > s["max_usd_per_run"] + 1e-9:
            continue
        spend += cost
        todo.append((p, t, sorted(set(ns))))
    return todo, len(merged)


def collect(slugs):
    s = config()["social"]
    if not s.get("enabled"):
        raise RuntimeError("off in config (social.enabled)")
    key = account.publik_key()
    if not key:
        raise RuntimeError("no publik key: sign in with publik")
    todo, wanted = jobs(slugs)
    if not todo:
        raise RuntimeError("no hashtags in the app profiles")

    def one(job):
        platform, tag, niches = job
        try:
            st, body = publik._http("POST", f"{account.API}/social", {"platform": platform, "mode": "hashtag", "query": tag, "limit": s["limit"], **({"recent": True} if platform == "tiktok" else {})}, key=key, timeout=260)
        except OSError as ex:
            return job, None, f"{platform} #{tag}: not reachable ({ex})"
        if st != 200:
            return job, st, f"{platform} #{tag}: HTTP {st} {(body.get('error') or {}).get('message', '')[:120]}"
        with llm._lock:
            llm.USAGE.append(("social", "publik-social", int(body.get("charge_micros") or 0), 1))
        return job, body.get("results") or [], None

    # The first search runs alone: when the line is not available (503) or the balance is short (402), nothing else is asked.
    first = one(todo[0])
    if first[2] and first[1] in (401, 402, 403, 503):
        raise RuntimeError(first[2])
    with ThreadPoolExecutor(3) as ex:
        done = [first] + list(ex.map(one, todo[1:]))
    out, fails = [], []
    for (platform, tag, niches), results, err in done:
        if err:
            fails.append(err)
            continue
        for r in results:
            short = "ig" if platform == "instagram" else "tt"
            out.append({"id": f"{short}:{r['id']}", "kind": "video", "platform": platform, "url": r["url"],
                        "title": (r.get("caption") or "")[:120], "text": r.get("caption") or "", "author": r.get("author") or "",
                        "published_at": _epoch(r.get("published_at")), "duration": r.get("duration_seconds"), "enriched_at": now(),
                        "extra": {"thumb": r.get("thumbnail_url"), "found_by": f"#{tag} (publik API" + (", last month by likes)" if platform == "tiktok" else ")")}, "niches": niches,
                        "metrics": {"views": r.get("views"), "likes": r.get("likes"), "comments": r.get("comments"),
                                    "shares": r.get("shares"), "saves": r.get("saves")}})
    if wanted > len(todo):
        fails.append(f"{wanted - len(todo)} searches left out by the spend limit (social.max_usd_per_run)")
    if not out:
        raise RuntimeError("no posts: " + "; ".join(fails[:3]))
    return out, fails
