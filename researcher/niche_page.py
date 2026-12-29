"""Load the research files, keep only recent videos, and build the self-contained page (out/niche-research.html).

Pure standard library, no external scripts, styles or fonts, no LLM calls. The page has two separate jobs:
  - Film Format: what to film. Formats ranked by opportunity, with how crowded each one is.
  - Edit Style: how to edit footage that exists. Raw footage type in, copyable edit and its references out.
Recent Videos lists the evidence behind both. Markup, styles and script are in niche_ui.py.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from functools import lru_cache
import html as _html
import json
import os
import time
from typing import Any

from . import edit_styles, measure, niche_ui, recency, verticals
from .report import OUT

_ARCHETYPE_LABELS = {
    "ugc": "UGC",
    "talking_head": "Talking Head",
    "product_demo": "Product Demo",
    "viral_clip": "Viral Clip",
    "b_roll_edit": "B-Roll Edit",
}

_MODE_LABELS = {
    "single_creator_series": "Creator Series",
    "cross_creator_format": "Cross-Creator Niche",
    "both": "Series + Niche",
    "series_and_niche": "Series + Niche",
}


_SCRIPT_JSON_ENCODER = json.JSONEncoder(ensure_ascii=False)


def _safe_json_for_script(obj: Any) -> str:
    return (
        _SCRIPT_JSON_ENCODER.encode(obj)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2014", " - ")
    )


def _parse_epoch(val: Any) -> float | None:
    """Parse unix epoch seconds/ms or ISO date string into unix seconds."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        if v <= 0:
            return None
        return v / 1000.0 if v > 1e12 else v
    return _parse_epoch_text(str(val).strip())


@lru_cache(maxsize=4096)
def _parse_epoch_text(s: str) -> float | None:
    if not s:
        return None
    try:
        v = float(s)
        if v > 0:
            return v / 1000.0 if v > 1e12 else v
    except ValueError:
        pass
    try:
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _extract_clusters(formats_doc: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(formats_doc, dict):
        return []
    raw = formats_doc.get("formats")
    if not isinstance(raw, list):
        raw = formats_doc.get("clusters")
    if not isinstance(raw, list):
        return []
    return [c for c in raw if isinstance(c, dict)]


def _cluster_episodes(cluster: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("episodes", "videos", "examples", "references"):
        val = cluster.get(key)
        if isinstance(val, list):
            return [e for e in val if isinstance(e, dict)]
    return []


def _cluster_mode(cluster: dict[str, Any]) -> str:
    raw = str(cluster.get("mode") or cluster.get("repeatability_mode") or "single_creator_series").lower().strip()
    if raw in ("both", "series_and_niche", "hybrid"):
        return "both"
    if "cross" in raw or "niche" in raw:
        return "cross_creator_format"
    return "single_creator_series"


def _episode_views(ep: dict[str, Any]) -> float:
    nums = ep.get("numbers") if isinstance(ep.get("numbers"), dict) else {}
    v = ep.get("views")
    if v is None:
        v = nums.get("views")
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def _episode_age_days(ep: dict[str, Any], now_ts: float) -> float | None:
    nums = ep.get("numbers") if isinstance(ep.get("numbers"), dict) else {}
    raw_age = ep.get("age_days")
    if raw_age is None:
        raw_age = nums.get("age_days")
    if isinstance(raw_age, (int, float)) and raw_age >= 0:
        return float(raw_age)
    ts = _parse_epoch(ep.get("published_at") or ep.get("upload_date") or ep.get("published_date"))
    if ts is None:
        return None
    return max(0.0, (now_ts - ts) / 86400.0)


def summarize_formats(formats_doc: dict[str, Any] | None) -> dict[str, Any]:
    """Compute grounded summary stats across a formats/1 document."""
    clusters = _extract_clusters(formats_doc)
    now_ts = _parse_epoch(formats_doc.get("generated_at")) if isinstance(formats_doc, dict) else None
    if now_ts is None:
        now_ts = time.time()

    series_cnt = 0
    cross_cnt = 0
    both_cnt = 0
    total_episodes = 0
    scores: list[float] = []
    hit_rates: list[float] = []
    medians: list[float] = []
    newest_ages: list[float] = []
    archetype_counts: dict[str, int] = {k: 0 for k in _ARCHETYPE_LABELS}

    for c in clusters:
        mode = _cluster_mode(c)
        if mode == "both":
            both_cnt += 1
        elif mode == "cross_creator_format":
            cross_cnt += 1
        else:
            series_cnt += 1

        eps = _cluster_episodes(c)
        total_episodes += len(eps)
        cons = c.get("consistency") if isinstance(c.get("consistency"), dict) else {}

        raw_score = cons.get("score")
        if raw_score is None:
            raw_score = cons.get("consistency_score")
        if raw_score is None:
            raw_score = c.get("consistency_score")
        if isinstance(raw_score, (int, float)):
            sc = float(raw_score)
            if 0.0 < sc <= 1.0:
                sc *= 100.0
            scores.append(sc)

        raw_hr = cons.get("hit_rate")
        if raw_hr is None:
            raw_hr = cons.get("hit_rate_pct")
        if raw_hr is None:
            raw_hr = c.get("hit_rate")
        if isinstance(raw_hr, (int, float)):
            hr = float(raw_hr)
            if 0.0 <= hr <= 1.0:
                hr *= 100.0
            hit_rates.append(hr)
        elif eps:
            hits = sum(1 for e in eps if _episode_views(e) >= measure.BREAKOUT_MIN_VIEWS)
            hit_rates.append((hits / len(eps)) * 100.0)

        med = cons.get("median_views")
        if med is None:
            med = c.get("median_views")
        if isinstance(med, (int, float)) and med > 0:
            medians.append(float(med))
        elif eps:
            vs = sorted(v for e in eps if (v := _episode_views(e)) > 0)
            if vs:
                medians.append(vs[len(vs) // 2])

        age = cons.get("newest_age_days")
        if age is None:
            age = cons.get("latest_age_days")
        if age is None:
            age = c.get("newest_age_days")
        if isinstance(age, (int, float)) and age >= 0:
            newest_ages.append(float(age))
        else:
            ep_ages = [a for a in (_episode_age_days(e, now_ts) for e in eps) if a is not None]
            if ep_ages:
                newest_ages.append(min(ep_ages))

        arch = str(c.get("archetype") or c.get("content_type") or "").lower()
        if arch in archetype_counts:
            archetype_counts[arch] += 1

    medians.sort()
    max_age = recency.DEFAULT_MAX_AGE_DAYS
    if isinstance(formats_doc, dict) and isinstance(formats_doc.get("max_age_days"), (int, float)):
        max_age = int(formats_doc["max_age_days"])

    return {
        "format_count": len(clusters),
        "single_creator_series_count": series_cnt,
        "cross_creator_format_count": cross_cnt,
        "both_mode_count": both_cnt,
        "total_episodes": total_episodes,
        "avg_consistency_score": round(sum(scores) / len(scores), 1) if scores else None,
        "avg_hit_rate": round(sum(hit_rates) / len(hit_rates), 1) if hit_rates else None,
        "median_views": round(medians[len(medians) // 2]) if medians else None,
        "freshest_age_days": round(min(newest_ages), 1) if newest_ages else None,
        "max_age_days": max_age,
        "archetype_counts": archetype_counts,
    }


def load_formats_from_dir(out_dir: str = OUT) -> dict[str, Any] | None:
    """Load out/formats.json (or a valid formats/1 JSON file in out_dir) if present."""
    if not os.path.isdir(out_dir):
        return None
    direct = os.path.join(out_dir, "formats.json")
    if os.path.isfile(direct):
        try:
            with open(direct, encoding="utf8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get("schema") == "formats/1":
                doc = dict(data)
                doc["_source_file"] = "formats.json"
                return doc
        except Exception:
            pass

    best: dict[str, Any] | None = None
    best_len = -1
    for root, dirs, files in os.walk(out_dir):
        rel = os.path.relpath(root, out_dir)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth > 2:
            dirs[:] = []
            continue
        for fn in sorted(files):
            if not fn.endswith(".json"):
                continue
            path = os.path.join(root, fn)
            try:
                with open(path, encoding="utf8") as fh:
                    data = json.load(fh)
            except Exception:
                continue
            if not isinstance(data, dict) or data.get("schema") != "formats/1":
                continue
            clusters = _extract_clusters(data)
            if len(clusters) > best_len:
                best_len = len(clusters)
                doc = dict(data)
                doc["_source_file"] = os.path.relpath(path, out_dir)
                best = doc
    return best


def load_edit_styles_from_dir(out_dir: str = OUT) -> dict[str, Any] | None:
    """Load out/edit_styles.json (edit_styles/1) when it exists and is valid."""
    try:
        with open(os.path.join(out_dir, "edit_styles.json"), encoding="utf8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("schema") == "edit_styles/1" else None


def gate_recent(packs, formats_doc, edit_doc, now_ts: float, max_age_days: float | None = None):
    """Copies without any video that is undated or older than its window at now_ts, with ages counted at now_ts.

    The window is max_age_days, else the window each document names, else the default. It never passes the hard cap.

    Files keep the ages of the day they were written. This runs when the page is built or served, so an old file
    cannot put an old video on the page. A format or edit style with no video left is removed.
    """
    def window_of(doc):
        try:
            return recency.clamp_max_age(max_age_days if max_age_days is not None else doc.get("max_age_days"))
        except ValueError:
            return recency.DEFAULT_MAX_AGE_DAYS

    def keep(videos, limit):
        out = []
        for v in videos or []:
            ts = _parse_epoch(v.get("published_at") or v.get("upload_date") or v.get("published_date")) if isinstance(v, dict) else None
            age = recency.age_days(ts, now_ts)
            if age is None or age > limit or not ts <= now_ts:
                continue
            age = round(age, 1)
            fresh = {**v, "age_days": age}
            if isinstance(v.get("numbers"), dict) and "age_days" in v["numbers"]:
                fresh["numbers"] = {**v["numbers"], "age_days": age}
            out.append(fresh)
        return out

    out_packs = []
    for p in packs or []:
        refs = keep(p.get("references"), window_of(p))
        if refs:
            out_packs.append({**p, "references": refs})

    out_formats = formats_doc
    if isinstance(formats_doc, dict):
        clusters = []
        limit = window_of(formats_doc)
        for c in _extract_clusters(formats_doc):
            key = next((k for k in ("episodes", "videos", "examples", "references") if isinstance(c.get(k), list)), None)
            eps = keep(c.get(key), limit) if key else []
            if eps:
                clusters.append({**c, key: eps, "newest_age_days": min(e["age_days"] for e in eps)})
        out_formats = {k: v for k, v in formats_doc.items() if k != "clusters"} | {"formats": clusters}

    out_edit = edit_doc
    if isinstance(edit_doc, dict):
        refs = keep(edit_doc.get("references"), window_of(edit_doc))
        by_id = {r["id"]: r for r in refs}
        styles = []
        for s in edit_doc.get("styles") or []:
            ids = [i for i in s.get("reference_ids") or [] if i in by_id]
            if ids:
                creators = {str(by_id[i].get("author") or i).lower() for i in ids}
                styles.append({**s, "reference_ids": ids, "newest_age_days": min(by_id[i]["age_days"] for i in ids),
                               "creator_count": len(creators), "proven": len(creators) >= edit_styles.PROVEN_CREATORS})
        footage_types = list(edit_doc.get("footage_types") or [])
        if footage_types and all(isinstance(t.get("key"), str) for t in footage_types):
            counts = Counter(footage for r in refs if isinstance(footage := r.get("footage"), str))
            types = [{**t, "references": counts[t["key"]]} for t in footage_types]
        else:
            types = [{**t, "references": sum(r.get("footage") == t.get("key") for r in refs)} for t in footage_types]
        out_edit = {**edit_doc, "references": refs, "styles": styles, "footage_types": types}
    return out_packs, out_formats, out_edit


def load_workspace(out_dir: str = OUT, now_ts: float | None = None):
    """(packs, formats_doc, edit_doc) from out_dir, already gated to recent videos."""
    return gate_recent(load_packs_from_dir(out_dir), load_formats_from_dir(out_dir), load_edit_styles_from_dir(out_dir),
                       time.time() if now_ts is None else now_ts)


def summarize_packs(packs: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute grounded summary stats across loaded references/1 packs."""
    total_refs = 0
    breakouts = 0
    over_50k = 0
    over_100k = 0
    why_viral_count = 0
    excluded_total = 0
    archetype_counts: dict[str, int] = {k: 0 for k in _ARCHETYPE_LABELS}
    platforms: dict[str, int] = {}
    vtf_vals: list[float] = []
    fol_vals: list[int] = []

    for p in packs:
        if not isinstance(p, dict):
            continue
        rej = p.get("rejected") if isinstance(p.get("rejected"), dict) else {}
        for rk, rv in rej.items():
            if any(tok in str(rk).lower() for tok in ("skit", "montage", "excluded", "junk", "generic")):
                try:
                    excluded_total += int(rv)
                except (TypeError, ValueError):
                    pass
        for r in p.get("references") or []:
            if not isinstance(r, dict):
                continue
            total_refs += 1
            plat = str(r.get("platform") or "other").lower()
            platforms[plat] = platforms.get(plat, 0) + 1
            nums = r.get("numbers") if isinstance(r.get("numbers"), dict) else {}
            wv = r.get("why_viral") if isinstance(r.get("why_viral"), dict) else None
            aa = wv.get("archetype_analysis") if isinstance(wv, dict) and isinstance(wv.get("archetype_analysis"), dict) else {}
            views = nums.get("views")
            if isinstance(views, (int, float)):
                if views >= measure.BREAKOUT_MIN_VIEWS:
                    over_50k += 1
                if views >= measure.BREAKOUT_STRONG_VIEWS:
                    over_100k += 1
            if nums.get("small_creator_breakout"):
                breakouts += 1
            vtf = nums.get("views_to_followers")
            if isinstance(vtf, (int, float)) and vtf > 0:
                vtf_vals.append(float(vtf))
            fol = nums.get("author_followers")
            if isinstance(fol, (int, float)) and fol > 0:
                fol_vals.append(int(fol))
            if wv:
                why_viral_count += 1
            ct = str(r.get("content_type") or aa.get("archetype") or "").lower()
            if ct in archetype_counts:
                archetype_counts[ct] += 1

    vtf_vals.sort()
    fol_vals.sort()
    med_vtf = round(vtf_vals[len(vtf_vals) // 2], 1) if vtf_vals else None
    med_fol = fol_vals[len(fol_vals) // 2] if fol_vals else None

    return {
        "pack_count": len(packs),
        "total_references": total_refs,
        "over_50k_views": over_50k,
        "over_100k_views": over_100k,
        "small_creator_breakouts": breakouts,
        "median_vtf": med_vtf,
        "median_followers": med_fol,
        "why_viral_analyzed": why_viral_count,
        "excluded_filtered": excluded_total,
        "archetype_counts": archetype_counts,
        "platforms": platforms,
    }


def load_packs_from_dir(out_dir: str = OUT) -> list[dict[str, Any]]:
    """Scan out_dir (including 1-level subdirs) for valid references/1 JSON packs."""
    packs: list[dict[str, Any]] = []
    if not os.path.isdir(out_dir):
        return packs
    seen: set[str] = set()
    candidates: list[str] = []
    for root, dirs, files in os.walk(out_dir):
        rel = os.path.relpath(root, out_dir)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth > 2:
            dirs[:] = []
            continue
        for fn in sorted(files):
            if fn.endswith(".json"):
                candidates.append(os.path.join(root, fn))
    for path in candidates:
        try:
            with open(path, encoding="utf8") as fh:
                data = json.load(fh)
        except Exception:
            continue
        if not isinstance(data, dict) or data.get("schema") != "references/1":
            continue
        refs = data.get("references") or []
        if not refs:
            continue
        rel_name = os.path.relpath(path, out_dir)
        key = f"{data.get('niche')}|{len(refs)}|{refs[0].get('id')}"
        if key in seen:
            continue
        seen.add(key)
        pack = dict(data)
        pack["_source_file"] = rel_name
        packs.append(pack)
    packs.sort(
        key=lambda p: (
            -sum(1 for r in (p.get("references") or []) if isinstance(r.get("numbers"), dict) and r["numbers"].get("small_creator_breakout")),
            -sum(1 for r in (p.get("references") or []) if isinstance(r.get("numbers"), dict) and (r["numbers"].get("views") or 0) >= measure.BREAKOUT_MIN_VIEWS),
            -len(p.get("references") or []),
            str(p.get("niche") or ""),
        )
    )
    return packs



WINDOWS_SCHEMA = "windows/1"


def load_windows(out_dir: str = OUT, now_ts: float | None = None) -> dict[int, dict[str, Any]]:
    """{days: {"formats_doc", "edit_doc", "videos"}} for each age preset, gated to that preset at now_ts."""
    try:
        with open(os.path.join(out_dir, "windows.json"), encoding="utf8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("schema") != WINDOWS_SCHEMA or not isinstance(data.get("windows"), dict):
        return {}
    t = time.time() if now_ts is None else now_ts
    out: dict[int, dict[str, Any]] = {}
    for days in recency.AGE_PRESETS:
        w = data["windows"].get(str(days))
        if isinstance(w, dict):
            packs, fdoc, edoc = gate_recent([w["videos"]] if w.get("videos") else [], w.get("formats"), w.get("edit_styles"), t, days)
            out[days] = {"formats_doc": fdoc, "edit_doc": edoc, "videos": packs}
    return out


def build_niche_html(
    packs: list[dict[str, Any]],
    *,
    formats_doc: dict[str, Any] | None = None,
    edit_doc: dict[str, Any] | None = None,
    windows: dict[int, dict[str, Any]] | None = None,
    hot_now: bool = False,
    title: str = "Organic Content Researcher | Film Formats and Edit Styles",
    benchmark_meta: dict[str, Any] | None = None,
) -> str:
    """The self-contained research page: Film Format, Edit Style and Recent Videos.

    `hot_now` shows the link to the Hot now page. Pass True only when that page exists.
    `windows` holds the results measured on each age preset. Without it, the page filters the given documents by age.
    """
    generated = _parse_epoch(formats_doc.get("generated_at")) if isinstance(formats_doc, dict) else None
    default = recency.DEFAULT_MAX_AGE_DAYS
    measured = (windows or {}).get(default) or {}
    shown = {default: {"formats": _extract_clusters(_default_doc(formats_doc, measured.get("formats_doc"))),
                       "edit": _edit_payload(_default_doc(edit_doc, measured.get("edit_doc")))}}
    videos: dict[str, dict[str, Any]] = {}
    for days, w in (windows or {}).items():
        if days != default:
            shown[days] = {"formats": _extract_clusters(w.get("formats_doc")), "edit": _edit_payload(w.get("edit_doc"))}
        for p in w.get("videos") or []:
            for ref in p.get("references") or []:
                videos[str(ref.get("id"))] = ref
    for p in packs or []:
        for ref in p.get("references") or []:
            if isinstance(ref, dict):
                videos[str(ref.get("id"))] = ref
    payload = {
        "windows": shown, "videos": list(videos.values()), "default_days": default, "presets": list(recency.AGE_PRESETS),
        "archetype_labels": _ARCHETYPE_LABELS, "mode_labels": _MODE_LABELS,
        "topics": {k: verticals.label(k) for k in (*verticals.VERTICALS, verticals.GENERAL)},
        "footage": {k: v["label"] for k, v in edit_styles.FOOTAGE_TYPES.items()},
        "footage_hints": {k: v["hint"] for k, v in edit_styles.FOOTAGE_TYPES.items()},
        "related": {k: list(v) for k, v in edit_styles.RELATED.items()},
        "observed": {d: ((w.get("formats_doc") or {}).get("observed_days")) for d, w in (windows or {}).items()},
        "hot_now": bool(hot_now), "benchmark": benchmark_meta or {}, "generated_ts": int(generated or time.time()),
    }
    escaped_title = _html.escape(title.replace("\u2014", "|"))
    head, tail = _page_shell(escaped_title, niche_ui.PAGE, niche_ui.CSS, niche_ui.JS)
    return "".join((head, _safe_json_for_script(payload), tail))


@lru_cache(maxsize=8)
def _page_shell(escaped_title: str, template: str, css: str, script: str) -> tuple[str, str]:
    page = template.replace("__TITLE__", escaped_title).replace("__CSS__", css)
    head, tail = page.split("__DATA__")
    return head, tail.replace("__JS__", script)


def _default_doc(given: Any, measured: Any) -> dict[str, Any] | None:
    """The document for the default age button: the measured one, unless the given one covers the same days and is newer."""
    if not isinstance(measured, dict):
        return given
    if not isinstance(given, dict) or given.get("max_age_days", recency.DEFAULT_MAX_AGE_DAYS) != recency.DEFAULT_MAX_AGE_DAYS:
        return measured
    return given if (_parse_epoch(given.get("generated_at")) or 0) >= (_parse_epoch(measured.get("generated_at")) or 0) else measured


def _edit_payload(edit_doc: dict[str, Any] | None) -> dict[str, Any]:
    doc = edit_doc if isinstance(edit_doc, dict) else {}
    return {k: doc.get(k) or [] for k in ("styles", "references", "footage_types")}


def write_niche_page(
    packs: list[dict[str, Any]],
    out_path: str | None = None,
    *,
    formats_doc: dict[str, Any] | None = None,
    edit_doc: dict[str, Any] | None = None,
    windows: dict[int, dict[str, Any]] | None = None,
    title: str | None = None,
    benchmark_meta: dict[str, Any] | None = None,
) -> str:
    """Write out/niche-research.html atomically and return its path."""
    target = out_path or os.path.join(OUT, "niche-research.html")
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    kwargs: dict[str, Any] = {"formats_doc": formats_doc, "edit_doc": edit_doc, "windows": windows, "benchmark_meta": benchmark_meta,
                              "hot_now": os.path.isfile(os.path.join(os.path.dirname(target) or ".", "hot-now.html"))}
    if title is not None:
        kwargs["title"] = title
    html = build_niche_html(packs, **kwargs)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf8") as fh:
        fh.write(html)
    os.replace(tmp, target)
    return target
