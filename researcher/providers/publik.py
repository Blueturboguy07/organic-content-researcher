"""Paid Instagram and TikTok hashtag search through publik API (POST /social)."""
import calendar, http.client, time
from .. import account, llm, publik, spend
from ..util import now
from . import SearchProvider

PRICE_MICROS = {"instagram": 5000, "tiktok": 10000}


def _epoch(iso):
    try:
        return calendar.timegm(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return None


def _scrub(text, secret):
    s = str(text)
    return s.replace(secret, "[redacted]") if secret else s


class PublikProvider(SearchProvider):
    name = "publik"
    platforms = ("instagram", "tiktok")

    def __init__(self, key):
        k = key.strip() if isinstance(key, str) else ""
        if not k:
            raise ValueError("publik key is required")
        self._key = k

    def max_cost_micros(self, platform, limit) -> int:
        if platform not in PRICE_MICROS:
            raise ValueError(f"unsupported platform: {platform}")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError(f"invalid limit: {limit}")
        return limit * PRICE_MICROS[platform]

    def search(self, platform, tag, limit):
        max_micros = self.max_cost_micros(platform, limit)
        tag = str(tag or "").strip().lstrip("#").strip()
        if limit == 0:
            return [], 0
        payload = {"platform": platform, "mode": "hashtag", "query": tag, "limit": limit}
        if platform == "tiktok":
            payload["recent"] = True
        try:
            st, body = publik._http("POST", f"{account.API}/social", payload, key=self._key, timeout=260)
        except (OSError, http.client.HTTPException) as ex:
            raise RuntimeError(f"{platform} #{tag}: not reachable ({_scrub(ex, self._key)})") from None
        except ValueError as ex:
            raise RuntimeError(f"{platform} #{tag}: invalid publik JSON ({_scrub(ex, self._key)})") from None
        if st != 200:
            raw_msg = ""
            if isinstance(body, dict):
                err_obj = body.get("error")
                if isinstance(err_obj, dict):
                    val = err_obj.get("message")
                    if val is not None:
                        raw_msg = str(val)
                elif err_obj is not None:
                    raw_msg = str(err_obj)
            elif body is not None:
                raw_msg = str(body)
            msg = _scrub(raw_msg, self._key).strip()[:120]
            err = f"{platform} #{tag}: HTTP {st}" + (f" {msg}" if msg else "")
            if st in (401, 402, 403, 503):
                raise spend.NotCharged(err)
            raise RuntimeError(err)
        if not isinstance(body, dict):
            raise RuntimeError(f"{platform} #{tag}: unexpected publik response")
        if body.get("error"):
            err_obj = body.get("error")
            val = err_obj.get("message") if isinstance(err_obj, dict) else err_obj
            msg = _scrub("" if val is None else str(val), self._key).strip()[:120]
            raise RuntimeError(f"{platform} #{tag}: publik error" + (f" {msg}" if msg else ""))
        results = body.get("results")
        if not isinstance(results, list):
            raise RuntimeError(f"{platform} #{tag}: unexpected publik results")
        raw_charge = body.get("charge_micros")
        if raw_charge is None:
            charge = 0
        elif isinstance(raw_charge, int) and not isinstance(raw_charge, bool) and raw_charge >= 0:
            charge = raw_charge
        else:
            charge = max_micros
        with llm._lock:
            llm.USAGE.append(("social", "publik-social", charge, 1))
        short = "ig" if platform == "instagram" else "tt"
        t = now()
        items = []
        for r in results:
            if not isinstance(r, dict) or not r.get("id") or not r.get("url"):
                continue
            fol = None
            for fcand in (r.get("author_followers"), r.get("followers"), r.get("follower_count")):
                if isinstance(fcand, (int, float)) and not isinstance(fcand, bool) and fcand >= 0:
                    fol = int(fcand)
                    break
            items.append({
                "id": f"{short}:{r['id']}",
                "kind": "video",
                "platform": platform,
                "url": r["url"],
                "title": (r.get("caption") or "")[:120],
                "text": r.get("caption") or "",
                "author": r.get("author") or "",
                "author_followers": fol,
                "published_at": _epoch(r.get("published_at")),
                "duration": r.get("duration_seconds"),
                "fetched_at": t,
                "enriched_at": t,
                "extra": {
                    "thumb": r.get("thumbnail_url"),
                    "found_by": f"#{tag} (publik API" + (", last month by likes)" if platform == "tiktok" else ")"),
                },
                "niches": [],
                "metrics": {
                    "views": r.get("views"),
                    "likes": r.get("likes"),
                    "comments": r.get("comments"),
                    "shares": r.get("shares"),
                    "saves": r.get("saves"),
                },
            })
            if len(items) >= limit:
                break
        return items, charge
