"""Stage 2, short-form video. YouTube Shorts, TikTok accounts, Instagram seed reels. No LLM.

All numbers come from the platform page through yt-dlp. Nothing is written to disk.
"""
import json, os, re, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from .. import recency
from ..util import ROOT, load_json, log, now, ytdlp_json, http, active_config

MAX_SHORT = 185  # seconds
DEFAULT_MAX_AGE_DAYS = recency.DEFAULT_MAX_AGE_DAYS
LAST_READS = {}  # collector name -> (attempted, failed) from the last call
LAST_CHANNELS = {}  # (db_id, run_id) -> set of normalized channel URLs tried in this run
WIDE_PER_LIST = 60
WIDE_CHANNELS_PER_NICHE = 24
WIDE_PER_QUERY = 20
WIDE_MAX_CHANNELS = 60
WIDE_WORKERS = 6
SHORTS_ONLY = "EgIQCQ%3D%3D"  # the search page filter "type: Shorts"

_REPOST_NOISE_RE = re.compile(
    r"(?:"
    r"\b(?:podcast|stream|viral|tiktok|reels?|shorts?|daily|best|top|ultimate|motivation|sigma|alpha|hustle|grindset)"
    r"[\s_\-]*(?:clips?|highlights?|reposts?|compilations?|vault|edits?|central|hub|moments?)\b"
    r"|\bclips?[\s_\-]*(?:central|daily|hub|vault|archive|network|hq|world|tv|zone|factory|empire|nation|plug|repost)\b"
    r"|\b(?:repost(?:s|ed|ing)?|clipper|clipping[\s_\-]+agency|best[\s_\-]+of[\s_\-]+tiktok|tiktok[\s_\-]+compilations?)\b"
    r")",
    re.IGNORECASE,
)


def is_repost_noise_channel(channel_name: str | None) -> bool:
    """Return True if a YouTube channel name matches unambiguous clipping/repost-farm noise."""
    if not isinstance(channel_name, str):
        return False
    cleaned = channel_name.strip()
    if not cleaned:
        return False
    return bool(_REPOST_NOISE_RE.search(cleaned))

_LOCKUP_RE = re.compile(r'"shortsLockupViewModel"\s*:\s*\{')
_EID_STR_RE = re.compile(r'"entityId"\s*:\s*("(?:\\.|[^"\\])*")')
_ACC_STR_RE = re.compile(r'"accessibilityText"\s*:\s*("(?:\\.|[^"\\])*")')
_SHORT_VIEWS_RE = re.compile(
    r"(?:^|(?<!\d),\s*|,\s+)"
    r"(?:"
    r"(?P<none>no)\s+views"
    r"|(?P<int>\d{1,3}(?:,\d{3})+|\d+)\s+views?"
    r"|(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?P<frac>\.\d+)?(?:\s*(?P<short>[kmb])|\s+(?P<word>thousand|million|billion))\s+views?"
    r")"
    r"(?:,\s*(?:streamed\s+)?(?P<ago>\d+)\s+(?P<ago_unit>second|minute|hour|day|week|month|year)s?\s+ago)?"
    r"\s*-\s*play\s+short\s*$",
    re.IGNORECASE,
)
_VIEW_MULT = {"k": 1_000, "thousand": 1_000, "m": 1_000_000, "million": 1_000_000, "b": 1_000_000_000, "billion": 1_000_000_000}


_UNIT_DAYS = {"second": 1 / 86400, "minute": 1 / 1440, "hour": 1 / 24, "day": 1.0, "week": 7.0, "month": 30.0, "year": 365.0}


def _parse_short_age(text):
    """The youngest age in days that a Shorts label allows ("2 weeks ago" is 14 or more), or None when it names none."""
    m = _SHORT_VIEWS_RE.search(text) if isinstance(text, str) else None
    return int(m.group("ago")) * _UNIT_DAYS[m.group("ago_unit").lower()] if m and m.group("ago") else None


def _parse_short_views(text):
    if not isinstance(text, str) or not text:
        return None
    m = _SHORT_VIEWS_RE.search(text)
    if not m:
        return None
    if m.group("none"):
        return 0
    if m.group("int"):
        return int(m.group("int").replace(",", ""))
    unit = (m.group("short") or m.group("word") or "").lower()
    num = m.group("num").replace(",", "") + (m.group("frac") or "")
    return int(round(Decimal(num) * _VIEW_MULT[unit]))


def shorts_page_views(html):
    """Read rounded Short view counts from a YouTube /shorts, hashtag or search HTML page. Returns {video_id: int}."""
    return {vid: s["views"] for vid, s in shorts_page_items(html).items()}


def shorts_page_items(html):
    """Every Short on a YouTube list page: {video_id: {"views": rounded int, "age_days": youngest possible age or None}}."""
    if isinstance(html, (bytes, bytearray)):
        text = html.decode("utf8", "replace")
    elif isinstance(html, str):
        text = html
    else:
        return {}
    out = {}
    dec = json.JSONDecoder()
    matches = list(_LOCKUP_RE.finditer(text))
    for i, m in enumerate(matches):
        brace = m.end() - 1
        vid = acc = None
        try:
            obj, _ = dec.raw_decode(text, brace)
            if isinstance(obj, dict):
                eid = obj.get("entityId")
                if isinstance(eid, str) and eid.startswith("shorts-shelf-item-"):
                    vid = eid[18:]
                if not vid:
                    ot = obj.get("onTap")
                    cmd = ot.get("innertubeCommand") if isinstance(ot, dict) else None
                    rw = cmd.get("reelWatchEndpoint") if isinstance(cmd, dict) else None
                    if isinstance(rw, dict) and isinstance(rw.get("videoId"), str):
                        vid = rw["videoId"]
                acc = obj.get("accessibilityText")
        except Exception:
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            chunk = text[brace:min(end, brace + 8192)]
            em = _EID_STR_RE.search(chunk)
            am = _ACC_STR_RE.search(chunk)
            if em and am:
                try:
                    eid = json.loads(em.group(1))
                    if isinstance(eid, str) and eid.startswith("shorts-shelf-item-"):
                        vid = eid[18:]
                    acc = json.loads(am.group(1))
                except Exception:
                    continue
        if not isinstance(vid, str) or not vid or any(c.isspace() for c in vid):
            continue
        views = _parse_short_views(acc)
        if views is not None:
            out.setdefault(vid, {"views": views, "age_days": _parse_short_age(acc)})
    return out


def _cfg():
    return active_config()


def _hashtag_lists(per_list=30):
    """Hashtag Shorts pages for each app profile. They give video ids and rounded views."""
    jobs = [(slug, tag) for slug, p in _cfg()["apps"].items() for tag in p.get("youtube_hashtags", [])]

    def one(job):
        slug, tag = job
        url = f"https://www.youtube.com/hashtag/{urllib.parse.quote(tag)}/shorts"
        try:
            d = ytdlp_json(["--flat-playlist", "--playlist-end", str(per_list), url], timeout=90)
            entries = [e for e in d.get("entries") or [] if e.get("id")]
            pv = {}
            if entries and all(e.get("view_count") is None for e in entries):
                st, body = http(url, retries=1, timeout=20)
                if st == 200:
                    pv = shorts_page_views(body)
            vids = [(e["id"], e["view_count"] if e.get("view_count") is not None else pv.get(e["id"], 0))
                    for e in entries]
            return slug, tag, vids, None
        except Exception as ex:
            return slug, tag, [], str(ex)

    found, fails = {}, []
    with ThreadPoolExecutor(5) as ex:
        for slug, tag, vids, err in ex.map(one, jobs):
            if err or not vids:
                fails.append(f"#{tag}: {err or 'no videos'}")
            for vid, views in vids:
                f = found.setdefault(vid, {"views": views, "niches": set(), "tags": set()})
                if views > f["views"]:
                    f["views"] = views
                f["niches"].add(slug)
                f["tags"].add("#" + tag)
    return found, fails


def _norm_channel_url(url):
    u = str(url or "").strip().rstrip("/")
    if not u:
        return ""
    p = urllib.parse.urlsplit(u)
    host = p.netloc.lower()
    if host.startswith("m."):
        host = "www." + host[2:]
    elif host == "youtube.com":
        host = "www.youtube.com"
    path = p.path.rstrip("/")
    if path.startswith("/@"):
        path = path.lower()
    return f"https://{host}{path}" if host else u


def _db_run_key(db):
    db_id = id(db)
    try:
        row = db.execute("PRAGMA database_list").fetchone()
        if row and row["file"]:
            db_id = os.path.abspath(row["file"])
    except Exception:
        pass
    cur_run = None
    has_runs = False
    try:
        r = db.execute("SELECT id FROM runs WHERE status='running' ORDER BY id DESC LIMIT 1").fetchone()
        if r:
            cur_run = r["id"]
            has_runs = True
        else:
            has_runs = db.execute("SELECT 1 FROM runs LIMIT 1").fetchone() is not None
    except Exception:
        pass
    return (db_id, cur_run), cur_run, has_runs


def _already_read_channels(db):
    key, cur_run, has_runs = _db_run_key(db)
    seen = set(LAST_CHANNELS.get(key, ()))
    try:
        if cur_run is not None:
            rows = db.execute(
                """SELECT extra FROM items
                   WHERE platform='youtube'
                     AND (last_run=? OR id IN (SELECT item_id FROM snapshots WHERE run_id=?))""",
                (cur_run, cur_run),
            ).fetchall()
        elif not has_runs:
            rows = db.execute("SELECT extra FROM items WHERE platform='youtube'").fetchall()
        else:
            rows = []
        for r in rows:
            ex = json.loads(r["extra"] or "{}")
            u = _norm_channel_url(ex.get("channel_url"))
            if u:
                seen.add(u)
    except Exception:
        pass
    return seen


def _shorts_search(query, max_age_days=DEFAULT_MAX_AGE_DAYS, now_ts=None):
    """Shorts that YouTube search returns for a phrase, newest window only: [(video_id, rounded views)], most viewed first.

    Two pages are read: the best matches, and the best matches uploaded inside the window. The date filter of the search
    page cannot be combined with its Shorts filter, so the window is a word of the query and the age label is checked."""
    asks = [query]
    if max_age_days is not None:
        since = (now() if now_ts is None else now_ts) - float(max_age_days) * 86400.0
        asks.append(f"{query} after:{time.strftime('%Y-%m-%d', time.gmtime(max(0.0, since)))}")
    found, errors = {}, []
    for q in asks:
        st, body = http("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q) + "&sp=" + SHORTS_ONLY,
                        retries=1, timeout=25)
        if st != 200:
            errors.append(f"HTTP {st}")
            continue
        for vid, s in shorts_page_items(body).items():
            if max_age_days is None or s["age_days"] is None or s["age_days"] <= max_age_days:
                found[vid] = max(s["views"], found.get(vid, 0))
    if errors and not found:
        raise RuntimeError(errors[0])
    return sorted(found.items(), key=lambda x: (-x[1], x[0]))


def _search_channels(db, per_query=6, skip=None, existing=None, max_age_days=DEFAULT_MAX_AGE_DAYS, now_ts=None):
    """Channels of recent Shorts for each niche query. Search finds on-niche creators."""
    jobs = [(slug, q) for slug, p in _cfg()["apps"].items() for q in p.get("youtube_queries", [])]
    skip_norm = set(skip or ())
    existing_norm = set(existing or ())

    def one(job):
        slug, q = job
        try:
            return slug, q, _shorts_search(q, max_age_days, now_ts), None
        except Exception as ex:
            return slug, q, [], str(ex)

    out, fails = {}, []
    with ThreadPoolExecutor(4) as ex:
        for slug, q, shorts, err in ex.map(one, jobs):
            if err or not shorts:
                fails.append(f"search {q}: {err or 'no recent Shorts'}")
            n = 0
            for vid, v in shorts:
                url = _channel_of(db, vid)
                nu = _norm_channel_url(url)
                if not url or nu in skip_norm:
                    continue
                c = out.setdefault(url, {"niches": set(), "tags": set(), "views": 0})
                if v > c["views"]:
                    c["views"] = v
                is_new = slug not in c["niches"] and nu not in existing_norm
                c["niches"].add(slug)
                c["tags"].add("search: " + q)
                if is_new:
                    n += 1
                    if n >= per_query:
                        break
    db.commit()
    return out, fails


def _channel_of(db, vid):
    """Channel page of a video, from the public oEmbed endpoint. Cached."""
    r = db.execute("SELECT author_url FROM yt_video_channel WHERE video_id=?", (vid,)).fetchone()
    if r:
        return r["author_url"]
    st, body = http("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(
        "https://www.youtube.com/shorts/" + vid, safe=""), retries=1, timeout=15)
    url = ""
    if st == 200:
        try:
            url = json.loads(body).get("author_url") or ""
        except Exception:
            pass
    db.execute("INSERT OR REPLACE INTO yt_video_channel VALUES(?,?,?)", (vid, url, now()))
    db.commit()  # the next lookup waits for the network, and an open write would lock the store for everybody
    return url


def _channel_videos(channel_url):
    """Latest Shorts of one channel (ids, views, followers) joined with the channel feed, or video page fallback."""
    import statistics, xml.etree.ElementTree as ET
    shorts_url = channel_url.rstrip("/") + "/shorts"
    d = ytdlp_json(["--flat-playlist", "--playlist-end", "30", shorts_url], timeout=90)
    entries = [dict(e) for e in d.get("entries") or [] if e.get("id")]
    cid = d.get("channel_id")
    if not entries or not cid:
        raise RuntimeError("no Shorts on the channel")
    top = entries[:30]
    median_rounded = False
    if all(e.get("view_count") is None for e in top):
        st, body = http(shorts_url, retries=1, timeout=20)
        if st == 200:
            pv = shorts_page_views(body)
            for e in top:
                if e["id"] in pv:
                    e["view_count"] = pv[e["id"]]
                    median_rounded = True
    views = [e["view_count"] for e in top if e.get("view_count") is not None]
    median = statistics.median(views) if views else None
    st, body = http("https://www.youtube.com/feeds/videos.xml?channel_id=" + cid, retries=2, timeout=20)
    feed = {}
    fallback = None
    if st == 200:
        try:
            ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
                  "m": "http://search.yahoo.com/mrss/"}
            for en in ET.fromstring(body).findall("a:entry", ns):
                vid = en.findtext("yt:videoId", "", ns)
                g = en.find("m:group", ns)
                stats = g.find("m:community/m:statistics", ns) if g is not None else None
                stars = g.find("m:community/m:starRating", ns) if g is not None else None
                pub = en.findtext("a:published", "", ns)
                try:
                    import datetime
                    ts = int(datetime.datetime.fromisoformat(pub).timestamp())
                except Exception:
                    ts = None
                sv = stats.get("views") if stats is not None else None
                sc = stars.get("count") if stars is not None else None
                likes = int(sc) if sc is not None else None
                feed[vid] = {"published_at": ts, "views": int(sv) if sv is not None else None,
                             "likes": likes if likes else None,
                             "text": (g.findtext("m:description", "", ns) if g is not None else "")[:1500]}
        except Exception as ex:
            feed = {}
            fallback = f"feed parse error: {ex}"
    else:
        fallback = f"feed HTTP {st}"

    if fallback is not None and median is not None:
        cands = [e for e in top if e.get("view_count") is not None
                 and e["view_count"] >= 2 * median and e["view_count"] >= 1000]
        cands.sort(key=lambda e: -(e.get("view_count") or 0))
        for e in cands[:4]:
            vid = e["id"]
            try:
                info = ytdlp_json(["--skip-download", "https://www.youtube.com/shorts/" + vid], timeout=60)
            except Exception:
                continue
            ts = info.get("timestamp")
            if ts is None:
                ts = info.get("release_timestamp")
            if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not ts:
                continue
            vc = info.get("view_count")
            if isinstance(vc, bool) or not isinstance(vc, int):
                continue
            feed[vid] = {
                "published_at": int(ts),
                "views": vc,
                "likes": info.get("like_count"),
                "comments": info.get("comment_count"),
                "duration": info.get("duration"),
                "text": (info.get("description") or "")[:1500],
            }

    return {"channel": d.get("channel") or "", "channel_id": cid, "followers": d.get("channel_follower_count"),
            "median": median, "count": len(views), "median_rounded": median_rounded,
            "entries": entries, "feed": feed, "fallback": fallback}


def youtube(db, channels_per_niche=8, wide=False, *, max_age_days=DEFAULT_MAX_AGE_DAYS, now_ts=None, filter_repost_noise=True):
    """Find active channels through hashtag Shorts pages, then read each channel's latest Shorts.

    Public list pages, oEmbed and the channel feed are used. When a channel feed fails, up to 4 high-view Shorts
    are read from their video pages without downloading. Shorts older than max_age_days (default 14) are filtered out.
    """
    if max_age_days is not None and (
        isinstance(max_age_days, bool)
        or not isinstance(max_age_days, (int, float))
        or max_age_days < 0
    ):
        raise ValueError(f"invalid max_age_days: {max_age_days!r}")
    ref_t = float(now() if now_ts is None else now_ts)
    published_after_ts = (ref_t - float(max_age_days) * 86400.0) if max_age_days is not None else None

    found, fails = _hashtag_lists(per_list=WIDE_PER_LIST if wide else 30)
    cfg = _cfg()
    already_read = _already_read_channels(db) if wide else set()
    ch_per_niche = WIDE_CHANNELS_PER_NICHE if wide else channels_per_niche
    scan_limit = 240 if wide else 40
    channels = {}  # url -> {niches, tags, views}
    explicit_channels = set()
    norm_to_url = {}

    def _get_channel(url):
        nu = _norm_channel_url(url)
        key = norm_to_url.setdefault(nu, url) if nu else url
        return channels.setdefault(key, {"niches": set(), "tags": set(), "views": 0})

    for slug, p in cfg["apps"].items():
        for hnd in p.get("youtube_channels", []):
            url = "https://www.youtube.com/@" + hnd.lstrip("@")
            nu = _norm_channel_url(url)
            if nu:
                explicit_channels.add(nu)
            if wide and nu in already_read:
                continue
            _get_channel(url)["niches"].add(slug)
        ranked = sorted(((v, f) for v, f in found.items() if slug in f["niches"]), key=lambda x: -x[1]["views"])
        n = 0
        for vid, f in ranked[:scan_limit]:
            if n >= ch_per_niche:
                break
            url = _channel_of(db, vid)
            if not url:
                continue
            if wide and _norm_channel_url(url) in already_read:
                continue
            c = _get_channel(url)
            if slug not in c["niches"]:
                n += 1
            c["niches"].add(slug)
            c["tags"] |= f["tags"]
            if (f.get("views") or 0) > c["views"]:
                c["views"] = f["views"] or 0
    db.commit()
    by_search, sfails = _search_channels(
        db,
        per_query=WIDE_PER_QUERY if wide else 6,
        skip=already_read if wide else None,
        existing=set(norm_to_url) if wide else None,
        max_age_days=max_age_days, now_ts=ref_t,
    )
    fails += sfails
    for url, meta in by_search.items():
        if wide and _norm_channel_url(url) in already_read:
            continue
        c = _get_channel(url)
        c["niches"] |= meta["niches"]
        c["tags"] |= meta["tags"]
        if (meta.get("views") or 0) > c["views"]:
            c["views"] = meta["views"] or 0

    if wide:
        to_read = sorted(channels, key=lambda u: (-channels[u]["views"], u))[:WIDE_MAX_CHANNELS]
    else:
        to_read = sorted(channels)

    db_key, _, _ = _db_run_key(db)
    tried_norm = {_norm_channel_url(u) for u in to_read if _norm_channel_url(u)}
    if wide:
        LAST_CHANNELS.setdefault(db_key, set()).update(tried_norm)
    else:
        LAST_CHANNELS[db_key] = set(tried_norm)

    def one(url):
        try:
            return url, _channel_videos(url), None
        except Exception as ex:
            return url, None, str(ex)

    out = []
    fallback_counts = {}
    stale_dropped = 0
    with ThreadPoolExecutor(WIDE_WORKERS if wide else 4) as ex:
        for url, ch, err in ex.map(one, to_read):
            if err:
                fails.append(f"{url.rsplit('/', 1)[-1]}: {err}")
                continue
            if ch.get("channel_id"):
                cid_url = _norm_channel_url("https://www.youtube.com/channel/" + ch["channel_id"])
                if cid_url:
                    LAST_CHANNELS.setdefault(db_key, set()).add(cid_url)
            if ch.get("fallback"):
                fb = ch["fallback"]
                fallback_counts[fb] = fallback_counts.get(fb, 0) + 1
            if (
                filter_repost_noise
                and _norm_channel_url(url) not in explicit_channels
                and is_repost_noise_channel(ch.get("channel"))
            ):
                continue
            meta = channels[url]
            for e in ch["entries"]:
                f = ch["feed"].get(e["id"])
                if not f or not f["published_at"] or f.get("views") is None:
                    continue  # no exact upload time or views: not used
                if published_after_ts is not None and float(f["published_at"]) < published_after_ts:
                    stale_dropped += 1
                    continue
                vid = e["id"]
                metrics = {"views": f["views"], "likes": f["likes"]}
                if "comments" in f:
                    metrics["comments"] = f["comments"]
                out.append({"id": "yt:" + vid, "kind": "video", "platform": "youtube",
                            "url": "https://www.youtube.com/shorts/" + vid, "title": e.get("title") or "",
                            "text": f["text"], "author": ch["channel"], "author_followers": ch["followers"],
                            "published_at": f["published_at"],
                            "duration": e.get("duration") if e.get("duration") is not None else f.get("duration"),
                            "enriched_at": now(),
                            "extra": {"thumb": f"https://i.ytimg.com/vi/{vid}/hq720.jpg", "channel_url": url,
                                      "channel_median": ch["median"], "channel_count": ch["count"],
                                      "channel_median_rounded": bool(ch.get("median_rounded")),
                                      "found_by": ", ".join(sorted(meta["tags"])) or "channel list"},
                            "niches": sorted(meta["niches"]),
                            "metrics": metrics})
    read_failed = len(fails)
    read_attempted = sum(len(p.get("youtube_hashtags", [])) + len(p.get("youtube_queries", []))
                         for p in cfg["apps"].values()) + len(to_read)
    LAST_READS["youtube"] = (read_attempted, read_failed)
    for reason, cnt in sorted(fallback_counts.items()):
        fails.append(f"{cnt} channels read from video pages: {reason}")
    if wide and not to_read and not fails:
        return out, fails
    if not out:
        if stale_dropped and not fails:
            fails.append(f"{stale_dropped} Shorts older than {int(max_age_days)}d filtered out")
        raise RuntimeError("YouTube returned no dated Shorts: " + "; ".join(fails[:3]))
    return out, fails


def tiktok(per_account=20):
    """Latest videos of each account on the watch list. TikTok gives full numbers in the list."""
    accounts = {}
    for slug, p in _cfg()["apps"].items():
        for a in p.get("tiktok_accounts", []):
            acc = str(a).strip().lstrip("@").strip()
            if acc:
                accounts.setdefault(acc, set()).add(slug)
    if not accounts:
        LAST_READS["tiktok"] = (0, 0)
        return [], []

    def one(acc):
        try:
            d = ytdlp_json(["--flat-playlist", "--playlist-end", str(per_account), f"https://www.tiktok.com/@{acc}"], timeout=90)
            return acc, d.get("entries") or [], None
        except Exception as ex:
            return acc, [], str(ex)

    out, fails = [], []
    with ThreadPoolExecutor(4) as ex:
        for acc, entries, err in ex.map(one, sorted(accounts)):
            if err or not entries:
                fails.append(f"@{acc}: {err or 'no videos'}")
                continue
            for e in entries:
                if not e.get("id"):
                    continue
                out.append({"id": "tt:" + str(e["id"]), "kind": "video", "platform": "tiktok",
                            "url": f"https://www.tiktok.com/@{e.get('uploader') or acc}/video/{e['id']}",
                            "title": e.get("title") or "", "text": e.get("description") or e.get("title") or "",
                            "author": e.get("uploader") or acc, "published_at": e.get("timestamp"),
                            "duration": e.get("duration"), "enriched_at": now(),
                            "extra": {"track": e.get("track"), "artist": e.get("artist"),
                                      "thumb": (e.get("thumbnails") or [{}])[0].get("url"), "found_by": "@" + acc},
                            "niches": sorted(accounts[acc]),
                            "metrics": {"views": e.get("view_count"), "likes": e.get("like_count"),
                                        "comments": e.get("comment_count"), "shares": e.get("repost_count"),
                                        "saves": e.get("save_count")}})
    LAST_READS["tiktok"] = (len(accounts), len(fails))
    if not out:
        raise RuntimeError("TikTok returned no items: " + "; ".join(fails[:3]))
    return out, fails


def instagram_seeds():
    """Instagram gives no public search. Only the seed reels in the config are fetched."""
    cfg = _cfg()
    local = load_json(os.path.join(ROOT, "config", "seeds.local.json"), {}) or {}  # private list, not in git
    seeds = [(u, "seed") for u in cfg.get("seed_reels", []) + local.get("seed_reels", [])]
    for slug, p in cfg["apps"].items():
        seeds += [(u, slug) for u in p.get("instagram_seeds", [])]
    out, fails = [], []
    for url, niche in seeds:
        try:
            d = ytdlp_json(["--skip-download", url], timeout=90)
            code = d.get("id")
            out.append({"id": "ig:" + code, "kind": "video", "platform": "instagram",
                        "url": f"https://www.instagram.com/reel/{code}/", "title": (d.get("description") or "")[:120],
                        "text": d.get("description") or "", "author": d.get("channel") or d.get("uploader") or "",
                        "published_at": d.get("timestamp"), "duration": d.get("duration"), "enriched_at": now(),
                        "extra": {"thumb": d.get("thumbnail"), "found_by": "seed list", "seed": True},
                        "niches": [niche],
                        "metrics": {"views": d.get("view_count"), "likes": d.get("like_count"),
                                    "comments": d.get("comment_count")}})
        except Exception as ex:
            fails.append(f"{url}: {ex}")
    LAST_READS["instagram_seeds"] = (len(seeds), len(fails))
    if seeds and not out:
        raise RuntimeError("no seed reel could be fetched: " + "; ".join(fails[:2]))
    return out, fails
