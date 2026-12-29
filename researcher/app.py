"""The local app: a setup page (sign in, apps, GitHub repos, run) and the Hot now page. Listens on this computer only."""
import functools, http.server, json, os, re, shutil, subprocess, sys, threading, time, urllib.parse
from . import account, account_diff, bugreport, business_brief, db as D, edit_styles, niche_page, publik, recency
from .collectors import apps as A
from .util import ROOT, config, log

OUT = os.path.join(ROOT, "out")
RUN_LOG = os.path.join(ROOT, "data", "run.log")
_run = {"proc": None, "prompt": None, "mode": None}
_cache = {"at": 0, "src": None}
_lock = threading.Lock()


def _sources(fresh=False):
    if fresh or time.time() - _cache["at"] > 30 or not _cache["src"] or _cache["src"].get("error"):
        _cache.update(at=time.time(), src=account.sources())
    return _cache["src"]


def state(fresh=False):
    who = account.sign_in_state()
    src, note = {}, None
    if who["signed_in"] or who["own_key"]:
        src = _sources(fresh)
        if src.get("apps"):
            with _lock:
                new, fails = account.sync_publik_apps(src)
            if new:
                note = f"{len(new)} of your publik apps were added to the list."
            if fails:
                note = (note or "") + " Not turned on: " + "; ".join(fails)
    cfg, db = config(), D.connect()
    live = {r["slug"]: r for r in db.execute("SELECT * FROM apps")}
    feed_logos = account.feed_logo_map(fresh=fresh)
    try:
        on = set(cfg["enabled"]) if cfg.get("enabled") is not None else {r["slug"] for r in A.evaluated_apps(db)}
    except Exception:
        on = set()
    order = sorted(cfg["apps"], key=lambda s: (s not in on, -(live[s]["installs"] if s in live else 0), s))
    apps = [{"slug": s, "label": cfg["apps"][s].get("label") or s, "source": cfg["apps"][s].get("source") or "built in",
             "on": s in on, "pending": bool(cfg["apps"][s].get("pending")), "generated": bool(cfg["apps"][s].get("generated")),
             "what": cfg["apps"][s].get("what") or cfg["apps"][s].get("tagline") or "", "url": cfg["apps"][s].get("url") or (live[s]["source_url"] if s in live else None),
             "icon": account.app_logo_url(s, cfg["apps"][s], publik_apps=src.get("apps"), feed_logos=feed_logos),
             "installs": live[s]["installs"] if s in live and cfg["apps"][s].get("source") != "github" else None,
             "hashtags": (cfg["apps"][s].get("youtube_hashtags") or [])[:8]} for s in order]
    gh = src.get("github") or {}
    have = {p.get("repo", "").lower() for p in cfg["apps"].values() if p.get("repo")}
    for r in gh.get("repos") or []:
        r["imported"] = r["full_name"].lower() in have
        if not r.get("icon"):
            r["icon"] = account.github_owner_avatar(r["full_name"])
    last = db.execute("SELECT id, status, finished_at, started_at FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    p = _run["proc"]
    running = bool(p and p.poll() is None)
    s = cfg["social"]
    return {"who": who, "apps": apps, "max_apps": A.HARD_CAP, "github": gh, "sources_error": src.get("error"), "note": note,
            "run": {"running": running, "prompt": _run["prompt"] if running else None, "mode": _run["mode"] if running else None,
                    "last": dict(last) if last else None,
                    "page": os.path.exists(os.path.join(OUT, "hot-now.html"))},
            "social": {"enabled": s["enabled"], "max_usd": s["max_usd_per_run"]}, "version": publik.APP_VERSION,
            "tools_missing": [t for t in ("yt-dlp", "ffmpeg") if not shutil.which(t)]}


def start_run():
    p = _run["proc"]
    if p and p.poll() is None:
        raise ValueError("A run is in progress.")
    who = account.sign_in_state()
    if not (who["signed_in"] or who["own_key"]):
        raise ValueError("Sign in with publik first.")
    os.makedirs(os.path.dirname(RUN_LOG), exist_ok=True)
    _run["prompt"] = None
    _run["mode"] = "full"
    with open(RUN_LOG, "w") as lf:
        _run["proc"] = subprocess.Popen([sys.executable, "-u", "-m", "researcher", "run"], cwd=ROOT, stdin=subprocess.DEVNULL,
                                        stdout=lf, stderr=subprocess.STDOUT)


def start_search_more(prompt, days=None, free_only=False):
    """Run a targeted niche search for a user prompt. Uses --free-only when not signed in, so search works immediately."""
    p = _run["proc"]
    if p and p.poll() is None:
        raise ValueError("A search or run is already in progress.")
    text = re.sub(r"\s+", " ", str(prompt or "")).strip()[:240]
    if not text:
        raise ValueError("Enter a niche, topic, or product prompt to search.")
    try:
        window = int(days) if days not in (None, "") else recency.DEFAULT_MAX_AGE_DAYS
    except (TypeError, ValueError):
        raise ValueError("days must be a number.")
    if window not in recency.AGE_PRESETS:
        window = recency.DEFAULT_MAX_AGE_DAYS
    who = account.sign_in_state()
    use_free = bool(free_only) or not (who["signed_in"] or who["own_key"])
    packs_dir = os.path.join(OUT, "packs")
    os.makedirs(packs_dir, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "search"
    out_file = os.path.join(packs_dir, f"{slug}.json")
    cmd = [sys.executable, "-u", "-m", "researcher", "niche", text, "--max-age-days", str(window), "--out", out_file]
    if use_free:
        cmd.append("--free-only")
    os.makedirs(os.path.dirname(RUN_LOG), exist_ok=True)
    _run["prompt"] = text
    _run["mode"] = "free" if use_free else "full"
    with open(RUN_LOG, "w") as lf:
        _run["proc"] = subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.DEVNULL,
                                        stdout=lf, stderr=subprocess.STDOUT)
    return {"ok": True, "prompt": text, "mode": _run["mode"], "days": window, "out": os.path.relpath(out_file, OUT)}


def log_tail(n=14):
    try:
        with open(RUN_LOG, errors="replace") as f:
            return [x.rstrip()[:200] for x in f.readlines()[-n:]]
    except OSError:
        return []


class Handler(http.server.SimpleHTTPRequestHandler):
    port = 8765

    def log_message(self, *a):
        pass

    def _json(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _local(self):
        """Only a page of this server may call the API: the Host is this computer, and POST carries a header a foreign page cannot send."""
        return self.headers.get("host", "") in (f"localhost:{self.port}", f"127.0.0.1:{self.port}")

    @staticmethod
    def _window_docs(days=""):
        """(formats_doc, edit_doc) measured on one age preset. No days: the default window."""
        if not days:
            return niche_page.load_workspace(OUT)[1:]
        if days not in {str(d) for d in recency.AGE_PRESETS}:
            raise ValueError(f"days must be one of {', '.join(str(d) for d in recency.AGE_PRESETS)}")
        w = niche_page.load_windows(OUT).get(int(days))
        if w:
            return w["formats_doc"], w["edit_doc"]
        return niche_page.gate_recent([], niche_page.load_formats_from_dir(OUT), niche_page.load_edit_styles_from_dir(OUT), time.time(), int(days))[1:]

    def _edit_match(self):
        """GET /api/edit-match?footage=TYPE&seconds=90&about=TEXT&speech=0|1&k=3&days=14. All optional."""
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        get = lambda name: (qs.get(name) or [""])[0].strip()
        try:
            seconds = float(get("seconds")) if get("seconds") else None
            k = int(get("k") or 3)
        except ValueError:
            return self._json(400, {"error": "seconds and k must be numbers"})
        if get("speech") not in ("", "0", "1"):
            return self._json(400, {"error": "speech must be 0 or 1"})
        speech = None if not get("speech") else get("speech") == "1"
        try:
            _, edit_doc = self._window_docs(get("days"))
            return self._json(200, edit_styles.match(edit_doc or {}, footage=get("footage") or None, about=get("about")[:500],
                                                     seconds=seconds, has_speech=speech, now_ts=time.time(), k=min(max(k, 1), 10)))
        except ValueError as ex:
            return self._json(400, {"error": str(ex)})

    def do_GET(self):
        path = self.path.split("?")[0]
        if path.startswith("/api/") and not self._local():
            return self._json(403, {"error": "local only"})
        if path == "/" and os.path.isfile(os.path.join(OUT, "windows.json")):
            path = "/niche-research.html"  # the research is there, so it opens at once. /setup stays
        if path in ("/", "/setup"):
            raw = PAGE.encode()
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(raw)))
            self.send_header("cache-control", "no-store")
            self.end_headers()
            return self.wfile.write(raw)
        if path == "/niche-research.html":
            packs, formats_doc, edit_doc = niche_page.load_workspace(OUT)
            raw = niche_page.build_niche_html(packs, formats_doc=formats_doc, edit_doc=edit_doc,
                                              windows=niche_page.load_windows(OUT),
                                              hot_now=os.path.isfile(os.path.join(OUT, "hot-now.html"))).encode("utf-8")
            self.send_response(200)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(raw)))
            self.send_header("cache-control", "no-store")
            self.end_headers()
            return self.wfile.write(raw)
        if path in ("/api/formats", "/api/edit-styles"):
            days = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("days") or [""])[0].strip()
            try:
                formats_doc, edit_doc = self._window_docs(days)
            except ValueError as ex:
                return self._json(400, {"error": str(ex)})
        if path == "/api/formats":
            clusters = (
                (formats_doc.get("formats") or formats_doc.get("clusters") or [])
                if isinstance(formats_doc, dict)
                else []
            )
            return self._json(
                200,
                {
                    "summary": niche_page.summarize_formats(formats_doc),
                    "formats_doc": formats_doc,
                    "formats": clusters,
                },
            )
        if path == "/api/edit-styles":
            return self._json(200, edit_doc or {"schema": edit_styles.SCHEMA, "styles": [], "references": [], "footage_types": []})
        if path == "/api/edit-match":
            return self._edit_match()
        if path == "/api/account-diff":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            platform = (qs.get("platform") or [""])[0].strip()
            author = (qs.get("author") or [""])[0].strip()
            if not platform or not author:
                missing = [k for k, v in (("platform", platform), ("author", author)) if not v]
                return self._json(400, {"error": f"missing required query parameter(s): {', '.join(missing)}"})
            target_format_key = (qs.get("format") or [""])[0].strip() or None
            min_views_raw = (qs.get("min_views") or [""])[0].strip()
            min_viral_views = account_diff.DEFAULT_MIN_VIRAL_VIEWS
            if min_views_raw:
                try:
                    min_viral_views = int(min_views_raw)
                except ValueError:
                    return self._json(400, {"error": "min_views must be an integer"})
                if min_viral_views < 1:
                    return self._json(400, {"error": "min_views must be positive"})
            db = D.connect()
            try:
                result = account_diff.analyze_account_from_db(
                    db,
                    platform,
                    author,
                    target_format_key=target_format_key,
                    min_viral_views=min_viral_views,
                )
                return self._json(200, result)
            except Exception as ex:
                return self._json(500, {"error": f"{type(ex).__name__}: {ex}"})
            finally:
                db.close()
        if path == "/api/business-brief":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            raw_url = (qs.get("url") or [""])[0].strip()
            parsed_url = urllib.parse.urlsplit(raw_url)
            if (
                not raw_url.lower().startswith(("http://", "https://"))
                or parsed_url.scheme.lower() not in ("http", "https")
                or not parsed_url.netloc.strip()
            ):
                return self._json(400, {"error": "url must start with http:// or https://"})
            platform = (qs.get("platform") or ["instagram"])[0].strip() or "instagram"
            try:
                brief_doc = business_brief.extract_business_brief(raw_url)
                formats_doc = niche_page.load_formats_from_dir(OUT) or {"schema": "formats/1", "formats": []}
                matched = business_brief.match_formats_for_business(
                    brief_doc,
                    formats_doc,
                    prefer_platform=platform,
                )
                return self._json(200, matched)
            except Exception as ex:
                return self._json(500, {"error": f"{type(ex).__name__}: {ex}"})
        if path == "/api/github-search":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            q = (qs.get("q") or [""])[0].strip()
            if not q:
                return self._json(200, {"query": "", "repos": []})
            try:
                limit = int((qs.get("limit") or ["8"])[0] or 8)
            except ValueError:
                return self._json(400, {"error": "limit must be an integer"})
            try:
                return self._json(200, {"query": q, "repos": account.search_github_repos(q, limit=limit)})
            except ValueError as ex:
                return self._json(400, {"error": str(ex)})
            except Exception as ex:
                return self._json(500, {"error": f"{type(ex).__name__}: {ex}"})
        if path == "/api/niche-packs":
            packs, _, _ = niche_page.load_workspace(OUT)
            return self._json(200, {"summary": niche_page.summarize_packs(packs), "packs": packs})
        if path == "/api/state":
            try:
                return self._json(200, state("fresh=1" in self.path))
            except Exception as ex:
                return self._json(500, {"error": f"{type(ex).__name__}: {ex}"})
        if path == "/api/log":
            p = _run["proc"]
            running = bool(p and p.poll() is None)
            return self._json(200, {"running": running, "prompt": _run["prompt"] if running else None,
                                    "mode": _run["mode"] if running else None, "lines": log_tail()})
        return super().do_GET()

    def do_POST(self):
        if not self._local() or self.headers.get("x-ocr") != "1":
            return self._json(403, {"error": "local only"})
        if self.path == "/publik-report":
            n = int(self.headers.get("content-length") or 0)
            if not 0 < n <= bugreport.LIMIT:
                return self._json(413, {"ok": False, "error": "The report is too large. Remove a screenshot."})
            raw = bugreport.forward(self.rfile.read(n), self.headers.get("content-type", ""))
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            return self.wfile.write(raw)
        try:
            n = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(min(n, 4096)) or b"{}")
            path = self.path.split("?")[0]
            with _lock:
                if path == "/api/import":
                    return self._json(200, {"slug": account.import_repo(str(body.get("repo") or ""))})
                if path == "/api/toggle":
                    account.set_enabled(str(body.get("slug")), bool(body.get("on")))
                    return self._json(200, {"ok": True})
                if path == "/api/remove":
                    account.remove(str(body.get("slug")))
                    return self._json(200, {"ok": True})
                if path == "/api/run":
                    start_run()
                    return self._json(200, {"ok": True})
                if path == "/api/search-more":
                    return self._json(200, start_search_more(body.get("prompt"), days=body.get("days"), free_only=bool(body.get("free_only"))))
            return self._json(404, {"error": "not found"})
        except (ValueError, RuntimeError) as ex:
            return self._json(400, {"error": str(ex)})
        except Exception as ex:
            return self._json(500, {"error": f"{type(ex).__name__}: {ex}"})


def serve(port=8765):
    os.makedirs(OUT, exist_ok=True)
    Handler.port = port
    h = functools.partial(Handler, directory=OUT)
    print(f"Open http://localhost:{port}/   (Ctrl+C stops the server)")
    http.server.ThreadingHTTPServer(("127.0.0.1", port), h).serve_forever()


PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Organic content researcher</title><link rel="icon" href="data:,">
<style>
:root{--bg:#f6f7fb;--card:#fff;--surf2:#edf0f7;--ink:#151824;--mut:#5d647a;--line:#dfe3ec;--acc:#315cf5;--ok:#15805d;--bad:#c53642}
@media(prefers-color-scheme:dark){:root{--bg:#0a0c13;--card:#11141e;--surf2:#1a1e2e;--ink:#f3f5fc;--mut:#949cb4;--line:#222738;--acc:#a9b9ff;--ok:#4fd0a0;--bad:#ff8791}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 Figtree,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main{max-width:860px;margin:0 auto;padding:28px 18px 80px}.top-row{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-right:44px}#bug{position:absolute;top:16px;right:16px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:17px;margin:0 0 4px}
.sub{color:var(--mut);margin:0 0 20px}.card{background:var(--card);border:1px solid var(--line);padding:18px;margin:0 0 16px}
.note{color:var(--mut);font-size:13px;margin:2px 0 12px}button,.btn{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--ink);padding:6px 12px;cursor:pointer;text-decoration:none;display:inline-block}
button.pri,.btn.pri{background:var(--acc);border-color:var(--acc);color:#fff}@media(prefers-color-scheme:dark){button.pri,.btn.pri{color:#0b1020}}button:disabled{opacity:.5;cursor:default}
.row{display:flex;gap:12px;align-items:flex-start;padding:10px 0;border-top:1px solid var(--line)}.row:first-of-type{border-top:0}.grow{flex:1;min-width:0}
.row b{display:block}.row small{color:var(--mut);display:block;overflow-wrap:anywhere}.tag{font-size:11px;border:1px solid var(--line);padding:1px 8px;color:var(--mut);margin-left:6px;white-space:nowrap}
.logo{position:relative;flex:0 0 32px;width:32px;height:32px;border:1px solid var(--line);background:var(--surf2);display:grid;place-items:center;overflow:hidden;font-size:11px;font-weight:700;color:var(--ink);letter-spacing:.02em;text-transform:uppercase}
.logo img{width:100%;height:100%;object-fit:cover;display:block}.logo .fb{display:none}.logo.no-img .fb{display:grid}
.ok{color:var(--ok)}.bad{color:var(--bad)}input[type=text]{font:inherit;padding:6px 10px;border:1px solid var(--line);background:var(--bg);color:var(--ink);width:min(380px,100%)}
.inline-form{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:10px 0}
pre{background:var(--bg);border:1px solid var(--line);padding:10px;font-size:12px;overflow:auto;max-height:240px;margin:12px 0 0}
.scroll{max-height:330px;overflow:auto}#msg{position:sticky;top:8px;z-index:2}
</style><script src="https://publikhq.com/embed.js" async></script></head><body><span id="bug"></span><main>
<div class="top-row"><div><h1>Organic content researcher</h1><p class="sub">Real short-video formats and real news for your apps. Each number comes from a fetch.</p></div><a class="btn pri" href="/niche-research.html">Open research page</a></div>
<div id="msg"></div><div id="root"><div class="card">Loading…</div></div>
</main><script>
let S=null,busy='',ghQ='',ghRes=[],ghErr='',ghBusy=false;const $=s=>document.querySelector(s);
const E=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const initOf=s=>String(s||'?').replace(/^@|[^a-zA-Z0-9 ]/g,' ').trim().split(/\s+/).map(w=>w[0]).join('').slice(0,2).toUpperCase()||'AP';
function logoHtml(icon,label){const ok=icon&&/^https?:\/\//i.test(icon);return `<span class="logo${ok?'':' no-img'}">${ok?`<img src="${E(icon)}" alt="" loading="lazy" onerror="this.parentElement.classList.add('no-img');this.remove()">`:''}<span class="fb">${E(initOf(label))}</span></span>`}
function say(t,bad){$('#msg').innerHTML=t?`<div class="card ${bad?'bad':''}">${E(t)}</div>`:''}
async function api(path,body){const r=await fetch(path,body?{method:'POST',headers:{'content-type':'application/json','x-ocr':'1'},body:JSON.stringify(body)}:{});const d=await r.json().catch(()=>({error:'bad answer'}));if(!r.ok)PublikReport.note(`${path.split('?')[0]} answered HTTP ${r.status}`);if(!r.ok)throw new Error(d.error||('HTTP '+r.status));return d}
async function load(fresh){try{S=await api('/api/state'+(fresh?'?fresh=1':''));if(S.note)say(S.note);draw()}catch(e){say('This page could not read its state: '+e.message,1)}}
async function act(name,path,body,done){busy=name;draw();try{await api(path,body);say(done||'');await load(1)}catch(e){say(e.message,1)}busy='';draw()}
async function signIn(){if(!S.who.embed_url||!window.Publik){say(S.who.error||'The sign-in could not open. Reload the page.',1);return}try{await Publik.signIn({embedUrl:S.who.embed_url})}catch(e){}await load(1)}
async function searchGh(ev){if(ev)ev.preventDefault();ghQ=($('#ghq')?.value||'').trim();if(!ghQ){ghRes=[];ghErr='';draw();return}ghBusy=true;ghErr='';draw();try{const d=await api('/api/github-search?q='+encodeURIComponent(ghQ));ghRes=d.repos||[]}catch(e){ghErr=e.message;ghRes=[]}ghBusy=false;draw()}
async function searchMorePrompt(ev){if(ev)ev.preventDefault();const p=($('#prompt')?.value||'').trim();if(!p){say('Describe a topic, niche, or app to search.',1);return}await act('sm','/api/search-more',{prompt:p},'Search started for "'+p+'".')}
function searchCard(){const r=S.run;return `<h2>Search more</h2><p class="note">Describe a niche, topic, or product to fetch fresh reference videos right now (free YouTube search works even before signing in).</p>
 <form class="inline-form" onsubmit="searchMorePrompt(event)"><input type="text" id="prompt" placeholder="e.g. fitness coaching for busy dads, AI video editing">
 <button class="pri" type="submit" ${r.running||busy?'disabled':''}>${r.running&&r.prompt?'Searching…':'Search more'}</button></form>`}
function account(){const w=S.who;if(w.signed_in)return `<h2>1. Account</h2><p class="ok">You are signed in to publik${w.handle?' as @'+E(w.handle):''}.</p>`;
 return `<h2>1. Account</h2><p class="note">Sign in with publik for Instagram and TikTok search, AI breakdowns, and automatic sync of your publik apps.</p>
 <button class="pri" onclick="signIn()" ${w.embed_url?'':'disabled'}>Sign in with publik</button>${w.error?`<p class="bad">${E(w.error)}</p>`:''}
 ${w.own_key?'<p class="note">A key of your own is set on this computer. Runs use that key until you sign in.</p>':'<p class="note">To use a key of your own: set LLM_API_KEY and LLM_BASE_URL, then start the app again.</p>'}`}
function apps(){const n=S.apps.filter(a=>a.on).length;return `<h2>2. Your apps</h2><p class="note">${n} of ${S.max_apps} apps are on. Your publik apps appear here automatically. An app gets its search words from its real description when you turn it on.</p><div class="scroll">`+
 S.apps.map(a=>`<div class="row"><input type="checkbox" ${a.on?'checked':''} ${busy?'disabled':''} onchange="act('t','/api/toggle',{slug:'${E(a.slug)}',on:this.checked})" aria-label="Research ${E(a.label)}">
 ${logoHtml(a.icon,a.label)}
 <div class="grow"><b>${E(a.label)}<span class="tag">${a.source==='github'?'GitHub repo':a.source==='publik'?'your publik app':'built in'}</span>${a.installs!=null?`<span class="tag">${a.installs} installs</span>`:''}</b>
 <small>${E(a.what)}</small>${a.hashtags.length?`<small>Search words${a.generated?' (made by AI from the description)':''}: ${a.hashtags.map(h=>'#'+E(h)).join(' ')}</small>`:''}</div>
 ${a.source!=='built in'?`<button ${busy?'disabled':''} onclick="act('r','/api/remove',{slug:'${E(a.slug)}'})">Remove</button>`:''}</div>`).join('')+'</div>'}
function repoRow(r){return `<div class="row">${logoHtml(r.icon,r.full_name)}<div class="grow"><b>${E(r.full_name)}${r.language?`<span class="tag">${E(r.language)}</span>`:''}<span class="tag">${r.stars} stars</span></b><small>${E(r.description||'No description')}</small></div>
 <button ${busy||r.imported?'disabled':''} onclick="act('i','/api/import',{repo:'${E(r.full_name)}'},'The repo is in the list.')">${r.imported?'Added':busy==='i'?'…':'Add'}</button></div>`}
function github(){const g=S.github||{};let h=`<h2>3. Search or add a GitHub repo</h2><p class="note">Search public GitHub repos or paste owner/name. The app reads the public README of the repo.</p>
 <form class="inline-form" onsubmit="searchGh(event)"><input type="text" id="ghq" value="${E(ghQ)}" placeholder="Search GitHub repos (e.g. video editor) or owner/name">
 <button type="submit" ${ghBusy?'disabled':''}>${ghBusy?'Searching…':'Search GitHub'}</button></form>`;
 if(ghErr)h+=`<p class="bad">${E(ghErr)}</p>`;
 if(ghRes.length)h+=`<div class="scroll">${ghRes.map(repoRow).join('')}</div>`;
 else if(ghQ&&!ghBusy&&!ghErr)h+=`<p class="note">No public GitHub repos matched "${E(ghQ)}".</p>`;
 if(S.sources_error)h+=`<p class="note">${E(S.sources_error)}</p>`;
 else if(g.connected){h+=`<p class="ok">GitHub is connected through your publik account as @${E(g.login)}.</p>`+(g.error?'<p class="bad">GitHub did not answer. Press Refresh.</p>':'')+`<div class="scroll">`+(g.repos||[]).map(repoRow).join('')+'</div>'}
 else if(g.connect_url)h+=`<p class="note">Your publik account has no GitHub sign-in. Connect GitHub one time. Then press Refresh.</p><a class="btn pri" href="${E(g.connect_url)}" target="_blank" rel="noopener">Connect GitHub</a> <button onclick="load(1)">Refresh</button>`;
 return h+`<p class="note" style="margin-top:14px">Or add a public repo directly:</p><div class="inline-form"><input type="text" id="repo" placeholder="owner/name or a github.com link"><button ${busy?'disabled':''} onclick="act('i','/api/import',{repo:$('#repo').value},'The repo is in the list.')">Add</button></div>`}
function run(){const r=S.run,l=r.last;return `<h2>4. Run</h2><p class="note">One run takes 8 to 18 minutes. The AI calls cost about $0.70.${S.social.enabled?` The Instagram and TikTok search costs $${S.social.max_usd.toFixed(2)} at most.`:''}</p>
 <button class="pri" ${r.running||busy?'disabled':''} onclick="act('run','/api/run',{},'The run started.')">${r.running?'A run is in progress…':'Run now'}</button>
 ${r.page?'<a class="btn" href="/hot-now.html">Open the Hot now page</a>':''}
 <a class="btn" href="/niche-research.html">Open the research page</a>
 ${l?`<p class="note" style="margin-top:10px">Last run: number ${l.id}, ${E(l.status)}${l.finished_at?', '+new Date(l.finished_at*1000).toLocaleString():''}.</p>`:''}<pre id="log" hidden></pre>`}
function draw(){if(!S)return;const keep=$('#repo')?.value,keepP=$('#prompt')?.value;$('#root').innerHTML=(S.tools_missing.length?`<div class="card bad">These tools are not installed: ${E(S.tools_missing.join(', '))}. Run ./setup.sh in the app folder. Then reload this page.</div>`:'')+[searchCard(),account(),apps(),github(),run()].map(x=>`<div class="card">${x}</div>`).join('');if(keep)$('#repo').value=keep;if(keepP)$('#prompt').value=keepP;tick()}
async function tick(){if(!S)return;try{const d=await api('/api/log');const p=$('#log');if(p&&(d.running||d.lines.length)){p.hidden=false;p.textContent=d.lines.join('\n');p.scrollTop=p.scrollHeight}
 if(S.run.running&&!d.running)await load(1)}catch(e){}}
setInterval(tick,4000);load();
</script>__REPORT__<script>bugPage('setup')</script></body></html>
""".replace("__REPORT__", bugreport.script())
