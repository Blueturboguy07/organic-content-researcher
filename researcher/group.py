"""Stage 5. The LLM groups described videos into formats. Code checks each group.

A format stays only when it has 3 or more real examples from 2 or more accounts.
An example id that is not in the store is removed and logged.
"""
import json, re
from . import llm
from .db import ground
from .util import log

MIN_EXAMPLES = 3
MIN_ACCOUNTS = 2

PROMPT = """You group real short videos into repeatable content formats for a content researcher.
A format is a way to make a video that a different creator can copy for a different topic:
the hook style, the visual set-up and the order of beats. A topic is not a format. A brand is not a format.

Rules:
- Use only the video ids in the list. Never write an id that is not in the list.
- Each format needs 3 or more videos from 2 or more different accounts.
- Put a video in one format at most. Leave a video out when it fits no format.
- Make as many good formats as the list supports. Prefer specific formats ("POV office skit series with episode numbers") to wide ones ("funny video").
- Write the name, the definition and the steps from what the listed videos show. Do not add claims about performance.

Videos (id | platform | account | visual | hook type | first words | what happens | beats):
{lines}

Reply with one JSON array and nothing else. Each element:
{{"name": "short format name", "definition": "one or two sentences: what makes a video this format",
  "steps": ["3 to 5 short steps to make one"], "example_ids": ["id", "id", "id"]}}"""


def pool(db, run_id):
    """Each described video that has numbers from this run."""
    return [r["id"] for r in db.execute("""SELECT i.id FROM items i JOIN descriptions d ON d.item_id=i.id
                                           JOIN snapshots s ON s.item_id=i.id AND s.run_id=? WHERE i.kind='video'""", (run_id,))]


def run(db, run_id, item_ids):
    """One grouping call for each focus niche, then one for the other videos."""
    rows = db.execute(f"""SELECT i.id, i.platform, i.author, i.niches, d.data FROM descriptions d JOIN items i ON i.id=d.item_id
                          WHERE i.id IN ({','.join('?' * len(item_ids))})""", item_ids).fetchall() if item_ids else []
    known = {r["id"]: r for r in rows}
    perf = {r["item_id"]: r["perf"] for r in db.execute("SELECT item_id, perf FROM scores WHERE run_id=?", (run_id,))}
    # one pool for each app: the videos that the evaluate stage judged relevant to that app's niche (3 or more)
    rel = {}
    for e in db.execute("SELECT app, target_id FROM evals WHERE run_id=? AND relevance>=3", (run_id,)):
        rel.setdefault(e["app"], set()).add(e["target_id"])
    order = [r["slug"] for r in db.execute("SELECT slug FROM apps ORDER BY focus DESC, weight DESC") if r["slug"] in rel]
    pools, placed = [], set()
    for slug in order:
        pool = [r for r in rows if r["id"] in rel[slug] and r["id"] not in placed]
        pool.sort(key=lambda r: -(perf.get(r["id"]) or 0))
        pool = pool[:90]
        pools.append((slug, pool))
        placed |= {r["id"] for r in pool}
    rest = sorted((r for r in rows if r["id"] not in placed), key=lambda r: -(perf.get(r["id"]) or 0))
    pools.append(("general", rest[:110]))

    db.execute("DELETE FROM formats WHERE run_id=?", (run_id,))
    used, kept, dropped, failed = set(), 0, 0, 0

    def call(pool):
        lines = []
        for r in pool:
            d = json.loads(r["data"])
            lines.append(" | ".join([r["id"], r["platform"], "@" + (r["author"] or "?")[:30], d.get("visual", ""),
                                     d.get("hook_type", ""), (d.get("hook_quote") or "")[:90],
                                     (d.get("what_happens") or "")[:220], "; ".join(d.get("structure") or [])[:260]]))
        return llm.parse_json(llm.chat("group", PROMPT.format(lines="\n".join(lines)), max_tokens=7000))

    from concurrent.futures import ThreadPoolExecutor
    todo = [(n, [r for r in p]) for n, p in pools if len(p) >= MIN_EXAMPLES]
    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(lambda t: _safe(call, t[1]), todo))
    llm.flush_usage(db, run_id)
    for (name, pool), data in zip(todo, results):
        if not isinstance(data, list):
            failed += 1
            ground(db, run_id, "group", "reply was not a JSON array", name)
            continue
        for f in data:
            if not isinstance(f, dict) or not f.get("name"):
                continue
            ids = []
            for i in f.get("example_ids") or []:
                if i not in known:
                    ground(db, run_id, "group", "example id is not in the store", f"{f.get('name')}: {i}")
                    continue
                if i in used or i in ids:
                    continue
                ids.append(i)
            accounts = {known[i]["author"] for i in ids}
            if len(ids) < MIN_EXAMPLES or len(accounts) < MIN_ACCOUNTS:
                dropped += 1
                ground(db, run_id, "group", "format dropped: too few real examples or accounts",
                       f"{f.get('name')}: {len(ids)} examples, {len(accounts)} accounts")
                continue
            fid = "fmt:" + re.sub(r"[^a-z0-9]+", "-", f["name"].lower()).strip("-")[:60]
            if db.execute("SELECT 1 FROM formats WHERE run_id=? AND id=?", (run_id, fid)).fetchone():
                fid += "-" + name
            used |= set(ids)
            ids.sort(key=lambda i: -(perf.get(i) or 0))
            top = [perf[i] for i in ids if perf.get(i) is not None][:3]
            fperf = sum(top) / len(top) if top else 0.0
            db.execute("INSERT OR REPLACE INTO formats VALUES(?,?,?,?,?,?,?)",
                       (run_id, fid, f["name"][:120], (f.get("definition") or "")[:600],
                        json.dumps([str(x)[:200] for x in (f.get("steps") or [])][:6], ensure_ascii=False),
                        json.dumps(ids), round(fperf, 4)))
            kept += 1
    db.commit()
    log(f"  group: {kept} formats kept, {dropped} dropped by the check, {len(used)} of {len(rows)} videos used, {failed} calls failed")
    if todo and failed == len(todo):
        raise RuntimeError("group stage: no call gave a valid reply")
    return kept


ASSIGN = """You sort real short videos into existing content formats.
A video fits a format only when its hook style, visual set-up and order of beats are the same as the definition.
The topic does not matter. When no format fits well, answer "none". Be strict.

Formats:
{formats}

Videos (id | platform | visual | hook type | first words | what happens | beats):
{lines}

Reply with one JSON object and nothing else. One key for each video id. The value is a format id from the list, or "none"."""


def assign(db, run_id, item_ids):
    """Second pass: give each video that is in no format a chance to join one. This adds evidence for each platform.

    The LLM gets short ids. Code ignores any id that was not in the request.
    """
    fmts = db.execute("SELECT * FROM formats WHERE run_id=?", (run_id,)).fetchall()
    if not fmts:
        return 0
    used = {i for f in fmts for i in json.loads(f["example_ids"])}
    perf = {r["item_id"]: r["perf"] for r in db.execute("SELECT item_id, perf FROM scores WHERE run_id=?", (run_id,))}
    rows = db.execute(f"""SELECT i.id, i.platform, i.author, d.data FROM descriptions d JOIN items i ON i.id=d.item_id
                          WHERE i.id IN ({','.join('?' * len(item_ids))})""", item_ids).fetchall()
    rest = sorted((r for r in rows if r["id"] not in used), key=lambda r: -(perf.get(r["id"]) or 0))[:240]
    falias = {f"F{n + 1:02d}": f for n, f in enumerate(fmts)}
    ftext = "\n".join(f"{a} | {f['name']} | {f['definition']}" for a, f in falias.items())
    batches = [rest[i:i + 40] for i in range(0, len(rest), 40)]

    def one(batch):
        valias = {f"V{n + 1:02d}": r for n, r in enumerate(batch)}
        lines = []
        for a, r in valias.items():
            d = json.loads(r["data"])
            lines.append(" | ".join([a, r["platform"], d.get("visual", ""), d.get("hook_type", ""), (d.get("hook_quote") or "")[:90],
                                     (d.get("what_happens") or "")[:220], "; ".join(d.get("structure") or [])[:240]]))
        try:
            data = llm.parse_json(llm.chat("assign", ASSIGN.format(formats=ftext, lines="\n".join(lines)), max_tokens=1500))
        except Exception:
            data = None
        return valias, data

    from concurrent.futures import ThreadPoolExecutor
    add, bad = {}, 0
    with ThreadPoolExecutor(5) as ex:
        for valias, data in ex.map(one, batches):
            if not isinstance(data, dict):
                ground(db, run_id, "assign", "no valid reply for a batch", len(valias))
                continue
            for va, fa in data.items():
                if str(fa).lower() == "none":
                    continue
                if va not in valias or fa not in falias:
                    bad += 1
                    ground(db, run_id, "assign", "reply names an id that is not in the request", f"{va} -> {fa}")
                    continue
                add.setdefault(falias[fa]["id"], []).append(valias[va]["id"])
    llm.flush_usage(db, run_id)
    n = 0
    for f in fmts:
        extra = add.get(f["id"], [])
        if not extra:
            continue
        ids = json.loads(f["example_ids"]) + extra
        ids.sort(key=lambda i: -(perf.get(i) or 0))
        db.execute("UPDATE formats SET example_ids=? WHERE run_id=? AND id=?", (json.dumps(ids), run_id, f["id"]))
        n += len(extra)
    db.commit()
    log(f"  assign: {n} more videos joined a format, {bad} removed by the check, {len(rest)} videos read")
    return n


def _safe(fn, arg):
    try:
        return fn(arg)
    except Exception:
        return None
