"""One source of truth for how recent a video must be.

Short-form trends turn over in days. Every discovery, scoring, command line and page default reads this file,
so the window cannot drift apart between stages. A video older than HARD_MAX_AGE_DAYS is never surfaced,
whatever a caller asks for.
"""
from __future__ import annotations

import math

DEFAULT_MAX_AGE_DAYS = 14
HARD_MAX_AGE_DAYS = 21
AGE_PRESETS = (3, 7, 14, 21)
DAY_SECONDS = 86400.0


def clamp_max_age(days) -> float:
    """Validate a requested window and cap it at HARD_MAX_AGE_DAYS. None means the default."""
    if days is None:
        return float(DEFAULT_MAX_AGE_DAYS)
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not math.isfinite(days) or days <= 0:
        raise ValueError("max_age_days must be a positive number")
    return min(float(days), float(HARD_MAX_AGE_DAYS))


def age_days(published_at, now_ts) -> float | None:
    """Age in days of a unix timestamp, never negative. None when the timestamp is missing."""
    if isinstance(published_at, bool) or not isinstance(published_at, (int, float)):
        return None
    if not math.isfinite(published_at) or published_at <= 0:
        return None
    return max(0.0, (float(now_ts) - float(published_at)) / DAY_SECONDS)


def can_show(published_at, now_ts, max_age_days=DEFAULT_MAX_AGE_DAYS) -> bool:
    """is_recent, and not dated after now. A wrong date is not shown to a person as "0 days old"."""
    return is_recent(published_at, now_ts, max_age_days) and published_at <= now_ts


def is_recent(published_at, now_ts, max_age_days=DEFAULT_MAX_AGE_DAYS) -> bool:
    """True only for a known upload time inside the window. An unknown time is never recent."""
    age = age_days(published_at, now_ts)
    return age is not None and age <= clamp_max_age(max_age_days)
