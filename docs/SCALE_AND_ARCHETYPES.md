# Built-for-Scale Architecture & 4-Archetype Research Specification (`v1`)

## 1. Built-for-Scale Product & Runtime Mandate

`organic-content-researcher` (`tasks/1-research-engine/engine/`) powers both a **multi-tenant SaaS cloud backend** and a **cross-platform desktop application** running on an average creator's 8 GB RAM Windows or macOS laptop. Every discovery router, candidate gate, feature extractor, and viral scorer in production must execute identically across both environments without specialized hardware, fragility, or multi-gigabyte native wheels.

### 1.1 Why Production Rejects Personal Hardware & Device Farms

1. **No `iPhone Mirroring.app` (`com.apple.ScreenContinuity`) or Desktop GUI Scraping:**
   - **Zero UI Accessibility Tree:** `iPhone Mirroring.app` streams an opaque pixel framebuffer over AWDL/Bluetooth with zero `AXUIElement` labels, view counts, or timestamps.
   - **Physical Kill Switch:** Unlocking the paired iPhone immediately aborts the session with a non-dismissible *"iPhone in Use"* overlay, making background execution on a creator's personal laptop impossible.
   - **Personal Account Ban Blast Radius:** Coupling automated feed scrolling (`CGScrollWheelEvent` / `CGEventPost`) to a user's personal Apple ID and personal Instagram/TikTok accounts risks permanent account or device flags.
   - **Non-Scalable Throughput:** Single-threaded GUI scrolling peaks at ~240–450 reels/hour and cannot scale horizontally across concurrent SaaS tenants.
2. **No Dedicated Burner Phones, SIM Farms, or Tethered Mobile Drivers (`pymobiledevice3` / `WebDriverAgent` / `idb` / `adb`):**
   - Production requires zero burner phones: average desktop consumers do not own tethered secondary phones or prepaid SIM cards, and stateless cloud workers run in standard containers.
   - **Platform Metric Reality:** Instagram hides Save/Bookmark counts from *all* viewers even inside the native logged-in iOS/Android app (visible only inside the creator's private Professional Insights). Physical phones do not unlock hidden competitor saves.
   - **Superior Stateless Alternative:** Two-hop creator-reel scraping (`apify~instagram-reel-scraper`, `clockworks~tiktok-scraper`, `yt-dlp` channel tabs), Meta Ad Library (`active_days` longevity proxy), and TikTok Creative Center deliver 100% chronological video Reels, true 15–20 video creator-median outlier baselines, and direct signed MP4 URLs at ~$0.03–$0.05 per creator with zero ban risk.
3. **No Dedicated Mac Mini Compute Nodes:**
   - Production uses no Mac mini compute nodes: tying ingestion or pre-filtering to bespoke Apple Silicon (`mlx-whisper`) home servers breaks horizontal cloud autoscaling, multi-region SaaS isolation, and Windows/macOS local desktop parity.

### 1.2 Why Production Rejects Heavy Local ML Dependencies

Production strictly forbids third-party native ML/CV/audio packages:
- **Rejected Packages:** `torch` (`PyTorch`), `WhisperX` (local GPU), `opencv-python` (`cv2`), `mediapipe`, `insightface`, `paddleocr` / `paddlepaddle`, `scenedetect`, `DOVER`, `librosa`, `opensmile`, and `lightgbm` / `catboost` native binaries.
- **Engineering Rationale:**
  1. **Install & Packaging Bloat:** Bundling PyTorch + CUDA/MPS + OCR + face-mesh weights adds `2.5–6.0 GB` to desktop installers and container images.
  2. **8 GB Consumer Laptop OOMs & ABI Breakage:** Concurrent local Whisper + VLM/CV inference exhausts unified memory on 8 GB laptops and triggers frequent Python/C++/CPU-instruction (`AVX2`/DLL/dylib) crashes across consumer Windows and macOS setups.
  3. **Stateless Cold-Start Latency:** Cloud workers must boot in milliseconds without GPU node provisioning.

### 1.3 The Production Built-for-Scale Stack

Every signal, routing rule, and scorer runs identically everywhere using **only four portable primitives**:

| Layer | Allowed Production Primitive | Responsibilities |
|---|---|---|
| **1. Deterministic Core** | **Python 3.11+ Standard Library ONLY** (`researcher/archetypes.py`, `decide.py`, `why_viral.py`) | Query-time archetype + sub-mode classification, use-case query synthesis, visual/duration/semantic fit scoring, normalized 6D rubric math ($\sum w_i = 1.00$), Soft-Elo / pairwise aggregation, grounding checks. |
| **2. Local Media Probe** | **Bundled `ffmpeg` & `ffprobe`** (`subprocess.run(..., shell=False)` / in-memory frame pipes) | Hook-window (`0–3s`) + body keyframe extraction, scene-cut timestamps (`pts_time`), `silencedetect` dead-air ratios, `ebur128` LUFS loudness, and vertical `9:16` rotation-aware checks without modifying source files. |
| **3. Stateless Ingestion** | **HTTP & CLI Providers** (`yt-dlp`, `Apify` actors, `publik` social proxy) | Public short-video listings, creator baseline histories, `yt-dlp` subtitle/caption tracks (zero-GPU speech text), and temporary MP4 stream URLs. |
| **4. Multimodal Understanding** | **Cloud VLM Calls (`Gemini Flash`)** via `researcher.llm` | Frame-grounded visual taxonomy (`describe.VISUALS`), on-screen OCR reading, early visual proof timing ($\le 6\text{s}$), active-speaker framing checks, and archetype-specific 6D comparative judging. |

---

## 2. V1 Archetype Scope & V2 Deferrals

One universal short-form pipeline fails when discovery queries, duration gates, visual filters, and scoring rubrics collide across structurally incompatible formats. In **v1**, the engine targets the **first 4 high-leverage creator, brand, SaaS, and clipper archetypes** and explicitly defers `visual_montage` and `skit_pov` to **v2**:

- `SUPPORTED_ARCHETYPES = ("auto", "ugc", "talking_head", "product_demo", "viral_clip")`
- `CONCRETE_ARCHETYPES = ("ugc", "talking_head", "product_demo", "viral_clip")`
- `DEFERRED_ARCHETYPES = ("skit", "visual_montage")` (`_DEFERRED_ARCHETYPE_ALIASES = frozenset({"skit", "skit_pov", "visual_montage"})`)

### Enforcement Rules
1. **Explicit CLI / API Validation (`validate_archetype`):** Passing `"skit"`, `"skit_pov"`, `"visual_montage"`, or any unknown `--content-type` raises a clear `ValueError` stating that v1 supports `("auto", "ugc", "talking_head", "product_demo", "viral_clip")` while `("skit", "visual_montage")` are deferred/excluded.
2. **Excluded Format Rejection (`detect_excluded_format`):** Every candidate item is screened against **3 excluded formats** that everyday creators cannot reliably replicate or that pollute discovery:
   - `"skit"`: comedy skits, POV skits, multi-character acting sketches, parody sketches, lip-sync gags (`visual == "skit with actors"` or skit patterns without substantive educational/workflow markers).
   - `"visual_montage"`: silent aesthetic B-roll montages, drone/travel reels, phonk/velocity/cinematic edits without spoken thesis.
   - `"generic_viral_junk"`: random fails, stunts, CCTV/dashcam footage, funny animal compilations, dank memes, sports highlights (unless clearly a genuine conversational/podcast clip analyzing the topic).
   `passes_viral_clip_gate(visual, text, duration_s)` rejects all three excluded formats plus solo DTC/UGC ads and generic `#viral`/`#fyp` tags lacking multi-speaker/long-form conversation provenance.
3. **Graceful Auto-Routing (`classify_query_archetype(..., requested="auto")`):** When `--content-type auto` encounters a niche query that resembles a deferred v2 format (e.g. `"silent aesthetic meal prep montage"` or `"POV PM comedy skit"`), it records `deferred_match` (`"visual_montage"` or `"skit"`), explains the v2 deferral in `why`, and routes deterministically to the closest v1 concrete archetype (`ugc`, `product_demo`, or `talking_head`).

---

## 3. V1 Concrete Archetype Specifications

All gate profiles use `describe.VISUALS` strings, creator-baseline outlier ratios ($O = \text{views} / \text{baseline\_median}$), normalized platform allocation weights ($\sum p_i = 1.00$), and 6 normalized rubric dimensions ($\sum w_i = 1.00$).

### 3.1 `ugc`: Creator UGC / Problem-Agitation-Solution / Testimonial

Authentic creator-shot product reviews, problem-switch testimonials, routines, and TikTok Shop / Meta Ad Library style creatives.

- **Discovery Query Strategy:** Problem, switch, routine, and testimonial hooks: `"honest review {topic}"`, `"switched from {topic}"`, `"how I fixed {topic}"`, `"day in my life {topic}"`, `"{topic} routine"`, `"is {topic} worth it"`, plus UGC/review/TikTok-Shop hashtag variants.
- **Gate Profile:**
  - `min_duration_s = 12`, `max_duration_s = 60`, `sweet_spot_s = (20, 40)`
  - `allowed_visuals = ("talking head", "vlog or day in the life", "screen recording or app demo")`
  - `min_outlier = 2.0`
  - `platform_weights = {"tiktok": 0.45, "instagram": 0.35, "youtube": 0.20}`
- **6 Normalized Rubric Dimensions ($\sum w_i = 1.00$):**

| Dimension Key | Weight | Cloud VLM + `ffmpeg`/Text Evaluation Focus |
|---|---:|---|
| `hook_pattern_interrupt` | `0.25` | 0–1.5s selfie/prop visual action, eye contact, and concise opening hook ($\le 6$ on-screen words). |
| `early_visual_proof` | `0.22` | Physical texture, product-in-hand, before/after, or app result shown visually by $t \le 6\text{s}$. |
| `anti_ad_authenticity` | `0.18` | Native handheld creator framing and conversational tone ("friend's recommendation", not glossy studio ad). |
| `pas_specificity` | `0.15` | Concrete Problem-Agitation-Solution arc with specific time, cost, or symptom details. |
| `pacing_and_captions` | `0.12` | Tight cut cadence, minimal dead air (`silencedetect`), and sound-off readable native captions. |
| `native_cta_bridge` | `0.08` | Frictionless benefit-led closing bridge without an abrupt commercial pitch. |

---

### 3.2 `talking_head`: Single-Speaker Authority / Contrarian / Tactical Breakdown

Direct-to-camera educators, founders, coaches, and domain specialists teaching frameworks, calling out mistakes, or defending contrarian theses.

- **Discovery Query Strategy:** Contrarian, mistake, and step-by-step framework queries: `"{topic} mistakes"`, `"stop doing {topic}"`, `"{topic} framework"`, `"truth about {topic}"`, `"how to {topic} step by step"`.
- **Gate Profile:**
  - `min_duration_s = 15`, `max_duration_s = 75`, `sweet_spot_s = (25, 55)`
  - `allowed_visuals = ("talking head", "vlog or day in the life")`
  - `min_outlier = 2.0`
  - `platform_weights = {"youtube": 0.40, "tiktok": 0.35, "instagram": 0.25}`
- **6 Normalized Rubric Dimensions ($\sum w_i = 1.00$):**

| Dimension Key | Weight | Cloud VLM + `ffmpeg`/Text Evaluation Focus |
|---|---:|---|
| `contrarian_or_clear_thesis_0_3s` | `0.26` | Immediate 0–3s spoken + on-screen thesis that challenges a default assumption or names high stakes. |
| `concrete_specificity_and_numbers` | `0.20` | Verifiable numbers, named mechanisms, examples, or exact steps rather than generic platitudes. |
| `vocal_cadence_and_zero_filler` | `0.18` | Zero throat-clearing preamble, brisk spoken pacing, and clean jump-cut breath removal. |
| `structured_payoff_arc` | `0.16` | Clear 3–5 beat progression (`Hook -> Stakes -> Tactical Steps -> Payoff`) that earns completion. |
| `authority_proof_marker` | `0.12` | Credible lived experience, screenshot/chart/whiteboard visual support, or domain proof. |
| `save_or_comment_trigger` | `0.08` | Bookmarkable checklist/framework (`practical_save`) or sharp stance that sparks informed replies. |

---

### 3.3 `product_demo`: Use-Case-Driven Product & Workflow Demo (Anti-Feature-Tour)

Short-form software, AI workflow, devtool, plugin, and SaaS demos anchored on **concrete jobs-to-be-done and visible output proof**: **never** dry feature-spec tours or settings-menu walkthroughs.

#### 4 Explicit Use-Case Sub-Modes (`PRODUCT_DEMO_SUBMODES`)
1. `"workflow_automation"`: *"How I automate X in 30s"* (e.g., Claude Code, Cursor, Zapier, AI agent pipelines).
2. `"before_after_pain_killer"`: *Old painful manual workflow vs. new 1-click result* (e.g., video editing, taxes, design cleanup).
3. `"founder_build_in_public"`: *"I built X to solve Y"* indie/founder launch paired with live UI proof.
4. `"tactical_use_case"`: *"3 ways to use X for [specific job-to-be-done]"* practical playbook.

- **Discovery Query Strategy:** Strictly **use-case & job-to-be-done queries**: `"{topic} workflow"`, `"how I use {topic} to"`, `"automate {topic}"`, `"{topic} before and after"`, plus sub-mode-specific launch/pain-killer templates. Dry spec queries (`"feature list"`, `"pricing tiers"`, `"release notes"`) are stripped.
- **Gate Profile:**
  - `min_duration_s = 15`, `max_duration_s = 75`, `sweet_spot_s = (22, 55)`
  - `allowed_visuals = ("screen recording or app demo", "talking head", "edit or montage")` (non-UI montages without product/workflow context are rejected by semantic fit scoring)
  - `min_outlier = 2.0`
  - `platform_weights = {"youtube": 0.40, "tiktok": 0.35, "instagram": 0.25}`
- **6 Normalized Rubric Dimensions ($\sum w_i = 1.00$):**

| Dimension Key | Weight | Cloud VLM + `ffmpeg`/Text Evaluation Focus |
|---|---:|---|
| `concrete_use_case_hook_0_3s` | `0.26` | Opens on a specific job-to-be-done or painful problem solved, never a company logo or feature list. |
| `live_screen_or_output_proof_by_6s` | `0.24` | Real mobile-legible UI, terminal, or finished output appears on screen by $t \le 6\text{s}$. |
| `time_to_aha_compression` | `0.18` | Compresses setup into 1–3 clear actions with dead loading/typing frames cut out. |
| `before_vs_after_contrast` | `0.14` | Visceral contrast between manual status quo (time/effort) and the new automated/product outcome. |
| `zero_jargon_clarity` | `0.10` | Plain-English explanation understood on first watch without internal product buzzwords. |
| `try_or_bookmark_trigger` | `0.08` | Concrete prompt, workflow recipe, free tool, or reproducible setup viewers immediately bookmark/try. |

---

### 3.4 `viral_clip`: Repurposed Long-Form Conversation / Podcast / Interview / Stream Clips

`viral_clip` is **strictly scoped** to repurposed multi-speaker or long-form recorded moments (`podcast or interview clip`, `street interview`, `gameplay or stream clip`, panel/fireside/debate cuts: `publikclip`'s exact format).

- **Strict Non-Generic Enforcement:**
  - `viral_clip` is **NEVER** a vague catch-all for "any video with high views".
  - Code and VLM directives **explicitly reject** silent B-roll montages, aesthetic edits, and solo DTC/TikTok Shop product ads.
  - Candidate items with `visual == "talking head"` match `viral_clip` **only** when caption/transcript/context proves repurposed long-form conversation, podcast, interview, stream, panel, or debate provenance.
- **Discovery Query Strategy:** `"{topic} podcast clip"`, `"{topic} interview"`, `"{topic} hot take"`, `"{topic} debate"`, clipper seed queries (`"{topic} clips"`, `"{topic} podcast shorts"`), and clipper hashtag variants (`{tag}podcast`, `{tag}clips`).
- **Gate Profile:**
  - `min_duration_s = 20`, `max_duration_s = 85`, `sweet_spot_s = (28, 60)`
  - `allowed_visuals = ("podcast or interview clip", "street interview", "gameplay or stream clip", "talking head")`
  - `min_outlier = 2.5` (elevated floor because high-volume clip channels post multiple clips daily)
  - `platform_weights = {"youtube": 0.50, "tiktok": 0.35, "instagram": 0.15}`
- **6 Normalized Rubric Dimensions ($\sum w_i = 1.00$):**

| Dimension Key | Weight | Cloud VLM + `ffmpeg`/Text Evaluation Focus |
|---|---:|---|
| `mid_sentence_cold_open_0_3s` | `0.28` | Starts directly on a high-tension claim, revelation, or disagreement with zero host greeting/windup. |
| `self_contained_story_arc` | `0.22` | Opens tension, escalates, and lands a complete payoff intelligible without watching the full episode. |
| `speaker_conviction_and_turn_taking` | `0.18` | High vocal/emotional conviction, crisp back-and-forth exchange, or sharp reaction beats. |
| `active_speaker_framing_and_cuts` | `0.14` | Clean 9:16 active-speaker crop and timely camera/reaction switches (`2–6s` cadence) rather than tiny wide two-shots. |
| `synced_caption_readability` | `0.10` | High-contrast phrase/word captions in the mobile safe zone for muted feed scroll. |
| `debate_or_quote_share_trigger` | `0.08` | Polarizing take or quotable insight that drives comment-section debate and DM forwards. |

---

## 4. Public Module Contract (`researcher/archetypes.py`)

Pure Python standard library only (`math`, `re`, `copy`). Deterministic, side-effect-free, zero network/disk/LLM calls.

- **Constants:**
  - `SUPPORTED_ARCHETYPES = ("auto", "ugc", "talking_head", "product_demo", "viral_clip")`
  - `SUPPORTED_ARCHETYPES_ORDERED = ("ugc", "talking_head", "product_demo", "viral_clip")`
  - `CONCRETE_ARCHETYPES = ("ugc", "talking_head", "product_demo", "viral_clip")`
  - `DEFERRED_ARCHETYPES = ("skit", "visual_montage")` (`_DEFERRED_ARCHETYPE_ALIASES = frozenset({"skit", "skit_pov", "visual_montage"})`)
  - `PRODUCT_DEMO_SUBMODES = ("workflow_automation", "before_after_pain_killer", "founder_build_in_public", "tactical_use_case")`
- **Functions:**
  - `validate_archetype(value: str | None) -> str`
  - `archetype_creator_replicability_weight(archetype: str, demo_submode: str | None = None) -> float`
  - `detect_excluded_format(visual: str | None, text: str, duration_s: float | None = None) -> tuple[bool, str]`: returns `(True, "skit" | "visual_montage" | "generic_viral_junk")` or `(False, "")`
  - `passes_viral_clip_gate(visual: str | None, text: str, duration_s: float | None = None) -> tuple[bool, str]`
  - `classify_query_archetype(niche: str, requested: str = "auto") -> dict`
  - `classify_item_archetype(visual: str | None, text: str = "", duration_s: float | None = None) -> dict`
  - `archetype_fit_score(item_visual: str | None, item_text: str, duration_s: float | None, target_archetype: str, submode: str | None = None) -> dict`
  - `build_archetype_queries(niche: str, base_keywords: list[str], base_hashtags: list[str], archetype: str, submode: str | None = None) -> dict`
  - `get_archetype_spec(archetype: str, submode: str | None = None) -> dict`

---

## 5. Consumer-Scale Zero-Compute Signal Guardrails (`researcher/scale_signals.py`)

Every signal extractor adheres to `SCALE_PROFILE` so an 8 GB creator laptop or stateless SaaS worker is never saturated:

- `MAX_CONCURRENT_PROBES = 3` (enforced by module-level `threading.BoundedSemaphore(MAX_CONCURRENT_PROBES)` `_PROBE_SEMAPHORE`)
- `MAX_PROBE_TIMEOUT_SEC = 8.0`
- `MAX_SUBTITLE_BYTES = 262_144` (256 KiB)
- `MAX_LOCAL_PROBE_SECONDS = 15.0`
- `consumer_scale_default = True`, `zero_gpu = True`, `allow_remote_video_download_default = False`
- **`extract_scale_signals(item, ..., consumer_scale=True)`:** Always computes deterministic zero-compute metadata/transcript signals first via `extract_zero_compute_signals` (`< 5 ms/item`, typically `< 1 ms`). Under `consumer_scale=True`, remote social URLs are **never** downloaded (`probe_skipped_reason = "remote_url_consumer_scale"`). Only when a local media file exists on disk and `ffmpeg` is available does it run a bounded `<= 15s` probe (`signal_mode = "local_ffmpeg_probe"`); otherwise it degrades cleanly to `signal_mode = "zero_compute_metadata"` with zero exceptions.

---

## 6. Small-Creator Breakout Metrics & IG/TikTok Baseline Backfill (`measure.py`, `decide.py`, `niche.py`)

- **Stored breakout metrics (`measure.py`):**
  - `views_to_followers`: `round(views / author_followers, 4)` when `views` is present and `author_followers > 0`, else `None`.
  - `creator_size_tier`: `"nano"` (`< 10k`), `"micro"` (`< 100k`), `"mid"` (`< 500k`), `"macro"` (`>= 500k`), `"unknown"` (missing/`<= 0`).
  - `archetype_outlier`: creator views ratio bucketed by `(platform, author, archetype)`.
  - `small_creator_breakout`: deterministic boolean flagging small creators (`nano`/`micro` or small `baseline_median`) whose post materially outperformed their baseline or follower count.
  - `breakout_score`: bounded `[0.0, 10.0]` composite breakout score.
- **Creator baseline backfill (`niche.py` + `decide.select_creators_for_baseline`):** During Apify paid discovery, up to **2 Instagram** creators (`apify.instagram_creator_reels`, 12 items each) and up to **2 TikTok** creators (`apify.tiktok_creator_videos`, 12 items each) lacking a 5-video baseline are backfilled under strict `Ledger` budget checks so IG and TikTok references earn true creator-baseline `outlier` multiples.

---

## 7. Crisp Social Hashtag Normalization (`researcher/account.py`)

- `account.clean_social_hashtags(tags, label="", *, max_tags=8, preserve_long=False) -> list[str]` strips `#`/punctuation, lowercases to `[a-z0-9]+`, drops concatenated multi-word junk (`> 22` chars unless `preserve_long=True`), and synthesizes crisp **`3..20` char** fallback tags from `label` (and dropped phrases) via `_synthesize_hashtags_from_label` whenever fewer than 4 clean tags survive.

---

## 8. Grounded Standalone Output

All archetype, breakout, and zero-compute scale signals are pure standard-library, zero-GPU, and strictly grounded: numeric metrics are never fabricated or imputed when underlying inputs are `None`.
