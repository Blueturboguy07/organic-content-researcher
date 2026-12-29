"""Zero-API-key public Instagram Reel URL ingestor via yt-dlp CLI.

Pure Python standard library implementation that resolves public Instagram
Reel and Post URLs (`/reel/<shortcode>/`, `/reels/<shortcode>/`, `/p/<shortcode>/`)
using `yt-dlp --no-warnings --dump-single-json --skip-download` over subprocess
(with `shell=False`) and persists fresh items into the local SQLite store.
"""
from __future__ import annotations

import calendar
import datetime
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse

from .. import db as D, recency
from ..util import now

DEFAULT_MAX_AGE_DAYS = recency.DEFAULT_MAX_AGE_DAYS
FOUND_BY_TAG = "instagram_public:yt-dlp"

_SHORTCODE_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_UPLOAD_DATE_COMPACT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_UPLOAD_DATE_DASH_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_IG_HOSTS = frozenset({"instagram.com", "instagr.am"})
_REEL_SEGMENTS = frozenset({"reel", "reels", "p"})


def _is_instagram_host(host: str) -> bool:
    h = (host or "").strip().lower().split(":", 1)[0]
    if not h:
        return False
    return h in _IG_HOSTS or any(h.endswith("." + root) for root in _IG_HOSTS)


def _is_http_url(val: object) -> bool:
    if not isinstance(val, str):
        return False
    low = val.strip().lower()
    return low.startswith("http://") or low.startswith("https://")


def _parse_int_opt(val: object) -> int | None:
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


def _parse_duration_opt(val: object) -> int | float | None:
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
        except ValueError:
            return None
        if math.isfinite(f) and f >= 0:
            return int(f) if f.is_integer() else f
    return None


def _parse_epoch(val: object) -> int | None:
    """Parse Unix epoch (seconds/ms) or ISO-8601 string into UTC epoch seconds."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if not math.isfinite(val) or val <= 0:
            return None
        ts = float(val)
        if ts >= 100_000_000_000:
            ts /= 1000.0
        return int(ts)
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not s:
        return None
    if s.isdigit():
        # Guard against treating an 8-digit YYYYMMDD upload_date as epoch seconds
        if len(s) == 8:
            return _parse_upload_date(s)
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


def _parse_upload_date(val: object) -> int | None:
    """Parse yt-dlp upload_date ('YYYYMMDD' or 'YYYY-MM-DD') as UTC midnight epoch."""
    if not isinstance(val, str):
        return None
    s = val.strip()
    m = _UPLOAD_DATE_COMPACT_RE.match(s) or _UPLOAD_DATE_DASH_RE.match(s)
    if not m:
        return None
    try:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        dt = datetime.datetime(year, month, day, 0, 0, 0, tzinfo=datetime.timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def _extract_thumbnail(raw: dict) -> str | None:
    direct = raw.get("thumbnail")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    thumbs = raw.get("thumbnails")
    if isinstance(thumbs, list):
        for entry in reversed(thumbs):
            if isinstance(entry, dict):
                u = entry.get("url")
                if isinstance(u, str) and u.strip():
                    return u.strip()
    return None


def _extract_author(raw: dict) -> str:
    channel = raw.get("channel")
    if isinstance(channel, str) and channel.strip():
        return channel.strip().lstrip("@")
    uploader_id = raw.get("uploader_id")
    if isinstance(uploader_id, str) and uploader_id.strip() and not uploader_id.strip().isdigit():
        return uploader_id.strip().lstrip("@")
    for key in ("uploader", "creator", "author", "uploader_id"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lstrip("@")
    return ""


def find_ytdlp() -> str | None:
    """Locate the yt-dlp binary on PATH or alongside sys.executable."""
    try:
        found = shutil.which("yt-dlp")
    except OSError:
        found = None
    if found:
        return found

    exe = sys.executable or ""
    if not exe:
        return None
    bin_dir = os.path.dirname(exe)
    if not bin_dir:
        return None

    candidates = [os.path.join(bin_dir, "yt-dlp")]
    if os.name == "nt":
        candidates.append(os.path.join(bin_dir, "yt-dlp.exe"))

    for cand in candidates:
        try:
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        except OSError:
            continue
    return None


def extract_shortcode(url: str) -> str | None:
    """Extract an Instagram shortcode from /reel/<code>, /reels/<code>, or /p/<code> URLs."""
    if not isinstance(url, str):
        return None
    s = url.strip()
    if not s:
        return None

    lower = s.lower()
    if lower.startswith(("instagram.com/", "www.instagram.com/", "m.instagram.com/", "instagr.am/", "www.instagr.am/")):
        s = "https://" + s

    try:
        parsed = urllib.parse.urlparse(s)
    except ValueError:
        return None

    if parsed.scheme:
        if parsed.scheme.lower() not in ("http", "https"):
            return None
        if not _is_instagram_host(parsed.netloc):
            return None
    elif parsed.netloc:
        if not _is_instagram_host(parsed.netloc):
            return None
    else:
        # Allow bare Instagram-style paths like /reel/<code>/ or /p/<code>/
        if not parsed.path.startswith("/"):
            return None

    parts = [p for p in parsed.path.split("/") if p]
    candidate = None
    if len(parts) >= 2 and parts[0].lower() in _REEL_SEGMENTS:
        candidate = parts[1]
    elif len(parts) >= 3 and parts[1].lower() in _REEL_SEGMENTS:
        candidate = parts[2]

    if candidate and _SHORTCODE_RE.match(candidate):
        return candidate
    return None


def _unwrap_ytdlp_payload(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("_type") == "playlist":
        entries = raw.get("entries")
        if not isinstance(entries, list):
            return None
        for entry in entries:
            if isinstance(entry, dict):
                merged = {k: v for k, v in raw.items() if k != "entries"}
                merged.update({k: v for k, v in entry.items() if v is not None})
                return merged
        return None
    return raw


def normalize_ytdlp_reel(
    raw: dict,
    *,
    fallback_url: str = "",
    author_followers: int | None = None,
) -> dict | None:
    """Convert a yt-dlp --dump-single-json Instagram dict into the normalized item schema."""
    payload = _unwrap_ytdlp_payload(raw)
    if payload is None:
        return None

    shortcode = None
    for url_cand in (
        payload.get("webpage_url"),
        payload.get("original_url"),
        fallback_url,
    ):
        if isinstance(url_cand, str):
            sc = extract_shortcode(url_cand)
            if sc:
                shortcode = sc
                break

    if not shortcode:
        for id_key in ("shortcode", "shortCode", "display_id", "id"):
            val = payload.get(id_key)
            if isinstance(val, (str, int)) and not isinstance(val, bool):
                sval = str(val).strip()
                if sval and _SHORTCODE_RE.match(sval):
                    shortcode = sval
                    break

    if not shortcode:
        return None

    item_url = None
    for url_cand in (
        payload.get("webpage_url"),
        payload.get("original_url"),
        fallback_url,
    ):
        if isinstance(url_cand, str) and _is_http_url(url_cand) and extract_shortcode(url_cand):
            item_url = url_cand.strip()
            break
    if not item_url:
        if isinstance(fallback_url, str) and _is_http_url(fallback_url):
            item_url = fallback_url.strip()
        else:
            item_url = f"https://www.instagram.com/reel/{shortcode}/"

    raw_desc = payload.get("description")
    if not isinstance(raw_desc, str) or not raw_desc.strip():
        raw_desc = payload.get("caption")
    desc = raw_desc.strip() if isinstance(raw_desc, str) else ""

    raw_title = payload.get("title")
    title_str = raw_title.strip() if isinstance(raw_title, str) else ""

    text = desc or title_str
    if desc and (not title_str or title_str.lower().startswith("video by ")):
        title = desc[:120]
    else:
        title = (title_str or desc)[:120]

    author = _extract_author(payload)

    followers = _parse_int_opt(author_followers)
    if followers is None:
        for fk in (
            "channel_follower_count",
            "uploader_follower_count",
            "author_followers",
            "follower_count",
            "followers",
        ):
            parsed_f = _parse_int_opt(payload.get(fk))
            if parsed_f is not None:
                followers = parsed_f
                break

    published_at = _parse_epoch(payload.get("timestamp"))
    if published_at is None:
        published_at = _parse_epoch(payload.get("release_timestamp"))
    if published_at is None:
        published_at = _parse_upload_date(payload.get("upload_date"))

    duration = _parse_duration_opt(payload.get("duration"))
    thumb = _extract_thumbnail(payload)

    views = None
    for vk in ("view_count", "play_count", "views"):
        pv = _parse_int_opt(payload.get(vk))
        if pv is not None:
            views = pv
            break

    likes = None
    for lk in ("like_count", "likes"):
        pl = _parse_int_opt(payload.get(lk))
        if pl is not None:
            likes = pl
            break

    comments = None
    for ck in ("comment_count", "comments"):
        pc = _parse_int_opt(payload.get(ck))
        if pc is not None:
            comments = pc
            break

    fetched_ts = now()

    return {
        "id": f"ig:{shortcode}",
        "kind": "video",
        "platform": "instagram",
        "url": item_url,
        "title": title,
        "text": text,
        "author": author,
        "author_followers": followers,
        "published_at": published_at,
        "duration": duration,
        "fetched_at": fetched_ts,
        "enriched_at": fetched_ts,
        "extra": {
            "thumb": thumb,
            "found_by": FOUND_BY_TAG,
        },
        "niches": [],
        "metrics": {
            "views": views,
            "likes": likes,
            "comments": comments,
            "shares": None,
            "saves": None,
        },
    }


def _parse_ytdlp_json_stdout(stdout: str) -> dict | None:
    if not isinstance(stdout, str):
        return None
    text = stdout.strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    for line in reversed(text.splitlines()):
        chunk = line.strip()
        if chunk.startswith("{") and chunk.endswith("}"):
            try:
                parsed = json.loads(chunk)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
    return None


def fetch_instagram_reel_url(
    url: str,
    *,
    ytdlp_bin: str | None = None,
    timeout: int = 25,
    author_followers: int | None = None,
) -> dict | None:
    """Fetch a public Instagram Reel URL via yt-dlp without shell=True and normalize it."""
    if not isinstance(url, str):
        return None
    clean_url = url.strip()
    shortcode = extract_shortcode(clean_url)
    if not shortcode:
        return None
    if not _is_http_url(clean_url):
        clean_url = f"https://www.instagram.com/reel/{shortcode}/"

    binary = ytdlp_bin or find_ytdlp()
    if not binary:
        return None

    cmd = [
        binary,
        "--no-warnings",
        "--dump-single-json",
        "--skip-download",
        clean_url,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            shell=False,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None

    if proc.returncode != 0:
        return None

    raw = _parse_ytdlp_json_stdout(proc.stdout)
    if raw is None:
        return None

    return normalize_ytdlp_reel(
        raw,
        fallback_url=clean_url,
        author_followers=author_followers,
    )


def _validate_max_age_days(max_age_days: int | None) -> float | None:
    if max_age_days is None:
        return None
    if (
        isinstance(max_age_days, bool)
        or not isinstance(max_age_days, (int, float))
        or not math.isfinite(max_age_days)
        or max_age_days < 0
    ):
        raise ValueError(f"invalid max_age_days: {max_age_days!r}")
    return float(max_age_days)


def _build_followers_lookup(
    author_followers_map: dict[str, int] | None,
) -> tuple[dict[str, int], dict[str, int]]:
    exact_map: dict[str, int] = {}
    handle_map: dict[str, int] = {}
    if not isinstance(author_followers_map, dict):
        return exact_map, handle_map
    for key, val in author_followers_map.items():
        parsed = _parse_int_opt(val)
        if parsed is None or not isinstance(key, str):
            continue
        k = key.strip()
        if not k:
            continue
        exact_map[k] = parsed
        sc = extract_shortcode(k)
        if sc:
            exact_map[sc] = parsed
        handle = k.lstrip("@").lower()
        if handle:
            handle_map[handle] = parsed
    return exact_map, handle_map


def _fetcher_accepts_author_followers(fetch_fn) -> bool:
    if fetch_fn is fetch_instagram_reel_url:
        return True
    try:
        params = inspect.signature(fetch_fn).parameters
    except (TypeError, ValueError):
        return False
    return "author_followers" in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


def _is_stale(item: dict, *, limit_days: float, ref_ts: float) -> bool:
    age_days: float | None = None
    pub = _parse_epoch(item.get("published_at"))
    if pub is not None:
        age_days = (ref_ts - float(pub)) / 86400.0
    else:
        raw_age = item.get("age_days")
        if (
            not isinstance(raw_age, bool)
            and isinstance(raw_age, (int, float))
            and math.isfinite(raw_age)
        ):
            age_days = float(raw_age)
    return age_days is not None and age_days > limit_days


def ingest_instagram_reel_urls(
    db,
    urls: list[str],
    *,
    run_id: int | None = None,
    max_age_days: int | None = DEFAULT_MAX_AGE_DAYS,
    now_ts: int | None = None,
    author_followers_map: dict[str, int] | None = None,
    fetcher=None,
) -> dict:
    """Deduplicate, fetch, recency-filter, and persist public Instagram Reel URLs."""
    limit_days = _validate_max_age_days(max_age_days)
    ref_ts = float(now() if now_ts is None else now_ts)
    fetch_fn = fetcher if fetcher is not None else fetch_instagram_reel_url
    accepts_followers_kw = _fetcher_accepts_author_followers(fetch_fn)
    exact_fmap, handle_fmap = _build_followers_lookup(author_followers_map)

    deduped_urls: list[tuple[str, str | None]] = []
    seen_keys: set[tuple[str, str]] = set()
    for raw_url in (urls or []):
        if not isinstance(raw_url, str):
            continue
        clean = raw_url.strip()
        if not clean:
            continue
        sc = extract_shortcode(clean)
        dedup_key = ("sc", sc) if sc else ("url", clean)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        deduped_urls.append((clean, sc))

    ingested_items: list[dict] = []
    seen_item_ids: set[str] = set()
    rejected_stale = 0
    failed = 0

    for clean_url, sc in deduped_urls:
        pre_followers = exact_fmap.get(clean_url)
        if pre_followers is None and sc:
            pre_followers = exact_fmap.get(sc)

        try:
            if accepts_followers_kw and pre_followers is not None:
                fetched = fetch_fn(clean_url, author_followers=pre_followers)
            else:
                fetched = fetch_fn(clean_url)
        except Exception:
            failed += 1
            continue

        if not isinstance(fetched, dict) or not fetched.get("id"):
            failed += 1
            continue

        item = dict(fetched)
        if item.get("author_followers") is None:
            resolved_f = pre_followers
            if resolved_f is None:
                author_key = str(item.get("author") or "").strip().lstrip("@").lower()
                if author_key:
                    resolved_f = handle_fmap.get(author_key)
            if resolved_f is not None:
                item["author_followers"] = resolved_f

        if limit_days is not None and _is_stale(item, limit_days=limit_days, ref_ts=ref_ts):
            rejected_stale += 1
            continue

        item_id = str(item["id"])
        if item_id in seen_item_ids:
            continue
        seen_item_ids.add(item_id)

        if db is not None:
            D.upsert_item(db, run_id, item)
        ingested_items.append(item)

    if db is not None:
        db.commit()

    return {
        "ingested": len(ingested_items),
        "rejected_stale": rejected_stale,
        "failed": failed,
        "items": ingested_items,
    }
