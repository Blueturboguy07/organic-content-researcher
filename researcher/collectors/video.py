"""Stage 2, short-form video. YouTube Shorts, TikTok accounts, Instagram seed reels. No LLM.

All numbers come from the platform page through yt-dlp. Nothing is written to disk.
"""
import json, os, re, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from ..util import ROOT, load_json, log, now, ytdlp_json, http

MAX_SHORT = 185  # seconds


def _cfg():
    return load_json(os.path.join(ROOT, "config", "apps.json"))


def _hashtag_lists(per_list=30):
    """Hashtag Shorts pages for each app profile. They give video ids and rounded views."""
    jobs = [(slug, tag) for slug, p in _cfg()["apps"].items() for tag in p.get("youtube_hashtags", [])]

    def one(job):
        slug, tag = job
        try:
            d = ytdlp_json(["--flat-playlist", "--playlist-end", str(per_list),
                            f"https://www.youtube.com/hashtag/{urllib.parse.quote(tag)}/shorts"], timeout=90)
            return slug, tag, [(e["id"], e.get("view_count") or 0) for e in d.get("entries") or [] if e.get("id")], None
        except Exception as ex:
            return slug, tag, [], str(ex)

    found, fails = {}, []
    with ThreadPoolExecutor(5) as ex:
        for slug, tag, vids, err in ex.map(one, jobs):
            if err or not vids:
                fails.append(f"#{tag}: {err or 'no videos'}")
            for vid, views in vids:
                f = found.setdefault(vid, {"views": views, "niches": set(), "tags": set()})
                f["niches"].add(slug)
                f["tags"].add("#" + tag)
    return found, fails


def _search_channels(per_query=6):
    """Channels of this month's short videos for each niche query. Search finds on-niche creators."""
    jobs = [(slug, q) for slug, p in _cfg()["apps"].items() for q in p.get("youtube_queries", [])]

    def one(job):
        slug, q = job
        try:  # sp=EgYIBBABGAE: uploaded this month, type video, under 4 minutes
            d = ytdlp_json(["--flat-playlist", "--playlist-end", "30", "https://www.youtube.com/results?search_query="
                            + urllib.parse.quote_plus(q) + "&sp=EgYIBBABGAE%3D"], timeout=90)
            es = [e for e in d.get("entries") or [] if e.get("channel_id") and (e.get("duration") or 0) <= MAX_SHORT]
            es.sort(key=lambda e: -(e.get("view_count") or 0))
            return slug, q, es, None
        except Exception as ex:
            return slug, q, [], str(ex)

    out, fails = {}, []
    with ThreadPoolExecutor(4) as ex:
        for slug, q, es, err in ex.map(one, jobs):
            if err:
                fails.append(f"search {q}: {err}")
            n = 0
            for e in es:
                url = "https://www.youtube.com/channel/" + e["channel_id"]
                c = out.setdefault(url, {"niches": set(), "tags": set()})
                if slug not in c["niches"]:
                    n += 1
                c["niches"].add(slug)
                c["tags"].add("search: " + q)
                if n >= per_query:
                    break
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
    return url


def _channel_videos(channel_url):
    """Latest Shorts of one channel (ids, views, followers) joined with the channel feed (exact time, views, likes)."""
    import xml.etree.ElementTree as ET
    d = ytdlp_json(["--flat-playlist", "--playlist-end", "30", channel_url.rstrip("/") + "/shorts"], timeout=90)
    entries = [e for e in d.get("entries") or [] if e.get("id")]
    cid = d.get("channel_id")
    if not entries or not cid:
        raise RuntimeError("no Shorts on the channel")
    st, body = http("https://www.youtube.com/feeds/videos.xml?channel_id=" + cid, retries=1, timeout=20)
    if st != 200:
        raise RuntimeError(f"channel feed HTTP {st}")
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
          "m": "http://search.yahoo.com/mrss/"}
    feed = {}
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
        feed[vid] = {"published_at": ts, "views": int(stats.get("views")) if stats is not None else None,
                     "likes": int(stars.get("count")) if stars is not None else None,
                     "text": (g.findtext("m:description", "", ns) if g is not None else "")[:1500]}
    views = [e.get("view_count") for e in entries if e.get("view_count") is not None]
    import statistics
    return {"channel": d.get("channel") or "", "channel_id": cid, "followers": d.get("channel_follower_count"),
            "median": statistics.median(views) if views else None, "count": len(views), "entries": entries, "feed": feed}


def youtube(db, channels_per_niche=8):
    """Find active channels through hashtag Shorts pages, then read each channel's latest Shorts.

    Only public list pages, the oEmbed endpoint and the channel feed are used. No video page is opened.
    """
    found, fails = _hashtag_lists()
    cfg = _cfg()
    channels = {}  # url -> {niches, tags}
    for slug, p in cfg["apps"].items():
        for hnd in p.get("youtube_channels", []):
            channels.setdefault("https://www.youtube.com/@" + hnd.lstrip("@"), {"niches": set(), "tags": set()})["niches"].add(slug)
        ranked = sorted(((v, f) for v, f in found.items() if slug in f["niches"]), key=lambda x: -x[1]["views"])
        n = 0
        for vid, f in ranked[:40]:
            if n >= channels_per_niche:
                break
            url = _channel_of(db, vid)
            if not url:
                continue
            c = channels.setdefault(url, {"niches": set(), "tags": set()})
            if slug not in c["niches"]:
                n += 1
            c["niches"].add(slug)
            c["tags"] |= f["tags"]
    db.commit()
    by_search, sfails = _search_channels()
    fails += sfails
    for url, meta in by_search.items():
        c = channels.setdefault(url, {"niches": set(), "tags": set()})
        c["niches"] |= meta["niches"]
        c["tags"] |= meta["tags"]

    def one(url):
        try:
            return url, _channel_videos(url), None
        except Exception as ex:
            return url, None, str(ex)

    out = []
    with ThreadPoolExecutor(4) as ex:
        for url, ch, err in ex.map(one, sorted(channels)):
            if err:
                fails.append(f"{url.rsplit('/', 1)[-1]}: {err}")
                continue
            meta = channels[url]
            for e in ch["entries"]:
                f = ch["feed"].get(e["id"])
                if not f or not f["published_at"]:
                    continue  # no exact upload time: not used
                vid = e["id"]
                out.append({"id": "yt:" + vid, "kind": "video", "platform": "youtube",
                            "url": "https://www.youtube.com/shorts/" + vid, "title": e.get("title") or "",
                            "text": f["text"], "author": ch["channel"], "author_followers": ch["followers"],
                            "published_at": f["published_at"], "duration": e.get("duration"), "enriched_at": now(),
                            "extra": {"thumb": f"https://i.ytimg.com/vi/{vid}/hq720.jpg", "channel_url": url,
                                      "channel_median": ch["median"], "channel_count": ch["count"],
                                      "found_by": ", ".join(sorted(meta["tags"])) or "channel list"},
                            "niches": sorted(meta["niches"]),
                            "metrics": {"views": f["views"] if f["views"] is not None else e.get("view_count"),
                                        "likes": f["likes"]}})
    if not out:
        raise RuntimeError("YouTube returned no dated Shorts: " + "; ".join(fails[:3]))
    return out, fails


def tiktok(per_account=20):
    """Latest videos of each account on the watch list. TikTok gives full numbers in the list."""
    accounts = {}
    for slug, p in _cfg()["apps"].items():
        for a in p.get("tiktok_accounts", []):
            accounts.setdefault(a, set()).add(slug)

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
    if seeds and not out:
        raise RuntimeError("no seed reel could be fetched: " + "; ".join(fails[:2]))
    return out, fails
