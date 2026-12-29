"""Repeatable Viral Format Discovery & Consistency Engine.

A Format is NOT a single viral video or an erratic one-off spike. A Format is the same
structural video type consistently clearing >= 50,000 views within a recent window
(see recency.py), either across multiple episodes for one creator OR across multiple
creators in a niche. Every format also gets a saturation reading (see saturation.py), and
formats are ranked by opportunity: consistency adjusted for how much room is left.

Pure Python standard library only. Deterministic: no network, no external ML deps.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import time

from . import archetypes, evidence, recency, saturation, verticals
from .util import unescape_text

DEFAULT_MAX_AGE_DAYS = recency.DEFAULT_MAX_AGE_DAYS
MAX_ALLOWED_AGE_DAYS = recency.HARD_MAX_AGE_DAYS
FORMAT_MIN_VIEWS = 50_000
MIN_SINGLE_CREATOR_EPISODES = 3
MIN_CROSS_CREATOR_ACCOUNTS = 2
MIN_CROSS_CREATOR_EPISODES = 3
MIN_HIT_RATE_50K = 0.60
MAX_EXAMPLES_PER_FORMAT = 6
SCHEMA = "formats/1"
_WHITESPACE_RE = re.compile(r"\s+")

_VALID_VLM_VISUALS = frozenset({
    "talking head",
    "skit with actors",
    "screen recording or app demo",
    "text over background video",
    "photo or slide carousel",
    "podcast or interview clip",
    "gameplay or stream clip",
    "edit or montage",
    "street interview",
    "vlog or day in the life",
    "animation",
    "demonstration or workout",
    "split screen or comparison",
    "other",
})

_NATIVE_DIALOGUE_VISUALS = frozenset({
    "podcast or interview clip",
    "street interview",
    "gameplay or stream clip",
})

# Compiled structural hook pattern detectors (ordered by structural specificity)
_HOOK_DIALOGUE_RE = re.compile(
    r"\b(?:podcast|podcasts|(?<!job\s)(?<!mock\s)interview(?!\s+(?:prep|practi[cs]e|tips?|questions?|answers?|help|coach|cheat|process|skills?|ready|assistant|app)\b)|"
    r"co-?host|host\s+and\s+guest|podcast\s+guest|debate|stream\s+clip|livestream\s+clip|"
    r"q\s*&\s*a\s+with)\b",
    re.IGNORECASE,
)

# Words that name a recorded conversation. "I got ready for my interview" does not.
_RECORDED_TALK_RE = re.compile(
    r"\b(?:podcasts?|co-?host|host\s+and\s+guest|debate|panel(?!\s+interview)|fireside|(?:live)?stream\s+clip|q\s*&\s*a\s+with|"
    r"(?:street|full|exclusive|celebrity)\s+interview|interview\s+(?:with|clip)|interview(?:s|ed|ing)\s+\w+)\b",
    re.IGNORECASE,
)

# The speaker's own interview, for a job or a school. It is taken out before the words above are looked for.
_OWN_INTERVIEW_RE = re.compile(
    r"\b(?:(?:my|your|our)(?!\s+interview\s+with)|(?:get|gets|getting|got)\s+ready\s+for|prep(?:s|ar\w+|ping)?\s+for|practi[cs]\w+|rehears\w+|"
    r"pass(?:ed|es|ing)?|ace[ds]?|acing|nail(?:ed|ing|s)?|fail(?:ed|ing|s)?|bomb(?:ed|ing|s)?)\s+"
    r"(?:(?!podcast|debate|street|stream)[\w'-]+\s+){0,5}?interview(?:s|ing)?\b(?:\s+with\b)?",
    re.IGNORECASE,
)

_HOOK_BEFORE_AFTER_VERSUS_RE = re.compile(
    r"\b(?:vs\.?|versus|before\s*(?:and|&|/|vs\.?)\s*after|after\s*/\s*before|"
    r"gym\s+or\s+home|home\s+or\s+gym|side[\s-]by[\s-]side|comparison|"
    r"cheap\s+vs|manual\s+vs|old\s+way\s+vs|expected\s+vs|reality\s+vs|"
    r"switched\s+from\b.*\bto)\b",
    re.IGNORECASE,
)

_HOOK_BUILD_IN_PUBLIC_RE = re.compile(
    r"(?:\$\s*\d[\d,.]*\s*[kKmMbB]?\s*(?:/\s*(?:mo|month|yr|year|day|week)\b|"
    r"per\s+(?:month|day|week|year)\b|a\s+(?:month|day|week)\b|mrr\b|arr\b|(?:in\s+)?revenue\b|(?:in\s+)?profit\b|(?:in\s+)?sales\b)|"
    r"\b(?:i|we)\s+built\b|\bbuild(?:ing)?\s+in\s+public\b|\bworkflow\b|\bworkflows\b|"
    r"\b(?:mrr|arr)\b|\blaunched\s+(?:my|our|an?)\b|\brevenue\s+proof\b|"
    r"\bapp\s+demo\b|\bautomate[ds]?\b|\bautomation\b|\bsolo\s+founder\b|\bindie\s+hacker\b)",
    re.IGNORECASE,
)

_HOOK_STEP_BY_STEP_TUTORIAL_RE = re.compile(
    r"\b(?:how\s+to\b|step[\s-]by[\s-]step\b|[a-z0-9]+\s+101\b|tutorial\b|tutorials\b|"
    r"walkthrough\b|beginner'?s?\s+guide\b|how\s+i\s+(?:edit|make|create|use|set\s+up|fix|film|shoot)\b|"
    r"editing\s+(?:tutorial|guide|101|trick|tricks|hack|hacks)\b|full\s+guide\b)",
    re.IGNORECASE,
)

_HOOK_NUMBERED_LIST_RE = re.compile(
    r"\b(?:\d{1,2}\s+(?:mistakes?|exercises?|moves?|tips?|ways?|things?|habits?|signs?|"
    r"steps?|reasons?|rules?|prompts?|tools?|hacks?|secrets?|lessons?|edits?|ideas?|"
    r"tricks?|frameworks?|foods?|meals?|drills?|apps?|hooks?|red\s+flags?|green\s+flags?)\b|"
    r"top\s+\d{1,2}\b|\d{1,2}\s+(?:best|worst)\b)",
    re.IGNORECASE,
)

_HOOK_CONTRARIAN_CALLOUT_RE = re.compile(
    r"\b(?:stop\s+(?:doing|using|making|buying|wasting|eating|training|posting|saying)\b|"
    r"truth\s+about\b|is\s+not\s+enough\b|isn'?t\s+enough\b|nobody\s+talks\s+about\b|"
    r"unpopular\s+opinion\b|you'?re\s+doing\b.*\bwrong\b|wrong\s+way\b|"
    r"never\s+do\b|don'?t\s+do\b|biggest\s+(?:lie|myth|trap|mistake)\b|hard\s+truth\b|"
    r"why\s+(?:your|most)\b.*\b(?:fail|fails|failing|doesn'?t|don'?t|isn'?t)\b|"
    r"overrated\b|myth\s+busted\b)",
    re.IGNORECASE,
)

# "4 min" and "routine" alone prove nothing: a dessert takes 4 minutes too. The words must name exercise.
_HOOK_GUIDED_ROUTINE_RE = re.compile(
    r"\b(?:workouts?|hiit|pilates|calisthenics|full[\s-]body|warm[\s-]?up|cool[\s-]?down|mobility|"
    r"stretch(?:es|ing)?|sets?\s+of\s+\d+|reps|abs\s+(?:session|circuit)|(?:abs|core|leg|glute|cardio|gym|yoga|fitness|exercise)\s+(?:routine|circuit)|"
    r"(?:lose|flatten|burn)\s+(?:\w+\s+){0,2}(?:belly|fat)|exercises?)\b",
    re.IGNORECASE,
)

_FORMAT_LABELS: dict[tuple[str, str], str] = {
    ("ugc", "guided_routine"): "Guided Home Workout Routine (UGC)",
    ("ugc", "numbered_list"): "Numbered Tips / Moves Breakdown (UGC)",
    ("ugc", "contrarian_callout"): "Contrarian Creator Callout (UGC)",
    ("ugc", "build_in_public_proof"): "Creator Build & Results Proof (UGC)",
    ("ugc", "before_after_versus"): "Before vs After / Side-by-Side Comparison (UGC)",
    ("ugc", "step_by_step_tutorial"): "Step-by-Step Creator Tutorial (UGC)",
    ("ugc", "dialogue_clip"): "Creator Conversation / Interview (UGC)",
    ("ugc", "direct_story"): "In-the-Moment Creator Story (UGC)",
    ("talking_head", "numbered_list"): "Numbered Framework / Mistakes Breakdown (Talking Head)",
    ("talking_head", "contrarian_callout"): "Contrarian Thesis / Myth Callout (Talking Head)",
    ("talking_head", "build_in_public_proof"): "Founder Numbers & Proof Breakdown (Talking Head)",
    ("talking_head", "before_after_versus"): "Side-by-Side Strategy Comparison (Talking Head)",
    ("talking_head", "step_by_step_tutorial"): "Step-by-Step Tactical Walkthrough (Talking Head)",
    ("talking_head", "guided_routine"): "Guided Habit / Routine Breakdown (Talking Head)",
    ("talking_head", "dialogue_clip"): "Speaker Q&A / Commentary Take (Talking Head)",
    ("talking_head", "direct_story"): "Direct-to-Camera Authority Story (Talking Head)",
    ("product_demo", "build_in_public_proof"): "Build-in-Public Revenue / App Proof (Product Demo)",
    ("product_demo", "step_by_step_tutorial"): "Step-by-Step Editing / Tool Tutorial (Product Demo)",
    ("product_demo", "before_after_versus"): "Before vs After Workflow Comparison (Product Demo)",
    ("product_demo", "numbered_list"): "Numbered Use-Case Playbook (Product Demo)",
    ("product_demo", "contrarian_callout"): "Manual Pain vs Automated Fix Callout (Product Demo)",
    ("product_demo", "guided_routine"): "Daily Tool Stack & Workflow Routine (Product Demo)",
    ("product_demo", "dialogue_clip"): "Live Product Demo Interview (Product Demo)",
    ("product_demo", "direct_story"): "Tool Shown Working (Product Demo)",
    ("viral_clip", "dialogue_clip"): "Host-Guest Podcast Take (Viral Clip)",
    ("viral_clip", "contrarian_callout"): "Polarizing Podcast / Interview Callout (Viral Clip)",
    ("viral_clip", "numbered_list"): "Numbered Podcast / Interview Takeaways (Viral Clip)",
    ("viral_clip", "build_in_public_proof"): "Founder Podcast Revenue / Proof Clip (Viral Clip)",
    ("viral_clip", "before_after_versus"): "Debate / Versus Conversation Clip (Viral Clip)",
    ("viral_clip", "step_by_step_tutorial"): "Expert How-To Podcast Clip (Viral Clip)",
    ("viral_clip", "guided_routine"): "Expert Routine Discussion Clip (Viral Clip)",
    ("viral_clip", "direct_story"): "Unfiltered Conversation Story Clip (Viral Clip)",
    ("b_roll_edit", "direct_story"): "Captioned B-Roll Story (B-Roll Edit)",
    ("b_roll_edit", "numbered_list"): "Numbered List over B-Roll (B-Roll Edit)",
    ("b_roll_edit", "step_by_step_tutorial"): "How-To over B-Roll (B-Roll Edit)",
    ("b_roll_edit", "contrarian_callout"): "Myth Callout over B-Roll (B-Roll Edit)",
    ("b_roll_edit", "before_after_versus"): "Before vs After Montage (B-Roll Edit)",
    ("b_roll_edit", "build_in_public_proof"): "Results Montage (B-Roll Edit)",
    ("b_roll_edit", "guided_routine"): "Routine Montage (B-Roll Edit)",
}

_ARCHETYPE_DISPLAY = {
    "ugc": "UGC",
    "talking_head": "Talking Head",
    "product_demo": "Product Demo",
    "viral_clip": "Viral Clip",
    "b_roll_edit": "B-Roll Edit",
}

_HOOK_TEMPLATES: dict[str, str] = {
    "numbered_list": "Open immediately with a concrete count + specific stakes: '[N] mistakes/moves/steps for [desired outcome]'.",
    "contrarian_callout": "Challenge a default belief in 0-2s: 'Stop doing [common habit]. Here is why [mechanism] actually works.'",
    "build_in_public_proof": "Lead with verifiable outcome proof in 0-3s: 'I built [tool/workflow] and hit [$X / result] in [timeframe]' while showing live UI/output.",
    "before_after_versus": "Frame an instant visual contrast in 0-2s: '[Option A / Before] vs [Option B / After]' Show both at once, or the better one first.",
    "step_by_step_tutorial": "Promise a reproducible outcome in 0-3s: 'How to [specific result] step-by-step in [short duration]' and jump straight into step 1.",
    "guided_routine": "State the exact routine parameters up front: '[Duration / Rounds] [goal] routine you can follow right now'.",
    "dialogue_clip": "Cold-open mid-claim on the sharpest host/guest revelation or tension question with zero intro preamble.",
    "direct_story": "Open in-action on camera with a specific personal moment, live context, and clear payoff tension in the first 3 seconds.",
}

# The general templates assume a person on camera. These types open differently.
_HOOK_TEMPLATES_BY_TYPE: dict[tuple[str, str], str] = {
    ("b_roll_edit", "direct_story"): "Open on your strongest shot with one line of text that starts the story: '[Time] after [change]' or '[N] things nobody told me about [topic]'.",
    ("product_demo", "direct_story"): "Open on the screen already doing the useful thing, and name the result in the first line.",
    ("talking_head", "direct_story"): "Open on your face mid-sentence with one specific moment or symptom the viewer knows, before you say who you are.",
}

_HANDS_ON_HOOK = "Start with your hands already on the most satisfying step. No greeting. One line of text names the result."

# What to film, never how to cut it. Cutting is the job of edit_styles.py.
_VISUAL_STRUCTURE_GUIDES: dict[str, str] = {
    "talking_head_cam": "Film yourself close, at eye level, facing the camera, in one place with light on your face. Keep the proof (a photo, the object) in reach so you can hold it up.",
    "screen_ui_demo": "Record the screen doing the real job, from the first tap to the finished output. Make the text in the app large enough to read on a phone.",
    "talk_and_screen": "Film yourself talking to the camera, and record the screen doing the real job from start to finished output.",
    "demo_in_action": "Film your hands or body doing the real thing, close up, from start to result. Get the finished result as its own shot.",
    "dialogue_split": "Film each person close, on their own camera or side. Ask one question that gets a strong answer.",
    "side_by_side": "Film both versions from the same angle and in the same light, so the difference is the only change.",
    "b_roll_captioned": "Film short, steady shots of the place, the object or the work. Take one shot for each line of your text.",
    "vlog_handheld": "Film handheld from your own point of view, in natural light, through the real moments in order.",
}

_LENGTH_WORDS = {"short_<=25s": "25 seconds or less", "mid_26_55s": "26 to 55 seconds", "long_56s+": "56 seconds or more"}


def _is_finite_num(val) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _percentile(sorted_vals: list[float], p: float) -> float:
    """Linear-interpolated percentile over a pre-sorted non-empty list."""
    n = len(sorted_vals)
    if n == 0:
        return 0.0
    if n == 1:
        return float(sorted_vals[0])
    pos = _clamp(p, 0.0, 1.0) * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo]) + frac * (float(sorted_vals[hi]) - float(sorted_vals[lo]))


def _parse_timestamp(val) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        if not math.isfinite(fval) or fval <= 0:
            return None
        # Convert millisecond timestamps gracefully
        if fval > 1e12:
            fval /= 1000.0
        return int(fval)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            fval = float(s)
            if math.isfinite(fval) and fval > 0:
                if fval > 1e12:
                    fval /= 1000.0
                return int(fval)
        except ValueError:
            pass
        try:
            iso = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ts = int(dt.timestamp())
            return ts if ts > 0 else None
        except ValueError:
            return None
    return None


def _parse_opt_number(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if math.isfinite(fval) else None
    if isinstance(val, str):
        s = val.strip().replace(",", "")
        if not s:
            return None
        try:
            fval = float(s)
            return fval if math.isfinite(fval) else None
        except ValueError:
            return None
    return None


def _norm_creator_key(author: str | None, item_id: str) -> str:
    if isinstance(author, str):
        cleaned = _WHITESPACE_RE.sub(" ", author.strip()).lstrip("@").strip().lower()
        if cleaned:
            return cleaned
    return f"unknown:{item_id}"


def _display_creator(author: str | None) -> str:
    if not isinstance(author, str):
        return ""
    cleaned = _WHITESPACE_RE.sub(" ", author.strip())
    return cleaned


def _extract_visual(item: dict) -> str | None:
    candidates = [
        item.get("visual"),
        item.get("vlm_visual"),
        item.get("format_visual"),
    ]
    fmt = item.get("format")
    if isinstance(fmt, dict):
        candidates.append(fmt.get("visual"))
    for key in ("desc", "description_data", "description"):
        d = item.get(key)
        if isinstance(d, dict):
            frames = d.get("_frames")
            if frames is not None and isinstance(frames, (int, float)) and not isinstance(frames, bool) and frames <= 0:
                continue
            candidates.append(d.get("format_visual"))
            candidates.append(d.get("visual"))
    for cand in candidates:
        if isinstance(cand, str):
            norm = _WHITESPACE_RE.sub(" ", cand.strip().lower())
            if norm:
                return norm
    return None


def _extract_full_text(item: dict) -> str:
    parts: list[str] = []
    for k in ("title", "text", "caption", "what_happens", "hook_quote"):
        v = item.get(k)
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    hook = item.get("hook")
    if isinstance(hook, dict):
        hq = hook.get("quote")
        if isinstance(hq, str) and hq.strip():
            parts.append(hq.strip())
    for key in ("desc", "description_data", "description"):
        d = item.get(key)
        if isinstance(d, dict):
            for dk in ("hook_quote", "what_happens", "topic"):
                dv = d.get(dk)
                if isinstance(dv, str) and dv.strip():
                    parts.append(dv.strip())
    # Deduplicate exact repeated chunks while preserving order
    seen: set[str] = set()
    uniq: list[str] = []
    for p in parts:
        key = p.lower()
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return " ".join(uniq).strip()


def _extract_duration(item: dict) -> float | None:
    for k in ("duration", "duration_s", "duration_seconds"):
        v = _parse_opt_number(item.get(k))
        if v is not None and v > 0:
            return v
    return None


def _extract_views(item: dict) -> float | None:
    for container in (item, item.get("numbers"), item.get("metrics")):
        if isinstance(container, dict):
            v = _parse_opt_number(container.get("views"))
            if v is not None:
                return v
    return None


def _extract_followers(item: dict) -> float | None:
    for container in (item, item.get("numbers"), item.get("metrics")):
        if isinstance(container, dict):
            for k in ("author_followers", "followers"):
                v = _parse_opt_number(container.get(k))
                if v is not None and v > 0:
                    return v
    return None


def _extract_thumbnail(item: dict) -> str | None:
    for k in ("thumbnail_url", "thumb", "cover_url"):
        v = item.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    extra = item.get("extra")
    if isinstance(extra, str) and extra.strip():
        try:
            extra = json.loads(extra)
        except ValueError:
            extra = None
    if isinstance(extra, dict):
        for k in ("thumb", "thumbnail_url", "cover_url"):
            v = extra.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    iid = str(item.get("id") or "")
    if iid.startswith("yt:") and len(iid) >= 14:
        return f"https://i.ytimg.com/vi/{iid[3:]}/hqdefault.jpg"
    return None


def _duration_bucket(duration_s: float | None) -> str:
    if duration_s is None or not _is_finite_num(duration_s) or duration_s <= 0:
        return "unknown"
    d = float(duration_s)
    if d <= 25.0:
        return "short_<=25s"
    if d <= 55.0:
        return "mid_26_55s"
    return "long_56s+"


HANDS_ON = "hands_on_"
STRUCTURE = "structure|"  # key prefix of a format of the library (format_library.py)


def _extract_hook_text(item: dict, full_text: str) -> str:
    """The words that can hold a hook. A YouTube description is channel boilerplate, so it is left out."""
    if str(item.get("platform") or "").lower() == "youtube" and str(item.get("title") or "").strip():
        return _extract_full_text({k: v for k, v in item.items() if k not in ("text", "caption")})
    return full_text


def _detect_hook_pattern(
    archetype: str,
    visual: str | None,
    full_text: str,
    vlm_verified: bool,
    topic: str | None = None,
) -> str | None:
    norm_vis = visual.lower().strip() if isinstance(visual, str) and visual.strip() else None
    text = full_text or ""

    # 1. Conversational / podcast / interview clips
    if norm_vis in _NATIVE_DIALOGUE_VISUALS or archetype == "viral_clip":
        if norm_vis in _NATIVE_DIALOGUE_VISUALS or _HOOK_DIALOGUE_RE.search(text):
            return "dialogue_clip"
        if _HOOK_CONTRARIAN_CALLOUT_RE.search(text):
            return "contrarian_callout"
        if _HOOK_NUMBERED_LIST_RE.search(text):
            return "numbered_list"
        return "dialogue_clip" if vlm_verified else None

    # When frames were seen and show no conversation, a word like "interview" does not make it one.
    if not vlm_verified and _HOOK_DIALOGUE_RE.search(text):
        return "dialogue_clip"

    # 2. Before/after or versus side-by-side comparison
    if _HOOK_BEFORE_AFTER_VERSUS_RE.search(text):
        return "before_after_versus"

    # 3. Build-in-public / revenue / app workflow proof
    if _HOOK_BUILD_IN_PUBLIC_RE.search(text):
        return "build_in_public_proof"

    # 4. Step-by-step tutorial / editing 101 / how-to
    if _HOOK_STEP_BY_STEP_TUTORIAL_RE.search(text):
        return "step_by_step_tutorial"

    # 5. Numbered list / framework / moves
    if _HOOK_NUMBERED_LIST_RE.search(text):
        return "numbered_list"

    # 6. Contrarian callout / myth busting
    if _HOOK_CONTRARIAN_CALLOUT_RE.search(text):
        return "contrarian_callout"

    # 7. Guided workout / daily routine
    if _HOOK_GUIDED_ROUTINE_RE.search(text):
        return "guided_routine"

    # 8. Without a hook in the words, only frames can say what it is. Hands-on work is a format of its topic: a waffle and
    #    a snowboard trick are not one format. Hands-on work of no known topic is not a format.
    if vlm_verified:
        if archetype == "ugc" and norm_vis == "demonstration or workout":
            return f"{HANDS_ON}{topic}" if topic and topic != verticals.GENERAL else None
        return "direct_story"
    return None


def _normalize_visual_style(
    visual: str | None,
    archetype: str,
    hook_pattern: str | None,
) -> tuple[str, bool]:
    """Return `(visual_style, unverified_text)`."""
    if isinstance(visual, str) and visual.strip():
        v = visual.strip().lower()
        if v == "talking head":
            return "talking_head_cam", False
        if v == "screen recording or app demo":
            return "screen_ui_demo", False
        if archetype == archetypes.B_ROLL_EDIT:
            return "b_roll_captioned", False
        if v in ("edit or montage", "demonstration or workout"):
            return "demo_in_action", False
        if v == "split screen or comparison":
            return "side_by_side", False
        if v in _NATIVE_DIALOGUE_VISUALS:
            return "dialogue_split", False
        if v == "vlog or day in the life":
            return "vlog_handheld", False
        if v == "other":
            if archetype in ("product_demo", "ugc"):
                return "demo_in_action", False
            return "talking_head_cam", False
        # Any other VLM string falls back cleanly while still marking VLM source
        if archetype == "product_demo":
            return "screen_ui_demo", False
        if archetype == "viral_clip":
            return "dialogue_split", False
        if archetype == "ugc":
            return "demo_in_action", False
        return "talking_head_cam", False

    # No VLM visual present: derive from archetype and flag `unverified_text=True`
    if archetype == "talking_head":
        return "talking_head_cam", True
    if archetype == "product_demo":
        return "screen_ui_demo", True
    if archetype == "viral_clip":
        return "dialogue_split", True
    if hook_pattern in ("guided_routine", "before_after_versus", "step_by_step_tutorial"):
        return "demo_in_action", True
    return "vlog_handheld", True


def _format_label_for(archetype: str, hook_pattern: str | None) -> str:
    if hook_pattern and (archetype, hook_pattern) in _FORMAT_LABELS:
        return _FORMAT_LABELS[(archetype, hook_pattern)]
    if hook_pattern and hook_pattern.startswith(HANDS_ON):
        return f"Hands-On {verticals.label(hook_pattern.removeprefix(HANDS_ON))} (UGC)"
    arch_disp = _ARCHETYPE_DISPLAY.get(archetype, archetype.replace("_", " ").title())
    hook_disp = (hook_pattern or "Unclassified").replace("_", " ").title()
    return f"{hook_disp} ({arch_disp})"


def _format_inputs(item: dict) -> tuple[str | None, str, float | None, str, dict | None]:
    visual = _extract_visual(item)
    full_text = _extract_full_text(item)
    duration_s = _extract_duration(item)
    author = _display_creator(item.get("author") or item.get("creator") or item.get("channel"))

    meta = item.get("desc") if isinstance(item.get("desc"), dict) else None
    if meta is not None and visual is None:
        meta = None  # a description that saw no frames proves nothing about the picture
    return visual, full_text, duration_s, author, meta


def _is_excluded_for_discovery(item: dict) -> bool:
    """Check the exclusion gate for a library-mode video that has no reading."""
    visual, text, duration, author, meta = _format_inputs(item)
    excluded, _ = archetypes.detect_excluded_format(visual, text, duration, author=author or None, desc_meta=meta)
    if excluded and visual in archetypes.B_ROLL_EDIT_VISUALS and (meta or {}).get("is_original_creator") is not False:
        # As in the fingerprint, allow original edit-led videos when the caption itself passes.
        excluded, _ = archetypes.detect_excluded_format(None, text, duration, author=author or None)
    return excluded


def extract_format_fingerprint(item: dict) -> dict:
    """Extract canonical structural format fingerprint from a video item dict.

    Integrates `archetypes.classify_item_archetype` and `archetypes.detect_excluded_format`
    so clipping slop, skits, montages, and unverified talking-head guesses are flagged
    before clustering.
    """
    if not isinstance(item, dict):
        raise TypeError("item must be a dict")

    visual, full_text, duration_s, author, meta = _format_inputs(item)
    cls = archetypes.classify_item_archetype(
        visual, full_text, duration_s, author=author or None, desc_meta=meta
    )
    is_excl = cls["excluded"]
    excl_reason = cls["excluded_reason"]
    if visual in archetypes.B_ROLL_EDIT_VISUALS and not cls.get("verified"):
        # A montage is only junk when its own text or author says so. Otherwise it is an edit-led format.
        junk, _ = archetypes.detect_excluded_format(None, full_text, duration_s, author=author or None)
        if not junk and (meta or {}).get("is_original_creator") is not False:
            is_excl, excl_reason = False, ""
            cls = {"archetype": archetypes.B_ROLL_EDIT, "submode": None, "verified": True, "excluded": False,
                   "excluded_reason": "", "verification_reason": f"frames show '{visual}' by an original creator"}
    if visual == "talking head" and cls.get("archetype") == "viral_clip" and not _RECORDED_TALK_RE.search(_OWN_INTERVIEW_RE.sub(" ", full_text)):
        cls = {**cls, "archetype": "talking_head", "submode": None,
               "verification_reason": "frames show one speaker, and no words name a recorded conversation"}

    archetype = str(cls.get("archetype") or "talking_head")
    if archetype not in (*archetypes.CONCRETE_ARCHETYPES, archetypes.B_ROLL_EDIT):
        archetype = "talking_head"

    vlm_verified = bool(visual is not None and visual in _VALID_VLM_VISUALS)
    hook_pattern = _detect_hook_pattern(
        archetype, visual, _extract_hook_text(item, full_text), vlm_verified, verticals.of_item(item))
    visual_style, unverified_text = _normalize_visual_style(
        visual if vlm_verified else None, archetype, hook_pattern
    )
    dur_bucket = _duration_bucket(duration_s)

    cls_verified = bool(cls.get("verified"))
    if is_excl:
        verified = False
        format_verified_by = "excluded"
        v_reason = f"excluded format: {excl_reason}"
    elif vlm_verified:
        verified = cls_verified and (hook_pattern is not None)
        format_verified_by = "vlm" if verified else "unverified"
        v_reason = str(cls.get("verification_reason") or f"VLM visual '{visual}'")
    else:
        # Text-only: requires both archetype verification (never talking_head!) and explicit hook pattern
        verified = cls_verified and (hook_pattern is not None)
        format_verified_by = "text" if verified else "unverified"
        if not cls_verified:
            v_reason = str(cls.get("verification_reason") or "unverified: requires VLM visual check")
        elif hook_pattern is None:
            v_reason = "unverified: no explicit structural hook pattern without VLM visual check"
        else:
            v_reason = str(cls.get("verification_reason") or f"text-inferred {archetype} ({hook_pattern})")

    key_pattern = hook_pattern or "unclassified"
    format_key = f"{archetype}|{key_pattern}"
    format_label = _format_label_for(archetype, hook_pattern)

    structure = item.get("structure")
    if isinstance(structure, dict):  # the video was read and compared with the format library: that answer wins
        key_pattern = str(structure.get("key") or "")
        hook_pattern = key_pattern or None
        format_key = f"{STRUCTURE}{key_pattern or 'none'}"
        format_label = str(structure.get("name") or "No repeatable structure")
        if not is_excl:
            verified, format_verified_by = bool(key_pattern), "vlm" if key_pattern else "unverified"
            v_reason = f"frames follow the format '{format_label}'" if key_pattern else "frames were read and follow no known format"

    return {
        "archetype": archetype,
        "submode": cls.get("submode"),
        "hook_pattern": hook_pattern,
        "visual_style": visual_style,
        "duration_bucket": dur_bucket,
        "format_key": format_key,
        "format_label": format_label,
        "vlm_verified": vlm_verified,
        "unverified_text": unverified_text,
        "verified": verified,
        "format_verified_by": format_verified_by,
        "verification_reason": v_reason,
        "excluded": is_excl,
        "excluded_reason": excl_reason,
    }


def compute_consistency_score(
    views_list,
    followers_list=None,
    ages_days=None,
    max_age_days: float = DEFAULT_MAX_AGE_DAYS,
    *,
    creator_count: int = 1,
    min_views: int = FORMAT_MIN_VIEWS,
) -> dict:
    """Compute consistency & repeatability metrics that crush erratic 1-fluke spikes.

    Hard gate: `is_consistent_format` is False if `hit_rate_50k < 0.60` OR
    `median_views < min_views` (50,000 by default).
    """
    raw_views = list(views_list or [])
    raw_followers = list(followers_list) if followers_list is not None else [None] * len(raw_views)
    if len(raw_followers) < len(raw_views):
        raw_followers.extend([None] * (len(raw_views) - len(raw_followers)))

    clean_views: list[float] = []
    vtf_ratios: list[float] = []
    small_creator_ratios: list[float] = []
    valid_followers: list[float] = []

    for v_raw, f_raw in zip(raw_views, raw_followers):
        v = _parse_opt_number(v_raw)
        if v is None or v < 0:
            continue
        clean_views.append(v)
        f = _parse_opt_number(f_raw)
        if f is not None and f > 0:
            valid_followers.append(f)
            ratio = v / f
            vtf_ratios.append(ratio)
            if f < 100_000:
                small_creator_ratios.append(ratio)

    n = len(clean_views)
    if n == 0:
        return {
            "consistency_score": 0.0,
            "is_consistent_format": False,
            "hit_rate_50k": 0.0,
            "winning_episodes_50k": 0,
            "episode_count": 0,
            "median_views": 0.0,
            "p25_views": 0.0,
            "p75_views": 0.0,
            "min_views": 0.0,
            "max_views": 0.0,
            "log10_iqr": 0.0,
            "stability_score": 0.1,
            "volume_score": 0.0,
            "recency_score": 0.0,
            "repeatability_breadth": 0.0,
            "follower_lift_score": 0.5,
            "median_vtf": None,
            "median_followers": None,
        }

    s_views = sorted(clean_views)
    floor_v = max(1.0, float(min_views))
    hit_count = n - bisect_left(s_views, floor_v)
    hit_rate_50k = hit_count / n

    median_views = _percentile(s_views, 0.50)
    p25_views = _percentile(s_views, 0.25)
    p75_views = _percentile(s_views, 0.75)
    min_v = s_views[0]
    max_v = s_views[-1]

    log_views = [math.log10(max(v, 1.0)) for v in s_views]
    log10_iqr = max(0.0, _percentile(log_views, 0.75) - _percentile(log_views, 0.25))

    spike_ratio = max_v / max(median_views, 1.0)
    spike_penalty = 1.0 - max(0.0, (spike_ratio - 6.0) / 30.0)
    raw_stability = (1.0 / (1.0 + 1.8 * log10_iqr)) * spike_penalty
    stability_score = _clamp(raw_stability, 0.1, 1.0)

    # Volume score (log-scaled >= 50K baseline)
    if median_views < floor_v:
        volume_score = _clamp(0.45 * (median_views / floor_v), 0.0, 0.45)
    else:
        volume_score = _clamp(0.65 + 0.35 * min(1.0, math.log10(median_views / floor_v) / 1.3), 0.65, 1.0)

    # Recency score (0..1): 1.0 up to a third of the window, then down to 0.3 at max_age_days
    eff_max_age = max(1.0, float(max_age_days) if _is_finite_num(max_age_days) else float(DEFAULT_MAX_AGE_DAYS))
    clean_ages = [
        max(0.0, float(a))
        for a in (ages_days or [])
        if _is_finite_num(a)
    ]
    if not clean_ages:
        recency_score = 0.65
    else:
        med_age = _percentile(sorted(clean_ages), 0.50)
        knee = eff_max_age / 3.0
        if med_age <= knee:
            recency_score = 1.0
        elif med_age <= eff_max_age:
            frac = (med_age - knee) / (eff_max_age - knee)
            recency_score = _clamp(1.0 - 0.7 * frac, 0.3, 1.0)
        else:
            overflow = (med_age - eff_max_age) / max(eff_max_age, 1.0)
            recency_score = _clamp(0.3 * max(0.0, 1.0 - overflow), 0.0, 0.3)

    # Follower lift score (0..1): rewards real follower-linked breakouts (>= 2.0x on < 100k accounts)
    median_vtf = _percentile(sorted(vtf_ratios), 0.50) if vtf_ratios else None
    median_followers = _percentile(sorted(valid_followers), 0.50) if valid_followers else None
    if small_creator_ratios:
        small_med = _percentile(sorted(small_creator_ratios), 0.50)
        if small_med >= 2.0:
            follower_lift_score = _clamp(0.75 + 0.25 * min(1.0, math.log10(small_med / 2.0 + 1.0)), 0.75, 1.0)
        else:
            follower_lift_score = _clamp(0.35 + 0.40 * (small_med / 2.0), 0.35, 0.75)
    elif median_vtf is not None:
        follower_lift_score = _clamp(0.30 + 0.45 * min(1.0, median_vtf / 3.0), 0.30, 0.75)
    else:
        follower_lift_score = 0.5

    # Repeatability breadth (0..1): episode count + multi-creator bonus
    ep_base = min(0.80, 0.35 + 0.15 * max(0, n - 1))
    creators = max(1, int(creator_count))
    creator_bonus = 0.0
    if creators >= 3:
        creator_bonus = 0.25
    elif creators == 2:
        creator_bonus = 0.15
    repeatability_breadth = _clamp(ep_base + creator_bonus, 0.0, 1.0)

    # Weighted 0..100 consistency score (35% hit rate, 30% stability, 15% volume, 10% recency, 10% breadth)
    weighted = (
        0.35 * hit_rate_50k
        + 0.30 * stability_score
        + 0.15 * volume_score
        + 0.10 * recency_score
        + 0.10 * repeatability_breadth
    ) * 100.0
    # Modest breakout tie-break bonus (up to +3 pts) for small-creator follower lift
    lift_bonus = max(0.0, (follower_lift_score - 0.5) * 6.0) if hit_rate_50k >= MIN_HIT_RATE_50K else 0.0
    consistency_score = _clamp(weighted + lift_bonus, 0.0, 100.0)

    is_consistent = bool(hit_rate_50k >= MIN_HIT_RATE_50K and median_views >= floor_v)

    return {
        "consistency_score": round(consistency_score, 2),
        "is_consistent_format": is_consistent,
        "hit_rate_50k": round(hit_rate_50k, 4),
        "winning_episodes_50k": int(hit_count),
        "episode_count": int(n),
        "median_views": round(median_views, 1),
        "p25_views": round(p25_views, 1),
        "p75_views": round(p75_views, 1),
        "min_views": round(min_v, 1),
        "max_views": round(max_v, 1),
        "log10_iqr": round(log10_iqr, 4),
        "stability_score": round(stability_score, 4),
        "volume_score": round(volume_score, 4),
        "recency_score": round(recency_score, 4),
        "repeatability_breadth": round(repeatability_breadth, 4),
        "follower_lift_score": round(follower_lift_score, 4),
        "median_vtf": round(median_vtf, 2) if median_vtf is not None else None,
        "median_followers": round(median_followers, 1) if median_followers is not None else None,
    }


def _build_example_record(entry: dict) -> dict:
    item = entry["item"]
    fp = entry["fp"]
    views = entry["views"]
    followers = entry["followers"]
    vtf = entry["vtf"]
    age_days = entry["age_days"]
    pub_ts = entry["published_at"]

    raw_numbers = item.get("numbers") if isinstance(item.get("numbers"), dict) else {}
    raw_metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}

    def _pick_metric(name: str):
        for src in (raw_numbers, item, raw_metrics):
            if name in src and src[name] is not None:
                return src[name]
        return None

    numbers = dict(raw_numbers)
    numbers["views"] = int(views) if views == int(views) else views
    for k in ("likes", "comments", "shares", "saves", "outlier", "outlier_basis", "baseline_median", "pace", "engagement"):
        val = _pick_metric(k)
        if val is not None and k not in numbers:
            numbers[k] = val
    numbers["age_days"] = round(age_days, 1)
    numbers["author_followers"] = int(followers) if followers is not None and followers == int(followers) else followers
    numbers["views_to_followers"] = round(vtf, 2) if vtf is not None else None

    return {
        "id": str(item.get("id") or ""),
        "platform": str(item.get("platform") or ""),
        "url": str(item.get("url") or ""),
        "author": entry["creator_display"],
        "title": str(item.get("title") or ""),
        "thumbnail_url": _extract_thumbnail(item),
        "published_at": pub_ts,
        "age_days": round(age_days, 1),
        "views": int(views) if views == int(views) else views,
        "author_followers": int(followers) if followers is not None and followers == int(followers) else followers,
        "views_to_followers": round(vtf, 2) if vtf is not None else None,
        "format_verified_by": fp["format_verified_by"],
        "verification_reason": fp["verification_reason"],
        "content_type": fp["archetype"],
        "numbers": numbers,
        "why_viral": item.get("why_viral"),
        "vertical": entry["vertical"],
        "duration": _extract_duration(item),
    }


def _pick_examples(winning: list[dict], limit: int = MAX_EXAMPLES_PER_FORMAT) -> list[dict]:
    """The newest hit of every creator first, then second hits, so one busy account cannot fill the strip.
    An Instagram hit is always kept when there is one: it is the platform with the fewest free sources."""
    ranked = sorted(winning, key=lambda e: (-e["published_at"], -e["views"], str(e["item"].get("id") or "")))
    turn: dict[str, int] = {}
    keyed = []
    for pos, e in enumerate(ranked):
        n = turn.get(e["creator_key"], 0)
        turn[e["creator_key"]] = n + 1
        keyed.append((n, pos, e))
    order = sorted(keyed, key=lambda x: x[:2])
    is_ig = lambda x: str(x[2]["item"].get("platform") or "").lower() == "instagram"
    picked = order[:limit]
    if picked and not any(map(is_ig, picked)):
        picked[-1:] = [next(filter(is_ig, order), picked[-1])]
    return [e for _, pos, e in sorted(picked, key=lambda x: x[1])]


def _vertical_mix(entries: list[dict]) -> list[dict]:
    """Topics among the hits, most common first."""
    counts: dict[str, int] = {}
    for e in entries:
        counts[e["vertical"]] = counts.get(e["vertical"], 0) + 1
    return [{"key": k, "label": verticals.label(k), "count": n}
            for k, n in sorted(counts.items(), key=lambda kv: (kv[0] == verticals.GENERAL, -kv[1], kv[0]))]


def _dominant_value(values: list[str], default: str) -> str:
    if not values:
        return default
    counts: dict[str, int] = {}
    for v in values:
        counts[v] = counts.get(v, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def _build_blueprint(
    archetype: str,
    hook_pattern: str,
    entries: list[dict],
    metrics: dict,
    repeatability_mode: str,
    creator_count: int,
    newest_age_days: float,
    min_views: int,
) -> dict:
    dom_vis = _dominant_value([e["fp"]["visual_style"] for e in entries], "talking_head_cam")
    dom_dur = _dominant_value(
        [e["fp"]["duration_bucket"] for e in entries if e["fp"]["duration_bucket"] != "unknown"],
        "mid_26_55s",
    )
    hook_template = _HOOK_TEMPLATES_BY_TYPE.get((archetype, hook_pattern)) or (_HANDS_ON_HOOK if hook_pattern.startswith(HANDS_ON) else None) or _HOOK_TEMPLATES.get(
        hook_pattern,
        "Open in 0-3s with a clear promise, immediate visual proof, and structured payoff.",
    )
    if archetype == "product_demo" and dom_vis == "talking_head_cam":
        dom_vis = "talk_and_screen"
    vis_guide = _VISUAL_STRUCTURE_GUIDES.get(
        dom_vis,
        "Film upright and close, with one clear subject in the frame.",
    )
    visual_structure = f"{vis_guide} Usual length: {_LENGTH_WORDS.get(dom_dur, dom_dur)}."

    med_k = metrics["median_views"] / 1000.0
    hit_pct = int(round(metrics["hit_rate_50k"] * 100))
    floor_k = int(round(min_views / 1000.0))
    if repeatability_mode == "hybrid_series_and_niche":
        mode_desc = f"proven both as a repeatable single-creator series and across {creator_count} distinct creators"
    elif repeatability_mode == "cross_creator_format":
        mode_desc = f"replicated across {creator_count} distinct creators in the niche"
    else:
        mode_desc = "repeated consistently across multiple recent episodes by the same creator"

    why_repeatable = (
        f"Format is {mode_desc}: {metrics['winning_episodes_50k']}/{metrics['episode_count']} recent episodes "
        f"({hit_pct}% hit rate) cleared {floor_k}K+ views with a {med_k:.1f}K median "
        f"(newest episode {newest_age_days:.1f}d old)."
    )
    return {
        "hook_template": hook_template,
        "visual_structure": visual_structure,
        "why_repeatable": why_repeatable,
    }


def _build_format_cluster(
    format_key: str,
    entries: list[dict],
    metrics: dict,
    repeatability_mode: str,
    min_views: int,
    creator_suffix: str | None = None,
    *,
    field: list[dict],
    window_days: float,
    split_days: float | None = None,
    known_before: set[str] | None = None,
    proof: dict,
    more_hits: list[dict] = (),
) -> dict:
    """`entries` make up this format. `field` is everyone who tried it in the window, misses included.
    `proof` is the reading of evidence.assess. `more_hits`: hits outside the fair sample, used as examples only."""
    sat = saturation.measure(
        [{"creator": e["creator_key"], "platform": e["item"].get("platform"), "views": e["views"], "age_days": e["age_days"]} for e in field],
        window_days=window_days, min_views=min_views, split_days=split_days, known_before=known_before,
    )
    if proof["status"] != evidence.PROVEN:
        sat["level"] = evidence.UNPROVEN  # room is only worth something in a format that is known to work
    sample_fp = entries[0]["fp"]
    structure = entries[0]["item"].get("structure") or {}
    archetype = _dominant_value([e["fp"]["archetype"] for e in entries], sample_fp["archetype"])
    hook_pattern = sample_fp["hook_pattern"] or "unclassified"
    format_label = sample_fp["format_label"]

    id_seed = f"{format_key}|{repeatability_mode}|{creator_suffix or 'niche'}"
    format_id = "fmt_" + hashlib.sha1(id_seed.encode("utf-8")).hexdigest()[:12]

    # Rank creators by winning episodes desc, then median views desc
    by_creator: dict[str, list[dict]] = {}
    for e in entries:
        by_creator.setdefault(e["creator_key"], []).append(e)
    creator_order = sorted(
        by_creator.items(),
        key=lambda kv: (
            -sum(1 for x in kv[1] if x["views"] >= min_views),
            -_percentile(sorted(x["views"] for x in kv[1]), 0.50),
            kv[0],
        ),
    )
    creators = [
        next((x["creator_display"] for x in grp if x["creator_display"]), ckey)
        for ckey, grp in creator_order
    ]

    hit_views = sorted(e["views"] for e in entries if e["views"] >= min_views)
    platforms = sorted({str(e["item"].get("platform") or "").strip().lower() for e in entries if e["item"].get("platform")})
    newest_published_at = max(e["published_at"] for e in entries)
    newest_age_days = round(min(e["age_days"] for e in entries), 1)
    vlm_verified_count = sum(1 for e in entries if e["fp"]["vlm_verified"])

    winning = [e for e in entries if e["views"] >= min_views]
    examples = [_build_example_record(e) for e in _pick_examples(winning + list(more_hits))]

    blueprint = _build_blueprint(
        archetype=archetype,
        hook_pattern=hook_pattern,
        entries=entries,
        metrics=metrics,
        repeatability_mode=repeatability_mode,
        creator_count=len(by_creator),
        newest_age_days=newest_age_days,
        min_views=min_views,
    )
    if structure.get("key"):
        length = blueprint["visual_structure"].rpartition(" Usual length: ")[2]
        blueprint.update(hook_template=structure["hook"], visual_structure=f"{structure['on_screen']} Usual length: {length}",
                         beats=list(structure["beats"]), payoff=structure["payoff"])

    return {
        "format_id": format_id,
        "format_key": format_key,
        "format_label": format_label,
        "archetype": archetype,
        "hook_pattern": hook_pattern,
        "repeatability_mode": repeatability_mode,
        "opportunity_score": saturation.opportunity(metrics["consistency_score"], sat) if proof["status"] == evidence.PROVEN else None,
        "saturation": sat,
        "verticals": _vertical_mix(winning),
        "consistency_score": metrics["consistency_score"],
        "hit_rate_50k": metrics["hit_rate_50k"],
        "episode_count": metrics["episode_count"],
        "winning_episodes_50k": metrics["winning_episodes_50k"],
        "creator_count": len(by_creator),
        "creators": creators,
        "platforms": platforms,
        "median_views": metrics["median_views"],
        "median_hit_views": round(_percentile(hit_views, 0.50), 1) if hit_views else None,
        "p25_views": metrics["p25_views"],
        "p75_views": metrics["p75_views"],
        "median_vtf": metrics["median_vtf"],
        "median_followers": metrics["median_followers"],
        "newest_published_at": newest_published_at,
        "newest_age_days": newest_age_days,
        "vlm_verified_count": vlm_verified_count,
        "evidence": proof,
        "blueprint": blueprint,
        "examples": examples,
    }


def _score_entries(entries: list[dict], max_age_days: float, min_views: int) -> dict:
    distinct_creators = len({e["creator_key"] for e in entries})
    return compute_consistency_score(
        [e["views"] for e in entries],
        [e["followers"] for e in entries],
        [e["age_days"] for e in entries],
        max_age_days,
        creator_count=distinct_creators,
        min_views=min_views,
    )


def discover_formats(
    items,
    *,
    now_ts: int | float | None = None,
    max_age_days: int | float = DEFAULT_MAX_AGE_DAYS,
    min_views: int = FORMAT_MIN_VIEWS,
    allow_text_inferred: bool = True,
    fingerprints: dict | None = None,
) -> dict:
    """Discover repeatable, consistent high-performing short-form formats.

    Enforces hard recency cutoff (see recency.py), rejects excluded slop and
    unverified formats, crushes erratic 1-fluke viral anomalies, and detects both
    `single_creator_series` and `cross_creator_format` (plus `hybrid_series_and_niche`).

    `fingerprints` is an optional cache, item id -> fingerprint. A fingerprint does not depend on the window, so a
    caller that builds several windows from the same items passes one dict to all of them.
    """
    if isinstance(max_age_days, bool) or not _is_finite_num(max_age_days) or float(max_age_days) <= 0:
        raise ValueError("max_age_days must be a positive number")
    eff_max_age = recency.clamp_max_age(max_age_days)
    eff_min_views = max(1, int(min_views))
    now_epoch = int(time.time()) if now_ts is None else int(now_ts)

    stats = {
        "input_items": 0,
        "rejected_stale": 0,
        "rejected_slop": 0,
        "rejected_unverified": 0,
        "rejected_below_50k": 0,
        "rejected_erratic_or_oneoff": 0,
        "not_read": 0,
        "formats_found": 0,
        "single_creator_series": 0,
        "cross_creator_formats": 0,
    }

    def fingerprint_of(item: dict) -> dict:
        key = item.get("id")
        fp = fingerprints.get(key) if fingerprints is not None else None
        if fp is None:
            fp = extract_format_fingerprint(item)
            if fingerprints is not None and key:
                fingerprints[key] = fp
        return fp

    items = list(items or [])
    # With a format library, only videos that were read and compared with it can form a format.
    by_library = any(isinstance(i, dict) and isinstance(i.get("structure"), dict) for i in items)
    fair = evidence.fair_sample([i for i in items if isinstance(i, dict)], now_epoch)
    fair_seen: dict[str, list[bool]] = {}  # platform -> was each video of the fair sample checked?
    pool: list[dict] = []  # every checked original video of the fair sample, whatever its format
    buckets: dict[str, list[dict]] = {}
    before: dict[str, set[str]] = {}  # format_key -> creators who already posted it before this window
    ages: list[float] = []

    for raw_item in items:
        stats["input_items"] += 1
        if not isinstance(raw_item, dict):
            stats["rejected_unverified"] += 1
            continue

        # 1. Hard recency gate: missing/unparseable published_at or older than max_age_days
        pub_ts = _parse_timestamp(raw_item.get("published_at"))
        if pub_ts is None:
            stats["rejected_stale"] += 1
            continue
        age_days = max(0.0, (now_epoch - pub_ts) / 86400.0)
        read = isinstance(raw_item.get("structure"), dict)
        # Unread videos have no library key and cannot contribute to a library cluster.
        exclusion_only = by_library and not read and fingerprints is None
        if age_days > eff_max_age:
            stats["rejected_stale"] += 1
            if age_days <= MAX_ALLOWED_AGE_DAYS and not exclusion_only:
                old = fingerprint_of(raw_item)
                if old["verified"] and not old["excluded"]:
                    shown = _display_creator(raw_item.get("author") or raw_item.get("creator") or raw_item.get("channel"))
                    who = _norm_creator_key(shown, str(raw_item.get("id") or ""))
                    before.setdefault(old["format_key"], set()).add(who)
            continue
        ages.append(age_days)

        # 2. Structural fingerprint + slop & verification gates
        in_fair = str(raw_item.get("id") or "") in fair
        unknown = evidence.hit_unknown(raw_item, eff_min_views)
        if exclusion_only:
            excluded = _is_excluded_for_discovery(raw_item)
            if in_fair:
                platform = str(raw_item.get("platform") or "").lower()
                fair_seen.setdefault(platform, []).append(not unknown and excluded)
            stats["rejected_slop" if excluded else "not_read"] += 1
            continue
        fp = fingerprint_of(raw_item)
        if in_fair:
            platform = str(raw_item.get("platform") or "").lower()
            checked = not unknown and (fp["excluded"] or (read if by_library else fp["vlm_verified"] or fp["verified"]))
            fair_seen.setdefault(platform, []).append(bool(checked))
            if checked and not fp["excluded"]:
                who = _norm_creator_key(_display_creator(raw_item.get("author") or raw_item.get("creator") or raw_item.get("channel")), str(raw_item["id"]))
                pool.append({"creator": who, "platform": platform, "views": _extract_views(raw_item) or 0.0})
        if fp["excluded"]:
            stats["rejected_slop"] += 1
            continue
        if by_library and not read:
            stats["not_read"] += 1
            continue
        if unknown:
            stats["hit_unknown"] = stats.get("hit_unknown", 0) + 1
            continue
        if not fp["verified"] or (not allow_text_inferred and not fp["vlm_verified"]):
            stats["rejected_unverified"] += 1
            continue

        # 3. Views check: unmeasured items fail the view floor immediately; measured items
        #    enter candidate clusters so hit_rate_50k reflects real consistency (including misses).
        views = _extract_views(raw_item)
        if views is None or views <= 0:
            stats["rejected_below_50k"] += 1
            continue

        followers = _extract_followers(raw_item)
        raw_vtf = _parse_opt_number(
            raw_item.get("views_to_followers")
            if raw_item.get("views_to_followers") is not None
            else (raw_item.get("numbers") or {}).get("views_to_followers")
            if isinstance(raw_item.get("numbers"), dict)
            else None
        )
        vtf = raw_vtf if raw_vtf is not None else ((views / followers) if followers and followers > 0 else None)

        item_id = str(raw_item.get("id") or f"item_{stats['input_items']}")
        creator_display = _display_creator(raw_item.get("author") or raw_item.get("creator") or raw_item.get("channel"))
        creator_key = _norm_creator_key(creator_display, item_id)

        buckets.setdefault(fp["format_key"], []).append({
            "item": raw_item,
            "fp": fp,
            "published_at": pub_ts,
            "age_days": age_days,
            "views": views,
            "followers": followers,
            "vtf": vtf,
            "creator_key": creator_key,
            "creator_display": creator_display,
            "vertical": verticals.of_item(raw_item),
            "fair": in_fair,
        })

    base = evidence.base_rates(pool, eff_min_views)
    coverage = {p: sum(v) / len(v) for p, v in fair_seen.items()}
    also_checked: list[dict] = []

    # Collection may reach less far back than the window. Then "the earlier half" is half of what was really collected.
    observed = _percentile(sorted(ages), 0.95) if ages else 0.0
    split = eff_max_age if not ages or observed >= 0.8 * eff_max_age else observed

    discovered: list[dict] = []

    def _reject_entries(rejected_list: list[dict]) -> None:
        for e in rejected_list:
            if e["views"] < eff_min_views:
                stats["rejected_below_50k"] += 1
            else:
                stats["rejected_erratic_or_oneoff"] += 1

    for format_key in sorted(buckets.keys()):
        group = buckets[format_key]
        proof = evidence.assess(
            [{"creator": e["creator_key"], "platform": e["item"].get("platform"), "views": e["views"], "platform": str(e["item"].get("platform") or "").lower()} for e in group if e["fair"]],
            min_views=eff_min_views, base=base, coverage=coverage)
        more_hits: list[dict] = []
        if by_library:  # rates come from the fair sample only, and the hits outside it are examples
            more_hits = [e for e in group if not e["fair"] and e["views"] >= eff_min_views]
            group = [e for e in group if e["fair"]]
            if not group:
                continue
        by_creator: dict[str, list[dict]] = {}
        wins_by_creator: dict[str, int] = {}
        for e in group:
            creator = e["creator_key"]
            by_creator.setdefault(creator, []).append(e)
            if e["views"] >= eff_min_views:
                wins_by_creator[creator] = wins_by_creator.get(creator, 0) + 1

        # Evaluate single-creator series qualification within this format_key
        qualifying_series: dict[str, dict] = {}
        for ckey, c_entries in by_creator.items():
            if len(c_entries) >= MIN_SINGLE_CREATOR_EPISODES:
                c_metrics = _score_entries(c_entries, eff_max_age, eff_min_views)
                if c_metrics["is_consistent_format"]:
                    qualifying_series[ckey] = c_metrics

        # Evaluate cross-creator qualification across the whole format_key, OR across
        # the cohort of winning creators (creators who hit >=50K with >=60% personal
        # consistency on this format, preventing unrelated 1K-view accounts in a large
        # global DB from drowning out a real transferable cross-creator niche format).
        total_winners = sum(wins_by_creator.values())
        group_metrics = _score_entries(group, eff_max_age, eff_min_views)

        cross_qualified = (
            len(wins_by_creator) >= MIN_CROSS_CREATOR_ACCOUNTS
            and total_winners >= MIN_CROSS_CREATOR_EPISODES
            and group_metrics["is_consistent_format"]
        )

        steady = {
            creator for creator, wins in wins_by_creator.items()
            if wins / len(by_creator[creator]) >= MIN_HIT_RATE_50K
        }
        if by_library:
            steady_wins = sum(wins_by_creator[creator] for creator in steady)
            if cross_qualified or (len(steady) >= MIN_CROSS_CREATOR_ACCOUNTS and steady_wins >= MIN_CROSS_CREATOR_EPISODES):
                discovered.append(
                    _build_format_cluster(
                        format_key=format_key, entries=group, metrics=group_metrics,
                        repeatability_mode="hybrid_series_and_niche" if qualifying_series else "cross_creator_format",
                        min_views=eff_min_views, field=group, window_days=eff_max_age, split_days=split,
                        known_before=before.get(format_key), proof=proof, more_hits=more_hits,
                    )
                )
            else:
                also_checked.append({"format_key": format_key, "format_label": group[0]["fp"]["format_label"],
                                     **{k: proof[k] for k in ("checked", "hits", "creators", "hit_creators")}})
                _reject_entries(group)
            continue

        if cross_qualified:
            mode = "hybrid_series_and_niche" if qualifying_series else "cross_creator_format"
            discovered.append(
                _build_format_cluster(
                    format_key=format_key,
                    entries=group,
                    metrics=group_metrics,
                    repeatability_mode=mode,
                    min_views=eff_min_views,
                    field=group,
                    window_days=eff_max_age, split_days=split, known_before=before.get(format_key), proof=proof,
                )
            )
            continue

        # Winning-creator cohort check: >=2 distinct creators who each consistently clear
        # >=50K on this exact format_key (personal hit rate >= 0.60), with >=3 total winners.
        if len(steady) >= MIN_CROSS_CREATOR_ACCOUNTS:
            cohort_entries = [e for e in group if e["creator_key"] in steady]
            cohort_winners = sum(wins_by_creator[creator] for creator in steady)
            cohort_metrics = _score_entries(cohort_entries, eff_max_age, eff_min_views)
            if cohort_winners >= MIN_CROSS_CREATOR_EPISODES and cohort_metrics["is_consistent_format"]:
                mode = "hybrid_series_and_niche" if qualifying_series else "cross_creator_format"
                discovered.append(
                    _build_format_cluster(
                        format_key=format_key,
                        entries=cohort_entries,
                        metrics=cohort_metrics,
                        repeatability_mode=mode,
                        min_views=eff_min_views,
                        field=group,
                        window_days=eff_max_age, split_days=split, known_before=before.get(format_key), proof=proof,
                    )
                )
                leftover = [e for e in group if e["creator_key"] not in steady]
                _reject_entries(leftover)
                continue

        # Fallback: preserve any individual creator who proved a consistent single-creator series
        if qualifying_series:
            accepted_creators = set(qualifying_series.keys())
            for ckey in sorted(qualifying_series.keys()):
                c_entries = by_creator[ckey]
                discovered.append(
                    _build_format_cluster(
                        format_key=format_key,
                        entries=c_entries,
                        metrics=qualifying_series[ckey],
                        repeatability_mode="single_creator_series",
                        min_views=eff_min_views,
                        creator_suffix=ckey,
                        field=group,
                        window_days=eff_max_age, split_days=split, known_before=before.get(format_key), proof=proof,
                    )
                )
            leftover = [e for e in group if e["creator_key"] not in accepted_creators]
            _reject_entries(leftover)
        else:
            _reject_entries(group)

    discovered.sort(
        key=lambda f: (
            f["evidence"]["status"] != evidence.PROVEN,
            -(f["opportunity_score"] or 0.0),
            -f["consistency_score"],
            -f["winning_episodes_50k"],
            -f["creator_count"],
            -f["median_views"],
            f["format_key"],
        )
    )

    stats["formats_found"] = len(discovered)
    stats["saturation_levels"] = {
        lv: sum(1 for f in discovered if f["saturation"]["level"] == lv) for lv in saturation.LEVELS
    }
    stats["proven"] = sum(1 for f in discovered if f["evidence"]["status"] == evidence.PROVEN)
    stats["unproven"] = len(discovered) - stats["proven"]
    stats["single_creator_series"] = sum(
        1 for f in discovered if f["repeatability_mode"] in ("single_creator_series", "hybrid_series_and_niche")
    )
    stats["cross_creator_formats"] = sum(
        1 for f in discovered if f["repeatability_mode"] in ("cross_creator_format", "hybrid_series_and_niche")
    )

    max_age_out = int(eff_max_age) if eff_max_age == int(eff_max_age) else round(eff_max_age, 2)
    return {
        "schema": SCHEMA,
        "generated_at": now_epoch,
        "max_age_days": max_age_out,
        "min_views": eff_min_views,
        "observed_days": round(observed, 1),
        "stats": stats,
        "coverage": {p: round(c, 3) for p, c in sorted(coverage.items())},
        "ordinary_hit_rate": {p: round(r, 4) for p, r in sorted(base.items())},
        "formats": discovered,
        "also_checked": sorted(also_checked, key=lambda f: (-f["checked"], f["format_key"])),
    }


def _safe_json_loads(raw, default):
    if not raw:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, type(default)) else default
        except ValueError:
            return default
    return default


def load_items_from_db(db) -> list[dict]:
    """Every stored video as one flat dict: latest numbers, latest score parts, frame description, measured edit."""
    # Latest snapshot per item_id (ordered by fetched_at desc, run_id desc)
    latest_snaps: dict[str, dict] = {}
    for row in db.execute(
        "SELECT item_id, run_id, fetched_at, views, likes, comments, shares, saves "
        "FROM snapshots ORDER BY COALESCE(fetched_at, 0) DESC, COALESCE(run_id, 0) DESC"
    ):
        iid = row[0]
        if iid not in latest_snaps:
            latest_snaps[iid] = {
                "run_id": row[1],
                "fetched_at": row[2],
                "views": row[3],
                "likes": row[4],
                "comments": row[5],
                "shares": row[6],
                "saves": row[7],
            }

    # Latest score per item_id (ordered by run_id desc)
    latest_scores: dict[str, dict] = {}
    for row in db.execute(
        "SELECT item_id, run_id, perf, parts FROM scores ORDER BY COALESCE(run_id, 0) DESC"
    ):
        iid = row[0]
        if iid not in latest_scores:
            latest_scores[iid] = {
                "run_id": row[1],
                "perf": row[2],
                "parts": _safe_json_loads(row[3], {}),
            }

    from . import format_library
    # VLM/LLM descriptions keyed by item_id
    descriptions: dict[str, dict] = {}
    for row in db.execute("SELECT item_id, data, frames FROM descriptions"):
        iid = row[0]
        data = _safe_json_loads(row[1], {})
        frames = row[2]
        if frames is not None and "_frames" not in data:
            data["_frames"] = frames
        descriptions[iid] = {"data": data, "frames": frames}

    # One reader for every video, so labels of hits and misses compare. An older description only fills what it did not say.
    for iid, reading in format_library.load_readings(db).items():
        frames = reading.get("_frames")
        if not _is_finite_num(frames) or frames <= 0:
            continue
        prior = descriptions.get(iid) or {}
        seen = prior.get("frames") is None or (_is_finite_num(prior["frames"]) and prior["frames"] > 0)
        data = prior.get("data", {}) if seen else {}
        data.pop("format_visual", None)
        data.update((k, v) for k, v in reading.items() if k != "format")
        descriptions[iid] = {"data": data, "frames": frames}

    edits: dict[str, dict] = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='edit_signals'").fetchone():
        edits = {row[0]: _safe_json_loads(row[1], {}) for row in db.execute("SELECT item_id, data FROM edit_signals")}

    structures = format_library.structures(db)

    items: list[dict] = []
    for row in db.execute(
        "SELECT id, kind, platform, url, title, text, author, author_followers, published_at, duration, extra, niches "
        "FROM items WHERE kind='video' OR kind IS NULL"
    ):
        iid = row[0]
        snap = latest_snaps.get(iid) or {}
        score = latest_scores.get(iid) or {}
        parts = score.get("parts") or {}
        desc_entry = descriptions.get(iid) or {}
        desc = desc_entry.get("data") or {}
        frames = desc_entry.get("frames")
        extra = _safe_json_loads(row[10], {})

        # Only treat description visual as VLM-verified if frames is None or > 0
        raw_vis = desc.get("format_visual") or desc.get("visual")
        if frames is not None and isinstance(frames, (int, float)) and not isinstance(frames, bool) and frames <= 0:
            raw_vis = None

        followers = parts.get("author_followers") if "author_followers" in parts else row[7]
        views = snap.get("views")
        vtf = parts.get("views_to_followers")
        if vtf is None and _is_finite_num(views) and _is_finite_num(followers) and float(followers) > 0:
            vtf = round(float(views) / float(followers), 2)

        numbers = {
            "views": views,
            "likes": snap.get("likes"),
            "comments": snap.get("comments"),
            "shares": snap.get("shares"),
            "saves": snap.get("saves"),
            "outlier": parts.get("outlier"),
            "outlier_basis": parts.get("outlier_basis"),
            "baseline_median": parts.get("baseline_median"),
            "pace": parts.get("pace"),
            "engagement": parts.get("engagement"),
            "author_followers": followers,
            "views_to_followers": vtf,
            **({"at_least": True} if evidence.is_at_least(views, extra) else {}),
        }

        items.append({
            "id": iid,
            "platform": row[2] or "",
            "url": row[3] or "",
            "title": unescape_text(row[4]),
            "text": row[5] or "",
            "author": row[6] or "",
            "author_followers": followers,
            "published_at": row[8],
            "duration": row[9],
            "extra": extra,
            "thumbnail_url": extra.get("thumb") or extra.get("thumbnail_url") or extra.get("cover_url"),
            "views": views,
            "likes": snap.get("likes"),
            "comments": snap.get("comments"),
            "shares": snap.get("shares"),
            "saves": snap.get("saves"),
            "views_to_followers": vtf,
            "visual": raw_vis,
            "hook_quote": desc.get("hook_quote") or "",
            "what_happens": desc.get("what_happens") or "",
            "desc": desc if desc else None,
            "edit_signals": edits.get(iid) or None,
            "structure": structures.get(iid),
            "niches": _safe_json_loads(row[11], []),
            "fetched_at": snap.get("fetched_at"),
            "numbers": numbers,
            "why_viral": extra.get("why_viral") if isinstance(extra.get("why_viral"), dict) else None,
        })

    verticals.mark_creators(items)
    return items


def discover_formats_from_db(
    db,
    *,
    now_ts: int | float | None = None,
    max_age_days: int | float = DEFAULT_MAX_AGE_DAYS,
    min_views: int = FORMAT_MIN_VIEWS,
    allow_text_inferred: bool = True,
    include_account_diff: bool = False,
) -> dict:
    """Run `discover_formats` over the store, optionally with a within-account comparison for each format."""
    doc = discover_formats(
        load_items_from_db(db),
        now_ts=now_ts,
        max_age_days=max_age_days,
        min_views=min_views,
        allow_text_inferred=allow_text_inferred,
    )
    if include_account_diff and doc.get("formats"):
        try:
            from . import account_diff as _acct_diff
        except Exception:
            _acct_diff = None
        if _acct_diff is not None:
            for cluster in doc["formats"]:
                lead_pairs: dict[tuple[str, str], str] = {}
                for ex in (cluster.get("examples") or []):
                    pl = str(ex.get("platform") or "").strip().lower()
                    au = str(ex.get("author") or "").strip()
                    if pl and au:
                        lead_pairs.setdefault((pl, au.lower()), au)
                        if len(lead_pairs) == 4:
                            break
                best_diff = None
                for (lead_plat, _), lead_creator in lead_pairs.items():
                    try:
                        cand = _acct_diff.analyze_account_from_db(
                            db,
                            lead_plat,
                            lead_creator,
                            target_format_key=cluster.get("format_key"),
                            min_viral_views=min_views,
                            now_ts=int(now_ts) if now_ts is not None else None,
                        )
                    except Exception:
                        continue
                    s_cand = cand.get("summary") or {}
                    if s_cand.get("viral_count", 0) <= 0:
                        continue
                    if best_diff is None:
                        best_diff = cand
                    else:
                        s_best = best_diff.get("summary") or {}
                        cand_rank = (
                            1 if s_cand.get("has_control_group") else 0,
                            s_cand.get("other_count", 0),
                            s_cand.get("viral_count", 0),
                        )
                        best_rank = (
                            1 if s_best.get("has_control_group") else 0,
                            s_best.get("other_count", 0),
                            s_best.get("viral_count", 0),
                        )
                        if cand_rank > best_rank:
                            best_diff = cand
                if best_diff is not None:
                    cluster["account_diff"] = best_diff
    return doc
