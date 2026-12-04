"""Stage 6. The LLM judges relevance of each real format and each real story for each app and for the public.

The LLM gives a relevance from 0 to 5, a reason and a suggestion. It gives no performance number.
A reply for an id that is not in the batch is removed and logged.
"""
import json
from concurrent.futures import ThreadPoolExecutor
from . import llm
from .collectors.apps import evaluated_apps
from .db import ground
from .util import ROOT, load_json, log
import os

STORIES_TOP = 45
BATCH = 20

PROMPT_APP = """You help a small team decide what organic short videos to make for one product.

Product: {label}
What it is: {what}
Audience: {audience}

Below are real {kind}. Each has an id. For each one, judge how well the team can use it for an organic short video
for this product and this audience.
{guide}

Relevance scale: 0 = no link. 1 = weak. 2 = possible with effort. 3 = good fit. 4 = strong fit. 5 = direct fit, make it now.
Be strict. Most items get 0, 1 or 2.

Items:
{lines}

Reply with one JSON array and nothing else. One element for each id, in the same order:
{{"id": "the id", "relevance": 0, "reason": "one short sentence that names what in the item fits or does not fit",
  "angle": "for relevance 3 or more: one concrete video idea for this product that uses the item. Else empty."}}"""

PROMPT_PUBLIC = """You judge how much the general short-form audience in the United States (age 16 to 35) cares about each item now.

Below are real {kind}. Each has an id.
{guide}

Relevance scale: 0 = almost nobody cares. 3 = many people talk about it. 5 = almost everybody in this audience knows it.
Be strict.

Items:
{lines}

Reply with one JSON array and nothing else. One element for each id, in the same order:
{{"id": "the id", "relevance": 0, "reason": "one short sentence", "angle": ""}}"""

GUIDE = {
    "videos": "These videos were found by wide hashtags and account lists. A video fits when its topic or its audience is "
              "the same as this product's audience, so the team can learn from it. A video on another topic gets 0 or 1. "
              "A video that is not in English gets 0. Give 3 or more only when the video is about this audience's own problem "
              "or about a product of the same kind.",
    "formats": "A format fits when a creator can keep the format and change the topic to this product or its audience's problem. "
               "The product is software. A format that needs a physical object, a sport, food or a pet gets 2 at most. "
               "Give 4 or 5 only when the real examples are already about this audience's problem.",
    "news stories": "A story fits when a video about it gets attention from this audience and the product has an honest link to it. "
                    "Do not force a link. Tragedy, crime and deaths get 0 for a product.",
}
GUIDE_PUBLIC = {
    "videos": "Judge whether a wide audience watches this video.",
    "formats": "Judge whether a wide audience watches this kind of video, not one small niche.",
    "news stories": "Judge how many people in this audience know or talk about the story.",
}


def _targets(db, run_id, apps):
    fmts = []
    for f in db.execute("SELECT * FROM formats WHERE run_id=? ORDER BY perf DESC", (run_id,)):
        ex = []
        for iid in json.loads(f["example_ids"])[:4]:
            r = db.execute("SELECT i.title, i.author, d.data FROM items i JOIN descriptions d ON d.item_id=i.id WHERE i.id=?", (iid,)).fetchone()
            if r:
                d = json.loads(r["data"])
                ex.append(f"@{r['author']}: {(d.get('what_happens') or r['title'] or '')[:150]}")
        fmts.append((f["id"], f"{f['name']}. {f['definition']} Examples: " + " / ".join(ex)))
    stories = db.execute("SELECT * FROM stories WHERE run_id=? ORDER BY heat DESC", (run_id,)).fetchall()
    top = [(s["id"], s["title"]) for s in stories[:STORIES_TOP]]
    top_ids = {s[0] for s in top}
    niche = {}
    for s in stories[STORIES_TOP:]:
        for iid in json.loads(s["member_ids"]):
            r = db.execute("SELECT niches FROM items WHERE id=?", (iid,)).fetchone()
            for n in json.loads(r["niches"] or "[]") if r else []:
                if s["id"] not in top_ids and len(niche.setdefault(n, [])) < 14 and (s["id"], s["title"]) not in niche[n]:
                    niche[n].append((s["id"], s["title"]))
    vids = {}
    for r in db.execute("""SELECT i.id, i.niches, i.title, i.author, d.data FROM scores sc JOIN items i ON i.id=sc.item_id
                           JOIN descriptions d ON d.item_id=i.id WHERE sc.run_id=? ORDER BY sc.perf DESC""", (run_id,)):
        d = json.loads(r["data"])
        line = f"@{r['author']} ({d.get('language') or '?'}): {(d.get('what_happens') or '')[:200]} Caption: {(r['title'] or '')[:120]}"
        for n in json.loads(r["niches"] or "[]"):
            if len(vids.setdefault(n, [])) < 80:
                vids[n].append((r["id"], line))
    return fmts, top, niche, vids


def videos(db, run_id):
    """Before grouping: is each described video in the niche of the app that found it?"""
    db.execute("DELETE FROM evals WHERE run_id=?", (run_id,))
    return _run(db, run_id, ("videos",))


def run(db, run_id):
    """After grouping: relevance of each format and each story."""
    return _run(db, run_id, ("formats", "news stories"))


def _run(db, run_id, kinds):
    cfg = load_json(os.path.join(ROOT, "config", "apps.json"))
    apps = evaluated_apps(db)
    fmts, top, niche, vids = _targets(db, run_id, apps)
    jobs = []
    profiles = [(a["slug"], json.loads(a["profile"]) | {"label": a["name"]}) for a in apps] + [("public", cfg["public"])]
    for slug, prof in profiles:
        for kind, items in (("formats", fmts), ("news stories", top + niche.get(slug, [])),
                            ("videos", vids.get(slug, []) if slug != "public" else [])):
            if kind not in kinds:
                continue
            for i in range(0, len(items), BATCH):
                jobs.append((slug, prof, kind, items[i:i + BATCH]))

    def one(job):
        slug, prof, kind, items = job
        alias = {f"T{n + 1:02d}": i for n, (i, _) in enumerate(items)}  # short ids: models copy them exactly
        lines = "\n".join(f"T{n + 1:02d} | {t[:520]}" for n, (_, t) in enumerate(items))
        stage = "evaluate" if kind == "formats" else "evaluate_news"
        if slug == "public":
            prompt = PROMPT_PUBLIC.format(kind=kind, guide=GUIDE_PUBLIC[kind], lines=lines)
        else:
            prompt = PROMPT_APP.format(label=prof["label"], what=prof.get("what", ""), audience=prof.get("audience", ""),
                                       kind=kind, guide=GUIDE[kind], lines=lines)
        for attempt in range(2):
            try:
                data = llm.parse_json(llm.chat(stage, prompt, max_tokens=3500))
            except Exception as e:
                data = None
            if isinstance(data, list):
                for e in data:
                    if isinstance(e, dict):
                        e["id"] = alias.get(str(e.get("id")).strip(), "unknown:" + str(e.get("id")))
                return job, data
        return job, None

    n = bad = 0
    with ThreadPoolExecutor(6) as ex:
        for (slug, prof, kind, items), data in ex.map(one, jobs):
            if data is None:
                ground(db, run_id, "evaluate", "no valid reply for a batch", f"{slug} {kind} {len(items)} items")
                continue
            want = {i for i, _ in items}
            for e in data:
                if not isinstance(e, dict) or e.get("id") not in want:
                    bad += 1
                    ground(db, run_id, "evaluate", "reply names an id that is not in the batch", f"{slug}: {str(e)[:120]}")
                    continue
                try:
                    rel = max(0, min(5, int(e.get("relevance"))))
                except Exception:
                    continue
                want.discard(e["id"])
                db.execute("INSERT OR REPLACE INTO evals VALUES(?,?,?,?,?,?)",
                           (run_id, e["id"], slug, rel, str(e.get("reason") or "")[:400], str(e.get("angle") or "")[:500]))
                n += 1
    db.commit()
    llm.flush_usage(db, run_id)
    log(f"  evaluate {'/'.join(kinds)}: {n} judgements, {bad} removed by the check, {len(jobs)} calls")
    return n
