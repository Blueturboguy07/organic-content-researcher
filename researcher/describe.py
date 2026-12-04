"""Stage 4. The LLM describes a real video. It sees real frames and the fetched text.

Grounding: each quote in the reply must be in the fetched text, or the reply must mark it as read from a frame.
A quote that fails the check is removed and logged.
"""
import base64, json, subprocess
from concurrent.futures import ThreadPoolExecutor
from . import llm
from .db import ground
from .util import http, log, norm, now

PER_NICHE = 18
PER_PLATFORM = 12
CAP_NEW = 110

HOOK_TYPES = ["question", "bold claim", "pov or skit setup", "result first", "story start", "list or steps",
              "controversy or callout", "demo starts at once", "trend audio or meme", "other"]
VISUALS = ["talking head", "skit with actors", "screen recording or app demo", "text over background video",
           "photo or slide carousel", "podcast or interview clip", "gameplay or stream clip", "edit or montage",
           "street interview", "vlog or day in the life", "animation", "other"]

PROMPT = """You describe one real short video for a content researcher. Use only what is below and in the frames.
Do not guess numbers. Do not invent words that are not there.

Platform: {platform}
Account: {author}
Length: {duration}
Audio track: {track}
Caption and title (fetched):
<<<{text}>>>
{frames_note}

Reply with one JSON object and nothing else:
{{
 "hook_quote": "the first words a viewer reads or hears, copied exactly, or empty",
 "hook_source": "caption" or "frame" or "none",
 "onscreen_text": ["text that you read in the frames, copied exactly"],
 "hook_type": one of {hook_types},
 "visual": one of {visuals},
 "what_happens": "one or two short sentences on what the video shows",
 "structure": ["3 to 5 short beats, in order, only what the frames and text show"],
 "cta": "the call to action copied exactly, or empty",
 "topic": "2 to 5 words",
 "format_label": "a short generic name for the repeatable format, with no topic or brand in it",
 "language": "main language of the video"
}}"""


def frames_for(item):
    """Real frames as JPEG bytes, kept in memory. YouTube: the platform's own still images."""
    iid = item["id"]
    if item["platform"] == "youtube":
        vid = iid[3:]
        out = []
        for name in ("hq720", "hq1", "hq2", "hq3"):
            st, body = http(f"https://i.ytimg.com/vi/{vid}/{name}.jpg", retries=0, timeout=12)
            if st == 200 and len(body) > 1500:
                out.append(body)
        return out, "The images are stills of the video from the platform: the cover, then about 25%, 50% and 75% of the length."
    if item["platform"] == "tiktok":
        cmd = (f'yt-dlp --no-update -q --no-warnings -f "b[height<=720]/b/w" -o - "{item["url"]}" 2>/dev/null | '
               'ffmpeg -v error -i pipe:0 -t 21 -vf "fps=1/3,scale=300:-2" -frames:v 7 -f image2pipe -c:v mjpeg -q:v 7 pipe:1')
        try:
            raw = subprocess.run(cmd, shell=True, capture_output=True, timeout=75).stdout
        except subprocess.TimeoutExpired:
            raw = b""
        out = [b"\xff\xd8" + p for p in raw.split(b"\xff\xd8") if len(p) > 1500]
        return out, "The images are frames of the video at 0, 3, 6, 9, 12, 15 and 18 seconds."
    thumb = json.loads(item["extra"] or "{}").get("thumb")
    if thumb:
        st, body = http(thumb, retries=0, timeout=12)
        if st == 200 and len(body) > 1500:
            return [body], "The image is the cover of the video."
    return [], ""


def _check(db, run_id, item, d):
    """Remove quotes that are not in the fetched text and were not read from a frame."""
    src = norm((item["title"] or "") + " " + (item["text"] or ""))
    fixed = 0
    for key in ("hook_quote", "cta"):
        q = norm(d.get(key) or "")
        if not q:
            continue
        in_text = q in src or q.strip(' ."!?') in src
        from_frame = d.get("_frames", 0) > 0 and (key == "cta" or d.get("hook_source") == "frame"
                                                  or any(q in norm(t) or norm(t) in q for t in d.get("onscreen_text") or []))
        if not in_text and not from_frame:
            ground(db, run_id, "describe", "quote not in the fetched text", f"{item['id']} {key}: {d.get(key)}")
            d[key] = ""
            fixed += 1
        elif key == "hook_quote":
            d["hook_source"] = "caption" if in_text else "frame"
    if d.get("hook_type") not in HOOK_TYPES:
        d["hook_type"] = "other"
    if d.get("visual") not in VISUALS:
        d["visual"] = "other"
    return fixed


def pick(db, run_id):
    rows = db.execute("""SELECT i.*, sc.perf FROM scores sc JOIN items i ON i.id=sc.item_id
                         WHERE sc.run_id=? ORDER BY sc.perf DESC""", (run_id,)).fetchall()
    chosen, seen, per = [], set(), {}

    def add(r, key, cap):
        if r["id"] in seen or per.get(key, 0) >= cap:
            return
        per[key] = per.get(key, 0) + 1
        seen.add(r["id"])
        chosen.append(r)
    for r in rows:
        for n in json.loads(r["niches"] or "[]"):
            add(r, "n:" + n + ":" + r["platform"], PER_NICHE)
    for r in rows:
        add(r, "p:" + r["platform"], PER_PLATFORM + per.get("p:" + r["platform"], 0) * 0)
    for r in db.execute("SELECT i.*, NULL AS perf FROM items i WHERE platform='instagram' AND last_run=? AND extra LIKE '%\"seed\": true%'", (run_id,)):
        if r["id"] not in seen:
            seen.add(r["id"])
            chosen.append(r)
    return chosen


def run(db, run_id):
    chosen = pick(db, run_id)
    have = {r["item_id"] for r in db.execute("SELECT item_id FROM descriptions")}
    todo = [r for r in chosen if r["id"] not in have][:CAP_NEW]
    log(f"  describe: {len(chosen)} picked, {len(todo)} new")

    def one(item):
        try:
            frames, note = frames_for(item)
        except Exception:
            frames, note = [], ""
        ex = json.loads(item["extra"] or "{}")
        text = ((item["title"] or "") + ("\n" + item["text"] if item["text"] and item["text"] != item["title"] else ""))[:1800]
        prompt = PROMPT.format(platform=item["platform"], author=item["author"], track=ex.get("track") or "unknown",
                               duration=f"{int(item['duration'])} seconds" if item["duration"] else "unknown",
                               text=text, frames_note=note or "No frames are available. Use the text only.",
                               hook_types=json.dumps(HOOK_TYPES), visuals=json.dumps(VISUALS))
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(f).decode()}} for f in frames]
        try:
            d = llm.parse_json(llm.chat("describe", content, max_tokens=700))
        except Exception as e:
            return item, None, str(e)
        if not isinstance(d, dict):
            return item, None, "reply was not JSON"
        d["_frames"] = len(frames)
        return item, d, None

    done = fixed = failed = 0
    with ThreadPoolExecutor(6) as ex:
        for item, d, err in ex.map(one, todo):
            if not d:
                failed += 1
                continue
            fixed += _check(db, run_id, item, d)
            db.execute("INSERT OR REPLACE INTO descriptions VALUES(?,?,?,?,?)",
                       (item["id"], json.dumps(d, ensure_ascii=False), llm.model_for("describe"), d["_frames"], now()))
            done += 1
            if done % 20 == 0:
                db.commit()
    db.commit()
    llm.flush_usage(db, run_id)
    log(f"  describe: {done} new, {failed} failed, {fixed} quotes removed by the check")
    return [r["id"] for r in chosen]
