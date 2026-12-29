"""Scale-Safe Zero-GPU Multimodal Signal & Spoken-Hook Extractor.

100% Python standard library + ffmpeg/ffprobe + yt-dlp CLI.
Zero GPU / ML / OpenCV / numpy dependencies. Every temporary file lives inside
a tempfile.TemporaryDirectory() cleaned up unconditionally in a finally block.
Gracefully degrades when binaries are missing or network/media calls fail.
"""
from __future__ import annotations

import concurrent.futures
import html
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

# ---------- Consumer-Scale Guardrails & Constants ----------

MAX_CONCURRENT_PROBES: int = 3
MAX_PROBE_TIMEOUT_SEC: float = 8.0
MAX_SUBTITLE_BYTES: int = 256 * 1024
MAX_LOCAL_PROBE_SECONDS: float = 15.0

SCALE_PROFILE: dict[str, Any] = {
    "max_concurrent_probes": MAX_CONCURRENT_PROBES,
    "max_probe_timeout_sec": MAX_PROBE_TIMEOUT_SEC,
    "max_subtitle_bytes": MAX_SUBTITLE_BYTES,
    "max_local_probe_seconds": MAX_LOCAL_PROBE_SECONDS,
    "consumer_scale_default": True,
    "zero_gpu": True,
    "allow_remote_video_download_default": False,
}

# Archetype-calibrated expected cut density (cuts/min) and baseline WPM when
# raw video bytes are not downloaded (zero-compute metadata path).
CUT_CADENCE_PRIORS: dict[str, float] = {
    "ugc": 24.0,
    "talking_head": 18.0,
    "product_demo": 20.0,
    "viral_clip": 26.0,
    "auto": 20.0,
}

_ARCHETYPE_WPM_PRIORS: dict[str, float] = {
    "ugc": 160.0,
    "talking_head": 165.0,
    "product_demo": 145.0,
    "viral_clip": 155.0,
    "auto": 155.0,
}

# Module-level semaphore bounding concurrent ffmpeg/ffprobe/yt-dlp subprocesses
# so an average 8GB laptop or small SaaS worker is never saturated.
_PROBE_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_PROBES)

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)

_TS_RE = re.compile(
    r"(?:(?P<h>\d{1,2}):)?(?P<m>\d{2}):(?P<s>\d{2})(?:[.,](?P<ms>\d{1,3}))?"
)
_CUE_ARROW_RE = re.compile(
    r"(?P<start>(?:\d{1,2}:)?\d{2}:\d{2}(?:[.,]\d{1,3})?)\s*-->\s*"
    r"(?P<end>(?:\d{1,2}:)?\d{2}:\d{2}(?:[.,]\d{1,3})?)"
)
_VTT_INLINE_TAG_RE = re.compile(r"<[^>]+>")
_ASS_TAG_RE = re.compile(r"\{\\[^}]*\}")
_WHITESPACE_RE = re.compile(r"\s+")
_WORD_RE = re.compile(r"[A-Za-z0-9$%]+(?:['’-][A-Za-z0-9]+)*")
_NORM_TOKEN_RE = re.compile(r"[a-z0-9]+")
_HASHTAG_OR_HANDLE_RE = re.compile(r"(?:^|\s)[#@][A-Za-z0-9_.-]+")
_URL_RE = re.compile(r"https?://\S+")

# Opening claim specificity patterns (zero-compute hook scoring)
_CONCRETE_NUM_RE = re.compile(r"(?:[$€£]\s*\d[\d,]*(?:\.\d+)?|\d[\d,]*(?:\.\d+)?\s*(?:%|x|k|m|b)?\b)", re.IGNORECASE)
_TIMEFRAME_STEP_RE = re.compile(
    r"\b(?:"
    r"(?:in|within|after|over|under|for)\s+(?:just\s+|only\s+)?\d+\s*"
    r"(?:s|sec|secs|second|seconds|min|mins|minute|minutes|hr|hrs|hour|hours|day|days|week|weeks|month|months|year|years)"
    r"|(?:step|day|part|rule|tip|phase|stage)\s*#?\d+"
    r"|\d+[-\s]?(?:second|minute|hour|day|week|month|year)s?"
    r"|per\s+(?:day|week|month|hour)"
    r"|overnight"
    r")\b",
    re.IGNORECASE,
)
_FIRST_PERSON_PROOF_RE = re.compile(
    r"\b(?:"
    r"(?:i|we)\s+(?:tested|tried|built|spent|ran|audited|analyzed|switched|replaced|automated|saved|made|grew|cleared|fixed|cut|doubled|tripled|scaled|gained|lost|earned)"
    r"|cleared\s+my|saved\s+(?:me|my|us|over|\d)|cut\s+my|went\s+from|before\s+and\s+after|my\s+results|real\s+results"
    r"|(?:saved|grew|doubled|tripled|reduced|eliminated|generated)\s+(?:[$€£]?\d|over\s+\d)"
    r")\b",
    re.IGNORECASE,
)
_SHARP_CONTRAST_RE = re.compile(
    r"\b(?:"
    r"instead\s+of|vs\.?|versus|stop|never|don't|dont|quit|avoid|without|wrong|mistake|mistakes|actually|myth|secret|secrets|nobody\s+tells|truth\s+about|not\s+even"
    r")\b",
    re.IGNORECASE,
)

_NUMBER_WORDS = frozenset({
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
    "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
    "sixteen", "seventeen", "eighteen", "nineteen", "twenty", "thirty",
    "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred",
    "thousand", "million", "billion", "dozen", "half", "twice", "triple",
    "first", "second", "third",
})

_CONTRARIAN_HOOK_TOKENS = frozenset({
    "stop", "never", "mistake", "mistakes", "wrong", "actually", "secret",
    "secrets", "truth", "instead", "why", "don't", "dont", "nobody",
    "lie", "lying", "worst", "myth", "scam", "quit", "avoid",
})

# FFmpeg telemetry parsing patterns
_META_FRAME_RE = re.compile(
    r"frame:\s*(?P<frame>\d+)\s+pts:\s*-?\d+\s+pts_time:\s*(?P<pts>[0-9.]+)"
)
_YDIF_RE = re.compile(r"lavfi\.signalstats\.YDIF=(?P<val>[0-9.eE+-]+)")
_SHOWINFO_PTS_RE = re.compile(
    r"n:\s*\d+\s+pts:\s*-?\d+\s+pts_time:\s*(?P<pts>[0-9.]+)"
)
_MEAN_VOL_RE = re.compile(r"mean_volume:\s*(?P<db>-?[0-9]+(?:\.[0-9]+)?)\s*dB")
_MAX_VOL_RE = re.compile(r"max_volume:\s*(?P<db>-?[0-9]+(?:\.[0-9]+)?)\s*dB")
_SILENCE_START_RE = re.compile(r"silence_start:\s*(?P<ts>-?[0-9]+(?:\.[0-9]+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*(?P<ts>-?[0-9]+(?:\.[0-9]+)?)")

_WATCH_PAGE_HOSTS = (
    "youtube.com",
    "youtu.be",
    "m.youtube.com",
    "music.youtube.com",
    "tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "vimeo.com",
    "x.com",
    "twitter.com",
)
_DIRECT_MEDIA_EXTS = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".m3u8", ".ts")


# ---------- Runtime Capabilities & Internal Utilities ----------

def runtime_capabilities() -> dict[str, Any]:
    """Inspect available local CLI binaries without raising if any or all are absent."""
    def _safe_which(name: str) -> str | None:
        try:
            return shutil.which(name)
        except OSError:
            return None

    ffmpeg_path = _safe_which("ffmpeg")
    ffprobe_path = _safe_which("ffprobe")
    ytdlp_path = _safe_which("yt-dlp")

    has_ffmpeg = bool(ffmpeg_path)
    has_ffprobe = bool(ffprobe_path)
    has_ytdlp = bool(ytdlp_path)

    return {
        "ffmpeg": ffmpeg_path,
        "ffprobe": ffprobe_path,
        "yt_dlp": ytdlp_path,
        "has_ffmpeg": has_ffmpeg,
        "has_ffprobe": has_ffprobe,
        "has_yt_dlp": has_ytdlp,
        "can_local_probe": has_ffmpeg,
        "can_remote_subtitles": has_ytdlp,
        "zero_compute_ready": True,
        "recommended_mode": "local_ffmpeg_probe" if has_ffmpeg else "zero_compute_metadata",
        "scale_profile": dict(SCALE_PROFILE),
    }


def _find_binary(name: str) -> str | None:
    """Locate an executable on PATH or inside an unactivated venv's bin directory."""
    try:
        found = shutil.which(name)
    except OSError:
        found = None
    if found:
        return found
    try:
        if sys.prefix != sys.base_prefix:
            bin_dir = os.path.dirname(os.path.abspath(sys.executable))
            path_dirs = {
                os.path.abspath(p)
                for p in os.environ.get("PATH", "").split(os.pathsep)
                if p
            }
            if bin_dir not in path_dirs:
                candidate = os.path.join(bin_dir, name)
                if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                    return candidate
                if os.name == "nt":
                    candidate_exe = candidate + ".exe"
                    if os.path.isfile(candidate_exe):
                        return candidate_exe
    except OSError:
        pass
    return None


def _is_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    low = value.strip().lower()
    return low.startswith("http://") or low.startswith("https://")


def _is_watch_page_url(url: str) -> bool:
    """Return True if url looks like a platform watch page requiring yt-dlp resolution."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.netloc or "").lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    path = (parsed.path or "").lower()

    if any(path.endswith(ext) for ext in _DIRECT_MEDIA_EXTS):
        return False
    if any(host == h or host.endswith("." + h) for h in _WATCH_PAGE_HOSTS):
        return True
    if (host == "instagram.com" or host.endswith(".instagram.com")) and (
        "/reel/" in path or "/reels/" in path or "/p/" in path or "/tv/" in path
    ):
        return True
    return False


def _parse_timestamp(raw: str) -> float | None:
    m = _TS_RE.fullmatch((raw or "").strip())
    if not m:
        return None
    hours = int(m.group("h")) if m.group("h") is not None else 0
    minutes = int(m.group("m"))
    seconds = int(m.group("s"))
    ms_str = m.group("ms") or "0"
    if len(ms_str) == 1:
        ms = int(ms_str) * 100
    elif len(ms_str) == 2:
        ms = int(ms_str) * 10
    else:
        ms = int(ms_str[:3])
    return round(hours * 3600.0 + minutes * 60.0 + seconds + ms / 1000.0, 3)


def _clean_caption_line(line: str) -> str:
    if not line:
        return ""
    s = _VTT_INLINE_TAG_RE.sub("", line)
    s = _ASS_TAG_RE.sub("", s)
    s = html.unescape(s)
    s = s.replace("\u200b", "").replace("\ufeff", "").replace("\xa0", " ")
    s = _WHITESPACE_RE.sub(" ", s).strip()
    return s


def _norm_compare(text: str) -> str:
    return " ".join(_NORM_TOKEN_RE.findall((text or "").lower()))


def _count_words(text: str) -> int:
    if not text:
        return 0
    return len(_WORD_RE.findall(text))


def _dedupe_rolling_cues(raw_cues: list[tuple[float, float, list[str]]]) -> list[dict]:
    """Deduplicate rolling auto-caption overlap lines and tiny freeze cues."""
    sorted_cues = sorted(raw_cues, key=lambda item: (item[0], item[1]))
    segments: list[dict] = []
    prev_raw_line_norms: set[str] = set()
    prev_last_line_norm: str = ""
    prev_emitted_norm: str = ""
    prev_emitted_end: float = -1.0

    for start, end, lines in sorted_cues:
        start_c = max(0.0, round(float(start), 3))
        end_c = max(start_c, round(float(end), 3))

        cleaned_lines: list[str] = []
        for ln in lines:
            c = _clean_caption_line(ln)
            if not c:
                continue
            if cleaned_lines and _norm_compare(c) == _norm_compare(cleaned_lines[-1]):
                continue
            cleaned_lines.append(c)

        if not cleaned_lines:
            continue

        cur_raw_line_norms = {_norm_compare(ln) for ln in cleaned_lines if _norm_compare(ln)}
        cur_last_line_norm = _norm_compare(cleaned_lines[-1])

        # Drop leading line(s) that repeat the previous cue's lines (YouTube rolling VTT pattern).
        filtered_lines: list[str] = []
        dropping_prefix = True
        for ln in cleaned_lines:
            ln_norm = _norm_compare(ln)
            if (
                dropping_prefix
                and ln_norm
                and (ln_norm == prev_last_line_norm or ln_norm in prev_raw_line_norms)
                and start_c <= prev_emitted_end + 1.0
            ):
                continue
            dropping_prefix = False
            filtered_lines.append(ln)

        prev_raw_line_norms = cur_raw_line_norms
        prev_last_line_norm = cur_last_line_norm

        if not filtered_lines:
            continue

        text = _WHITESPACE_RE.sub(" ", " ".join(filtered_lines)).strip()
        cur_norm = _norm_compare(text)
        if not cur_norm:
            continue

        # Exact duplicate immediately following or overlapping previous cue
        if prev_emitted_norm and cur_norm == prev_emitted_norm and start_c <= prev_emitted_end + 0.5:
            continue

        # Rolling word-level prefix / suffix overlap deduplication
        if prev_emitted_norm and start_c <= prev_emitted_end + 0.5:
            prev_words = prev_emitted_norm.split()
            raw_tokens = text.split()
            cur_words_norm = [_norm_compare(tok) for tok in raw_tokens]

            # Case 1: entire previous segment is a prefix of the new segment
            if (
                len(prev_words) > 0
                and len(cur_words_norm) >= len(prev_words)
                and cur_words_norm[: len(prev_words)] == prev_words
            ):
                remaining = raw_tokens[len(prev_words):]
                text = " ".join(remaining).strip()
                cur_norm = _norm_compare(text)
                if not cur_norm:
                    continue
            else:
                # Case 2: multi-word suffix of previous equals prefix of current (sliding window)
                max_k = min(len(prev_words), len(cur_words_norm))
                overlap_k = 0
                min_k = 2 if start_c <= prev_emitted_end + 0.25 else 3
                for k in range(max_k, min_k - 1, -1):
                    if prev_words[-k:] == cur_words_norm[:k]:
                        overlap_k = k
                        break
                if overlap_k > 0:
                    remaining = raw_tokens[overlap_k:]
                    text = " ".join(remaining).strip()
                    cur_norm = _norm_compare(text)
                    if not cur_norm:
                        continue

        segments.append({"start": start_c, "end": end_c, "text": text})
        prev_emitted_norm = cur_norm
        prev_emitted_end = max(prev_emitted_end, end_c)

    segments.sort(key=lambda s: (s["start"], s["end"]))
    return segments


# ---------- 1. Zero-GPU Spoken Subtitle / Caption Parser & Hook Timing ----------

def _parse_json3(raw_text: str) -> list[dict]:
    try:
        data = json.loads(raw_text)
    except (ValueError, TypeError):
        return []

    raw_cues: list[tuple[float, float, list[str]]] = []

    if isinstance(data, dict) and isinstance(data.get("events"), list):
        events = data["events"]
        for idx, ev in enumerate(events):
            if not isinstance(ev, dict):
                continue
            t_start_ms = ev.get("tStartMs")
            segs = ev.get("segs")
            if t_start_ms is None or not isinstance(segs, list) or not segs:
                continue
            try:
                start_ms = float(t_start_ms)
            except (TypeError, ValueError):
                continue

            parts = []
            max_offset_ms = 0.0
            for seg in segs:
                if not isinstance(seg, dict):
                    continue
                utf8 = seg.get("utf8")
                if isinstance(utf8, str):
                    parts.append(utf8)
                off = seg.get("tOffsetMs")
                if off is not None:
                    try:
                        max_offset_ms = max(max_offset_ms, float(off))
                    except (TypeError, ValueError):
                        pass

            joined = "".join(parts)
            lines = [ln for ln in joined.splitlines() if ln.strip()]
            if not lines:
                continue

            d_dur_ms = ev.get("dDurationMs")
            dur_ms: float | None = None
            if d_dur_ms is not None:
                try:
                    val = float(d_dur_ms)
                    if val > 0:
                        dur_ms = val
                except (TypeError, ValueError):
                    dur_ms = None

            if dur_ms is None:
                # Fall back to next event start or word offset + 500ms
                next_ms = None
                for nxt in events[idx + 1:]:
                    if isinstance(nxt, dict) and nxt.get("tStartMs") is not None:
                        try:
                            cand = float(nxt["tStartMs"])
                            if cand > start_ms:
                                next_ms = cand
                                break
                        except (TypeError, ValueError):
                            continue
                if next_ms is not None:
                    dur_ms = max(max_offset_ms, min(next_ms - start_ms, 5000.0))
                else:
                    dur_ms = max(max_offset_ms + 500.0, 1000.0)

            start_s = max(0.0, start_ms / 1000.0)
            end_s = max(start_s, (start_ms + dur_ms) / 1000.0)
            raw_cues.append((start_s, end_s, lines))

    elif isinstance(data, list):
        # Support pre-normalized JSON segment arrays
        for entry in data:
            if not isinstance(entry, dict):
                continue
            text = entry.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            try:
                start_s = float(entry.get("start", 0.0))
                end_s = float(entry.get("end", start_s))
            except (TypeError, ValueError):
                continue
            raw_cues.append((start_s, max(start_s, end_s), text.splitlines()))

    return _dedupe_rolling_cues(raw_cues)


def _parse_vtt_or_srt(raw_text: str) -> list[dict]:
    text = raw_text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", text)
    raw_cues: list[tuple[float, float, list[str]]] = []

    for block in blocks:
        lines = [ln.rstrip() for ln in block.split("\n")]
        # Strip blank lines at edges
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        if not lines:
            continue

        head = lines[0].strip().upper()
        if head.startswith("WEBVTT") or head.startswith("NOTE") or head.startswith("STYLE") or head.startswith("REGION"):
            # Note: sometimes a WEBVTT header has no blank line before the first cue
            arrow_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
            if arrow_idx is None:
                continue
            lines = lines[arrow_idx:]

        arrow_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if arrow_idx is None:
            continue

        m = _CUE_ARROW_RE.search(lines[arrow_idx])
        if not m:
            continue

        start_s = _parse_timestamp(m.group("start"))
        end_s = _parse_timestamp(m.group("end"))
        if start_s is None or end_s is None:
            continue

        payload_lines = lines[arrow_idx + 1:]
        if not payload_lines:
            continue
        raw_cues.append((start_s, max(start_s, end_s), payload_lines))

    return _dedupe_rolling_cues(raw_cues)


def parse_timed_captions(raw_text: str, fmt: str = "auto") -> list[dict]:
    """Parse WebVTT (.vtt), SRT (.srt), or YouTube json3 timed captions.

    Deduplicates rolling auto-caption overlap lines cleanly and returns sorted
    [{"start": float, "end": float, "text": str}]. Never crashes on malformed input.
    """
    if not isinstance(raw_text, str):
        return []
    stripped = raw_text.lstrip("\ufeff").strip()
    if not stripped:
        return []

    mode = (fmt or "auto").strip().lower().lstrip(".")
    if mode == "auto":
        if stripped.startswith("{") or stripped.startswith("["):
            mode = "json3"
        elif stripped.upper().startswith("WEBVTT"):
            mode = "vtt"
        elif "-->" in stripped:
            mode = "srt"
        else:
            return []

    if mode in ("json3", "json"):
        return _parse_json3(stripped)
    if mode in ("vtt", "webvtt", "srt"):
        return _parse_vtt_or_srt(stripped)
    return []


def compute_speech_metrics(segments: list[dict], duration_s: float | None = None) -> dict:
    """Compute deterministic spoken-delivery & hook-timing features from timed segments."""
    clean_segs: list[dict] = []
    for seg in (segments or []):
        if not isinstance(seg, dict):
            continue
        txt = _WHITESPACE_RE.sub(" ", str(seg.get("text") or "")).strip()
        if not txt:
            continue
        try:
            st = max(0.0, float(seg.get("start", 0.0)))
            en = max(st, float(seg.get("end", st)))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(st) and math.isfinite(en)):
            continue
        clean_segs.append({"start": round(st, 3), "end": round(en, 3), "text": txt})

    clean_segs.sort(key=lambda s: (s["start"], s["end"]))

    if not clean_segs:
        return {
            "has_transcript": False,
            "full_text": "",
            "hook_0_3s_text": "",
            "hook_0_5s_text": "",
            "closing_text": "",
            "time_to_first_word_sec": None,
            "wpm_0_3s": 0.0,
            "wpm_body": 0.0,
            "wpm_hook_boost": 0.0,
            "pause_gaps_gt_350ms": 0,
            "max_pause_sec": 0.0,
            "has_concrete_number_0_5s": False,
            "has_question_or_contrarian_0_5s": False,
        }

    full_text = " ".join(s["text"] for s in clean_segs)
    hook_0_3s_segs = [s for s in clean_segs if s["start"] < 3.0]
    hook_0_5s_segs = [s for s in clean_segs if s["start"] < 5.0]
    body_segs = [s for s in clean_segs if s["start"] >= 3.0]

    hook_0_3s_text = " ".join(s["text"] for s in hook_0_3s_segs)
    hook_0_5s_text = " ".join(s["text"] for s in hook_0_5s_segs)

    speech_end = max(s["end"] for s in clean_segs)
    closing_cutoff = max(0.0, speech_end - 5.0)
    closing_segs = [s for s in clean_segs if s["start"] >= closing_cutoff]
    if not closing_segs:
        closing_segs = [s for s in clean_segs if s["end"] > closing_cutoff]
    closing_text = " ".join(s["text"] for s in closing_segs)

    time_to_first_word_sec = round(clean_segs[0]["start"], 3)

    words_0_3s = _count_words(hook_0_3s_text)
    wpm_0_3s = round(words_0_3s * 20.0, 2)

    body_text = " ".join(s["text"] for s in body_segs)
    words_body = _count_words(body_text)

    dur_val: float | None = None
    if duration_s is not None:
        try:
            d_f = float(duration_s)
            if math.isfinite(d_f) and d_f > 0.0:
                dur_val = d_f
        except (TypeError, ValueError):
            dur_val = None

    effective_end = dur_val if dur_val is not None else speech_end
    if words_body > 0:
        body_span = max(1.0, effective_end - 3.0)
        wpm_body = round((words_body / body_span) * 60.0, 2)
        wpm_hook_boost = round(wpm_0_3s / max(60.0, wpm_body), 3)
    else:
        wpm_body = 0.0
        wpm_hook_boost = 0.0

    pause_gaps_gt_350ms = 0
    max_pause_sec = 0.0
    running_end = clean_segs[0]["end"]
    for seg in clean_segs[1:]:
        gap = round(seg["start"] - running_end, 6)
        if gap > 0.0:
            if gap > max_pause_sec:
                max_pause_sec = gap
            if gap > 0.35:
                pause_gaps_gt_350ms += 1
        if seg["end"] > running_end:
            running_end = seg["end"]
    max_pause_sec = round(max_pause_sec, 3)

    # Hook concrete number check (digit or whole number word in 0-5s spoken text)
    hook_5_lower = hook_0_5s_text.lower()
    hook_5_tokens = set(re.findall(r"[a-z']+|[0-9]+", hook_5_lower))
    has_concrete_number_0_5s = bool(
        re.search(r"\d", hook_0_5s_text) or (hook_5_tokens & _NUMBER_WORDS)
    )

    # Hook question or contrarian token check
    hook_5_contrarian_tokens = set(
        re.findall(r"[a-z]+(?:'[a-z]+)?", hook_5_lower.replace("’", "'"))
    )
    has_question_or_contrarian_0_5s = bool(
        ("?" in hook_0_5s_text) or (hook_5_contrarian_tokens & _CONTRARIAN_HOOK_TOKENS)
    )

    return {
        "has_transcript": True,
        "full_text": full_text,
        "hook_0_3s_text": hook_0_3s_text,
        "hook_0_5s_text": hook_0_5s_text,
        "closing_text": closing_text,
        "time_to_first_word_sec": time_to_first_word_sec,
        "wpm_0_3s": wpm_0_3s,
        "wpm_body": wpm_body,
        "wpm_hook_boost": wpm_hook_boost,
        "pause_gaps_gt_350ms": pause_gaps_gt_350ms,
        "max_pause_sec": max_pause_sec,
        "has_concrete_number_0_5s": has_concrete_number_0_5s,
        "has_question_or_contrarian_0_5s": has_question_or_contrarian_0_5s,
    }


def _extract_duration_hint(raw_item: dict | None) -> float | None:
    if not isinstance(raw_item, dict):
        return None
    for key in ("duration", "duration_s", "videoDuration", "duration_seconds"):
        val = raw_item.get(key)
        if val is not None:
            try:
                f = float(val)
                if math.isfinite(f) and f > 0.0:
                    return f
            except (TypeError, ValueError):
                continue
    return None


def _coerce_embedded_captions(value: Any, duration_hint: float | None = None) -> list[dict]:
    """Convert provider-embedded transcript/subtitles payload into timed segments."""
    if value is None:
        return []

    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        parsed = parse_timed_captions(text, fmt="auto")
        if parsed:
            return parsed
        cleaned = _clean_caption_line(text)
        if not cleaned:
            return []
        est_end = duration_hint if (duration_hint and duration_hint > 0.0) else max(1.0, round(_count_words(cleaned) / 2.5, 2))
        return [{"start": 0.0, "end": round(est_end, 3), "text": cleaned}]

    if isinstance(value, list):
        # Could be list of timed segments OR list of subtitle track dicts
        direct_segs: list[dict] = []
        for entry in value:
            if isinstance(entry, dict):
                if "text" in entry and isinstance(entry["text"], str) and entry["text"].strip():
                    if "start" in entry or "end" in entry:
                        try:
                            st = max(0.0, float(entry.get("start", 0.0)))
                            en = max(st, float(entry.get("end", st)))
                        except (TypeError, ValueError):
                            continue
                        cleaned = _clean_caption_line(entry["text"])
                        if cleaned:
                            direct_segs.append({"start": round(st, 3), "end": round(en, 3), "text": cleaned})
                    else:
                        nested = _coerce_embedded_captions(entry["text"], duration_hint=duration_hint)
                        if nested:
                            return nested
                elif "content" in entry and isinstance(entry["content"], str):
                    nested = _coerce_embedded_captions(entry["content"], duration_hint=duration_hint)
                    if nested:
                        return nested
        if direct_segs:
            direct_segs.sort(key=lambda s: (s["start"], s["end"]))
            return direct_segs

    if isinstance(value, dict):
        if "events" in value:
            return parse_timed_captions(json.dumps(value), fmt="json3")
        for key in ("en", "en-US", "en-GB", "text", "content", "vtt", "srt", "json3"):
            if key in value:
                nested = _coerce_embedded_captions(value[key], duration_hint=duration_hint)
                if nested:
                    return nested
        for v in value.values():
            nested = _coerce_embedded_captions(v, duration_hint=duration_hint)
            if nested:
                return nested

    return []


def _cap_subtitle_text(raw: str) -> str:
    """Bound subtitle text size to MAX_SUBTITLE_BYTES to protect memory on consumer laptops."""
    if not isinstance(raw, str):
        return ""
    encoded = raw.encode("utf-8", errors="ignore")
    if len(encoded) <= MAX_SUBTITLE_BYTES:
        return raw
    return encoded[:MAX_SUBTITLE_BYTES].decode("utf-8", errors="ignore")


def _http_fetch_text(url: str, timeout_s: float = MAX_PROBE_TIMEOUT_SEC) -> str | None:
    if not _is_http_url(url):
        return None
    req = urllib.request.Request(
        url.strip(),
        headers={"User-Agent": _UA, "Accept-Language": "en-US,en;q=0.9"},
    )
    bounded_timeout = min(max(1.0, float(timeout_s)), MAX_PROBE_TIMEOUT_SEC)
    try:
        with urllib.request.urlopen(req, timeout=bounded_timeout) as resp:
            raw = resp.read(MAX_SUBTITLE_BYTES)
            return raw.decode("utf-8", errors="replace")
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError):
        return None


def _extract_subtitle_url_from_raw(raw_item: dict) -> str | None:
    for key in ("subtitleUrl", "subtitle_url", "captionsUrl", "captions_url"):
        val = raw_item.get(key)
        if _is_http_url(val):
            return val.strip()
    subs = raw_item.get("subtitles")
    if isinstance(subs, list):
        for entry in subs:
            if isinstance(entry, dict):
                lang = str(entry.get("lang") or entry.get("language") or "en").lower()
                if lang.startswith("en") or not lang:
                    for ukey in ("url", "subtitleUrl", "src"):
                        if _is_http_url(entry.get(ukey)):
                            return entry[ukey].strip()
    elif isinstance(subs, dict):
        for ukey in ("url", "subtitleUrl", "en"):
            if _is_http_url(subs.get(ukey)):
                return subs[ukey].strip()
    return None


def fetch_spoken_transcript(
    url: str,
    raw_item: dict | None = None,
    timeout_s: int = 12,
) -> dict:
    """Fetch and parse spoken captions without GPU/ASR.

    1. Checks raw_item for embedded transcript / subtitles / subtitleUrl.
    2. Falls back to yt-dlp CLI subtitle download inside a TemporaryDirectory
       cleaned up unconditionally in finally:.
    Never crashes if yt-dlp is absent or network fails.
    """
    duration_hint = _extract_duration_hint(raw_item)

    # Expand nested `extra` dict if present in raw_item
    candidate_dicts: list[dict] = []
    if isinstance(raw_item, dict):
        candidate_dicts.append(raw_item)
        extra = raw_item.get("extra")
        if isinstance(extra, str) and extra.strip().startswith("{"):
            try:
                parsed_extra = json.loads(extra)
                if isinstance(parsed_extra, dict):
                    candidate_dicts.append(parsed_extra)
            except ValueError:
                pass
        elif isinstance(extra, dict):
            candidate_dicts.append(extra)

    # Step 1: Embedded provider transcript / subtitles / subtitleUrl
    for cand in candidate_dicts:
        for field in ("transcript", "subtitles"):
            if field in cand and cand[field]:
                val = _cap_subtitle_text(cand[field]) if isinstance(cand[field], str) else cand[field]
                segs = _coerce_embedded_captions(val, duration_hint=duration_hint)
                if segs:
                    return {
                        "status": "ok",
                        "source": f"raw_item:{field}",
                        "segments": segs,
                        "metrics": compute_speech_metrics(segs, duration_s=duration_hint),
                    }
        sub_url = _extract_subtitle_url_from_raw(cand)
        if sub_url:
            body = _http_fetch_text(sub_url, timeout_s=min(float(timeout_s), MAX_PROBE_TIMEOUT_SEC))
            if body:
                segs = parse_timed_captions(body, fmt="auto")
                if not segs:
                    segs = _coerce_embedded_captions(body, duration_hint=duration_hint)
                if segs:
                    return {
                        "status": "ok",
                        "source": "raw_item:subtitleUrl",
                        "segments": segs,
                        "metrics": compute_speech_metrics(segs, duration_s=duration_hint),
                    }

    # Step 2: yt-dlp subtitle fetch for http(s) URLs
    if not _is_http_url(url):
        return {
            "status": "unavailable",
            "source": "none",
            "segments": [],
            "metrics": compute_speech_metrics([], duration_s=duration_hint),
        }

    ytdlp_bin = _find_binary("yt-dlp")
    if not ytdlp_bin:
        return {
            "status": "unavailable",
            "source": "yt-dlp_missing",
            "segments": [],
            "metrics": compute_speech_metrics([], duration_s=duration_hint),
        }

    tmpdir_obj = tempfile.TemporaryDirectory(prefix="scale_subs_")
    try:
        tmpdir_path = tmpdir_obj.name
        out_tmpl = os.path.join(tmpdir_path, "sub.%(ext)s")
        cmd = [
            ytdlp_bin,
            "--no-playlist",
            "--skip-download",
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs", "en.*,en",
            "--sub-format", "json3/vtt/srt",
            "-o", out_tmpl,
            url.strip(),
        ]
        try:
            with _PROBE_SEMAPHORE:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=min(max(1.0, float(timeout_s)), MAX_PROBE_TIMEOUT_SEC),
                )
        except (subprocess.TimeoutExpired, OSError):
            return {
                "status": "error",
                "source": "yt-dlp",
                "segments": [],
                "metrics": compute_speech_metrics([], duration_s=duration_hint),
            }

        # Pick best subtitle file in preference order: json3 -> vtt -> srt
        priority = {".json3": 0, ".vtt": 1, ".srt": 2}
        found_files: list[tuple[int, str, str]] = []
        try:
            for fname in os.listdir(tmpdir_path):
                fpath = os.path.join(tmpdir_path, fname)
                if not os.path.isfile(fpath):
                    continue
                _, ext = os.path.splitext(fname.lower())
                if ext in priority:
                    found_files.append((priority[ext], ext.lstrip("."), fpath))
        except OSError:
            found_files = []

        found_files.sort(key=lambda item: (item[0], item[2]))
        for _, ext_name, fpath in found_files:
            try:
                with open(fpath, "rb") as fh:
                    content = fh.read(MAX_SUBTITLE_BYTES).decode("utf-8", errors="replace")
            except OSError:
                continue
            segs = parse_timed_captions(content, fmt=ext_name)
            if segs:
                return {
                    "status": "ok",
                    "source": f"yt-dlp:{ext_name}",
                    "segments": segs,
                    "metrics": compute_speech_metrics(segs, duration_s=duration_hint),
                }

        status = "unavailable" if proc.returncode == 0 else "error"
        return {
            "status": status,
            "source": "yt-dlp",
            "segments": [],
            "metrics": compute_speech_metrics([], duration_s=duration_hint),
        }
    finally:
        tmpdir_obj.cleanup()


# ---------- 2. Pure-FFmpeg Bounded Stream Visual Motion, Cuts, Audio & Frames ----------

def _empty_telemetry(
    status: str = "unavailable",
    source_type: str = "invalid",
    duration_sec: float | None = None,
    signal_mode: str = "zero_compute_metadata",
) -> dict:
    return {
        "status": status,
        "source_type": source_type,
        "signal_mode": signal_mode,
        "duration_sec": duration_sec,
        "sampled_duration_sec": 0.0,
        "cuts_0_3s": 0,
        "cuts_total": 0,
        "cuts_per_min": 0.0,
        "first_cut_sec": None,
        "cut_times": [],
        "motion_0_3s": 0.0,
        "motion_body": 0.0,
        "hook_motion_ratio": 0.0,
        "mean_volume_db": None,
        "max_volume_db": None,
        "dynamic_range_db": None,
        "leading_silence_sec": 0.0,
        "silence_ratio": 0.0,
        "frames": [],
        "frame_timestamps": [],
    }


def select_frame_timestamps(sampled_window: float) -> list[float]:
    """Choose up to 6 hook-dense timestamps: 0.1, 0.8, 1.6, 2.6 + 45% and 80% of window."""
    try:
        win = float(sampled_window)
    except (TypeError, ValueError):
        return []
    if not math.isfinite(win) or win <= 0.0:
        return []

    if win <= 0.15:
        return [0.0]

    max_ts = max(0.0, win - 0.04)
    candidates = [0.1, 0.8, 1.6, 2.6, round(win * 0.45, 2), round(win * 0.80, 2)]

    chosen: list[float] = []
    for raw_t in candidates:
        t = round(max(0.0, raw_t), 2)
        if t > max_ts:
            continue
        if all(abs(t - existing) >= 0.05 for existing in chosen):
            chosen.append(t)

    if not chosen:
        chosen.append(round(min(0.1, max_ts), 2))

    chosen.sort()
    return chosen[:6]


def parse_ffmpeg_telemetry(
    stderr_text: str,
    sampled_duration_sec: float,
    has_audio: bool = True,
) -> dict:
    """Parse signalstats YDIF, showinfo scene cuts, volumedetect, and silencedetect."""
    text = stderr_text if isinstance(stderr_text, str) else ""
    dur = max(0.0, float(sampled_duration_sec or 0.0))

    # 1. Visual motion energy (signalstats YDIF) & scene cuts (showinfo)
    ydif_samples: list[tuple[int, float, float]] = []
    pending_frame: tuple[int, float] | None = None
    cut_set: set[float] = set()
    max_pts_seen = 0.0

    for line in text.splitlines():
        mf = _META_FRAME_RE.search(line)
        if mf:
            try:
                f_idx = int(mf.group("frame"))
                pts = float(mf.group("pts"))
                if math.isfinite(pts):
                    pending_frame = (f_idx, pts)
                    if pts > max_pts_seen:
                        max_pts_seen = pts
            except ValueError:
                pending_frame = None
            continue

        my = _YDIF_RE.search(line)
        if my and pending_frame is not None:
            try:
                val = float(my.group("val"))
                if math.isfinite(val) and val >= 0.0:
                    ydif_samples.append((pending_frame[0], pending_frame[1], val))
            except ValueError:
                pass
            pending_frame = None
            continue

        ms = _SHOWINFO_PTS_RE.search(line)
        if ms:
            try:
                cut_t = round(float(ms.group("pts")), 3)
                if math.isfinite(cut_t) and cut_t > 0.0:
                    cut_set.add(cut_t)
                    if cut_t > max_pts_seen:
                        max_pts_seen = cut_t
            except ValueError:
                pass

    if dur <= 0.0 and max_pts_seen > 0.0:
        dur = round(max_pts_seen, 3)

    cut_times = sorted(t for t in cut_set if dur <= 0.0 or t <= dur + 0.05)
    cuts_total = len(cut_times)
    cuts_0_3s = sum(1 for t in cut_times if t <= 3.0)
    cuts_per_min = round((cuts_total / max(1.0, dur)) * 60.0, 2) if dur > 0.0 else 0.0
    first_cut_sec = round(cut_times[0], 3) if cut_times else None

    # Skip frame 0 for YDIF because frame 0 has no prior frame (YDIF is always 0)
    hook_ydifs = [val for f_idx, pts, val in ydif_samples if f_idx > 0 and pts <= 3.0]
    body_ydifs = [val for f_idx, pts, val in ydif_samples if f_idx > 0 and pts > 3.0]

    motion_0_3s = round(sum(hook_ydifs) / len(hook_ydifs), 3) if hook_ydifs else 0.0
    motion_body = round(sum(body_ydifs) / len(body_ydifs), 3) if body_ydifs else 0.0
    hook_motion_ratio = round(motion_0_3s / max(0.5, motion_body), 3)

    # 2. Audio energy (volumedetect) & silence (silencedetect)
    mean_volume_db: float | None = None
    max_volume_db: float | None = None
    dynamic_range_db: float | None = None
    leading_silence_sec = 0.0
    silence_ratio = 0.0

    if has_audio and text:
        mean_matches = _MEAN_VOL_RE.findall(text)
        if mean_matches:
            try:
                mv = float(mean_matches[-1])
                if math.isfinite(mv):
                    mean_volume_db = round(mv, 2)
            except ValueError:
                pass

        max_matches = _MAX_VOL_RE.findall(text)
        if max_matches:
            try:
                xv = float(max_matches[-1])
                if math.isfinite(xv):
                    max_volume_db = round(xv, 2)
            except ValueError:
                pass

        if mean_volume_db is not None and max_volume_db is not None:
            dynamic_range_db = round(max_volume_db - mean_volume_db, 2)

        starts: list[float] = []
        ends: list[float] = []
        for s_raw in _SILENCE_START_RE.findall(text):
            try:
                val = float(s_raw)
                if math.isfinite(val):
                    starts.append(val)
            except ValueError:
                continue
        for e_raw in _SILENCE_END_RE.findall(text):
            try:
                val = float(e_raw)
                if math.isfinite(val):
                    ends.append(val)
            except ValueError:
                continue

        if len(starts) > len(ends) and dur > 0.0:
            ends.append(dur)

        intervals: list[tuple[float, float]] = []
        for s_val, e_val in zip(starts, ends):
            s_c = max(0.0, s_val)
            e_c = min(dur, e_val) if dur > 0.0 else max(s_c, e_val)
            if e_c > s_c:
                intervals.append((s_c, e_c))

        if intervals:
            intervals.sort()
            merged: list[list[float]] = [[intervals[0][0], intervals[0][1]]]
            for s_c, e_c in intervals[1:]:
                if s_c <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], e_c)
                else:
                    merged.append([s_c, e_c])

            if merged[0][0] <= 0.15:
                leading_silence_sec = round(merged[0][1], 3)

            if dur > 0.0:
                total_silence = sum(seg_e - seg_s for seg_s, seg_e in merged)
                silence_ratio = round(min(1.0, max(0.0, total_silence / dur)), 3)

    return {
        "sampled_duration_sec": round(dur, 3),
        "cuts_0_3s": cuts_0_3s,
        "cuts_total": cuts_total,
        "cuts_per_min": cuts_per_min,
        "first_cut_sec": first_cut_sec,
        "cut_times": cut_times,
        "motion_0_3s": motion_0_3s,
        "motion_body": motion_body,
        "hook_motion_ratio": hook_motion_ratio,
        "mean_volume_db": mean_volume_db,
        "max_volume_db": max_volume_db,
        "dynamic_range_db": dynamic_range_db,
        "leading_silence_sec": leading_silence_sec,
        "silence_ratio": silence_ratio,
    }


def _probe_media(ffprobe_bin: str | None, media_target: str, timeout_s: float = 10.0) -> tuple[bool, bool, float | None]:
    """Return (has_video, has_audio, duration_sec) via ffprobe, with safe fallback."""
    if not ffprobe_bin:
        return True, True, None
    cmd = [
        ffprobe_bin,
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        media_target,
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            shell=False,
            timeout=max(2.0, float(timeout_s)),
        )
    except (subprocess.TimeoutExpired, OSError):
        return True, True, None

    if proc.returncode != 0 or not proc.stdout:
        return True, True, None

    try:
        info = json.loads(proc.stdout)
    except ValueError:
        return True, True, None

    streams = info.get("streams") if isinstance(info.get("streams"), list) else []
    fmt = info.get("format") if isinstance(info.get("format"), dict) else {}

    has_video = any(isinstance(s, dict) and s.get("codec_type") == "video" for s in streams)
    has_audio = any(isinstance(s, dict) and s.get("codec_type") == "audio" for s in streams)

    dur: float | None = None
    raw_dur = fmt.get("duration")
    if raw_dur is None:
        for s in streams:
            if isinstance(s, dict) and s.get("duration") is not None:
                raw_dur = s.get("duration")
                break
    if raw_dur is not None:
        try:
            d_f = float(raw_dur)
            if math.isfinite(d_f) and d_f > 0.0:
                dur = round(d_f, 3)
        except (TypeError, ValueError):
            dur = None

    return has_video, has_audio, dur


def _extract_hook_frames(
    ffmpeg_bin: str,
    media_target: str,
    timestamps: list[float],
    per_frame_timeout_s: float = 12.0,
) -> tuple[list[bytes], list[float]]:
    """Extract compact <=360p JPEG frames in memory via image2pipe."""
    frames: list[bytes] = []
    frame_timestamps: list[float] = []
    # Keep short edge <= 360p, even dimensions, no upscaling of small videos
    scale_expr = (
        "scale="
        "'if(gte(iw,ih),-2,trunc(min(360,iw)/2)*2)':"
        "'if(gte(iw,ih),trunc(min(360,ih)/2)*2,-2)'"
    )
    for ts in timestamps:
        cmd = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel", "error",
            "-ss", f"{ts:.2f}",
            "-i", media_target,
            "-frames:v", "1",
            "-vf", scale_expr,
            "-f", "image2pipe",
            "-c:v", "mjpeg",
            "-q:v", "6",
            "pipe:1",
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                shell=False,
                timeout=max(2.0, float(per_frame_timeout_s)),
            )
        except (subprocess.TimeoutExpired, OSError):
            continue
        if proc.returncode == 0 and len(proc.stdout) > 100 and proc.stdout.startswith(b"\xff\xd8"):
            frames.append(proc.stdout)
            frame_timestamps.append(round(float(ts), 2))
    return frames, frame_timestamps


def extract_scale_video_telemetry(
    source: str,
    duration_hint_s: float | None = None,
    max_seconds: float = 20.0,
    want_frames: bool = True,
    *,
    consumer_scale: bool = False,
    timeout_s: float | None = None,
) -> dict:
    """Extract visual motion energy (YDIF), cut rhythm, audio dB/silence & 6 hook frames.

    100% pure FFmpeg (+ yt-dlp CLI for watch URLs). Zero OpenCV / ML packages.
    Temporary downloads live strictly inside TemporaryDirectory cleaned up in finally:.
    Never crashes on missing binaries, bad URLs, or timeouts.

    When consumer_scale=True:
    - Remote HTTP(S) URLs are NEVER downloaded; returns immediately with
      signal_mode="zero_compute_metadata".
    - Local files are bounded to <= MAX_LOCAL_PROBE_SECONDS (15s) and
      <= MAX_PROBE_TIMEOUT_SEC (8.0s).
    - Concurrency is always bounded to <= MAX_CONCURRENT_PROBES (3).
    """
    hint_dur: float | None = None
    if duration_hint_s is not None:
        try:
            d_f = float(duration_hint_s)
            if math.isfinite(d_f) and d_f > 0.0:
                hint_dur = round(d_f, 3)
        except (TypeError, ValueError):
            hint_dur = None

    if not isinstance(source, (str, os.PathLike)):
        return _empty_telemetry(status="error", source_type="invalid", duration_sec=hint_dur)

    src_str = os.fspath(source).strip()
    if not src_str:
        return _empty_telemetry(status="error", source_type="invalid", duration_sec=hint_dur)

    is_remote = _is_http_url(src_str)
    if consumer_scale and is_remote:
        return _empty_telemetry(
            status="skipped_consumer_scale",
            source_type="remote_skipped",
            duration_sec=hint_dur,
            signal_mode="zero_compute_metadata",
        )

    ffmpeg_bin = _find_binary("ffmpeg")
    if not ffmpeg_bin:
        return _empty_telemetry(
            status="unavailable",
            source_type="local" if not is_remote else "direct_url",
            duration_sec=hint_dur,
            signal_mode="zero_compute_metadata",
        )
    ffprobe_bin = _find_binary("ffprobe")

    bounded_t = max(0.5, float(max_seconds))
    if consumer_scale:
        bounded_t = min(bounded_t, MAX_LOCAL_PROBE_SECONDS)

    if timeout_s is not None:
        eff_timeout = max(1.0, float(timeout_s))
        if consumer_scale:
            eff_timeout = min(eff_timeout, MAX_PROBE_TIMEOUT_SEC)
    elif consumer_scale:
        eff_timeout = MAX_PROBE_TIMEOUT_SEC
    else:
        eff_timeout = max(15.0, bounded_t * 2.0)

    probe_timeout = min(eff_timeout, MAX_PROBE_TIMEOUT_SEC) if consumer_scale else min(eff_timeout, 10.0)
    frame_timeout = min(eff_timeout, MAX_PROBE_TIMEOUT_SEC) if consumer_scale else 12.0

    tmpdir_obj = tempfile.TemporaryDirectory(prefix="scale_vid_")
    try:
        tmpdir_path = tmpdir_obj.name
        media_target = src_str
        source_type = "local"

        with _PROBE_SEMAPHORE:
            if is_remote:
                if _is_watch_page_url(src_str):
                    source_type = "yt-dlp"
                    ytdlp_bin = _find_binary("yt-dlp")
                    if not ytdlp_bin:
                        return _empty_telemetry(status="unavailable", source_type="yt-dlp", duration_sec=hint_dur)
                    sec_end = max(1, int(math.ceil(bounded_t)))
                    out_tmpl = os.path.join(tmpdir_path, "clip.%(ext)s")
                    dl_cmd = [
                        ytdlp_bin,
                        "--no-playlist",
                        "-f", "mp4[height<=480]/best[height<=480]",
                        "--download-sections", f"*0-{sec_end}",
                        "-o", out_tmpl,
                        src_str,
                    ]
                    try:
                        dl_proc = subprocess.run(
                            dl_cmd,
                            capture_output=True,
                            text=True,
                            shell=False,
                            timeout=min(18.0, eff_timeout) if timeout_s is not None else 18.0,
                        )
                    except (subprocess.TimeoutExpired, OSError):
                        return _empty_telemetry(status="error", source_type="yt-dlp", duration_sec=hint_dur)

                    downloaded = None
                    try:
                        candidates = [
                            os.path.join(tmpdir_path, fn)
                            for fn in sorted(os.listdir(tmpdir_path))
                            if os.path.isfile(os.path.join(tmpdir_path, fn))
                            and not fn.endswith(".part")
                        ]
                        if candidates:
                            downloaded = candidates[0]
                    except OSError:
                        downloaded = None

                    if dl_proc.returncode != 0 or not downloaded:
                        return _empty_telemetry(status="error", source_type="yt-dlp", duration_sec=hint_dur)
                    media_target = downloaded
                else:
                    source_type = "direct_url"
            else:
                if not os.path.isfile(src_str):
                    return _empty_telemetry(status="error", source_type="local", duration_sec=hint_dur)

            has_video, has_audio, probed_dur = _probe_media(ffprobe_bin, media_target, timeout_s=probe_timeout)
            full_dur = probed_dur if probed_dur is not None else hint_dur
            if full_dur is not None:
                sampled_dur = round(min(full_dur, bounded_t), 3)
            else:
                sampled_dur = round(bounded_t, 3)

            if not has_video and not has_audio:
                return _empty_telemetry(status="error", source_type=source_type, duration_sec=full_dur)

            # Single fast bounded FFmpeg telemetry pass
            cmd: list[str] = [
                ffmpeg_bin,
                "-hide_banner",
                "-nostats",
                "-t", f"{bounded_t:.2f}",
                "-i", media_target,
            ]
            if has_video:
                cmd.extend([
                    "-vf",
                    "scale='min(320,iw)':-2,fps=6,signalstats,"
                    "metadata=print:key=lavfi.signalstats.YDIF,"
                    "select='gt(scene,0.28)',showinfo",
                ])
            else:
                cmd.append("-vn")

            if has_audio:
                cmd.extend(["-af", "volumedetect,silencedetect=noise=-35dB:d=0.3"])
            else:
                cmd.append("-an")

            cmd.extend(["-f", "null", "-"])

            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    shell=False,
                    timeout=eff_timeout,
                )
            except (subprocess.TimeoutExpired, OSError):
                return _empty_telemetry(status="error", source_type=source_type, duration_sec=full_dur)

            if proc.returncode != 0 and not proc.stderr:
                return _empty_telemetry(status="error", source_type=source_type, duration_sec=full_dur)

            # If ffmpeg failed completely (e.g. unreachable direct URL or corrupt file)
            if proc.returncode != 0 and (
                "YDIF=" not in (proc.stderr or "")
                and "mean_volume:" not in (proc.stderr or "")
                and "silence_start:" not in (proc.stderr or "")
            ):
                return _empty_telemetry(status="error", source_type=source_type, duration_sec=full_dur)

            parsed = parse_ffmpeg_telemetry(
                proc.stderr or "",
                sampled_duration_sec=sampled_dur,
                has_audio=has_audio,
            )

            # Refine sampled_duration_sec if duration was unknown before telemetry pass
            actual_sampled = parsed["sampled_duration_sec"]
            if full_dur is None and actual_sampled > 0.0:
                full_dur = actual_sampled

            frames: list[bytes] = []
            frame_timestamps: list[float] = []
            if want_frames and has_video and actual_sampled > 0.0:
                ts_list = select_frame_timestamps(actual_sampled)
                frames, frame_timestamps = _extract_hook_frames(
                    ffmpeg_bin,
                    media_target,
                    ts_list,
                    per_frame_timeout_s=frame_timeout,
                )

        result = _empty_telemetry(
            status="ok",
            source_type=source_type,
            duration_sec=full_dur,
            signal_mode="local_ffmpeg_probe",
        )
        result.update(parsed)
        result["frames"] = frames
        result["frame_timestamps"] = frame_timestamps
        return result
    finally:
        tmpdir_obj.cleanup()


# ---------- 3. Zero-Compute Consumer-Scale Signal Path & Bounded Batching ----------

def _parse_extra_dict(item: dict) -> dict:
    extra = item.get("extra")
    if isinstance(extra, dict):
        return extra
    if isinstance(extra, str):
        raw = extra.strip()
        if raw.startswith("{"):
            try:
                parsed = json.loads(_cap_subtitle_text(raw))
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                pass
    return {}


def _extract_timed_segments_strict(value: Any) -> list[dict]:
    """Extract strictly timestamped subtitle cues (VTT/SRT/json3 or timed dict list)."""
    if value is None:
        return []

    if isinstance(value, str):
        capped = _cap_subtitle_text(value)
        if not capped.strip():
            return []
        return parse_timed_captions(capped, fmt="auto")

    if isinstance(value, list):
        segs: list[dict] = []
        for entry in value:
            if not isinstance(entry, dict):
                continue
            txt = entry.get("text")
            if isinstance(txt, str) and txt.strip() and (
                "start" in entry or "end" in entry or "start_sec" in entry or "t" in entry
            ):
                raw_start = entry.get("start", entry.get("start_sec", entry.get("t", 0.0)))
                raw_end = entry.get("end", entry.get("end_sec", raw_start))
                try:
                    st = max(0.0, float(raw_start))
                    en = max(st, float(raw_end))
                except (TypeError, ValueError):
                    continue
                if not (math.isfinite(st) and math.isfinite(en)):
                    continue
                cleaned = _clean_caption_line(txt)
                if cleaned:
                    segs.append({"start": round(st, 3), "end": round(en, 3), "text": cleaned})
            else:
                for nested_key in ("content", "vtt", "srt", "json3", "cues", "segments", "text"):
                    if nested_key in entry and entry[nested_key]:
                        nested = _extract_timed_segments_strict(entry[nested_key])
                        if nested:
                            return nested
        if segs:
            segs.sort(key=lambda s: (s["start"], s["end"]))
            return segs

    if isinstance(value, dict):
        if "events" in value:
            try:
                return parse_timed_captions(_cap_subtitle_text(json.dumps(value)), fmt="json3")
            except (TypeError, ValueError):
                return []
        for key in ("en", "en-US", "en-GB", "cues", "segments", "vtt", "srt", "json3", "content", "text"):
            if key in value and value[key]:
                nested = _extract_timed_segments_strict(value[key])
                if nested:
                    return nested
        for v in value.values():
            nested = _extract_timed_segments_strict(v)
            if nested:
                return nested

    return []


def _extract_plain_text_field(value: Any) -> str:
    """Extract untimed plain text from a transcript/subtitle payload."""
    if isinstance(value, str):
        return _clean_caption_line(_cap_subtitle_text(value))
    if isinstance(value, dict):
        for key in ("full_text", "text", "en", "en-US", "content"):
            if isinstance(value.get(key), str) and value[key].strip():
                return _clean_caption_line(_cap_subtitle_text(value[key]))
    if isinstance(value, list):
        parts = []
        for entry in value:
            if isinstance(entry, str) and entry.strip():
                parts.append(_clean_caption_line(entry))
            elif isinstance(entry, dict) and isinstance(entry.get("text"), str) and entry["text"].strip():
                parts.append(_clean_caption_line(entry["text"]))
        if parts:
            return _WHITESPACE_RE.sub(" ", " ".join(parts)).strip()
    return ""


def _resolve_archetype_for_signals(
    item: dict,
    extra: dict,
    combined_text: str,
    explicit_archetype: str | None = None,
) -> str:
    for cand in (
        explicit_archetype,
        item.get("archetype"),
        item.get("content_type"),
        extra.get("archetype"),
        extra.get("content_type"),
    ):
        if isinstance(cand, str):
            norm = cand.strip().lower().replace("-", "_").replace(" ", "_")
            if norm in ("ugc", "talking_head", "product_demo", "viral_clip"):
                return norm

    low = (combined_text or "").lower()
    if any(
        tok in low
        for tok in (
            "podcast", "interview", "street interview", "stream clip",
            "host asks", "guest", "debate", "panel", "clipped from",
        )
    ):
        return "viral_clip"
    if any(
        tok in low
        for tok in (
            "workflow", "automate", "automation", "product demo", "app demo",
            "screen recording", "dashboard", "saas", "plugin", "cursor",
            "claude code", "zapier", "1-click", "one-click", "demo",
        )
    ):
        return "product_demo"
    if any(
        tok in low
        for tok in (
            "ugc", "skincare", "serum", "unboxing", "switched to", "obsessed with",
            "honest review", "routine", "cleared my", "haul", "testimonial",
        )
    ):
        return "ugc"
    if any(
        tok in low
        for tok in (
            "mistake", "mistakes", "framework", "thesis", "truth about",
            "contrarian", "steps to", "lessons", "rules for", "founder",
        )
    ):
        return "talking_head"
    return "auto"


def _strip_social_noise(text: str) -> str:
    """Remove URLs, hashtags, and @mentions when estimating spoken word density."""
    if not text:
        return ""
    s = _URL_RE.sub(" ", text)
    s = _HASHTAG_OR_HANDLE_RE.sub(" ", s)
    return _WHITESPACE_RE.sub(" ", s).strip()


def _score_opening_claim_specificity(opening_text: str) -> tuple[float, list[str]]:
    """Score 0.0..1.0 opening hook specificity from concrete numbers, timeframes,
    first-person proof, and sharp contrast markers."""
    snippet = _WHITESPACE_RE.sub(" ", (opening_text or "")[:600]).strip()
    if not snippet:
        return 0.0, []

    score = 0.0
    signals: list[str] = []

    # 1. Concrete numbers (digits, currency, percents, multipliers, or number words)
    num_matches = _CONCRETE_NUM_RE.findall(snippet)
    low_tokens = set(re.findall(r"[a-z]+", snippet.lower()))
    if num_matches:
        has_currency_or_pct = any(ch in m for m in num_matches for ch in ("$", "€", "£", "%"))
        score += 0.28 if (len(num_matches) >= 2 or has_currency_or_pct) else 0.22
        signals.append("concrete_number")
    elif low_tokens & _NUMBER_WORDS:
        score += 0.16
        signals.append("concrete_number")

    # 2. Timeframes or structured steps (e.g. "in 3 days", "step 1", "in 30 seconds")
    tf_matches = _TIMEFRAME_STEP_RE.findall(snippet)
    if tf_matches:
        score += 0.26 if len(tf_matches) >= 2 else 0.20
        signals.append("timeframe_or_step")

    # 3. First-person proof / empirical results (e.g. "i tested", "cleared my", "saved")
    proof_matches = _FIRST_PERSON_PROOF_RE.findall(snippet)
    if proof_matches:
        score += 0.26 if len(proof_matches) >= 2 else 0.20
        signals.append("first_person_proof")

    # 4. Sharp contrast / pattern interrupt (e.g. "instead of", "stop", "vs")
    contrast_matches = _SHARP_CONTRAST_RE.findall(snippet)
    if contrast_matches:
        score += 0.24 if len(contrast_matches) >= 2 else 0.18
        signals.append("sharp_contrast")

    # Small hook-question bonus when paired with at least one concrete/contrast cue
    if "?" in snippet and score > 0.0:
        score += 0.04
        signals.append("hook_question")

    return round(min(1.0, max(0.0, score)), 3), signals


def extract_zero_compute_signals(
    item: dict,
    transcript_text: str = "",
    *,
    archetype: str | None = None,
) -> dict[str, Any]:
    """Zero-binary, zero-download fast signal extraction (< 1ms per item).

    Extracts spoken-hook pacing, opening claim specificity, and archetype-calibrated
    cut cadence priors strictly from metadata, captions/title, duration, and any
    provided transcript or timed subtitle cues. Never spawns subprocesses or network I/O.
    """
    safe_item = item if isinstance(item, dict) else {}
    extra = _parse_extra_dict(safe_item)

    duration_sec = _extract_duration_hint(safe_item)
    if duration_sec is None:
        duration_sec = _extract_duration_hint(extra)

    # 1. Resolve timed cues or plain transcript (priority: transcript_text arg -> extra/item subtitles -> item transcript)
    timed_segments: list[dict] = []
    plain_transcript = ""
    transcript_source = "none"

    if isinstance(transcript_text, str) and transcript_text.strip():
        timed_segments = _extract_timed_segments_strict(transcript_text)
        if timed_segments:
            transcript_source = "transcript_arg:timed"
        else:
            plain_transcript = _extract_plain_text_field(transcript_text)
            if plain_transcript:
                transcript_source = "transcript_arg:plain"

    if not timed_segments and not plain_transcript:
        subtitle_keys = ("subtitles", "captions", "automatic_captions", "cues", "vtt", "srt", "json3", "subtitle_text", "transcript")
        for container_name, container in (("extra", extra), ("item", safe_item)):
            for key in subtitle_keys:
                val = container.get(key)
                if not val:
                    continue
                segs = _extract_timed_segments_strict(val)
                if segs:
                    timed_segments = segs
                    transcript_source = f"{container_name}:{key}:timed"
                    break
            if timed_segments:
                break

        if not timed_segments:
            for container_name, container in (("item", safe_item), ("extra", extra)):
                for key in ("transcript", "subtitle_text", "subtitles", "captions"):
                    val = container.get(key)
                    if not val:
                        continue
                    txt = _extract_plain_text_field(val)
                    if txt:
                        plain_transcript = txt
                        transcript_source = f"{container_name}:{key}:plain"
                        break
                if plain_transcript:
                    break

    # Gather caption / title metadata
    caption_parts: list[str] = []
    for key in ("title", "caption", "text", "description"):
        val = safe_item.get(key)
        if isinstance(val, str) and val.strip():
            cleaned = _clean_caption_line(val)
            if cleaned and cleaned not in caption_parts:
                caption_parts.append(cleaned)
    caption_text = " ".join(caption_parts).strip()
    clean_caption = _strip_social_noise(caption_text)

    combined_for_arch = " ".join(
        part for part in (caption_text, plain_transcript[:400] if plain_transcript else "") if part
    )
    if timed_segments:
        combined_for_arch = " ".join(
            part for part in (caption_text, " ".join(s["text"] for s in timed_segments[:6])) if part
        )

    resolved_archetype = _resolve_archetype_for_signals(
        safe_item, extra, combined_for_arch, explicit_archetype=archetype
    )
    cut_cadence_prior = CUT_CADENCE_PRIORS.get(resolved_archetype, CUT_CADENCE_PRIORS["auto"])
    baseline_wpm = _ARCHETYPE_WPM_PRIORS.get(resolved_archetype, _ARCHETYPE_WPM_PRIORS["auto"])

    has_timed_cues = bool(timed_segments)
    has_transcript = bool(timed_segments or plain_transcript)
    speech_metrics = compute_speech_metrics(timed_segments, duration_s=duration_sec) if timed_segments else compute_speech_metrics([], duration_s=duration_sec)

    # 2. Compute hook_word_count_est & spoken_wpm_est
    hook_word_count_est = 0.0
    spoken_wpm_est = 0.0
    opening_text = ""

    if has_timed_cues:
        # Proportional word count inside [0.0, 3.0) so long cues spanning past 3s don't overcount
        hook_words = 0.0
        total_words = 0
        for seg in timed_segments:
            w = _count_words(seg["text"])
            total_words += w
            st = seg["start"]
            en = seg["end"]
            if st < 3.0 and w > 0:
                if en <= 3.0 or en <= st:
                    hook_words += float(w)
                else:
                    overlap = max(0.0, min(3.0, en) - st)
                    hook_words += float(w) * (overlap / (en - st))
        hook_word_count_est = round(hook_words, 1)

        first_start = timed_segments[0]["start"]
        last_end = max(s["end"] for s in timed_segments)
        cue_span = last_end - first_start if last_end > first_start else (duration_sec or 0.0)
        if cue_span <= 0.0 and duration_sec and duration_sec > 0.0:
            cue_span = duration_sec
        if total_words > 0 and cue_span > 0.0:
            spoken_wpm_est = round(min(400.0, (total_words / max(1.0, cue_span)) * 60.0), 1)

        opening_text = speech_metrics.get("hook_0_5s_text") or speech_metrics.get("hook_0_3s_text") or ""
        if caption_text and caption_text.lower() not in opening_text.lower():
            opening_text = f"{opening_text} {caption_text}".strip()

    elif plain_transcript:
        total_words = _count_words(plain_transcript)
        if total_words > 0:
            if duration_sec is not None and duration_sec > 0.0:
                spoken_wpm_est = round(min(400.0, (total_words / duration_sec) * 60.0), 1)
                hook_word_count_est = round(
                    min(float(total_words), (total_words / duration_sec) * min(3.0, duration_sec)),
                    1,
                )
            else:
                spoken_wpm_est = round(baseline_wpm, 1)
                hook_word_count_est = round(min(float(total_words), (baseline_wpm / 60.0) * 3.0), 1)

        # Opening ~35 words of transcript + caption/title for claim specificity
        first_words = " ".join(plain_transcript.split()[:35])
        opening_text = f"{first_words} {caption_text}".strip() if caption_text else first_words

    else:
        transcript_source = "caption_fallback" if clean_caption else "none"
        clean_words = _count_words(clean_caption)
        if clean_words > 0:
            if duration_sec is not None and duration_sec > 0.0 and clean_words >= 15:
                spoken_wpm_est = round(min(400.0, (clean_words / duration_sec) * 60.0), 1)
                hook_word_count_est = round(
                    min(float(clean_words), (clean_words / duration_sec) * min(3.0, duration_sec)),
                    1,
                )
            else:
                hook_word_count_est = round(min(float(clean_words), 10.0), 1)
                spoken_wpm_est = 0.0
        opening_text = caption_text

    # 3. Opening claim specificity (0.0..1.0)
    opening_claim_specificity, specificity_signals = _score_opening_claim_specificity(opening_text)

    measured_fields: list[str] = ["opening_claim_specificity"]
    estimated_fields: list[str] = ["cut_cadence_prior"]
    if has_timed_cues:
        measured_fields.extend(["hook_word_count_est", "spoken_wpm_est"])
    else:
        estimated_fields.extend(["hook_word_count_est", "spoken_wpm_est"])

    return {
        "status": "ok",
        "signal_mode": "zero_compute_metadata",
        "is_estimated": True,
        "archetype": resolved_archetype,
        "duration_sec": duration_sec,
        "has_transcript": has_transcript,
        "has_timed_cues": has_timed_cues,
        "transcript_source": transcript_source,
        "hook_word_count_est": hook_word_count_est,
        "spoken_wpm_est": spoken_wpm_est,
        "opening_claim_specificity": opening_claim_specificity,
        "specificity_signals": specificity_signals,
        "cut_cadence_prior": cut_cadence_prior,
        "expected_cut_interval_sec": round(60.0 / cut_cadence_prior, 2),
        "hook_text": opening_text[:400],
        "speech_metrics": speech_metrics,
        "measured_fields": measured_fields,
        "estimated_fields": estimated_fields,
    }


def _resolve_local_media_path(item: dict, video_path: str | os.PathLike[str] | None = None) -> str | None:
    """Return an existing local media file path, never an HTTP URL."""
    candidates: list[Any] = []
    if video_path is not None:
        candidates.append(video_path)
    if isinstance(item, dict):
        for key in ("local_video_path", "video_path", "media_path", "file_path"):
            if item.get(key):
                candidates.append(item.get(key))

    for cand in candidates:
        if not isinstance(cand, (str, os.PathLike)):
            continue
        p = os.fspath(cand).strip()
        if not p or _is_http_url(p):
            continue
        try:
            if os.path.isfile(p):
                return p
        except OSError:
            continue
    return None


def extract_scale_signals(
    item: dict,
    *,
    video_path: str | os.PathLike[str] | None = None,
    transcript_text: str = "",
    archetype: str | None = None,
    consumer_scale: bool = True,
    want_frames: bool = False,
    max_seconds: float = MAX_LOCAL_PROBE_SECONDS,
    timeout_s: float = MAX_PROBE_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Consumer-scale unified signal extractor.

    Always computes zero-compute metadata/transcript signals first (< 1ms).
    - When consumer_scale=True (default): NEVER downloads remote social URLs.
      If a local file exists on disk AND ffmpeg is installed, runs a fast
      <= 15s header probe with <= 8s timeout and tags signal_mode="local_ffmpeg_probe".
      If ffmpeg is missing or no local media exists, degrades cleanly with zero
      exceptions and signal_mode="zero_compute_metadata".
    """
    safe_item = item if isinstance(item, dict) else {}
    signals = extract_zero_compute_signals(
        safe_item,
        transcript_text=transcript_text,
        archetype=archetype,
    )
    signals["video_telemetry"] = None
    signals["probe_skipped_reason"] = None

    local_path = _resolve_local_media_path(safe_item, video_path=video_path)
    remote_url = str(safe_item.get("url") or "").strip() if isinstance(safe_item, dict) else ""

    probe_target: str | None = None
    if local_path:
        probe_target = local_path
    elif not consumer_scale and _is_http_url(remote_url):
        probe_target = remote_url
    else:
        signals["probe_skipped_reason"] = (
            "remote_url_consumer_scale" if _is_http_url(remote_url) else "no_local_media"
        )
        return signals

    if not _find_binary("ffmpeg"):
        signals["probe_skipped_reason"] = "ffmpeg_missing"
        return signals

    bounded_max_s = max(0.5, float(max_seconds))
    bounded_timeout = max(1.0, float(timeout_s))
    if consumer_scale:
        bounded_max_s = min(bounded_max_s, MAX_LOCAL_PROBE_SECONDS)
        bounded_timeout = min(bounded_timeout, MAX_PROBE_TIMEOUT_SEC)

    telemetry = extract_scale_video_telemetry(
        probe_target,
        duration_hint_s=signals.get("duration_sec"),
        max_seconds=bounded_max_s,
        want_frames=want_frames,
        consumer_scale=consumer_scale,
        timeout_s=bounded_timeout,
    )

    if telemetry.get("status") == "ok":
        signals["signal_mode"] = "local_ffmpeg_probe"
        signals["is_estimated"] = False
        signals["video_telemetry"] = telemetry
        signals["cuts_per_min"] = telemetry["cuts_per_min"]
        signals["cuts_0_3s"] = telemetry["cuts_0_3s"]
        signals["motion_0_3s"] = telemetry["motion_0_3s"]
        signals["hook_motion_ratio"] = telemetry["hook_motion_ratio"]
        signals["leading_silence_sec"] = telemetry["leading_silence_sec"]
        signals["silence_ratio"] = telemetry["silence_ratio"]
        if telemetry.get("duration_sec") is not None:
            signals["duration_sec"] = telemetry["duration_sec"]
        signals["measured_fields"] = list(
            dict.fromkeys(
                signals["measured_fields"]
                + ["cuts_per_min", "cuts_0_3s", "motion_0_3s", "leading_silence_sec", "silence_ratio"]
            )
        )
        signals["estimated_fields"] = [
            f for f in signals["estimated_fields"] if f != "cuts_per_min"
        ]
    else:
        signals["probe_skipped_reason"] = f"probe_{telemetry.get('status', 'unavailable')}"

    return signals


def extract_scale_signals_batch(
    items: list[dict],
    *,
    transcripts: dict[str, str] | None = None,
    archetype: str | None = None,
    consumer_scale: bool = True,
    want_frames: bool = False,
    max_workers: int = MAX_CONCURRENT_PROBES,
    max_seconds: float = MAX_LOCAL_PROBE_SECONDS,
    timeout_s: float = MAX_PROBE_TIMEOUT_SEC,
) -> list[dict[str, Any]]:
    """Batch consumer-scale signal extraction with strict worker bound <= MAX_CONCURRENT_PROBES.

    Never blocks on remote downloads when consumer_scale=True. Uses a synchronous
    zero-overhead loop when no local media probing is needed (or ffmpeg is absent),
    and bounds ThreadPoolExecutor concurrency to <= MAX_CONCURRENT_PROBES (3) otherwise.
    """
    if not items:
        return []

    t_map = transcripts if isinstance(transcripts, dict) else {}
    effective_workers = max(1, min(int(max_workers or 1), MAX_CONCURRENT_PROBES))

    def _run_one(item: dict) -> dict[str, Any]:
        safe_item = item if isinstance(item, dict) else {}
        item_id = str(safe_item.get("id") or safe_item.get("item_id") or "")
        tr_text = t_map.get(item_id, "") if item_id else ""
        return extract_scale_signals(
            safe_item,
            transcript_text=tr_text,
            archetype=archetype,
            consumer_scale=consumer_scale,
            want_frames=want_frames,
            max_seconds=max_seconds,
            timeout_s=timeout_s,
        )

    has_ffmpeg = bool(_find_binary("ffmpeg"))
    needs_pool = (
        has_ffmpeg
        and len(items) > 1
        and effective_workers > 1
        and any(
            _resolve_local_media_path(it if isinstance(it, dict) else {}) is not None
            or (not consumer_scale and isinstance(it, dict) and _is_http_url(it.get("url")))
            for it in items
        )
    )

    if not needs_pool:
        return [_run_one(it) for it in items]

    with concurrent.futures.ThreadPoolExecutor(max_workers=effective_workers) as pool:
        return list(pool.map(_run_one, items))


# ---------- 4. DB Persistence Helper ----------

def save_transcript_to_db(
    conn: sqlite3.Connection | None,
    item_id: str,
    transcript_res: dict | str | None,
) -> bool:
    """Upsert spoken transcript into existing `transcripts` table without altering schema.

    Inspects `PRAGMA table_info(transcripts)` to match exact columns
    (`item_id`, `text`, `fetched_at`). Returns True if persisted, False if skipped.
    """
    if conn is None or not isinstance(item_id, str) or not item_id.strip():
        return False

    text = ""
    if isinstance(transcript_res, str):
        text = _WHITESPACE_RE.sub(" ", transcript_res).strip()
    elif isinstance(transcript_res, dict):
        status = transcript_res.get("status")
        if status is not None and status != "ok":
            return False
        metrics = transcript_res.get("metrics")
        if isinstance(metrics, dict) and isinstance(metrics.get("full_text"), str):
            text = _WHITESPACE_RE.sub(" ", metrics["full_text"]).strip()
        if not text and isinstance(transcript_res.get("segments"), list):
            parts = [
                _WHITESPACE_RE.sub(" ", str(seg.get("text") or "")).strip()
                for seg in transcript_res["segments"]
                if isinstance(seg, dict) and seg.get("text")
            ]
            text = " ".join(p for p in parts if p)
        if not text and isinstance(transcript_res.get("text"), str):
            text = _WHITESPACE_RE.sub(" ", transcript_res["text"]).strip()

    if not text:
        return False

    try:
        cols_info = conn.execute("PRAGMA table_info(transcripts)").fetchall()
    except sqlite3.Error:
        return False

    if not cols_info:
        return False

    col_names = [row[1] for row in cols_info]
    if "item_id" not in col_names or "text" not in col_names:
        return False

    now_ts = int(time.time())
    insert_cols = ["item_id", "text"]
    insert_vals: list[Any] = [item_id.strip(), text]
    if "fetched_at" in col_names:
        insert_cols.append("fetched_at")
        insert_vals.append(now_ts)

    placeholders = ", ".join("?" for _ in insert_cols)
    col_sql = ", ".join(insert_cols)
    update_cols = [c for c in insert_cols if c != "item_id"]
    update_sql = ", ".join(f"{c}=excluded.{c}" for c in update_cols)

    try:
        conn.execute(
            f"INSERT INTO transcripts({col_sql}) VALUES ({placeholders}) "
            f"ON CONFLICT(item_id) DO UPDATE SET {update_sql}",
            tuple(insert_vals),
        )
        conn.commit()
        return True
    except sqlite3.Error:
        return False
