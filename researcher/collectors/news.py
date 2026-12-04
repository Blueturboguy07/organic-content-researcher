"""Stage 2, news. Hacker News, Google News, Google Trends, GDELT. No LLM."""
import email.utils, html, json, re, time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from ..util import h, http, http_json

GN_TOPICS = ["WORLD", "NATION", "BUSINESS", "TECHNOLOGY", "ENTERTAINMENT", "SPORTS", "SCIENCE", "HEALTH"]


def _ts(s):
    try:
        return int(email.utils.parsedate_to_datetime(s).timestamp())
    except Exception:
        return None


def hackernews(limit=60):
    ids = http_json("https://hacker-news.firebaseio.com/v0/topstories.json")[:limit]

    def one(i):
        try:
            return http_json(f"https://hacker-news.firebaseio.com/v0/item/{i}.json", retries=1)
        except Exception:
            return None
    out = []
    with ThreadPoolExecutor(12) as ex:
        for rank, d in enumerate(ex.map(one, ids)):
            if not d or d.get("type") != "story" or not d.get("title"):
                continue
            out.append({"id": f"hn:{d['id']}", "kind": "news", "platform": "hackernews",
                        "url": f"https://news.ycombinator.com/item?id={d['id']}", "title": d["title"],
                        "author": "Hacker News", "published_at": d.get("time"),
                        "extra": {"article_url": d.get("url"), "topic": "TECHNOLOGY"},
                        "metrics": {"points": d.get("score"), "comments": d.get("descendants"), "rank": rank + 1}})
    return out


def googlenews():
    out, seen = [], set()
    feeds = [("TOP", "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en")] + [
        (t, f"https://news.google.com/rss/headlines/section/topic/{t}?hl=en-US&gl=US&ceid=US:en") for t in GN_TOPICS]
    for topic, url in feeds:
        st, body = http(url)
        if st != 200:
            continue
        for rank, it in enumerate(ET.fromstring(body).iter("item")):
            if rank >= 25:
                break
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            if not title or not link:
                continue
            src = it.findtext("source") or ""
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            related = len(re.findall(r"<li>", it.findtext("description") or ""))
            iid = "gn:" + h(title)
            if iid in seen:
                continue
            seen.add(iid)
            out.append({"id": iid, "kind": "news", "platform": "googlenews", "url": link, "title": html.unescape(title),
                        "author": src, "published_at": _ts(it.findtext("pubDate")),
                        "extra": {"topic": topic, "related": related},
                        "metrics": {"rank": rank + 1, "points": related}})
    if not out:
        raise RuntimeError("Google News returned no items")
    return out


def _traffic(s):
    m = re.match(r"([\d,.]+)\s*([KMB]?)\+?", (s or "").strip(), re.I)
    if not m:
        return None
    n = float(m.group(1).replace(",", ""))
    return int(n * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()])


def googletrends():
    st, body = http("https://trends.google.com/trending/rss?geo=US")
    if st != 200:
        raise RuntimeError(f"HTTP {st}")
    ns = {"ht": "https://trends.google.com/trending/rss"}
    out = []
    for rank, it in enumerate(ET.fromstring(body).iter("item")):
        term = (it.findtext("title") or "").strip()
        news = [{"title": html.unescape(n.findtext("ht:news_item_title", "", ns)),
                 "url": n.findtext("ht:news_item_url", "", ns), "source": n.findtext("ht:news_item_source", "", ns)}
                for n in it.findall("ht:news_item", ns)]
        news = [n for n in news if n["url"]]
        if not term or not news:
            continue
        out.append({"id": "gt:" + h(term + time.strftime("%Y%m%d")), "kind": "news", "platform": "googletrends",
                    "url": news[0]["url"], "title": news[0]["title"] or term, "author": news[0]["source"],
                    "published_at": _ts(it.findtext("pubDate")),
                    "extra": {"search_term": term, "news": news[:4], "topic": "TRENDS"},
                    "metrics": {"views": _traffic(it.findtext("ht:approx_traffic", "", ns)), "rank": rank + 1}})
    if not out:
        raise RuntimeError("Google Trends returned no items")
    return out


def gdelt():
    url = ("https://api.gdeltproject.org/api/v2/doc/doc?query=sourcecountry:US%20sourcelang:english"
           "&mode=artlist&maxrecords=60&format=json&timespan=1d&sort=hybridrel")
    st, body = http(url, retries=0)  # GDELT allows one request each 5 seconds and refuses often
    if st != 200:
        raise RuntimeError(f"HTTP {st}")
    out = []
    for rank, a in enumerate(json.loads(body).get("articles", [])):
        if not a.get("title") or not a.get("url"):
            continue
        ts = None
        try:
            ts = int(time.mktime(time.strptime(a["seendate"], "%Y%m%dT%H%M%SZ"))) - time.timezone
        except Exception:
            pass
        out.append({"id": "gd:" + h(a["title"]), "kind": "news", "platform": "gdelt", "url": a["url"],
                    "title": a["title"].strip(), "author": a.get("domain"), "published_at": ts,
                    "extra": {"topic": "WORLD"}, "metrics": {"rank": rank + 1}})
    return out


SOURCES = {"hackernews": hackernews, "googlenews": googlenews, "googletrends": googletrends, "gdelt": gdelt}


def nichenews():
    """Google News search for the news queries in each app profile. Real articles from the last 7 days."""
    import os, urllib.parse
    from ..util import ROOT, load_json
    cfg = load_json(os.path.join(ROOT, "config", "apps.json"))
    out, seen = [], {}
    for slug, p in cfg["apps"].items():
        for q in p.get("news_queries", []):
            st, body = http("https://news.google.com/rss/search?q=" + urllib.parse.quote_plus(q + " when:7d")
                            + "&hl=en-US&gl=US&ceid=US:en")
            if st != 200:
                continue
            for rank, it in enumerate(ET.fromstring(body).iter("item")):
                if rank >= 8:
                    break
                title = (it.findtext("title") or "").strip()
                link = (it.findtext("link") or "").strip()
                src = it.findtext("source") or ""
                if src and title.endswith(" - " + src):
                    title = title[: -len(src) - 3]
                if not title or not link:
                    continue
                iid = "gn:" + h(title)
                if iid in seen:
                    seen[iid]["niches"] = sorted(set(seen[iid]["niches"]) | {slug})
                    continue
                x = {"id": iid, "kind": "news", "platform": "googlenews", "url": link, "title": html.unescape(title),
                     "author": src, "published_at": _ts(it.findtext("pubDate")),
                     "extra": {"topic": "NICHE", "query": q}, "niches": [slug], "metrics": {"rank": rank + 1}}
                seen[iid] = x
                out.append(x)
    if not out:
        raise RuntimeError("Google News search returned no items")
    return out


SOURCES["nichenews"] = nichenews
