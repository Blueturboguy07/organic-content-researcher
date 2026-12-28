import json, os, sqlite3
from .util import ROOT, now

DB_PATH = os.environ.get("OCR_DB", os.path.join(ROOT, "data", "store.sqlite"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, started_at INT, finished_at INT, status TEXT, stats TEXT);
CREATE TABLE IF NOT EXISTS source_status(run_id INT, source TEXT, ok INT, count INT, error TEXT, PRIMARY KEY(run_id, source));
CREATE TABLE IF NOT EXISTS apps(slug TEXT PRIMARY KEY, name TEXT, tagline TEXT, replaces TEXT, category TEXT,
  installs INT, rank_score REAL, weight REAL, focus INT, builder_app INT, profile TEXT, fetched_at INT, source_url TEXT);
CREATE TABLE IF NOT EXISTS items(id TEXT PRIMARY KEY, kind TEXT, platform TEXT, url TEXT, title TEXT, text TEXT,
  author TEXT, author_followers INT, published_at INT, duration REAL, extra TEXT, niches TEXT,
  first_seen INT, last_seen INT, last_run INT, enriched_at INT);
CREATE TABLE IF NOT EXISTS snapshots(item_id TEXT, run_id INT, fetched_at INT, views INT, likes INT, comments INT,
  shares INT, saves INT, points INT, rank INT, PRIMARY KEY(item_id, run_id));
CREATE TABLE IF NOT EXISTS transcripts(item_id TEXT PRIMARY KEY, text TEXT, fetched_at INT);
CREATE TABLE IF NOT EXISTS descriptions(item_id TEXT PRIMARY KEY, data TEXT, model TEXT, frames INT, created_at INT);
CREATE TABLE IF NOT EXISTS scores(run_id INT, item_id TEXT, perf REAL, parts TEXT, PRIMARY KEY(run_id, item_id));
CREATE TABLE IF NOT EXISTS stories(run_id INT, id TEXT, title TEXT, heat REAL, parts TEXT, member_ids TEXT, PRIMARY KEY(run_id, id));
CREATE TABLE IF NOT EXISTS formats(run_id INT, id TEXT, name TEXT, definition TEXT, steps TEXT, example_ids TEXT,
  perf REAL, PRIMARY KEY(run_id, id));
CREATE TABLE IF NOT EXISTS evals(run_id INT, target_id TEXT, app TEXT, relevance INT, reason TEXT, angle TEXT,
  PRIMARY KEY(run_id, target_id, app));
CREATE TABLE IF NOT EXISTS judgements(run_id INT, item_id TEXT, relevance INT, sure REAL, reason TEXT, source TEXT,
  PRIMARY KEY(run_id, item_id));
CREATE TABLE IF NOT EXISTS link_checks(url TEXT PRIMARY KEY, ok INT, status INT, checked_at INT);
CREATE TABLE IF NOT EXISTS llm_log(run_id INT, stage TEXT, model TEXT, micros INT, ok INT, at INT);
CREATE TABLE IF NOT EXISTS grounding_log(run_id INT, stage TEXT, problem TEXT, detail TEXT, at INT);
CREATE TABLE IF NOT EXISTS yt_video_channel(video_id TEXT PRIMARY KEY, author_url TEXT, at INT);
CREATE TABLE IF NOT EXISTS search_cache(cache_key TEXT PRIMARY KEY, platform TEXT, tag TEXT, lim INT,
  items TEXT, fetched_at INT);
CREATE TABLE IF NOT EXISTS edit_signals(item_id TEXT PRIMARY KEY, data TEXT, measured_at INT);
CREATE TABLE IF NOT EXISTS format_readings(item_id TEXT PRIMARY KEY, data TEXT, reader TEXT, read_at INT);
CREATE TABLE IF NOT EXISTS format_library(key TEXT PRIMARY KEY, data TEXT, made_at INT);
CREATE TABLE IF NOT EXISTS format_assignments(item_id TEXT PRIMARY KEY, key TEXT, assigned_at INT);
CREATE TABLE IF NOT EXISTS answers(id TEXT PRIMARY KEY, tool TEXT, topic TEXT, platform TEXT, days INT, asked INT,
  returned INT, item_ids TEXT, at INT);
CREATE TABLE IF NOT EXISTS requests(id INTEGER PRIMARY KEY, words TEXT, topic TEXT, wanted INT, status TEXT, tries INT,
  gained INT, error TEXT, asked_at INT, done_at INT);
CREATE TABLE IF NOT EXISTS feedback(answer_id TEXT, item_id TEXT, vote INT, at INT, PRIMARY KEY(answer_id, item_id));
CREATE TABLE IF NOT EXISTS own_posts(url TEXT PRIMARY KEY, item_id TEXT, answer_id TEXT, views INT, at INT);
CREATE TABLE IF NOT EXISTS improvements(id INTEGER PRIMARY KEY, started_at INT, finished_at INT, status TEXT,
  targets TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS instagram_reads(handle TEXT PRIMARY KEY, read_at INT);
CREATE TABLE IF NOT EXISTS talk_types(item_id TEXT PRIMARY KEY, data TEXT, reader TEXT, read_at INT);
CREATE TABLE IF NOT EXISTS diaries(item_id TEXT PRIMARY KEY, data TEXT, made_at INT);
CREATE TABLE IF NOT EXISTS diary_reads(id INTEGER PRIMARY KEY, item_id TEXT, at INT);
CREATE INDEX IF NOT EXISTS snap_item ON snapshots(item_id, fetched_at);
CREATE INDEX IF NOT EXISTS search_cache_lookup ON search_cache(platform, tag, fetched_at);
"""


def connect(path=None, wait=60):
    if path is None:
        path = DB_PATH
        os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=wait)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(SCHEMA)
    except sqlite3.DatabaseError:
        db.close()
        raise
    return db


def upsert_item(db, run_id, it):
    """Store one fetched item and one snapshot of its numbers. `it` is a dict from a collector."""
    t = now()
    row = db.execute("SELECT niches, extra FROM items WHERE id=?", (it["id"],)).fetchone()
    niches = set(it.get("niches") or [])
    extra = dict(it.get("extra") or {})
    if row:
        niches |= set(json.loads(row["niches"] or "[]"))
        old = json.loads(row["extra"] or "{}")
        old.update({k: v for k, v in extra.items() if v not in (None, "", [])})
        extra = old
        db.execute(
            """UPDATE items SET url=COALESCE(?,url), title=COALESCE(NULLIF(?,''),title), text=COALESCE(NULLIF(?,''),text),
               author=COALESCE(NULLIF(?,''),author), author_followers=COALESCE(?,author_followers),
               published_at=COALESCE(?,published_at), duration=COALESCE(?,duration), extra=?, niches=?,
               last_seen=?, last_run=?, enriched_at=COALESCE(?,enriched_at) WHERE id=?""",
            (it.get("url"), it.get("title") or "", it.get("text") or "", it.get("author") or "",
             it.get("author_followers"), it.get("published_at"), it.get("duration"), json.dumps(extra),
             json.dumps(sorted(niches)), t, run_id, it.get("enriched_at"), it["id"]))
    else:
        db.execute(
            """INSERT INTO items(id,kind,platform,url,title,text,author,author_followers,published_at,duration,extra,
               niches,first_seen,last_seen,last_run,enriched_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (it["id"], it["kind"], it["platform"], it["url"], it.get("title") or "", it.get("text") or "",
             it.get("author") or "", it.get("author_followers"), it.get("published_at"), it.get("duration"),
             json.dumps(extra), json.dumps(sorted(niches)), t, t, run_id, it.get("enriched_at")))
    m = it.get("metrics") or {}
    if any(v is not None for v in m.values()):
        snap_t = it.get("fetched_at")
        if snap_t is None:
            snap_t = t
        prev = db.execute("SELECT * FROM snapshots WHERE item_id=? AND run_id=?", (it["id"], run_id)).fetchone()
        vals = {k: m.get(k) for k in ("views", "likes", "comments", "shares", "saves", "points", "rank")}
        if prev:  # a later, more exact fetch in the same run wins
            for k in vals:
                if vals[k] is None:
                    vals[k] = prev[k]
        db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (it["id"], run_id, snap_t, vals["views"], vals["likes"], vals["comments"], vals["shares"],
                    vals["saves"], vals["points"], vals["rank"]))


def latest_snapshot(db, item_id, run_id=None):
    if run_id:
        return db.execute("SELECT * FROM snapshots WHERE item_id=? AND run_id=?", (item_id, run_id)).fetchone()
    return db.execute("SELECT * FROM snapshots WHERE item_id=? ORDER BY fetched_at DESC LIMIT 1", (item_id,)).fetchone()


def ground(db, run_id, stage, problem, detail):
    db.execute("INSERT INTO grounding_log VALUES(?,?,?,?,?)", (run_id, stage, problem, str(detail)[:500], now()))
