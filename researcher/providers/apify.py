"""Paid Instagram and TikTok hashtag and creator-reel search through Apify sync dataset runs."""
import atexit, calendar, contextlib, datetime, json, math, os, re, shutil, tempfile, threading, time, urllib.error, urllib.request, uuid
from decimal import Decimal
from .. import db as D, recency, spend
from ..util import ROOT, config, now
from . import SearchProvider

BASE = "https://api.apify.com/v2/actors"
ACTORS = {"instagram": "apify~instagram-hashtag-scraper", "tiktok": "clockworks~tiktok-scraper"}
REEL_ACTOR = "apify~instagram-reel-scraper"
DEFAULT_MAX_AGE_DAYS = recency.DEFAULT_MAX_AGE_DAYS
PRICE_MICROS = {
    "instagram": spend.APIFY_COST_MICROS["instagram_per_item"],
    "tiktok": spend.APIFY_COST_MICROS["tiktok_per_item"],
}
NOT_CHARGED_STATUS = (400, 401, 402, 403, 404, 429)
LIMITS_URL = "https://api.apify.com/v2/users/me/limits"
ACTOR_FLOOR_MICROS = 500_000  # the lowest charge limit some actors accept
_account_lock = threading.Lock()
_in_flight: dict[str, int] = {}  # calls of this process that the account total does not show yet


class BelowMinimum(spend.NotCharged):
    """The actor refuses a charge limit this low. Nothing ran and nothing was charged."""
    floor_micros = ACTOR_FLOOR_MICROS


class AccountLimit(spend.NotCharged):
    """The live account total does not leave room for this call, or could not be read. Nothing was sent."""
_TT_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,64}$")
_DEFAULT_LEDGER_PATH = os.path.join(ROOT, "out", "spend_ledger.jsonl")
LEDGER_PATH = _DEFAULT_LEDGER_PATH
_EPHEMERAL_DIR = None


def _parse_int_opt(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        return int(val) if val >= 0 else None
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        if s.isdigit():
            return int(s)
    return None


def _parse_duration_opt(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val >= 0 else None
    if isinstance(val, float):
        return val if (math.isfinite(val) and val >= 0) else None
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            f = float(s)
            if math.isfinite(f) and f >= 0:
                return int(f) if f.is_integer() else f
        except ValueError:
            return None
    return None


def _epoch(iso):
    """Parse an ISO-8601 timestamp or Unix epoch (seconds/ms) into UTC epoch seconds, or None."""
    if iso is None or isinstance(iso, bool):
        return None
    if isinstance(iso, (int, float)):
        if not math.isfinite(iso) or iso <= 0:
            return None
        ts = float(iso)
        if ts >= 100_000_000_000:
            ts = ts / 1000.0
        return int(ts)
    if not isinstance(iso, str):
        return None
    s = iso.strip()
    if not s:
        return None
    if s.isdigit():
        num = int(s)
        if num <= 0:
            return None
        return int(num // 1000) if num >= 100_000_000_000 else num
    try:
        norm = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
        dt = datetime.datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        pass
    try:
        return calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def _first_epoch(*candidates):
    for cand in candidates:
        ts = _epoch(cand)
        if ts is not None:
            return ts
    return None


def filter_recent_items(items, max_age_days: int | None = DEFAULT_MAX_AGE_DAYS, now_ts=None):
    """Drop items older than max_age_days. Returns (fresh_items, stale_dropped_count)."""
    raw_list = list(items or [])
    if max_age_days is None:
        return raw_list, 0
    if (
        isinstance(max_age_days, bool)
        or not isinstance(max_age_days, (int, float))
        or not math.isfinite(max_age_days)
        or max_age_days < 0
    ):
        raise ValueError(f"invalid max_age_days: {max_age_days!r}")
    ref_t = float(now() if now_ts is None else now_ts)
    limit_days = float(max_age_days)
    fresh = []
    dropped = 0
    for it in raw_list:
        if not isinstance(it, dict):
            continue
        age_days = None
        pub = _epoch(it.get("published_at"))
        if pub is not None:
            age_days = (ref_t - float(pub)) / 86400.0
        else:
            raw_age = it.get("age_days")
            if (
                not isinstance(raw_age, bool)
                and isinstance(raw_age, (int, float))
                and math.isfinite(raw_age)
            ):
                age_days = float(raw_age)
        if age_days is not None and age_days > limit_days:
            dropped += 1
            continue
        fresh.append(it)
    return fresh, dropped


def _scrub(text, secret):
    s = str(text)
    return s.replace(secret, "[redacted]") if secret else s


def _usd_str(micros):
    s = f"{micros / 1_000_000:.6f}".rstrip("0").rstrip(".")
    return s or "0"


def _check_limit(limit):
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError(f"invalid limit: {limit}")


def _ig_views(raw):
    if not isinstance(raw, dict):
        return None
    vals = []
    for k in ("videoPlayCount", "igPlayCount", "videoViewCount", "playCount", "viewsCount", "views"):
        v = raw.get(k)
        if v is not None and not isinstance(v, bool) and isinstance(v, (int, float)):
            vals.append(v)
    for v in vals:
        if v > 0:
            return v
    for v in vals:
        if v >= 0:
            return v
    return None


def _is_ig_video_row(raw) -> bool:
    if not isinstance(raw, dict):
        return False
    vurl = raw.get("videoUrl")
    if isinstance(vurl, str) and vurl.strip():
        return True
    rtype = str(raw.get("type") or "").strip().lower()
    if rtype in ("image", "sidecar", "graphimage", "graphsidecar") or raw.get("isVideo") is False:
        return False
    return _ig_views(raw) is not None


def _extract_ig_followers(raw, fallback_followers=None):
    if not isinstance(raw, dict):
        return _parse_int_opt(fallback_followers)
    owner_obj = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
    edge_followed = owner_obj.get("edge_followed_by") if isinstance(owner_obj.get("edge_followed_by"), dict) else {}
    profile_obj = raw.get("profile") if isinstance(raw.get("profile"), dict) else {}
    author_obj = raw.get("author") if isinstance(raw.get("author"), dict) else {}
    am_obj = raw.get("authorMeta") if isinstance(raw.get("authorMeta"), dict) else {}
    for cand in (
        raw.get("ownerFollowersCount"),
        raw.get("ownerFollowers"),
        raw.get("followersCount"),
        raw.get("followerCount"),
        raw.get("author_followers"),
        raw.get("authorFollowers"),
        owner_obj.get("followersCount"),
        owner_obj.get("followerCount"),
        owner_obj.get("followers"),
        edge_followed.get("count"),
        profile_obj.get("followersCount"),
        profile_obj.get("followerCount"),
        profile_obj.get("followers"),
        author_obj.get("followersCount"),
        author_obj.get("followerCount"),
        am_obj.get("fans"),
        am_obj.get("followers"),
        fallback_followers,
    ):
        parsed = _parse_int_opt(cand)
        if parsed is not None:
            return parsed
    return None


def _extract_tt_followers(raw, fallback_followers=None):
    if not isinstance(raw, dict):
        return _parse_int_opt(fallback_followers)
    am = raw.get("authorMeta") if isinstance(raw.get("authorMeta"), dict) else {}
    astats = raw.get("authorStats") if isinstance(raw.get("authorStats"), dict) else {}
    author_obj = raw.get("author") if isinstance(raw.get("author"), dict) else {}
    for cand in (
        am.get("fans"),
        am.get("followers"),
        am.get("followerCount"),
        am.get("followersCount"),
        astats.get("followerCount"),
        astats.get("fans"),
        astats.get("followers"),
        author_obj.get("fans"),
        author_obj.get("followerCount"),
        author_obj.get("followersCount"),
        raw.get("fans"),
        raw.get("followers"),
        raw.get("followerCount"),
        raw.get("followersCount"),
        raw.get("author_followers"),
        raw.get("authorFollowers"),
        fallback_followers,
    ):
        parsed = _parse_int_opt(cand)
        if parsed is not None:
            return parsed
    return None


def _extract_profile_followers(rows, platform: str):
    """Scan all raw rows returned by a creator actor for a valid profile follower count."""
    extractor = _extract_ig_followers if platform == "instagram" else _extract_tt_followers
    for r in (rows or []):
        if not isinstance(r, dict):
            continue
        val = extractor(r)
        if val is not None and val > 0:
            return val
    return None


def _extract_ig_thumb(raw):
    for key in ("displayUrl", "thumbnailUrl", "thumbnail_url", "coverUrl", "imageUrl", "previewUrl", "videoThumbnail"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    imgs = raw.get("images")
    if isinstance(imgs, list) and imgs:
        first = imgs[0]
        if isinstance(first, str) and first.strip():
            return first.strip()
        if isinstance(first, dict):
            for k in ("url", "src", "displayUrl"):
                v = first.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
    return None


def _norm_ig(
    raw,
    tag_or_source="",
    *,
    fetched_at=None,
    fallback_author="",
    allow_default_url=False,
    fallback_followers=None,
):
    """Normalize a raw Apify Instagram hashtag or creator-reel row into the item schema."""
    if not isinstance(raw, dict):
        return None
    sc = raw.get("shortCode") or raw.get("code")
    item_url = raw.get("url")
    if item_url is None and allow_default_url and sc:
        item_url = f"https://www.instagram.com/reel/{sc}/"
    if not sc or not item_url:
        return None

    caption = raw.get("caption") or ""
    owner_obj = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
    author_obj = raw.get("author") if isinstance(raw.get("author"), dict) else {}
    raw_author_str = raw.get("author") if isinstance(raw.get("author"), str) else ""
    author = str(
        raw.get("ownerUsername")
        or owner_obj.get("username")
        or author_obj.get("username")
        or raw_author_str
        or raw.get("username")
        or fallback_author
        or ""
    ).strip().lstrip("@")
    likes = raw.get("likesCount")
    if likes == -1:
        likes = None
    comments = raw.get("commentsCount")
    if comments == -1:
        comments = None
    shares = raw.get("sharesCount")
    if shares == -1:
        shares = None

    views = _ig_views(raw)
    duration = None
    for dk in ("videoDuration", "duration", "video_duration", "durationSeconds", "duration_s"):
        parsed_d = _parse_duration_opt(raw.get(dk))
        if parsed_d is not None:
            duration = parsed_d
            break
    thumb = _extract_ig_thumb(raw)
    raw_vurl = raw.get("videoUrl")
    video_url = raw_vurl.strip() if isinstance(raw_vurl, str) and raw_vurl.strip() else None
    transcript = raw.get("transcript")
    t = now() if fetched_at is None else fetched_at

    followers = _extract_ig_followers(raw, fallback_followers=fallback_followers)
    published_at = _first_epoch(
        raw.get("timestamp"),
        raw.get("takenAt"),
        raw.get("taken_at_timestamp"),
        raw.get("createdAt"),
        raw.get("published_at"),
        raw.get("publishedAt"),
    )

    extra = {"thumb": thumb, "found_by": tag_or_source}
    if video_url:
        extra["video_url"] = video_url
        extra["videoUrl"] = video_url
    if transcript is not None:
        extra["transcript"] = transcript
    if followers is not None:
        extra["author_followers"] = followers

    return {
        "id": f"ig:{sc}",
        "kind": "video",
        "platform": "instagram",
        "url": item_url,
        "title": caption[:120],
        "text": caption,
        "author": author,
        "author_followers": followers,
        "published_at": published_at,
        "duration": duration,
        "duration_s": duration,
        "thumbnail_url": thumb,
        "video_url": video_url,
        "transcript": transcript,
        "views": views,
        "likes": likes,
        "comments": comments,
        "shares": shares,
        "saves": None,
        "fetched_at": t,
        "enriched_at": t,
        "extra": extra,
        "niches": [],
        "metrics": {
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": None,
        },
        "raw": dict(raw),
    }


def _norm_tt(
    raw,
    tag_or_source="",
    *,
    fetched_at=None,
    fallback_author="",
    allow_default_url=False,
    fallback_followers=None,
):
    if not isinstance(raw, dict):
        return None
    rid = raw.get("id") or raw.get("aweme_id") or raw.get("videoId")
    am = raw.get("authorMeta") if isinstance(raw.get("authorMeta"), dict) else {}
    vm = raw.get("videoMeta") if isinstance(raw.get("videoMeta"), dict) else {}
    stats = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    author_obj = raw.get("author") if isinstance(raw.get("author"), dict) else {}
    raw_author_str = raw.get("author") if isinstance(raw.get("author"), str) else ""
    author = str(
        am.get("name")
        or am.get("uniqueId")
        or author_obj.get("uniqueId")
        or author_obj.get("username")
        or raw_author_str
        or am.get("nickName")
        or fallback_author
        or ""
    ).strip().lstrip("@")
    item_url = raw.get("webVideoUrl") or raw.get("url")
    if not item_url and allow_default_url and rid and author:
        item_url = f"https://www.tiktok.com/@{author}/video/{rid}"
    if not rid or not item_url:
        return None
    text = raw.get("text") or raw.get("desc") or ""
    raw_vurl = vm.get("downloadAddr") or raw.get("videoUrl")
    video_url = raw_vurl.strip() if isinstance(raw_vurl, str) and raw_vurl.strip() else None
    transcript = raw.get("transcript") or raw.get("subtitles")
    subtitles = vm.get("subtitleLinks") or raw.get("subtitles")
    thumb = None
    for cand in (
        vm.get("coverUrl"),
        raw.get("coverUrl"),
        vm.get("originalCoverUrl"),
        vm.get("cover"),
        vm.get("dynamicCover"),
        raw.get("thumbnail_url"),
        raw.get("thumbnailUrl"),
        raw.get("cover"),
    ):
        if isinstance(cand, str) and cand.strip():
            thumb = cand.strip()
            break
    followers = _extract_tt_followers(raw, fallback_followers=fallback_followers)
    published_at = _first_epoch(
        raw.get("createTimeISO"),
        raw.get("createTime"),
        raw.get("timestamp"),
        raw.get("published_at"),
        raw.get("publishedAt"),
    )
    duration = None
    for dc in (vm.get("duration"), raw.get("duration"), raw.get("videoDuration"), raw.get("duration_s")):
        parsed_d = _parse_duration_opt(dc)
        if parsed_d is not None:
            duration = parsed_d
            break
    views = raw.get("playCount")
    if views is None:
        views = stats.get("playCount")
    if views is None:
        views = raw.get("views") if raw.get("views") is not None else raw.get("viewCount")
    likes = raw.get("diggCount") if raw.get("diggCount") is not None else stats.get("diggCount")
    comments = raw.get("commentCount") if raw.get("commentCount") is not None else stats.get("commentCount")
    shares = raw.get("shareCount") if raw.get("shareCount") is not None else stats.get("shareCount")
    saves = raw.get("collectCount") if raw.get("collectCount") is not None else stats.get("collectCount")

    t = now() if fetched_at is None else fetched_at
    extra = {"thumb": thumb, "found_by": tag_or_source}
    if thumb:
        extra["cover_url"] = thumb
    if video_url:
        extra["video_url"] = video_url
    if transcript is not None:
        extra["transcript"] = transcript
    if subtitles is not None:
        extra["subtitles"] = subtitles
    if followers is not None:
        extra["author_followers"] = followers
    return {
        "id": f"tt:{rid}",
        "kind": "video",
        "platform": "tiktok",
        "url": item_url,
        "title": text[:120],
        "text": text,
        "author": author,
        "author_followers": followers,
        "published_at": published_at,
        "duration": duration,
        "duration_s": duration,
        "thumbnail_url": thumb,
        "video_url": video_url,
        "transcript": transcript,
        "views": views,
        "likes": likes,
        "comments": comments,
        "shares": shares,
        "saves": saves,
        "fetched_at": t,
        "enriched_at": t,
        "extra": extra,
        "niches": [],
        "metrics": {
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": shares,
            "saves": saves,
        },
        "raw": dict(raw),
    }


_norm_tk = _norm_tt


def account_usage_micros(token: str) -> int:
    """What the whole Apify account used in this billing month, every project included, in micro-USD (rounded up)."""
    req = urllib.request.Request(LIMITS_URL, headers={"Authorization": f"Bearer {token}", "User-Agent": "organic-content-researcher"})
    with urllib.request.urlopen(req, timeout=30) as r:
        usd = json.loads(r.read())["data"]["current"]["monthlyUsageUsd"]
    return math.ceil(_usd(usd) * 1_000_000)


def _usd(value) -> Decimal:
    """A real, finite amount of at least 0, exact to the digit it was written with. Anything else raises."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("not a usable amount")
    return Decimal(repr(value))


@contextlib.contextmanager
def account_guard(token: str, max_micros: int):
    """Hold room for one paid call under the account ceiling (config social.max_usd_account), or raise AccountLimit.

    The ledger only knows this project. The account total also holds what other projects on the same key spent."""
    call = uuid.uuid4().hex
    with _account_lock:
        try:
            ceiling = math.floor(_usd(config()["social"]["max_usd_account"]) * 1_000_000)
            used = account_usage_micros(token)
        except Exception as ex:
            raise AccountLimit(f"apify account usage could not be read, so nothing was sent ({_scrub(type(ex).__name__, token)})") from None
        waiting = sum(_in_flight.values())
        if used + waiting + max_micros > ceiling:
            raise AccountLimit(f"apify account limit: {_usd_str(used)} used + {_usd_str(waiting)} running + {_usd_str(max_micros)} "
                               f"for this call is over {_usd_str(ceiling)} USD")
        _in_flight[call] = max_micros
    try:
        yield
    except spend.NotCharged:
        _release(call)
        raise
    except Exception:
        raise  # it may still run and cost money, so its room stays taken until this process ends
    _release(call)


def _release(call: str) -> None:
    with _account_lock:
        _in_flight.pop(call, None)


def _paid_run(ledger, max_micros: int, run, note: str):
    """Reserve, then run(authorized). When the actor wants a higher charge limit, the higher amount is reserved first."""
    try:
        return spend.paid_call(ledger, max_micros, lambda: run(max_micros), note=note)
    except BelowMinimum:
        return spend.paid_call(ledger, ACTOR_FLOOR_MICROS, lambda: run(ACTOR_FLOOR_MICROS), note=note + " (actor minimum)")


def _call_actor(token: str, actor: str, label: str, body: dict, limit: int, max_micros: int) -> list:
    """One paid run. `max_micros` is what the caller reserved, and the most this request lets the actor charge."""
    url = f"{BASE}/{actor}/run-sync-get-dataset-items?maxTotalChargeUsd={_usd_str(max_micros)}&maxItems={limit}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "organic-content-researcher",
        },
        method="POST",
    )
    with account_guard(token, max_micros):  # an answer that cannot be read keeps its room: the run may still cost money
        try:
            with urllib.request.urlopen(req, timeout=260) as r:
                status = r.status
                raw = r.read()
        except urllib.error.HTTPError as e:
            err_body = e.read()[:500]
            snippet = _scrub(err_body[:200].decode("utf-8", "replace").strip(), token)
            msg = f"{label}: apify HTTP {e.code}" + (f" {snippet}" if snippet else "")
            if e.code == 400 and b"max-total-charge-usd-below-minimum" in err_body and max_micros < ACTOR_FLOOR_MICROS:
                raise BelowMinimum(msg) from None
            if e.code in NOT_CHARGED_STATUS:
                raise spend.NotCharged(msg) from None
            raise RuntimeError(msg) from None
        except Exception as ex:
            raise RuntimeError(f"{label}: apify error ({_scrub(ex, token)})") from None
        if status not in (200, 201):
            raise RuntimeError(f"{label}: apify HTTP {status}")
        try:
            data = json.loads(raw)
        except ValueError as ex:
            raise RuntimeError(f"{label}: invalid apify JSON ({_scrub(ex, token)})") from None
        if not isinstance(data, list):
            raise RuntimeError(f"{label}: unexpected apify response")
        return data


def _ephemeral_ledger_dir() -> str:
    global _EPHEMERAL_DIR
    if _EPHEMERAL_DIR is None or not os.path.isdir(_EPHEMERAL_DIR):
        _EPHEMERAL_DIR = tempfile.mkdtemp(prefix="apify_spend_")
        atexit.register(shutil.rmtree, _EPHEMERAL_DIR, True)
    return _EPHEMERAL_DIR


def _resolve_ledger(conn=None, ledger=None, ledger_path=None) -> spend.Ledger:
    if ledger is not None:
        return ledger
    path = ledger_path or os.environ.get("RESEARCHER_LEDGER_PATH")
    if not path and LEDGER_PATH != _DEFAULT_LEDGER_PATH:
        path = LEDGER_PATH
    if not path and conn is not None:
        try:
            rows = conn.execute("PRAGMA database_list").fetchall()
            db_file = ""
            for row in rows:
                name = row[1] if isinstance(row, tuple) else row["name"]
                fval = row[2] if isinstance(row, tuple) else row["file"]
                if name == "main":
                    db_file = fval or ""
                    break
            prod_db = os.path.abspath(os.path.join(ROOT, "data", "store.sqlite"))
            if db_file:
                abs_db = os.path.abspath(db_file)
                if abs_db == prod_db:
                    path = LEDGER_PATH
                else:
                    path = os.path.join(os.path.dirname(abs_db), "spend_ledger.jsonl")
            else:
                path = os.path.join(_ephemeral_ledger_dir(), f"conn_{id(conn)}.jsonl")
        except Exception:
            path = os.path.join(_ephemeral_ledger_dir(), f"conn_{id(conn)}.jsonl")
    if not path:
        home = os.environ.get("HOME") or ""
        if "researcher_safe_home_" in home or home.startswith(tempfile.gettempdir()):
            path = os.path.join(home, "spend_ledger.jsonl")
        else:
            path = LEDGER_PATH
    s = config()["social"]
    total_cap = round(s["max_usd_total"] * 1_000_000)
    run_cap = round(s["max_usd_per_run"] * 1_000_000)
    return spend.Ledger(path, total_cap, run_cap)


def _resolve_token(token=None) -> str:
    tok = (token or os.environ.get("APIFY_TOKEN") or os.environ.get("SEARCH_API_KEY") or "").strip()
    if not tok:
        raise RuntimeError("APIFY_TOKEN or SEARCH_API_KEY is required")
    return tok


def _persist_items(conn, run_id, items: list[dict]) -> None:
    if conn is None or run_id is None or not items:
        return
    try:
        has_items = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='items'"
        ).fetchone()
        if not has_items:
            return
        for it in items:
            D.upsert_item(conn, run_id, it)
            tr = it.get("transcript")
            if isinstance(tr, str) and tr.strip():
                has_tr = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transcripts'"
                ).fetchone()
                if has_tr:
                    conn.execute(
                        "INSERT OR IGNORE INTO transcripts(item_id, text, fetched_at) VALUES(?,?,?)",
                        (it["id"], tr.strip(), it.get("fetched_at") or now()),
                    )
        conn.commit()
    except Exception:
        pass


def instagram_hashtag(
    tag: str,
    limit: int = 30,
    *,
    conn=None,
    run_id=None,
    reels_only: bool = False,
    ledger: spend.Ledger | None = None,
    ledger_path: str | None = None,
    token: str | None = None,
) -> list[dict]:
    """Fetch Instagram hashtag items via Apify with spend reservation and actual-item reconciliation."""
    _check_limit(limit)
    clean_tag = str(tag or "").strip().lstrip("#").strip()
    if limit == 0 or not clean_tag:
        return []
    tok = _resolve_token(token)
    unit_micros = spend.APIFY_COST_MICROS["instagram_per_item"]
    max_micros = limit * unit_micros
    led = _resolve_ledger(conn=conn, ledger=ledger, ledger_path=ledger_path)
    body = {"hashtags": [clean_tag], "resultsType": "reels", "resultsLimit": int(limit)}

    def _run(authorized):
        data = _call_actor(tok, ACTORS["instagram"], f"instagram #{clean_tag}", body, limit, authorized)
        t = now()
        billable = 0
        out = []
        for r in data:
            if not isinstance(r, dict):
                continue
            if r.get("error") and not r.get("shortCode"):
                continue
            billable += 1
            if reels_only and not _is_ig_video_row(r):
                continue
            normed = _norm_ig(r, f"#{clean_tag} (apify)", fetched_at=t)
            if normed is not None:
                out.append(normed)
                if len(out) >= limit:
                    break
        actual_count = min(max(len(out), billable if not reels_only else len(out)), limit)
        return out, actual_count * unit_micros

    items = _paid_run(led, max_micros, _run, note=f"apify:instagram:#{clean_tag}:{limit}")
    _persist_items(conn, run_id, items)
    return items


def tiktok_hashtag(
    tag: str,
    limit: int = 30,
    *,
    conn=None,
    run_id=None,
    ledger: spend.Ledger | None = None,
    ledger_path: str | None = None,
    token: str | None = None,
    recent_days: int | None = DEFAULT_MAX_AGE_DAYS,
    max_age_days: int | None = None,
    now_ts=None,
) -> list[dict]:
    """Fetch TikTok hashtag items via Apify with spend reservation and actual-item reconciliation."""
    _check_limit(limit)
    clean_tag = str(tag or "").strip().lstrip("#").strip()
    if limit == 0 or not clean_tag:
        return []
    tok = _resolve_token(token)
    unit_micros = spend.APIFY_COST_MICROS["tiktok_per_item"]
    max_micros = limit * unit_micros
    led = _resolve_ledger(conn=conn, ledger=ledger, ledger_path=ledger_path)
    body = {
        "hashtags": [clean_tag],
        "resultsPerPage": int(limit),
        "shouldDownloadVideos": False,
        "shouldDownloadCovers": False,
    }
    if recent_days is not None and not isinstance(recent_days, bool) and isinstance(recent_days, (int, float)) and recent_days > 0:
        body["searchSection"] = "/video"
        body["oldestPostDateUnified"] = f"{int(recent_days)} days"

    def _run(authorized):
        data = _call_actor(tok, ACTORS["tiktok"], f"tiktok #{clean_tag}", body, limit, authorized)
        t = now() if now_ts is None else now_ts
        out = []
        for r in data:
            normed = _norm_tt(r, f"#{clean_tag} (apify)", fetched_at=t)
            if normed is not None:
                out.append(normed)
                if len(out) >= limit:
                    break
        actual_count = min(len(out), limit)
        if max_age_days is not None:
            out, _ = filter_recent_items(out, max_age_days=max_age_days, now_ts=t)
        return out, actual_count * unit_micros

    items = _paid_run(led, max_micros, _run, note=f"apify:tiktok:#{clean_tag}:{limit}")
    _persist_items(conn, run_id, items)
    return items


def instagram_creator_reels(
    handle: str,
    limit: int = 18,
    *,
    conn=None,
    run_id=None,
    ledger: spend.Ledger | None = None,
    ledger_path: str | None = None,
    token: str | None = None,
    max_age_days: int | None = None,
    now_ts=None,
) -> list[dict]:
    """Fetch a creator's recent chronological Instagram Reels via apify~instagram-reel-scraper."""
    _check_limit(limit)
    clean_handle = str(handle or "").strip().lstrip("@").strip()
    if limit == 0 or not clean_handle:
        return []
    tok = _resolve_token(token)
    unit_micros = spend.APIFY_COST_MICROS["instagram_per_item"]
    max_micros = limit * unit_micros
    led = _resolve_ledger(conn=conn, ledger=ledger, ledger_path=ledger_path)
    body = {
        "username": [clean_handle],
        "resultsLimit": int(limit),
        "skipPinnedPosts": True,
    }
    if max_age_days is not None:
        body["onlyPostsNewerThan"] = f"{int(max_age_days)} days"  # filtered by the platform: old reels are not paid for

    def _run(authorized):
        data = _call_actor(tok, REEL_ACTOR, f"instagram @{clean_handle}", body, limit, authorized)
        t = now() if now_ts is None else now_ts
        profile_followers = _extract_profile_followers(data, "instagram")
        out = []
        for r in data:
            if not isinstance(r, dict):
                continue
            if r.get("error") and not r.get("shortCode"):
                continue
            normed = _norm_ig(
                r,
                f"@{clean_handle} (apify-reels)",
                fetched_at=t,
                fallback_author=clean_handle,
                allow_default_url=True,
                fallback_followers=profile_followers,
            )
            if normed is not None:
                out.append(normed)
                if len(out) >= limit:
                    break
        actual_count = min(len(out), limit)
        if max_age_days is not None:
            out, _ = filter_recent_items(out, max_age_days=max_age_days, now_ts=t)
        return out, actual_count * unit_micros

    items = _paid_run(led, max_micros, _run, note=f"apify:instagram_reels:@{clean_handle}:{limit}")
    _persist_items(conn, run_id, items)
    return items


def tiktok_creator_videos(
    username: str,
    limit: int = 12,
    *,
    conn=None,
    run_id=None,
    ledger: spend.Ledger | None = None,
    ledger_path: str | None = None,
    token: str | None = None,
    max_age_days: int | None = None,
    now_ts=None,
) -> list[dict]:
    """Fetch a creator's recent TikTok videos via clockworks~tiktok-scraper with spend reconciliation."""
    _check_limit(limit)
    if not isinstance(username, str):
        raise ValueError(f"invalid tiktok username: {username!r}")
    clean_user = username.strip().lstrip("@").strip()
    if not clean_user or not _TT_USERNAME_RE.match(clean_user):
        raise ValueError(f"invalid tiktok username: {username!r}")
    if limit == 0:
        return []
    tok = _resolve_token(token)
    unit_micros = PRICE_MICROS["tiktok"]
    estimated_micros = limit * unit_micros
    led = _resolve_ledger(conn=conn, ledger=ledger, ledger_path=ledger_path)
    body = {
        "profiles": [clean_user],
        "resultsPerPage": int(limit),
        "shouldDownloadVideos": False,
        "shouldDownloadCovers": False,
        "shouldDownloadSubtitles": False,
        "shouldDownloadSlideshowImages": False,
    }

    def _run(authorized):
        data = _call_actor(tok, ACTORS["tiktok"], f"tiktok @{clean_user}", body, limit, authorized)
        t = now() if now_ts is None else now_ts
        profile_followers = _extract_profile_followers(data, "tiktok")
        out = []
        for r in data:
            if not isinstance(r, dict):
                continue
            if r.get("error") and not r.get("id"):
                continue
            normed = _norm_tk(
                r,
                f"@{clean_user} (apify-profile)",
                fetched_at=t,
                fallback_author=clean_user,
                allow_default_url=True,
                fallback_followers=profile_followers,
            )
            if normed is not None:
                out.append(normed)
                if len(out) >= limit:
                    break
        billed_rows = min(len(out), limit)
        if max_age_days is not None:
            out, _ = filter_recent_items(out, max_age_days=max_age_days, now_ts=t)
        return out, billed_rows * unit_micros

    items = _paid_run(led, estimated_micros, _run, note=f"apify:tiktok_profile:@{clean_user}:{limit}")
    _persist_items(conn, run_id, items)
    return items


def tiktok_recent_search(queries, per_query: int = 8, *, ledger: spend.Ledger, token: str | None = None,
                         max_age_days=DEFAULT_MAX_AGE_DAYS, now_ts=None) -> tuple[list[dict], int]:
    """Most liked TikTok videos of the past week for each phrase, in one run. Returns (recent items, micro-USD).

    The week filter runs on the platform, so old videos are never paid for. The actor's lowest charge limit is
    $0.50, so one run with many phrases costs less than many small runs.
    """
    _check_limit(per_query)
    phrases = list(dict.fromkeys(str(q).strip() for q in queries if str(q).strip()))
    total = len(phrases) * per_query
    if not total:
        return [], 0
    tok, unit = _resolve_token(token), PRICE_MICROS["tiktok"]
    body = {"searchQueries": phrases, "resultsPerPage": int(per_query), "searchSection": "/video",
            "searchSorting": "1", "searchDatePosted": "2",
            "shouldDownloadVideos": False, "shouldDownloadCovers": False}
    return _paid_recent(ledger, tok, ACTORS["tiktok"], "tiktok recent search", body, total, unit,
                        lambda r, t: _norm_tt(r, "search: " + str(r.get("searchQuery") or "recent"), fetched_at=t),
                        max_age_days, now_ts)


def instagram_recent_reels(handles, per_creator: int = 5, *, ledger: spend.Ledger, token: str | None = None,
                           max_age_days=DEFAULT_MAX_AGE_DAYS, now_ts=None) -> tuple[list[dict], int]:
    """Recent reels of many creators in one run. Returns (recent items, micro-USD).

    Instagram hashtag search returns the best posts of all time, so it cannot fill a window of days. Creator feeds can.
    """
    _check_limit(per_creator)
    names = list(dict.fromkeys(str(h).strip().lstrip("@") for h in handles if str(h).strip().lstrip("@")))
    total = len(names) * per_creator
    if not total:
        return [], 0
    tok, unit = _resolve_token(token), PRICE_MICROS["instagram"]
    body = {"username": names, "resultsLimit": int(per_creator), "skipPinnedPosts": True,
            "onlyPostsNewerThan": f"{int(max_age_days)} days"}
    return _paid_recent(ledger, tok, REEL_ACTOR, "instagram recent reels", body, total, unit,
                        lambda r, t: _norm_ig(r, "creator feed", fetched_at=t, allow_default_url=True),
                        max_age_days, now_ts)


def _paid_recent(ledger, tok, actor, label, body, total, unit, normalize, max_age_days, now_ts):
    charged = [0]

    def _run(authorized):
        rows = [r for r in _call_actor(tok, actor, label, body, total, authorized) if isinstance(r, dict)]
        t = now() if now_ts is None else now_ts
        charged[0] = min(len(rows), total) * unit  # error rows can be billed too, so count every row
        items = [it for it in (normalize(r, t) for r in rows) if it is not None]
        return filter_recent_items(items, max_age_days=max_age_days, now_ts=t)[0], charged[0]

    return _paid_run(ledger, total * unit, _run, note=f"apify:{label}:{total}"), charged[0]


def fetch_creator_feed(
    platform: str,
    handle: str,
    limit: int = 12,
    *,
    conn=None,
    run_id=None,
    ledger: spend.Ledger | None = None,
    ledger_path: str | None = None,
    token: str | None = None,
    max_age_days: int | None = None,
    now_ts=None,
) -> list[dict]:
    """Fetch a creator's recent series feed on Instagram or TikTok with follower propagation."""
    plat = str(platform or "").strip().lower()
    if plat == "instagram":
        items = instagram_creator_reels(
            handle,
            limit=limit,
            conn=conn,
            run_id=run_id,
            ledger=ledger,
            ledger_path=ledger_path,
            token=token,
        )
    elif plat == "tiktok":
        items = tiktok_creator_videos(
            handle,
            limit=limit,
            conn=conn,
            run_id=run_id,
            ledger=ledger,
            ledger_path=ledger_path,
            token=token,
        )
    else:
        raise ValueError(f"unsupported creator feed platform: {platform!r}")
    if max_age_days is not None:
        items, _ = filter_recent_items(items, max_age_days=max_age_days, now_ts=now_ts)
    return items


class ApifyProvider(SearchProvider):
    name = "apify"
    platforms = ("instagram", "tiktok")

    def __init__(self, token, *, default_recent_days: int | None = None, default_max_age_days: int | None = None):
        tok = token.strip() if isinstance(token, str) else ""
        if not tok:
            raise ValueError("apify token is required")
        self._token = tok
        self._recent_days = default_recent_days
        self._max_age_days = default_max_age_days

    def max_cost_micros(self, platform, limit) -> int:
        if platform not in PRICE_MICROS:
            raise ValueError(f"unsupported platform: {platform}")
        _check_limit(limit)
        return limit * PRICE_MICROS[platform]

    def search(
        self,
        platform,
        tag,
        limit,
        *,
        reels_only: bool = False,
        recent_days: int | None = None,
        max_age_days: int | None = None,
        now_ts=None,
        authorized_micros: int | None = None,
    ):
        """`authorized_micros`: what the caller reserved, when that is more than the price of `limit` results."""
        max_micros = self.max_cost_micros(platform, limit)
        tag = str(tag or "").strip().lstrip("#").strip()
        if limit == 0:
            return [], 0
        actor = ACTORS[platform]
        eff_recent = self._recent_days if recent_days is None else recent_days
        eff_max_age = self._max_age_days if max_age_days is None else max_age_days
        if platform == "instagram":
            body = {"hashtags": [tag], "resultsType": "reels", "resultsLimit": limit}
        else:
            body = {
                "hashtags": [tag],
                "resultsPerPage": limit,
                "shouldDownloadVideos": False,
                "shouldDownloadCovers": False,
            }
            if (
                eff_recent is not None
                and not isinstance(eff_recent, bool)
                and isinstance(eff_recent, (int, float))
                and eff_recent > 0
            ):
                body["searchSection"] = "/video"
                body["oldestPostDateUnified"] = f"{int(eff_recent)} days"
        data = _call_actor(self._token, actor, f"{platform} #{tag}", body, limit,
                           max_micros if authorized_micros is None else authorized_micros)

        t = now() if now_ts is None else now_ts
        items = []
        for r in data:
            if not isinstance(r, dict):
                continue
            if platform == "instagram":
                if reels_only and not _is_ig_video_row(r):
                    continue
                normed = _norm_ig(r, f"#{tag} (apify)", fetched_at=t)
            else:
                normed = _norm_tt(r, f"#{tag} (apify)", fetched_at=t)
            if normed is not None:
                items.append(normed)
            if eff_max_age is None and len(items) >= limit:
                break
        if eff_max_age is not None:
            items, _ = filter_recent_items(items, max_age_days=eff_max_age, now_ts=t)
            items = items[:limit]
        return items, max_micros
