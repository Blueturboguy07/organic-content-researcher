import http.server, json, os, sys, threading
sys.path.insert(0, os.environ["REPO"])
GOT = []
class Publik(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def answer(self, code, body):
        raw = json.dumps(body).encode(); self.send_response(code); self.send_header("content-length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        self.answer(200, GOT) if self.path == "/got" else self.answer(404, {})
    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"])).decode("utf8", "replace")
        if self.path == "/api/report": GOT.append({"body": body, "auth": self.headers.get("authorization")}); return self.answer(200, {"ok": True})
        self.answer(404, {})
threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", 8820), Publik).serve_forever, daemon=True).start()
from researcher import app, page
os.makedirs(page.OUT, exist_ok=True)
L = {"formats": [], "news": [], "videos": []}
R = {"run": {"id": 1, "built_at": 1798000000}, "counts": {"items_in_store": 0, "videos_scored": 0}, "formats": {}, "sources": [], "platforms": [], "platform_supply": {}, "platform_note": "", "apps": [], "lists": {"public": L}, "public": {"audience": "Everyone"}, "all_formats": [], "hot_news": [], "seeds": [], "formula": "", "llm": {"calls": 0, "cost_usd": 0}, "grounding": [], "videos": {}, "news": {}}
json.dump(R, open(os.path.join(page.OUT, "report.json"), "w"))
page.build()
app.serve(8819)
