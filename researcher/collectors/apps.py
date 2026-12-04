"""Stage 1. App context from the public publik feed. No LLM."""
import json, math, os, urllib.parse
from ..util import config, http_json, now

FEED = "https://publikhq.com/api/feed"


def collect(db, run_id):
    cfg = config()
    live, cursor = [], None
    for _ in range(20):
        d = http_json(FEED + ("?cursor=" + urllib.parse.quote(cursor) if cursor else ""))
        live += d.get("items", [])
        cursor = d.get("nextCursor")
        if not cursor or not d.get("items"):
            break
    if not live:
        raise RuntimeError("the publik feed returned no apps")
    # weight: log of installs, as a share of the largest app, with a floor for focus apps
    top = max(math.log1p(a.get("installsTotal") or 0) for a in live) or 1.0
    floor = cfg.get("weight_floor", 0.05)
    n = 0
    for a in live:
        prof = cfg["apps"].get(a["slug"], {})
        w = math.log1p(a.get("installsTotal") or 0) / top
        if prof.get("focus"):
            w = max(w, floor)
        db.execute("INSERT OR REPLACE INTO apps VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (a["slug"], prof.get("label") or a.get("name"), a.get("tagline"), a.get("alternativeTo"),
                    a.get("category"), a.get("installsTotal") or 0, a.get("rankScore") or 0.0, round(w, 4),
                    int(bool(prof.get("focus"))), int(bool(prof.get("builder_app"))), json.dumps(prof), now(),
                    "https://publikhq.com/apps/" + a["slug"]))
        n += 1
    # Imported GitHub repos are not publik listings: they have no installs, so they get the floor weight.
    for slug, prof in cfg["apps"].items():
        if prof.get("source") == "github":
            db.execute("INSERT OR REPLACE INTO apps VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (slug, prof.get("label") or slug, prof.get("tagline"), None, "GitHub repo", 0, 0.0, floor,
                        0, 0, json.dumps(prof), now(), prof.get("url")))
            n += 1
    missing = [s for s, p in cfg["apps"].items() if p.get("focus") and p.get("source") != "github" and s not in {a["slug"] for a in live}]
    if missing:
        raise RuntimeError("focus apps are not in the live feed: " + ", ".join(missing))
    return n


HARD_CAP = 10


def ordered(db):
    """Every app with a profile: focus apps first, then imported apps, then by live weight."""
    cfg = config()
    rows = [r for r in db.execute("SELECT * FROM apps") if r["slug"] in cfg["apps"] and not cfg["apps"][r["slug"]].get("pending")]
    return sorted(rows, key=lambda r: (-r["focus"], -int(bool(cfg["apps"][r["slug"]].get("source"))), -r["weight"], r["slug"]))


def evaluated_apps(db):
    """The apps a run researches. The on/off list of the setup page decides; with no list, the first ones in order."""
    cfg, rows = config(), ordered(db)
    if cfg.get("enabled") is not None:
        return [r for r in rows if r["slug"] in set(cfg["enabled"])][:HARD_CAP]
    return rows[: cfg.get("max_evaluated_apps", 6)]
