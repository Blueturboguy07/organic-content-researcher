"""Pure decision functions. Same input, same output. No clock, no files, no network."""
from fractions import Fraction
import math
import re
from urllib.parse import parse_qs, urlsplit

from .recency import HARD_MAX_AGE_DAYS

RECENCY_HALF_LIFE_DAYS = 7.0

STRONG_RELEVANCE = 4
MIN_HIGH_MEDIAN = 500
CONFIDENCE_CAP = 0.74

_NUM_RE = re.compile(
    r"(?<!\d)(?P<num>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|(?<![a-zA-Z0-9_.])\.\d+)(?!\d)"
    r"(?P<suf>%|[xkm](?![a-z0-9]))?",
    re.IGNORECASE,
)


def _is_num(x):
    if isinstance(x, bool):
        return False
    if isinstance(x, int):
        return True
    if isinstance(x, float):
        return math.isfinite(x)
    return False


def _clamp(x, lo, hi):
    if not _is_num(x):
        return float(lo)
    if x <= lo:
        return float(lo)
    if x >= hi:
        return float(hi)
    return float(x)


def _norm(s):
    if not isinstance(s, str):
        return ""
    s = s.lower().replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).strip()


def _author(video):
    a = video.get("author")
    return a.strip().lower() if isinstance(a, str) else ""


def _safe_str(x, limit=60):
    try:
        return str(x)[:limit]
    except Exception:
        return type(x).__name__


def _id_key(x):
    if isinstance(x, str):
        return (0, x)
    if _is_num(x):
        return (1, x)
    return (2, _safe_str(x))


def _safe_get(mapping, key, default=None):
    if not isinstance(mapping, dict):
        return default
    try:
        return mapping.get(key, default)
    except TypeError:
        return default


def canonical_url(url) -> str:
    if not isinstance(url, str):
        return ""
    s = url.strip()
    if not s or any(ord(c) < 32 or ord(c) == 127 for c in s):
        return s
    try:
        p = urlsplit(s)
        host = p.hostname
        port = p.port
    except ValueError:
        return s
    if not p.netloc or not host or any(c.isspace() for c in host):
        return s
    host = host.lower()
    while True:
        if host.startswith("www."):
            host = host[4:]
        elif host.startswith("m."):
            host = host[2:]
        else:
            break
    if not host:
        return s

    segs = [seg for seg in p.path.split("/") if seg]
    if host == "youtu.be" and segs:
        return f"https://youtube.com/shorts/{segs[0]}"
    if host == "youtube.com":
        if len(segs) == 1 and segs[0].lower() == "watch":
            vals = parse_qs(p.query).get("v")
            if vals:
                vid = vals[0].strip()
                if vid and not any(c in vid for c in "/?#") and not any(c.isspace() for c in vid):
                    return f"https://youtube.com/shorts/{vid}"
        elif len(segs) >= 2 and segs[0].lower() == "shorts":
            return f"https://youtube.com/shorts/{segs[1]}"
    if host == "instagram.com":
        if len(segs) >= 2 and segs[0].lower() in ("reel", "reels", "p"):
            return f"https://instagram.com/reel/{segs[1]}"
        if len(segs) >= 3 and segs[1].lower() in ("reel", "reels", "p"):
            return f"https://instagram.com/reel/{segs[2]}"

    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port not in (80, 443):
        netloc = f"{netloc}:{port}"
    path = p.path.rstrip("/")
    return f"https://{netloc}{path}"


def dedupe(videos) -> list:
    n = len(videos)
    if n <= 1:
        return list(videos)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_url = {}
    by_cap = {}
    for i, v in enumerate(videos):
        u = canonical_url(v.get("url") if isinstance(v, dict) else "")
        if u in by_url:
            union(i, by_url[u])
        else:
            by_url[u] = i
        if isinstance(v, dict):
            cap = _norm(v.get("text")) or _norm(v.get("title"))
            if len(cap) >= 20:
                plat = v.get("platform")
                plat = plat.strip().lower() if isinstance(plat, str) else ""
                ckey = (plat, _author(v), cap)
                if ckey in by_cap:
                    union(i, by_cap[ckey])
                else:
                    by_cap[ckey] = i

    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)

    def rank_key(i):
        v = videos[i]
        views = v.get("views") if isinstance(v, dict) else None
        vv = views if _is_num(views) else -1
        vid = v.get("id") if isinstance(v, dict) else None
        return (-vv, _id_key(vid))

    kept = {min(idxs, key=rank_key) for idxs in groups.values()}
    return [v for i, v in enumerate(videos) if i in kept]


def lift(video) -> float:
    if not isinstance(video, dict):
        return 0.0
    o = video.get("outlier")
    n = video.get("baseline_n")
    if not _is_num(o) or not _is_num(n) or o <= 1 or n < 3:
        return 0.0
    return math.log2(o) * (n / (n + 4))


def gate(video) -> tuple[bool, str]:
    if not isinstance(video, dict):
        return False, "invalid video"
    views = video.get("views")
    if not _is_num(views):
        return False, "missing views"
    if video.get("published_at") is None or video.get("published_at") == "":
        return False, "missing published_at"
    if video.get("fetched_at") is None or video.get("fetched_at") == "":
        return False, "missing fetched_at"
    url = video.get("url")
    if not isinstance(url, str) or not url.strip():
        return False, "missing url"
    age = video.get("age_days")
    if not _is_num(age):
        return False, "missing age_days"
    if age > HARD_MAX_AGE_DAYS:
        return False, f"age_days > {HARD_MAX_AGE_DAYS}"
    if views < 1000:
        return False, "views < 1000"
    o = video.get("outlier")
    if o is None:
        if views >= 100_000:
            return True, "views only"
        return False, "no outlier and views < 100000"
    n = video.get("baseline_n")
    if not _is_num(o) or o < 2:
        return False, "outlier < 2"
    if not _is_num(n) or n < 5:
        return False, "baseline_n < 5"
    return True, "ok"


def foreign_mark(video) -> str | None:
    if not isinstance(video, dict):
        return None
    m = video.get("platform_language")
    if not isinstance(m, str):
        return None
    s = m.strip()
    if not s:
        return None
    main = re.split(r"[-_]", s.lower(), maxsplit=1)[0]
    if main == "en":
        return None
    return m


def _effective_rel(video, judgement):
    if not isinstance(judgement, dict):
        return None
    rel = judgement.get("relevance")
    if not _is_num(rel):
        return None
    if foreign_mark(video) is not None and rel > 3:
        return 3
    return rel


def confidence_limits(video, judgement) -> list:
    out = []
    mark = foreign_mark(video)
    rel = _effective_rel(video, judgement)
    if rel is None:
        out.append("no judgement")
    elif rel < STRONG_RELEVANCE:
        out.append(f"relevance {rel:g} is only loosely related")
    if mark is not None:
        out.append(f"the platform marks the language as {mark}")
    if isinstance(video, dict) and video.get("outlier") is not None:
        bm = video.get("baseline_median")
        if not _is_num(bm):
            out.append("channel median unknown")
        elif bm < MIN_HIGH_MEDIAN:
            out.append(f"channel median {bm:g} is below {MIN_HIGH_MEDIAN} views")
    return out


def confidence(video, judgement) -> float:
    if not isinstance(video, dict):
        return 0.0
    o = video.get("outlier")
    n = video.get("baseline_n")
    base = (n / (n + 4)) if (_is_num(o) and _is_num(n) and n > 0) else 0.0
    views = video.get("views")
    reach = min(1.0, math.log10(1 + views) / 6.0) if (_is_num(views) and views > 0) else 0.0
    if isinstance(judgement, dict):
        sure = _clamp(judgement.get("sure"), 0.0, 1.0)
        rel = _clamp(_effective_rel(video, judgement), 0.0, 5.0)
        fit = sure * (rel / 5.0)
    else:
        fit = 0.0
    val = 0.5 * base + 0.2 * reach + 0.3 * fit
    if confidence_limits(video, judgement):
        val = min(val, CONFIDENCE_CAP)
    return round(max(0.0, min(1.0, val)), 3)


def level(c) -> str:
    if not _is_num(c):
        return "low"
    if c >= 0.75:
        return "high"
    if c >= 0.5:
        return "medium"
    return "low"


def score(video, judgement) -> float:
    if not isinstance(video, dict) or not isinstance(judgement, dict):
        return 0.0
    rel = _clamp(_effective_rel(video, judgement), 0.0, 5.0)
    if rel <= 0:
        return 0.0
    if video.get("outlier") is None:
        views = video.get("views")
        strength = 0.5 if (_is_num(views) and views >= 100_000) else 0.0
    else:
        strength = 0.5 + 0.5 * min(1.0, lift(video) / 5.0)
    age = video.get("age_days")
    if not _is_num(age) or age <= 0:
        decay = 1.0
    elif age >= 7000:
        decay = 0.0
    else:
        decay = 0.5 ** (age / RECENCY_HALF_LIFE_DAYS)
    recency = 0.5 + 0.5 * decay
    return max(0.0, min(1.0, ((rel / 5.0) ** 2) * strength * recency))


def uncertain(judgement) -> bool:
    if not isinstance(judgement, dict):
        return True
    sure = judgement.get("sure")
    if not _is_num(sure) or sure < 0.6:
        return True
    rel = judgement.get("relevance")
    if not _is_num(rel) or rel >= 3:
        return True
    return False


def to_analyse(videos, judgements, k) -> list:
    if not _is_num(k) or k <= 0:
        return []
    cap = int(2 * k) if k < 10**9 else len(videos)
    ranked = []
    for v in videos:
        ok, _ = gate(v)
        if not ok:
            continue
        vid = v.get("id")
        j = _safe_get(judgements, vid)
        if isinstance(j, dict):
            rel = j.get("relevance")
            if not _is_num(rel) or rel < 2:
                continue
            eff = max(rel, 3)
        else:
            eff = 3
        ranked.append((-score(v, {"relevance": eff}), _id_key(vid), vid))
    ranked.sort(key=lambda x: (x[0], x[1]))
    return [vid for _, _, vid in ranked[:cap]]


def to_escalate(ids, judgements, cap=10) -> list:
    if not _is_num(cap) or cap <= 0:
        return []
    out = []
    for vid in ids:
        if len(out) >= cap:
            break
        if uncertain(_safe_get(judgements, vid)):
            out.append(vid)
    return out


def recommend(videos, judgements, links_ok, k=10, max_per_author=2, max_per_format=4,
              formats=None, min_refs=3, min_authors=2) -> dict:
    ordered = sorted(videos, key=lambda v: _id_key(v.get("id") if isinstance(v, dict) else None))
    rejected = {}
    eligible = []

    for v in ordered:
        vid = v.get("id")
        ok, greason = gate(v)
        if not ok:
            rejected[vid] = greason
            continue
        j = _safe_get(judgements, vid)
        if not isinstance(j, dict):
            rejected[vid] = "no judgement"
            continue
        rel = _effective_rel(v, j)
        if not _is_num(rel) or rel < 3:
            rejected[vid] = "relevance < 3"
            continue
        c = confidence(v, j)
        min_c = 0.3 if v.get("outlier") is None else 0.5
        if c < min_c:
            rejected[vid] = f"confidence {c} < {min_c}"
            continue
        in_links = False
        if isinstance(links_ok, dict):
            try:
                in_links = vid in links_ok
            except TypeError:
                in_links = False
        if not in_links:
            rejected[vid] = "link not checked"
            continue
        if links_ok.get(vid) is not True:
            rejected[vid] = "link check failed"
            continue
        eligible.append((score(v, j), vid, v, c, level(c), rel >= STRONG_RELEVANCE))

    eligible.sort(key=lambda x: (-x[0], _id_key(x[1])))

    def take(state, s, vid, v, c, lv, cap_n):
        auth = _author(v)
        if state["authors"].get(auth, 0) >= max_per_author:
            rejected[vid] = "author cap"
            return
        fmt = _safe_get(formats, vid)
        if fmt not in (None, ""):
            try:
                fcount = state["formats"].get(fmt, 0)
            except TypeError:
                fmt = None
                fcount = 0
            if fmt is not None and fcount >= max_per_format:
                rejected[vid] = "format cap"
                return
        if len(state["chosen"]) >= cap_n:
            rejected[vid] = "outside top k"
            return
        state["chosen"].append({"id": vid, "score": s, "confidence": c, "level": lv})
        state["authors"][auth] = state["authors"].get(auth, 0) + 1
        if fmt not in (None, ""):
            state["formats"][fmt] = state["formats"].get(fmt, 0) + 1

    strong = {"chosen": [], "authors": {}, "formats": {}}
    loose = {"chosen": [], "authors": {}, "formats": {}}
    for s, vid, v, c, lv, is_strong in eligible:
        take(strong if is_strong else loose, s, vid, v, c, lv, k)

    chosen = strong["chosen"]
    loose_list = loose["chosen"]
    n = len(chosen)
    m = len(strong["authors"])
    tail = f"; {len(loose_list)} loosely related listed apart" if loose_list else ""
    if n == 0 or n < min_refs or m < min_authors:
        base = f"only {n} strong references, {m} accounts: not enough evidence"
        for r in chosen:
            rejected[r["id"]] = base
        return {"status": "not_enough_evidence", "why": base + tail, "references": [],
                "loosely_related": loose_list, "rejected": rejected}
    if n == k:
        return {"status": "ok", "why": f"{n} strong references from {m} accounts" + tail,
                "references": chosen, "loosely_related": loose_list, "rejected": rejected}
    return {"status": "partial", "why": f"{n} of {k} strong references from {m} accounts" + tail,
            "references": chosen, "loosely_related": loose_list, "rejected": rejected}


def next_search(state) -> dict:
    k = state.get("k", 0)
    pool = state.get("pool", 0)
    if pool >= 3 * k:
        return {"action": "stop", "why": f"pool full ({pool} >= {3 * k})"}

    done = state.get("done") or []
    done_pairs = {(d.get("platform"), d.get("tag")) for d in done if isinstance(d, dict)}
    remaining = state.get("remaining_micros", 0)
    queries = state.get("queries") or []
    affordable = [
        q for q in queries
        if isinstance(q, dict)
        and (q.get("platform"), q.get("tag")) not in done_pairs
        and _is_num(q.get("max_micros"))
        and q["max_micros"] <= remaining
    ]
    if not affordable:
        return {"action": "stop", "why": "no affordable undone queries"}

    by_platform = {}
    passed_by_p = {}
    found_by_p = {}
    for d in done:
        if isinstance(d, dict):
            p = d.get("platform")
            by_platform.setdefault(p, []).append(d)
            passed_by_p[p] = passed_by_p.get(p, 0) + (d.get("passed") or 0)
            found_by_p[p] = found_by_p.get(p, 0) + (d.get("found") or 0)

    stalled_platforms = {
        p for p, ds in by_platform.items()
        if len(ds) >= 2 and (ds[-1].get("changed") or 0) == 0 and (ds[-2].get("changed") or 0) == 0
    }
    active = [q for q in affordable if q.get("platform") not in stalled_platforms]
    if not active:
        return {"action": "stop", "why": "last two searches changed nothing"}

    limit = state.get("limit", 0)
    best = None
    best_val = -1.0
    best_exp = 0.0
    for q in active:
        p = q.get("platform")
        exp = limit * (passed_by_p.get(p, 0) + 1) / (found_by_p.get(p, 0) + 10)
        if exp < 0.5:
            continue
        val = exp / max(1, q["max_micros"])
        if best is None or val > best_val:
            best = q
            best_val = val
            best_exp = exp

    if best is None:
        return {"action": "stop", "why": "expected yield below 0.5"}
    return {
        "action": "search",
        "platform": best["platform"],
        "tag": best["tag"],
        "why": f"expected {best_exp:.2f} passed for {best['max_micros']} micros",
    }


def _token_value(raw_str, suf):
    raw = raw_str.replace(",", "")
    s = (suf or "").lower()
    try:
        val = Fraction(raw)
        if s == "k":
            val *= 1000
        elif s == "m":
            val *= 1_000_000
        return (s, val) if s in ("%", "x") else val
    except ValueError:
        return ("raw", raw.lstrip("0") or "0", s)


def _extract_numbers(text, skip_small=False) -> set:
    if not isinstance(text, str) or not text:
        return set()
    nums = set()
    for m in _NUM_RE.finditer(text):
        raw_str = m.group("num")
        suf = m.group("suf") or ""
        if skip_small and not suf and raw_str.isascii() and raw_str.isdigit() and 0 <= int(raw_str) <= 20:
            continue
        nums.add(_token_value(raw_str, suf))
    return nums


def _strict_grounded_numbers(text, source_text) -> bool:
    nums = _extract_numbers(text, skip_small=False)
    if not nums:
        return True
    return nums <= _extract_numbers(source_text, skip_small=False)


def grounded_numbers(text, source_text) -> bool:
    nums = _extract_numbers(text, skip_small=True)
    if not nums:
        return True
    return nums <= _extract_numbers(source_text, skip_small=False)


def grounded_reason(reason, source_text) -> str:
    if not isinstance(reason, str):
        return ""
    r = reason.strip()
    if not r:
        return ""
    if not _strict_grounded_numbers(r, source_text):
        return ""
    out = r[:300].strip()
    if len(r) > 300 and not _strict_grounded_numbers(out, source_text):
        return ""
    return out


def apply_judgements(reply, asked_ids, sources, source) -> tuple[dict, list[str]]:
    problems = []
    if not isinstance(reply, list):
        return {}, ["reply is not a list"]

    asked = set()
    if asked_ids is not None:
        for x in asked_ids:
            try:
                asked.add(x)
            except TypeError:
                pass

    out = {}
    for entry in reply:
        if not isinstance(entry, dict):
            problems.append("entry is not a dict")
            continue
        vid = entry.get("id")
        try:
            in_asked = vid in asked
        except TypeError:
            problems.append("unhashable id")
            continue
        if not in_asked:
            problems.append(f"unknown id: {_safe_str(vid)}")
            continue
        if vid in out:
            problems.append(f"duplicate id: {_safe_str(vid)}")
            continue

        rel = entry.get("relevance")
        if isinstance(rel, bool):
            problems.append(f"bad relevance for {_safe_str(vid)}: bool")
            continue
        if isinstance(rel, int):
            rel_int = 0 if rel <= 0 else (5 if rel >= 5 else rel)
        elif isinstance(rel, float) and math.isfinite(rel) and rel.is_integer():
            rel_int = 0 if rel <= 0 else (5 if rel >= 5 else int(rel))
        else:
            problems.append(f"bad relevance for {_safe_str(vid)}")
            continue

        sure = _clamp(entry.get("sure"), 0.0, 1.0)
        src_text = _safe_get(sources, vid, "")
        reason = grounded_reason(entry.get("reason"), src_text)
        out[vid] = {"relevance": rel_int, "sure": sure, "reason": reason, "source": source}

    return out, problems


_ARCHETYPE_EDITOR_WEIGHTS = {
    "ugc": 1.0,
    "talking_head": 1.0,
    "product_demo": 0.95,
    "viral_clip": 0.80,
}


def _first_num(*candidates):
    for val in candidates:
        if _is_num(val):
            return float(val)
    return None


def _first_bool(*candidates):
    for val in candidates:
        if isinstance(val, bool):
            return val
    return None


def _first_nonempty_str(*candidates):
    for val in candidates:
        if isinstance(val, str):
            s = val.strip()
            if s:
                return s
    return ""


def _clean_author_handle(author) -> tuple[str, str]:
    """Return (raw_handle_without_at, normalized_lowercase_handle)."""
    if not isinstance(author, str):
        return "", ""
    raw = author.strip().lstrip("@").strip()
    return raw, raw.lower()


def _infer_creator_tier(followers) -> str:
    if not _is_num(followers) or followers <= 0:
        return "unknown"
    if followers < 10_000:
        return "nano"
    if followers < 100_000:
        return "micro"
    if followers < 500_000:
        return "mid"
    return "macro"


def _extract_video_views(video) -> float | None:
    metrics = video.get("metrics") if isinstance(video.get("metrics"), dict) else {}
    numbers = video.get("numbers") if isinstance(video.get("numbers"), dict) else {}
    return _first_num(video.get("views"), metrics.get("views"), numbers.get("views"))


def _extract_video_followers(video) -> float | None:
    metrics = video.get("metrics") if isinstance(video.get("metrics"), dict) else {}
    numbers = video.get("numbers") if isinstance(video.get("numbers"), dict) else {}
    extra = video.get("extra") if isinstance(video.get("extra"), dict) else {}
    return _first_num(
        video.get("author_followers"),
        video.get("followers"),
        numbers.get("author_followers"),
        numbers.get("followers"),
        metrics.get("author_followers"),
        extra.get("author_followers"),
    )


def creator_baseline_priority(video, judgement=None) -> float:
    """Score how valuable it is to spend a creator-baseline fetch on this video's author.

    Returns <= 0.0 for ineligible videos (non-video kind, views < 1000, older than HARD_MAX_AGE_DAYS,
    already has baseline_n >= 5, or judged off-niche with relevance <= 1).
    Strongly rewards small creators (nano/micro) outperforming their follower count,
    penalizes macro celebrities coasting below 0.5x followers, and degrades gracefully
    when author_followers is unknown.
    """
    if not isinstance(video, dict):
        return 0.0

    kind = video.get("kind")
    if kind is not None and kind != "video":
        return 0.0

    views = _extract_video_views(video)
    if views is None or views < 1000:
        return 0.0

    age = video.get("age_days")
    if _is_num(age) and age > HARD_MAX_AGE_DAYS:
        return 0.0

    bn = video.get("baseline_n")
    if _is_num(bn) and bn >= 5:
        return 0.0

    rel = _effective_rel(video, judgement)
    if rel is not None:
        if rel <= 1:
            return 0.0
        if rel >= STRONG_RELEVANCE:
            rel_mult = 2.0
        elif rel >= 3:
            rel_mult = 1.2
        else:
            rel_mult = 0.5
    else:
        rel_mult = 1.0

    if _is_num(age):
        eff_age = max(0.0, float(age))
        decay = 0.5 ** (eff_age / RECENCY_HALF_LIFE_DAYS)
        recency = 0.5 + 0.5 * decay
    else:
        recency = 0.85

    reach = min(1.0, math.log10(views) / 6.0)
    followers = _extract_video_followers(video)

    if followers is not None and followers >= 100:
        vtf = views / followers
        capped_vtf = min(vtf, 25.0)
        if vtf >= 1.0:
            vtf_term = 1.0 + 1.4 * math.log2(capped_vtf)
        else:
            vtf_term = max(0.05, vtf)

        tier = _infer_creator_tier(followers)
        if tier == "nano":
            tier_mult = 1.4
        elif tier == "micro":
            tier_mult = 1.25
        elif tier == "mid":
            tier_mult = 0.9
        else:
            tier_mult = 0.65 * (0.25 if vtf < 0.5 else 1.0)

        base = vtf_term * tier_mult * (0.4 + 0.6 * reach)
    else:
        base = 1.2 * reach

    return round(max(0.0, base * recency * rel_mult), 6)


def select_creators_for_baseline(
    videos,
    judgements=None,
    already_baselined=None,
    max_creators=3,
) -> list[str]:
    """Select up to max_creators author handles worth spending baseline calls on.

    Groups candidate videos by normalized author (stripped of '@', non-empty), picks
    each author's highest creator_baseline_priority(v, j), excludes already_baselined
    (case-insensitive) and authors with baseline_n >= 5 on any video, and returns
    raw author handles ordered by (-priority, norm_author).
    """
    if not _is_num(max_creators) or max_creators <= 0 or not videos:
        return []
    cap = int(max_creators)

    excluded = set()
    if already_baselined is not None:
        for handle in already_baselined:
            _, norm = _clean_author_handle(handle)
            if norm:
                excluded.add(norm)

    for v in videos:
        if not isinstance(v, dict):
            continue
        bn = v.get("baseline_n")
        if _is_num(bn) and bn >= 5:
            _, norm = _clean_author_handle(v.get("author"))
            if norm:
                excluded.add(norm)

    best_by_author = {}
    for v in videos:
        if not isinstance(v, dict):
            continue
        raw_author, norm_author = _clean_author_handle(v.get("author"))
        if not norm_author or norm_author in excluded:
            continue
        vid = v.get("id")
        j = _safe_get(judgements, vid) if isinstance(judgements, dict) else None
        prio = creator_baseline_priority(v, j)
        if prio <= 0.0:
            continue
        prev = best_by_author.get(norm_author)
        if prev is None or prio > prev[0] or (prio == prev[0] and raw_author < prev[1]):
            best_by_author[norm_author] = (prio, raw_author)

    ranked = sorted(
        ((prio, norm_author, raw_author) for norm_author, (prio, raw_author) in best_by_author.items()),
        key=lambda item: (-item[0], item[1]),
    )
    return [raw_author for _, _, raw_author in ranked[:cap]]


def reference_editor_priority(ref_dict) -> float:
    """Score a verified reference (from references/1 or videos) as a primary content reference anchor.

    Prioritizes small-creator format breakouts (small_creator_breakout == True, high
    archetype_outlier or outlier, high views_to_followers on nano/micro creators) over
    macro-celebrity posts, multiplied by relevance and replicable archetype weight.
    """
    if not isinstance(ref_dict, dict):
        return 0.0

    nums = ref_dict.get("numbers") if isinstance(ref_dict.get("numbers"), dict) else {}
    reason = ref_dict.get("reason") if isinstance(ref_dict.get("reason"), dict) else {}
    why_viral = ref_dict.get("why_viral") if isinstance(ref_dict.get("why_viral"), dict) else {}
    aa = why_viral.get("archetype_analysis") if isinstance(why_viral.get("archetype_analysis"), dict) else {}
    sce = ref_dict.get("small_creator_evidence") if isinstance(ref_dict.get("small_creator_evidence"), dict) else {}
    fmt = ref_dict.get("format") if isinstance(ref_dict.get("format"), dict) else {}

    rel = _first_num(ref_dict.get("relevance"), reason.get("relevance"))
    if rel is not None:
        if foreign_mark(ref_dict) is not None and rel > 3:
            rel = 3.0
        rel_clamped = _clamp(rel, 0.0, 5.0)
        if rel_clamped <= 0.0:
            return 0.0
        rel_factor = rel_clamped / 5.0
    else:
        rel_factor = 0.7

    views = _first_num(ref_dict.get("views"), nums.get("views"))
    followers = _first_num(
        ref_dict.get("author_followers"),
        ref_dict.get("followers"),
        nums.get("author_followers"),
        nums.get("followers"),
        aa.get("author_followers"),
    )
    vtf = _first_num(
        ref_dict.get("views_to_followers"),
        nums.get("views_to_followers"),
        sce.get("views_to_followers"),
        aa.get("views_to_followers"),
    )
    if vtf is None and views is not None and views >= 0 and followers is not None and followers >= 100:
        vtf = views / followers

    outlier = _first_num(ref_dict.get("outlier"), nums.get("outlier"), sce.get("outlier_multiple"))
    arch_outlier = _first_num(
        ref_dict.get("archetype_outlier"),
        nums.get("archetype_outlier"),
        aa.get("archetype_outlier"),
    )

    explicit_tier = _first_nonempty_str(
        ref_dict.get("creator_size_tier"),
        nums.get("creator_size_tier"),
        sce.get("creator_size_tier"),
    ).lower()
    tier = explicit_tier if explicit_tier else _infer_creator_tier(followers)

    best_out = 1.0
    for cand in (outlier, arch_outlier):
        if cand is not None and cand > best_out:
            best_out = cand

    explicit_breakout = _first_bool(
        ref_dict.get("small_creator_breakout"),
        nums.get("small_creator_breakout"),
        sce.get("is_small_creator_breakout"),
        aa.get("small_creator_breakout"),
    )
    has_view_floor = views is not None and views >= 50_000
    if explicit_breakout is not None:
        is_small_breakout = bool(explicit_breakout and (views is None or views >= 50_000))
    elif has_view_floor and tier in ("nano", "micro", "emerging", "small_creator"):
        is_small_breakout = bool(vtf is not None and vtf >= 2.0)
    else:
        is_small_breakout = False

    if views is not None and views > 0:
        if views >= 50_000:
            reach_base = 0.75 + 0.35 * min(1.0, math.log10(max(1.0, views / 10_000.0)) / 3.0)
        else:
            reach_base = 0.15 + 0.35 * (views / 50_000.0)
    else:
        reach_base = 0.5
    outlier_term = math.log2(min(best_out, 64.0))
    arch_out_bonus = (
        0.15 * math.log2(min(arch_outlier, 32.0))
        if (arch_outlier is not None and arch_outlier > 1.0)
        else 0.0
    )

    if vtf is not None and vtf > 1.0:
        vtf_log = math.log2(min(vtf, 32.0))
        if tier == "nano":
            vtf_weight = 1.4
        elif tier in ("micro", "emerging", "small_creator"):
            vtf_weight = 1.2
        elif tier == "mid":
            vtf_weight = 0.7
        elif tier == "macro":
            vtf_weight = 0.35
        else:
            vtf_weight = 0.8
        vtf_term = vtf_weight * vtf_log
    else:
        vtf_term = 0.0

    breakout_bonus = 2.5 if is_small_breakout else 0.0

    if tier == "nano":
        tier_mult = 1.25
    elif tier in ("micro", "emerging", "small_creator"):
        tier_mult = 1.15
    elif tier == "mid":
        tier_mult = 0.90
    elif tier == "macro":
        tier_mult = 0.35 if (vtf is not None and vtf < 0.5) else 0.55
    else:
        tier_mult = 1.0

    arch_raw = _first_nonempty_str(
        ref_dict.get("content_type"),
        ref_dict.get("archetype"),
        nums.get("archetype"),
        aa.get("archetype"),
        fmt.get("archetype"),
    ).lower()
    if arch_raw not in _ARCHETYPE_EDITOR_WEIGHTS:
        fmt_label = _first_nonempty_str(fmt.get("label")).lower().replace(" ", "_")
        if fmt_label in _ARCHETYPE_EDITOR_WEIGHTS:
            arch_raw = fmt_label
    arch_weight = _ARCHETYPE_EDITOR_WEIGHTS.get(arch_raw, 0.90)

    view_floor_mult = (
        1.0
        if (views is None or views >= 50_000)
        else max(0.08, (max(0.0, views) / 50_000.0) ** 0.75)
    )
    core = (reach_base + outlier_term + arch_out_bonus + vtf_term + breakout_bonus) * tier_mult * view_floor_mult
    return round(max(0.0, core * rel_factor * arch_weight), 6)

