#!/usr/bin/env python3
"""Make the research file of the desktop app: python3 scripts/make_feed.py OUT.zip

It takes the 21 day window of out/windows.json, keeps what the app shows, and adds small covers.
No video is in it: only links, numbers, our own words about each video, and a cover 240 pixels wide."""
import json, os, re, subprocess, sys, tempfile, zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "out")
NAME = re.compile(r"^thumbs/[A-Za-z0-9_.-]{1,160}\.jpg$")
EXAMPLES = 10  # the app shows 6; the rest take over when the first ones get too old


def video(v):
    thumb = v.get("thumbnail_url") or ""
    views = v.get("views") if v.get("views") is not None else (v.get("numbers") or {}).get("views")
    return {"id": v["id"], "platform": v["platform"], "url": v["url"], "author": (v.get("author") or "").strip()[:80], "title": (v.get("title") or "").strip()[:200],
            "thumb": thumb if NAME.match(thumb) and ".." not in thumb else None, "published_at": int(v["published_at"]), "views": views,
            "topic": v.get("vertical") or "general", "hook": (v.get("hook_quote") or "")[:200], "what": (v.get("what_happens") or "")[:300]}


def build(window, made_at):
    es = window["edit_styles"]
    refs = {r["id"]: r for r in es["references"] if r.get("published_at")}
    videos = lambda items, n=None: [video(v) for v in items if v.get("published_at")][:n]
    return {
        "schema": "app-feed/1", "generated_at": int(made_at),
        "formats": [{"format_id": f["format_id"], "format_label": f["format_label"], "topics": [t["label"] for t in f.get("verticals") or []], "median_views": f.get("median_views"),
                     "evidence": {k: f["evidence"].get(k) for k in ("status", "checked", "hits", "creators")},
                     "blueprint": {k: f["blueprint"].get(k) for k in ("hook_template", "visual_structure", "beats", "payoff")},
                     "examples": videos(f["examples"], EXAMPLES)} for f in window["formats"]["formats"]],
        "footage_types": [{k: t[k] for k in ("key", "label", "hint")} for t in es["footage_types"]],
        "edits": [{"style_id": s["style_id"], "footage": s["footage"], "label": s["label"], "proven": s["proven"] is True, "creators": s["creator_count"], "median_views": s["median_views"],
                   "typical_seconds": s["typical_seconds"], "mechanics": [{k: m[k] for k in ("key", "label", "step")} for m in s["mechanics"]],
                   "examples": videos([refs[i] for i in s["reference_ids"] if i in refs], EXAMPLES)} for s in es["styles"]],
        "videos": videos(window["videos"]["references"]),
    }


def every_video(doc):
    yield from doc["videos"]
    for card in doc["formats"] + doc["edits"]:
        yield from card["examples"]


def small_covers(names):
    """{name: JPEG bytes}, made by one call of sips (it comes with macOS), 427 pixels high: 240 wide for an upright video."""
    with tempfile.TemporaryDirectory() as d:
        for i in range(0, len(names), 200):
            subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "35", "-Z", "427", *names[i:i + 200], "--out", d], cwd=OUT, capture_output=True)
        out = {}
        for n in names:
            try:
                with open(os.path.join(d, os.path.basename(n)), "rb") as fh:
                    data = fh.read()
            except OSError:
                continue
            if data[:2] == b"\xff\xd8":
                out[n] = data
        return out


def main(path):
    with open(os.path.join(OUT, "windows.json"), encoding="utf8") as fh:
        doc = json.load(fh)
    feed = build(doc["windows"]["21"], doc["generated_at"])
    names = sorted({v["thumb"] for v in every_video(feed) if v["thumb"] and os.path.isfile(os.path.join(OUT, v["thumb"]))})
    covers = small_covers(names)
    for v in every_video(feed):
        if v["thumb"] not in covers:
            v["thumb"] = None
    with zipfile.ZipFile(path + ".tmp", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("feed.json", json.dumps(feed, ensure_ascii=False, separators=(",", ":")))
        for n, data in covers.items():
            z.writestr(n, data, zipfile.ZIP_STORED)
    os.replace(path + ".tmp", path)
    print(f"{len(feed['formats'])} formats, {len(feed['edits'])} edits, {len(feed['videos'])} videos, {len(covers)} covers, {os.path.getsize(path):,} bytes")


if __name__ == "__main__":
    main(sys.argv[1])
