"""Edit Style: "I already have footage. How do I cut it?"

Film Format (formats.py) says what to film. Edit Style starts from footage that exists. It finds recent hits that were
made from the same kind of raw footage, reads how they were edited, and turns that into steps to copy.

Every mechanic says where it comes from. "measured" is ffmpeg on the real clip (edit_probe.py). "seen" is a model that
looked at real frames (describe.py). A mechanic with neither is left out, never filled in.
Rules ES1 to ES7 in docs/INVARIANTS.md. Pure functions: no network and no LLM.
"""
from __future__ import annotations

import hashlib
import math
import re
import statistics

from . import formats, recency, verticals

SCHEMA = "edit_styles/1"
MATCH_SCHEMA = "edit_match/1"
MIN_VIEWS = 50_000
PROVEN_CREATORS = 2

FOOTAGE_TYPES: dict[str, dict] = {
    "talking_head_selfie": {"label": "Talking to camera", "hint": "You, facing the camera, speaking"},
    "screen_demo": {"label": "Screen or app recording", "hint": "A phone, app or desktop capture"},
    "handheld_pov": {"label": "Handheld POV or B-roll", "hint": "Hands, places, products, no speaker"},
    "desk_vlog": {"label": "Desk or day vlog", "hint": "You working, moving, living the day"},
    "side_by_side": {"label": "Side by side", "hint": "Before and after, or A against B"},
    "interview": {"label": "Podcast or interview", "hint": "Two or more people talking"},
}
# Footage that can borrow an edit when nothing of its own type matches. Always shown as "close", never as exact.
RELATED = {
    "talking_head_selfie": ("desk_vlog",),
    "desk_vlog": ("handheld_pov", "talking_head_selfie"),
    "handheld_pov": ("desk_vlog",),
    "screen_demo": ("side_by_side",),
    "side_by_side": ("screen_demo",),
    "interview": ("talking_head_selfie",),
}
SPOKEN = ("talking_head_selfie", "interview")

_VISUAL_TO_FOOTAGE = {
    "talking head": "talking_head_selfie",
    "screen recording or app demo": "screen_demo",
    "split screen or comparison": "side_by_side",
    "podcast or interview clip": "interview",
    "street interview": "interview",
    "vlog or day in the life": "desk_vlog",
    "demonstration or workout": "handheld_pov",
    "edit or montage": "handheld_pov",
    "text over background video": "handheld_pov",
}
_TEXT_TO_FOOTAGE = (
    ("side_by_side", r"side[\s-]by[\s-]side|before\s*(?:and|/|&)\s*after|split[\s-]?screen|comparison|versus|\bvs\b"),
    ("interview", r"\bpodcast|\binterview(?!\s+(?:prep|practice|tips?|questions?))|\b(?:my|our|with a|the) guest\b(?!\s+(?:room|bed|bath|house))|\btwo people\b|\bconversation\b|\bq\s*&\s*a\b"),
    ("screen_demo", r"\bscreen\s*(?:record|capture|cast)|\b(?:app|software|website|dashboard|tool)\s+(?:demo|walkthrough|tour|tutorial|recording)|\bdemo of (?:my|our|the|an?) (?:app|software|website|tool|dashboard)|\bmy dashboard\b|\bphone screen\b|\bcomputer screen\b|\brecord(?:ed|ing)?\s+(?:of\s+)?(?:my|the|a)\s+screen\b|\b(?:click|scroll|tapp|typ)ing\s+(?:through|around|in|on)\s+(?:\w+\s+){0,2}(?:app|software|website|site|dashboard|tool|browser)\b|\b(?:demo|tutorial|walkthrough|tour)\s+(?:of|for)\s+(?:my|our|the|an?)\s+(?:\w+\s+)?(?:app|software|website|tool|dashboard)\b"),
    ("talking_head_selfie", r"talk(?:ing)? to (?:the |my )?(?:camera|phone)|talking[\s-]head|\bselfie\b|\bface\s?cam\b|\bmy face\b|\bme (?:talking|speaking|explaining)|speaking to (?:the |my )?camera"),
    ("desk_vlog", r"vlog|day in (?:my|the|a) life|\bdesk\b|working at|my setup|routine"),
    ("handheld_pov", r"\bpov\b|b[\s-]?roll|handheld|hands|cooking|product shots?|clips of|workout"),
)
_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_STOP = frozenset("the and for with that this you your are was have how what why from about when into just get got can will video videos "
                  "footage clip clips raw recorded talking camera my me i'm its shorts reels fyp viral".split())

PACE = (("rapid", 1.5, "Rapid cuts"), ("brisk", 3.0, "Brisk cuts"), ("steady", 6.0, "Steady cuts"), ("long_take", math.inf, "Long takes"))
PACE_LABEL = {k: lbl for k, _, lbl in PACE}
CAPTION_FAMILY = {"word_by_word": "spoken", "phrase_blocks": "spoken", "full_sentences": "spoken", "headline_only": "headline", "none": "clean"}
FAMILY_LABEL = {"spoken": "live captions", "headline": "one fixed headline", "clean": "no captions"}

_CAPTION_STEP = {
    "word_by_word": "Caption the speech one or two words at a time, in sync with the voice.",
    "phrase_blocks": "Caption the speech in short phrases of three to five words. Replace the block at each phrase.",
    "full_sentences": "Show each full sentence as a caption while it is spoken.",
    "headline_only": "Put one headline on screen and keep it there. Do not caption the speech.",
    "none": "Leave the picture clean. No captions.",
}
_HOOK_STEP = {
    "result_first": "Open on the finished result, then go back to the start.",
    "face_plus_headline": "Open on your face already talking, with the promise as a headline.",
    "action_cold_open": "Open in the middle of the action. No greeting, no title card.",
    "split_compare": "Open with both sides in one frame so the difference shows at once.",
    "screen_first": "Open on the screen doing the useful thing, zoomed in until it reads on a phone.",
    "montage_burst": "Open with a burst of the best shots before the first full line.",
    "plain_open": "Start on the first useful sentence. Cut everything before it.",
}
_OVERLAY_STEP = {
    "b_roll_cutaway": "cut away to B-roll of the thing you name",
    "screen_insert": "drop in the screen when you mention it",
    "image_insert": "pop in a photo or screenshot as proof",
    "punch_in_zoom": "punch in on the key word",
    "sticker_or_emoji": "add a sticker on the reaction",
    "counter_or_list": "keep a counter or list on screen",
    "arrow_or_highlight": "point at the detail with an arrow or highlight",
    "picture_in_picture": "keep your face in a corner over the footage",
}


def _num(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def footage_type(item: dict) -> str | None:
    """The kind of raw footage a finished video was made from. None unless frames were seen and it is original work."""
    desc = item.get("desc") if isinstance(item.get("desc"), dict) else {}
    frames = desc.get("_frames")
    if not desc or (_num(frames) is not None and frames <= 0) or desc.get("is_original_creator") is False:
        return None
    kind = _VISUAL_TO_FOOTAGE.get(str(desc.get("visual") or item.get("visual") or "").strip().lower())
    if kind == "talking_head_selfie" and desc.get("speaker_on_camera") is False:
        return "screen_demo" if desc.get("has_screen_ui") else "handheld_pov"
    if kind == "handheld_pov" and (desc.get("edit") or {}).get("setting") == "screen_only":
        return "screen_demo"
    return kind


def infer_footage(text) -> str | None:
    """Footage type named in a person's own words, or None."""
    low = str(text or "").lower()
    for key, pat in _TEXT_TO_FOOTAGE:
        if re.search(pat, low):
            return key
    return None


def pace_band(avg_shot_seconds) -> str | None:
    s = _num(avg_shot_seconds)
    if s is None or s <= 0:
        return None
    return next(k for k, top, _ in PACE if s < top)


def read_edit(item: dict) -> dict:
    """The edit of one finished video, split by where each fact comes from."""
    sig = item.get("edit_signals") if isinstance(item.get("edit_signals"), dict) else {}
    seen = ((item.get("desc") or {}).get("edit") or {}) if isinstance(item.get("desc"), dict) else {}
    measured = {k: sig.get(k) for k in ("avg_shot_seconds", "cut_count", "cuts_in_first_3s", "first_cut_seconds",
                                        "silence_ratio", "loudness_lufs", "lra_lu") if _num(sig.get(k)) is not None}
    if sig.get("has_audio") is False:
        for k in ("silence_ratio", "loudness_lufs", "lra_lu"):
            measured.pop(k, None)
    out = {"measured": measured, "seen": {k: seen[k] for k in ("caption_style", "hook_edit", "overlays", "setting") if seen.get(k)}}
    band = pace_band(measured.get("avg_shot_seconds"))
    if band and measured.get("cut_count") == 0:
        band = "long_take"  # a clip with no cut is one take, however short it is
    if band:
        out["pace"] = band
    return out


def _reference(item: dict, kind: str, edit: dict, now_ts: float) -> dict:
    views = item.get("views")
    dur = _num(item.get("duration")) or _num((item.get("edit_signals") or {}).get("duration_seconds"))
    desc = item.get("desc") or {}
    return {
        "id": str(item.get("id")), "platform": str(item.get("platform") or ""), "url": str(item.get("url") or ""),
        "author": str(item.get("author") or ""), "title": str(item.get("title") or ""),
        "thumbnail_url": formats._extract_thumbnail(item), "published_at": int(item["published_at"]),
        "age_days": round(recency.age_days(item["published_at"], now_ts), 1), "views": int(views),
        "outlier": (item.get("numbers") or {}).get("outlier"),
        **({"at_least": True} if (item.get("numbers") or {}).get("at_least") else {}), "duration": round(dur, 1) if dur else None,
        "footage": kind, "vertical": verticals.of_item(item), "hook_quote": str(desc.get("hook_quote") or ""),
        "what_happens": str(desc.get("what_happens") or ""), "edit": edit,
    }


def _median(values) -> float | None:
    vals = [v for v in (_num(x) for x in values) if v is not None]
    return statistics.median(vals) if vals else None


def _mode(values):
    counts: dict = {}
    for v in values:
        if v:
            counts[v] = counts.get(v, 0) + 1
    return min(counts.items(), key=lambda kv: (-kv[1], kv[0])) if counts else (None, 0)


def _sound_step(cut_pauses: bool) -> str:
    return "Cut every pause. These edits leave almost no silence." if cut_pauses else "Keep sound running from the first frame to the last. No silent gaps."


def mechanics(refs: list[dict]) -> list[dict]:
    """What these edits have in common, as rows of {key, label, value, step, basis, support, of}."""
    n = len(refs)
    m = [r["edit"]["measured"] for r in refs]
    seen = [r["edit"]["seen"] for r in refs]
    rows = []

    hook, support = _mode(s.get("hook_edit") for s in seen)
    first = _median(x.get("first_cut_seconds") for x in m)
    burst = _median(x.get("cuts_in_first_3s") for x in m)
    if hook:
        step = _HOOK_STEP[hook]
        if burst is not None:
            step += f" Make {int(round(burst))} cuts in the first 3 seconds." if burst >= 1.5 else \
                    " Make one cut in the first 3 seconds." if burst >= 0.5 else " Hold the first shot for 3 seconds."
        rows.append({"key": "hook", "label": "First 3 seconds", "value": hook.replace("_", " "), "step": step,
                     "basis": "seen+measured" if burst is not None else "seen", "support": support, "of": n})
    elif burst is not None:
        rows.append({"key": "hook", "label": "First 3 seconds", "value": f"{burst:g} cuts",
                     "step": f"First cut at {first:.1f}s." if first is not None else "Hold the first shot.",
                     "basis": "measured", "support": sum(1 for x in m if "cuts_in_first_3s" in x), "of": n})

    shot = _median(x.get("avg_shot_seconds") for x in m)
    uncut = False
    if shot:
        uncut = _median(x.get("cut_count") for x in m) == 0
        band = "long_take" if uncut else pace_band(shot)
        rows.append({"key": "cadence", "label": "Cut rhythm", "value": "one take" if uncut else f"{shot:.1f}s a shot",
                     "step": "Keep it one take. No cuts." if uncut
                     else "Let the shot run. Cut only when the subject changes." if band == "long_take"
                     else f"Change the picture about every {shot:.1f} seconds.",
                     "basis": "measured", "support": sum(1 for x in m if "avg_shot_seconds" in x), "of": n})

    cap, support = _mode(s.get("caption_style") for s in seen)
    if cap:
        rows.append({"key": "captions", "label": "Captions", "value": cap.replace("_", " "), "step": _CAPTION_STEP[cap],
                     "basis": "seen", "support": support, "of": n})

    tally: dict[str, int] = {}
    for s in seen:
        for o in s.get("overlays") or []:
            tally[o] = tally.get(o, 0) + 1
    top = [(o, c) for o, c in sorted(tally.items(), key=lambda kv: (-kv[1], kv[0])) if c * 3 >= n][:3]
    if top:
        text = ", ".join(_OVERLAY_STEP[o] for o, _ in top)
        rows.append({"key": "inserts", "label": "Inserts and zooms", "value": ", ".join(o.replace("_", " ") for o, _ in top),
                     "step": text[0].upper() + text[1:] + ".", "basis": "seen", "support": top[0][1], "of": n})

    quiet, loud = _median(x.get("silence_ratio") for x in m), _median(x.get("loudness_lufs") for x in m)
    if quiet is not None:
        # Low silence means "pauses were cut" only when somebody speaks and there are cuts. Under music it means the music runs on.
        spoken = refs[0]["footage"] in SPOKEN or CAPTION_FAMILY.get(cap) == "spoken"
        step = (_sound_step(spoken and not uncut) if quiet < 0.03
                else f"Leave short pauses. About {round(quiet * 100)}% of the sound is silence.")
        if loud is not None:
            step += f" Mix to about {round(loud)} LUFS."
        rows.append({"key": "audio", "label": "Sound", "value": f"{round(quiet * 100)}% silence", "step": step,
                     "basis": "measured", "support": sum(1 for x in m if "silence_ratio" in x), "of": n})
    return rows


def _style(key: tuple[str, str, str], refs: list[dict]) -> dict:
    kind, band, family = key
    refs = sorted(refs, key=lambda r: (-r["views"], r["id"]))
    creators = {r["author"].lower() or r["id"] for r in refs}
    dur = _median(r["duration"] for r in refs)
    shot = _median(r["edit"]["measured"].get("avg_shot_seconds") for r in refs)
    return {
        "style_id": "edit_" + hashlib.sha1("|".join(key).encode()).hexdigest()[:12],
        "footage": kind, "pace": band, "caption_family": family,
        "label": f"{PACE_LABEL[band]}, {FAMILY_LABEL[family]}",
        "creator_count": len(creators), "proven": len(creators) >= PROVEN_CREATORS,
        "median_views": int(statistics.median(r["views"] for r in refs)),
        "newest_age_days": min(r["age_days"] for r in refs),
        "typical_seconds": round(dur, 1) if dur else None,
        "median_shot_seconds": round(shot, 2) if shot else None,
        "verticals": sorted({r["vertical"] for r in refs}),
        "mechanics": mechanics(refs),
        "reference_ids": [r["id"] for r in refs],
    }


def _styles(groups: dict) -> list[dict]:
    return sorted((_style(k, v) for k, v in groups.items()), key=lambda s: (not s["proven"], -s["creator_count"], -s["median_views"], s["style_id"]))


def _footage_types(refs) -> list[dict]:
    return [{"key": k, **v, "references": sum(1 for r in refs if r["footage"] == k)} for k, v in FOOTAGE_TYPES.items()]


def build(items, *, now_ts, max_age_days=recency.DEFAULT_MAX_AGE_DAYS, min_views: int = MIN_VIEWS) -> dict:
    """Edit styles from recent hits whose frames were seen and whose cuts were measured."""
    window = recency.clamp_max_age(max_age_days)
    stats = {"input_items": 0, "too_old_or_undated": 0, "below_min_views": 0, "footage_not_seen": 0, "edit_not_read": 0}
    refs, groups = [], {}
    for it in items or []:
        if not isinstance(it, dict):
            continue
        stats["input_items"] += 1
        if not recency.is_recent(it.get("published_at"), now_ts, window):
            stats["too_old_or_undated"] += 1
            continue
        if (_num(it.get("views")) or 0) < min_views:
            stats["below_min_views"] += 1
            continue
        kind = footage_type(it)
        if kind is None:
            stats["footage_not_seen"] += 1
            continue
        edit = read_edit(it)
        family = CAPTION_FAMILY.get(edit["seen"].get("caption_style"))
        if "pace" not in edit or family is None:
            stats["edit_not_read"] += 1
            continue
        ref = _reference(it, kind, edit, now_ts)
        refs.append(ref)
        groups.setdefault((kind, edit["pace"], family), []).append(ref)
    styles = _styles(groups)
    refs.sort(key=lambda r: (-r["views"], r["id"]))
    stats["references"], stats["styles"] = len(refs), len(styles)
    return {
        "schema": SCHEMA, "generated_at": int(now_ts), "max_age_days": window, "min_views": min_views, "stats": stats,
        "footage_types": _footage_types(refs),
        "styles": styles, "references": refs,
    }


def only(doc: dict, platform: str | None, ids=None) -> dict:
    """The same document made from the clips of one platform, and from `ids` when given: every count, step and proof is
    theirs alone. None: all clips.
    The document does not keep the clips it left out, so their counts are not in `stats`."""
    if platform is None and ids is None:
        return doc
    refs = [r for r in doc.get("references") or [] if platform in (None, r.get("platform")) and (ids is None or r["id"] in ids)]
    groups: dict[tuple, list[dict]] = {}
    for r in refs:
        groups.setdefault((r["footage"], r["edit"]["pace"], CAPTION_FAMILY[r["edit"]["seen"]["caption_style"]]), []).append(r)
    styles = _styles(groups)
    return {**doc, "stats": {"references": len(refs), "styles": len(styles)}, "footage_types": _footage_types(refs),
            "references": refs, "styles": styles}


def _words(text) -> set[str]:
    return {w for w in _WORD_RE.findall(str(text or "").lower()) if w not in _STOP}


def edit_plan(style: dict, raw_seconds: float | None = None, has_speech: bool | None = None) -> dict:
    """The style as steps for footage of this length. The final cut is never longer than the footage."""
    target = style.get("typical_seconds")
    whole = bool(raw_seconds) and (not target or raw_seconds <= target + 1)  # about as long as the usual edit: use all of it
    if whole:
        target = raw_seconds
    shot = style.get("median_shot_seconds")
    steps = []
    if target:
        said = int(target + 0.5)  # as the page rounds, so the step and the timeline name one number
        if whole:
            step = f"Use all {raw_seconds:.10g} seconds."
        else:
            step = f"Cut down to about {said} seconds" + (f" from your {raw_seconds:.10g} seconds." if raw_seconds else ".")
        steps.append({"key": "length", "label": "Length", "step": step, "basis": "measured"})
    for m in style["mechanics"]:
        step = m["step"]
        if m["key"] == "cadence" and target and shot and style["pace"] != "long_take":
            cuts = int(target / shot + 0.5) - 1
            step += f" That is about {cuts} cut{'s' if cuts != 1 else ''}." if cuts > 0 else " At this length that is one shot."
        if has_speech is False:
            step = step.replace(_sound_step(True), _sound_step(False)).replace("Open on your face already talking", "Open on your face")
            if m["key"] == "captions" and style["caption_family"] == "spoken":
                step = "Nobody speaks, so tell the story in short text lines. Change the line with the picture."
        steps.append({"key": m["key"], "label": m["label"], "step": step, "basis": m["basis"]})
    shown = target if whole else round(target, 1) if target else None  # raw > target + 1 here, so rounding stays inside the footage
    return {"target_seconds": shown, "steps": steps}


def match(doc: dict, *, footage: str | None = None, about: str = "", seconds: float | None = None,
          has_speech: bool | None = None, now_ts=None, k: int = 5) -> dict:
    """Styles that fit raw footage, best first, each with an edit plan and its real references.

    The footage type is a gate, not a score. A related type is offered only when the exact type has nothing.
    """
    if footage is not None and footage not in FOOTAGE_TYPES:
        raise ValueError(f"unknown footage type: {footage}; choose from {', '.join(FOOTAGE_TYPES)}")
    if seconds is not None and (_num(seconds) is None or seconds <= 0):
        raise ValueError("seconds must be a positive number")
    kind = footage or infer_footage(about)
    base = {"schema": MATCH_SCHEMA, "footage": kind, "inferred": footage is None and kind is not None,
            "about": about, "seconds": seconds, "matches": []}
    if kind is None:
        return {**base, "status": "need_footage_type", "why": "Say what kind of footage it is."}

    t = float(doc.get("generated_at") or 0) if now_ts is None else float(now_ts)
    window = recency.clamp_max_age(doc.get("max_age_days"))
    refs = {r["id"]: {**r, "age_days": round(recency.age_days(r["published_at"], t), 1)} for r in doc.get("references") or [] if recency.is_recent(r.get("published_at"), t, window)}
    topic, words = verticals.classify(about), _words(about)

    def options(kinds):
        return [(s, [refs[i] for i in s["reference_ids"] if i in refs]) for s in doc.get("styles") or [] if s["footage"] in kinds]

    exact = True
    pool = [(s, r) for s, r in options((kind,)) if r]
    if not pool:
        exact, pool = False, [(s, r) for s, r in options(RELATED[kind]) if r]
    scored = []
    for s, rs in pool:
        reasons = []
        proof = min(1.0, len({r["author"].lower() for r in rs}) / 4.0)
        fresh = 1.0 - min(1.0, min(recency.age_days(r["published_at"], t) for r in rs) / window)
        reach = min(1.0, math.log10(max(1.0, statistics.median(r["views"] for r in rs)) / MIN_VIEWS + 1.0) / 1.5)

        def closeness(r):
            overlap = len(words & _words(r["title"] + " " + r["what_happens"]))
            return (topic != verticals.GENERAL and r["vertical"] == topic) * 0.6 + min(1.0, overlap / 3.0) * 0.4

        rs = sorted(rs, key=lambda r: (-closeness(r), -r["views"], r["id"]))
        near = closeness(rs[0])
        length = 0.5
        if seconds and s.get("typical_seconds"):
            length = min(1.0, seconds / s["typical_seconds"])
            if length < 0.7:
                reasons.append(f"your footage is shorter than the usual {s['typical_seconds']:.0f}s")
        voice = 0.5
        speech = has_speech if has_speech is not None else (True if kind in SPOKEN else None)
        if speech is not None:
            voice = 1.0 if (s["caption_family"] == "spoken") == speech else 0.3
        score = 0.30 * near + 0.20 * proof + 0.15 * reach + 0.15 * length + 0.10 * voice + 0.10 * fresh
        n = len({r["author"].lower() for r in rs})
        reasons.insert(0, f"{n} creator{'s' if n != 1 else ''}, {int(statistics.median(r['views'] for r in rs)) // 1000:,}K median views with this edit on "
                          + ("the same kind of footage" if exact else FOOTAGE_TYPES[s["footage"]]["label"].lower() + " footage"))
        if near >= 0.6:
            reasons.append(f"includes {verticals.label(topic)} videos like yours")
        scored.append((round(100 * score * (1.0 if exact else 0.6), 1), s, rs, reasons))
    scored.sort(key=lambda x: (-x[0], x[1]["style_id"]))
    base["matches"] = [{
        "score": sc, "fit": "exact" if exact else "close", "style_id": s["style_id"], "label": s["label"], "footage": s["footage"],
        "proven": len({r["author"].lower() or r["id"] for r in rs}) >= PROVEN_CREATORS, "reasons": why, "plan": edit_plan(s, seconds, has_speech), "references": rs[:4],
    } for sc, s, rs, why in scored[:max(1, k)]]
    if not base["matches"]:
        return {**base, "status": "no_match", "why": "No recent hit with this kind of footage was read yet."}
    return {**base, "status": "ok", "why": f"{len(base['matches'])} edit styles for {FOOTAGE_TYPES[kind]['label'].lower()} footage"}
