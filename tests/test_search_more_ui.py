"""End-to-end tests for main-page Search More / Refine Search, Your apps logos, and GitHub repo search."""
from __future__ import annotations

import tests._safe_env  # noqa: F401

import http.server
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

from researcher import account, app as app_mod, niche_page
from tests import _page as P
from tests.test_niche_page import _assert_deslopifier_compliant, _sample_formats_doc, _sample_pack


def _start_server():
    app_mod.Handler.port = 0
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app_mod.Handler)
    app_mod.Handler.port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def _req(url, method="GET", body=None, headers=None):
    hdrs = dict(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("content-type", "application/json")
        hdrs.setdefault("x-ocr", "1")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as ex:
        try:
            return ex.code, ex.read().decode("utf-8")
        finally:
            ex.close()


class TestAppLogosAndGithubSearch(unittest.TestCase):
    def test_normalize_logo_url_resolves_relative_and_rejects_unsafe(self):
        self.assertEqual(account.normalize_logo_url("/art/iris.svg"), "https://publikhq.com/art/iris.svg")
        self.assertEqual(account.normalize_logo_url("https://cdn.example/logo.png"), "https://cdn.example/logo.png")
        self.assertIsNone(account.normalize_logo_url("//evil.example/x.png"))
        self.assertIsNone(account.normalize_logo_url("javascript:alert(1)"))
        self.assertIsNone(account.normalize_logo_url("data:image/svg+xml,<svg/>"))
        self.assertIsNone(account.normalize_logo_url(""))
        self.assertIsNone(account.normalize_logo_url(None))

    def test_app_logo_url_priority_order(self):
        # 1. Explicit profile icon wins
        self.assertEqual(
            account.app_logo_url("iris", {"icon": "https://img.test/explicit.png", "repo": "org/iris"},
                                 publik_apps=[{"slug": "iris", "heroImageUrl": "/art/iris.svg"}],
                                 feed_logos={"iris": "https://img.test/feed.png"}),
            "https://img.test/explicit.png",
        )
        # 2. Publik listing heroImageUrl (relative path normalized)
        self.assertEqual(
            account.app_logo_url("iris", {}, publik_apps=[{"slug": "iris", "heroImageUrl": "/art/iris.svg"}]),
            "https://publikhq.com/art/iris.svg",
        )
        # 3. Public feed logo for built-in apps
        self.assertEqual(
            account.app_logo_url("spotless", {}, feed_logos={"spotless": "https://raw.githubusercontent.com/fjenn/spotless/main/s.png"}),
            "https://raw.githubusercontent.com/fjenn/spotless/main/s.png",
        )
        # 4. GitHub owner avatar fallback for repo apps
        self.assertEqual(
            account.app_logo_url("gh-acme-clip", {"repo": "acme/clip"}),
            "https://github.com/acme.png?size=64",
        )
        # 5. Clean None fallback when unknown
        self.assertIsNone(account.app_logo_url("custom-only", {}))

    def test_search_github_repos_combines_exact_and_keyword_and_marks_imported(self):
        fake_exact = {
            "full_name": "acme/clipper",
            "html_url": "https://github.com/acme/clipper",
            "description": "Fast short video clipper",
            "stargazers_count": 420,
            "language": "Rust",
            "owner": {"avatar_url": "https://avatars.githubusercontent.com/u/1?v=4"},
        }
        fake_search = {
            "items": [
                fake_exact,
                {
                    "full_name": "beta/reel-studio",
                    "html_url": "https://github.com/beta/reel-studio",
                    "description": "Open source reel editor",
                    "stargazers_count": 1900,
                    "language": "TypeScript",
                    "owner": {"avatar_url": "https://avatars.githubusercontent.com/u/2?v=4"},
                },
            ]
        }

        def fake_github(path):
            if path == "/repos/acme/clipper":
                return 200, json.dumps(fake_exact)
            if path.startswith("/search/repositories?"):
                return 200, json.dumps(fake_search)
            return 404, "{}"

        fake_cfg = {"apps": {"gh-beta-reel-studio": {"repo": "beta/reel-studio"}}}
        with mock.patch.object(account, "_github", side_effect=fake_github), \
             mock.patch.object(account, "config", return_value=fake_cfg):
            repos = account.search_github_repos("https://github.com/acme/clipper", limit=5)

        self.assertEqual([r["full_name"] for r in repos], ["acme/clipper", "beta/reel-studio"])
        self.assertFalse(repos[0]["imported"])
        self.assertTrue(repos[1]["imported"])
        self.assertEqual(repos[0]["icon"], "https://avatars.githubusercontent.com/u/1?v=4")
        self.assertEqual(repos[1]["stars"], 1900)

    def test_search_github_repos_rate_limit_message(self):
        with mock.patch.object(account, "_github", return_value=(403, "{}")), \
             mock.patch.object(account, "config", return_value={"apps": {}}):
            with self.assertRaisesRegex(ValueError, "rate limit"):
                account.search_github_repos("video editor")


class TestSearchMoreApiEndpoints(unittest.TestCase):
    def setUp(self):
        self._old_proc = app_mod._run["proc"]
        self._old_prompt = app_mod._run["prompt"]
        self._old_mode = app_mod._run["mode"]
        app_mod._run.update(proc=None, prompt=None, mode=None)

    def tearDown(self):
        app_mod._run.update(proc=self._old_proc, prompt=self._old_prompt, mode=self._old_mode)

    def test_api_github_search_works_without_sign_in_and_blocks_foreign_host(self):
        sample = [{
            "full_name": "org/ai-editor",
            "html_url": "https://github.com/org/ai-editor",
            "description": "Short-form video agent",
            "stars": 812,
            "language": "Python",
            "icon": "https://avatars.githubusercontent.com/u/99?v=4",
            "imported": False,
        }]
        srv, base = _start_server()
        try:
            with mock.patch.object(account, "search_github_repos", return_value=sample) as m_search:
                st, raw = _req(base + "/api/github-search?q=ai+editor")
                self.assertEqual(st, 200)
                data = json.loads(raw)
                self.assertEqual(data["query"], "ai editor")
                self.assertEqual(data["repos"], sample)
                m_search.assert_called_once_with("ai editor", limit=8)

                st_bad, _ = _req(base + "/api/github-search?q=ai", headers={"Host": "evil.example:8765"})
                self.assertEqual(st_bad, 403)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_api_search_more_runs_free_mode_without_sign_in_and_full_mode_when_signed_in(self):
        with tempfile.TemporaryDirectory() as td:
            log_file = os.path.join(td, "run.log")
            fake_proc = mock.MagicMock()
            fake_proc.poll.return_value = 0
            srv, base = _start_server()
            try:
                with mock.patch.object(app_mod, "OUT", td), \
                     mock.patch.object(app_mod, "RUN_LOG", log_file), \
                     mock.patch.object(subprocess, "Popen", return_value=fake_proc) as m_popen:
                    # Unauthenticated user -> succeeds immediately in free YouTube mode!
                    with mock.patch.object(account, "sign_in_state", return_value={"signed_in": False, "own_key": False, "embed_url": "https://publikhq.com/e"}):
                        st, raw = _req(base + "/api/search-more", method="POST", body={"prompt": "fitness coaching for busy dads", "days": 7})
                        self.assertEqual(st, 200, raw)
                        d = json.loads(raw)
                        self.assertEqual(d["mode"], "free")
                        self.assertEqual(d["days"], 7)
                        cmd = m_popen.call_args[0][0]
                        self.assertIn("niche", cmd)
                        self.assertIn("fitness coaching for busy dads", cmd)
                        self.assertIn("--free-only", cmd)
                        self.assertIn("7", cmd)

                    # Signed-in user -> full multi-platform search without --free-only
                    with mock.patch.object(account, "sign_in_state", return_value={"signed_in": True, "own_key": False, "handle": "akrit"}):
                        st2, raw2 = _req(base + "/api/search-more", method="POST", body={"prompt": "AI coding editors", "days": 14})
                        self.assertEqual(st2, 200, raw2)
                        d2 = json.loads(raw2)
                        self.assertEqual(d2["mode"], "full")
                        cmd2 = m_popen.call_args[0][0]
                        self.assertNotIn("--free-only", cmd2)

                    # Empty prompt -> 400
                    st3, raw3 = _req(base + "/api/search-more", method="POST", body={"prompt": "   "})
                    self.assertEqual(st3, 400)
                    self.assertIn("error", json.loads(raw3))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_api_state_includes_app_logos_and_setup_page_has_logo_markup(self):
        srv, base = _start_server()
        try:
            with mock.patch.object(account, "sign_in_state", return_value={"signed_in": False, "own_key": False, "embed_url": None}), \
                 mock.patch.object(account, "feed_logo_map", return_value={"cue": "https://publikhq.com/art/cue.svg", "publikclip": "https://publikhq.com/art/clip.png"}):
                st, raw = _req(base + "/api/state")
                self.assertEqual(st, 200, raw)
                d = json.loads(raw)
                by_slug = {a["slug"]: a for a in d["apps"]}
                self.assertIn("cue", by_slug)
                self.assertEqual(by_slug["cue"]["icon"], "https://publikhq.com/art/cue.svg")
                for app_item in d["apps"]:
                    self.assertIn("icon", app_item)

                st_setup, setup_html = _req(base + "/setup")
                self.assertEqual(st_setup, 200)
                self.assertIn("Your apps", setup_html)
                self.assertIn("logoHtml", setup_html)
                self.assertIn("/api/github-search", setup_html)
                self.assertIn("/api/search-more", setup_html)
        finally:
            srv.shutdown()
            srv.server_close()


class TestSearchMoreMainPageDOM(unittest.TestCase):
    @P.needs_node
    def test_main_page_refine_and_search_more_sidebar_end_to_end(self):
        """Interactive DOM test: main-page refine bar filters immediately, Search More sidebar opens with
        Your apps + logos + GitHub repo search + Search & fetch more without requiring Publik sign-in."""
        doc = _sample_formats_doc()
        html = niche_page.build_niche_html([_sample_pack()], formats_doc=doc)
        _assert_deslopifier_compliant(self, re.sub(r"(?s)<script>.*?</script>", "", html))

        # Verify main page prominently exposes Search more & Refine right on load
        self.assertIn('id="refine-form"', html)
        self.assertIn('id="btn-search-more"', html)
        self.assertIn('id="btn-open-search"', html)
        self.assertIn('data-act="search-more"', html)

        # Also test with real rendered browser (headless Chrome) against a real local server
        chrome = next((p for p in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            shutil.which("google-chrome"),
            shutil.which("chromium"),
        ) if p and os.path.exists(p)), None)

        if chrome:
            svg_icon = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect width="32" height="32" fill="#315cf5"/></svg>'
            calls = []
            done_ev = threading.Event()
            probe_out = {}

            class MockAppHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def _send(self, code, body, ctype="application/json"):
                    raw = body if isinstance(body, bytes) else body.encode("utf-8")
                    self.send_response(code)
                    self.send_header("content-type", ctype)
                    self.send_header("content-length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

                def do_GET(self):
                    base = f"http://127.0.0.1:{self.server.server_address[1]}"
                    if self.path == "/probe.html":
                        probe_js = r"""
<script>
window.addEventListener('load', async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  await wait(80);
  const initialCount = document.querySelectorAll('#results article.fcard').length;
  const searchBtnRect = document.getElementById('btn-open-search').getBoundingClientRect();
  const refineRect = document.getElementById('refine-form').getBoundingClientRect();

  // 1. Main-page Refine bar filters immediately
  document.getElementById('q-refine').value = 'dashboard';
  document.getElementById('refine-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  await wait(50);
  const refinedCount = document.querySelectorAll('#results article.fcard').length;
  const chipText = (document.querySelector('.q-chip') || {}).textContent || '';

  // 2. Click main-page Search more button -> opens sidebar pre-filled with 'dashboard'
  document.getElementById('btn-open-search').click();
  await wait(250);
  const drawerOpen = document.getElementById('drawer').classList.contains('open');
  const promptVal = (document.getElementById('sm-prompt') || {}).value || '';
  const logos = [...document.querySelectorAll('#drawer .app-logo')].map(el => {
    const img = el.querySelector('img');
    return {
      hasImg: Boolean(img),
      loaded: Boolean(img && img.complete && img.naturalWidth > 0),
      noImg: el.classList.contains('no-img'),
      fb: (el.querySelector('.app-fb') || {}).textContent || '',
    };
  });

  // 3. Submit Search & fetch more WITHOUT Publik sign-in
  document.getElementById('sm-prompt').value = 'AI video editing tools';
  document.getElementById('sm-prompt-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  await wait(150);
  const msgAfterSearch = (document.querySelector('#drawer .sm-msg') || {}).textContent || '';

  // 4. Search GitHub repos inside sidebar & click Add
  document.getElementById('sm-gh-q').value = 'video editor';
  document.getElementById('sm-gh-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  await wait(200);
  const ghHtml = document.getElementById('drawer').innerHTML;
  const addBtn = document.querySelector('#drawer [data-act="sm-import"][data-id="open/video-editor"]');
  const hasAddBtn = Boolean(addBtn);
  if (addBtn) addBtn.click();
  await wait(150);

  // 5. Close drawer & Reset filter
  document.querySelector('#drawer [data-act="close"]').click();
  await wait(60);
  const resetBtn = document.querySelector('[data-act="reset"]');
  if (resetBtn) resetBtn.click();
  await wait(60);
  const restoredCount = document.querySelectorAll('#results article.fcard').length;

  await fetch('/probe-done', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({
      initialCount, refinedCount, chipText, drawerOpen, promptVal,
      searchBtnVisible: searchBtnRect.width > 50 && searchBtnRect.height > 20,
      refineVisible: refineRect.width > 200 && refineRect.height > 30,
      logos, msgAfterSearch,
      ghFound: ghHtml.includes('open/video-editor') && ghHtml.includes('/icon/gh.svg'),
      hasAddBtn, restoredCount,
    }),
  });
});
</script>"""
                        return self._send(200, html.replace("</body>", probe_js + "</body>"), "text/html; charset=utf-8")
                    if self.path.startswith("/icon/ok"):
                        return self._send(200, svg_icon, "image/svg+xml")
                    if self.path == "/icon/gh.svg":
                        return self._send(200, svg_icon, "image/svg+xml")
                    if self.path == "/icon/broken.png":
                        return self._send(404, b"missing", "text/plain")
                    if self.path.startswith("/api/state"):
                        calls.append(("GET", self.path))
                        return self._send(200, json.dumps({
                            "who": {"signed_in": False, "own_key": False, "embed_url": "https://publikhq.com/embed/test"},
                            "apps": [
                                {"slug": "iris", "label": "Iris", "source": "publik", "on": True, "what": "Desktop AI copilot", "icon": base + "/icon/ok.svg", "installs": 1200, "hashtags": ["ai"]},
                                {"slug": "broken-icon-app", "label": "Broken Icon", "source": "github", "on": False, "what": "Tests broken img fallback", "icon": base + "/icon/broken.png", "installs": None, "hashtags": []},
                                {"slug": "no-logo-app", "label": "Draft Studio", "source": "built in", "on": True, "what": "No icon URL", "icon": None, "installs": 40, "hashtags": []},
                            ],
                            "max_apps": 6,
                            "github": {"connected": False, "repos": []},
                            "run": {"running": False, "prompt": None, "mode": None, "last": None, "page": False},
                            "social": {"enabled": True, "max_usd": 2.0},
                            "tools_missing": [],
                        }))
                    if self.path.startswith("/api/github-search"):
                        calls.append(("GET", self.path))
                        return self._send(200, json.dumps({
                            "query": "video editor",
                            "repos": [{"full_name": "open/video-editor", "html_url": "https://github.com/open/video-editor", "description": "Browser video editor", "stars": 5400, "language": "TypeScript", "icon": base + "/icon/gh.svg", "imported": False}],
                        }))
                    if self.path == "/api/log":
                        return self._send(200, json.dumps({"running": False, "lines": ["Found 6 YouTube Shorts"]}))
                    return self._send(404, json.dumps({"error": "not found"}))

                def do_POST(self):
                    n = int(self.headers.get("content-length") or 0)
                    body = json.loads(self.rfile.read(n) or b"{}")
                    if self.path == "/probe-done":
                        probe_out.update(body)
                        done_ev.set()
                        return self._send(200, json.dumps({"ok": True}))
                    calls.append(("POST", self.path, body))
                    if self.path == "/api/search-more":
                        return self._send(200, json.dumps({"ok": True, "prompt": body.get("prompt"), "mode": "free", "days": body.get("days")}))
                    if self.path == "/api/import":
                        return self._send(200, json.dumps({"slug": "gh-open-video-editor"}))
                    return self._send(404, json.dumps({"error": "not found"}))

            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockAppHandler)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            with tempfile.TemporaryDirectory() as profile:
                url = f"http://127.0.0.1:{srv.server_address[1]}/probe.html"
                proc = subprocess.Popen(
                    [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--use-mock-keychain",
                     "--password-store=basic", "--disable-sync", "--disable-extensions",
                     "--disable-background-networking", "--disable-component-update",
                     "--user-data-dir=" + profile, "--window-size=1280,900", url],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                )
                try:
                    self.assertTrue(done_ev.wait(20), "Headless Chrome probe did not post /probe-done")
                finally:
                    try:
                        os.killpg(proc.pid, 9)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=5)
                    srv.shutdown()
                    srv.server_close()

            out = probe_out
            self.assertTrue(out["searchBtnVisible"])
            self.assertTrue(out["refineVisible"])
            self.assertEqual(out["initialCount"], 2)
            self.assertEqual(out["refinedCount"], 1)
            self.assertIn("dashboard", out["chipText"])
            self.assertTrue(out["drawerOpen"])
            self.assertEqual(out["promptVal"], "dashboard")
            self.assertEqual(len(out["logos"]), 3)
            # Logo 1: real SVG loaded with naturalWidth > 0
            self.assertTrue(out["logos"][0]["hasImg"])
            self.assertTrue(out["logos"][0]["loaded"])
            # Logo 2: broken 404 image cleanly removed & swapped to .no-img monogram 'BI'
            self.assertFalse(out["logos"][1]["hasImg"])
            self.assertTrue(out["logos"][1]["noImg"])
            self.assertEqual(out["logos"][1]["fb"], "BI")
            # Logo 3: null icon -> clean monogram 'DS'
            self.assertFalse(out["logos"][2]["hasImg"])
            self.assertTrue(out["logos"][2]["noImg"])
            self.assertEqual(out["logos"][2]["fb"], "DS")
            # Search more worked WITHOUT sign-in and polled /api/log to completion
            self.assertIn("Search finished", out["msgAfterSearch"])
            # GitHub repo search worked & Add posted /api/import
            self.assertTrue(out["ghFound"])
            self.assertTrue(out["hasAddBtn"])
            self.assertEqual(out["restoredCount"], 2)
            posted = [(c[0], c[1]) for c in calls]
            self.assertIn(("POST", "/api/search-more"), posted)
            sm_call = [c for c in calls if c[0] == "POST" and c[1] == "/api/search-more"][0]
            self.assertEqual(sm_call[2]["prompt"], "AI video editing tools")
            self.assertIn(("GET", "/api/github-search?q=video%20editor"), posted)
            self.assertIn(("POST", "/api/import"), posted)
        else:
            snaps = P.open_page(html, P.look(), P.click("search-more"), P.look(True), P.click("close"), P.look())
            self.assertEqual(len(snaps[0]["formats"]), 2)
            self.assertTrue(snaps[1]["drawer"]["open"])
            self.assertIn("Search more", snaps[1]["drawer"]["text"])
            self.assertFalse(snaps[2]["drawer"]["open"])

    @P.needs_node
    def test_authenticated_flow_search_more_sidebar_and_connected_github_repos(self):
        """Interactive Chrome E2E test for signed-in Publik users: full multi-platform search,
        signed-in status strip, enabled Run full research, Your apps logos, and connected GitHub repos."""
        chrome = next((p for p in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            shutil.which("google-chrome"),
            shutil.which("chromium"),
        ) if p and os.path.exists(p)), None)
        if not chrome:
            self.skipTest("Chrome not installed")

        html = niche_page.build_niche_html([_sample_pack()], formats_doc=_sample_formats_doc())
        svg_icon = b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><rect width="32" height="32" fill="#15805d"/></svg>'
        calls = []
        done_ev = threading.Event()
        probe_out = {}

        class AuthMockHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                raw = body if isinstance(body, bytes) else body.encode("utf-8")
                self.send_response(code)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                base = f"http://127.0.0.1:{self.server.server_address[1]}"
                if self.path == "/probe.html":
                    probe_js = r"""
<script>
window.addEventListener('load', async () => {
  const wait = ms => new Promise(r => setTimeout(r, ms));
  await wait(80);
  document.getElementById('btn-search-more').click();
  await wait(250);
  const drawer = document.getElementById('drawer');
  const authStrip = (drawer.querySelector('.sm-strip') || {}).textContent || '';
  const hasSignInBtn = Boolean(drawer.querySelector('[data-act="sm-signin"]'));
  const runBtn = drawer.querySelector('[data-act="sm-run"]');
  const runEnabled = Boolean(runBtn && !runBtn.disabled);
  const logosLoaded = [...drawer.querySelectorAll('.app-logo img')].every(img => img.complete && img.naturalWidth > 0);
  const logoCount = drawer.querySelectorAll('.app-logo').length;
  const connectedRepoVisible = drawer.innerHTML.includes('akrit/my-publik-app');

  document.getElementById('sm-prompt').value = 'SaaS founder demos';
  document.getElementById('sm-prompt-form').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  await wait(120);
  const searchMsg = (drawer.querySelector('.sm-msg') || {}).textContent || '';

  await fetch('/probe-done', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ authStrip, hasSignInBtn, runEnabled, logosLoaded, logoCount, connectedRepoVisible, searchMsg }),
  });
});
</script>"""
                    return self._send(200, html.replace("</body>", probe_js + "</body>"), "text/html; charset=utf-8")
                if self.path.startswith("/icon/"):
                    return self._send(200, svg_icon, "image/svg+xml")
                if self.path.startswith("/api/state"):
                    return self._send(200, json.dumps({
                        "who": {"signed_in": True, "own_key": False, "handle": "akrit"},
                        "apps": [
                            {"slug": "iris", "label": "Iris", "source": "publik", "on": True, "what": "Desktop AI copilot", "icon": base + "/icon/iris.svg", "installs": 1200, "hashtags": ["ai"]},
                            {"slug": "publikclip", "label": "Publik Clip", "source": "publik", "on": True, "what": "Vertical clipper", "icon": base + "/icon/clip.svg", "installs": 500, "hashtags": ["clips"]},
                        ],
                        "max_apps": 6,
                        "github": {"connected": True, "login": "akrit", "repos": [
                            {"full_name": "akrit/my-publik-app", "description": "Connected repo", "stars": 42, "language": "Rust", "icon": base + "/icon/gh.svg", "imported": False},
                        ]},
                        "run": {"running": False, "prompt": None, "mode": None, "last": None, "page": False},
                        "social": {"enabled": True, "max_usd": 2.0},
                        "tools_missing": [],
                    }))
                if self.path == "/api/log":
                    return self._send(200, json.dumps({"running": True, "lines": ["Fetching TikTok + Instagram + YouTube..."]}))
                return self._send(404, json.dumps({"error": "not found"}))

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/probe-done":
                    probe_out.update(body)
                    done_ev.set()
                    return self._send(200, json.dumps({"ok": True}))
                calls.append((self.path, body))
                if self.path == "/api/search-more":
                    return self._send(200, json.dumps({"ok": True, "prompt": body.get("prompt"), "mode": "full", "days": body.get("days")}))
                return self._send(404, json.dumps({"error": "not found"}))

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AuthMockHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        with tempfile.TemporaryDirectory() as profile:
            url = f"http://127.0.0.1:{srv.server_address[1]}/probe.html"
            proc = subprocess.Popen(
                [chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--use-mock-keychain",
                 "--password-store=basic", "--disable-sync", "--disable-extensions",
                 "--disable-background-networking", "--disable-component-update",
                 "--user-data-dir=" + profile, "--window-size=1280,900", url],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            try:
                self.assertTrue(done_ev.wait(20), "Authenticated Chrome probe did not complete")
            finally:
                try:
                    os.killpg(proc.pid, 9)
                except ProcessLookupError:
                    pass
                proc.wait(timeout=5)
                srv.shutdown()
                srv.server_close()

        self.assertIn("Signed in to publik as @akrit", probe_out["authStrip"])
        self.assertFalse(probe_out["hasSignInBtn"])
        self.assertTrue(probe_out["runEnabled"])
        self.assertEqual(probe_out["logoCount"], 3)
        self.assertTrue(probe_out["logosLoaded"])
        self.assertTrue(probe_out["connectedRepoVisible"])
        self.assertIn("full multi-platform search", probe_out["searchMsg"])
        self.assertEqual(calls, [("/api/search-more", {"prompt": "SaaS founder demos", "days": 14})])


if __name__ == "__main__":
    unittest.main()
