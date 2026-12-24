"""Saturation pass: is a format still open, or has everybody already made it?

A 50K hit rate says a format works. It does not say there is room left. This pass looks at every recent video we
stored for a format, the misses included, and asks four questions:

  supply    how many distinct creators already run it, and how many videos did they post?
  entrants  are new creators still piling in? (first seen in the recent half of the window, against the earlier half)
  decay     do recent videos get fewer views than the earlier ones on the same platform?
  dilution  how many of the creators who tried it never got one video past the view floor?

Each answer is a pressure from 0 to 1. The score is their weighted mean over the answers we can measure, times 100.
An answer we cannot measure is left out and lowers the confidence. It is never guessed.
Visual formats are recognised from frames, and frames are read for hits first. So when a format shows no miss at all, the
misses were not looked at, and dilution is unknown, not zero.
Rules SAT1 to SAT8 in docs/INVARIANTS.md. Pure functions: no network, no store, no LLM.
"""
from __future__ import annotations

import math
import statistics

SCHEMA = "saturation/1"
LEVELS = ("emerging", "active", "crowded", "saturated")
LEVEL_FLOORS = {"emerging": 0.0, "active": 30.0, "crowded": 52.0, "saturated": 72.0}
WEIGHTS = {"supply": 0.40, "dilution": 0.25, "decay": 0.20, "entrants": 0.15}

FULL_CREATORS = 40        # this many distinct creators in one window is full supply pressure
FULL_VIDEOS = 120         # this many videos in one window is full supply pressure
MIN_CREATORS_ACTIVE = 4    # fewer creators than this is still emerging, whatever the score
MIN_CREATORS_CROWDED = 8
MIN_CREATORS_SATURATED = 12
MATURE_AGE_DAYS = 2.0     # younger videos are still collecting views, so they do not count as decay
MIN_HALF_VIDEOS = 3
MIN_HALF_CREATORS = 2
MIN_DILUTION_CREATORS = 3
FULL_PROOF_HITS = 10      # a format with fewer hits than this ranks lower inside its band
FRESH_BONUS = 0.12        # the most an open format can gain
MAX_PENALTY = 0.45        # the most a full format can lose


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x


def _log_share(n: int, full: int) -> float:
    return _clamp01(math.log1p(max(0, n)) / math.log1p(full))


def level_for(score: float, creators: int) -> str:
    """Level from the score, held down when too few creators were seen to support the word."""
    name = "emerging"
    for cand in LEVELS:
        if score >= LEVEL_FLOORS[cand]:
            name = cand
    if name == "saturated" and creators < MIN_CREATORS_SATURATED:
        name = "crowded"
    if name == "crowded" and creators < MIN_CREATORS_CROWDED:
        name = "active"
    if name == "active" and creators < MIN_CREATORS_ACTIVE:
        name = "emerging"
    return name


def rank_multiplier(score: float, confidence: float) -> float:
    """1 + FRESH_BONUS*confidence for an open format, down to 1 - MAX_PENALTY for a full one.

    Not increasing in the score. The bonus needs evidence (it is scaled by confidence); the penalty does not.
    """
    s, c = _clamp01(score / 100.0), _clamp01(confidence)
    pivot = LEVEL_FLOORS["active"] / 100.0
    if s <= pivot:
        return round(1.0 + FRESH_BONUS * c * (1.0 - s / pivot), 4)
    return round(1.0 - MAX_PENALTY * (s - pivot) / (1.0 - pivot), 4)


def _clean(videos) -> list[tuple[str, float, float, str]]:
    out = []
    for v in videos or []:
        creator, views, age = str(v.get("creator") or "").strip().lower(), v.get("views"), v.get("age_days")
        ok = all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0 for x in (views, age))
        if creator and ok:
            out.append((creator, float(views), float(age), str(v.get("platform") or "").strip().lower()))
    return out


def _trend(rows, half: float) -> float | None:
    """How typical views moved from the earlier half to the recent one. Each platform is compared with itself, because an
    Instagram video gets far more views than a YouTube one and the mix differs between the halves. None when no platform
    has enough videos in both halves. The platforms are joined by a geometric mean, weighted by the smaller half."""
    found: list[tuple[int, float]] = []
    for name in {r[3] for r in rows}:
        recent = [(w, v) for w, v, a, p in rows if p == name and MATURE_AGE_DAYS <= a < half]
        early = [(w, v) for w, v, a, p in rows if p == name and a >= half]
        if all(len(x) >= MIN_HALF_VIDEOS and len({w for w, _ in x}) >= MIN_HALF_CREATORS for x in (recent, early)):
            base = statistics.median(v for _, v in early)
            if base > 0:
                found.append((min(len(recent), len(early)), statistics.median(v for _, v in recent) / base))
    total = sum(w for w, _ in found)
    return math.prod(t ** (w / total) for w, t in sorted(found)) if found else None


def measure(videos, *, window_days: float, min_views: int, split_days: float | None = None, known_before=None) -> dict:
    """Saturation of one format. `videos`: dicts with creator, platform, views and age_days, hits and misses alike.

    `split_days`: how far back collection really reached, when that is less than the window. The halves are cut there.
    `known_before`: creators who posted this format before the window. They are never counted as new."""
    rows = [r for r in _clean(videos) if r[2] <= window_days]
    creators = {r[0] for r in rows}
    n, c = len(rows), len(creators)
    half = min(window_days, window_days if split_days is None else max(0.0, split_days)) / 2.0
    old_hands = {str(x).strip().lower() for x in known_before or ()}

    oldest: dict[str, float] = {}
    for who, _, age, _ in rows:
        oldest[who] = max(age, oldest.get(who, 0.0))
    entrants = sum(1 for who, a in oldest.items() if a < half and who not in old_hands)
    early = c - entrants

    trend = _trend(rows, half)
    hits = sum(1 for _, v, _, _ in rows if v >= min_views)
    hit_creators = len({w for w, v, _, _ in rows if v >= min_views})

    parts: dict[str, float | None] = {
        "supply": 0.7 * _log_share(c, FULL_CREATORS) + 0.3 * _log_share(n, FULL_VIDEOS) if n else None,
        "entrants": _clamp01(entrants / c) * _log_share(c, FULL_CREATORS) if c >= MIN_HALF_CREATORS else None,
        "decay": _clamp01(1.0 - trend) if trend is not None else None,
        "dilution": 1.0 - hit_creators / c if c >= MIN_DILUTION_CREATORS and hits < n else None,
    }
    known = {k: v for k, v in parts.items() if v is not None}
    weight = sum(WEIGHTS[k] for k in known)
    score = 100.0 * sum(WEIGHTS[k] * v for k, v in known.items()) / weight if weight else 0.0
    confidence = round(weight * min(1.0, n / 20.0), 2)
    score = round(score, 1)
    level = level_for(score, c)
    out = {
        "schema": SCHEMA, "level": level, "score": score, "confidence": confidence,
        "rank_multiplier": rank_multiplier(score, confidence),
        "creators": c, "videos": n, "hits": hits, "window_days": window_days,
        "hit_creators": hit_creators,
        "field_median_views": round(statistics.median(v for _, v, _, _ in rows)) if rows and hits < n else None,
        "new_creators": entrants, "earlier_creators": early,
        "views_trend": round(trend, 3) if trend is not None else None,
        "parts": {k: round(v, 4) if v is not None else None for k, v in parts.items()},
    }
    out["why"] = explain(out, min_views)
    return out


def explain(s: dict, min_views: int) -> str:
    """One plain sentence a creator can act on, built only from the measured numbers."""
    if not s["videos"]:
        return "No recent videos to judge."
    bits = [f"{s['creators']} creator{'s' if s['creators'] != 1 else ''} posted {s['videos']} of these in {s['window_days']:g} days"]
    if s["hits"] < s["videos"]:
        bits.append(f"{s['hit_creators']} of {s['creators']} got one past {min_views // 1000}K views")
    else:
        bits.append(f"all past {min_views // 1000}K views, misses not checked")
    if s["views_trend"] is not None:
        pct = round((s["views_trend"] - 1) * 100)
        bits.append(f"on the same platform, typical views are {s['views_trend']:.1f}x what they were earlier in this period" if pct >= 100
                    else f"on the same platform, typical views are {'up' if pct > 0 else 'down'} {abs(pct)}% from earlier in this period" if pct
                    else "typical views are flat")
    return ", ".join(bits) + "."


def opportunity(consistency_score: float, sat: dict) -> float:
    """What formats are ranked by, 0 to 100. The level decides the band, so a crowded format never ranks above an open one
    and a saturated format is always last. Inside a band: how reliably it works, the room left, and how many hits prove it."""
    proof = 0.5 + 0.5 * min(1.0, sat["hits"] / FULL_PROOF_HITS)
    x = min(100.0, max(0.0, consistency_score * sat["rank_multiplier"] * proof))
    floor, width = {"saturated": (0.0, 0.25), "crowded": (25.0, 0.25)}.get(sat["level"], (50.0, 0.5))
    return round(floor + width * x, 2)
