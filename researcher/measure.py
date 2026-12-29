"""Stage 3. Performance from fetched numbers only. No LLM."""
from bisect import bisect_right
import json, math, os, re, statistics
from . import archetypes, db as D, recency
from .evidence import is_at_least
from .providers import apify
from .util import h, now

MAX_AGE_DAYS = recency.HARD_MAX_AGE_DAYS
HALF_LIFE_DAYS = 7
MIN_IG_BASELINE_VIDEOS = 5
MIN_ARCHETYPE_BASELINE_VIDEOS = 3
MIN_ARCHETYPE_BASELINE_MEDIAN = 50
WEIGHTS = {"outlier": 0.4, "pace": 0.3, "velocity": 0.2, "engagement": 0.1}
STOP = set("""the a an and or but of to in on for with at by from as is are was were be been it its this that these those
after before over under into about amid says say said new will has have had not you your his her their our they he she
who what when where why how than then more most up out off us vs via just now can could would should may might""".split())


def _pct(values):
    """value -> percentile rank in 0..1 among the list."""
    # NaNs contribute to the denominator but never compare <= to any value.
    ordered = []
    n = 0
    for value in values:
        n += 1
        if value == value:
            ordered.append(value)
    ordered.sort()
    return lambda v: bisect_right(ordered, v) / n if n and v == v else 0.0


def _median_without_index(ordered: list[float], index: int | None) -> float:
    """Median of a nonempty sorted baseline with one known position omitted."""
    count = len(ordered) - (index is not None)
    mid = count // 2
    upper = ordered[mid + (index is not None and index <= mid)]
    if count % 2:
        return upper
    lower = ordered[mid - 1 + (index is not None and index < mid)]
    return (lower + upper) / 2


def _norm_author(author) -> str:
    return (author or "").strip().lstrip("@").lower() if isinstance(author, str) else ""


def _parse_followers(val) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        iv = int(val)
        return iv if iv > 0 else None
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        if s.isdigit():
            iv = int(s)
            return iv if iv > 0 else None
    return None


def _creator_size_tier(followers: int | None) -> str:
    if followers is None or followers <= 0:
        return "unknown"
    if followers < 10_000:
        return "nano"
    if followers < 100_000:
        return "micro"
    if followers < 500_000:
        return "mid"
    return "macro"


def _detect_item_archetype(row, desc_dict: dict | None = None, *, extra: dict | None = None) -> str:
    desc = desc_dict if isinstance(desc_dict, dict) else {}
    if extra is None:
        extra = _json_dict(row["extra"] if "extra" in row.keys() else None)
    ex = extra or {}
    visual = (
        desc.get("format_visual")
        or desc.get("format_label")
        or ex.get("format_visual")
        or ex.get("visual")
        or None
    )
    if isinstance(visual, str):
        visual = visual.strip() or None
    else:
        visual = None
    title = str(row["title"] or "") if "title" in row.keys() else ""
    text = str(row["text"] or "") if "text" in row.keys() else ""
    what_happens = str(desc.get("what_happens") or "")
    combined_text = " ".join(p for p in (title, text, what_happens) if p).strip()
    duration_s = row["duration"] if "duration" in row.keys() else None

    cls_fn = getattr(archetypes, "classify_archetype", None)
    if callable(cls_fn):
        item_dict = {
            "id": row["id"],
            "platform": row["platform"],
            "title": title,
            "text": text,
            "duration": duration_s,
            "visual": visual,
            "format_visual": visual,
            "extra": ex,
        }
        res = cls_fn(item_dict)
        if isinstance(res, dict) and res.get("archetype"):
            return str(res["archetype"])
        if isinstance(res, str) and res.strip():
            return res.strip()

    res = archetypes.classify_item_archetype(visual, combined_text, duration_s)
    return str(res.get("archetype") or "talking_head")


def _json_dict(raw) -> dict | None:
    try:
        extra = json.loads(raw or "{}")
    except Exception:
        return None
    return extra if isinstance(extra, dict) else None


def _stored_archetype_views(db, run_id, active_rows):
    """Classify scored items and the measured peers that can contribute to their baselines."""
    active_ids = {row["id"] for row in active_rows}
    authors = {
        (row["platform"], key)
        for row in active_rows
        if (author := _norm_author(row["author"]))
        for key in (author, author + " (free)")
    }
    descriptions = {}
    try:
        descriptions = {
            row["item_id"]: row["data"] for row in db.execute("SELECT item_id, data FROM descriptions")
        }
    except Exception:
        pass

    q = """
        SELECT i.id, i.platform, i.author, i.title, i.text, i.published_at, i.duration, i.extra,
               COALESCE(
                   (SELECT s1.views FROM snapshots s1
                    WHERE s1.item_id = i.id AND s1.run_id = ? AND s1.views IS NOT NULL),
                   (SELECT s2.views FROM snapshots s2
                    WHERE s2.item_id = i.id AND (s2.run_id IS NULL OR s2.run_id <= ?) AND s2.views IS NOT NULL
                    ORDER BY s2.fetched_at DESC, s2.run_id DESC LIMIT 1)
               ) AS eff_views
        FROM items i
        WHERE i.kind = 'video'
    """
    arch_by_id: dict[str, str] = {}
    buckets: dict[tuple[str, str, str], list[tuple[str, float]]] = {}
    extras: dict[str, dict] = {}
    for row in db.execute(q, (run_id, run_id)):
        iid = row["id"]
        platform = row["platform"]
        akey = _norm_author(row["author"])
        v = row["eff_views"]
        is_peer = (
            bool(akey)
            and ((platform, akey) in authors or (platform, akey + " (free)") in authors)
            and row["published_at"] is not None
            and isinstance(v, (int, float))
            and not isinstance(v, bool)
        )
        if iid not in active_ids and not is_peer:
            continue
        raw_extra = row["extra"]
        extra = _json_dict(raw_extra)
        raw_desc = descriptions.get(iid)
        desc = _json_dict(raw_desc) if raw_desc else None
        arch = _detect_item_archetype(row, desc, extra=extra or {})
        if iid in active_ids:
            arch_by_id[iid] = arch
            if extra is not None:
                extras[iid] = extra
        if is_peer:
            basis = _basis(v, raw_extra, parsed=extra)
            buckets.setdefault((platform, akey + basis, arch), []).append((iid, float(v)))
    return arch_by_id, buckets, extras


BREAKOUT_MIN_VIEWS = 50_000
BREAKOUT_STRONG_VIEWS = 100_000
BREAKOUT_MIN_VTF = 2.0


def _breakout_metrics(
    views: float | None,
    followers: int | None,
    outlier: float | None,
    archetype_outlier: float | None,
) -> dict:
    """Compute small-creator follower breakout and bounded 0..10 breakout_score.

    A genuine breakout requires an absolute baseline view floor (>= 50,000 views,
    with stronger weight at >= 100,000 views) first, then linked to a real small/micro
    creator follower account (nano <10k or micro <100k followers, views/followers >= 2.0x).
    """
    tier = _creator_size_tier(followers)
    vtf = (
        round(views / followers, 4)
        if (views is not None and followers is not None and followers >= 100)
        else None
    )
    has_view_floor = views is not None and views >= BREAKOUT_MIN_VIEWS
    has_follower_link = (
        followers is not None
        and followers >= 100
        and tier in ("nano", "micro")
        and vtf is not None
        and vtf >= BREAKOUT_MIN_VTF
    )
    small_breakout = bool(has_view_floor and has_follower_link)

    if views is None or views <= 0:
        bscore = 0.0
    elif views < BREAKOUT_MIN_VIEWS:
        # Sub-50k videos are not viral breakouts regardless of ratio: cap score smoothly <= 1.0
        ratio_cap = min(1.0, views / float(BREAKOUT_MIN_VIEWS))
        bscore = round(min(1.0, max(0.0, ratio_cap * 1.0)), 4)
    else:
        best_out = max(
            (x for x in (outlier, archetype_outlier) if x is not None and x > 0),
            default=1.0,
        )
        median_lift = math.log2(max(best_out, 1.0))
        follower_lift = math.log2(max(vtf, 1.0)) if (vtf is not None and vtf > 0) else 0.0
        volume_bonus = 0.6 if views >= BREAKOUT_STRONG_VIEWS else 0.25
        tier_bonus = {
            "nano": 1.25,
            "micro": 0.75,
            "mid": 0.0,
            "macro": -2.0,
            "unknown": -0.5,
        }[tier]
        if tier == "macro" and (vtf is None or vtf < 1.0) and best_out < 1.5:
            bscore = 0.0
        else:
            bscore = round(
                min(10.0, max(0.0, median_lift + follower_lift + volume_bonus + tier_bonus)),
                4,
            )
    return {
        "author_followers": followers,
        "views_to_followers": vtf,
        "creator_size_tier": tier,
        "small_creator_breakout": small_breakout,
        "breakout_score": bscore,
    }


def _stored_ig_views_by_author(db, run_id) -> dict[str, list[float]]:
    """Collect stored Instagram video view counts per normalized author up to run_id."""
    q = """
        SELECT i.id, i.author, i.extra,
               COALESCE(
                   (SELECT s1.views FROM snapshots s1
                    WHERE s1.item_id = i.id AND s1.run_id = ? AND s1.views IS NOT NULL),
                   (SELECT s2.views FROM snapshots s2
                    WHERE s2.item_id = i.id AND (s2.run_id IS NULL OR s2.run_id <= ?) AND s2.views IS NOT NULL
                    ORDER BY s2.fetched_at DESC, s2.run_id DESC LIMIT 1)
               ) AS eff_views
        FROM items i
        WHERE i.kind = 'video' AND i.platform = 'instagram'
    """
    by_author: dict[str, list[float]] = {}
    for row in db.execute(q, (run_id, run_id)).fetchall():
        akey = _norm_author(row["author"])
        v = row["eff_views"]
        if akey and v is not None and not isinstance(v, bool) and isinstance(v, (int, float)):
            by_author.setdefault(akey + _basis(v, row["extra"]), []).append(v)
    return by_author


def _basis(views, extra, *, parsed: dict | None = None) -> str:
    """Free Instagram counts are lower than paid ones, so the two are never compared with each other (IG5)."""
    if '"free_views"' not in (extra or ""):
        return ""
    if parsed is None:
        parsed = json.loads(extra)
    return " (free)" if is_at_least(views, parsed) else ""


def _coerce_reel_for_upsert(reel: dict, fallback_author: str) -> dict | None:
    if not isinstance(reel, dict):
        return None
    iid = reel.get("id")
    url = reel.get("url")
    if not iid and reel.get("shortCode"):
        iid = f"ig:{reel['shortCode']}"
    if not url and iid and str(iid).startswith("ig:"):
        url = f"https://www.instagram.com/reel/{str(iid)[3:]}/"
    if not iid or not url:
        return None
    metrics = dict(reel.get("metrics") or {})
    for mk in ("views", "likes", "comments", "shares", "saves"):
        if metrics.get(mk) is None and reel.get(mk) is not None:
            metrics[mk] = reel.get(mk)
    extra = dict(reel.get("extra") or {})
    if reel.get("thumbnail_url") and not extra.get("thumb"):
        extra["thumb"] = reel["thumbnail_url"]
    if reel.get("video_url") and not extra.get("video_url"):
        extra["video_url"] = reel["video_url"]
        extra["videoUrl"] = reel["video_url"]
    if reel.get("transcript") is not None and "transcript" not in extra:
        extra["transcript"] = reel["transcript"]
    return {
        "id": str(iid),
        "kind": reel.get("kind") or "video",
        "platform": "instagram",
        "url": str(url),
        "title": reel.get("title") or (reel.get("text") or "")[:120],
        "text": reel.get("text") if reel.get("text") is not None else (reel.get("title") or ""),
        "author": (reel.get("author") or fallback_author or "").strip().lstrip("@"),
        "published_at": reel.get("published_at"),
        "duration": reel.get("duration") if reel.get("duration") is not None else reel.get("duration_s"),
        "fetched_at": reel.get("fetched_at"),
        "enriched_at": reel.get("enriched_at"),
        "extra": extra,
        "niches": list(reel.get("niches") or []),
        "metrics": metrics,
    }


def _ig_channel_baseline(views, author_views: list[float]):
    """Compute exact (outlier, baseline_median, baseline_n, outlier_basis) when >= 5 reels exist."""
    if len(author_views) < MIN_IG_BASELINE_VIDEOS:
        return None, None, 0, None
    return _ig_baseline_details(views, statistics.median(author_views), len(author_views))


def _ig_baseline_details(views, med, bn):
    outlier = views / max(med, 100)
    if med < 100:
        basis = f"views / 100, because the median of the account's last {bn} Reels is only {int(med)}"
    else:
        basis = f"views / median views of the account's last {bn} Reels ({int(med)})"
    return outlier, med, bn, basis


def videos(db, run_id, *, fetch_ig_baselines: bool = False, ig_baseline_limit: int = 0):
    t = now()
    # Keep the previous-snapshot ordering when views are missing or times tie.
    current_sql = """
        SELECT i.*, s.views, s.likes, s.comments, s.shares, s.saves, s.fetched_at,
               prev.views AS previous_views, prev.fetched_at AS previous_fetched_at
        FROM items i
        JOIN snapshots s ON s.item_id = i.id AND s.run_id = ?
        LEFT JOIN snapshots prev ON prev.item_id = i.id AND prev.run_id = (
            SELECT p.run_id FROM snapshots p
            WHERE p.item_id = i.id AND p.run_id < s.run_id AND p.views IS NOT NULL
            ORDER BY p.fetched_at DESC LIMIT 1
        )
        WHERE i.kind = 'video'
    """
    rows = db.execute(current_sql, (run_id,)).fetchall()

    ig_views = _stored_ig_views_by_author(db, run_id)
    want_ig_fetch = bool(
        fetch_ig_baselines
        or (isinstance(ig_baseline_limit, int) and not isinstance(ig_baseline_limit, bool) and ig_baseline_limit > 0)
        or os.environ.get("RESEARCHER_IG_BASELINES") == "1"
    )
    if want_ig_fetch:
        eff_limit = ig_baseline_limit if (isinstance(ig_baseline_limit, int) and ig_baseline_limit > 0) else 18
        missing_authors: dict[str, str] = {}
        for r in rows:
            if r["platform"] == "instagram":
                akey = _norm_author(r["author"])
                if akey and len(ig_views.get(akey, [])) < MIN_IG_BASELINE_VIDEOS and akey not in missing_authors:
                    missing_authors[akey] = r["author"]
        if missing_authors:
            any_upserted = False
            for akey, raw_handle in missing_authors.items():
                try:
                    fetched = apify.instagram_creator_reels(raw_handle, limit=eff_limit, conn=db, run_id=run_id)
                except Exception:
                    continue
                for reel in fetched or []:
                    coerced = _coerce_reel_for_upsert(reel, raw_handle)
                    if coerced is not None:
                        D.upsert_item(db, run_id, coerced)
                        any_upserted = True
            if any_upserted:
                db.commit()
                ig_views = _stored_ig_views_by_author(db, run_id)
                rows = db.execute(current_sql, (run_id,)).fetchall()

    active = []
    tiktok_views = {}
    for r in rows:
        v = r["views"]
        if v is None:
            continue
        if r["platform"] == "tiktok":
            tiktok_views.setdefault(r["author"], []).append(v)
        if r["published_at"] is not None:
            age = max((t - r["published_at"]) / 86400, 0.25)
            if age <= MAX_AGE_DAYS:
                active.append((r, age))

    arch_by_id, arch_buckets, extras = _stored_archetype_views(db, run_id, [row for row, _ in active])
    arch_baselines = {}
    for key, entries in arch_buckets.items():
        entries.sort(key=lambda entry: entry[1])
        arch_baselines[key] = ([views for _, views in entries], {iid: i for i, (iid, _) in enumerate(entries)})

    tiktok_baselines = {}
    for author, values in tiktok_views.items():
        if len(values) > 3:
            values.sort()
            tiktok_baselines[author] = (values, {value: i for i, value in enumerate(values)})

    ig_baselines = {
        author: (statistics.median(values), len(values))
        for author, values in ig_views.items() if len(values) >= MIN_IG_BASELINE_VIDEOS
    }
    raw = {}
    for r, age in active:
        parts = {"age_days": round(age, 1)}
        v = r["views"]
        iid = r["id"]
        akey = _norm_author(r["author"])
        basis_key = akey + _basis(v, r["extra"], parsed=extras.get(iid)) if akey else ""
        if r["platform"] == "tiktok":
            baseline = tiktok_baselines.get(r["author"])
            if baseline is not None:
                ordered, positions = baseline
                n = len(ordered) - 1
                med = _median_without_index(ordered, positions[v])
                parts["outlier"] = v / max(med, 100)
                parts["baseline_n"] = n
                parts["baseline_median"] = med
                if med < 100:
                    parts["outlier_basis"] = f"views / 100, because the median of {n} other videos of the account is only {int(med)}"
                else:
                    parts["outlier_basis"] = f"views / median views of {n} other videos of the account ({int(med)})"
        elif r["platform"] == "instagram":
            baseline = ig_baselines.get(basis_key)
            if baseline is not None:
                outlier, med, bn, basis = _ig_baseline_details(v, *baseline)
                parts["outlier"] = outlier
                parts["baseline_n"] = bn
                parts["baseline_median"] = med
                parts["outlier_basis"] = basis
            else:
                ex = extras[iid] if iid in extras else json.loads(r["extra"] or "{}")
                if ex.get("channel_median") is not None and (ex.get("channel_count") or 0) >= MIN_IG_BASELINE_VIDEOS:
                    med = ex["channel_median"]
                    bn = int(ex["channel_count"])
                    parts["outlier"] = v / max(med, 100)
                    parts["baseline_n"] = bn
                    parts["baseline_median"] = med
                    if med < 100:
                        parts["outlier_basis"] = f"views / 100, because the median of the account's last {bn} Reels is only {int(med)}"
                    else:
                        parts["outlier_basis"] = f"views / median views of the account's last {bn} Reels ({int(med)})"
        elif r["platform"] == "youtube":
            ex = extras[iid] if iid in extras else json.loads(r["extra"] or "{}")
            if ex.get("channel_median") is not None and (ex.get("channel_count") or 0) >= 4:
                med = ex["channel_median"]
                parts["outlier"] = v / max(med, 100)
                parts["baseline_n"] = int(ex["channel_count"])
                parts["baseline_median"] = med
                if med < 100:
                    suf = " (rounded)" if ex.get("channel_median_rounded") else ""
                    parts["outlier_basis"] = f"views / 100, because the median of the channel's last {ex['channel_count']} Shorts is only {int(med)}{suf}"
                else:
                    med_txt = f"{int(med)}, rounded" if ex.get("channel_median_rounded") else str(int(med))
                    parts["outlier_basis"] = f"views / median views of the channel's last {ex['channel_count']} Shorts ({med_txt})"
        parts["pace"] = v / age
        eng = sum(x or 0 for x in (r["likes"], r["comments"], r["shares"], r["saves"]))
        if v > 0 and r["likes"] is not None:
            parts["engagement"] = eng / v
        previous_views = r["previous_views"]
        if previous_views is not None and r["fetched_at"] - r["previous_fetched_at"] >= 1200 and v >= previous_views:
            hours = (r["fetched_at"] - r["previous_fetched_at"]) / 3600
            parts["velocity"] = (v - previous_views) / hours
            parts["velocity_hours"] = round(hours, 2)

        detected_arch = arch_by_id.get(iid) or _detect_item_archetype(r)
        parts["detected_archetype"] = detected_arch
        arch_baseline = arch_baselines.get((r["platform"], basis_key, detected_arch))
        arch_baseline_n = None
        arch_baseline_median = None
        arch_outlier = None
        if arch_baseline is not None:
            ordered, positions = arch_baseline
            position = positions.get(iid)
            n = len(ordered) - (position is not None)
            if n >= MIN_ARCHETYPE_BASELINE_VIDEOS:
                arch_med = _median_without_index(ordered, position)
                if arch_med >= MIN_ARCHETYPE_BASELINE_MEDIAN:
                    arch_baseline_n = n
                    arch_baseline_median = arch_med
                    arch_outlier = round(v / arch_med, 4)
        parts["archetype_baseline_n"] = arch_baseline_n
        parts["archetype_baseline_median"] = arch_baseline_median
        parts["archetype_outlier"] = arch_outlier

        followers = _parse_followers(r["author_followers"] if "author_followers" in r.keys() else None)
        parts.update(_breakout_metrics(v, followers, parts.get("outlier"), arch_outlier))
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


_STORY_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9'’.-]*[a-z0-9]|[a-z0-9]")


def _tokens(s):
    return {w for w in _STORY_TOKEN_RE.findall((s or "").lower()) if len(w) >= 3 and w not in STOP}


def stories(db, run_id):
    """Group news items that tell the same story, then give each story a heat number."""
    t = now()
    rows = db.execute("""SELECT i.*, s.points, s.comments, s.rank, s.views FROM items i JOIN snapshots s
                         ON s.item_id=i.id AND s.run_id=? WHERE i.kind='news'""", (run_id,)).fetchall()
    rows = [r for r in rows if not r["published_at"] or t - r["published_at"] < 7 * 86400]
    hn_pct = _pct([r["points"] or 0 for r in rows if r["platform"] == "hackernews"])

    def signal(r, ex):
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
            jac = inter / max(len(tk) + len(c["tokens"]) - inter, 1)
            if jac >= 0.45 or inter >= 5 or (term and term <= c["tokens"]):
                best = c
                break
        if best is None:
            best = {"tokens": set(tk), "members": []}
            clusters.append(best)
        best["members"].append((r, signal(r, ex)))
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
