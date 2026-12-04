"""Link checks. A source link must open before an item goes on the page."""
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from .util import http, now

CACHE_SECONDS = 3 * 3600


def check(url):
    """Returns (ok, status). Video links are checked through the platform's public embed endpoint."""
    if "youtube.com/" in url:
        st, _ = http("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe=""), timeout=15, retries=1)
        return st == 200, st
    if "tiktok.com/" in url:
        st, _ = http("https://www.tiktok.com/oembed?url=" + urllib.parse.quote(url, safe=""), timeout=15, retries=1)
        return st == 200, st
    st, body = http(url, timeout=20, retries=1)
    return 200 <= st < 400 and len(body) > 200, st


def check_many(db, urls, fresh=False):
    """url -> ok. Uses a short cache unless fresh is set."""
    urls = list(dict.fromkeys(u for u in urls if u))
    out, todo = {}, []
    for u in urls:
        r = None if fresh else db.execute("SELECT ok, checked_at FROM link_checks WHERE url=?", (u,)).fetchone()
        if r and now() - r["checked_at"] < CACHE_SECONDS:
            out[u] = bool(r["ok"])
        else:
            todo.append(u)
    with ThreadPoolExecutor(10) as ex:
        for u, (ok, st) in zip(todo, ex.map(check, todo)):
            out[u] = ok
            db.execute("INSERT OR REPLACE INTO link_checks VALUES(?,?,?,?)", (u, int(ok), st, now()))
    db.commit()
    return out
