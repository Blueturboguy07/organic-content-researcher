"""One small client for an OpenAI-compatible chat endpoint. Default: publik API."""
import hashlib, json, os, re, shlex, subprocess, threading, time, urllib.request, urllib.error
from collections import OrderedDict
from .util import ROOT, load_json, now, config

BASE = os.environ.get("LLM_BASE_URL", "https://publikhq.com/api/v1")
_local = threading.local()
_lock = threading.Lock()
USAGE = []  # (stage, model, micros, ok)
MODEL_DEFAULTS = {"judge": "publik-fast", "judge_strong": "publik-balanced"}
CALL_BUDGET = None  # None = no limit; set to an int for a hard cap on chat attempts
CALL_COUNT = 0
CACHE_SIZE = 128
_cache = OrderedDict()
_pending = {}
_cache_hits = _saved_prompt_tokens = _saved_completion_tokens = _saved_micros = 0


def clear_cache():
    """Clear cached responses and savings counters."""
    global _cache_hits, _saved_prompt_tokens, _saved_completion_tokens, _saved_micros
    with _lock:
        _cache.clear()
        _pending.clear()
        _cache_hits = _saved_prompt_tokens = _saved_completion_tokens = _saved_micros = 0


def cache_stats():
    """Savings at the original request's reported usage and charge, when available."""
    with _lock:
        return {
            "hits": _cache_hits,
            "saved_prompt_tokens": _saved_prompt_tokens,
            "saved_completion_tokens": _saved_completion_tokens,
            "saved_tokens": _saved_prompt_tokens + _saved_completion_tokens,
            "saved_micros": _saved_micros,
        }


def _claim(key):
    global _cache_hits, _saved_prompt_tokens, _saved_completion_tokens, _saved_micros
    while True:
        with _lock:
            if key in _cache:
                reply, prompt_tokens, completion_tokens, micros = _cache[key]
                _cache.move_to_end(key)
                _cache_hits += 1
                _saved_prompt_tokens += prompt_tokens
                _saved_completion_tokens += completion_tokens
                _saved_micros += micros
                return reply, None
            pending = _pending.get(key)
            if pending is None:
                event = _pending[key] = threading.Event()
                return None, event
        pending.wait()


class BudgetExhausted(RuntimeError):
    pass


def set_budget(limit):
    global CALL_BUDGET, CALL_COUNT
    with _lock:
        CALL_BUDGET = None if limit is None else int(limit)
        CALL_COUNT = 0


def call_count():
    with _lock:
        return CALL_COUNT


def _take_call(stage):
    global CALL_COUNT
    with _lock:
        if CALL_BUDGET is not None and CALL_COUNT >= CALL_BUDGET:
            raise BudgetExhausted(f"LLM call budget reached ({CALL_COUNT}/{CALL_BUDGET}) at {stage}")
        CALL_COUNT += 1


def _key():
    from . import account
    k = (os.environ.get("LLM_API_KEY") or "").strip() or account.publik_key()
    if not k:
        raise RuntimeError("no key: run `python3 -m researcher signin`, or set LLM_API_KEY")
    return k


def model_for(stage):
    cfg = config()
    return os.environ.get("LLM_MODEL_" + stage.upper()) or cfg.get("models", {}).get(stage, MODEL_DEFAULTS.get(stage, "publik-fast"))


def chat(stage, content, max_tokens=1500, system=None, retries=3, *, temperature=0, cache=True):
    """Return the reply text for a string or a list of OpenAI content parts."""
    model = model_for(stage)
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content}]
    body = json.dumps({"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": temperature}).encode()
    cmd = os.environ.get("LLM_COMMAND", "").strip()
    base = BASE
    if not cache or temperature > 0.2 or not isinstance(content, str):
        return _request(stage, model, base, body, cmd, retries)[0]

    prompt = json.dumps([msgs, temperature], separators=(",", ":")).encode()
    key = (model, ("command", cmd) if cmd else base, hashlib.sha256(prompt).digest(), max_tokens)
    reply, event = _claim(key)
    if event is None:
        return reply

    result = None
    try:
        reply, prompt_tokens, completion_tokens, micros, complete = _request(stage, model, base, body, cmd, retries)
        if complete and reply.strip():
            result = (reply, prompt_tokens, completion_tokens, micros)
        return reply
    finally:
        with _lock:
            if _pending.get(key) is event:
                del _pending[key]
                if result is not None:
                    _cache[key] = result
                    if len(_cache) > CACHE_SIZE:
                        _cache.popitem(last=False)
            event.set()


def _reported_tokens(usage, key):
    value = usage.get(key)
    return value if type(value) is int and value > 0 else 0


def _request(stage, model, base, body, cmd, retries):
    if cmd:
        _take_call(stage)
        try:
            p = subprocess.run(shlex.split(cmd), input=body, capture_output=True, timeout=600)
        except Exception as e:
            with _lock:
                USAGE.append((stage, model, 0, 0))
            raise RuntimeError(f"LLM command failed ({stage}): {e}") from None
        if p.returncode != 0:
            with _lock:
                USAGE.append((stage, model, 0, 0))
            detail = p.stderr.decode("utf-8", "replace").strip()[:200]
            raise RuntimeError(f"LLM command failed ({stage}): exit {p.returncode}" + (f": {detail}" if detail else ""))
        with _lock:
            USAGE.append((stage, model, 0, 1))
        return p.stdout.decode("utf-8", "replace"), 0, 0, 0, True
    err = None
    for attempt in range(retries + 1):
        _take_call(stage)
        try:
            req = urllib.request.Request(base + "/chat/completions", data=body, headers={
                "Authorization": "Bearer " + _key(), "content-type": "application/json", "User-Agent": "organic-content-researcher"})
            with urllib.request.urlopen(req, timeout=180) as r:
                d = json.load(r)
                micros = int(r.headers.get("x-publik-charge-micros") or 0)
            choice = d["choices"][0]
            message = choice["message"]
            reply = message["content"] or ""
            if not isinstance(reply, str):
                raise ValueError("chat reply content must be text")
            usage = d.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            complete = choice.get("finish_reason") in (None, "stop") and not message.get("refusal")
            with _lock:
                USAGE.append((stage, model, micros, 1))
            return reply, _reported_tokens(usage, "prompt_tokens"), _reported_tokens(usage, "completion_tokens"), micros, complete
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
