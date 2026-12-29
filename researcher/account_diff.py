"""Multi-Step Within-Account Differential Format Analyzer.

Compares a creator's viral repeatable format reels against the OTHER reels on the
same account to isolate why that specific format outperforms the creator's own
baseline, then distills the gap into 2 to 3 crisp takeaways.

Pure Python standard library only.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import json
import math
import os
import re
import sqlite3
import statistics
import time
from typing import Any, Callable


SCHEMA_VERSION = "account_diff/1"
DEFAULT_MIN_VIRAL_VIEWS = 50_000
DEFAULT_BASELINE_WINDOW_DAYS = 90
MIN_CONTROL_REELS = 2
MIN_DRIVER_SHARE = 0.5  # a difference is only named when at least this share of the hits shows it
MIN_DRIVER_HITS = 3     # and at least this many hits

_EM_DASH_RE = re.compile(r"\s*[\u2014\u2013]\s*")
_WORD_RE = re.compile(r"[A-Za-z0-9$%']+")
_WHITESPACE_RE = re.compile(r"\s+")
_EXTRA_COMMA_RE = re.compile(r",\s*,")
_OPENING_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_STYLE_SEPARATOR_RE = re.compile(r"[\s\-]+")
_SERIES_LABEL_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9\s]{2,32}?)\s*[:|]\s*\S+")
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
_LIST_PREFIX_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")
_DRIVEN_BY_RE = re.compile(r"\bdriven\s+by\b", re.IGNORECASE)
_NUMBER_TOKEN_RE = re.compile(
    r"(?:\$?\d+(?:[.,]\d+)?[kKmMbBxX%]?|\b(?:three|four|five|six|seven|eight|nine|ten)\b)",
    re.IGNORECASE,
)
_YOU_OR_STOP_RE = re.compile(
    r"\b(?:you|your|you're|youre|stop|quit|never|don't|dont|watch|listen|wait)\b",
    re.IGNORECASE,
)
_NUMBERED_LIST_RE = re.compile(
    r"(?:^\s*(?:top\s+)?\d+\b|\b(?:top\s+)?[2-9]\d?\s+"
    r"(?:ways|things|tools|tips|steps|mistakes|habits|reasons|apps|prompts|"
    r"tricks|hacks|secrets|rules|signs|lessons|workflows|ideas|features|examples)\b)",
    re.IGNORECASE,
)
_CONTRARIAN_RE = re.compile(
    r"\b(?:stop\s+(?:doing|using|wasting|making|trying|buying|building|posting)|"
    r"nobody\s+talks\s+about|unpopular\s+opinion|don't\s+(?:use|do|buy|make)|"
    r"dont\s+(?:use|do|buy|make)|quit\s+\w+ing|wrong\s+way|why\s+everyone|"
    r"most\s+people\s+(?:get|do|fail|miss)|lie\s+about|myth\b|overrated)\b",
    re.IGNORECASE,
)
_PROOF_DOLLAR_RE = re.compile(
    r"(?:\$\s*\d[\d,.]*[kKmMbB]?|\b\d+(?:\.\d+)?\s*(?:k|m)\s*/?\s*(?:mo|month|yr|year|views|users|followers|downloads|subs)\b|"
    r"\b(?:mrr|arr|revenue|profit|sales|went\s+from|0\s+to\s+\d|made\s+\$|earned\s+\$|grew\s+to|results?\s+after|"
    r"in\s+\d+\s+(?:days?|hours?|mins?|minutes?|seconds?|weeks?)|\d+(?:\.\d+)?[xX]\s+(?:faster|more|views|growth|lift|roi))\b)",
    re.IGNORECASE,
)
_BEFORE_AFTER_RE = re.compile(
    r"\b(?:before\s*(?:&|and|vs\.?|to)\s*after|day\s*1\s*vs\.?\s*day\s*\d+|"
    r"transformation|instead\s+of|vs\.?\s+(?:the\s+)?old\s+way|side[\s-]by[\s-]side)\b",
    re.IGNORECASE,
)
_HOW_TO_RE = re.compile(
    r"\b(?:how\s+(?:to|i\s+(?:built|made|automate|automated|grew|use|set\s+up|run|created))|"
    r"step[\s-]by[\s-]step|tutorial|walkthrough|watch\s+me\s+(?:build|make|create|fix)|"
    r"exact\s+(?:setup|workflow|system|playbook|process))\b",
    re.IGNORECASE,
)
_QUESTION_START_RE = re.compile(
    r"^(?:why|what|how|have\s+you|did\s+you|do\s+you|are\s+you|would\s+you|ever\s+wondered|want\s+to)\b",
    re.IGNORECASE,
)
_SERIES_MARKER_RE = re.compile(
    r"(?:\b(?:part|pt\.?|ep\.?|episode|day|week|challenge|vol\.?|round|chapter|log|session)\s*#?\s*\d+\b|"
    r"(?:^|\s)#\d+\b)",
    re.IGNORECASE,
)
_CONCRETE_PROOF_DEMO_RE = re.compile(
    r"(?:\$\s*\d|\b(?:mrr|arr|revenue|profit|sales|clients?|demo|walkthrough|"
    r"screen\s*recording|dashboard|live\s+build|workflow|step[\s-]by[\s-]step|"
    r"template|blueprint|benchmark|results?|before\s*(?:&|and|vs\.?)\s*after|"
    r"\d+(?:\.\d+)?[xX%]|\d+\s+(?:steps?|workflows?|prompts?|tools?|templates?|days?))\b)",
    re.IGNORECASE,
)

_VISUAL_STYLE_MAP = {
    "screen_ui": "screen_ui",
    "screen recording or app demo": "screen_ui",
    "screen recording": "screen_ui",
    "app demo": "screen_ui",
    "software demo": "screen_ui",
    "ui demo": "screen_ui",
    "screen demo": "screen_ui",
    "ui_output_flash": "screen_ui",
    "product_demo": "screen_ui",
    "split_screen": "split_screen",
    "split screen or comparison": "split_screen",
    "split screen": "split_screen",
    "split-screen": "split_screen",
    "side by side": "split_screen",
    "side-by-side": "split_screen",
    "side_by_side_split": "split_screen",
    "comparison": "split_screen",
    "before and after": "split_screen",
    "workout_demo": "workout_demo",
    "demonstration or workout": "workout_demo",
    "workout": "workout_demo",
    "exercise": "workout_demo",
    "fitness demo": "workout_demo",
    "physical demo": "workout_demo",
    "physical_demo": "workout_demo",
    "demonstration": "workout_demo",
    "cooking demo": "workout_demo",
    "broll_montage": "broll_montage",
    "b-roll montage": "broll_montage",
    "broll montage": "broll_montage",
    "edit or montage": "broll_montage",
    "montage": "broll_montage",
    "edit": "broll_montage",
    "text over background video": "broll_montage",
    "text_on_broll": "broll_montage",
    "vlog or day in the life": "broll_montage",
    "vlog": "broll_montage",
    "day in the life": "broll_montage",
    "talking_head": "talking_head",
    "talking head": "talking_head",
    "talking-head": "talking_head",
    "direct to camera": "talking_head",
    "direct_camera_thesis": "talking_head",
    "podcast or interview clip": "talking_head",
    "podcast": "talking_head",
    "interview": "talking_head",
    "street interview": "talking_head",
    "dialogue_exchange": "talking_head",
}

_VISUAL_LABELS = {
    "screen_ui": "screen-UI demo",
    "talking_head": "talking-head",
    "split_screen": "split-screen comparison",
    "workout_demo": "physical demonstration",
    "broll_montage": "B-roll or vlog montage",
    "other": "mixed visual",
}

_HOOK_TYPE_MAP = {
    "numbered_list": "numbered_list",
    "list or steps": "numbered_list",
    "list": "numbered_list",
    "steps": "numbered_list",
    "contrarian_callout": "contrarian_callout",
    "controversy or callout": "contrarian_callout",
    "contrarian": "contrarian_callout",
    "callout": "contrarian_callout",
    "bold claim": "contrarian_callout",
    "proof_or_dollar_result": "proof_or_dollar_result",
    "result first": "proof_or_dollar_result",
    "proof": "proof_or_dollar_result",
    "result": "proof_or_dollar_result",
    "question_hook": "question_hook",
    "question": "question_hook",
    "how_to_tutorial": "how_to_tutorial",
    "demo starts at once": "how_to_tutorial",
    "how_to": "how_to_tutorial",
    "tutorial": "how_to_tutorial",
    "before_after": "before_after",
    "comparison": "before_after",
    "direct_story": "direct_story",
    "story start": "direct_story",
    "story": "direct_story",
    "pov or skit setup": "direct_story",
}

_HOOK_LABELS = {
    "numbered_list": "numbered list hook",
    "contrarian_callout": "contrarian callout hook",
    "proof_or_dollar_result": "proof-first result hook",
    "question_hook": "question hook",
    "how_to_tutorial": "how-to demo hook",
    "before_after": "before-and-after hook",
    "direct_story": "direct story opening",
}

_STRONG_HOOK_TYPES = {
    "numbered_list",
    "contrarian_callout",
    "proof_or_dollar_result",
    "before_after",
    "how_to_tutorial",
}


def _sanitize_text(text: str) -> str:
    """Strip em/en dashes and normalize whitespace."""
    cleaned = _EM_DASH_RE.sub(", ", str(text or ""))
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    cleaned = _EXTRA_COMMA_RE.sub(",", cleaned)
    return cleaned


def _safe_int(val: Any, default: int = 0) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
        return out if math.isfinite(out) else None
    except (TypeError, ValueError):
        return None


def _coerce_optional_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and val in (0, 1):
        return bool(val)
    if isinstance(val, str):
        low = val.strip().lower()
        if low in ("true", "yes", "1"):
            return True
        if low in ("false", "no", "0"):
            return False
    return None


def _parse_ts(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if not math.isfinite(float(val)) or val <= 0:
            return None
        ts = int(val)
        if ts > 10_000_000_000:
            ts = ts // 1000
        return ts
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        if s.isdigit():
            return _parse_ts(int(s))
        try:
            iso = s[:-1] + "+00:00" if s.endswith("Z") else s
            dt = datetime.fromisoformat(iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            return None
    return None


def _parse_json_dict(val: Any) -> dict[str, Any]:
    if isinstance(val, dict):
        return dict(val)
    if isinstance(val, str) and val.strip():
        try:
            parsed = json.loads(val)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            pass
    return {}


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    return float(statistics.median(values))


def _median_sorted(values: list[float]) -> float:
    mid = len(values) // 2
    if not values:
        return 0.0
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac)


def _format_views(n: float | int | None) -> str:
    if n is None:
        return "0"
    val = float(n)
    if val >= 1_000_000:
        s = f"{val / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{s}M"
    if val >= 10_000:
        return f"{int(round(val / 1_000))}K"
    if val >= 1_000:
        s = f"{val / 1_000:.1f}".rstrip("0").rstrip(".")
        return f"{s}K"
    return str(int(round(val)))


def _format_pct(rate: float) -> str:
    return f"{int(round(max(0.0, min(1.0, rate)) * 100))}%"


def _format_seconds(sec: float) -> str:
    return f"{int(round(sec))}s"


def _normalize_author(author: Any) -> str:
    raw = str(author or "").strip()
    return raw.lstrip("@")


def _opening_clause(title: str, text: str) -> str:
    primary = (title or "").strip() or (text or "").strip()
    if not primary:
        return ""
    first_line = primary.splitlines()[0].strip()
    parts = _OPENING_SPLIT_RE.split(first_line, maxsplit=1)
    return parts[0].strip()


def _normalized_prefix(words: list[str]) -> str:
    words = [w.lower() for w in words if not w.isdigit()]
    if len(words) < 3:
        return ""
    return " ".join(words[:3])


def _normalize_visual_style(
    visual: Any,
    archetype: Any,
    desc_meta: dict[str, Any],
    combined_text: str,
) -> str:
    candidates = [
        visual,
        desc_meta.get("visual"),
        desc_meta.get("hook_visual_type"),
        archetype,
    ]
    for raw in candidates:
        if not isinstance(raw, str) or not raw.strip():
            continue
        low = raw.strip().lower()
        key = _STYLE_SEPARATOR_RE.sub("_", low)
        if low in _VISUAL_STYLE_MAP:
            return _VISUAL_STYLE_MAP[low]
        if key in _VISUAL_STYLE_MAP:
            return _VISUAL_STYLE_MAP[key]
        if any(tok in low for tok in ("screen", "app demo", "ui", "software", "dashboard", "product_demo")):
            return "screen_ui"
        if any(tok in low for tok in ("split", "side by side", "comparison", "before")):
            return "split_screen"
        if any(tok in low for tok in ("workout", "exercise", "fitness", "physical", "cooking", "demonstration")):
            return "workout_demo"
        if any(tok in low for tok in ("broll", "b-roll", "montage", "vlog", "day in the life", "diary", "lifestyle")):
            return "broll_montage"
        if any(tok in low for tok in ("talking", "camera", "podcast", "interview", "monologue")):
            return "talking_head"

    if _coerce_optional_bool(desc_meta.get("has_screen_ui")) is True:
        return "screen_ui"
    if _coerce_optional_bool(desc_meta.get("speaker_on_camera")) is True:
        return "talking_head"

    low_text = combined_text.lower()
    if any(tok in low_text for tok in ("screen recording", "app demo", "ui demo", "dashboard", "workflow demo", "walkthrough")):
        return "screen_ui"
    if any(tok in low_text for tok in ("split screen", "before and after", "before vs after")):
        return "split_screen"
    if any(tok in low_text for tok in ("workout", "reps", "sets of", "gym form", "recipe demo")):
        return "workout_demo"
    if any(tok in low_text for tok in ("day in my life", "morning routine", "vlog", "diary", "weekend recap")):
        return "broll_montage"
    return "other"


def _normalize_hook_type(
    hook_pattern: Any,
    desc_meta: dict[str, Any],
    opening: str,
    combined_text: str,
) -> str:
    for raw in (hook_pattern, desc_meta.get("hook_type")):
        if not isinstance(raw, str) or not raw.strip():
            continue
        low = raw.strip().lower()
        key = _STYLE_SEPARATOR_RE.sub("_", low)
        if low in _HOOK_TYPE_MAP:
            return _HOOK_TYPE_MAP[low]
        if key in _HOOK_TYPE_MAP:
            return _HOOK_TYPE_MAP[key]

    probe = opening or combined_text[:140]
    if _BEFORE_AFTER_RE.search(probe):
        return "before_after"
    if _CONTRARIAN_RE.search(probe):
        return "contrarian_callout"
    if _PROOF_DOLLAR_RE.search(probe):
        return "proof_or_dollar_result"
    if _NUMBERED_LIST_RE.search(probe):
        return "numbered_list"
    if _HOW_TO_RE.search(probe):
        return "how_to_tutorial"
    if "?" in probe or _QUESTION_START_RE.search(probe):
        return "question_hook"
    return "direct_story"


def extract_reel_features(
    item: dict[str, Any],
    *,
    recurring_prefixes: set[str] | None = None,
) -> dict[str, Any]:
    """Extract comparable structural signals for one reel using stdlib only."""
    title = str(item.get("title") or "").strip()
    text = str(item.get("text") or "").strip()
    transcript = str(item.get("transcript") or "").strip()
    desc_meta = item.get("desc_meta")
    if not isinstance(desc_meta, dict):
        desc_meta = _parse_json_dict(desc_meta)
    combined = " ".join(part for part in (title, text, transcript) if part).strip()

    opening = _opening_clause(title, text or transcript)
    opening_words = _WORD_RE.findall(opening)
    first_8 = " ".join(opening_words[:8])
    first_10 = " ".join(opening_words[:10])

    visual_style = _normalize_visual_style(
        item.get("visual"),
        item.get("archetype"),
        desc_meta,
        combined,
    )
    hook_type = _normalize_hook_type(
        item.get("hook_pattern"),
        desc_meta,
        opening,
        combined,
    )

    has_number_first_8 = bool(_NUMBER_TOKEN_RE.search(first_8))
    has_you_or_stop = bool(_YOU_OR_STOP_RE.search(first_10))

    raw_dur = (
        item.get("duration")
        if item.get("duration") is not None
        else item.get("duration_s")
        if item.get("duration_s") is not None
        else item.get("duration_seconds")
        if item.get("duration_seconds") is not None
        else desc_meta.get("duration")
    )
    dur_f = _safe_float(raw_dur)
    duration_s = round(dur_f, 2) if (dur_f is not None and dur_f > 0) else None

    # The transcript may provide hook evidence, but series prefixes come from title/caption.
    prefix = _normalized_prefix(opening_words) if title or text else ""
    has_series_marker = bool(
        _SERIES_MARKER_RE.search(title)
        or _SERIES_MARKER_RE.search(text[:160])
        or (recurring_prefixes and prefix and prefix in recurring_prefixes)
    )

    vlm_speaker = (
        _coerce_optional_bool(desc_meta.get("speaker_on_camera"))
        if desc_meta and "speaker_on_camera" in desc_meta
        else None
    )
    vlm_screen_ui = (
        _coerce_optional_bool(desc_meta.get("has_screen_ui"))
        if desc_meta and "has_screen_ui" in desc_meta
        else None
    )

    has_concrete_proof_or_demo = bool(
        visual_style in ("screen_ui", "split_screen", "workout_demo")
        or vlm_screen_ui is True
        or hook_type in ("proof_or_dollar_result", "before_after")
        or _CONCRETE_PROOF_DEMO_RE.search(combined[:260])
    )

    return {
        "visual_style": visual_style,
        "hook_type": hook_type,
        "opening_word_count": len(opening_words),
        "has_number_in_first_8_words": has_number_first_8,
        "has_you_or_stop_hook": has_you_or_stop,
        "duration_s": duration_s,
        "has_series_marker": has_series_marker,
        "has_concrete_proof_or_demo": has_concrete_proof_or_demo,
        "vlm_speaker_on_camera": vlm_speaker,
        "vlm_has_screen_ui": vlm_screen_ui,
    }


def _normalize_item(raw: dict[str, Any], recurring_prefixes: set[str]) -> dict[str, Any]:
    item = dict(raw or {})
    metrics = item.get("metrics") if isinstance(item.get("metrics"), dict) else {}
    numbers = item.get("numbers") if isinstance(item.get("numbers"), dict) else {}
    views = item.get("views")
    if views is None:
        views = metrics.get("views")
    if views is None:
        views = numbers.get("views")
    item["views"] = max(0, _safe_int(views, 0))
    item["published_at_ts"] = _parse_ts(item.get("published_at"))
    item["desc_meta"] = _parse_json_dict(item.get("desc_meta"))
    features = extract_reel_features(item, recurring_prefixes=recurring_prefixes)
    item["_features"] = features
    item["duration_s"] = features["duration_s"]

    explicit_fmt = str(item.get("format_key") or "").strip().lower()
    if explicit_fmt:
        item["resolved_format_key"] = explicit_fmt
    else:
        arch = str(item.get("archetype") or "").strip().lower()
        if arch:
            item["resolved_format_key"] = arch
        else:
            hook_bucket = "strong_hook" if features["hook_type"] in _STRONG_HOOK_TYPES else features["hook_type"]
            item["resolved_format_key"] = f"{features['visual_style']}__{hook_bucket}"
    return item


def _find_recurring_prefixes(items: list[dict[str, Any]]) -> set[str]:
    prefix_to_clauses: dict[str, set[str]] = {}
    label_to_clauses: dict[str, set[str]] = {}
    for it in items:
        title = str(it.get("title") or "")
        text = str(it.get("text") or "")
        clause = _opening_clause(title, text)
        words = _WORD_RE.findall(clause)
        norm_clause = " ".join(w.lower() for w in words)
        if not norm_clause:
            continue
        prefix = _normalized_prefix(words)
        if prefix:
            prefix_to_clauses.setdefault(prefix, set()).add(norm_clause)
        sep_match = _SERIES_LABEL_RE.match(clause)
        if sep_match and prefix:
            label = " ".join(w.lower() for w in _WORD_RE.findall(sep_match.group(1)))
            if label:
                label_to_clauses.setdefault(prefix, set()).add(norm_clause)

    recurring = {p for p, clauses in label_to_clauses.items() if len(clauses) >= 2}
    recurring |= {p for p, clauses in prefix_to_clauses.items() if len(clauses) >= 3}
    return recurring


def partition_account_reels(
    creator_items: list[dict[str, Any]],
    *,
    target_format_key: str | None = None,
    min_viral_views: int = DEFAULT_MIN_VIRAL_VIEWS,
    now_ts: int | None = None,
    baseline_window_days: int = DEFAULT_BASELINE_WINDOW_DAYS,
) -> dict[str, Any]:
    """Step 1: Partition one creator's catalog into viral format reels vs within-account control reels."""
    raw_items = [dict(it) for it in (creator_items or []) if isinstance(it, dict)]
    recurring_prefixes = _find_recurring_prefixes(raw_items)
    normalized = [_normalize_item(it, recurring_prefixes) for it in raw_items]

    author = ""
    platform = ""
    for it in normalized:
        if not author and it.get("author"):
            author = _normalize_author(it.get("author"))
        if not platform and it.get("platform"):
            platform = str(it.get("platform")).strip().lower()
        if author and platform:
            break

    # Apply baseline window when timestamps are available.
    filtered_out_old = 0
    if baseline_window_days and baseline_window_days > 0 and normalized:
        timestamps = [it["published_at_ts"] for it in normalized if it["published_at_ts"] is not None]
        if timestamps:
            ref_ts = int(now_ts) if now_ts is not None else max(timestamps)
            cutoff = ref_ts - int(baseline_window_days * 86400)
            scoped = []
            for it in normalized:
                ts = it["published_at_ts"]
                if ts is None or ts >= cutoff:
                    scoped.append(it)
                else:
                    filtered_out_old += 1
            normalized = scoped

    total_reels = len(normalized)
    views_sorted = sorted(float(it["views"]) for it in normalized)
    median_views = round(_median_sorted(views_sorted), 1)
    p25_views = round(_percentile(views_sorted, 25), 1)
    p75_views = round(_percentile(views_sorted, 75), 1)

    clusters: dict[str, list[dict[str, Any]]] = {}
    for it in normalized:
        clusters.setdefault(it["resolved_format_key"], []).append(it)

    cluster_stats: dict[str, dict[str, Any]] = {}
    for fk, members in clusters.items():
        m_views = [float(m["views"]) for m in members]
        cluster_stats[fk] = {
            "count": len(members),
            "viral_count": sum(1 for v in m_views if v >= min_viral_views),
            "median_views": round(_median(m_views), 1),
            "max_views": int(max(m_views)) if m_views else 0,
        }

    resolved_target = str(target_format_key).strip().lower() if target_format_key else None
    if not resolved_target and clusters:
        recurring_viral = [
            fk for fk, st in cluster_stats.items()
            if st["count"] >= 2 and st["viral_count"] >= 1
        ]
        recurring_any = [fk for fk, st in cluster_stats.items() if st["count"] >= 2]
        pool = recurring_viral or recurring_any or list(cluster_stats.keys())
        resolved_target = max(
            pool,
            key=lambda fk: (
                cluster_stats[fk]["median_views"],
                cluster_stats[fk]["viral_count"],
                cluster_stats[fk]["max_views"],
                fk,
            ),
        )

    other_format_items = [
        it for it in normalized if it["resolved_format_key"] != resolved_target
    ]
    other_format_median = (
        _median([float(it["views"]) for it in other_format_items])
        if other_format_items
        else None
    )

    # Viral floor: clears min_viral_views AND beats account median (or top quartile when
    # consistently strong, or beats the non-target format baseline when the viral format
    # represents >=50% of the catalog and shifts the overall median upward).
    median_floor = max(float(min_viral_views), 1.5 * median_views)
    quartile_floor = max(float(min_viral_views), p75_views)
    other_fmt_floor = (
        max(float(min_viral_views), 1.5 * other_format_median)
        if other_format_median is not None
        else None
    )

    all_matching_are_viral = bool(
        normalized
        and not other_format_items
        and all(it["views"] >= min_viral_views for it in normalized)
    )

    explicit_target = bool(target_format_key and str(target_format_key).strip())
    viral_format_reels: list[dict[str, Any]] = []
    other_account_reels: list[dict[str, Any]] = []

    for it in normalized:
        v = float(it["views"])
        matches_fmt = (it["resolved_format_key"] == resolved_target)
        if matches_fmt and v >= min_viral_views:
            clears_bar = (
                explicit_target
                or all_matching_are_viral
                or v >= median_floor
                or v >= quartile_floor
                or (other_fmt_floor is not None and v >= other_fmt_floor)
            )
            if clears_bar:
                viral_format_reels.append(it)
                continue
        if (not matches_fmt) or v < min_viral_views or v < 1.2 * median_views:
            other_account_reels.append(it)

    viral_format_reels.sort(key=lambda x: (-x["views"], str(x.get("url") or "")))
    other_account_reels.sort(key=lambda x: (-x["views"], str(x.get("url") or "")))

    # Within-account bucket contrasts (e.g. winning format 4/6 >= 50K vs dead format 0/8 >= 50K)
    bucket_contrasts: list[dict[str, Any]] = []
    for fk, members in clusters.items():
        stats = cluster_stats[fk]
        hits = stats["viral_count"]
        total_b = stats["count"]
        label = next(
            (str(m.get("format_label") or "").strip() for m in members if m.get("format_label")),
            fk.replace("|", " / ").replace("__", " / ").replace("_", " ").title(),
        )
        bucket_contrasts.append({
            "format_key": fk,
            "format_label": label,
            "total_reels": total_b,
            "hits_50k": hits,
            "hit_rate_50k": round(hits / total_b, 3) if total_b else 0.0,
            "ratio_text": f"{hits}/{total_b}",
            "median_views": stats["median_views"],
            "is_target": fk == resolved_target,
            "is_dead_bucket": hits == 0 and total_b >= 2,
        })
    bucket_contrasts.sort(
        key=lambda b: (not b["is_target"], -b["hit_rate_50k"], -b["median_views"], -b["total_reels"])
    )

    has_control_group = len(other_account_reels) >= MIN_CONTROL_REELS
    viral_median_views = round(
        _median_sorted([float(it["views"]) for it in viral_format_reels]), 1
    )
    other_median_views = (
        round(_median_sorted([float(it["views"]) for it in other_account_reels]), 1)
        if other_account_reels
        else None
    )

    format_lift_vs_account: float | None = None
    if has_control_group and viral_format_reels and other_median_views is not None:
        if other_median_views > 0:
            format_lift_vs_account = round(viral_median_views / other_median_views, 2)
        elif viral_median_views > 0:
            format_lift_vs_account = round(viral_median_views / 1.0, 2)

    return {
        "author": author,
        "platform": platform,
        "target_format_key": resolved_target,
        "total_reels": total_reels,
        "filtered_out_old_reels": filtered_out_old,
        "baseline_window_days": baseline_window_days,
        "min_viral_views": min_viral_views,
        "median_views": median_views,
        "p25_views": p25_views,
        "p75_views": p75_views,
        "viral_format_reels": viral_format_reels,
        "other_account_reels": other_account_reels,
        "viral_count": len(viral_format_reels),
        "other_count": len(other_account_reels),
        "viral_median_views": viral_median_views,
        "other_median_views": other_median_views,
        "format_lift_vs_account": format_lift_vs_account,
        "has_control_group": has_control_group,
        "format_clusters": cluster_stats,
        "bucket_contrasts": bucket_contrasts,
    }


def _summarize_group(reels: list[dict[str, Any]], recurring_prefixes: set[str]) -> dict[str, Any]:
    feats = [
        it["_features"]
        if isinstance(it.get("_features"), dict)
        else extract_reel_features(it, recurring_prefixes=recurring_prefixes)
        for it in reels
    ]
    n = len(feats)
    if n == 0:
        return {
            "count": 0,
            "dominant_visual_style": "other",
            "visual_style_share": 0.0,
            "visual_style_counts": {},
            "dominant_hook_type": "direct_story",
            "hook_type_share": 0.0,
            "hook_type_counts": {},
            "median_opening_word_count": 0.0,
            "number_in_first_8_rate": 0.0,
            "you_or_stop_hook_rate": 0.0,
            "strong_opening_hook_rate": 0.0,
            "median_duration_s": None,
            "duration_sample_count": 0,
            "series_marker_rate": 0.0,
            "concrete_proof_or_demo_rate": 0.0,
            "vlm_speaker_on_camera_rate": None,
            "vlm_has_screen_ui_rate": None,
            "vlm_sample_count": 0,
            "vlm_speaker_on_camera_known": 0,
            "vlm_has_screen_ui_known": 0,
            "opening_word_sample_count": 0,
        }

    visual_counts = Counter(f["visual_style"] for f in feats)
    dom_vis, dom_vis_cnt = sorted(visual_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]

    hook_counts = Counter(f["hook_type"] for f in feats)
    dom_hook, dom_hook_cnt = sorted(hook_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]

    durs = [float(f["duration_s"]) for f in feats if f["duration_s"] is not None]
    owcs = [float(f["opening_word_count"]) for f in feats if f["opening_word_count"] > 0]

    vlm_speakers = [f["vlm_speaker_on_camera"] for f in feats if f["vlm_speaker_on_camera"] is not None]
    vlm_uis = [f["vlm_has_screen_ui"] for f in feats if f["vlm_has_screen_ui"] is not None]

    strong_count = sum(
        1
        for f in feats
        if f["has_number_in_first_8_words"]
        or f["has_you_or_stop_hook"]
        or f["hook_type"] in _STRONG_HOOK_TYPES
    )

    return {
        "count": n,
        "dominant_visual_style": dom_vis,
        "visual_style_share": round(dom_vis_cnt / n, 3),
        "visual_style_counts": dict(visual_counts),
        "dominant_hook_type": dom_hook,
        "hook_type_share": round(dom_hook_cnt / n, 3),
        "hook_type_counts": dict(hook_counts),
        "median_opening_word_count": round(_median(owcs), 1) if owcs else 0.0,
        "number_in_first_8_rate": round(
            sum(1 for f in feats if f["has_number_in_first_8_words"]) / n, 3
        ),
        "you_or_stop_hook_rate": round(
            sum(1 for f in feats if f["has_you_or_stop_hook"]) / n, 3
        ),
        "strong_opening_hook_rate": round(strong_count / n, 3),
        "median_duration_s": round(_median(durs), 1) if durs else None,
        "duration_sample_count": len(durs),
        "series_marker_rate": round(
            sum(1 for f in feats if f["has_series_marker"]) / n, 3
        ),
        "concrete_proof_or_demo_rate": round(
            sum(1 for f in feats if f["has_concrete_proof_or_demo"]) / n, 3
        ),
        "vlm_speaker_on_camera_rate": (
            round(sum(1 for x in vlm_speakers if x) / len(vlm_speakers), 3)
            if vlm_speakers
            else None
        ),
        "vlm_has_screen_ui_rate": (
            round(sum(1 for x in vlm_uis if x) / len(vlm_uis), 3)
            if vlm_uis
            else None
        ),
        "vlm_sample_count": max(len(vlm_speakers), len(vlm_uis)),
        "vlm_speaker_on_camera_known": len(vlm_speakers),
        "vlm_has_screen_ui_known": len(vlm_uis),
        "opening_word_sample_count": len(owcs),
    }


def _rate_lift(viral_rate: float, other_rate: float, other_n: int) -> float:
    """Compute a finite, conservative lift ratio for rates in [0, 1]."""
    if viral_rate <= 0:
        return 0.0
    floor = max(other_rate, 1.0 / max(other_n + 2, 4))
    return round(viral_rate / floor, 2)


def _rate_effect(rate_delta: float, lift_ratio: float, weight: float = 1.0) -> float:
    return round((abs(rate_delta) * 2.2 + math.log2(max(lift_ratio, 1.0)) * 0.6) * weight, 3)


def compare_viral_vs_other(
    viral_reels: list[dict[str, Any]],
    other_reels: list[dict[str, Any]],
) -> dict[str, Any]:
    """Step 2: Extract contrastive features and build the ranked lift matrix."""
    v_list = [dict(it) for it in (viral_reels or []) if isinstance(it, dict)]
    o_list = [dict(it) for it in (other_reels or []) if isinstance(it, dict)]
    recurring = _find_recurring_prefixes(v_list + o_list)

    viral_profile = _summarize_group(v_list, recurring)
    other_profile = _summarize_group(o_list, recurring)

    deltas: list[dict[str, Any]] = []
    if not v_list or not o_list:
        return {
            "viral_profile": viral_profile,
            "other_profile": other_profile,
            "deltas": deltas,
            "sufficient_control": len(o_list) >= MIN_CONTROL_REELS,
        }

    other_n = len(o_list)

    # 1. Visual style contrast
    dom_vis = viral_profile["dominant_visual_style"]
    v_vis_rate = viral_profile["visual_style_share"]
    o_vis_rate = round(other_profile["visual_style_counts"].get(dom_vis, 0) / other_n, 3)
    vis_delta = round(v_vis_rate - o_vis_rate, 3)
    vis_lift = _rate_lift(v_vis_rate, o_vis_rate, other_n)
    if dom_vis != "other" and v_vis_rate >= 0.5 and (vis_delta >= 0.25 or vis_lift >= 1.6):
        deltas.append(
            {
                "factor_key": "visual_style",
                "dimension": "visual",
                "viral_value": {"style": dom_vis, "rate": v_vis_rate},
                "other_value": {
                    "style": other_profile["dominant_visual_style"],
                    "target_style_rate": o_vis_rate,
                    "dominant_rate": other_profile["visual_style_share"],
                },
                "viral_display": f"{_VISUAL_LABELS.get(dom_vis, dom_vis)} ({_format_pct(v_vis_rate)})",
                "other_display": f"{_VISUAL_LABELS.get(other_profile['dominant_visual_style'], other_profile['dominant_visual_style'])} ({_format_pct(o_vis_rate)} match)",
                "rate_delta": vis_delta,
                "lift_ratio": vis_lift,
                "direction": "distinct",
                "effect_score": _rate_effect(vis_delta, vis_lift, weight=1.15),
            }
        )

    # 2. Duration / pacing contrast
    v_dur = viral_profile["median_duration_s"]
    o_dur = other_profile["median_duration_s"]
    if v_dur is not None and o_dur is not None and v_dur > 0 and o_dur > 0:
        rel_diff = abs(v_dur - o_dur) / o_dur
        if rel_diff >= 0.25:
            shorter = v_dur < o_dur
            dur_lift = round((o_dur / v_dur) if shorter else (v_dur / o_dur), 2)
            deltas.append(
                {
                    "factor_key": "duration_s",
                    "dimension": "pacing",
                    "viral_value": v_dur,
                    "other_value": o_dur,
                    "viral_display": _format_seconds(v_dur),
                    "other_display": _format_seconds(o_dur),
                    "rate_delta": round((o_dur - v_dur) / o_dur, 3),
                    "lift_ratio": dur_lift,
                    "direction": "shorter" if shorter else "longer",
                    "effect_score": round(
                        (min(rel_diff, 1.5) * 1.9 + math.log2(max(dur_lift, 1.0)) * 0.75) * 1.15,
                        3,
                    ),
                }
            )

    # 3. Dominant hook type contrast
    dom_hook = viral_profile["dominant_hook_type"]
    v_hook_rate = viral_profile["hook_type_share"]
    o_hook_rate = round(other_profile["hook_type_counts"].get(dom_hook, 0) / other_n, 3)
    hook_delta = round(v_hook_rate - o_hook_rate, 3)
    hook_lift = _rate_lift(v_hook_rate, o_hook_rate, other_n)
    if dom_hook != "direct_story" and v_hook_rate >= 0.4 and (hook_delta >= 0.25 or hook_lift >= 1.6):
        deltas.append(
            {
                "factor_key": "hook_type",
                "dimension": "hook",
                "viral_value": {"hook_type": dom_hook, "rate": v_hook_rate},
                "other_value": {
                    "hook_type": other_profile["dominant_hook_type"],
                    "target_hook_rate": o_hook_rate,
                },
                "viral_display": f"{_HOOK_LABELS.get(dom_hook, dom_hook)} ({_format_pct(v_hook_rate)})",
                "other_display": f"{_HOOK_LABELS.get(other_profile['dominant_hook_type'], other_profile['dominant_hook_type'])} ({_format_pct(o_hook_rate)} match)",
                "rate_delta": hook_delta,
                "lift_ratio": hook_lift,
                "direction": "higher",
                "effect_score": _rate_effect(hook_delta, hook_lift, weight=1.08),
            }
        )

    # 4. Number in first 8 words
    v_num = viral_profile["number_in_first_8_rate"]
    o_num = other_profile["number_in_first_8_rate"]
    num_delta = round(v_num - o_num, 3)
    num_lift = _rate_lift(v_num, o_num, other_n)
    if v_num > o_num and (num_delta >= 0.25 or num_lift >= 1.6):
        deltas.append(
            {
                "factor_key": "has_number_in_first_8_words",
                "dimension": "hook",
                "viral_value": v_num,
                "other_value": o_num,
                "viral_display": _format_pct(v_num),
                "other_display": _format_pct(o_num),
                "rate_delta": num_delta,
                "lift_ratio": num_lift,
                "direction": "higher",
                "effect_score": _rate_effect(num_delta, num_lift, weight=1.12),
            }
        )

    # 5. Direct "you" or "stop" opening callout
    v_ys = viral_profile["you_or_stop_hook_rate"]
    o_ys = other_profile["you_or_stop_hook_rate"]
    ys_delta = round(v_ys - o_ys, 3)
    ys_lift = _rate_lift(v_ys, o_ys, other_n)
    if v_ys > o_ys and (ys_delta >= 0.25 or ys_lift >= 1.6):
        deltas.append(
            {
                "factor_key": "has_you_or_stop_hook",
                "dimension": "hook",
                "viral_value": v_ys,
                "other_value": o_ys,
                "viral_display": _format_pct(v_ys),
                "other_display": _format_pct(o_ys),
                "rate_delta": ys_delta,
                "lift_ratio": ys_lift,
                "direction": "higher",
                "effect_score": _rate_effect(ys_delta, ys_lift, weight=0.95),
            }
        )

    # 6. Opening word count tightness
    v_owc = viral_profile["median_opening_word_count"]
    o_owc = other_profile["median_opening_word_count"]
    if v_owc > 0 and o_owc > 0:
        owc_rel = abs(v_owc - o_owc) / o_owc
        if owc_rel >= 0.25 and abs(v_owc - o_owc) >= 3.0:
            shorter = v_owc < o_owc
            owc_lift = round((o_owc / v_owc) if shorter else (v_owc / o_owc), 2)
            deltas.append(
                {
                    "factor_key": "opening_word_count",
                    "dimension": "hook",
                    "viral_value": v_owc,
                    "other_value": o_owc,
                    "viral_display": f"{int(round(v_owc))} words",
                    "other_display": f"{int(round(o_owc))} words",
                    "rate_delta": round((o_owc - v_owc) / o_owc, 3),
                    "lift_ratio": owc_lift,
                    "direction": "shorter" if shorter else "longer",
                    "effect_score": round(
                        (min(owc_rel, 1.2) * 1.1 + math.log2(max(owc_lift, 1.0)) * 0.4),
                        3,
                    ),
                }
            )

    # 7. Concrete proof or demo
    v_proof = viral_profile["concrete_proof_or_demo_rate"]
    o_proof = other_profile["concrete_proof_or_demo_rate"]
    proof_delta = round(v_proof - o_proof, 3)
    proof_lift = _rate_lift(v_proof, o_proof, other_n)
    if v_proof > o_proof and (proof_delta >= 0.25 or proof_lift >= 1.6):
        deltas.append(
            {
                "factor_key": "has_concrete_proof_or_demo",
                "dimension": "proof",
                "viral_value": v_proof,
                "other_value": o_proof,
                "viral_display": _format_pct(v_proof),
                "other_display": _format_pct(o_proof),
                "rate_delta": proof_delta,
                "lift_ratio": proof_lift,
                "direction": "higher",
                "effect_score": _rate_effect(proof_delta, proof_lift, weight=1.05),
            }
        )

    # 8. Series marker
    v_ser = viral_profile["series_marker_rate"]
    o_ser = other_profile["series_marker_rate"]
    ser_delta = round(v_ser - o_ser, 3)
    ser_lift = _rate_lift(v_ser, o_ser, other_n)
    if v_ser > o_ser and (ser_delta >= 0.25 or ser_lift >= 1.6):
        deltas.append(
            {
                "factor_key": "has_series_marker",
                "dimension": "series",
                "viral_value": v_ser,
                "other_value": o_ser,
                "viral_display": _format_pct(v_ser),
                "other_display": _format_pct(o_ser),
                "rate_delta": ser_delta,
                "lift_ratio": ser_lift,
                "direction": "higher",
                "effect_score": _rate_effect(ser_delta, ser_lift, weight=0.98),
            }
        )

    # 9. VLM screen UI (when desc_meta is present on both sides)
    v_vlm_ui = viral_profile["vlm_has_screen_ui_rate"]
    o_vlm_ui = other_profile["vlm_has_screen_ui_rate"]
    if v_vlm_ui is not None and o_vlm_ui is not None and v_vlm_ui > o_vlm_ui:
        ui_delta = round(v_vlm_ui - o_vlm_ui, 3)
        ui_lift = _rate_lift(v_vlm_ui, o_vlm_ui, other_n)
        if ui_delta >= 0.25 or ui_lift >= 1.6:
            deltas.append(
                {
                    "factor_key": "vlm_has_screen_ui",
                    "dimension": "visual",
                    "viral_value": v_vlm_ui,
                    "other_value": o_vlm_ui,
                    "viral_display": _format_pct(v_vlm_ui),
                    "other_display": _format_pct(o_vlm_ui),
                    "rate_delta": ui_delta,
                    "lift_ratio": ui_lift,
                    "direction": "higher",
                    "effect_score": _rate_effect(ui_delta, ui_lift, weight=1.06),
                }
            )

    # 10. VLM speaker on camera (when desc_meta is present on both sides)
    v_vlm_spk = viral_profile["vlm_speaker_on_camera_rate"]
    o_vlm_spk = other_profile["vlm_speaker_on_camera_rate"]
    if v_vlm_spk is not None and o_vlm_spk is not None:
        spk_delta = round(v_vlm_spk - o_vlm_spk, 3)
        hi, lo = (v_vlm_spk, o_vlm_spk) if v_vlm_spk >= o_vlm_spk else (o_vlm_spk, v_vlm_spk)
        spk_lift = _rate_lift(hi, lo, other_n)
        if abs(spk_delta) >= 0.25 or spk_lift >= 1.6:
            deltas.append(
                {
                    "factor_key": "vlm_speaker_on_camera",
                    "dimension": "visual",
                    "viral_value": v_vlm_spk,
                    "other_value": o_vlm_spk,
                    "viral_display": _format_pct(v_vlm_spk),
                    "other_display": _format_pct(o_vlm_spk),
                    "rate_delta": spk_delta,
                    "lift_ratio": spk_lift,
                    "direction": "higher" if spk_delta > 0 else "lower",
                    "effect_score": _rate_effect(spk_delta, spk_lift, weight=0.85),
                }
            )

    known = {"duration_s": viral_profile["duration_sample_count"], "opening_word_count": viral_profile["opening_word_sample_count"],
             "vlm_speaker_on_camera": viral_profile["vlm_speaker_on_camera_known"], "vlm_has_screen_ui": viral_profile["vlm_has_screen_ui_known"]}
    deltas = [d for d in deltas if _supported(d, len(v_list), known.get(d["factor_key"], len(v_list)))]
    deltas.sort(key=lambda d: (-d["effect_score"], d["factor_key"]))

    return {
        "viral_profile": viral_profile,
        "other_profile": other_profile,
        "deltas": deltas,
        "sufficient_control": len(o_list) >= MIN_CONTROL_REELS,
    }


def _supported(delta: dict[str, Any], hits: int, known: int) -> bool:
    """A difference is reported only when most hits show it: at least half of all hits, and at least MIN_DRIVER_HITS.
    `known`: the hits where it could be seen. A hit without a frame description does not show the difference.

    A median (length, opening words) describes all hits together, so it needs MIN_DRIVER_HITS hits."""
    value = delta["viral_value"]
    if delta["factor_key"] in ("duration_s", "opening_word_count"):
        return known >= MIN_DRIVER_HITS
    rate = value["rate"] if isinstance(value, dict) else value
    if delta["direction"] == "lower":
        rate = 1.0 - rate
    show = round(rate * known)
    return hits > 0 and show / hits >= MIN_DRIVER_SHARE and show >= MIN_DRIVER_HITS


def _render_delta_takeaway(
    delta: dict[str, Any],
    partition: dict[str, Any],
    comparison: dict[str, Any],
    all_deltas_by_key: dict[str, dict[str, Any]],
) -> str:
    fk = delta["factor_key"]
    v_med = _format_views(partition.get("viral_median_views"))
    o_med = _format_views(partition.get("other_median_views"))
    lift = partition.get("format_lift_vs_account")
    lift_clause = f" ({v_med} median vs {o_med} on their other reels, {lift:.1f}x lift)" if lift else ""

    if fk == "has_number_in_first_8_words":
        hook_d = all_deltas_by_key.get("hook_type")
        ys_d = all_deltas_by_key.get("has_you_or_stop_hook")
        extra_hook = ""
        if hook_d:
            ht = hook_d["viral_value"]["hook_type"]
            if ht == "contrarian_callout":
                extra_hook = " or contrarian callout"
            elif ht == "proof_or_dollar_result":
                extra_hook = " and proof-first result hook"
            elif ht == "numbered_list":
                extra_hook = " list hook"
            elif ht == "how_to_tutorial":
                extra_hook = " how-to hook"
        elif ys_d:
            extra_hook = " or direct callout"
        return (
            f"Opens with a concrete number{extra_hook} in the first 8 words "
            f"({_format_pct(delta['viral_value'])} of viral format reels vs "
            f"{_format_pct(delta['other_value'])} of their other reels)."
        )

    if fk == "hook_type":
        ht = delta["viral_value"]["hook_type"]
        ht_label = _HOOK_LABELS.get(ht, ht.replace("_", " "))
        v_rate = delta["viral_value"]["rate"]
        o_rate = delta["other_value"]["target_hook_rate"]
        return (
            f"Leads with a {ht_label} in {_format_pct(v_rate)} of viral format reels "
            f"vs {_format_pct(o_rate)} of their other reels."
        )

    if fk == "has_you_or_stop_hook":
        return (
            f"Calls out the viewer directly in the opening words "
            f"({_format_pct(delta['viral_value'])} of viral format reels vs "
            f"{_format_pct(delta['other_value'])} of their other reels)."
        )

    if fk == "opening_word_count":
        v_w = int(round(delta["viral_value"]))
        o_w = int(round(delta["other_value"]))
        if delta["direction"] == "shorter":
            return (
                f"Keeps opening lines punchy at {v_w} words median vs {o_w} words "
                f"on their other reels ({delta['lift_ratio']:.1f}x tighter hook)."
            )
        return (
            f"Sets up more opening context at {v_w} words median vs {o_w} words "
            f"on their other reels."
        )

    if fk == "duration_s":
        v_s = _format_seconds(delta["viral_value"])
        o_s = _format_seconds(delta["other_value"])
        if delta["direction"] == "shorter":
            return (
                f"Keeps runtime tight at {v_s} median vs {o_s} on their non-viral reels "
                f"({delta['lift_ratio']:.1f}x tighter pacing)."
            )
        return (
            f"Holds viewers longer at {v_s} median vs {o_s} on their other reels "
            f"({delta['lift_ratio']:.1f}x deeper runtime)."
        )

    if fk == "visual_style":
        v_style = delta["viral_value"]["style"]
        o_style = delta["other_value"]["style"]
        v_label = _VISUAL_LABELS.get(v_style, v_style.replace("_", " "))
        o_label = _VISUAL_LABELS.get(o_style, o_style.replace("_", " "))
        proof_suffix = " proof" if (
            v_style == "screen_ui" and "has_concrete_proof_or_demo" in all_deltas_by_key
        ) else ""
        if o_style != v_style:
            return (
                f"Uses repeatable {v_label}{proof_suffix} instead of generic {o_label} clips"
                f"{lift_clause}."
            )
        return (
            f"Commits to a repeatable {v_label}{proof_suffix} visual template in "
            f"{_format_pct(delta['viral_value']['rate'])} of viral reels vs "
            f"{_format_pct(delta['other_value']['target_style_rate'])} of their other reels."
        )

    if fk == "vlm_has_screen_ui":
        return (
            f"Shows on-screen product UI in {_format_pct(delta['viral_value'])} of viral format reels "
            f"vs {_format_pct(delta['other_value'])} of their other reels{lift_clause}."
        )

    if fk == "has_concrete_proof_or_demo":
        return (
            f"Shows concrete proof or a live demo in {_format_pct(delta['viral_value'])} of viral format reels "
            f"vs {_format_pct(delta['other_value'])} of their other reels."
        )

    if fk == "has_series_marker":
        return (
            f"Packages reels as a repeatable numbered series in {_format_pct(delta['viral_value'])} "
            f"of viral format reels vs {_format_pct(delta['other_value'])} of their other reels."
        )

    if fk == "vlm_speaker_on_camera":
        verb = "Keeps the creator on camera" if delta["direction"] == "higher" else "Moves away from pure on-camera talking"
        return (
            f"{verb} ({_format_pct(delta['viral_value'])} of viral format reels vs "
            f"{_format_pct(delta['other_value'])} of their other reels)."
        )

    return (
        f"Outperforms their other reels on {fk.replace('_', ' ')} "
        f"({delta['viral_display']} vs {delta['other_display']})."
    )


def _short_driver_phrase(delta: dict[str, Any]) -> str:
    fk = delta["factor_key"]
    if fk == "duration_s":
        if delta["direction"] == "shorter":
            return f"tight {_format_seconds(delta['viral_value'])} pacing"
        return f"deeper {_format_seconds(delta['viral_value'])} pacing"
    if fk == "has_number_in_first_8_words":
        return "number-led opening hooks"
    if fk == "hook_type":
        ht = delta["viral_value"]["hook_type"]
        return f"{_HOOK_LABELS.get(ht, ht.replace('_', ' '))}s"
    if fk == "has_you_or_stop_hook":
        return "direct callout hooks"
    if fk == "visual_style":
        st = delta["viral_value"]["style"]
        return f"repeatable {_VISUAL_LABELS.get(st, st.replace('_', ' '))} visuals"
    if fk == "vlm_has_screen_ui":
        return "visible on-screen UI demos"
    if fk == "has_concrete_proof_or_demo":
        return "proof-first demos"
    if fk == "has_series_marker":
        return "numbered series packaging"
    return fk.replace("_", " ")


def _parse_llm_distillation(raw: str, max_points: int) -> tuple[str | None, list[str]]:
    """Safely parse optional llm_fn output (JSON or plain bullets), stripping em dashes."""
    if not isinstance(raw, str) or not raw.strip():
        return None, []
    text = raw.strip()
    # Try JSON object first (including fenced code block)
    fenced = _JSON_OBJECT_RE.search(text)
    if fenced:
        try:
            obj = json.loads(fenced.group(0))
            if isinstance(obj, dict):
                verdict = _sanitize_text(obj.get("one_line_verdict") or "") or None
                pts = [
                    _sanitize_text(p)
                    for p in (obj.get("takeaways") or [])
                    if isinstance(p, str) and _sanitize_text(p)
                ]
                return verdict, pts[:max_points]
        except (TypeError, ValueError):
            pass

    lines = []
    for line in text.splitlines():
        cleaned = _LIST_PREFIX_RE.sub("", line).strip()
        cleaned = _sanitize_text(cleaned)
        if cleaned:
            lines.append(cleaned)
    return None, lines[:max_points]


def distill_key_differences(
    partition: dict[str, Any],
    comparison: dict[str, Any],
    *,
    max_points: int = 3,
    llm_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Step 3: Boil contrastive deltas down to 2 to 3 razor-sharp, plain-English takeaways."""
    cap = min(max(1, int(max_points)), 3)
    author = partition.get("author") or "this creator"
    author_handle = f"@{author}" if author and not author.startswith("@") and author != "this creator" else author
    has_control = bool(partition.get("has_control_group"))
    v_cnt = int(partition.get("viral_count") or 0)
    o_cnt = int(partition.get("other_count") or 0)
    v_med_str = _format_views(partition.get("viral_median_views"))
    o_med_str = _format_views(partition.get("other_median_views"))
    lift = partition.get("format_lift_vs_account")
    vp = comparison.get("viral_profile") or {}
    deltas = list(comparison.get("deltas") or [])

    if not has_control or v_cnt == 0:
        # Honest degradation when there is no control group or no viral reels.
        takeaways: list[str] = []
        if v_cnt > 0:
            vis = _VISUAL_LABELS.get(vp.get("dominant_visual_style", "other"), "mixed visual")
            dur = vp.get("median_duration_s")
            dur_part = f" at {_format_seconds(dur)} median runtime" if dur else ""
            takeaways.append(
                f"Tracked {v_cnt} viral format reels on {author_handle} averaging {v_med_str} median views "
                f"with {vis} framing{dur_part}."
            )
            hook_rate = vp.get("strong_opening_hook_rate") or 0.0
            proof_rate = vp.get("concrete_proof_or_demo_rate") or 0.0
            takeaways.append(
                f"No non-viral control reels were found on {author_handle} ({o_cnt} control reels), "
                f"so within-account lift cannot be isolated yet; {_format_pct(hook_rate)} use strong opening hooks "
                f"and {_format_pct(proof_rate)} include concrete proof or demos."
            )
            one_line = (
                f"{author_handle} hits {v_med_str} median views across {v_cnt} reels in this format, "
                f"but lacks non-viral control reels on the account to isolate within-account lift."
            )
        else:
            total = int(partition.get("total_reels") or 0)
            min_v = _format_views(partition.get("min_viral_views", DEFAULT_MIN_VIRAL_VIEWS))
            takeaways.append(
                f"None of the {total} recent reels on {author_handle} cleared the {min_v} view threshold "
                f"for a breakout format cluster."
            )
            takeaways.append(
                f"Account baseline sits at {_format_views(partition.get('median_views'))} median views; "
                f"collect more viral hits or lower the threshold to isolate a winning format."
            )
            one_line = (
                f"No breakout format cleared {min_v} views across {total} recent reels on {author_handle}."
            )

        takeaways = [_sanitize_text(t) for t in takeaways[:cap]]
        one_line = _sanitize_text(one_line)
        return {
            "one_line_verdict": one_line,
            "takeaways": takeaways,
            "selected_factors": [],
            "refined_by_llm": False,
        }

    # Select up to `cap` deltas from distinct editorial pillars first
    # (hook, pacing, visual_proof, series) so the 2-3 takeaways never repeat
    # overlapping visual and proof bullets at the expense of pacing or hooks.
    all_by_key = {d["factor_key"]: d for d in deltas}
    selected: list[dict[str, Any]] = []
    used_pillars: set[str] = set()

    def _pillar(dimension: str) -> str:
        return "visual_proof" if dimension in ("visual", "proof") else dimension

    for d in deltas:
        pillar = _pillar(d["dimension"])
        if pillar in used_pillars:
            continue
        selected.append(d)
        used_pillars.add(pillar)
        if len(selected) >= cap:
            break

    # If fewer than 2 distinct dimensions cleared the threshold, top up with remaining strong deltas.
    if len(selected) < min(2, cap):
        seen_keys = {d["factor_key"] for d in selected}
        for d in deltas:
            if d["factor_key"] in seen_keys:
                continue
            selected.append(d)
            seen_keys.add(d["factor_key"])
            if len(selected) >= cap:
                break

    takeaways = [
        _sanitize_text(_render_delta_takeaway(d, partition, comparison, all_by_key))
        for d in selected[:cap]
    ]

    # Guarantee at least 2 crisp, grounded takeaways when cap >= 2 and control group exists.
    if len(takeaways) < min(2, cap):
        lift_text = f" ({lift:.1f}x lift)" if lift else ""
        takeaways.append(
            _sanitize_text(
                f"Delivers {v_med_str} median views across {v_cnt} reels vs {o_med_str} across "
                f"{o_cnt} other reels on {author_handle}{lift_text}."
            )
        )
    if len(takeaways) < min(2, cap):
        vis = _VISUAL_LABELS.get(vp.get("dominant_visual_style", "other"), "mixed visual")
        takeaways.append(
            _sanitize_text(
                f"Repeats a consistent {vis} format across {v_cnt} breakout reels while non-format reels stall at {o_med_str} median views."
            )
        )

    driver_phrases = [_short_driver_phrase(d) for d in selected[:2]]
    if len(driver_phrases) == 2:
        drivers = f"{driver_phrases[0]} and {driver_phrases[1]}"
    elif len(driver_phrases) == 1:
        drivers = driver_phrases[0]
    else:
        drivers = ""

    lift_bit = f" ({lift:.1f}x lift)" if lift else ""
    one_line = _sanitize_text(
        f"This format averages {v_med_str} median views vs {o_med_str} on {author_handle}'s other reels"
        f"{lift_bit}. " + (f"What the hits share more often: {drivers}." if drivers else "No single difference is shared by most of the hits.")
    )

    refined_by_llm = False
    if llm_fn is not None:
        prompt_payload = {
            "author": author_handle,
            "viral_count": v_cnt,
            "other_count": o_cnt,
            "viral_median_views": v_med_str,
            "other_median_views": o_med_str,
            "format_lift_vs_account": lift,
            "top_deltas": [
                {
                    "factor_key": d["factor_key"],
                    "viral": d["viral_display"],
                    "other": d["other_display"],
                    "lift_ratio": d["lift_ratio"],
                }
                for d in selected
            ],
            "draft_verdict": one_line,
            "draft_takeaways": takeaways,
        }
        prompt = (
            "Rewrite the within-account format comparison below into crisp plain English. "
            f"Return JSON with keys one_line_verdict (1 sentence) and takeaways (2 to {cap} sentences, max {cap}). "
            "Use ONLY the numbers provided. Say what the hits share, never that it caused the views. Do not use em dashes.\n"
            + json.dumps(prompt_payload, ensure_ascii=True)
        )
        try:
            raw_reply = llm_fn(prompt)
            llm_verdict, llm_points = _parse_llm_distillation(raw_reply, cap)
            causal = any(_DRIVEN_BY_RE.search(t) for t in [llm_verdict or "", *llm_points])
            if llm_points and len(llm_points) >= min(2, cap) and not causal:
                takeaways = llm_points[:cap]
                if llm_verdict:
                    one_line = llm_verdict
                refined_by_llm = True
        except Exception:
            pass

    return {
        "one_line_verdict": _sanitize_text(one_line),
        "takeaways": [_sanitize_text(t) for t in takeaways[:cap]],
        "selected_factors": [d["factor_key"] for d in selected[:cap]],
        "refined_by_llm": refined_by_llm,
    }


def _example_card(item: dict[str, Any]) -> dict[str, Any]:
    feats = item.get("_features") or extract_reel_features(item)
    return {
        "id": item.get("id"),
        "url": item.get("url") or "",
        "title": _sanitize_text(str(item.get("title") or "")),
        "thumbnail_url": item.get("thumbnail_url") or "",
        "views": int(item.get("views") or 0),
        "duration_s": feats.get("duration_s"),
        "published_at": item.get("published_at_ts") or item.get("published_at"),
        "format_key": item.get("resolved_format_key") or item.get("format_key"),
        "visual_style": feats.get("visual_style"),
        "hook_type": feats.get("hook_type"),
    }


def analyze_account_format_diff(
    creator_items: list[dict[str, Any]],
    *,
    target_format_key: str | None = None,
    min_viral_views: int = DEFAULT_MIN_VIRAL_VIEWS,
    now_ts: int | None = None,
    baseline_window_days: int = DEFAULT_BASELINE_WINDOW_DAYS,
    max_points: int = 3,
    llm_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Run the full 3-step within-account differential format analysis."""
    partition = partition_account_reels(
        creator_items,
        target_format_key=target_format_key,
        min_viral_views=min_viral_views,
        now_ts=now_ts,
        baseline_window_days=baseline_window_days,
    )

    control_reels = partition["other_account_reels"] if partition["has_control_group"] else []
    comparison = compare_viral_vs_other(
        partition["viral_format_reels"],
        control_reels,
    )

    distilled = distill_key_differences(
        partition,
        comparison,
        max_points=max_points,
        llm_fn=llm_fn,
    )

    return {
        "schema": SCHEMA_VERSION,
        "author": partition["author"],
        "platform": partition["platform"],
        "target_format_key": partition["target_format_key"],
        "summary": {
            "viral_count": partition["viral_count"],
            "other_count": partition["other_count"],
            "total_reels": partition["total_reels"],
            "viral_median_views": partition["viral_median_views"],
            "other_median_views": partition["other_median_views"],
            "account_median_views": partition["median_views"],
            "format_lift_vs_account": partition["format_lift_vs_account"],
            "has_control_group": partition["has_control_group"],
        },
        "bucket_contrasts": partition["bucket_contrasts"],
        "steps": {
            "catalog_partition": {
                "total_reels": partition["total_reels"],
                "filtered_out_old_reels": partition["filtered_out_old_reels"],
                "baseline_window_days": partition["baseline_window_days"],
                "min_viral_views": partition["min_viral_views"],
                "median_views": partition["median_views"],
                "p25_views": partition["p25_views"],
                "p75_views": partition["p75_views"],
                "viral_count": partition["viral_count"],
                "other_count": partition["other_count"],
                "has_control_group": partition["has_control_group"],
                "format_clusters": partition["format_clusters"],
                "bucket_contrasts": partition["bucket_contrasts"],
            },
            "contrastive_factors": {
                "viral_profile": comparison["viral_profile"],
                "other_profile": comparison["other_profile"],
                "deltas": comparison["deltas"],
                "sufficient_control": comparison["sufficient_control"],
            },
            "distilled_takeaways": {
                "one_line_verdict": distilled["one_line_verdict"],
                "takeaways": distilled["takeaways"],
                "selected_factors": distilled["selected_factors"],
                "refined_by_llm": distilled["refined_by_llm"],
            },
        },
        "one_line_verdict": distilled["one_line_verdict"],
        "takeaways": distilled["takeaways"],
        "viral_examples": [_example_card(it) for it in partition["viral_format_reels"][:4]],
        "other_examples": [_example_card(it) for it in partition["other_account_reels"][:4]],
    }


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    return {str(r[0]) for r in rows}


def _load_creator_items_from_conn(
    conn: sqlite3.Connection,
    platform: str,
    author: str,
) -> list[dict[str, Any]]:
    tables = _existing_tables(conn)
    if "items" not in tables:
        return []

    has_snapshots = "snapshots" in tables
    has_descriptions = "descriptions" in tables
    has_transcripts = "transcripts" in tables

    select_parts = [
        "i.id",
        "i.platform",
        "i.url",
        "i.title",
        "i.text",
        "i.author",
        "i.author_followers",
        "i.published_at",
        "i.duration",
        "i.extra",
    ]
    joins = []

    if has_snapshots:
        select_parts.append(
            "(SELECT s.views FROM snapshots s WHERE s.item_id = i.id "
            "ORDER BY s.fetched_at DESC, s.run_id DESC LIMIT 1) AS views"
        )
    else:
        select_parts.append("NULL AS views")

    if has_descriptions:
        select_parts.append("d.data AS desc_data")
        joins.append("LEFT JOIN descriptions d ON d.item_id = i.id")
    else:
        select_parts.append("NULL AS desc_data")

    if has_transcripts:
        select_parts.append("t.text AS transcript_text")
        joins.append("LEFT JOIN transcripts t ON t.item_id = i.id")
    else:
        select_parts.append("NULL AS transcript_text")

    sql = (
        f"SELECT {', '.join(select_parts)} "
        f"FROM items i {' '.join(joins)} "
        "WHERE LOWER(COALESCE(i.platform, '')) = LOWER(?) "
        "AND LOWER(TRIM(LTRIM(COALESCE(i.author, ''), '@'))) = LOWER(TRIM(LTRIM(?, '@'))) "
        "AND (i.kind IS NULL OR i.kind = '' OR LOWER(i.kind) IN ('video', 'short', 'reel'))"
    )
    cur = conn.execute(sql, (str(platform or "").strip(), str(author or "").strip()))
    col_names = [desc[0] for desc in cur.description]
    rows = cur.fetchall()

    import importlib

    try:
        _formats_mod = importlib.import_module("researcher.formats")
    except Exception:
        _formats_mod = None

    out: list[dict[str, Any]] = []
    for raw_row in rows:
        row = dict(zip(col_names, raw_row))
        extra = _parse_json_dict(row.get("extra"))
        desc_meta = _parse_json_dict(row.get("desc_data")) or _parse_json_dict(extra.get("desc_meta"))

        views = row.get("views")
        if views is None:
            views = extra.get("views")

        iid = str(row.get("id") or "")
        thumb = extra.get("thumb") or extra.get("thumbnail_url") or extra.get("cover_url") or ""
        if not thumb and iid.startswith("yt:") and len(iid) >= 14:
            thumb = f"https://i.ytimg.com/vi/{iid[3:]}/hqdefault.jpg"

        item: dict[str, Any] = {
            "id": row.get("id"),
            "platform": row.get("platform") or str(platform).strip().lower(),
            "url": row.get("url") or "",
            "title": row.get("title") or "",
            "text": row.get("text") or "",
            "transcript": row.get("transcript_text") or extra.get("transcript") or "",
            "author": row.get("author") or _normalize_author(author),
            "author_followers": row.get("author_followers"),
            "published_at": row.get("published_at"),
            "duration": row.get("duration") if row.get("duration") is not None else extra.get("duration"),
            "views": _safe_int(views, 0),
            "thumbnail_url": thumb,
            "desc_meta": desc_meta,
            "desc": desc_meta if desc_meta else None,
            "extra": extra,
        }
        for opt_key in ("format_key", "archetype", "visual", "hook_pattern"):
            if extra.get(opt_key):
                item[opt_key] = extra[opt_key]
        if not item.get("visual") and desc_meta.get("visual"):
            item["visual"] = desc_meta["visual"]
        if not item.get("hook_pattern") and desc_meta.get("hook_type"):
            item["hook_pattern"] = desc_meta["hook_type"]
        if _formats_mod is not None and not item.get("format_key"):
            fp = _formats_mod.extract_format_fingerprint(item)
            if fp.get("format_key") and fp.get("verified") and not fp.get("excluded"):
                item["format_key"] = fp["format_key"]
                item["format_label"] = fp.get("format_label")
                item["archetype"] = fp.get("archetype")
                item["hook_pattern"] = fp.get("hook_pattern")
            else:
                item["format_key"] = "other_account_format"
                item["format_label"] = "Other / Non-Format Reels"
        out.append(item)
    return out


def analyze_account_from_db(
    db: sqlite3.Connection | str | os.PathLike[str],
    platform: str,
    author: str,
    *,
    target_format_key: str | None = None,
    min_viral_views: int = DEFAULT_MIN_VIRAL_VIEWS,
    now_ts: int | None = None,
    baseline_window_days: int = DEFAULT_BASELINE_WINDOW_DAYS,
    max_points: int = 3,
    llm_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Load one creator's catalog from store.sqlite and run the 3-step differential analysis."""
    close_conn = False
    if isinstance(db, (str, os.PathLike)):
        conn = sqlite3.connect(os.fspath(db))
        close_conn = True
    else:
        conn = db

    try:
        items = _load_creator_items_from_conn(conn, platform, author)
    finally:
        if close_conn:
            conn.close()

    result = analyze_account_format_diff(
        items,
        target_format_key=target_format_key,
        min_viral_views=min_viral_views,
        now_ts=now_ts,
        baseline_window_days=baseline_window_days,
        max_points=max_points,
        llm_fn=llm_fn,
    )
    if not result["author"]:
        result["author"] = _normalize_author(author)
    if not result["platform"]:
        result["platform"] = str(platform or "").strip().lower()
    return result
