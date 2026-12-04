import hashlib, json, os, re, subprocess, time, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def now():
    return int(time.time())


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def h(s, n=12):
    return hashlib.sha1(s.encode("utf8")).hexdigest()[:n]


def http(url, timeout=25, headers=None, data=None, retries=2):
    """GET or POST. Returns (status, bytes). Never raises on an HTTP status."""
    hd = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
    hd.update(headers or {})
    last = (0, b"")
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=hd)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            last = (e.code, e.read()[:2000])
            if e.code not in (429, 500, 502, 503, 504):
                return last
        except Exception as e:  # network error, timeout
            last = (0, str(e).encode())
        time.sleep(2 + 3 * attempt)
    return last


def http_json(url, **kw):
    st, body = http(url, **kw)
    if st != 200:
        raise RuntimeError(f"HTTP {st} for {url[:90]}")
    return json.loads(body)


def ytdlp_json(args, timeout=120):
    """Run yt-dlp with -J and return the parsed JSON, or raise."""
    cmd = ["yt-dlp", "--no-update", "--no-warnings", "-J"] + args
    p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if p.returncode != 0 or not p.stdout.strip():
        raise RuntimeError((p.stderr.decode("utf8", "replace").strip().splitlines() or ["yt-dlp failed"])[-1][:200])
    return json.loads(p.stdout)


def norm(s):
    """Lower case, one space between words, plain quotes. For quote checks."""
    s = (s or "").lower()
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip()


def load_json(path, default=None):
    try:
        with open(path, encoding="utf8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


SOCIAL_DEFAULTS = {"enabled": True, "instagram_hashtags_per_app": 2, "tiktok_hashtags_per_app": 1, "limit": 15, "max_usd_per_run": 2.0}
LOCAL_CONFIG = os.path.join(ROOT, "config", "apps.local.json")  # imported apps and the on/off list; not in git


def config():
    """config/apps.json, plus the apps this computer imported (config/apps.local.json). A hand-written profile wins."""
    cfg = dict(load_json(os.path.join(ROOT, "config", "apps.json")) or {})
    local = load_json(LOCAL_CONFIG, {}) or {}
    cfg["apps"] = {**(local.get("apps") or {}), **(cfg.get("apps") or {})}
    cfg["enabled"] = local.get("enabled")
    cfg["social"] = {**SOCIAL_DEFAULTS, **(cfg.get("social") or {}), **(local.get("social") or {})}
    return cfg


ACTIVE = None  # the slugs of the apps this run researches; set by the collect stage


def active_config():
    """config() with only the apps of this run, for the collectors."""
    cfg = config()
    if ACTIVE is not None:
        cfg["apps"] = {s: p for s, p in cfg["apps"].items() if s in ACTIVE}
    return cfg
