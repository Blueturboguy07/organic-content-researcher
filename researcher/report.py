"""Stage 7. Rank with a fixed formula, keep only items whose source link opens, write out/report.json. No LLM."""
import json, os, time
from . import links
from .collectors.apps import evaluated_apps
from .db import ground
from .util import ROOT, load_json, log

OUT = os.path.join(ROOT, "out")
MIN_REL = 2
MIN_REL_NEWS = 3   # a story must be a good fit; relevance 2 fills the list only when fewer than 3 stories fit
NEWS_PER_APP = 15
OUTLIERS_PER_APP = 12
PLATFORMS = ["tiktok", "youtube", "instagram"]
EXAMPLES_PER_PLATFORM = 6
MIN_FOR_PLATFORM_SCORE = 2   # a platform score needs 2 or more real examples on that platform


def platform_stats(ids, videos):
    """Score of one format on each platform, from its real examples on that platform. No LLM."""
    out = {}
    for p in PLATFORMS:
        ex = [videos[i] for i in ids if videos[i]["platform"] == p]
        scored = sorted((v["perf"] for v in ex if v["perf"] is not None), reverse=True)
        views = sorted(v["numbers"]["views"] for v in ex if v["numbers"].get("views") is not None)
        out[p] = {"examples": len(ex), "accounts": len({v["author"] for v in ex}),
                  "perf": round(sum(scored[:3]) / len(scored[:3]), 4) if len(scored) >= MIN_FOR_PLATFORM_SCORE else None,
                  "median_views": views[len(views) // 2] if views else None}
    return out


def _embed(v):
    if v["platform"] == "youtube":
        return "https://www.youtube.com/embed/" + v["id"][3:]
    if v["platform"] == "tiktok":
        return "https://www.tiktok.com/embed/v2/" + v["id"][3:]
    return None  # Instagram refuses embedded players for many reels: the page shows a link


def _video(db, run_id, iid):
    r = db.execute("""SELECT i.*, s.views, s.likes, s.comments, s.shares, s.saves, s.fetched_at, sc.perf, sc.parts
                      FROM items i JOIN snapshots s ON s.item_id=i.id AND s.run_id=?
                      LEFT JOIN scores sc ON sc.item_id=i.id AND sc.run_id=? WHERE i.id=?""", (run_id, run_id, iid)).fetchone()
    if not r:
        return None
    ex = json.loads(r["extra"] or "{}")
    d = db.execute("SELECT data, frames FROM descriptions WHERE item_id=?", (iid,)).fetchone()
    v = {"id": iid, "platform": r["platform"], "url": r["url"], "author": r["author"], "title": r["title"],
         "published_at": r["published_at"], "duration": r["duration"], "followers": r["author_followers"],
         "thumb": ex.get("thumb"), "found_by": ex.get("found_by"), "seed": bool(ex.get("seed")),
         "numbers": {k: r[k] for k in ("views", "likes", "comments", "shares", "saves") if r[k] is not None},
         "fetched_at": r["fetched_at"], "perf": r["perf"], "parts": json.loads(r["parts"] or "{}"),
         "niches": json.loads(r["niches"] or "[]")}
    v["embed"] = _embed(v)
    if d:
        dd = json.loads(d["data"])
        v["desc"] = {k: dd.get(k) for k in ("hook_quote", "hook_source", "hook_type", "visual", "what_happens", "structure",
                                            "cta", "topic", "onscreen_text", "language")}
        v["desc"]["frames_seen"] = d["frames"]
    return v


def build(db, run_id):
    os.makedirs(OUT, exist_ok=True)
    cfg = load_json(os.path.join(ROOT, "config", "apps.json"))
    apps = evaluated_apps(db)
    evals = {}
    for e in db.execute("SELECT * FROM evals WHERE run_id=?", (run_id,)):
        evals.setdefault(e["app"], {})[e["target_id"]] = e

    # candidates
    formats = {f["id"]: dict(f) for f in db.execute("SELECT * FROM formats WHERE run_id=?", (run_id,))}
    stories = {s["id"]: dict(s) for s in db.execute("SELECT * FROM stories WHERE run_id=?", (run_id,))}
    want_videos, want_stories = set(), set()
    plat = {r["id"]: r["platform"] for r in db.execute("SELECT id, platform FROM items WHERE kind='video'")}
    for f in formats.values():
        ids, per = [], {}
        for i in json.loads(f["example_ids"]):   # sorted by performance; keep the best of each platform
            p = plat.get(i)
            if per.get(p, 0) < EXAMPLES_PER_PLATFORM:
                per[p] = per.get(p, 0) + 1
                ids.append(i)
        f["example_ids"] = ids
        want_videos |= set(ids)
    outl = {}
    for a in apps:
        slug = a["slug"]
        rows = db.execute("""SELECT sc.item_id, sc.perf FROM scores sc JOIN items i ON i.id=sc.item_id
                             WHERE sc.run_id=? AND i.niches LIKE ? ORDER BY sc.perf DESC""", (run_id, f'%"{slug}"%')).fetchall()
        picks = []
        for r in rows:
            e = evals.get(slug, {}).get(r["item_id"])
            if e and e["relevance"] >= MIN_REL:
                picks.append((r["item_id"], e))
        picks.sort(key=lambda p: -(p[1]["relevance"] / 5) * (db.execute(
            "SELECT perf FROM scores WHERE run_id=? AND item_id=?", (run_id, p[0])).fetchone()["perf"] or 0))
        outl[slug] = picks[:OUTLIERS_PER_APP + 6]
        want_videos |= {p[0] for p in picks[:OUTLIERS_PER_APP + 6]}
    seeds = [r["id"] for r in db.execute("SELECT id FROM items WHERE platform='instagram' AND last_run=?", (run_id,))]
    want_videos |= set(seeds)
    for slug in [a["slug"] for a in apps] + ["public"]:
        ranked = sorted((e for tid, e in evals.get(slug, {}).items() if tid in stories and e["relevance"] >= MIN_REL),
                        key=lambda e: (e["relevance"] < MIN_REL_NEWS, -(e["relevance"] / 5) * stories[e["target_id"]]["heat"]))
        want_stories |= {e["target_id"] for e in ranked[:NEWS_PER_APP + 5]}
    want_stories |= {s["id"] for s in sorted(stories.values(), key=lambda s: -s["heat"])[:30]}

    videos = {i: v for i in want_videos if (v := _video(db, run_id, i))}
    story_out = {}
    for sid in want_stories:
        s = stories[sid]
        ls = []
        for iid in json.loads(s["member_ids"]):
            r = db.execute("""SELECT i.*, sn.points, sn.comments, sn.rank, sn.views, sn.fetched_at FROM items i
                              JOIN snapshots sn ON sn.item_id=i.id AND sn.run_id=? WHERE i.id=?""", (run_id, iid)).fetchone()
            if not r:
                continue
            ex = json.loads(r["extra"] or "{}")
            ls.append({"id": iid, "platform": r["platform"], "url": r["url"], "title": r["title"], "publisher": r["author"],
                       "published_at": r["published_at"], "fetched_at": r["fetched_at"], "topic": ex.get("topic"),
                       "article_url": ex.get("article_url"), "search_term": ex.get("search_term"),
                       "numbers": {k: v for k, v in (("points", r["points"] if r["platform"] == "hackernews" else None),
                                                     ("comments", r["comments"]), ("rank_in_feed", r["rank"]),
                                                     ("searches", r["views"] if r["platform"] == "googletrends" else None),
                                                     ("related_articles", ex.get("related"))) if v is not None}})
        story_out[sid] = {"id": sid, "title": s["title"], "heat": s["heat"], "parts": json.loads(s["parts"]), "links": ls}

    # gate: the source link must open
    ok = links.check_many(db, [v["url"] for v in videos.values()] + [l["url"] for s in story_out.values() for l in s["links"]])
    dropped = {"videos": 0, "stories": 0, "formats": 0}
    for i in [i for i, v in videos.items() if not ok.get(v["url"])]:
        ground(db, run_id, "report", "video left out: the source link did not open", videos[i]["url"])
        del videos[i]
        dropped["videos"] += 1
    for sid in list(story_out):
        story_out[sid]["links"] = [l for l in story_out[sid]["links"] if ok.get(l["url"])]
        if not story_out[sid]["links"]:
            ground(db, run_id, "report", "story left out: no source link opened", story_out[sid]["title"])
            del story_out[sid]
            dropped["stories"] += 1
    fmt_out = {}
    for fid, f in formats.items():
        ids = [i for i in f["example_ids"] if i in videos]
        if len(ids) < 3 or len({videos[i]["author"] for i in ids}) < 2:
            ground(db, run_id, "report", "format left out: fewer than 3 examples with a link that opens", f["name"])
            dropped["formats"] += 1
            continue
        top = [videos[i]["perf"] for i in ids if videos[i]["perf"] is not None][:3]
        ps = platform_stats(ids, videos)
        ranked = sorted((p for p in PLATFORMS if ps[p]["perf"] is not None), key=lambda p: -ps[p]["perf"])
        fmt_out[fid] = {"id": fid, "name": f["name"], "definition": f["definition"], "steps": json.loads(f["steps"]),
                        "example_ids": ids, "accounts": len({videos[i]["author"] for i in ids}),
                        "perf": round(sum(top) / len(top), 4) if top else 0.0,
                        "platforms": ps, "best_platform": ranked[0] if ranked else None}

    # rank: final = performance x relevance x app weight. The page shows each number.
    app_out, lists = [], {}
    weight = {a["slug"]: a["weight"] for a in apps}
    for a in list(apps) + [None]:
        slug = a["slug"] if a else "public"
        ev = evals.get(slug, {})
        fl = [{"id": fid, "relevance": ev[fid]["relevance"], "reason": ev[fid]["reason"], "angle": ev[fid]["angle"],
               "score": round(f["perf"] * ev[fid]["relevance"] / 5, 4)}
              for fid, f in fmt_out.items() if fid in ev and ev[fid]["relevance"] >= MIN_REL]
        fl.sort(key=lambda x: -x["score"])
        nl = [{"id": sid, "relevance": ev[sid]["relevance"], "reason": ev[sid]["reason"], "angle": ev[sid]["angle"],
               "score": round(s["heat"] * ev[sid]["relevance"] / 5, 4)}
              for sid, s in story_out.items() if sid in ev and ev[sid]["relevance"] >= MIN_REL]
        nl.sort(key=lambda x: -x["score"])
        good = [x for x in nl if x["relevance"] >= MIN_REL_NEWS]
        nl = good if len(good) >= 3 else good + [x for x in nl if x["relevance"] < MIN_REL_NEWS][:3 - len(good)]
        ol = [{"id": i, "relevance": e["relevance"], "reason": e["reason"],
               "score": round((videos[i]["perf"] or 0) * e["relevance"] / 5, 4)}
              for i, e in outl.get(slug, []) if i in videos][:OUTLIERS_PER_APP]
        lists[slug] = {"formats": fl, "news": nl[:NEWS_PER_APP], "videos": ol}
        if a:
            prof = json.loads(a["profile"])
            app_out.append({"slug": slug, "name": a["name"], "tagline": a["tagline"], "replaces": a["replaces"],
                            "installs": a["installs"], "rank_score": round(a["rank_score"], 2), "weight": a["weight"],
                            "focus": bool(a["focus"]), "builder_app": bool(a["builder_app"]), "fetched_at": a["fetched_at"],
                            "source_url": a["source_url"], "what": prof.get("what"), "audience": prof.get("audience")})
    # one list across apps: sum over apps of weight x relevance, times performance
    allf = []
    tw = sum(weight.values()) or 1
    for fid, f in fmt_out.items():
        per = {s: evals.get(s, {}).get(fid) for s in weight}
        fit = sum(weight[s] * (e["relevance"] / 5) for s, e in per.items() if e) / tw
        allf.append({"id": fid, "fit": round(fit, 4), "score": round(f["perf"] * fit, 4),
                     "by_app": {s: e["relevance"] for s, e in per.items() if e}})
    allf.sort(key=lambda x: -x["score"])
    hot = sorted(story_out.values(), key=lambda s: -s["heat"])[:30]

    used_v = {i for f in fmt_out.values() for i in f["example_ids"]} | {o["id"] for l in lists.values() for o in l["videos"]} | \
             {i for i in seeds if i in videos}
    used_s = {n["id"] for l in lists.values() for n in l["news"]} | {s["id"] for s in hot}
    run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    cost = db.execute("SELECT COALESCE(SUM(micros),0) m, COUNT(*) n FROM llm_log WHERE run_id=?", (run_id,)).fetchone()
    report = {
        "run": {"id": run_id, "started_at": run["started_at"], "built_at": int(time.time())},
        "formula": "final = performance x (relevance / 5) x app weight. Performance and heat come from fetched numbers. "
                   "Relevance comes from the LLM. App weight comes from live installs on publik.",
        "sources": [dict(r) for r in db.execute("SELECT source, ok, count, error FROM source_status WHERE run_id=?", (run_id,))],
        "apps": app_out, "public": cfg["public"], "platforms": PLATFORMS,
        "platform_note": "A platform score is the mean performance of the top 3 real examples of the format on that platform. "
                         "Performance is a percentile inside one platform, so a score says how strong the format is among "
                         "the videos fetched from that platform. A platform score needs 2 or more examples there.",
        "platform_supply": {p: db.execute("SELECT COUNT(*) FROM scores sc JOIN items i ON i.id=sc.item_id WHERE sc.run_id=? AND i.platform=?",
                                           (run_id, p)).fetchone()[0] for p in PLATFORMS},
        "videos": {i: videos[i] for i in used_v}, "formats": fmt_out,
        "stories": {i: story_out[i] for i in used_s}, "lists": lists, "all_formats": allf,
        "hot_news": [s["id"] for s in hot], "seeds": [i for i in seeds if i in videos],
        "counts": {"items_in_store": db.execute("SELECT COUNT(*) FROM items WHERE last_run=?", (run_id,)).fetchone()[0],
                   "videos_scored": db.execute("SELECT COUNT(*) FROM scores WHERE run_id=?", (run_id,)).fetchone()[0],
                   "videos_described": db.execute("SELECT COUNT(*) FROM descriptions").fetchone()[0],
                   "stories": len(stories), "left_out_by_link_check": dropped},
        "grounding": [dict(r) for r in db.execute(
            "SELECT stage, problem, COUNT(*) n FROM grounding_log WHERE run_id=? GROUP BY 1,2", (run_id,))],
        "llm": {"calls": cost["n"], "cost_usd": round(cost["m"] / 1e6, 4)},
    }
    with open(os.path.join(OUT, "report.json"), "w", encoding="utf8") as f:
        json.dump(report, f, ensure_ascii=False)
    db.commit()
    log(f"  report: {len(fmt_out)} formats, {len(report['videos'])} videos, {len(report['stories'])} stories, left out {dropped}")
    return report
