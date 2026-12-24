"""Newest reels of known Instagram creators from the public embed pages. Free: no key, no login, no paid call.

The embed page of a profile lists its six newest posts. The embed page of a reel has its length, sound, file link and a
view count. That count is lower than the number of plays that a paid source gives, so it is kept as "at least" and never
replaces a higher number. Rules IG1 to IG6 in docs/INVARIANTS.md.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import db as D, recency, util
from .util import now

DEFAULT_PROFILES = 120
HARD_MAX_PROFILES = 300
WORKERS = 3
PAUSE = 0.3  # seconds each worker waits before a request
REREAD_HOURS = 20
MAX_BAD = 8  # pages in a row without content: Instagram has closed the door, so the round stops
HIT = 50_000
_HANDLE = re.compile(r"[a-z0-9_.]{1,30}")
_CODE = re.compile(r"[\w-]{5,20}", re.ASCII)


class Closed(RuntimeError):
    """Instagram refuses more reading for now."""


def page_context(html: str) -> dict | None:
    """The data of an embed page, or None when the page has none (private, gone, or a login page)."""
    mark = '"contextJSON":'
    i = str(html or "").find(mark)
    if i < 0:
        return None
    try:
        doc = json.loads(json.JSONDecoder().raw_decode(html[i + len(mark):].lstrip())[0])
    except (ValueError, TypeError, RecursionError):
        return None
    return doc if isinstance(doc, dict) and doc else None


def _dig(o, *keys):
    for k in keys:
        o = o.get(k) if isinstance(o, dict) else None
    return o


def _count(x) -> int | None:
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x < 1e15 else None


def _text(x) -> str:
    return x if isinstance(x, str) else ""


def _handle(x) -> str:
    h = _text(x).strip().lstrip("@").lower()
    return h if _HANDLE.fullmatch(h) else ""


def _posts(o, out: list) -> list:
    if isinstance(o, dict):
        if isinstance(o.get("shortcode_media"), dict):
            out.append(o["shortcode_media"])
        else:
            for v in o.values():
                _posts(v, out)
    elif isinstance(o, list):
        for v in o:
            _posts(v, out)
    return out


def parse_profile(html: str) -> tuple[int | None, list[dict]] | None:
    """(followers, video posts) of a profile page. None when the page has no data."""
    ctx = page_context(html)
    if ctx is None:
        return None
    inner = ctx.get("context") if isinstance(ctx.get("context"), dict) else ctx
    out = []
    for m in _posts(ctx, []):
        code = _text(m.get("shortcode"))
        at = _count(m.get("taken_at_timestamp"))
        if not _CODE.fullmatch(code) or not at or not (m.get("is_video") or m.get("__typename") == "GraphVideo"):
            continue
        edges = _dig(m, "edge_media_to_caption", "edges")
        text = _text(_dig(edges[0], "node", "text")) if isinstance(edges, list) and edges else ""
        likes = _count(_dig(m, "edge_liked_by", "count"))
        with_ = m.get("coauthor_producers")
        out.append({"code": code, "published_at": at, "text": text or _text(m.get("caption")), "likes": likes, "thumb": _text(m.get("display_url")),
                    "author": _handle(_dig(m, "owner", "username")),
                    "coauthors": [h for h in (_handle(_dig(c, "username")) for c in with_) if h] if isinstance(with_, list) else []})
    return _count(inner.get("followers_count")), out


def parse_reel(html: str) -> dict | None:
    """views, seconds, file link and sound of a reel page. None when the page has no reel."""
    m = _dig(page_context(html), "gql_data", "shortcode_media")
    if not isinstance(m, dict):
        return None
    sound = m.get("clips_music_attribution_info")
    link, secs = _text(m.get("video_url")), m.get("video_duration")
    return {"views": _count(m.get("video_view_count")), "video_url": link if link.startswith("https://") else "",
            "duration": float(secs) if isinstance(secs, (int, float)) and not isinstance(secs, bool) and 0 < secs < 86400 else None,
            "likes": _count(_dig(m, "edge_liked_by", "count")),
            "music": {"artist": _text(sound.get("artist_name")), "song": _text(sound.get("song_name")),
                      "original": bool(sound.get("uses_original_audio"))} if isinstance(sound, dict) else None}


def creators(db, limit: int) -> list[str]:
    """Whose profile to read next: never read first, then the longest ago. Among equals the most viewed first.
    Known creators, and the co-authors of reels that passed 50K."""
    best: dict[str, int] = {}
    for r in db.execute("SELECT i.author, i.extra, MAX(s.views) AS views FROM items i LEFT JOIN snapshots s ON s.item_id=i.id "
                        "WHERE i.platform='instagram' GROUP BY i.id"):
        views, extra = r["views"] or 0, json.loads(r["extra"] or "{}")
        for h in [r["author"], *(extra.get("coauthors") or [] if views >= HIT else [])]:
            if _handle(h):
                best[_handle(h)] = max(best.get(_handle(h), 0), views)
    read = {r["handle"]: r["read_at"] for r in db.execute("SELECT handle, read_at FROM instagram_reads")}
    return sorted(best, key=lambda h: (read.get(h, 0), -best[h], h))[:max(0, limit)]


def fetch(url: str) -> tuple[int, str]:
    st, body = util.http(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"}, retries=0)
    return st, body.decode("utf8", "replace")


class _Reader:
    """Polite, shared by the workers. Raises Closed once Instagram says stop, for every worker."""

    def __init__(self, get, pause):
        self.get, self.pause = get, pause
        self.bad, self.closed, self.lock = 0, "", threading.Lock()

    def read(self, url, parse, own_line=False):
        """The parsed page, None when it has no content. With own_line, the empty page that ends the round still gives None."""
        if self.closed:
            raise Closed(self.closed)
        time.sleep(self.pause)
        if self.closed:
            raise Closed(self.closed)
        st, html = self.get(url)
        got = parse(html) if st == 200 else None
        with self.lock:
            self.bad = 0 if got is not None else self.bad + 1
            refused = st in (401, 403, 429)
            if refused:
                self.closed = f"Instagram answered {st}"
            elif self.bad >= MAX_BAD:
                self.closed = f"{MAX_BAD} pages in a row had no content"
        if got is None and self.closed and (refused or not own_line):
            raise Closed(self.closed)
        return got


def _item(handle, followers, post, reel, t) -> dict:
    likes = reel["likes"] if reel["likes"] is not None else post["likes"]
    return {"id": f"ig:{post['code']}", "kind": "video", "platform": "instagram", "url": f"https://www.instagram.com/reel/{post['code']}/",
            "title": post["text"][:120], "text": post["text"], "author": post["author"] or handle,
            "author_followers": followers if post["author"] in ("", handle) else None,
            "published_at": post["published_at"], "duration": reel["duration"], "fetched_at": t, "enriched_at": t, "niches": [],
            "metrics": {"views": reel["views"], "likes": likes},
            "extra": {"thumb": post["thumb"], "found_by": "public profile", "video_url": reel["video_url"], "music": reel["music"],
                      "coauthors": post["coauthors"], "free_views": reel["views"]}}


def keep_higher(db, item: dict) -> dict:
    """The item with the highest view count known. Plays only grow, so a lower free count says nothing new."""
    known = db.execute("SELECT MAX(views) FROM snapshots WHERE item_id=?", (item["id"],)).fetchone()[0]
    if known is not None and known >= item["metrics"]["views"]:
        item["metrics"]["views"] = known
        item["extra"].pop("free_views")
    return item


def collect(db, handles, *, max_age_days=None, now_ts=None, get=fetch, pause=PAUSE, workers=WORKERS) -> dict:
    """Read the profiles and their recent reels into the store. Every profile that was finished is marked as read."""
    # A page without content is a private profile or a login page. When the round was stopped, nobody can say which, so it is asked again.
    from . import discover, measure
    window = recency.clamp_max_age(max_age_days)
    t = now() if now_ts is None else int(now_ts)
    names = list(dict.fromkeys(h for h in map(_handle, handles) if h))[:HARD_MAX_PROFILES]
    fresh = {r[0] for r in db.execute("SELECT item_id FROM snapshots WHERE item_id LIKE 'ig:%' AND views IS NOT NULL AND fetched_at>=?", (t - REREAD_HOURS * 3600,))}
    report = {"profiles": 0, "stored": 0, "new": 0, "no_views": 0, "too_old_or_undated": 0, "failures": []}
    reader = _Reader(get, pause)
    claim = threading.Lock()
    blank, waiting = [], []
    claimed, done = set(), set()

    def first(iid) -> bool:
        """Whether this reel is still to be read. A reel with two authors is on two profiles, and is read once."""
        with claim:
            return iid not in claimed and not claimed.add(iid)

    def finished(handle):
        report["profiles"] += 1
        db.execute("INSERT OR REPLACE INTO instagram_reads(handle,read_at) VALUES(?,?)", (handle, t))

    def one(handle):
        """(handle, finished, items, reels without a count, too old, problem). Finished can be the reels another profile reads."""
        items, blind, old, others = [], 0, 0, set()
        try:
            got = reader.read(f"https://www.instagram.com/{handle}/embed/", parse_profile, own_line=True)
            if got is None:
                return handle, None, items, 0, 0, "no public posts"
            for post in got[1]:
                if not recency.is_recent(post["published_at"], t, window):
                    old += 1
                    continue
                iid = f"ig:{post['code']}"
                if iid in fresh:
                    continue
                if first(iid):
                    reel = reader.read(f"https://www.instagram.com/reel/{post['code']}/embed/captioned/", parse_reel)
                    done.add(iid)
                    if reel and reel["views"]:
                        items.append(_item(handle, got[0], post, reel, t))
                    else:
                        blind += 1
                else:
                    others.add(iid)
            return handle, others or True, items, blind, old, None
        except Closed:
            return handle, False, items, blind, old, None
        except Exception as ex:
            return handle, True, items, blind, old, f"{type(ex).__name__}: {ex}"[:160]

    if not names:
        return report
    run_id = db.execute("INSERT INTO runs(started_at,status,stats) VALUES(?,?,?)", (t, "running", json.dumps({"kind": "instagram"}))).lastrowid
    db.commit()
    before = db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    with ThreadPoolExecutor(max(1, workers)) as pool:
        for handle, reached, items, blind, old, problem in pool.map(one, names):
            for it in {i["id"]: i for i in items}.values():
                discover._store(db, run_id, [keep_higher(db, it)], window, t)
                report["stored"] += 1
            report["no_views"] += blind
            report["too_old_or_undated"] += old
            if problem:
                report["failures"].append(f"{handle}: {problem}")
            if reached is None:
                blank.append(handle)
            elif reached is True:
                finished(handle)
            elif reached:
                waiting.append((handle, reached))
            db.commit()
    for handle, others in waiting:
        if others <= done:
            finished(handle)
    if reader.closed:
        report["failures"].insert(0, f"stopped early: {reader.closed}")
    else:
        db.executemany("INSERT OR REPLACE INTO instagram_reads(handle,read_at) VALUES(?,?)", [(h, t) for h in blank])
    report["new"] = db.execute("SELECT COUNT(*) FROM items").fetchone()[0] - before
    measure.videos(db, run_id)
    db.execute("UPDATE runs SET finished_at=?, status=?, stats=? WHERE id=?",
               (now(), "pass" if report["stored"] else "fail", json.dumps({"kind": "instagram", **report}), run_id))
    db.commit()
    return report


def cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher instagram", description=__doc__.split("\n")[0])
    p.add_argument("--accounts", default="", help="Comma-separated handles. Default: the known creators, longest unread first")
    p.add_argument("--limit", type=int, default=DEFAULT_PROFILES, help=f"Profiles to read, 1 to {HARD_MAX_PROFILES} (default {DEFAULT_PROFILES})")
    p.add_argument("--days", type=float, default=recency.DEFAULT_MAX_AGE_DAYS)
    try:
        ns = p.parse_args(argv)
        recency.clamp_max_age(ns.days)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2
    except ValueError as ex:
        print(f"--days: {ex}", file=sys.stderr)
        return 2
    if not 1 <= ns.limit <= HARD_MAX_PROFILES:
        print(f"--limit must be 1 to {HARD_MAX_PROFILES}", file=sys.stderr)
        return 2
    db = D.connect()
    try:
        names = [h for h in ns.accounts.split(",") if h.strip()][:ns.limit] or creators(db, ns.limit)
        rep = collect(db, names, max_age_days=ns.days)
    finally:
        db.close()
    print(f"Read {rep['profiles']} Instagram profiles: {rep['stored']} recent reels stored, {rep['new']} of them new. "
          f"{rep['no_views']} without a view count, {rep['too_old_or_undated']} too old.")
    for f in rep["failures"][:8]:
        print("  note:", f, file=sys.stderr)
    return 0 if rep["profiles"] else 1
