"""Stage 1. App context from the public publik feed. No LLM."""
import json, math, os, urllib.parse
from ..util import ROOT, http_json, load_json, now

FEED = "https://publikhq.com/api/feed"


def collect(db, run_id):
    cfg = load_json(os.path.join(ROOT, "config", "apps.json"))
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
    missing = [s for s, p in cfg["apps"].items() if p.get("focus") and s not in {a["slug"] for a in live}]
    if missing:
        raise RuntimeError("focus apps are not in the live feed: " + ", ".join(missing))
    return n


def evaluated_apps(db):
    """Focus apps first, then the apps with a profile, by live weight."""
    cfg = load_json(os.path.join(ROOT, "config", "apps.json"))
    rows = [r for r in db.execute("SELECT * FROM apps ORDER BY focus DESC, weight DESC") if r["slug"] in cfg["apps"]]
    return rows[: cfg.get("max_evaluated_apps", 6)]
