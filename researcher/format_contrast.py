"""Same-account contrast: a creator's outlier posts against their own ordinary posts.

Based on Launchpoint's working paper "Reverse Engineering Content Formats from Public Evidence"
(Dec 2026, not peer reviewed). Rules: docs/INVARIANTS.md CT1 to CT7. Evidence so far:
docs/launchpoint-paper-analysis.md section 5. The live benchmark did not show that this
predicts outliers better than no guide, so nothing in the product ranks or labels with it.

`python3 -m researcher contrast` lists matched pairs only. The teardown, comparison, spec and
critique functions are a library used by benchmarks/. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from typing import Any

from . import db as D

SCHEMA_VERSION = "format_contrast/1"
LAYERS = ("hook", "promise", "sequence", "proof", "turn", "response")

# Observable binary SEEN features coded blinded to views/account names.
LLM_FEATURES = (
    "hook_visual_or_artifact_first",
    "hook_explicit_question",
    "hook_bold_claim_or_number",
    "hook_onscreen_text",
    "promise_explicit_early",
    "sequence_numbered_or_stepwise",
    "proof_visual_demo_or_screen",
    "proof_concrete_number_or_source",
    "turn_clear_reversal_or_reveal",
    "response_direct_cta",
    "face_on_camera",
)
META_FEATURES = (
    "short_under_35s",
    "caption_has_question",
    "caption_has_number",
)
ALL_FEATURES = LLM_FEATURES + META_FEATURES

_NUM_RE = re.compile(r"\b\d+(?:[.,]\d+)?(?:\s?(?:%|k|m|x|s|sec|min|hr|days?|dollars?|\$))?\b", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


def _clean_text(val: Any, limit: int = 260) -> str:
    s = _WS_RE.sub(" ", str(val or "")).strip()
    return s[:limit]


def _parse_ts(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        v = float(val)
        if v <= 0:
            return None
        return v / 1000.0 if v > 1e12 else v
    s = str(val).strip()
    if not s:
        return None
    try:
        v = float(s)
        return v / 1000.0 if v > 1e12 else v
    except ValueError:
        pass
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def _date_gap_days(a: float | None, b: float) -> float:
    """Days between two posts. An unknown date counts as a year apart, never as a perfect match."""
    return 365.0 if a is None else abs(a - b) / 86400.0


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> float:
    """Exact two-sided Fisher's exact test p-value for a 2x2 contingency table:
        [[a, b],   # outliers: [yes, no]
         [c, d]]   # ordinary: [yes, no]
    Pure Python stdlib using math.comb (zero external dependencies).
    """
    for v in (a, b, c, d):
        if v < 0:
            raise ValueError("Contingency table cells must be non-negative integers")
    r1 = a + b
    r2 = c + d
    c1 = a + c
    n = r1 + r2
    if n == 0 or r1 == 0 or r2 == 0 or c1 == 0 or c1 == n:
        return 1.0

    denom = math.comb(n, c1)

    def _prob(x: int) -> float:
        return (math.comb(r1, x) * math.comb(r2, c1 - x)) / denom

    p_obs = _prob(a)
    lo = max(0, c1 - r2)
    hi = min(r1, c1)
    # Include all tables with probability <= p_obs (with tiny float tolerance).
    cutoff = p_obs * (1.0 + 1e-12)
    total = sum(_prob(x) for x in range(lo, hi + 1) if _prob(x) <= cutoff)
    return min(1.0, max(0.0, total))


def benjamini_hochberg(p_values: list[float]) -> list[float]:
    """Benjamini-Hochberg step-up FDR-adjusted q-values preserving input order."""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda kv: kv[1])
    q_sorted = [0.0] * m
    running_min = 1.0
    for rank in range(m, 0, -1):
        _, p = indexed[rank - 1]
        val = min(running_min, (p * m) / rank)
        running_min = min(1.0, max(0.0, val))
        q_sorted[rank - 1] = running_min
    out = [0.0] * m
    for pos, (orig_idx, _) in enumerate(indexed):
        out[orig_idx] = q_sorted[pos]
    return out


def odds_ratio_haldane(a: int, b: int, c: int, d: int) -> float:
    """Odds ratio with Haldane-Anscombe 0.5 continuity correction when any cell is zero."""
    if 0 in (a, b, c, d):
        return ((a + 0.5) * (d + 0.5)) / ((b + 0.5) * (c + 0.5))
    return (a * d) / (b * c)


def select_matched_cohorts(
    items: list[dict[str, Any]],
    *,
    outlier_mult: float = 5.0,
    min_posts_per_account: int = 6,
    max_pairs_per_account: int = 10,
    ordinary_band: tuple[float, float] = (0.4, 1.8),
) -> dict[str, Any]:
    """Select balanced same-account outlier vs. ordinary control pairs.

    For each (platform, author) with >= min_posts_per_account valid items:
      - Computes creator median views across all their posts.
      - Outliers: posts with views >= outlier_mult * median.
      - Ordinary controls: posts inside ordinary_band only, chosen by closeness to the
        median and to the outlier's publish date.
      - Pairs exactly k = min(len(outliers), len(ordinary), max_pairs_per_account)
        per creator so both cohorts have identical creator & platform composition.
    """
    by_acct: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        author = str(it.get("author") or "").strip()
        views = it.get("views")
        if not author or views is None:
            continue
        try:
            v = float(views)
        except (TypeError, ValueError):
            continue
        if v <= 0:
            continue
        plat = str(it.get("platform") or "unknown").lower().strip()
        row = dict(it)
        row["views"] = round(v)
        row["_ts"] = _parse_ts(it.get("published_at"))
        by_acct[(plat, author.lower())].append(row)

    outliers_all: list[dict[str, Any]] = []
    ordinary_all: list[dict[str, Any]] = []
    pairs: list[dict[str, Any]] = []
    account_summaries: list[dict[str, Any]] = []

    for (plat, author_key), posts in sorted(by_acct.items()):
        if len(posts) < min_posts_per_account:
            continue
        med = float(statistics.median(p["views"] for p in posts))
        if med <= 0:
            continue
        out_cands = [p for p in posts if p["views"] >= outlier_mult * med]
        if not out_cands:
            continue
        out_cands.sort(key=lambda p: (-p["views"], str(p.get("id") or "")))
        out_ids = {p.get("id") for p in out_cands}

        # Only posts near the median are controls. A 4x post is not "ordinary", so a creator with
        # too few near-median posts gives fewer pairs.
        lo_m, hi_m = ordinary_band
        ord_in_band = [p for p in posts if p.get("id") not in out_ids and p["views"] < outlier_mult * med and lo_m * med <= p["views"] <= hi_m * med]

        def _ord_key(p: dict[str, Any], _med: float = med) -> tuple[float, str]:
            return (abs(math.log(max(p["views"], 1) / _med)), str(p.get("id") or ""))

        ord_cands = sorted(ord_in_band, key=_ord_key)
        k = min(len(out_cands), len(ord_cands), max_pairs_per_account)
        if k <= 0:
            continue

        chosen_out = out_cands[:k]
        # Match each outlier to the closest-date available ordinary control
        remaining_ord = list(ord_cands)
        chosen_ord: list[dict[str, Any]] = []
        for o in chosen_out:
            o_ts = o.get("_ts")
            if o_ts is not None:
                best_idx = min(
                    range(len(remaining_ord)),
                    key=lambda idx: (
                        abs(math.log(max(remaining_ord[idx]["views"], 1) / med)) * 0.6
                        + _date_gap_days(remaining_ord[idx].get("_ts"), o_ts) / 30.0 * 0.4
                    ),
                )
            else:
                best_idx = 0
            c = remaining_ord.pop(best_idx)
            o_clean = {kk: vv for kk, vv in o.items() if kk != "_ts"}
            c_clean = {kk: vv for kk, vv in c.items() if kk != "_ts"}
            o_clean["account_median_views"] = round(med, 1)
            o_clean["views_vs_median"] = round(o_clean["views"] / med, 2)
            o_clean["cohort"] = "outlier"
            c_clean["account_median_views"] = round(med, 1)
            c_clean["views_vs_median"] = round(c_clean["views"] / med, 2)
            c_clean["cohort"] = "ordinary"
            outliers_all.append(o_clean)
            ordinary_all.append(c_clean)
            chosen_ord.append(c_clean)
            pairs.append({
                "platform": plat,
                "author": o_clean.get("author") or author_key,
                "account_median_views": round(med, 1),
                "outlier": o_clean,
                "ordinary": c_clean,
            })

        account_summaries.append({
            "platform": plat,
            "author": chosen_out[0].get("author") or author_key,
            "total_posts": len(posts),
            "median_views": round(med, 1),
            "paired_count": k,
            "outlier_min_mult": round(min(p["views"] / med for p in chosen_out), 2),
            "outlier_max_mult": round(max(p["views"] / med for p in chosen_out), 2),
        })

    return {
        "schema": SCHEMA_VERSION,
        "outlier_mult": outlier_mult,
        "accounts_matched": len(account_summaries),
        "pairs_count": len(pairs),
        "outliers": outliers_all,
        "ordinary": ordinary_all,
        "pairs": pairs,
        "accounts": account_summaries,
    }


def _video_blind_record(idx: int, item: dict[str, Any]) -> str:
    """Blinded text representation of one video (NO views, NO likes, NO account name)."""
    title = _clean_text(item.get("title"), 160)
    text = _clean_text(item.get("text"), 240)
    dur = item.get("duration")
    dur_s = f"{round(float(dur))}s" if dur else "unknown"
    reading = item.get("reading") if isinstance(item.get("reading"), dict) else {}
    fmt = reading.get("format") if isinstance(reading.get("format"), dict) else {}
    parts = [f"v={idx}", f"platform={item.get('platform') or 'unknown'}", f"duration={dur_s}"]
    if title:
        parts.append(f"title={title}")
    if text and text.lower() != title.lower():
        parts.append(f"caption={text}")
    if reading.get("visual"):
        parts.append(f"visual={_clean_text(reading['visual'], 80)}")
    if reading.get("hook_quote"):
        parts.append(f"hook_quote={_clean_text(reading['hook_quote'], 120)}")
    if reading.get("onscreen_text"):
        ost = "; ".join(_clean_text(x, 60) for x in (reading.get("onscreen_text") or [])[:3] if x)
        if ost:
            parts.append(f"onscreen_text={ost}")
    if reading.get("what_happens"):
        parts.append(f"what_happens={_clean_text(reading['what_happens'], 180)}")
    if fmt.get("beats"):
        beats = " -> ".join(_clean_text(b, 70) for b in (fmt.get("beats") or [])[:5] if b)
        if beats:
            parts.append(f"beats={beats}")
    if fmt.get("payoff"):
        parts.append(f"payoff={_clean_text(fmt['payoff'], 120)}")
    return " | ".join(parts)


TEARDOWN_PROMPT_TEMPLATE = """You reverse-engineer short-form video formats strictly from observable evidence (no views or account names are given).

For EACH video below, break it into 6 layers:
1. hook: exact opening words / first-frame visual
2. promise: explicit statement or visual of what the viewer will get
3. sequence: ordered steps/beats shown
4. proof: concrete demo, screen, number, comparison, or source backing the claim
5. turn: moment where the viewer's understanding shifts, reverses, or resolves
6. response: exact viewer call-to-action (or none_found)

STRICT RULES:
- Tag every layer with status "seen" ONLY when directly observable in the provided evidence.
- If a layer is NOT directly observable, set status to "none_found", seen to "none found", and inferred to "". NEVER guess or invent missing layers.
- Keep "seen" strictly factual (what another person can verify). Put any explanation of why it might work ONLY in "inferred".
- Code each boolean feature in "features" as true ONLY if directly SEEN in the evidence, else false:
  {feature_list}

Reply with ONE valid JSON array and nothing else (one object per video, matching v):
[{{"v": 1, "layers": {{"hook": {{"status": "seen"|"none_found", "seen": "...", "inferred": "..."}}, "promise": ..., "sequence": ..., "proof": ..., "turn": ..., "response": ...}}, "features": {{{feature_schema}}}}}]

VIDEOS:
{videos}"""


def teardown_prompt(items: list[dict[str, Any]]) -> str:
    """Build a blinded, batched Launchpoint 6-layer teardown prompt."""
    lines = [_video_blind_record(i + 1, it) for i, it in enumerate(items)]
    feat_schema = ", ".join(f'"{k}": true|false' for k in LLM_FEATURES)
    return TEARDOWN_PROMPT_TEMPLATE.format(
        feature_list=", ".join(LLM_FEATURES),
        feature_schema=feat_schema,
        videos="\n".join(lines),
    )


def _deterministic_meta_features(item: dict[str, Any]) -> dict[str, bool]:
    dur = item.get("duration")
    try:
        dur_f = float(dur) if dur is not None else None
    except (TypeError, ValueError):
        dur_f = None
    txt = f"{item.get('title') or ''} {item.get('text') or ''}".strip()
    return {
        "short_under_35s": bool(dur_f is not None and 0 < dur_f <= 35.0),
        "caption_has_question": "?" in txt,
        "caption_has_number": bool(_NUM_RE.search(txt)),
    }


def _extract_json_array(raw: str) -> list[dict[str, Any]]:
    s = (raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.DOTALL).strip()
    try:
        parsed = json.loads(s)
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            return [x for x in parsed["items"] if isinstance(x, dict)]
    except ValueError:
        pass
    lo, hi = s.find("["), s.rfind("]")
    if lo != -1 and hi > lo:
        try:
            parsed = json.loads(s[lo : hi + 1])
            if isinstance(parsed, list):
                return [x for x in parsed if isinstance(x, dict)]
        except ValueError:
            pass
    return []


def parse_six_layer(raw_reply: str, items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Parse and strictly validate batched 6-layer teardowns keyed by item id."""
    arr = _extract_json_array(raw_reply)
    by_v: dict[int, dict[str, Any]] = {}
    for pos, obj in enumerate(arr):
        v = obj.get("v")
        try:
            v_int = int(v) if v is not None else pos + 1
        except (TypeError, ValueError):
            v_int = pos + 1
        by_v[v_int] = obj

    out: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(items, 1):
        iid = str(item.get("id") or f"item_{idx}")
        raw_obj = by_v.get(idx) or {}
        raw_layers = raw_obj.get("layers") if isinstance(raw_obj.get("layers"), dict) else {}
        layers: dict[str, dict[str, str]] = {}
        seen_count = 0
        for layer in LAYERS:
            entry = raw_layers.get(layer) if isinstance(raw_layers.get(layer), dict) else {}
            seen_txt = _clean_text(entry.get("seen"), 280)
            inferred_txt = _clean_text(entry.get("inferred"), 220)
            status = str(entry.get("status") or "").strip().lower()
            is_missing = (
                status == "none_found"
                or not seen_txt
                or seen_txt.lower() in ("none", "none found", "n/a", "null", "unknown")
            )
            if is_missing:
                layers[layer] = {"status": "none_found", "seen": "none found", "inferred": ""}
            else:
                layers[layer] = {"status": "seen", "seen": seen_txt, "inferred": inferred_txt}
                seen_count += 1

        raw_feats = raw_obj.get("features") if isinstance(raw_obj.get("features"), dict) else {}
        feats = {k: raw_feats.get(k) is True for k in LLM_FEATURES}
        feats.update(_deterministic_meta_features(item))
        out[iid] = {
            "id": iid,
            "layers": layers,
            "seen_layers_count": seen_count,
            "features": feats,
            "parsed_ok": idx in by_v,
        }
    return out


def compare_cohorts(
    outlier_teardowns: list[dict[str, Any]],
    ordinary_teardowns: list[dict[str, Any]],
    *,
    fdr_alpha: float = 0.15,
) -> dict[str, Any]:
    """Compare observable SEEN features between matched outlier and ordinary teardowns.

    Computes exact two-sided Fisher p-values, BH-FDR q-values, Haldane odds ratios,
    percentage-point lift, and epistemic classifications (FIXED / AVOID / FALSE_LEAD / UNKNOWN).

    FIXED and AVOID need q <= fdr_alpha. A raw p-value alone never earns a label. Teardowns the
    model did not return (parsed_ok is False) are left out: they are missing data, not "no".
    These are associations on public views, not causes.
    """
    outlier_teardowns = [t for t in outlier_teardowns if t.get("parsed_ok") is not False]
    ordinary_teardowns = [t for t in ordinary_teardowns if t.get("parsed_ok") is not False]
    n_out = len(outlier_teardowns)
    n_ord = len(ordinary_teardowns)
    if n_out == 0 or n_ord == 0:
        return {
            "schema": SCHEMA_VERSION,
            "n_outliers": n_out,
            "n_ordinary": n_ord,
            "features": [],
            "layer_presence": {},
            "summary": {"fixed": 0, "avoid": 0, "false_leads": 0, "unknown": len(ALL_FEATURES)},
        }

    rows: list[dict[str, Any]] = []
    for feat in ALL_FEATURES:
        a = sum(1 for t in outlier_teardowns if (t.get("features") or {}).get(feat))
        b = n_out - a
        c = sum(1 for t in ordinary_teardowns if (t.get("features") or {}).get(feat))
        d = n_ord - c
        out_rate = a / n_out
        ord_rate = c / n_ord
        lift = out_rate - ord_rate
        p = fisher_exact_two_sided(a, b, c, d)
        or_val = odds_ratio_haldane(a, b, c, d)
        rows.append({
            "feature": feat,
            "outliers_yes": a,
            "outliers_n": n_out,
            "outliers_rate": round(out_rate, 4),
            "ordinary_yes": c,
            "ordinary_n": n_ord,
            "ordinary_rate": round(ord_rate, 4),
            "lift_pp": round(lift * 100.0, 1),
            "odds_ratio": round(or_val, 2),
            "fisher_p": p,
        })

    q_vals = benjamini_hochberg([r["fisher_p"] for r in rows])
    counts = {"fixed": 0, "avoid": 0, "false_leads": 0, "unknown": 0}
    for r, q in zip(rows, q_vals):
        r["fdr_q"] = q
        lift = r["outliers_yes"] / n_out - r["ordinary_yes"] / n_ord
        significant = q <= fdr_alpha
        if significant and lift > 0:
            r["epistemic_label"] = "FIXED"
            counts["fixed"] += 1
        elif significant and lift < 0:
            r["epistemic_label"] = "AVOID"
            counts["avoid"] += 1
        elif r["outliers_rate"] >= 0.50 and r["fisher_p"] > 0.25:
            # Classic Geddes selection-bias trap: common in winners AND equally common in ordinary posts.
            r["epistemic_label"] = "FALSE_LEAD"
            counts["false_leads"] += 1
        else:
            r["epistemic_label"] = "UNKNOWN"
            counts["unknown"] += 1

    rows.sort(key=lambda r: (r["fisher_p"], -abs(r["lift_pp"]), r["feature"]))

    # Audit SEEN vs none_found layer discipline across both groups
    layer_presence: dict[str, dict[str, float]] = {}
    for layer in LAYERS:
        o_seen = sum(1 for t in outlier_teardowns if ((t.get("layers") or {}).get(layer) or {}).get("status") == "seen")
        c_seen = sum(1 for t in ordinary_teardowns if ((t.get("layers") or {}).get(layer) or {}).get("status") == "seen")
        layer_presence[layer] = {
            "outliers_seen_rate": round(o_seen / n_out, 3),
            "ordinary_seen_rate": round(c_seen / n_ord, 3),
            "none_found_rate": round(1.0 - (o_seen + c_seen) / (n_out + n_ord), 3),
        }

    return {
        "schema": SCHEMA_VERSION,
        "n_outliers": n_out,
        "n_ordinary": n_ord,
        "fdr_alpha": fdr_alpha,
        "features": rows,
        "layer_presence": layer_presence,
        "summary": counts,
    }


def build_format_spec(
    contrast: dict[str, Any],
    outlier_teardowns: list[dict[str, Any]],
    ordinary_teardowns: list[dict[str, Any]],
    *,
    name: str = "Matched Format Specification",
) -> dict[str, Any]:
    """Build a deterministic FIXED / VARIABLE / UNKNOWN format specification with post citations (Prompt A.3)."""
    fixed, avoid, variable_false_leads, unknown = [], [], [], []
    for r in contrast.get("features") or []:
        feat = r["feature"]
        cites = [t["id"] for t in outlier_teardowns if (t.get("features") or {}).get(feat)][:4]
        entry = {
            "feature": feat,
            "outliers": f"{r['outliers_yes']}/{r['outliers_n']}",
            "ordinary": f"{r['ordinary_yes']}/{r['ordinary_n']}",
            "lift_pp": r["lift_pp"],
            "fisher_p": r["fisher_p"],
            "fdr_q": r["fdr_q"],
            "citations": cites,
        }
        lbl = r["epistemic_label"]
        if lbl == "FIXED":
            entry["rule"] = f"FIXED: Keep `{feat}` ({entry['outliers']} outliers vs {entry['ordinary']} ordinary, p={r['fisher_p']:.3g}, q={r['fdr_q']:.3g})."
            fixed.append(entry)
        elif lbl == "AVOID":
            entry["rule"] = f"FIXED (AVOID): Avoid `{feat}` ({entry['outliers']} outliers vs {entry['ordinary']} ordinary, p={r['fisher_p']:.3g}, q={r['fdr_q']:.3g})."
            avoid.append(entry)
        elif lbl == "FALSE_LEAD":
            entry["rule"] = f"VARIABLE (FALSE LEAD): Do not treat `{feat}` as a viral driver; common in both groups ({entry['outliers']} vs {entry['ordinary']}, p={r['fisher_p']:.3g})."
            variable_false_leads.append(entry)
        else:
            entry["rule"] = f"UNKNOWN: Insufficient separation for `{feat}` ({entry['outliers']} vs {entry['ordinary']}, p={r['fisher_p']:.3g}). Treat as hypothesis."
            unknown.append(entry)

    return {
        "schema": SCHEMA_VERSION,
        "name": name,
        "sample": {"n_outliers": contrast.get("n_outliers", 0), "n_ordinary": contrast.get("n_ordinary", 0)},
        "FIXED": fixed,
        "AVOID": avoid,
        "VARIABLE": variable_false_leads,
        "UNKNOWN": unknown,
    }


def critique_draft_prompt(spec: dict[str, Any], draft_text: str, original_excerpts: list[str]) -> str:
    """Build Launchpoint Prompt A.4 adversarial draft critique prompt (no rewriting)."""
    fixed_lines = "\n".join(f"- {x['rule']}" for x in (spec.get("FIXED") or [])) or "- (none statistically separated)"
    avoid_lines = "\n".join(f"- {x['rule']}" for x in (spec.get("AVOID") or [])) or "- (none)"
    var_lines = "\n".join(f"- {x['rule']}" for x in (spec.get("VARIABLE") or [])[:5]) or "- (none)"
    orig_lines = "\n".join(f"- {_clean_text(x, 180)}" for x in original_excerpts[:6])
    return (
        "Act as an adversarial editor reviewing a reconstructed short-video draft against a format spec and original posts.\n"
        "Do NOT rewrite the draft. Return strict JSON with keys:\n"
        '{"unsupported_claims": [...], "too_close_to_originals": [...], "confusion_points": [...], '
        '"missing_fixed_constraints": [...], "weakest_layer": "hook|promise|sequence|proof|turn|response", "weakest_layer_reason": "..."}\n\n'
        f"FIXED CONSTRAINTS:\n{fixed_lines}\n\nAVOID:\n{avoid_lines}\n\nFALSE LEADS (VARIABLE):\n{var_lines}\n\n"
        f"ORIGINAL EXCERPTS (must not copy wording/identity):\n{orig_lines}\n\n"
        f"DRAFT TO CRITIQUE:\n{_clean_text(draft_text, 1500)}"
    )


def load_items_from_sqlite(db_path: str) -> list[dict[str, Any]]:
    """Single-query load of items + the highest view count stored for each + optional format_readings from SQLite."""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        has_readings = "format_readings" in tables
        sql = """
            SELECT i.id, i.platform, i.url, i.title, i.text, i.author,
                   i.author_followers, i.published_at, i.duration,
                   MAX(s.views) AS views
                   {reading_col}
            FROM items i
            JOIN snapshots s ON s.item_id = i.id
            {reading_join}
            WHERE s.views IS NOT NULL AND s.views > 0
            GROUP BY i.id
        """.format(
            reading_col=", fr.data AS reading_json" if has_readings else ", NULL AS reading_json",
            reading_join="LEFT JOIN format_readings fr ON fr.item_id = i.id" if has_readings else "",
        )
        items: list[dict[str, Any]] = []
        for row in con.execute(sql):
            d = dict(row)
            rj = d.pop("reading_json", None)
            if rj:
                try:
                    d["reading"] = json.loads(rj)
                except ValueError:
                    d["reading"] = None
            items.append(d)
        return items
    finally:
        con.close()


def cli(argv: list[str] | None = None) -> int:
    """CLI entry point: python3 -m researcher contrast [--db PATH] [--mult 5.0] [--json]

    Lists the matched pairs only. It makes no model calls and prints no format rules.
    """
    p = argparse.ArgumentParser(prog="python3 -m researcher contrast", description="Matched outlier-vs-ordinary format contrast.")
    p.add_argument("--db", default=D.DB_PATH, help="SQLite store path")
    p.add_argument("--mult", type=float, default=5.0, help="Outlier multiplier over creator median (default 5.0)")
    p.add_argument("--min-posts", type=int, default=6, help="Minimum posts per creator (default 6)")
    p.add_argument("--max-pairs", type=int, default=10, help="Max pairs per creator (default 10)")
    p.add_argument("--json", dest="as_json", action="store_true", help="Print JSON output")
    ns = p.parse_args(argv or [])
    if not os.path.isfile(ns.db):
        print(f"Database not found: {ns.db}", file=sys.stderr)
        return 2
    items = load_items_from_sqlite(ns.db)
    cohorts = select_matched_cohorts(
        items,
        outlier_mult=ns.mult,
        min_posts_per_account=ns.min_posts,
        max_pairs_per_account=ns.max_pairs,
    )
    if ns.as_json:
        print(json.dumps({
            "accounts_matched": cohorts["accounts_matched"],
            "pairs_count": cohorts["pairs_count"],
            "accounts": cohorts["accounts"][:20],
        }, indent=2))
    else:
        print(f"Matched {cohorts['pairs_count']} same-account outlier/ordinary pairs across {cohorts['accounts_matched']} creators (mult >= {ns.mult}x).")
        for a in cohorts["accounts"][:12]:
            print(f"  - [{a['platform']}] {a['author']}: {a['paired_count']} pairs (median={a['median_views']:.0f}, outlier={a['outlier_min_mult']}x..{a['outlier_max_mult']}x)")
    return 0
