# Launchpoint Paper Analysis: "Reverse Engineering Content Formats from Public Evidence"

**Source:** X post by `@Tristanrhee3` (`https://x.com/tristanrhee3/status/2137393234909233548`, Dec 28, 2026) attaching all 4 pages of the Launchpoint Working Paper, *"Reverse Engineering Content Formats from Public Evidence"* (Launchpoint, December 2026, *Not peer reviewed*).

---

## 1. Summary of the Paper's Methodology

The paper argues that studying viral winners alone cannot separate causal format structure from creator-level baseline habits, citing Barbara Geddes (1990) on selection bias on the dependent variable. It proposes a five-stage workflow:

1. **Six-Layer Observable Teardown (Section 3, Table 1, Prompt A.1):** Every post is decomposed into six explicit layers:
   - **Hook**: exact opening words and first frame.
   - **Promise**: the line/frame stating what the viewer will get, with timestamp/page.
   - **Sequence**: numbered list of shots or sections in order.
   - **Proof**: every demo, number, example, or source backing the claim.
   - **Turn**: timestamp/page where the viewer's understanding changes.
   - **Response**: exact viewer CTA, or `"none"`.
   - **Epistemic discipline:** Every item must be tagged `SEEN` (observable by opening the post) or `INFERRED` (analyst hypothesis), and missing layers must be recorded verbatim as `"none found"` rather than guessed.
2. **Matched Same-Account Comparison (Section 4.1 to 4.2, Table 2, Prompt A.2):** Collect **10 outliers** (`>= 5x` account median views) and **10 ordinary posts** (near account median views) from the **same accounts, same platform, and similar dates**. Code observable `SEEN` features across both groups (`Outliers k/10` vs `Ordinary m/10`) and run a **two-sided Fisher's exact test** on each feature.
3. **Structured Format Specification (Section 4.3, Prompt A.3):** Convert the comparison into a spec where every rule is tagged:
   - `FIXED`: held constant across reconstructions; backed by post citations and clear outlier-vs-ordinary separation.
   - `VARIABLE`: free to change without breaking the format.
   - `UNKNOWN`: evidence too weak or unseparated to call.
4. **Original Reconstruction & Adversarial Critique (Section 4.4, Table 3, Prompt A.4):** Rebuild using original topics/proof/scripts (never copying wording, footage, face, or brand identity), then run an adversarial critic that lists unsupported claims, copycat wording, confusion points, and the single weakest layer without rewriting the draft.
5. **Counterbalanced Multi-Creator Test (Section 4.5, Table 4):** Test one variable at a time (e.g., 3 hooks × 4 creators = 12 posts, rotating posting order), score at day 7 using creator-normalized lift `s_{c,h} = views_7d / median_7d(creator c)`, and pre-register the decision threshold.

---

## 2. Strengths (What Directly Upgrades Our Research Engine)

1. **Reduces winner-only selection bias (`Geddes 1990`):**
   - Our existing `format_reader.py` already took a strong step by adding a hash-based `fair_sample` for hit-rate denominators, and `account_diff.py` compares viral (`>= 50K`) vs non-viral reels on an account using heuristic rules.
   - However, our format blueprints (`format_library.py` / `formats.py`) still describe formats mostly from positive examples without computing exact statistical separation of **atomic observable features** between a creator's own `>= 5x` outliers and near-median controls.
   - Matched same-account controls hold creator, niche and platform equal inside each pair. Topic, timing, paid boosts and retention stay uncontrolled.
2. **Strict `SEEN` vs `INFERRED` tagging + `"none found"` rule prevents LLM storytelling hallucination:**
   - Standard video description prompts (`describe.py`'s `why_it_worked` or free-form `beats`) let LLMs fabricate plausible-sounding "turns" or "proofs" that are not actually in the video.
   - Forcing `status: "seen" | "none_found"` and separating verbatim `seen` evidence from `inferred` explanation materially reduces fabricated format claims and gives downstream statistical tests clean binary inputs.
3. **Exact non-parametric inference (`Fisher's exact test`) fits small creator sample sizes:**
   - At `n = 10 vs 10` (or pooled matched pairs `k vs k`), asymptotic chi-square approximations are invalid; two-sided Fisher's exact test is exact, pure-math (`math.comb`), zero-dependency, and immediately flags "false leads" (e.g., `9/10` outliers vs `9/10` ordinary posts -> `p = 1.00`, zero explanatory power despite appearing in 90% of winners!).
4. **`FIXED` / `VARIABLE` / `UNKNOWN` epistemic tags make format specs actionable and honest:**
   - Separating statistically supported `FIXED` constraints from `VARIABLE` choices and `UNKNOWN` hypotheses stops creators and downstream AI editors (`app/crates/research`) from rigidly copying irrelevant rituals.
5. **Adversarial Draft Critique (Prompt A.4) catches copycat & proof gaps before filming:**
   - Asking a critic to identify unsupported claims, close wording, confusion points, and the single weakest layer, without rewriting, pairs naturally with our video-editor script/brief pipeline.

---

## 3. Weaknesses, Assumptions & Failure Modes

1. **Severe multiple-testing & low statistical power at `n = 10 vs 10` (Paper Section 4.2 & 4.5):**
   - Testing 12 to 30 binary features at `n = 10 vs 10` without multiple-testing correction creates substantial false-discovery risk (if 20 null features are tested at `alpha = 0.05`, expected false positives ≈ 1 per format).
   - Conversely, statistical power is very low: `7/10 vs 4/10` (+30 percentage points!) yields Fisher `p = 0.37` (missed), while reaching `p < 0.05` requires extreme separation (`8/10 vs 2/10`, `p = 0.023`).
   - Even the paper's own Section 4.5 experiment (3 hooks × 4 creators) admits a `1/3` false-positive rate under the null when using a "3 of 4 creators win" rule!
   - **Engine mitigation:** Pool matched same-account pairs across creators within a format/niche (`N >= 20 to 60` pairs instead of `10`) AND apply **Benjamini-Hochberg FDR adjustment (`q`-value)** alongside raw Fisher `p`-values so we gain power while controlling false discoveries.
2. **Zero empirical validation in the paper itself:**
   - The paper is *Not peer reviewed* and contains only illustrative worked tables (Tables 2 & 4) rather than an actual empirical benchmark on real videos showing out-of-sample predictive lift over a baseline format reader.
   - **Engine mitigation:** We empirically test it on real videos from `store.sqlite` with ~$20 of live Gemini API calls on held-out same-account pairs before deciding whether to promote it as default.
3. **Unobservable platform & retention confounders (Paper Section 2 & 5):**
   - Public view counts exclude watch time, 3-second hold rate, completion rate, shares/sends, rewatch loops, topic seasonality, follower-vs-For-You traffic split, and paid promotion.
   - Deleted or archived underperformers introduce survivorship bias even inside same-account controls.
4. **Strict 10-outlier (`>= 5x median`) per-account requirement fails on sparse creators:**
   - As the paper notes, only ~1 in 1,200 posts reaches 1M views; in a 14 to 21 day freshness window (`recency.py`), most active creators have 0 to 3 `>= 5x` outliers, not 10.
   - **Engine mitigation:** Support **matched same-account pooling** (every creator contributes `m` outliers paired with `m` ordinary posts from the exact same account, pooled to reach `N >= 10` per arm) plus configurable multiplier (`>= 3x` or `>= 5x` median).
5. **Higher LLM token cost & latency if implemented naively (1 video per call):**
   - Running 4 separate prompts (A.1 single-video 6-layer teardown + A.2 comparison + A.3 spec + A.4 critique) naively at 1 video/call costs ~3 to 5× more tokens than our batched `format_reader.py`.
   - **Engine mitigation:** Batch 6 to 10 videos per 6-layer teardown call on `gemini-3.8-flash` with compact structured JSON, compute Fisher + BH-FDR deterministically in pure Python (0 LLM tokens!), and reserve `gemini-4-neon` strictly for final `FIXED`/`VARIABLE`/`UNKNOWN` spec synthesis and adversarial critique.
6. **Text-only teardowns miss visual pacing, framing, and audio delivery:**
   - Unlike our `format_reader.py` (which feeds 4-frame contact sheets with anti-hallucination colour mark verification), pure text/transcript teardowns cannot verify visual hooks, b-roll rhythm, or on-screen proof.
   - **Engine mitigation:** Feed our existing frame-grounded `format_readings` + captions/metadata into the 6-layer teardown (or contact sheets when available), preserving frame grounding while adding Launchpoint's 6-layer `SEEN`/`INFERRED` + Fisher contrast rigor.

---

## 4. Engine Integration Assessment

**Verdict:** **Integrate selectively as a modular stage (`researcher/format_contrast.py`, CLI `python3 -m researcher contrast`) rather than replacing `format_reader.py`.**

- Keep `format_reader.py`'s frame contact sheets + colour-mark verification + hash-based fair sample (our engine is strictly stronger than the paper on visual grounding and unbiased hit-rate sampling).
- Add Launchpoint's **4 genuinely novel contributions** inside `researcher/format_contrast.py`:
  1. Matched same-account outlier vs. ordinary cohort sampler (single-account 10v10 + pooled matched pairs).
  2. Strict 6-layer (`Hook`, `Promise`, `Sequence`, `Proof`, `Turn`, `Response`) `SEEN` / `INFERRED` / `"none found"` teardown with binary observable feature coding (blinded to views & account names).
  3. Pure-Python two-sided **Fisher's exact test + Benjamini-Hochberg FDR** feature contrast (`Outliers k/n` vs `Ordinary m/n`, flagging false leads where `p > 0.25`).
  4. `FIXED` / `VARIABLE` / `UNKNOWN` format specification builder + Prompt A.4 adversarial draft critique.

---

## 5. What Our Benchmark Showed (Dec 28, 2026)

**Inconclusive. It does not show that the contrast method is better.** Task: given two posts of one creator, name the one with at least 5x the median views. Judge: `gemini-4-neon`, blinded, both orders.

| Arm | Correct trials | Same answer in both orders, correct | p against a coin flip |
|---|---:|---:|---:|
| No guide | 65/117 (55.6%) | 27/48 | 0.47 |
| Winner-only guide | 61/117 (52.1%) | 26/50 | 0.89 |
| Contrast guide, Neon teardowns | 60/116 (51.7%) | 28/54 | 0.89 |
| Contrast guide, Flash teardowns | 70/116 (60.3%) | 34/56 | 0.14 |

- The best arm against no guide gives p = 0.51, and against the winner-only guide p = 0.24. Both are too low, because the two orders of a pair are counted as separate trials.
- The spend cap stopped the run after about 58 of 82 held-out pairs (466 of 656 judgements). Predictions were not saved, so a paired test is not possible.
- The winner-only guide was cut short by its token limit, which may have hurt that arm.
- The guide in the Flash arm was built from the Neon teardowns. The run says nothing about a Flash-only pipeline.
- Held-out pairs were 73 from YouTube and 9 from TikTok. There were none from Instagram.
- What it does show: Flash teardowns cost $0.13 for 100 videos against $1.95 with Neon, agree with Neon on 84.5% of the yes/no features, and returned 428 of 444 videos (Neon 288 of 288).

To detect a true 60% against 50% with 80% power takes about 200 independent pairs, and more to separate two arms. Until such a run exists, nothing in the product ranks, labels or advises with this module.
