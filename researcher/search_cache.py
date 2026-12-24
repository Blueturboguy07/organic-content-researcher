"""SQLite cache for paid social hashtag searches."""
import json
from . import util


def _norm_platform(platform):
    return str(platform or "").strip().casefold()


def _norm_tag(tag):
    return str(tag or "").strip().lstrip("#").strip().casefold()


def key(platform, tag, limit) -> str:
    return f"{_norm_platform(platform)}:{_norm_tag(tag)}:{int(limit)}"


def get(db, platform, tag, limit, ttl_seconds, now=None):
    if ttl_seconds <= 0:
        return None
    t = util.now() if now is None else now
    p, tg = _norm_platform(platform), _norm_tag(tag)
    row = db.execute(
        """SELECT items, fetched_at FROM search_cache
           WHERE platform=? AND tag=? AND lim>=? AND fetched_at<=? AND fetched_at>?
           ORDER BY fetched_at DESC, rowid DESC LIMIT 1""",
        (p, tg, int(limit), t, t - ttl_seconds),
    ).fetchone()
    if not row:
        return None
    return json.loads(row["items"]), row["fetched_at"]


def put(db, platform, tag, limit, items, now=None):
    t = util.now() if now is None else now
    p, tg, lim = _norm_platform(platform), _norm_tag(tag), int(limit)
    db.execute(
        "INSERT OR REPLACE INTO search_cache(cache_key, platform, tag, lim, items, fetched_at) VALUES(?,?,?,?,?,?)",
        (key(p, tg, lim), p, tg, lim, json.dumps(items), t),
    )
    db.commit()
