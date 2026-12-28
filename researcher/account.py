"""The publik account of the person who runs this: the key, their publik apps and their GitHub repos.
The LLM writes search words for an imported app from its real README. It writes no content for the page."""
import json, os, re, urllib.parse
from . import publik
from .util import LOCAL_CONFIG, ROOT, config, http, http_json, load_json, log, now

_DEFAULT_LEGACY_KEY = os.path.expanduser("~/.config/publik/api-key")
LEGACY_KEY = _DEFAULT_LEGACY_KEY
API = publik.DEFAULT_BASE_URL


def _legacy_key():
    if LEGACY_KEY != _DEFAULT_LEGACY_KEY:
        path = LEGACY_KEY
    elif os.environ.get("HOME"):
        path = os.path.join(os.environ["HOME"], ".config", "publik", "api-key")
    else:
        return None
    try:
        return open(path).read().strip() or None
    except OSError:
        return None


def publik_key():
    """PUBLIK_API_KEY, else the key of Sign in with publik on this computer, else a key file from before the sign-in."""
    for raw in (os.environ.get("PUBLIK_API_KEY"), (publik.read_credential() or {}).get("key")):
        k = raw.strip() if isinstance(raw, str) else ""
        if k:
            return k
    return _legacy_key()


def own_key():
    """True when a key was given by hand. Then a run does not stop at the sign-in."""
    return bool(
        (os.environ.get("LLM_API_KEY") or "").strip()
        or (os.environ.get("LLM_COMMAND") or "").strip()
        or (os.environ.get("PUBLIK_API_KEY") or "").strip()
        or _legacy_key()
    )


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

NICHE_PROFILE_PROMPT = """You prepare search words for a short-video researcher studying a content niche.
Use only what the niche description says. Put the most specific niche, tool, or subtopic terms FIRST so specific videos are searched before broad umbrella tags.

Niche: {name}
Details: {line}
{extra}

Reply with one JSON object and nothing else:
{{
 "audience": "one sentence: who watches videos in this niche",
 "what": "one or two sentences: what videos in this niche teach or show, in plain words",
 "hashtags": ["8 concise 1-to-2 word hashtags (3-20 chars each, no spaces, without #), ordered from MOST SPECIFIC niche/tool/topic tags first (like claudecode, cursorai, b2bsaas, skincareroutine) to broader niche tags last; lower case, letters and digits only"],
 "search_queries": ["5 specific short-video search queries people type on YouTube Shorts, TikTok and Reels for this exact niche"],
 "news_queries": ["3 discussion search queries for Reddit and Hacker News in this niche"]
}}"""
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")

_HASHTAG_FILLER = frozenset({
    "honest", "actually", "how", "to", "get", "for", "the", "and", "with",
    "that", "from", "your", "best", "real", "product",
    "a", "an", "of", "in", "on", "at", "by", "is", "are", "was", "were",
    "be", "been", "it", "its", "my", "our", "you", "we", "they", "he", "she",
    "this", "these", "those", "about", "into", "over", "under", "just",
    "very", "really", "true", "paying", "using", "use", "make", "making",
    "doing", "things", "video", "videos", "short", "shorts", "reel", "reels",
    "clip", "clips", "watch", "content", "niche", "new", "top", "good",
    "great", "amazing", "ultimate", "simple", "easy", "fast", "quick",
    "daily", "every", "all", "more", "most", "can", "will", "should",
    "would", "could", "why", "what", "when", "where", "who", "without",
    "vs", "via", "or", "but", "not", "no", "so", "if", "as", "up", "out",
    "off",
})
_HASHTAG_SPLITTERS = frozenset({
    "for", "of", "with", "in", "on", "to", "from", "and", "or", "about",
    "that", "by", "via", "vs", "without", "into",
})
_SHORT_DOMAIN_TOKENS = frozenset({
    "ai", "ui", "ux", "vr", "ar", "pr", "hr", "it", "3d", "2d", "ig", "yt", "tt",
})
_SUFFIX_MODIFIERS = frozenset({
    "review", "routine", "demo", "tips", "guide", "hacks", "setup", "tools",
    "tutorial", "blueprint",
})
_WEAK_STANDALONE = frozenset({
    "first", "demo", "review", "guide", "tips", "hacks", "setup",
})
_DOMAIN_EXPANSIONS = {
    "ai": "aitools",
    "saas": "startup",
}


def _synthesize_hashtags_from_label(label: str, *, max_tags: int = 8, max_len: int = 20) -> list[str]:
    """Extract crisp 1-word and 2-word root hashtags (3..20 chars) from a phrase."""
    if not isinstance(label, str) or not label.strip():
        return []
    raw_tokens = re.findall(r"[a-z0-9]+", label.lower())
    chunks: list[list[str]] = []
    cur: list[str] = []
    for tok in raw_tokens:
        if tok in _HASHTAG_SPLITTERS:
            if cur:
                chunks.append(cur)
                cur = []
            continue
        if tok in _HASHTAG_FILLER:
            continue
        if not any(ch.isalpha() for ch in tok):
            continue
        if len(tok) >= 3 or tok in _SHORT_DOMAIN_TOKENS:
            cur.append(tok)
    if cur:
        chunks.append(cur)

    all_tokens = [tok for ch in chunks for tok in ch]
    if not all_tokens:
        return []

    candidates: list[str] = []
    seen: set[str] = set()

    def _add(tag: str) -> bool:
        if 3 <= len(tag) <= max_len and tag not in seen and any(ch.isalpha() for ch in tag):
            seen.add(tag)
            candidates.append(tag)
            return True
        return False

    # 1. Adjacent 2-word pairs within each phrase chunk
    for ch in chunks:
        for i in range(len(ch) - 1):
            a, b = ch[i], ch[i + 1]
            if a == b or a in _SUFFIX_MODIFIERS or b == "demo":
                continue
            _add(a + b)

    # 2. High-signal 1-word core roots (3..20 chars)
    cores = [t for t in all_tokens if t not in _SUFFIX_MODIFIERS and t not in _WEAK_STANDALONE]
    mods = [t for t in all_tokens if t in _SUFFIX_MODIFIERS]
    for tok in cores:
        if len(tok) >= 3:
            _add(tok)

    # 3. High-signal domain expansions (e.g. ai -> aitools, saas -> startup)
    for tok in all_tokens:
        exp = _DOMAIN_EXPANSIONS.get(tok)
        if exp:
            _add(exp)

    # 4. High-signal core + suffix-modifier pairs (e.g. skincare+review, acne+routine)
    for core in cores:
        for mod in mods:
            if core != mod:
                _add(core + mod)

    # 5. Remaining non-weak 1-word tokens (e.g. routine)
    for tok in all_tokens:
        if len(tok) >= 3 and tok not in _WEAK_STANDALONE:
            _add(tok)

    return candidates[:max_tags]


def clean_social_hashtags(tags, label="", *, max_tags: int = 8, preserve_long: bool = False) -> list[str]:
    """Normalize social hashtags to lowercase alphanumeric, dropping concatenated junk (>22 chars).

    Synthesized fallback tags from `label` are strictly 3..20 chars (1-2 word roots with filler
    words removed). Caller-provided `tags` are kept at 3..22 chars (dropping >22 chars unless
    `preserve_long=True`).
    """
    out: list[str] = []
    seen: set[str] = set()
    dropped_phrases: list[str] = []
    input_max_len = 40 if preserve_long else 22

    raw_list = list(tags) if isinstance(tags, (list, tuple, set)) else ([] if tags is None else [tags])
    for raw in raw_list:
        if not isinstance(raw, str):
            continue
        stripped = raw.strip().lstrip("#").strip()
        if not stripped:
            continue
        norm = re.sub(r"[^a-z0-9]", "", stripped.lower())
        if not norm or not any(ch.isalpha() for ch in norm):
            continue
        if len(norm) < 3 or len(norm) > input_max_len:
            if len(norm) > input_max_len and re.search(r"[^a-z0-9]", stripped.lower()):
                dropped_phrases.append(stripped)
            continue
        if norm not in seen:
            seen.add(norm)
            out.append(norm)
            if len(out) >= max_tags:
                return out

    # Synthesize fallback/supplemental crisp hashtags (3..20 chars) from label
    if len(out) < 4:
        phrase_parts = [p for p in ([label] + dropped_phrases) if isinstance(p, str) and p.strip()]
        combined_label = " ".join(phrase_parts)
        for cand in _synthesize_hashtags_from_label(combined_label, max_tags=max_tags, max_len=20):
            if cand not in seen:
                seen.add(cand)
                out.append(cand)
                if len(out) >= max_tags:
                    break

    return out[:max_tags]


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
    if readme.strip():
        prompt = PROFILE_PROMPT.format(name=name, line=line or "(none)", extra=extra, readme=readme)
    else:
        prompt = NICHE_PROFILE_PROMPT.format(name=name, line=line or "(none)", extra=extra)
    d = llm.parse_json(llm.chat("profile", prompt, max_tokens=700))
    if not isinstance(d, dict):
        raise ValueError("The model gave no profile. Try again.")
    label_hint = " ".join(p for p in (str(name or "").strip(), str(line or "").strip()) if p)
    raw_tags = d.get("hashtags") if isinstance(d.get("hashtags"), list) else []
    tags = clean_social_hashtags(raw_tags, label=label_hint, max_tags=8)
    clean = lambda xs, n: [re.sub(r"\s+", " ", str(x)).strip()[:80] for x in (xs if isinstance(xs, list) else []) if str(x).strip()][:n]
    if len(tags) < 2:
        raise ValueError("The model gave no usable hashtags. Try again.")
    return {"label": name[:40], "audience": str(d.get("audience") or "")[:240], "what": str(d.get("what") or line or "")[:400],
            "youtube_hashtags": tags[:8], "social_hashtags": tags[:8], "youtube_queries": clean(d.get("search_queries"), 5),
            "tiktok_accounts": [], "news_queries": clean(d.get("news_queries"), 3), "generated": True, "imported_at": now()}


_PUBLIK_ORIGIN = "https://publikhq.com"
_FEED_LOGOS = {"at": 0.0, "map": {}}


def normalize_logo_url(url):
    """Return a safe http(s) logo URL (resolving /path against publikhq.com), or None."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    if not u:
        return None
    if u.startswith("/") and not u.startswith("//"):
        u = _PUBLIK_ORIGIN + u
    if u.startswith(("https://", "http://")):
        return u
    return None


def github_owner_avatar(repo):
    """Avatar URL for a GitHub owner/repo string, or None."""
    full = repo_name(repo or "")
    if not full:
        return None
    owner = full.split("/", 1)[0]
    return f"https://github.com/{urllib.parse.quote(owner)}.png?size=64"


def feed_logo_map(fresh=False):
    """Cached slug -> logo URL map from the public publik feed. Never raises if offline."""
    cur = now()
    if not fresh and _FEED_LOGOS["map"] and cur - _FEED_LOGOS["at"] < 600:
        return dict(_FEED_LOGOS["map"])
    try:
        st, body = http(_PUBLIK_ORIGIN + "/api/feed", timeout=4, retries=0,
                        headers={"User-Agent": "organic-content-researcher"})
        if st == 200:
            data = json.loads(body)
            out = {}
            for item in data.get("items") or []:
                slug = item.get("slug")
                if not slug:
                    continue
                logo = normalize_logo_url(
                    item.get("iconUrl") or item.get("logoUrl") or item.get("heroImageUrl") or item.get("ownerAvatarUrl")
                )
                if logo:
                    out[slug] = logo
            _FEED_LOGOS.update(at=cur, map=out)
            return dict(out)
    except Exception:
        pass
    return dict(_FEED_LOGOS["map"])


def app_logo_url(slug, prof=None, *, publik_apps=None, feed_logos=None):
    """Best logo URL for an app (explicit icon > Publik listing > public feed > GitHub owner avatar)."""
    prof = prof or {}
    icon = normalize_logo_url(prof.get("icon") or prof.get("icon_url") or prof.get("logo_url"))
    if icon:
        return icon
    for a in publik_apps or []:
        if a.get("slug") == slug:
            icon = normalize_logo_url(a.get("iconUrl") or a.get("logoUrl") or a.get("heroImageUrl"))
            if icon:
                return icon
    if feed_logos and slug in feed_logos:
        icon = normalize_logo_url(feed_logos.get(slug))
        if icon:
            return icon
    if prof.get("repo"):
        return github_owner_avatar(prof.get("repo"))
    return None


def search_github_repos(query, limit=8):
    """Search public GitHub repositories by keyword, owner/repo, or github.com URL. No sign-in required."""
    q = re.sub(r"\s+", " ", (query or "").strip())
    if not q:
        return []
    limit = min(max(int(limit or 8), 1), 15)
    cfg = config()
    have = {p.get("repo", "").lower() for p in cfg.get("apps", {}).values() if p.get("repo")}
    out, seen = [], set()

    def _add(r):
        if not isinstance(r, dict):
            return
        full = str(r.get("full_name") or "").strip()
        if not full or full.lower() in seen:
            return
        seen.add(full.lower())
        owner = r.get("owner") if isinstance(r.get("owner"), dict) else {}
        out.append({
            "full_name": full,
            "html_url": r.get("html_url") or ("https://github.com/" + full),
            "description": (r.get("description") or "").strip(),
            "stars": int(r.get("stargazers_count") or 0),
            "language": r.get("language") or "",
            "icon": normalize_logo_url(owner.get("avatar_url")) or github_owner_avatar(full),
            "imported": full.lower() in have,
        })

    exact = repo_name(q)
    if exact:
        st, body = _github(f"/repos/{exact}")
        if st == 200:
            try:
                _add(json.loads(body))
            except Exception:
                pass

    search_q = exact or q
    st, body = _github(f"/search/repositories?q={urllib.parse.quote(search_q)}&sort=stars&per_page={limit}")
    if st == 200:
        try:
            for item in (json.loads(body).get("items") or []):
                _add(item)
                if len(out) >= limit:
                    break
        except Exception:
            pass
    elif not out:
        if st in (403, 429):
            raise ValueError("GitHub search rate limit reached. Type owner/name directly or try again in a minute.")
        raise ValueError(f"GitHub search answered {st}. Try again shortly.")
    return out[:limit]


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
    owner = r.get("owner") if isinstance(r.get("owner"), dict) else {}
    icon = normalize_logo_url(owner.get("avatar_url")) or github_owner_avatar(r["full_name"])
    prof.update({"source": "github", "repo": r["full_name"], "url": r.get("html_url"), "tagline": r.get("description"),
                 "stars": r.get("stargazers_count") or 0, "icon": icon})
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
    cfg, local, new, fails, dirty = config(), _local(), [], [], False
    for a in src.get("apps") or []:
        slug = a.get("slug")
        if not slug:
            continue
        icon = normalize_logo_url(a.get("iconUrl") or a.get("logoUrl") or a.get("heroImageUrl"))
        if slug in cfg["apps"]:
            if icon and slug in (local.get("apps") or {}) and not local["apps"][slug].get("icon"):
                local["apps"][slug]["icon"] = icon
                dirty = True
            continue
        entry = {"label": (a.get("name") or slug)[:40], "tagline": a.get("oneLiner") or "", "source": "publik",
                 "repo": repo_name(a.get("repoUrl") or ""), "url": "https://publikhq.com/apps/" + slug,
                 "pending": True, "imported_at": now()}
        if icon:
            entry["icon"] = icon
        local.setdefault("apps", {})[slug] = entry
        new.append(slug)
        dirty = True
    if dirty:
        _save(local)
    if new:
        on = local.get("enabled")
        room = cfg.get("max_evaluated_apps", 6) - (len(on) if on is not None else sum(1 for p in cfg["apps"].values() if not p.get("pending")))
        for s in new[:max(room, 0)]:
            try:
                set_enabled(s, True)
            except Exception as ex:
                fails.append(f"{s}: {ex}")
        log(f"publik apps listed: {len(new)}" + (f"; problems: {fails}" if fails else ""))
    return new, fails
