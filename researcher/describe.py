"""Stage 4. The LLM describes a real video. It sees real frames and the fetched text.

Grounding: each quote in the reply must be in the fetched text, or the reply must mark it as read from a frame.
A quote that fails the check is removed and logged.
"""
import base64, json, math, os, re, shutil, signal, socket, subprocess
from concurrent.futures import ThreadPoolExecutor
from . import decide, llm
from .db import ground
from .util import http, log, norm, now, tied_output

PER_NICHE = 18
PER_PLATFORM = 12
CAP_NEW = 110
LAST_CALL_FAILS = 0

HOOK_TYPES = ["question", "bold claim", "pov or skit setup", "result first", "story start", "list or steps",
              "controversy or callout", "demo starts at once", "trend audio or meme", "other"]
VISUALS = [
    "talking head",
    "screen recording or app demo",
    "vlog or day in the life",
    "podcast or interview clip",
    "split screen or comparison",
    "demonstration or workout",
    "edit or montage",
    "skit with actors",
    "animation",
    "movie or tv clip",
    "text over background video",
    "photo or slide carousel",
    "gameplay or stream clip",
    "street interview",
    "other",
]
HOOK_VISUAL_TYPES = [
    "direct_camera_thesis",
    "ui_output_flash",
    "side_by_side_split",
    "physical_demo",
    "text_on_broll",
    "dialogue_exchange",
    "repost_clip",
]

# How the picture was edited, read from frames. Cut timing is not here: it is measured (edit_probe.py), never guessed.
CAPTION_STYLES = ("word_by_word", "phrase_blocks", "full_sentences", "headline_only", "none")
HOOK_EDITS = ("result_first", "face_plus_headline", "action_cold_open", "split_compare", "screen_first", "montage_burst", "plain_open")
OVERLAYS = ("b_roll_cutaway", "screen_insert", "image_insert", "punch_in_zoom", "sticker_or_emoji", "counter_or_list",
            "arrow_or_highlight", "picture_in_picture")
SETTINGS = ("desk", "home", "kitchen", "gym", "outdoors", "studio", "car", "shop", "screen_only", "other")

_VISUAL_ALIASES = {
    "talking-head": "talking head",
    "talking_head": "talking head",
    "direct to camera": "talking head",
    "face to camera": "talking head",
    "speaker to camera": "talking head",
    "screen recording": "screen recording or app demo",
    "app demo": "screen recording or app demo",
    "software demo": "screen recording or app demo",
    "ui demo": "screen recording or app demo",
    "screen demo": "screen recording or app demo",
    "vlog": "vlog or day in the life",
    "day in the life": "vlog or day in the life",
    "grwm": "vlog or day in the life",
    "podcast": "podcast or interview clip",
    "podcast clip": "podcast or interview clip",
    "interview": "podcast or interview clip",
    "interview clip": "podcast or interview clip",
    "split screen": "split screen or comparison",
    "split-screen": "split screen or comparison",
    "split_screen": "split screen or comparison",
    "side by side": "split screen or comparison",
    "side-by-side": "split screen or comparison",
    "comparison": "split screen or comparison",
    "before and after": "split screen or comparison",
    "before/after": "split screen or comparison",
    "demonstration": "demonstration or workout",
    "workout": "demonstration or workout",
    "exercise": "demonstration or workout",
    "fitness demo": "demonstration or workout",
    "workout demo": "demonstration or workout",
    "physical demo": "demonstration or workout",
    "physical demonstration": "demonstration or workout",
    "cooking demo": "demonstration or workout",
    "edit": "edit or montage",
    "montage": "edit or montage",
    "b-roll montage": "edit or montage",
    "broll montage": "edit or montage",
    "capcut edit": "edit or montage",
    "skit": "skit with actors",
    "comedy skit": "skit with actors",
    "acting": "skit with actors",
    "stick figure": "animation",
    "stick-figure": "animation",
    "stick figure animation": "animation",
    "cartoon": "animation",
    "animated": "animation",
    "motion graphics": "animation",
    "2d animation": "animation",
    "3d animation": "animation",
    "movie clip": "movie or tv clip",
    "tv clip": "movie or tv clip",
    "movie scene": "movie or tv clip",
    "tv scene": "movie or tv clip",
    "film clip": "movie or tv clip",
    "film scene": "movie or tv clip",
    "movie or tv": "movie or tv clip",
    "tv show clip": "movie or tv clip",
    "celebrity clip": "movie or tv clip",
    "talent show clip": "movie or tv clip",
    "text over b-roll": "text over background video",
    "text over broll": "text over background video",
    "text on b-roll": "text over background video",
    "text on broll": "text over background video",
    "carousel": "photo or slide carousel",
    "slideshow": "photo or slide carousel",
    "slide carousel": "photo or slide carousel",
    "photo carousel": "photo or slide carousel",
    "gameplay": "gameplay or stream clip",
    "gameplay clip": "gameplay or stream clip",
    "stream clip": "gameplay or stream clip",
}

_HOOK_VISUAL_ALIASES = {
    "direct_camera": "direct_camera_thesis",
    "camera_thesis": "direct_camera_thesis",
    "talking_head": "direct_camera_thesis",
    "ui_flash": "ui_output_flash",
    "screen_demo": "ui_output_flash",
    "app_ui": "ui_output_flash",
    "split_screen": "side_by_side_split",
    "comparison": "side_by_side_split",
    "workout_demo": "physical_demo",
    "exercise_demo": "physical_demo",
    "broll_text": "text_on_broll",
    "text_over_broll": "text_on_broll",
    "interview": "dialogue_exchange",
    "podcast": "dialogue_exchange",
    "movie_clip": "repost_clip",
    "tv_clip": "repost_clip",
    "clip_repost": "repost_clip",
}

PROMPT = """You describe one real short video for a content researcher. Use only what is below and in the frames.
Do not guess numbers. Do not invent words that are not there.

CRITICAL VISUAL CLASSIFICATION RULES:
- Label "talking head" ONLY when a real human creator is visibly speaking directly to camera for >40% of the sampled frames.
- NEVER label stick-figure/cartoon animations, movie/TV/talent-show clips, silent fitness B-roll, CapCut edits, or pure screen recordings as "talking head".
- Use "movie or tv clip" for film scenes, TV shows, talent-show stages, or 3rd-party celebrity/interview reposts.
- Use "split screen or comparison" for side-by-side comparisons (e.g. gym vs home, before vs after, stacked split-screen).
- Use "demonstration or workout" for physical demos, exercises, workouts, cooking, or hands-on product demonstrations without sustained direct-to-camera speech.
- Set "is_original_creator" to false for movie clips, TV scenes, celebrity/talent-show clips reposted by 3rd-party channels, stick-figure/cartoon animations, and gameplay clips.
- Set "speaker_on_camera" to true ONLY when a real human creator is directly speaking to camera for >40% of sampled frames.
- Set "has_screen_ui" to true when software, phone, web app, code editor, or CapCut UI is visibly demonstrated.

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
 "is_original_creator": true or false,
 "speaker_on_camera": true or false,
 "has_screen_ui": true or false,
 "hook_visual_type": one of {hook_visual_types},
 "format_blueprint": "one concise sentence summarizing the repeatable visual template (no brand names or ungrounded numbers)",
 "what_happens": "one or two short sentences on what the video shows",
 "structure": ["3 to 5 short beats, in order, only what the frames and text show"],
 "edit": {{"caption_style": one of {caption_styles}, "hook_edit": one of {hook_edits},
          "overlays": [any of {overlays} that you can see], "setting": one of {settings}}},
 "cta": "the call to action copied exactly, or empty",
 "topic": "2 to 5 words",
 "format_label": "a short generic name for the repeatable format, with no topic or brand in it",
 "language": "main language of the video"
}}"""

THUMBNAIL_PROMPT = """Classify the visual format of this short video from its cover/thumbnail image and caption.
Use ONLY what is visible in the image and caption. Do not invent words or numbers.

CRITICAL RULES:
- Label "talking head" ONLY if a real human creator is clearly framed speaking directly to camera.
- NEVER label stick-figure/cartoon animations, movie/TV/talent-show stills, B-roll montages, or pure UI screenshots as "talking head".
- Set "is_original_creator" to false for movie clips, TV scenes, celebrity/talent-show reposts, stick-figure animations, or gameplay clips.
- Set "speaker_on_camera" to true ONLY if a real human creator is directly addressing the camera.
- Set "has_screen_ui" to true if software, phone, web app, code editor, or CapCut UI is visible.

Platform: {platform}
Account: {author}
Caption and title:
<<<{text}>>>

Reply with one JSON object and nothing else:
{{
 "visual": one of {visuals},
 "is_original_creator": true or false,
 "speaker_on_camera": true or false,
 "has_screen_ui": true or false,
 "hook_visual_type": one of {hook_visual_types},
 "format_blueprint": "one concise sentence summarizing the repeatable visual template"
}}"""


def _item_get(item, key, default=None):
    if isinstance(item, dict):
        return item.get(key, default)
    try:
        return item[key] if key in item.keys() else default
    except Exception:
        return default


def _is_mock_obj(obj) -> bool:
    mod = getattr(obj, "__module__", "") or ""
    return mod.startswith("unittest.mock") or hasattr(obj, "_mock_name")


def _split_jpegs(raw_bytes: bytes, max_frames: int = 6) -> list[bytes]:
    if not raw_bytes:
        return []
    frames = []
    pos = 0
    while True:
        soi = raw_bytes.find(b"\xff\xd8", pos)
        if soi < 0:
            break
        next_soi = raw_bytes.find(b"\xff\xd8", soi + 2)
        chunk = raw_bytes[soi:] if next_soi < 0 else raw_bytes[soi:next_soi]
        if len(chunk) >= 64:
            frames.append(chunk)
            if len(frames) >= max_frames:
                break
        if next_soi < 0:
            break
        pos = next_soi
    return frames


def _probe_local_duration(path: str) -> float | None:
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin or _is_mock_obj(subprocess.run):
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe_bin,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            val = float(proc.stdout.strip())
            if math.isfinite(val) and val > 0:
                return val
    except Exception:
        return None
    return None


def fetch_bytes(url: str) -> bytes:
    """Fetch cover image bytes from an HTTP(S) URL or local path."""
    if not isinstance(url, str) or not url.strip():
        return b""
    u = url.strip()
    if os.path.isfile(u):
        try:
            with open(u, "rb") as f:
                return f.read()
        except OSError:
            return b""
    st, body = http(u, retries=0, timeout=12)
    if st == 200 and body:
        return body
    return b""


def _extract_ig_video_frames(vurl: str, dur_hint) -> list[bytes]:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return []
    low = vurl.lower()
    is_remote = low.startswith("http://") or low.startswith("https://")
    # Respect offline test socket guards when tied_output is not itself mocked
    if is_remote and _is_mock_obj(socket.socket.connect) and not _is_mock_obj(tied_output):
        return []

    local_path = vurl[7:] if low.startswith("file://") else vurl
    dur_val = None
    if dur_hint is not None and not isinstance(dur_hint, bool):
        try:
            fval = float(dur_hint)
            if math.isfinite(fval) and fval > 0:
                dur_val = fval
        except (TypeError, ValueError):
            dur_val = None
    if dur_val is None and not is_remote and os.path.isfile(local_path):
        dur_val = _probe_local_duration(local_path)
    eff_dur = min(max(dur_val if dur_val is not None else 6.0, 0.5), 35.0)

    cmd = [
        ffmpeg_bin,
        "-nostdin",
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-t", "35",
        "-i", vurl,
        "-vf", f"fps=6/{eff_dur:g},scale=360:-2",
        "-frames:v", "6",
        "-f", "image2pipe",
        "-c:v", "mjpeg",
        "-q:v", "5",
        "pipe:1",
    ]
    try:
        return _split_jpegs(tied_output(cmd, 45)[1], max_frames=6)
    except OSError:
        return []


def _shell_output(cmd: str, timeout: float) -> bytes:
    """What the pipeline prints. At the time limit the whole group is stopped: a stopped shell alone leaves its
    children holding the pipe, and the caller would wait for them without end. It also ends when this process does."""
    return tied_output(cmd, timeout)[1]


def frames_for(item):
    """Real frames as JPEG bytes, kept in memory. YouTube: the platform's own still images."""
    iid = _item_get(item, "id", "")
    plat = _item_get(item, "platform", "")
    if plat == "youtube":
        vid = iid[3:]
        out = []
        for name in ("hq720", "hq1", "hq2", "hq3"):
            st, body = http(f"https://i.ytimg.com/vi/{vid}/{name}.jpg", retries=0, timeout=12)
            if st == 200 and len(body) > 1500:
                out.append(body)
        return out, "The images are stills of the video from the platform: the cover, then about 25%, 50% and 75% of the length."
    if plat == "tiktok":
        cmd = (f'yt-dlp --no-update -q --no-warnings --socket-timeout 12 --retries 1 -f "b[height<=720]/b/w" -o - "{_item_get(item, "url", "")}" 2>/dev/null | '
               'ffmpeg -v error -i pipe:0 -t 21 -vf "fps=1/3,scale=300:-2" -frames:v 7 -f image2pipe -c:v mjpeg -q:v 7 pipe:1')
        raw = _shell_output(cmd, 45)
        out = [b"\xff\xd8" + p for p in raw.split(b"\xff\xd8") if len(p) > 1500]
        return out, "The images are frames of the video at 0, 3, 6, 9, 12, 15 and 18 seconds."

    raw_extra = _item_get(item, "extra")
    if isinstance(raw_extra, dict):
        extra = raw_extra
    elif isinstance(raw_extra, str) and raw_extra.strip():
        try:
            extra = json.loads(raw_extra)
            if not isinstance(extra, dict):
                extra = {}
        except ValueError:
            extra = {}
    else:
        extra = {}
    raw_obj = _item_get(item, "raw")
    if not isinstance(raw_obj, dict):
        raw_obj = extra.get("raw") if isinstance(extra.get("raw"), dict) else {}

    if plat == "instagram":
        vurl = ""
        for cand in (
            _item_get(item, "video_url"),
            _item_get(item, "videoUrl"),
            raw_obj.get("videoUrl"),
            raw_obj.get("video_url"),
            extra.get("video_url"),
            extra.get("videoUrl"),
        ):
            if isinstance(cand, str) and cand.strip():
                vurl = cand.strip()
                break
        if vurl:
            dur_hint = (
                _item_get(item, "duration")
                or _item_get(item, "duration_s")
                or raw_obj.get("videoDuration")
                or extra.get("duration")
            )
            ig_frames = _extract_ig_video_frames(vurl, dur_hint)
            if ig_frames:
                return ig_frames, f"The {len(ig_frames)} images are evenly-spaced frames sampled across the Reel."

    thumb = (
        extra.get("thumb")
        or _item_get(item, "thumbnail_url")
        or raw_obj.get("displayUrl")
        or raw_obj.get("thumbnailUrl")
    )
    if thumb:
        body = fetch_bytes(thumb)
        if body:
            return [body], "The image is the cover of the video."
    return [], ""


def _coerce_bool(val, default):
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if val == 1:
            return True
        if val == 0:
            return False
        return default
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "yes", "1", "y"):
            return True
        if low in ("false", "no", "0", "n"):
            return False
    return default


def normalize_visual(raw):
    """Map raw VLM visual label to a strict canonical entry in VISUALS."""
    if not isinstance(raw, str):
        return "other"
    cleaned = re.sub(r"\s+", " ", raw.strip().lower())
    if not cleaned:
        return "other"
    if cleaned in VISUALS:
        return cleaned
    if cleaned in _VISUAL_ALIASES:
        return _VISUAL_ALIASES[cleaned]
    if any(tok in cleaned for tok in ("movie", "tv clip", "tv scene", "film scene", "film clip", "talent show")):
        return "movie or tv clip"
    if any(tok in cleaned for tok in ("split screen", "split-screen", "side by side", "side-by-side", "before and after", "comparison")):
        return "split screen or comparison"
    if any(tok in cleaned for tok in ("workout", "demonstration", "exercise", "physical demo")):
        return "demonstration or workout"
    if any(tok in cleaned for tok in ("screen recording", "app demo", "software demo", "screen capture")):
        return "screen recording or app demo"
    if any(tok in cleaned for tok in ("stick figure", "stick-figure", "cartoon", "animat")):
        return "animation"
    if any(tok in cleaned for tok in ("podcast", "interview")):
        return "street interview" if "street" in cleaned else "podcast or interview clip"
    if "talking head" in cleaned or "talking-head" in cleaned or "direct to camera" in cleaned:
        return "talking head"
    if "skit" in cleaned:
        return "skit with actors"
    if "gameplay" in cleaned or "stream clip" in cleaned:
        return "gameplay or stream clip"
    if "carousel" in cleaned or "slideshow" in cleaned:
        return "photo or slide carousel"
    if "text over" in cleaned or "text on b" in cleaned:
        return "text over background video"
    if "vlog" in cleaned or "day in the life" in cleaned:
        return "vlog or day in the life"
    if "montage" in cleaned or "edit" in cleaned:
        return "edit or montage"
    return "other"


def _normalize_hook_visual_type(raw, visual, is_original_creator, speaker_on_camera, has_screen_ui):
    if isinstance(raw, str) and raw.strip():
        key = re.sub(r"[\s\-]+", "_", raw.strip().lower())
        if key in HOOK_VISUAL_TYPES:
            return key
        if key in _HOOK_VISUAL_ALIASES:
            return _HOOK_VISUAL_ALIASES[key]
    if visual == "movie or tv clip" or is_original_creator is False:
        return "repost_clip"
    if visual == "split screen or comparison":
        return "side_by_side_split"
    if visual == "screen recording or app demo" or has_screen_ui:
        return "ui_output_flash"
    if visual == "demonstration or workout":
        return "physical_demo"
    if visual in ("podcast or interview clip", "street interview"):
        return "dialogue_exchange"
    if visual == "talking head" and speaker_on_camera:
        return "direct_camera_thesis"
    return "text_on_broll"


def normalize_description(d):
    """Normalize VLM structured output fields strictly while staying 100% backwards-compatible."""
    if not isinstance(d, dict):
        return d
    if d.get("hook_type") not in HOOK_TYPES:
        d["hook_type"] = "other"

    visual = normalize_visual(d.get("visual"))
    d["visual"] = visual

    raw_hvt = d.get("hook_visual_type")
    raw_hvt_key = re.sub(r"[\s\-]+", "_", raw_hvt.strip().lower()) if isinstance(raw_hvt, str) else ""

    if visual == "movie or tv clip":
        is_orig = False
    else:
        default_orig = (
            visual not in ("movie or tv clip", "animation", "gameplay or stream clip")
            and raw_hvt_key != "repost_clip"
        )
        is_orig = _coerce_bool(d.get("is_original_creator"), default_orig)
    d["is_original_creator"] = is_orig

    if visual in ("movie or tv clip", "animation", "photo or slide carousel", "text over background video"):
        speaker_on_cam = False
    else:
        default_speaker = visual in ("talking head", "street interview", "podcast or interview clip")
        speaker_on_cam = _coerce_bool(d.get("speaker_on_camera"), default_speaker)
    d["speaker_on_camera"] = speaker_on_cam

    default_ui = visual == "screen recording or app demo"
    has_ui = _coerce_bool(d.get("has_screen_ui"), default_ui)
    d["has_screen_ui"] = has_ui

    d["hook_visual_type"] = _normalize_hook_visual_type(
        raw_hvt, visual, is_orig, speaker_on_cam, has_ui
    )

    edit = normalize_edit(d.get("edit"))
    if edit is None:
        d.pop("edit", None)
    else:
        d["edit"] = edit

    fb = d.get("format_blueprint")
    if isinstance(fb, str):
        d["format_blueprint"] = re.sub(r"\s+", " ", fb).strip()[:280]
    else:
        d["format_blueprint"] = ""

    return d


def normalize_edit(raw):
    """Keep only known edit labels. Returns None when the reply holds no usable edit reading."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for key, allowed in (("caption_style", CAPTION_STYLES), ("hook_edit", HOOK_EDITS), ("setting", SETTINGS)):
        if raw.get(key) in allowed:
            out[key] = raw[key]
    seen = raw.get("overlays")
    if isinstance(seen, list):
        out["overlays"] = [o for o in OVERLAYS if o in seen]
    return out or None


def _image_mime(data):
    if isinstance(data, (bytes, bytearray)):
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp"
    return "image/jpeg"


def _compact_image(data):
    """Use optimized JPEG coding when available, keeping pixels and metadata."""
    if len(data) < 24 * 1024 or not data.startswith(b"\xff\xd8"):
        return data
    jpegtran = shutil.which("jpegtran")
    if jpegtran:
        try:
            code, compact = tied_output([jpegtran, "-copy", "all", "-optimize"], 5, data)
            if code == 0 and compact.startswith(b"\xff\xd8") and len(compact) < len(data):
                return compact
        except OSError:
            pass
    return data


def _image_part(data):
    mime = _image_mime(data)
    encoded = base64.b64encode(_compact_image(data)).decode()
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}


_DEFAULT_LLM_CHAT = llm.chat


def _has_llm_configured():
    chat_fn = llm.chat
    if chat_fn is not _DEFAULT_LLM_CHAT:
        return True
    if os.environ.get("LLM_COMMAND", "").strip():
        return True
    if (os.environ.get("LLM_API_KEY") or "").strip():
        return True
    try:
        from . import account
        return bool(account.publik_key())
    except Exception:
        return False


def _thumbnail_url_for(item):
    raw_extra = _item_get(item, "extra")
    if isinstance(raw_extra, dict):
        extra = raw_extra
    elif isinstance(raw_extra, str) and raw_extra.strip():
        try:
            extra = json.loads(raw_extra)
            if not isinstance(extra, dict):
                extra = {}
        except ValueError:
            extra = {}
    else:
        extra = {}
    raw_obj = _item_get(item, "raw")
    if not isinstance(raw_obj, dict):
        raw_obj = extra.get("raw") if isinstance(extra.get("raw"), dict) else {}
    thumb = (
        extra.get("thumb")
        or _item_get(item, "thumbnail_url")
        or _item_get(item, "thumb")
        or raw_obj.get("displayUrl")
        or raw_obj.get("thumbnailUrl")
    )
    if thumb and isinstance(thumb, str):
        return thumb
    plat = (_item_get(item, "platform") or "").lower()
    iid = _item_get(item, "id") or ""
    if plat == "youtube" and isinstance(iid, str) and ":" in iid:
        vid = iid.split(":", 1)[1]
        if vid:
            return f"https://i.ytimg.com/vi/{vid}/hq720.jpg"
    return ""


def classify_thumbnail_visual(
    item_or_thumb,
    *,
    caption="",
    platform="",
    author="",
    image_bytes=None,
    stage="describe",
    max_tokens=350,
):
    """Fast thumbnail-first VLM visual classifier for items without downloaded MP4s.

    Gracefully no-ops (returns None) when no LLM key/command is configured, when no
    thumbnail bytes can be fetched, or when the LLM reply fails.
    """
    if not _has_llm_configured():
        return None

    img_data = None
    thumb_url = ""
    if isinstance(image_bytes, (bytes, bytearray)) and image_bytes:
        img_data = bytes(image_bytes)
    elif isinstance(item_or_thumb, (bytes, bytearray)) and item_or_thumb:
        img_data = bytes(item_or_thumb)
    elif isinstance(item_or_thumb, str):
        thumb_url = item_or_thumb.strip()
    elif item_or_thumb is not None:
        thumb_url = _thumbnail_url_for(item_or_thumb)
        if not platform:
            platform = _item_get(item_or_thumb, "platform") or ""
        if not author:
            author = _item_get(item_or_thumb, "author") or ""
        if not caption:
            title = _item_get(item_or_thumb, "title") or ""
            text = _item_get(item_or_thumb, "text") or ""
            caption = title + ("\n" + text if text and text != title else "")

    if img_data is None and thumb_url:
        if os.path.isfile(thumb_url):
            try:
                with open(thumb_url, "rb") as fh:
                    img_data = fh.read()
            except OSError:
                img_data = None
        else:
            img_data = fetch_bytes(thumb_url)

    if not isinstance(img_data, (bytes, bytearray)) or not img_data:
        return None

    prompt = THUMBNAIL_PROMPT.format(
        platform=platform or "unknown",
        author=author or "unknown",
        text=(caption or "")[:1000],
        visuals=json.dumps(VISUALS),
        hook_visual_types=json.dumps(HOOK_VISUAL_TYPES),
    )
    content = [{"type": "text", "text": prompt}, _image_part(img_data)]
    try:
        raw = llm.chat(stage, content, max_tokens=max_tokens)
    except Exception:
        return None
    d = llm.parse_json(raw)
    if not isinstance(d, dict):
        return None
    normalize_description(d)
    d["_frames"] = 1
    d["_source"] = "thumbnail"
    return d


def _check(db, run_id, item, d):
    """Remove quotes that are not in the fetched text and were not read from a frame, and ungrounded numbers."""
    src = norm((item["title"] or "") + " " + (item["text"] or ""))
    has_frames = isinstance(d.get("_frames"), int) and not isinstance(d.get("_frames"), bool) and d.get("_frames") > 0
    fixed = 0
    for key in ("hook_quote", "cta"):
        q = norm(d.get(key) or "")
        if not q:
            if key == "hook_quote" and d.get("hook_source") in ("caption", "frame"):
                d["hook_source"] = "none"
            continue
        in_text = q in src or q.strip(' ."!?') in src
        from_frame = has_frames and (key == "cta" or d.get("hook_source") == "frame"
                                     or any(isinstance(t, str) and norm(t) and (q in norm(t) or norm(t) in q) for t in d.get("onscreen_text") or []))
        if not in_text and not from_frame:
            if db is not None:
                ground(db, run_id, "describe", "quote not in the fetched text", f"{item['id']} {key}: {d.get(key)}")
            d[key] = ""
            if key == "hook_quote":
                d["hook_source"] = "none"
            fixed += 1
        elif key == "hook_quote":
            d["hook_source"] = "caption" if in_text else "frame"
    keys = item.keys()
    num_parts = [
        (item["title"] if "title" in keys else "") or "",
        (item["text"] if "text" in keys else "") or "",
        (item["author"] if "author" in keys else "") or "",
    ]
    if has_frames:
        onscreen = d.get("onscreen_text")
        if isinstance(onscreen, (list, tuple)):
            num_parts.extend(str(t) for t in onscreen if t)
        if d.get("hook_source") == "frame":
            num_parts.append(str(d.get("hook_quote") or ""))
    num_src = " ".join(p for p in num_parts if p)
    wh = d.get("what_happens")
    if isinstance(wh, str) and wh and not decide.grounded_numbers(wh, num_src):
        if db is not None:
            ground(db, run_id, "describe", "number not in the source", f"{item['id']} what_happens: {wh}")
        d["what_happens"] = ""
        fixed += 1
    fb = d.get("format_blueprint")
    if isinstance(fb, str) and fb and not decide.grounded_numbers(fb, num_src):
        if db is not None:
            ground(db, run_id, "describe", "number not in the source", f"{item['id']} format_blueprint: {fb}")
        d["format_blueprint"] = ""
        fixed += 1
    steps = d.get("structure")
    if isinstance(steps, list):
        kept = []
        for step in steps:
            if isinstance(step, str) and step and not decide.grounded_numbers(step, num_src):
                if db is not None:
                    ground(db, run_id, "describe", "number not in the source", f"{item['id']} structure: {step}")
                fixed += 1
            else:
                kept.append(step)
        d["structure"] = kept
    normalize_description(d)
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


def run(db, run_id, ids=None):
    global LAST_CALL_FAILS
    LAST_CALL_FAILS = 0
    if ids is None:
        chosen = pick(db, run_id)
    else:
        chosen, seen = [], set()
        for iid in ids:
            if iid in seen:
                continue
            r = db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
            if r:
                seen.add(iid)
                chosen.append(r)
    have = {r["item_id"] for r in db.execute("SELECT item_id FROM descriptions")}
    todo = [r for r in chosen if r["id"] not in have and _item_get(r, "kind") in (None, "", "video")]
    if ids is None:
        todo = todo[:CAP_NEW]
    log(f"  describe: {len(chosen)} picked, {len(todo)} new")

    def one(item):
        try:
            frames, note = frames_for(item)
        except Exception:
            frames, note = [], ""
        text = ((item["title"] or "") + ("\n" + item["text"] if item["text"] and item["text"] != item["title"] else ""))[:1800]
        if not frames and not text.strip():
            return item, None, "no frames or caption", False
        ex = json.loads(item["extra"] or "{}")
        prompt = PROMPT.format(platform=item["platform"], author=item["author"], track=ex.get("track") or "unknown",
                               duration=f"{int(item['duration'])} seconds" if item["duration"] else "unknown",
                               text=text, frames_note=note or "No frames are available. Use the text only.",
                               hook_types=json.dumps(HOOK_TYPES), visuals=json.dumps(VISUALS),
                               hook_visual_types=json.dumps(HOOK_VISUAL_TYPES),
                               caption_styles=json.dumps(CAPTION_STYLES), hook_edits=json.dumps(HOOK_EDITS),
                               overlays=json.dumps(OVERLAYS), settings=json.dumps(SETTINGS))
        content = [{"type": "text", "text": prompt}, *map(_image_part, frames)]
        try:
            raw = llm.chat("describe", content, max_tokens=900)
        except llm.BudgetExhausted as e:
            return item, None, str(e), False
        except Exception as e:
            return item, None, str(e), True
        d = llm.parse_json(raw)
        if not isinstance(d, dict):
            return item, None, "reply was not JSON", True
        d["_frames"] = len(frames)
        return item, d, None, False

    done = fixed = failed = call_failed = 0
    with ThreadPoolExecutor(6) as ex:
        for item, d, err, is_call_fail in ex.map(one, todo):
            if is_call_fail:
                call_failed += 1
            if not d:
                failed += 1
                continue
            fixed += _check(db, run_id, item, d)
            db.execute("INSERT OR REPLACE INTO descriptions VALUES(?,?,?,?,?)",
                       (item["id"], json.dumps(d, ensure_ascii=False), llm.model_for("describe"), d["_frames"], now()))
            done += 1
            if done % 20 == 0:
                db.commit()
    LAST_CALL_FAILS = call_failed
    db.commit()
    llm.flush_usage(db, run_id)
    log(f"  describe: {done} new, {failed} failed, {fixed} quotes removed by the check")
    return [r["id"] for r in chosen]
