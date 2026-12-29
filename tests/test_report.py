"""Report a Bug: the button is on both pages and the local server passes the report on. No call to publik."""
import http.server, json, os, sys, tempfile, threading, unittest, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from researcher import app, page, publik  # noqa: E402


def listen(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Publik(http.server.BaseHTTPRequestHandler):
    got = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        Publik.got.append((self.path, self.headers.get("authorization"), self.headers["content-type"], body))
        raw = b'{"ok": true}'
        self.send_response(200)
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Report(unittest.TestCase):
    def test_both_pages_have_the_button(self):
        self.assertIn('APP_SLUG = "organic-content-researcher"', app.PAGE)
        self.assertIn('id="bug"', app.PAGE)
        old = page.OUT
        page.OUT = tempfile.mkdtemp()
        try:
            with open(os.path.join(page.OUT, "report.json"), "w") as f:
                f.write("{}")
            with open(page.build(), encoding="utf8") as f:
                html = f.read()
        finally:
            page.OUT = old
        self.assertIn('APP_SLUG = "organic-content-researcher"', html)
        self.assertIn('id="bug"', html)

    def test_feedback_step_is_kept_by_the_server(self):
        self.assertIn("PublikReport.step(", app.PAGE)
        local = listen(app.Handler)
        app.Handler.port = local.server_address[1]
        old, app.STEP = app.STEP, os.path.join(tempfile.mkdtemp(), "data", "feedback-step")
        url = f"http://127.0.0.1:{app.Handler.port}/api/step"

        def seen(data=None, headers={}):
            with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=10) as answer:
                return json.loads(answer.read())
        try:
            self.assertEqual(seen(), {"seen": False})
            with self.assertRaises(urllib.error.HTTPError):  # another web page cannot set it
                seen(b"")
            self.assertEqual(seen(), {"seen": False})
            self.assertEqual(seen(b"", {"x-ocr": "1"}), {"ok": True})
            self.assertEqual(seen(), {"seen": True})
        finally:
            app.STEP = old
            local.shutdown()

    def test_server_passes_the_report_on(self):
        from researcher import bugreport
        publik_server = listen(Publik)
        local = listen(app.Handler)
        app.Handler.port = local.server_address[1]
        old = bugreport.URL, publik.read_credential
        bugreport.URL = f"http://127.0.0.1:{publik_server.server_address[1]}/api/report"
        publik.read_credential = lambda: {"key": "pk_test"}

        def post(headers):
            req = urllib.request.Request(f"http://127.0.0.1:{app.Handler.port}/publik-report", b"--x--", headers)
            try:
                with urllib.request.urlopen(req, timeout=10) as answer:
                    return answer.status, json.loads(answer.read())
            except urllib.error.HTTPError as error:
                return error.code, None
        try:
            headers = {"content-type": "multipart/form-data; boundary=x", "x-ocr": "1"}
            self.assertEqual(post(headers), (200, {"ok": True}))
            self.assertEqual(Publik.got, [("/api/report", "Bearer pk_test", headers["content-type"], b"--x--")])
            self.assertEqual(post({"content-type": "text/plain"})[0], 403)  # another web page cannot use it
            self.assertEqual(len(Publik.got), 1)
        finally:
            bugreport.URL, publik.read_credential = old
            local.shutdown()
            publik_server.shutdown()


if __name__ == "__main__":
    unittest.main()
