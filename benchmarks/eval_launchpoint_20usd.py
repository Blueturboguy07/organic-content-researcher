"""Paid A/B benchmark of format_contrast against a winner-only guide and no guide (Dec 28, 2026).

Kept as the record of the run behind launchpoint_20usd_report.json. The run stopped at its spend
cap in stage 3, so the report was written by hand from the printed metrics. Do not rerun this as
it is. Known faults:
- Judge jobs run in pair order, so the cap cut off the last pairs instead of a random part.
- Predictions are not saved, so no paired test between arms is possible afterwards.
- The baseline guide hit max_tokens (4096 with 2655 of reasoning) and was used cut short.
- Arm C uses the guide built from the Neon teardowns. No arm is Flash only.
- The cap is checked before each call, so calls in flight can pass it.

Needs VERTEX_PROJECT (a Google Cloud project that may be billed) and LAUNCHPOINT_DB (a store).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import math
import os
import subprocess
import sys
import threading
import time
from typing import Any
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from researcher import format_contrast as FC

PROJECT_ID = os.environ.get("VERTEX_PROJECT", "")
VERTEX_URL = (
    f"https://aiplatform.googleapis.com/v1/projects/{PROJECT_ID}"
    "/locations/global/endpoints/openapi/chat/completions"
)

# Official Vertex AI on-demand pricing (USD per 1M tokens)
PRICING_PER_1M = {
    "google/gemini-3.8-flash": {"in": 0.30, "out": 2.50},
    "google/gemini-4-neon": {"in": 2.50, "out": 15.00},
}

# Prior interrupted runs in this session spent $0.97 + $7.5717 = $8.5417 on Vertex AI.
PRIOR_SESSION_SPEND_USD = 8.5417
TARGET_CUMULATIVE_USD = 20.00
HARD_CAP_CUMULATIVE_USD = 21.50

LEDGER_PATH = os.path.join(REPO_ROOT, "benchmarks", "launchpoint_20usd_ledger.jsonl")
REPORT_PATH = os.path.join(REPO_ROOT, "benchmarks", "launchpoint_20usd_report.json")
DB_PATH = os.environ.get("LAUNCHPOINT_DB", os.path.join(REPO_ROOT, "data", "store.sqlite"))


class VertexClient:
    """Thread-safe Vertex AI OpenAI-compatible client with exact token + reasoning_tokens USD ledger."""

    def __init__(self, prior_usd: float = PRIOR_SESSION_SPEND_USD, hard_cap_usd: float = HARD_CAP_CUMULATIVE_USD) -> None:
        self.prior_usd = prior_usd
        self.hard_cap_usd = hard_cap_usd
        self._lock = threading.Lock()
        self._token = ""
        self._token_at = 0.0
        self.run_usd = 0.0
        self.calls = 0
        self.by_stage: dict[str, dict[str, Any]] = {}
        os.makedirs(os.path.dirname(LEDGER_PATH), exist_ok=True)
        with open(LEDGER_PATH, "w", encoding="utf-8") as f:
            f.write("")

    @property
    def cumulative_usd(self) -> float:
        return self.prior_usd + self.run_usd

    def _get_token(self) -> str:
        with self._lock:
            now_t = time.time()
            if not self._token or (now_t - self._token_at) > 2400:
                self._token = subprocess.check_output(
                    ["gcloud", "auth", "print-access-token"], text=True, timeout=15
                ).strip()
                self._token_at = now_t
            return self._token

    def call(
        self,
        *,
        stage: str,
        model: str,
        prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.1,
        reasoning_effort: str = "low",
    ) -> tuple[str, dict[str, Any]]:
        with self._lock:
            if self.cumulative_usd >= self.hard_cap_usd:
                raise RuntimeError(f"Hard spend cap ${self.hard_cap_usd:.2f} reached (${self.cumulative_usd:.4f})")

        tok = self._get_token()
        body_obj: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if reasoning_effort:
            body_obj["reasoning_effort"] = reasoning_effort
        payload = json.dumps(body_obj).encode("utf-8")

        last_err: Exception | None = None
        for attempt in range(4):
            t0 = time.perf_counter()
            req = urllib.request.Request(
                VERTEX_URL,
                data=payload,
                headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                lat_ms = (time.perf_counter() - t0) * 1000.0
                choice = (body.get("choices") or [{}])[0]
                text = ((choice.get("message") or {}).get("content")) or ""
                usage = body.get("usage") or {}
                in_tok = int(usage.get("prompt_tokens") or 0)
                comp_tok = int(usage.get("completion_tokens") or 0)
                reason_tok = int(((usage.get("completion_tokens_details") or {}).get("reasoning_tokens")) or 0)
                billed_out = comp_tok + reason_tok
                rates = PRICING_PER_1M[model]
                usd = (in_tok * rates["in"] + billed_out * rates["out"]) / 1_000_000.0

                rec = {
                    "ts": round(time.time(), 3),
                    "stage": stage,
                    "model": model,
                    "in_tokens": in_tok,
                    "completion_tokens": comp_tok,
                    "reasoning_tokens": reason_tok,
                    "billed_out_tokens": billed_out,
                    "usd": round(usd, 6),
                    "latency_ms": round(lat_ms, 1),
                    "finish_reason": choice.get("finish_reason"),
                }
                with self._lock:
                    self.run_usd += usd
                    self.calls += 1
                    st = self.by_stage.setdefault(
                        stage,
                        {"calls": 0, "in_tokens": 0, "out_tokens": 0, "reasoning_tokens": 0, "usd": 0.0, "model": model},
                    )
                    st["calls"] += 1
                    st["in_tokens"] += in_tok
                    st["out_tokens"] += billed_out
                    st["reasoning_tokens"] += reason_tok
                    st["usd"] += usd
                    with open(LEDGER_PATH, "a", encoding="utf-8") as f:
                        f.write(json.dumps(rec) + "\n")
                if not text.strip() and attempt < 3:
                    body_obj["max_tokens"] = min(16384, int(body_obj["max_tokens"]) * 2)
                    body_obj["reasoning_effort"] = "low"
                    payload = json.dumps(body_obj).encode("utf-8")
                    continue
                return text, rec
            except Exception as exc:
                last_err = exc
                time.sleep(1.0 * (attempt + 1))
        raise RuntimeError(f"Vertex call failed after retries in stage {stage}: {last_err}")


def _creator_bucket(author: str) -> str:
    h = int(hashlib.sha256(author.lower().encode("utf-8")).hexdigest()[:8], 16)
    return "discovery" if (h % 100) < 50 else "heldout"


def _blind_video_summary(item: dict[str, Any]) -> str:
    return FC._video_blind_record(1, item).replace("v=1 | ", "")


def _parse_pick(raw: str) -> tuple[str | None, float]:
    s = (raw or "").strip()
    if s.startswith("```"):
        s = s.strip("`").replace("json", "", 1).strip()
    lo, hi = s.find("{"), s.rfind("}")
    if lo != -1 and hi > lo:
        try:
            d = json.loads(s[lo : hi + 1])
            pk = str(d.get("pick") or "").strip().upper()
            conf = float(d.get("confidence") or 0.5)
            if pk in ("A", "B"):
                return pk, max(0.5, min(1.0, conf))
        except Exception:
            pass
    return None, 0.5


def run_benchmark() -> dict[str, Any]:
    if not PROJECT_ID:
        raise SystemExit("Set VERTEX_PROJECT. This benchmark spends real money.")
    t_start = time.perf_counter()
    print(f"[1/6] Loading real matched >=5x same-account pairs from {DB_PATH}...", flush=True)
    items = FC.load_items_from_sqlite(DB_PATH)
    cohorts = FC.select_matched_cohorts(items, outlier_mult=5.0, min_posts_per_account=6, max_pairs_per_account=10)
    rich_pairs = [p for p in cohorts["pairs"] if p["outlier"].get("reading") and p["ordinary"].get("reading")]
    disc_pairs = [p for p in rich_pairs if _creator_bucket(p["author"]) == "discovery"]
    test_pairs = [p for p in rich_pairs if _creator_bucket(p["author"]) == "heldout"]

    cohorts_3x = FC.select_matched_cohorts(items, outlier_mult=3.0, min_posts_per_account=6, max_pairs_per_account=10)
    seen_5x_ids = {p["outlier"]["id"] for p in rich_pairs} | {p["ordinary"]["id"] for p in rich_pairs}
    extra_pairs = [
        p for p in cohorts_3x["pairs"]
        if p["outlier"].get("reading") and p["ordinary"].get("reading")
        and p["outlier"]["id"] not in seen_5x_ids and p["ordinary"]["id"] not in seen_5x_ids
    ]
    print(
        f"    Loaded {len(items)} items -> {len(rich_pairs)} rich >=5x pairs "
        f"(discovery={len(disc_pairs)}, heldout={len(test_pairs)}) + {len(extra_pairs)} extra 3x-5x pairs.",
        flush=True,
    )

    client = VertexClient()
    disc_videos = [p["outlier"] for p in disc_pairs] + [p["ordinary"] for p in disc_pairs]
    test_videos = [p["outlier"] for p in test_pairs] + [p["ordinary"] for p in test_pairs]
    extra_videos = [p["outlier"] for p in extra_pairs] + [p["ordinary"] for p in extra_pairs]
    all_videos = disc_videos + test_videos + extra_videos

    def _run_teardown_batches(
        videos: list[dict[str, Any]],
        model: str,
        batch_size: int,
        stage: str,
        reasoning_effort: str = "low",
    ) -> dict[str, dict[str, Any]]:
        batches = [videos[i : i + batch_size] for i in range(0, len(videos), batch_size)]
        results: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=24) as ex:
            futs = {
                ex.submit(
                    client.call,
                    stage=stage,
                    model=model,
                    prompt=FC.teardown_prompt(b),
                    max_tokens=8192,
                    temperature=0.05,
                    reasoning_effort=reasoning_effort,
                ): b
                for b in batches
            }
            for fut in as_completed(futs):
                b = futs[fut]
                raw, _ = fut.result()
                results.update(FC.parse_six_layer(raw, b))
        return results

    # STAGE 1: Blinded 6-layer teardowns (Neon batch=4 + Cost-Optimized Flash batch=8)
    print(f"[2/6] Stage 1: Blinded 6-layer teardowns (Neon batch=4 on {len(disc_videos)+len(test_videos)} videos + Flash batch=8 on {len(all_videos)} videos)...", flush=True)
    td_neon_5x = _run_teardown_batches(disc_videos + test_videos, "google/gemini-4-neon", 4, "teardown_6layer_neon", "low")
    td_flash_all = _run_teardown_batches(all_videos, "google/gemini-3.8-flash", 8, "teardown_6layer_flash_opt", "low")

    out_neon_disc = [td_neon_5x[p["outlier"]["id"]] for p in disc_pairs]
    ord_neon_disc = [td_neon_5x[p["ordinary"]["id"]] for p in disc_pairs]
    contrast_neon_disc = FC.compare_cohorts(out_neon_disc, ord_neon_disc, fdr_alpha=0.15)
    spec_neon_disc = FC.build_format_spec(contrast_neon_disc, out_neon_disc, ord_neon_disc, name="Launchpoint Discovery Spec (Neon)")

    out_neon_test = [td_neon_5x[p["outlier"]["id"]] for p in test_pairs]
    ord_neon_test = [td_neon_5x[p["ordinary"]["id"]] for p in test_pairs]
    contrast_neon_test = FC.compare_cohorts(out_neon_test, ord_neon_test, fdr_alpha=0.15)

    out_flash_disc = [td_flash_all[p["outlier"]["id"]] for p in disc_pairs]
    ord_flash_disc = [td_flash_all[p["ordinary"]["id"]] for p in disc_pairs]
    contrast_flash_disc = FC.compare_cohorts(out_flash_disc, ord_flash_disc, fdr_alpha=0.15)

    agree, total_cells = 0, 0
    neon_ok = sum(1 for v in (disc_videos + test_videos) if td_neon_5x[v["id"]]["parsed_ok"])
    flash_ok = sum(1 for v in all_videos if td_flash_all[v["id"]]["parsed_ok"])
    for v in disc_videos + test_videos:
        fn, ff = td_neon_5x[v["id"]]["features"], td_flash_all[v["id"]]["features"]
        for k in FC.LLM_FEATURES:
            total_cells += 1
            if bool(fn.get(k)) == bool(ff.get(k)):
                agree += 1
    flash_vs_neon_agreement = round(agree / max(total_cells, 1), 4)
    print(
        f"    Stage 1 done in {time.perf_counter()-t_start:.1f}s | run=${client.run_usd:.2f} (cum=${client.cumulative_usd:.2f}) | "
        f"parsed: neon={neon_ok}/288, flash={flash_ok}/444 | agreement={flash_vs_neon_agreement*100:.1f}%",
        flush=True,
    )

    # STAGE 2: Arm A (Baseline Winner-Only Guide) vs Arm B (Launchpoint Matched Fisher Guide)
    print("[3/6] Stage 2: Synthesizing Arm A (Baseline Winner-Only) vs Arm B (Launchpoint Matched Fisher)...", flush=True)
    winner_lines = "\n".join(f"- {_blind_video_summary(p['outlier'])}" for p in disc_pairs)
    baseline_prompt = (
        "You are an organic short-form content research engine. Below are 62 high-performing viral outlier videos "
        "(each >=5x its creator's median views). Extract a comprehensive, actionable Viral Format Guide listing:\n"
        "1. The top 10 concrete structural traits that make these videos go viral.\n"
        "2. Clear rules a judge can use to tell a high-performing outlier from an ordinary video by the same creator.\n"
        "Be specific and decisive.\n\nVIRAL OUTLIERS:\n" + winner_lines
    )
    baseline_guide, _ = client.call(
        stage="arm_a_baseline_guide",
        model="google/gemini-4-neon",
        prompt=baseline_prompt,
        max_tokens=4096,
        temperature=0.1,
        reasoning_effort="medium",
    )

    fisher_table_lines = "\n".join(
        f"- {r['feature']}: outliers={r['outliers_yes']}/{r['outliers_n']} ({r['outliers_rate']*100:.0f}%), "
        f"ordinary={r['ordinary_yes']}/{r['ordinary_n']} ({r['ordinary_rate']*100:.0f}%), "
        f"lift={r['lift_pp']:+.1f}pp, fisher_p={r['fisher_p']}, fdr_q={r['fdr_q']}, label={r['epistemic_label']}"
        for r in contrast_neon_disc["features"]
    )
    contrast_pair_samples = "\n".join(
        f"PAIR {i+1}:\n"
        f"  OUTLIER 6-LAYER SEEN: {json.dumps({l: td_neon_5x[p['outlier']['id']]['layers'][l]['seen'] for l in FC.LAYERS})}\n"
        f"  ORDINARY 6-LAYER SEEN: {json.dumps({l: td_neon_5x[p['ordinary']['id']]['layers'][l]['seen'] for l in FC.LAYERS})}"
        for i, p in enumerate(disc_pairs[:20])
    )
    launchpoint_prompt = (
        "You are the Launchpoint Format Contrast Engine. Using ONLY the matched same-account Fisher exact contrast "
        "table and the paired SEEN 6-layer teardowns below, write a disciplined Format Discrimination Specification:\n"
        "1. FIXED POSITIVE SIGNALS (statistically separated traits distinguishing outliers from same-account ordinary posts).\n"
        "2. AVOID / NEGATIVE SIGNALS (traits enriched in ordinary posts vs outliers).\n"
        "3. FALSE LEADS TO IGNORE (traits common in outliers that ALSO appear equally in ordinary posts: warn explicitly NOT to over-weight these!).\n"
        "4. UNKNOWN / HYPOTHESES ONLY.\n"
        "5. Concrete 6-layer (Hook, Promise, Sequence, Proof, Turn, Response) decision rubric for distinguishing an outlier from an ordinary post by the same creator.\n\n"
        f"FISHER EXACT CONTRAST TABLE (n={contrast_neon_disc['n_outliers']} outliers vs n={contrast_neon_disc['n_ordinary']} same-account ordinary):\n"
        f"{fisher_table_lines}\n\nPAIRED 6-LAYER SEEN EXAMPLES:\n{contrast_pair_samples}"
    )
    launchpoint_guide, _ = client.call(
        stage="arm_b_launchpoint_guide",
        model="google/gemini-4-neon",
        prompt=launchpoint_prompt,
        max_tokens=4096,
        temperature=0.1,
        reasoning_effort="medium",
    )
    print(f"    Stage 2 done! run=${client.run_usd:.2f} (cum=${client.cumulative_usd:.2f})", flush=True)

    # STAGE 3: Swap-Balanced Blinded Held-Out Discrimination (82 unseen-creator >=5x pairs x 2 orders x 4 arms!)
    def _judge_prompt(guide: str, cand_a: dict[str, Any], cand_b: dict[str, Any], td_source: dict[str, dict[str, Any]] | None) -> str:
        a_txt = _blind_video_summary(cand_a)
        b_txt = _blind_video_summary(cand_b)
        if td_source is not None:
            a_td = td_source.get(cand_a["id"], {})
            b_td = td_source.get(cand_b["id"], {})
            a_txt += "\n  6-LAYER SEEN: " + json.dumps({l: (a_td.get("layers") or {}).get(l, {}).get("seen", "none found") for l in FC.LAYERS})
            b_txt += "\n  6-LAYER SEEN: " + json.dumps({l: (b_td.get("layers") or {}).get(l, {}).get("seen", "none found") for l in FC.LAYERS})
        guide_block = f"FORMAT RESEARCH GUIDE:\n{guide}\n\n" if guide else ""
        return (
            "Two short-form videos below were posted by the SAME creator on the SAME platform. "
            "One was an OUTLIER (>=5x the creator's median views) and the other was an ORDINARY post (near median views).\n"
            f"{guide_block}"
            f"VIDEO A:\n{a_txt}\n\nVIDEO B:\n{b_txt}\n\n"
            "Predict which video (A or B) was the >=5x outlier. Reply with strict JSON only:\n"
            '{"pick": "A"|"B", "confidence": 0.50-1.00, "reason": "1 concise sentence citing observable evidence"}'
        )

    def _run_judge_suite(
        pairs: list[dict[str, Any]],
        arms: list[tuple[str, str, dict[str, dict[str, Any]] | None]],
        stage_prefix: str,
        reasoning_effort: str = "low",
        stop_at_target: bool = False,
    ) -> tuple[dict[str, dict[int, dict[str, Any]]], dict[str, dict[str, Any]]]:
        jobs = []
        for idx, pair in enumerate(pairs):
            for order in ("AB", "BA"):
                ca, cb = (pair["outlier"], pair["ordinary"]) if order == "AB" else (pair["ordinary"], pair["outlier"])
                truth = "A" if order == "AB" else "B"
                for arm_name, guide, td_src in arms:
                    jobs.append((arm_name, idx, order, truth, _judge_prompt(guide, ca, cb, td_src)))

        preds: dict[str, dict[int, dict[str, Any]]] = {a[0]: {} for a in arms}
        done = 0
        for start in range(0, len(jobs), 48):
            if stop_at_target and client.cumulative_usd >= TARGET_CUMULATIVE_USD:
                print(f"      [{stage_prefix}] Hit target ${client.cumulative_usd:.2f}, stopping cleanly.", flush=True)
                break
            wave = jobs[start : start + 48]
            with ThreadPoolExecutor(max_workers=24) as ex:
                futs = {
                    ex.submit(
                        client.call,
                        stage=f"{stage_prefix}_{arm}",
                        model="google/gemini-4-neon",
                        prompt=prompt,
                        max_tokens=2048,
                        temperature=0.0,
                        reasoning_effort=reasoning_effort,
                    ): (arm, idx, order, truth)
                    for (arm, idx, order, truth, prompt) in wave
                }
                for fut in as_completed(futs):
                    arm, idx, order, truth = futs[fut]
                    try:
                        raw, _ = fut.result()
                    except RuntimeError:
                        continue
                    pk, conf = _parse_pick(raw)
                    preds[arm].setdefault(idx, {})[order] = {"pick": pk, "truth": truth, "correct": pk == truth, "conf": conf}
                    done += 1
        metrics: dict[str, dict[str, Any]] = {}
        for arm_name, _, _ in arms:
            trials, correct, consistent, consistent_correct = 0, 0, 0, 0
            brier_sum = 0.0
            for idx in range(len(pairs)):
                ab = preds[arm_name].get(idx, {}).get("AB")
                ba = preds[arm_name].get(idx, {}).get("BA")
                for t in (ab, ba):
                    if t and t["pick"] in ("A", "B"):
                        trials += 1
                        y = 1.0 if t["correct"] else 0.0
                        correct += int(t["correct"])
                        brier_sum += (t["conf"] - y) ** 2
                if ab and ba and ab["pick"] and ba["pick"]:
                    if ab["correct"] == ba["correct"]:
                        consistent += 1
                        if ab["correct"]:
                            consistent_correct += 1
            metrics[arm_name] = {
                "trials": trials,
                "correct": correct,
                "accuracy": round(correct / max(trials, 1), 4),
                "swap_consistent_pairs": consistent,
                "swap_consistent_accuracy": round(consistent_correct / max(consistent, 1), 4),
                "brier_score": round(brier_sum / max(trials, 1), 4),
            }
        return preds, metrics

    print(f"[4/6] Stage 3: Primary held-out >=5x discrimination ({len(test_pairs)} pairs x 2 orders x 4 arms = {len(test_pairs)*8} Neon judgements)...", flush=True)
    primary_arms = [
        ("arm0_control", "", None),
        ("armA_baseline", baseline_guide, None),
        ("armB_launchpoint_neon", launchpoint_guide, td_neon_5x),
        ("armC_launchpoint_flash_opt", launchpoint_guide, td_flash_all),
    ]
    primary_preds, primary_metrics = _run_judge_suite(test_pairs, primary_arms, "judge5x", reasoning_effort="low")
    for k, m in primary_metrics.items():
        print(
            f"      {k}: acc={m['accuracy']*100:.1f}% ({m['correct']}/{m['trials']}), "
            f"swap-consistent={m['swap_consistent_accuracy']*100:.1f}% ({m['swap_consistent_pairs']}/{len(test_pairs)} pairs), "
            f"brier={m['brier_score']}",
            flush=True,
        )
    print(f"    Stage 3 done in {time.perf_counter()-t_start:.1f}s | run=${client.run_usd:.2f} (cum=${client.cumulative_usd:.2f})", flush=True)

    def _mcnemar(preds_a: dict[int, dict[str, Any]], preds_b: dict[int, dict[str, Any]], n_pairs: int) -> dict[str, Any]:
        b_only, a_only = 0, 0
        for idx in range(n_pairs):
            for order in ("AB", "BA"):
                ra = preds_a.get(idx, {}).get(order)
                rb = preds_b.get(idx, {}).get(order)
                if ra and rb and ra["pick"] and rb["pick"]:
                    if rb["correct"] and not ra["correct"]:
                        b_only += 1
                    elif ra["correct"] and not rb["correct"]:
                        a_only += 1
        disc = b_only + a_only
        p = 1.0
        if disc > 0:
            k_min = min(b_only, a_only)
            p = min(1.0, 2.0 * sum(math.comb(disc, k) for k in range(0, k_min + 1)) / (2 ** disc))
        return {"b_only_wins": b_only, "a_only_wins": a_only, "two_sided_p": round(p, 5)}

    mc_b_vs_a = _mcnemar(primary_preds["armA_baseline"], primary_preds["armB_launchpoint_neon"], len(test_pairs))
    mc_c_vs_a = _mcnemar(primary_preds["armA_baseline"], primary_preds["armC_launchpoint_flash_opt"], len(test_pairs))

    # STAGE 4: False-Lead Epistemic Audit + 24-Draft Prompt A.4 Adversarial Critique A/B
    print("[5/6] Stage 4: Selection-bias false-lead audit & 24-draft Prompt A.4 adversarial critique A/B...", flush=True)
    false_lead_feats = [r for r in contrast_neon_disc["features"] if r["epistemic_label"] == "FALSE_LEAD"]
    audit_prompt = (
        "You are an independent statistical auditor checking two content research guides for selection-bias errors "
        "(promoting features that appear equally in ordinary same-account posts as if they were viral drivers).\n\n"
        f"VERIFIED FALSE-LEAD FEATURES FROM MATCHED SAME-ACCOUNT DATA (p > 0.25, NOT statistically separated):\n"
        f"{json.dumps(false_lead_feats, indent=2)}\n\n"
        f"GUIDE 1 (Baseline Winner-Only):\n{baseline_guide}\n\n"
        f"GUIDE 2 (Launchpoint Fisher Contrast):\n{launchpoint_guide}\n\n"
        "For EACH guide, return counts and 1-10 score:\n"
        "- false_leads_promoted (int)\n"
        "- false_leads_warned (int)\n"
        "- unsupported_causal_claims (int)\n"
        "- epistemic_honesty_score_1_to_10 (float)\n"
        'Return strict JSON: {"guide1_baseline": {...}, "guide2_launchpoint": {...}, "summary": "..."}'
    )
    audit_raw, _ = client.call(
        stage="epistemic_audit",
        model="google/gemini-4-neon",
        prompt=audit_prompt,
        max_tokens=3000,
        temperature=0.0,
        reasoning_effort="medium",
    )
    epistemic_audit = {}
    lo, hi = audit_raw.find("{"), audit_raw.rfind("}")
    if lo != -1 and hi > lo:
        try:
            epistemic_audit = json.loads(audit_raw[lo : hi + 1])
        except Exception:
            epistemic_audit = {"raw": audit_raw[:600]}

    critique_sample = test_pairs[:24]

    def _run_critique_pair(pair: dict[str, Any]) -> dict[str, Any]:
        orig = pair["outlier"]
        draft_prompt = (
            "Write a rough 30-second short-form video script inspired by this video's structure, for a brand-new topic "
            "(a local specialty coffee shop or developer tool). Keep it rough like a real creator's first draft (100-140 words):\n"
            + _blind_video_summary(orig)
        )
        draft_txt, _ = client.call(
            stage="draft_generation",
            model="google/gemini-3.8-flash",
            prompt=draft_prompt,
            max_tokens=1024,
            temperature=0.5,
            reasoning_effort="low",
        )
        c_prompt = FC.critique_draft_prompt(spec_neon_disc, draft_txt, [_blind_video_summary(orig)])
        lp_crit_raw, _ = client.call(
            stage="critique_launchpoint_a4",
            model="google/gemini-4-neon",
            prompt=c_prompt,
            max_tokens=2048,
            temperature=0.1,
            reasoning_effort="low",
        )
        base_c_prompt = (
            "Review this short-form video script against our viral guide and give concise actionable critique (no rewriting).\n"
            f"GUIDE:\n{baseline_guide[:2000]}\n\nDRAFT:\n{draft_txt}"
        )
        base_crit_raw, _ = client.call(
            stage="critique_baseline",
            model="google/gemini-4-neon",
            prompt=base_c_prompt,
            max_tokens=2048,
            temperature=0.1,
            reasoning_effort="low",
        )
        flip = (hash(orig["id"]) % 2) == 1
        c1, c2 = (base_crit_raw, lp_crit_raw) if not flip else (lp_crit_raw, base_crit_raw)
        j_prompt = (
            "Compare two editorial critiques of a creator's rough short-video script (neither is allowed to rewrite it). "
            "Pick the critique that better catches unsupported claims lacking proof, detects copycat phrasing against originals, "
            "pinpoints the weakest structural layer, and avoids generic fluff.\n"
            f"DRAFT:\n{draft_txt}\n\nCRITIQUE 1:\n{c1}\n\nCRITIQUE 2:\n{c2}\n\n"
            'Reply strict JSON: {"winner": "1"|"2"|"tie", "reason": "1 concise sentence"}'
        )
        j_raw, _ = client.call(
            stage="critique_blind_judge",
            model="google/gemini-4-neon",
            prompt=j_prompt,
            max_tokens=1500,
            temperature=0.0,
            reasoning_effort="low",
        )
        w = "tie"
        jlo, jhi = j_raw.find("{"), j_raw.rfind("}")
        if jlo != -1 and jhi > jlo:
            try:
                w = str(json.loads(j_raw[jlo : jhi + 1]).get("winner") or "tie").strip()
            except Exception:
                pass
        mapped = "tie"
        if w == "1":
            mapped = "baseline" if not flip else "launchpoint"
        elif w == "2":
            mapped = "launchpoint" if not flip else "baseline"
        return {"id": orig["id"], "winner": mapped}

    critique_results = []
    with ThreadPoolExecutor(max_workers=16) as ex:
        for res in ex.map(_run_critique_pair, critique_sample):
            critique_results.append(res)
    crit_lp = sum(1 for r in critique_results if r["winner"] == "launchpoint")
    crit_base = sum(1 for r in critique_results if r["winner"] == "baseline")
    crit_ties = sum(1 for r in critique_results if r["winner"] == "tie")
    print(f"    Critique blind A/B (n=24): Launchpoint={crit_lp}, Baseline={crit_base}, Tie={crit_ties} | cum=${client.cumulative_usd:.2f}", flush=True)

    # STAGE 5: Generalization on 78 extra unseen 3x-5x pairs + medium-reasoning check toward $20 total spend!
    print(f"[6/6] Stage 5: Generalization on {len(extra_pairs)} unseen 3x-5x pairs (cum=${client.cumulative_usd:.2f}, target=${TARGET_CUMULATIVE_USD:.2f})...", flush=True)
    extra_arms = [
        ("arm0_control", "", None),
        ("armA_baseline", baseline_guide, None),
        ("armC_launchpoint_flash_opt", launchpoint_guide, td_flash_all),
    ]
    _, extra_metrics = _run_judge_suite(extra_pairs, extra_arms, "judge3x", reasoning_effort="low", stop_at_target=True)

    # If still meaningfully under $20 cumulative target, run medium-reasoning robustness pass on primary 82 >=5x pairs!
    med_reasoning_metrics = {}
    if client.cumulative_usd < (TARGET_CUMULATIVE_USD - 1.00):
        print(f"    Running medium-reasoning robustness pass on primary >=5x pairs (cum=${client.cumulative_usd:.2f})...", flush=True)
        _, med_reasoning_metrics = _run_judge_suite(
            test_pairs,
            [
                ("armA_baseline_med", baseline_guide, None),
                ("armB_launchpoint_med", launchpoint_guide, td_neon_5x),
            ],
            "judge5x_med",
            reasoning_effort="medium",
            stop_at_target=True,
        )

    neon_td = client.by_stage.get("teardown_6layer_neon", {})
    flash_td = client.by_stage.get("teardown_6layer_flash_opt", {})
    neon_per_100 = round((neon_td.get("usd", 0.0) / max(len(disc_videos) + len(test_videos), 1)) * 100.0, 4)
    flash_per_100 = round((flash_td.get("usd", 0.0) / max(len(all_videos), 1)) * 100.0, 4)

    elapsed_s = round(time.perf_counter() - t_start, 1)
    report = {
        "schema": "launchpoint_eval_20usd/3",
        "elapsed_seconds": elapsed_s,
        "dataset": {
            "source_db": DB_PATH,
            "total_items_in_db": len(items),
            "matched_5x_pairs_total": cohorts["pairs_count"],
            "matched_5x_pairs_with_frame_readings": len(rich_pairs),
            "discovery_pairs": len(disc_pairs),
            "heldout_5x_pairs_unseen_creators": len(test_pairs),
            "extra_3x_5x_pairs": len(extra_pairs),
        },
        "spend": {
            "prior_interrupted_runs_usd": round(client.prior_usd, 4),
            "this_completed_run_usd": round(client.run_usd, 4),
            "total_cumulative_usd": round(client.cumulative_usd, 4),
            "completed_run_calls": client.calls,
            "by_stage": {k: {**v, "usd": round(v["usd"], 4)} for k, v in client.by_stage.items()},
            "teardown_cost_per_100_videos_usd": {
                "gemini_4_neon_batch4": neon_per_100,
                "gemini_3_8_flash_batch8": flash_per_100,
                "flash_savings_pct": round((1.0 - flash_per_100 / max(neon_per_100, 1e-9)) * 100.0, 1),
                "flash_vs_neon_feature_agreement": flash_vs_neon_agreement,
                "neon_parsed_ok_rate": round(neon_ok / max(len(disc_videos) + len(test_videos), 1), 4),
                "flash_parsed_ok_rate": round(flash_ok / max(len(all_videos), 1), 4),
            },
        },
        "discovery_contrast_neon": contrast_neon_disc,
        "heldout_contrast_neon": contrast_neon_test,
        "discovery_contrast_flash": contrast_flash_disc,
        "primary_heldout_5x_discrimination": {
            **primary_metrics,
            "armB_vs_armA_delta_pp": round((primary_metrics["armB_launchpoint_neon"]["accuracy"] - primary_metrics["armA_baseline"]["accuracy"]) * 100.0, 2),
            "armC_flash_vs_armA_delta_pp": round((primary_metrics["armC_launchpoint_flash_opt"]["accuracy"] - primary_metrics["armA_baseline"]["accuracy"]) * 100.0, 2),
            "armB_vs_control_delta_pp": round((primary_metrics["armB_launchpoint_neon"]["accuracy"] - primary_metrics["arm0_control"]["accuracy"]) * 100.0, 2),
            "armA_vs_control_delta_pp": round((primary_metrics["armA_baseline"]["accuracy"] - primary_metrics["arm0_control"]["accuracy"]) * 100.0, 2),
            "mcnemar_armB_vs_armA": mc_b_vs_a,
            "mcnemar_armC_vs_armA": mc_c_vs_a,
        },
        "medium_reasoning_confirmation_5x": med_reasoning_metrics,
        "extra_heldout_3x_5x_discrimination": extra_metrics,
        "epistemic_audit": epistemic_audit,
        "critique_ab_prompt_a4": {
            "n": len(critique_results),
            "launchpoint_wins": crit_lp,
            "baseline_wins": crit_base,
            "ties": crit_ties,
        },
    }
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print(f"\n=== BENCHMARK COMPLETE in {elapsed_s}s | RUN SPEND: ${client.run_usd:.4f} | CUMULATIVE SPEND: ${client.cumulative_usd:.4f} ({client.calls} calls) ===", flush=True)
    return report


if __name__ == "__main__":
    run_benchmark()
