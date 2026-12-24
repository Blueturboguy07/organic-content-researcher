"""Is a format proven? Only when enough of its videos were checked, the misses among them too.

A format can be ranked as something to film only when all of this holds for its videos in the fair sample
(fair_sample, where hits and misses enter at the same rate):

  enough    MIN_CHECKED videos from MIN_CREATORS creators, hits from MIN_HIT_CREATORS of them
  misses    at least MIN_MISSES videos that did not make it, and at least MIN_COVERAGE of the sample was checked on
            every platform that the format has hits on
  better    the cautious end of its hit rate is above what the same creators' platforms give any video

Everything else is "unproven", with the reasons in plain words. Unproven is not bad. It means nobody can say yet.
Rules EV1 to EV5 in docs/INVARIANTS.md. Pure functions: no network, no store, no LLM.
"""
from __future__ import annotations

import hashlib
import math

from . import recency

PROVEN, UNPROVEN = "proven", "unproven"
MIN_CHECKED = 12
MIN_CREATORS = 5
MIN_HIT_CREATORS = 3
MIN_MISSES = 3
MIN_COVERAGE = 0.5
Z = 1.28  # one-sided 90%
PER_CREATOR = 5  # videos of one creator in the fair sample


def read_order(item_id: str) -> str:
    """The place of a video in the reading queue: a hash of its id, so views and creator cannot move it."""
    return hashlib.sha256(str(item_id).encode("utf-8")).hexdigest()


def is_measured(it, now_ts, max_age_days) -> bool:
    """A recent video with a known, positive view count."""
    v = it.get("views")
    return (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0
            and recency.is_recent(it.get("published_at"), now_ts, max_age_days))


AT_LEAST_RANGE = 4  # a free Instagram count was a quarter or more of the plays (docs/INVARIANTS.md, IG4)


def is_at_least(views, extra) -> bool:
    """Whether this count came from a free Instagram page, which shows fewer views than there were plays."""
    return views is not None and isinstance(extra, dict) and extra.get("free_views") == views


def hit_unknown(it, min_views) -> bool:
    """An "at least" count below the hit line, but so near that the real number can be above it. Neither a hit nor a miss."""
    v = it.get("views")
    return is_at_least(v, it.get("extra")) and v < min_views <= AT_LEAST_RANGE * v


def fair_sample(items, now_ts, *, max_age_days=recency.HARD_MAX_AGE_DAYS, per_creator=PER_CREATOR) -> set[str]:
    """Ids of the videos that hit rates are counted on: up to `per_creator` recent measured videos of each creator, chosen by hash.
    The window here is always the widest one, so a video does not enter or leave the sample when the page shows fewer days."""
    by: dict[tuple[str, str], list[str]] = {}
    for it in items:
        if it.get("id") and is_measured(it, now_ts, max_age_days):
            who = str(it.get("author") or it["id"]).strip().lstrip("@").lower()
            by.setdefault((str(it.get("platform") or ""), who), []).append(str(it["id"]))
    return {i for ids in by.values() for i in sorted(set(ids), key=read_order)[:max(0, per_creator)]}


def wilson_low(rate: float, n: float) -> float:
    """The cautious end of a rate seen on n independent tries (Wilson score, one-sided 90%). 0 without tries."""
    if n <= 0:
        return 0.0
    p, z2 = min(1.0, max(0.0, rate)), Z * Z
    low = (p + z2 / (2 * n) - Z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))) / (1 + z2 / n)
    return min(1.0, max(0.0, low))


def creator_rate(rows, min_views: int) -> float | None:
    """The mean over creators of each one's own hit rate, so ten videos of one creator count as one opinion."""
    by: dict[str, list[bool]] = {}
    for r in rows:
        by.setdefault(r["creator"], []).append(r["views"] >= min_views)
    return sum(sum(v) / len(v) for v in by.values()) / len(by) if by else None


def base_rates(rows, min_views: int) -> dict[str, float]:
    """{platform: creator rate over every checked video}. What any video of this pool gets, whatever its format."""
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["platform"], []).append(r)
    return {p: creator_rate(v, min_views) for p, v in by.items()}


def assess(rows, *, min_views: int, base: dict[str, float], coverage: dict[str, float]) -> dict:
    """The evidence for one format. `rows`: its checked videos, hits and misses, each {creator, views, platform}.
    `coverage`: {platform: share of the fair sample that was checked}."""
    rows = list(rows)
    n, creators = len(rows), {r["creator"] for r in rows}
    hits = [r for r in rows if r["views"] >= min_views]
    hit_creators = {r["creator"] for r in hits}
    rate = creator_rate(rows, min_views)
    low = wilson_low(rate, len(creators)) if rows else 0.0
    seats = {(r["creator"], r["platform"]) for r in rows}
    ordinary = sum(base.get(p, 0.0) for _, p in seats) / len(seats) if seats else 0.0
    seen = min((coverage.get(p, 0.0) for p in {r["platform"] for r in hits}), default=0.0)

    why = []
    if n < MIN_CHECKED:
        why.append(f"only {n} video{'s' if n != 1 else ''} checked, {MIN_CHECKED} needed")
    if len(creators) < MIN_CREATORS:
        why.append(f"only {len(creators)} creator{'s' if len(creators) != 1 else ''}, {MIN_CREATORS} needed")
    if len(hit_creators) < MIN_HIT_CREATORS:
        why.append(f"hits from {len(hit_creators)} creator{'s' if len(hit_creators) != 1 else ''}, {MIN_HIT_CREATORS} needed")
    if hits and seen < MIN_COVERAGE:
        why.append("most misses were not checked yet")
    elif n - len(hits) < MIN_MISSES:
        why.append(f"{n - len(hits)} misses found, {MIN_MISSES} needed to trust a hit rate")
    if not why and low <= ordinary:
        why.append("not clearly better than an ordinary video of the same platforms")
    return {
        "status": UNPROVEN if why else PROVEN, "checked": n, "hits": len(hits), "misses": n - len(hits),
        "creators": len(creators), "hit_creators": len(hit_creators),
        "hit_rate": round(len(hits) / n, 4) if n else None,
        "creator_hit_rate": round(rate, 4) if rate is not None else None, "low": round(low, 4),
        "ordinary_rate": round(ordinary, 4), "coverage": round(seen, 4), "reasons": why,
    }
