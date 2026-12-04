"""One small client for an OpenAI-compatible chat endpoint. Default: publik API."""
import json, os, re, threading, time, urllib.request, urllib.error
from .util import ROOT, load_json, now

BASE = os.environ.get("LLM_BASE_URL", "https://publikhq.com/api/v1")
_local = threading.local()
_lock = threading.Lock()
USAGE = []  # (stage, model, micros, ok)


def _key():
    k = os.environ.get("LLM_API_KEY") or os.environ.get("PUBLIK_API_KEY")
    if not k:
        try:
            k = open(os.path.expanduser("~/.config/publik/api-key")).read().strip()
        except FileNotFoundError:
            raise RuntimeError("no LLM key: set LLM_API_KEY, or put a publik API key in ~/.config/publik/api-key")
    return k


def model_for(stage):
    cfg = load_json(os.path.join(ROOT, "config", "apps.json")) or {}
    return os.environ.get("LLM_MODEL_" + stage.upper()) or cfg.get("models", {}).get(stage, "publik-fast")


def chat(stage, content, max_tokens=1500, system=None, retries=3):
    """content: a string, or a list of OpenAI content parts. Returns the reply text."""
    model = model_for(stage)
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
    body = json.dumps({"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": 0}).encode()
    err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(BASE + "/chat/completions", data=body, headers={
                "Authorization": "Bearer " + _key(), "content-type": "application/json", "User-Agent": "organic-content-researcher"})
            with urllib.request.urlopen(req, timeout=180) as r:
                d = json.load(r)
                micros = int(r.headers.get("x-publik-charge-micros") or 0)
            with _lock:
                USAGE.append((stage, model, micros, 1))
            return d["choices"][0]["message"]["content"] or ""
        except urllib.error.HTTPError as e:
            err = f"HTTP {e.code}: {e.read()[:200]!r}"
            if e.code in (400, 401, 402, 403, 404):
                break
        except Exception as e:
            err = str(e)
        time.sleep(3 + 4 * attempt)
    with _lock:
        USAGE.append((stage, model, 0, 0))
    raise RuntimeError(f"LLM call failed ({stage}): {err}")


def parse_json(text):
    """Find the first JSON value in a reply. Returns None when there is none."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    for opener, closer in (("[", "]"), ("{", "}")):
        i, j = text.find(opener), text.rfind(closer)
        if i >= 0 and j > i:
            other = text.find("{" if opener == "[" else "[")
            if opener == "{" and 0 <= other < i:
                continue
            try:
                return json.loads(text[i:j + 1])
            except Exception:
                pass
    try:
        return json.loads(text)
    except Exception:
        return None


def flush_usage(db, run_id):
    with _lock:
        for stage, model, micros, ok in USAGE:
            db.execute("INSERT INTO llm_log VALUES(?,?,?,?,?,?)", (run_id, stage, model, micros, ok, now()))
        USAGE.clear()
    db.commit()
