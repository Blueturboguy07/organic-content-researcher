"""Stage 3. Performance from fetched numbers only. No LLM."""
import json, math, re, statistics
from .util import h, now

MAX_AGE_DAYS = 60
HALF_LIFE_DAYS = 21
WEIGHTS = {"outlier": 0.4, "pace": 0.3, "velocity": 0.2, "engagement": 0.1}
STOP = set("""the a an and or but of to in on for with at by from as is are was were be been it its this that these those
after before over under into about amid says say said new will has have had not you your his her their our they he she
who what when where why how than then more most up out off us vs via just now can could would should may might""".split())


def _pct(values):
    """value -> percentile rank in 0..1 among the list."""
    s = sorted(values)
    n = len(s)
    return lambda v: (sum(1 for x in s if x <= v) / n) if n else 0.0


def videos(db, run_id):
    t = now()
    rows = db.execute("""SELECT i.*, s.views, s.likes, s.comments, s.shares, s.saves, s.fetched_at FROM items i
                         JOIN snapshots s ON s.item_id=i.id AND s.run_id=? WHERE i.kind='video'""", (run_id,)).fetchall()
    medians = {}
    for r in rows:
        if r["platform"] == "tiktok" and r["views"] is not None:
            medians.setdefault(r["author"], []).append(r["views"])
    raw = {}
    for r in rows:
        if r["views"] is None or r["published_at"] is None:
            continue
        age = max((t - r["published_at"]) / 86400, 0.25)
        if age > MAX_AGE_DAYS:
            continue
        parts = {"age_days": round(age, 1)}
        v = r["views"]
        if r["platform"] == "tiktok":
            others = list(medians.get(r["author"], []))
            if v in others:
                others.remove(v)
            if len(others) >= 3:
                med = statistics.median(others)
                parts["outlier"] = v / max(med, 100)
                parts["outlier_basis"] = f"views / median views of {len(others)} other videos of the account ({int(med)})"
        elif r["platform"] == "youtube":
            ex = json.loads(r["extra"] or "{}")
            if ex.get("channel_median") is not None and (ex.get("channel_count") or 0) >= 4:
                parts["outlier"] = v / max(ex["channel_median"], 100)
                parts["outlier_basis"] = f"views / median views of the channel's last {ex['channel_count']} Shorts ({int(ex['channel_median'])})"
        parts["pace"] = v / age
        eng = sum(x or 0 for x in (r["likes"], r["comments"], r["shares"], r["saves"]))
        if v > 0 and r["likes"] is not None:
            parts["engagement"] = eng / v
        prev = db.execute("SELECT views, fetched_at FROM snapshots WHERE item_id=? AND run_id<? AND views IS NOT NULL "
                          "ORDER BY fetched_at DESC LIMIT 1", (r["id"], run_id)).fetchone()
        if prev and r["fetched_at"] - prev["fetched_at"] >= 1200 and v >= prev["views"]:
            hours = (r["fetched_at"] - prev["fetched_at"]) / 3600
            parts["velocity"] = (v - prev["views"]) / hours
            parts["velocity_hours"] = round(hours, 2)
        raw[r["id"]] = (r["platform"], parts)

    db.execute("DELETE FROM scores WHERE run_id=?", (run_id,))
    for platform in {p for p, _ in raw.values()}:
        group = {k: parts for k, (p, parts) in raw.items() if p == platform}
        pct = {m: _pct([p[m] for p in group.values() if m in p]) for m in WEIGHTS}
        for iid, parts in group.items():
            num = den = 0.0
            for m, w in WEIGHTS.items():
                if m in parts:
                    parts[m + "_pct"] = round(pct[m](parts[m]), 3)
                    num += w * parts[m + "_pct"]
                    den += w
            decay = 0.5 ** (parts["age_days"] / HALF_LIFE_DAYS)
            parts["recency"] = round(decay, 3)
            perf = (num / den) * (0.5 + 0.5 * decay) if den else 0.0
            for m in WEIGHTS:
                if m in parts:
                    parts[m] = round(parts[m], 4)
            db.execute("INSERT INTO scores VALUES(?,?,?,?)", (run_id, iid, round(perf, 4), json.dumps(parts)))
    db.commit()
    return len(raw)


def _tokens(s):
    return {w for w in re.findall(r"[a-z0-9][a-z0-9'’.-]*[a-z0-9]|[a-z0-9]", (s or "").lower()) if len(w) >= 3 and w not in STOP}


def stories(db, run_id):
    """Group news items that tell the same story, then give each story a heat number."""
    t = now()
    rows = db.execute("""SELECT i.*, s.points, s.comments, s.rank, s.views FROM items i JOIN snapshots s
                         ON s.item_id=i.id AND s.run_id=? WHERE i.kind='news'""", (run_id,)).fetchall()
    rows = [r for r in rows if not r["published_at"] or t - r["published_at"] < 7 * 86400]
    hn_pct = _pct([r["points"] or 0 for r in rows if r["platform"] == "hackernews"])

    def signal(r):
        ex = json.loads(r["extra"] or "{}")
        if r["platform"] == "hackernews":
            return 0.9 * hn_pct(r["points"] or 0)
        if r["platform"] == "googlenews":
            if ex.get("topic") == "NICHE":
                return 0.2 + 0.4 * (1 - ((r["rank"] or 8) - 1) / 8)
            base = 1.0 if ex.get("topic") == "TOP" else 0.7
            return min(1.0, base * (1 - ((r["rank"] or 25) - 1) / 25) + 0.03 * (ex.get("related") or 0))
        if r["platform"] == "googletrends":
            return min(1.0, math.log10(max(r["views"] or 1000, 10)) / 7)
        return 0.3 * (1 - ((r["rank"] or 60) - 1) / 60)

    prio = {"googlenews": 0, "hackernews": 1, "googletrends": 2, "gdelt": 3}
    order = sorted(rows, key=lambda r: (prio.get(r["platform"], 9), r["rank"] or 99))
    clusters = []
    for r in order:
        ex = json.loads(r["extra"] or "{}")
        tk = _tokens(r["title"])
        term = _tokens(ex.get("search_term", ""))
        best = None
        for c in clusters:
            inter = len(tk & c["tokens"])
            jac = inter / max(len(tk | c["tokens"]), 1)
            if jac >= 0.45 or inter >= 5 or (term and term <= c["tokens"]):
                best = c
                break
        if best is None:
            best = {"tokens": set(tk), "members": []}
            clusters.append(best)
        best["members"].append((r, signal(r)))
        best["tokens"] |= term

    db.execute("DELETE FROM stories WHERE run_id=?", (run_id,))
    for c in clusters:
        miss, by_source = 1.0, {}
        for r, s in c["members"]:
            by_source[r["platform"]] = max(by_source.get(r["platform"], 0), s)
        for s in by_source.values():
            miss *= 1 - 0.85 * s
        lead = c["members"][0][0]
        sid = "story:" + h(lead["id"])
        parts = {"sources": {k: round(v, 3) for k, v in by_source.items()}, "source_count": len(by_source),
                 "item_count": len(c["members"])}
        db.execute("INSERT OR REPLACE INTO stories VALUES(?,?,?,?,?,?)",
                   (run_id, sid, lead["title"], round(1 - miss, 4), json.dumps(parts),
                    json.dumps([r["id"] for r, _ in c["members"]])))
    db.commit()
    return len(clusters)
