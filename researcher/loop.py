"""The learning loop: what agents asked for decides what is collected next, and their feedback decides the order.

`log_answer`, `add_request` and `add_feedback` are called by the MCP server. `improve` collects for the topics that
came back thin and for the queued search words, from free sources only, then rebuilds the pages.
No function here can spend money: discovery runs with a paid limit of 0 and nothing here calls a model.
Rules LP1 to LP9 in docs/INVARIANTS.md. No words a person typed are stored, except public search words queued on purpose.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import urllib.parse

from . import db as D, discover, recency, refresh, util, verticals

VOTE_POINTS = 5
VOTE_LIMIT = 15
MAX_TRIES = 3
MAX_OPEN_REQUESTS = 50
DEFAULT_MAX_QUERIES = 12
HARD_MAX_QUERIES = 40
QUERIES_PER_TOPIC = 2
TIKTOK_PER_TOPIC = 3
GAP_DAYS = 14
VOTES = ("useful", "not_useful")
OUTCOMES = (*VOTES, "posted")

_SECRET_RE = re.compile(r"(?<![^\W_])(?:sk-|gh[op]_|xox[a-z]-|akia)|[a-z0-9_\-]{30,}|(?=[a-z_\-]*\d)(?=[\d_\-]*[a-z])[a-z0-9_\-]{18,}", re.I)
MAX_DIGITS = 8  # two years fit, a phone number or an id written with spaces does not
# A web address is a dot between a letter or digit and letters, whatever the ending. Only .js is a subject (node.js) and no ending of the web.
_PRIVATE_RE = re.compile(r"@|https?:|://|www\.|[^\W_]\.(?!js(?![^\W_]))[^\W\d_]{2,}|\d+\.\d+\.\d+\.\d+|\d{6,}|[<>{}\\]", re.I)


def clean_words(text) -> str:
    """Public search words in one plain form. ValueError when they are too long, empty or look private."""
    words = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    if not 2 <= len(words) <= 80 or len(words.split()) > 10 or not re.search(r"[^\W\d_]", words):
        raise ValueError("search_words must be 1 to 10 words, 2 to 80 characters")
    if "," in words or _PRIVATE_RE.search(words) or _SECRET_RE.search(words) or sum(c.isdigit() for c in words) > MAX_DIGITS:
        raise ValueError("search_words must be plain public search words: no links, emails, handles, long numbers, keys or commas")
    return words


def clean_link(url) -> str:
    """The link of a posted video without its tracking part, so one video has one link. ValueError when it is not such a link."""
    try:
        p = urllib.parse.urlsplit(str(url or "").strip())
        good = p.scheme.lower() in ("http", "https") and "." in (p.hostname or "") and not re.search(r"\s", p.geturl()) and p.path.strip("/")
        login, host = "@" in p.netloc, p.netloc.lower().removeprefix("www.")
    except ValueError:
        good = login = False
    if login:
        raise ValueError("posted_url must not hold a name or password")
    if not good:
        raise ValueError("posted needs posted_url, the http(s) link of the video")
    v = urllib.parse.parse_qs(p.query).get("v", [""])[0] if p.path.rstrip("/") == "/watch" else ""
    return f"https://{host}{p.path.rstrip('/')}" + (f"?v={urllib.parse.quote(v)}" if v else "")


def log_answer(db, *, tool, topic, platform, days, asked, returned, ids, now_ts) -> str:
    """Remember what was asked for in fixed terms (never words) and which ids were returned. Returns the answer id."""
    answer_id = "a_" + secrets.token_hex(5)
    db.execute("INSERT INTO answers(id,tool,topic,platform,days,asked,returned,item_ids,at) VALUES(?,?,?,?,?,?,?,?,?)",
               (answer_id, tool, topic, platform, days, int(asked), int(returned), json.dumps(list(ids)), int(now_ts)))
    db.commit()
    return answer_id


def add_request(db, words, topic, now_ts) -> dict:
    """Queue search words. The same words that still wait are counted once more, not queued twice."""
    words = clean_words(words)
    if topic is not None and topic not in verticals.VERTICALS:
        raise ValueError(f"unknown topic: {topic}")
    row = db.execute("SELECT id FROM requests WHERE words=? AND status='queued'", (words,)).fetchone()
    if row:
        db.execute("UPDATE requests SET wanted=wanted+1, topic=COALESCE(topic,?) WHERE id=?", (topic, row["id"]))
        rid = row["id"]
    else:
        if db.execute("SELECT COUNT(*) FROM requests WHERE status='queued'").fetchone()[0] >= MAX_OPEN_REQUESTS:
            raise ValueError(f"the queue is full ({MAX_OPEN_REQUESTS} requests wait)")
        rid = db.execute("INSERT INTO requests(words,topic,wanted,status,tries,gained,asked_at) VALUES(?,?,1,'queued',0,0,?)",
                         (words, topic, int(now_ts))).lastrowid
    db.commit()
    return dict(db.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone())


def add_feedback(db, answer_id, item_id, outcome, *, posted_url=None, views=None, now_ts) -> None:
    """One vote for each answer and item, the newest one. A posted video is kept beside the vote and is not a vote."""
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(OUTCOMES)}")
    row = db.execute("SELECT item_ids FROM answers WHERE id=?", (str(answer_id),)).fetchone()
    if row is None:
        raise ValueError("unknown answer_id")
    if item_id not in json.loads(row["item_ids"]):
        raise ValueError("item_id was not in that answer")
    if outcome == "posted":
        posted_url = clean_link(posted_url)
        if views is not None and (isinstance(views, bool) or not isinstance(views, int) or views < 0):
            raise ValueError("views must be a whole number, 0 or more")
        db.execute("INSERT INTO own_posts(url,item_id,answer_id,views,at) VALUES(?,?,?,?,?) "
                   "ON CONFLICT(url) DO UPDATE SET item_id=excluded.item_id, answer_id=excluded.answer_id, views=COALESCE(excluded.views,views), at=excluded.at",
                   (posted_url, item_id, answer_id, views, int(now_ts)))
    else:
        if posted_url is not None or views is not None:
            raise ValueError("posted_url and views go with outcome posted")
        db.execute("INSERT INTO feedback(answer_id,item_id,vote,at) VALUES(?,?,?,?) "
                   "ON CONFLICT(answer_id,item_id) DO UPDATE SET vote=excluded.vote, at=excluded.at",
                   (answer_id, item_id, 1 if outcome == "useful" else -1, int(now_ts)))
    db.commit()


def vote_points(db) -> dict[str, int]:
    """{item id: points in [-VOTE_LIMIT, VOTE_LIMIT]} from the votes."""
    return {r[0]: max(-VOTE_LIMIT, min(VOTE_LIMIT, VOTE_POINTS * r[1]))
            for r in db.execute("SELECT item_id, SUM(vote) FROM feedback GROUP BY item_id")}


def own_posts(db) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in db.execute("SELECT * FROM own_posts ORDER BY at DESC, url"):
        out.setdefault(r["item_id"], []).append({"url": r["url"], "views": r["views"]})
    return out


def rank(formats: list[dict], points: dict[str, int]) -> list[dict]:
    """Proven formats first. Inside one evidence status: score plus vote points. Ties keep the order they had."""
    def key(f):
        proven = (f.get("evidence") or {}).get("status") == "proven"
        return not proven, -((f.get("opportunity_score") or 0) + points.get(f.get("format_id"), 0))
    return sorted(formats, key=key)


def gaps(db, now_ts) -> dict[str, int]:
    """{topic: answers of the last GAP_DAYS that came back short, since the topic was last collected}."""
    last = {}
    for r in db.execute("SELECT targets FROM improvements WHERE status='done'"):
        for t in json.loads(r["targets"] or "[]"):
            if t.get("kind") == "topic" and t.get("status") == "done":
                last[t["topic"]] = max(last.get(t["topic"], 0), t.get("at") or 0)
    out: dict[str, int] = {}
    for r in db.execute("SELECT topic, at FROM answers WHERE topic IS NOT NULL AND returned<asked AND at>?",
                        (int(now_ts - GAP_DAYS * recency.DAY_SECONDS),)):
        if r["topic"] in verticals.VERTICALS and r["at"] > last.get(r["topic"], 0):
            out[r["topic"]] = out.get(r["topic"], 0) + 1
    return out


def fresh_counts(db, now_ts, days=3) -> dict[str, int]:
    """{topic: stored videos of the last `days`}, from their own words."""
    out = {k: 0 for k in verticals.VERTICALS}
    for r in db.execute("SELECT title, text FROM items WHERE published_at>?", (int(now_ts - days * recency.DAY_SECONDS),)):
        key = verticals.classify(f"{r['title'] or ''} {r['text'] or ''}")
        if key in out:
            out[key] += 1
    return out


def last_phrases(db) -> dict[str, str]:
    """{topic: the last phrase it was searched with}, so that the next round goes on from there and leaves none out."""
    out = {}
    for r in db.execute("SELECT targets FROM improvements ORDER BY id"):
        for t in json.loads(r["targets"] or "[]"):
            if t.get("kind") == "topic" and t.get("queries"):
                out[t["topic"]] = t["queries"][-1]
    return out


def plan(db, max_queries, now_ts) -> list[dict]:
    """Up to max_queries searches: queued words first, then topics that came back short, then topics with the least new videos."""
    if isinstance(max_queries, bool) or not isinstance(max_queries, int) or not 1 <= max_queries <= HARD_MAX_QUERIES:
        raise ValueError(f"max_queries must be 1 to {HARD_MAX_QUERIES}")
    left, out = max_queries, []
    for r in db.execute("SELECT * FROM requests WHERE status='queued' ORDER BY wanted DESC, asked_at, id LIMIT ?", (left,)):
        out.append({"kind": "request", "id": r["id"], "topic": r["topic"], "queries": [r["words"]]})
        left -= 1
    short, fresh = gaps(db, now_ts), fresh_counts(db, now_ts)
    used = last_phrases(db)
    order = sorted(verticals.VERTICALS, key=lambda k: (-short.get(k, 0), fresh[k], k))
    for key in order:
        if left <= 0:
            break
        words = verticals.VERTICALS[key]["queries"]
        n = min(left, QUERIES_PER_TOPIC, len(words))
        start = words.index(used[key]) + 1 if used.get(key) in words else 0
        out.append({"kind": "topic", "topic": key, "asked_short": short.get(key, 0),
                    "queries": [words[(start + i) % len(words)] for i in range(n)]})
        left -= n
    return out


def tiktok_creators(db, topic, now_ts) -> list[str]:
    """Creators of the topic whose recent TikToks did best. Their newest videos are free to list, misses included."""
    best: dict[str, int] = {}
    for r in db.execute("""SELECT i.author, i.title, i.text, MAX(s.views) AS views FROM items i JOIN snapshots s ON s.item_id=i.id
                           WHERE i.platform='tiktok' AND i.published_at>? GROUP BY i.id""",
                        (int(now_ts - recency.HARD_MAX_AGE_DAYS * recency.DAY_SECONDS),)):
        if re.fullmatch(r"[\w.]{2,24}", r["author"] or "") and verticals.classify(f"{r['title'] or ''} {r['text'] or ''}") == topic:
            best[r["author"]] = max(best.get(r["author"], 0), r["views"] or 0)
    return sorted(best, key=lambda a: (-best[a], a))[:TIKTOK_PER_TOPIC]


def improve(db, *, max_queries=DEFAULT_MAX_QUERIES, out_dir=refresh.OUT, now_ts=None, collect=None, rebuild=None) -> dict:
    """One bounded round: collect for the plan, rebuild the pages, record what each target gained."""
    collect, rebuild = collect or discover.run, rebuild or refresh.build
    t = util.now() if now_ts is None else int(now_ts)
    targets = plan(db, max_queries, t)
    run_id = db.execute("INSERT INTO improvements(started_at,status) VALUES(?,'running')", (t,)).lastrowid
    db.commit()
    for target in targets:
        error = None
        before = db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        accounts = tiktok_creators(db, target["topic"], t) if target["kind"] == "topic" else []
        try:
            rep = collect(db, queries=target["queries"], tiktok_accounts=accounts, wide=True, max_usd=0.0, now_ts=t)
            if not rep["stored"] and rep["failures"]:
                error = str(rep["failures"][0])[:200]
        except Exception as ex:
            error = f"{type(ex).__name__}: {ex}"[:200]
        gained = db.execute("SELECT COUNT(*) FROM items").fetchone()[0] - before  # a try that broke off may have stored some
        target.update(status="failed" if error else "done", gained=gained, error=error, at=t)
        if target["kind"] == "request":
            tries = db.execute("SELECT tries FROM requests WHERE id=?", (target["id"],)).fetchone()[0] + 1
            status = "done" if not error else "failed" if tries >= MAX_TRIES else "queued"
            db.execute("UPDATE requests SET status=?, tries=?, gained=gained+?, error=?, done_at=? WHERE id=?",
                       (status, tries, gained, error, t if status != "queued" else None, target["id"]))
        db.execute("UPDATE improvements SET targets=? WHERE id=?", (json.dumps(targets), run_id))
        db.commit()
    built, error = None, None
    try:
        built = {k: v for k, v in rebuild(db, out_dir).items() if k != "page"}
    except Exception as ex:
        error = f"rebuild: {type(ex).__name__}: {ex}"[:200]
    worked = error is None and any(x["status"] == "done" for x in targets)
    db.execute("UPDATE improvements SET finished_at=?, status=?, targets=?, error=? WHERE id=?",
               (util.now() if now_ts is None else t, "done" if worked else "failed", json.dumps(targets), error, run_id))
    db.commit()
    return {"id": run_id, "status": "done" if worked else "failed", "targets": targets, "built": built, "error": error,
            "gained": sum(x["gained"] for x in targets)}


def _line(t: dict) -> str:
    why = "asked for" if t["kind"] == "request" else f"{t['asked_short']} short answers" if t["asked_short"] else "keeps it fresh"
    name = verticals.label(t["topic"]) if t["topic"] else "any topic"
    end = "" if "status" not in t else f" -> {t['gained']} new videos" if t["status"] == "done" else f" -> failed: {t['error']}"
    return f"  {name} ({why}): {', '.join(t['queries'])}{end}"


def cli(argv) -> int:
    p = argparse.ArgumentParser(prog="python3 -m researcher improve",
                                description="Collect for what agents asked and did not get. Free sources only.")
    p.add_argument("--dry-run", action="store_true", help="Show the plan. Collect nothing and write nothing")
    p.add_argument("--max-queries", type=int, default=DEFAULT_MAX_QUERIES, help=f"1 to {HARD_MAX_QUERIES} (default {DEFAULT_MAX_QUERIES})")
    p.add_argument("--out-dir", default=refresh.OUT)
    try:
        ns = p.parse_args(argv)
    except SystemExit as ex:
        return int(ex.code) if isinstance(ex.code, int) else 2
    db = D.connect()
    try:
        if ns.dry_run:
            print("Next round:")
            for t in plan(db, ns.max_queries, util.now()):
                print(_line(t))
            return 0
        with util.run_lock(os.path.join(os.path.dirname(os.path.abspath(D.DB_PATH)), "improve.lock")):
            r = improve(db, max_queries=ns.max_queries, out_dir=ns.out_dir)
    except BlockingIOError:
        print("error: an improvement round is already running", file=sys.stderr)
        return 3
    except ValueError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    finally:
        db.close()
    print(f"Round {r['id']} {r['status']}: {r['gained']} new videos" + (f". {r['error']}" if r["error"] else ""))
    for t in r["targets"]:
        print(_line(t))
    return 0 if r["status"] == "done" else 1
