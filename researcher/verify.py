"""Checks on the finished page. Independent of the stages that built it. No LLM."""
import hashlib, json, os, re
from . import links
from .report import OUT
from .util import config, norm, now



def run(db, run_id):
    checks = []

    def add(name, ok, detail):
        checks.append({"check": name, "pass": bool(ok), "detail": detail})

    rp, hp = os.path.join(OUT, "report.json"), os.path.join(OUT, "hot-now.html")
    if not (os.path.exists(rp) and os.path.exists(hp)):
        add("page exists", False, "out/report.json or out/hot-now.html is missing")
        return _finish(db, run_id, checks)
    raw = open(rp, encoding="utf8").read()
    R = json.loads(raw)
    html = open(hp, encoding="utf8").read()
    m = re.search(r'name="report-sha256" content="([0-9a-f]+)"', html)
    add("the page holds this report", R["run"]["id"] == run_id and m and m.group(1) == hashlib.sha256(raw.encode()).hexdigest()
        and raw.replace("</", "<\\/") in html, f"run {R['run']['id']}")

    # 1. each item has a source link that opens (fresh check, no cache)
    vurls = {v["url"] for v in R["videos"].values()}
    surls = {l["url"] for s in R["stories"].values() for l in s["links"]}
    ok = links.check_many(db, sorted(vurls | surls), fresh=True)
    bad = [u for u, o in ok.items() if not o]
    if bad:  # one more try for a short network fault
        again = links.check_many(db, bad, fresh=True)
        bad = [u for u, o in again.items() if not o]
    add("each source link opens", not bad and len(ok) > 0, f"{len(ok) - len(bad)} of {len(ok)} links open" + (f"; failed: {bad[:5]}" if bad else ""))

    # 2. each item has numbers from the fetch of this run
    miss = []
    for i, v in R["videos"].items():
        snap = db.execute("SELECT * FROM snapshots WHERE item_id=? AND run_id=?", (i, run_id)).fetchone()
        if not snap or not v["numbers"] or not v["fetched_at"] or any(snap[k] != n for k, n in v["numbers"].items()):
            miss.append(i)
    for sid, s in R["stories"].items():
        for l in s["links"]:
            snap = db.execute("SELECT * FROM snapshots WHERE item_id=? AND run_id=?", (l["id"], run_id)).fetchone()
            if not snap or not l["fetched_at"] or not l["numbers"]:
                miss.append(l["id"])
    add("each item has numbers from the fetch", not miss, f"{len(R['videos'])} videos and {sum(len(s['links']) for s in R['stories'].values())} news items checked" + (f"; missing: {miss[:5]}" if miss else ""))

    # 3. grounding: nothing on the page is outside the store, and quotes are real
    invented = []
    for i, v in R["videos"].items():
        row = db.execute("SELECT url, title, text FROM items WHERE id=? AND last_run=?", (i, run_id)).fetchone()
        if not row or row["url"] != v["url"]:
            invented.append(i)
            continue
        d = v.get("desc") or {}
        q = norm(d.get("hook_quote") or "")
        if q and d.get("hook_source") == "caption" and q.strip(' ."!?') not in norm(row["title"] + " " + row["text"]):
            invented.append(i + " (hook quote)")
        if q and d.get("hook_source") != "caption" and not d.get("frames_seen"):
            invented.append(i + " (hook quote with no frame)")
    for sid, s in R["stories"].items():
        if not db.execute("SELECT 1 FROM stories WHERE id=? AND run_id=?", (sid, run_id)).fetchone():
            invented.append(sid)
        for l in s["links"]:
            row = db.execute("SELECT url, title FROM items WHERE id=?", (l["id"],)).fetchone()
            if not row or row["url"] != l["url"] or row["title"] != l["title"]:
                invented.append(l["id"])
    for fid, f in R["formats"].items():
        if not db.execute("SELECT 1 FROM formats WHERE id=? AND run_id=?", (fid, run_id)).fetchone():
            invented.append(fid)
        invented += [i for i in f["example_ids"] if i not in R["videos"]]
    for slug, L in R["lists"].items():
        for kind, pool in (("formats", R["formats"]), ("news", R["stories"]), ("videos", R["videos"])):
            for x in L[kind]:
                e = db.execute("SELECT relevance FROM evals WHERE run_id=? AND target_id=? AND app=?", (run_id, x["id"], slug)).fetchone()
                if x["id"] not in pool or not e or e["relevance"] != x["relevance"]:
                    invented.append(f"{slug}:{x['id']}")
    add("grounding check: zero invented items", not invented, f"{len(invented)} invented" + (f": {invented[:6]}" if invented else ""))

    # 4. each format has 3 or more real examples from 2 or more accounts
    thin = [f["name"] for f in R["formats"].values()
            if len(f["example_ids"]) < 3 or len({R["videos"][i]["author"] for i in f["example_ids"] if i in R["videos"]}) < 2]
    add("each format has 3 or more real examples", not thin and len(R["formats"]) > 0,
        f"{len(R['formats'])} formats; smallest has {min((len(f['example_ids']) for f in R['formats'].values()), default=0)} examples" + (f"; thin: {thin}" if thin else ""))

    # 4b. each platform score comes from the real examples on that platform
    from .report import platform_stats
    wrong = [f["name"] for f in R["formats"].values()
             if f.get("platforms") != platform_stats([i for i in f["example_ids"] if i in R["videos"]], R["videos"])
             or any(R["videos"][i]["platform"] not in R["platforms"] for i in f["example_ids"] if i in R["videos"])]
    scored = {p: sum(1 for f in R["formats"].values() if f["platforms"][p]["perf"] is not None) for p in R["platforms"]}
    add("each platform score comes from real examples on that platform", not wrong,
        "formats with a score: " + ", ".join(f"{p} {n}" for p, n in scored.items()) + (f"; wrong: {wrong[:4]}" if wrong else ""))

    # 5. ranked lists for the focus apps
    FOCUS = [s for s, p in config()["apps"].items() if p.get("focus") and s in {a["slug"] for a in R["apps"]}]  # focus apps that are on
    lack = [s for s in FOCUS + ["public"] if not R["lists"].get(s) or not R["lists"][s]["formats"] or not R["lists"][s]["news"]]
    add("ranked formats and news for Cue, Publik Clip, Nitro AI and the public", not lack,
        "; ".join(f"{s}: {len(R['lists'][s]['formats'])} formats, {len(R['lists'][s]['news'])} stories" for s in FOCUS + ["public"] if R["lists"].get(s)) + (f"; empty: {lack}" if lack else ""))

    # 6. weights come from live publik data of this run
    run = db.execute("SELECT started_at FROM runs WHERE id=?", (run_id,)).fetchone()
    stale = [a["slug"] for a in R["apps"] if a["fetched_at"] < run["started_at"] or a["installs"] is None]
    add("app weights come from live publik data of this run", not stale and len(R["apps"]) >= 1,
        ", ".join(f"{a['slug']} {a['installs']} installs, weight {a['weight']}" for a in R["apps"]))

    # 7. short-form and news sources both delivered
    okv = [s["source"] for s in R["sources"] if s["ok"] and s["source"] in ("youtube", "tiktok")]
    okn = [s["source"] for s in R["sources"] if s["ok"] and s["source"] in ("hackernews", "googlenews", "googletrends", "gdelt", "nichenews")]
    add("short-form sources and news sources delivered", len(okv) >= 1 and len(okn) >= 2, f"video: {okv}; news: {okn}")
    return _finish(db, run_id, checks)


def _finish(db, run_id, checks):
    passed = all(c["pass"] for c in checks)
    out = {"run": run_id, "pass": passed, "at": now(), "checks": checks}
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "verify.json"), "w", encoding="utf8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    return out
