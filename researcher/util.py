import hashlib, json, os, re, signal, subprocess, threading, time, urllib.request, urllib.error

try:
    import fcntl
except ImportError:
    fcntl = None

try:
    import msvcrt
except ImportError:
    msvcrt = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


class _RunLock:
    def __init__(self, path):
        self._path = os.path.abspath(os.fspath(path))
        self._f = None

    def _acquire(self):
        os.makedirs(os.path.dirname(self._path) or ".", exist_ok=True)
        f = open(self._path, "a+b")
        try:
            if fcntl is not None:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif msvcrt is not None:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            f.close()
            raise BlockingIOError("A run is in progress. Wait until it ends.") from None
        self._f = f
        return self

    def close(self):
        f, self._f = self._f, None
        if f is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            f.close()

    def __enter__(self):
        return self._acquire()

    def __exit__(self, *exc):
        self.close()


def run_lock(path=None):
    """Context manager for a non-blocking exclusive lock on path. Raises BlockingIOError if already held."""
    if path is None:
        path = os.path.join(ROOT, "data", "run.lock")
    return _RunLock(path)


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


def tied_output(cmd, timeout, data: bytes = b"") -> tuple[int | None, bytes]:
    """(exit code, output) of a command that never outlives this process. `cmd`: a shell line, or a list of arguments.

    The command runs in its own group. A watcher in another group waits on a pipe that only this process holds. When this
    process ends, however it ends, the pipe closes and the watcher kills the command's group, paused processes included.
    The command does not start before the watcher knows its group. What it leaves in the background is killed when it ends.
    At the time limit the group is killed and the result is (None, b""). The error output is dropped."""
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "start_new_session": True}
    watcher = subprocess.Popen(["/bin/sh", "-c", 'read g || exit 0; cat; n=0; while [ $n -lt 100 ] && kill -KILL -- "-$g"; do n=$((n+1)); sleep 0.02; done'], stdin=subprocess.PIPE, **quiet)
    gate, start = os.pipe()
    proc, out = None, []
    try:
        line = cmd if isinstance(cmd, str) else '"$@"'
        args = ["/bin/sh", "-c", f"read go <&{gate} || exit 1; exec {gate}<&-\n{line}", "sh", *([] if isinstance(cmd, str) else map(str, cmd))]
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=True, pass_fds=(gate,))
        watcher.stdin.write(b"%d\n" % proc.pid)
        watcher.stdin.flush()
        os.write(start, b"\n")

        def feed():
            try:
                proc.stdin.write(data)
                proc.stdin.close()
            except OSError:
                pass  # the command did not want all of it

        reader = threading.Thread(target=lambda: out.append(proc.stdout.read()), daemon=True)
        reader.start()
        threading.Thread(target=feed, daemon=True).start()
        code, end = None, time.monotonic() + timeout
        try:
            code = proc.wait(timeout)
        except subprocess.TimeoutExpired:
            pass
        _kill_group(proc)  # also what still holds the output open, so the reader ends
        reader.join(max(0.5, end - time.monotonic()))  # a program that left the group may still hold it: then the limit counts
        return (code, out[0]) if code is not None and out else (None, b"")
    finally:
        if proc is not None:
            _kill_group(proc)
            proc.wait()
            if out:
                proc.stdout.close()
        watcher.kill()
        watcher.wait()
        for fd in (gate, start):
            os.close(fd)
        try:
            watcher.stdin.close()
        except OSError:
            pass


def _kill_group(proc) -> None:
    """Kill the group of `proc` until it is empty. One signal is not enough: a child that is born at that moment misses it."""
    for _ in range(200):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return  # empty, or only ended processes that nobody has collected yet
        proc.poll()
        time.sleep(0.01)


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


SOCIAL_DEFAULTS = {
    "enabled": True,
    "instagram_hashtags_per_app": 2,
    "tiktok_hashtags_per_app": 1,
    "limit": 15,
    "max_usd_per_run": 2.0,
    "max_usd_total": 25.0,
    "max_usd_account": 4.85,  # the whole Apify account in one billing month, other projects included
    "search_ttl_hours": 72,
}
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
APPS_OVERRIDE = None  # optional {slug: profile} override for single-niche runs


def active_config():
    """config() with only the apps of this run, for the collectors."""
    cfg = config()
    if APPS_OVERRIDE is not None:
        cfg["apps"] = dict(APPS_OVERRIDE)
        cfg["seed_reels"] = []
        return cfg
    if ACTIVE is not None:
        cfg["apps"] = {s: p for s, p in cfg["apps"].items() if s in ACTIVE}
    return cfg


def unescape_text(s) -> str:
    """Text whose emoji arrived as literal \\uXXXX codes (some TikTok captions), made readable. A cut-off code is dropped."""
    s = str(s or "")
    if "\\u" not in s:
        return s
    s = re.sub(r"(?:\\u[0-9a-fA-F]{4})+", lambda m: m.group().encode().decode("unicode_escape"), s)
    s = s.encode("utf-16", "surrogatepass").decode("utf-16", "ignore")
    return re.sub(r"\\u[0-9a-fA-F]{0,3}$", "", s)
