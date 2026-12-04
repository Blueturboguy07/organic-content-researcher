"""The publik account of the person who runs this: the key, their publik apps and their GitHub repos.
The LLM writes search words for an imported app from its real README. It writes no content for the page."""
import json, os, re, urllib.parse
from . import publik
from .util import LOCAL_CONFIG, ROOT, config, http, http_json, load_json, log, now

LEGACY_KEY = os.path.expanduser("~/.config/publik/api-key")
API = publik.DEFAULT_BASE_URL


def publik_key():
    """PUBLIK_API_KEY, else the key of Sign in with publik on this computer, else a key file from before the sign-in."""
    k = os.environ.get("PUBLIK_API_KEY") or (publik.read_credential() or {}).get("key")
    if not k:
        try:
            k = open(LEGACY_KEY).read().strip()
        except OSError:
            k = None
    return k or None


def own_key():
    """True when a key was given by hand. Then a run does not stop at the sign-in."""
    return bool(os.environ.get("LLM_API_KEY") or os.environ.get("PUBLIK_API_KEY") or os.path.exists(LEGACY_KEY))


def gate():
    """Start of every command that spends: Sign in with publik, unless the person gave a key of their own."""
    if os.environ.get("PUBLIK_SELF_TEST") or not own_key():
        publik.ensure_signed_in()  # terminal: opens the browser and waits
    elif publik.read_credential():
        publik.start_telemetry()


def sign_in_state():
    """For the setup page. Never raises."""
    out = {"signed_in": False, "handle": None, "embed_url": None, "own_key": own_key(), "error": None}
    try:
        c = publik.read_credential() or publik.provision()
        status, w, message = publik.read_wallet(c["key"])
        if status == 401:
            publik._write_credential(None)
            c = publik.provision()
            status, w, message = publik.read_wallet(c["key"])
        if not w:
            out["error"] = message or f"publik answered {status}"
            return out
        out["signed_in"] = w["claim_state"] == "claimed"
        out["handle"] = (w.get("account") or {}).get("handle")
        out["embed_url"] = w.get("embed_url") or c.get("embed_url")
        if out["signed_in"]:
            publik.set_choice("publik")
            publik.start_telemetry()
    except (OSError, RuntimeError) as e:
        out["error"] = str(e) if isinstance(e, RuntimeError) else "publik is not reachable. Check your connection."
    return out


def sources():
    """GET /account/sources: {apps, github} of the signed-in account, or {error}."""
    key = publik_key()
    if not key:
        return {"error": "Sign in with publik first."}
    try:
        status, body = publik._http("GET", f"{API}/account/sources", key=key, timeout=40)
    except OSError:
        return {"error": "publik is not reachable."}
    if status != 200:
        return {"error": (body.get("error") or {}).get("message") or f"publik answered {status}"}
    return body


# ---------- the local list of imported apps ----------
def _local():
    return load_json(LOCAL_CONFIG, {}) or {}


def _save(local):
    os.makedirs(os.path.dirname(LOCAL_CONFIG), exist_ok=True)
    with open(LOCAL_CONFIG + ".tmp", "w") as f:
        json.dump(local, f, indent=1, ensure_ascii=False)
    os.replace(LOCAL_CONFIG + ".tmp", LOCAL_CONFIG)


def set_enabled(slug, on):
    """Turn one app on or off for the next runs. The first change writes the full list. An imported app gets its
    search words when it is first turned on."""
    from . import db as D
    from .collectors import apps as A
    local, cfg = _local(), config()
    if slug not in cfg["apps"]:
        raise ValueError("No such app.")
    if local.get("enabled") is None:
        try:
            local["enabled"] = [r["slug"] for r in A.evaluated_apps(D.connect())]
        except Exception:
            local["enabled"] = [s for s, p in cfg["apps"].items() if p.get("focus")]
    cur = [s for s in local["enabled"] if s in cfg["apps"] and s != slug]
    if on:
        if len(cur) >= A.HARD_CAP:
            raise ValueError(f"A run researches {A.HARD_CAP} apps at most. Turn one off first.")
        p = cfg["apps"][slug]
        if p.get("pending"):
            prof = make_profile(p.get("label") or slug, p.get("tagline") or "", _readme(p["repo"]) if p.get("repo") else "")
            local["apps"][slug] = {**{k: v for k, v in p.items() if k != "pending"}, **prof}
        cur.append(slug)
    local["enabled"] = cur
    _save(local)


def remove(slug):
    local = _local()
    if slug not in (local.get("apps") or {}):
        raise ValueError("Only an imported app can be removed.")
    del local["apps"][slug]
    if local.get("enabled") is not None:
        local["enabled"] = [s for s in local["enabled"] if s != slug]
    _save(local)


# ---------- a profile from real text ----------
PROFILE_PROMPT = """You prepare search words for a short-video researcher. Below is the real description of one software product.
Use only what the text says. Do not invent features.

Name: {name}
One line: {line}
{extra}
README (start):
<<<{readme}>>>

Reply with one JSON object and nothing else:
{{
 "audience": "one sentence: who uses this product",
 "what": "one or two sentences: what the product does, in plain words",
 "hashtags": ["8 hashtags, without #, that this audience watches on TikTok, Instagram Reels and YouTube Shorts; lower case, letters and digits only; the niche, not the product name"],
 "search_queries": ["5 short video search queries of this niche"],
 "news_queries": ["3 news search queries of this niche"]
}}"""
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")


def repo_name(text):
    """owner/repo from a name or a github.com link, or None."""
    t = re.sub(r"^https?://(www\.)?github\.com/", "", (text or "").strip()).removesuffix(".git").strip("/")
    t = "/".join(t.split("/")[:2])
    return t if REPO.match(t) else None


def _github(path, raw=False):
    st, body = http("https://api.github.com" + path, timeout=20, retries=1, headers={
        "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json", "User-Agent": "organic-content-researcher"})
    return st, body


def _readme(full):
    st, body = _github(f"/repos/{full}/readme", raw=True)
    return body.decode("utf-8", "replace")[:6000] if st == 200 else ""


def make_profile(name, line, readme, extra=""):
    from . import llm
    if not (line or "").strip() and len(readme.strip()) < 80:
        raise ValueError("This project has no description and no README. There is nothing real to make search words from.")
    d = llm.parse_json(llm.chat("profile", PROFILE_PROMPT.format(name=name, line=line or "(none)", extra=extra, readme=readme or "(none)"), max_tokens=700))
    if not isinstance(d, dict):
        raise ValueError("The model gave no profile. Try again.")
    tags = []
    for t in d.get("hashtags") or []:
        t = re.sub(r"[^a-z0-9]", "", str(t).lower())
        if 3 <= len(t) <= 40 and t not in tags:
            tags.append(t)
    clean = lambda xs, n: [re.sub(r"\s+", " ", str(x)).strip()[:80] for x in (xs or []) if str(x).strip()][:n]
    if len(tags) < 2:
        raise ValueError("The model gave no usable hashtags. Try again.")
    return {"label": name[:40], "audience": str(d.get("audience") or "")[:240], "what": str(d.get("what") or line or "")[:400],
            "youtube_hashtags": tags[:8], "youtube_queries": clean(d.get("search_queries"), 5), "tiktok_accounts": [],
            "news_queries": clean(d.get("news_queries"), 3), "generated": True, "imported_at": now()}


def import_repo(text):
    """Add one public GitHub repo as an app to research. Returns its slug."""
    full = repo_name(text)
    if not full:
        raise ValueError("Give a repo as owner/name or a github.com link.")
    st, body = _github(f"/repos/{full}")
    if st == 404:
        raise ValueError("GitHub has no public repo with this name.")
    if st != 200:
        raise ValueError(f"GitHub answered {st}. Try again in some minutes.")
    r = json.loads(body)
    slug = "gh-" + re.sub(r"[^a-z0-9]+", "-", r["full_name"].lower()).strip("-")
    prof = make_profile(r.get("name") or full, r.get("description") or "", _readme(r["full_name"]),
                        "Topics: " + ", ".join(r.get("topics") or []) if r.get("topics") else "")
    prof.update({"source": "github", "repo": r["full_name"], "url": r.get("html_url"), "tagline": r.get("description"),
                 "stars": r.get("stargazers_count") or 0})
    local = _local()
    local.setdefault("apps", {})[slug] = prof
    _save(local)
    try:
        set_enabled(slug, True)
    except ValueError:
        pass  # the list is full: the app is imported and off
    return slug


def sync_publik_apps(src=None):
    """List every publik listing of the signed-in account. A new one is turned on while fewer than
    max_evaluated_apps are on; the others wait in the list, off. Returns (new slugs, problems)."""
    src = src or sources()
    cfg, local, new, fails = config(), _local(), [], []
    for a in src.get("apps") or []:
        slug = a.get("slug")
        if not slug or slug in cfg["apps"]:
            continue
        local.setdefault("apps", {})[slug] = {"label": (a.get("name") or slug)[:40], "tagline": a.get("oneLiner") or "", "source": "publik",
                                             "repo": repo_name(a.get("repoUrl") or ""), "url": "https://publikhq.com/apps/" + slug,
                                             "pending": True, "imported_at": now()}
        new.append(slug)
    if new:
        _save(local)
        on = local.get("enabled")
        room = cfg.get("max_evaluated_apps", 6) - (len(on) if on is not None else sum(1 for p in cfg["apps"].values() if not p.get("pending")))
        for s in new[:max(room, 0)]:
            try:
                set_enabled(s, True)
            except Exception as ex:
                fails.append(f"{s}: {ex}")
        log(f"publik apps listed: {len(new)}" + (f"; problems: {fails}" if fails else ""))
    return new, fails
