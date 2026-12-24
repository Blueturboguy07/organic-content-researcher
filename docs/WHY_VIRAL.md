# Why It Went Viral Layer (`researcher/why_viral.py`)

## Purpose

Layer 1 (`researcher/niche.py` + `researcher/decide.py`) finds real outlier reference reels/shorts in a niche and proves *that* they worked from stored numbers (`views`, `outlier`, `baseline_n`, `age_days`).

Layer 2 (`researcher/why_viral.py`) answers **why** a reel or short went viral: combining deterministic FFmpeg/text measurements with a grounded multimodal shot-by-shot mechanism breakdown: so creators can turn winning niche references (or any single reference video/link) into replicable short-form structure without copying footage or hallucinating metrics.

## Open-Source Provenance (MIT, Vendored in `../vendor/`)

1. **`disit-tech/viral-scout` (`005598a`, MIT)**: `viral_scout/breakdown.py` & `viral_scout/scorecard.py`:
   - Multimodal shot-by-shot breakdown (`concept`, `format`, 3-channel `hook` `{visual, on_screen_text, audio, why}`, timestamped `beats`, `retention` devices, `reward`, `ending`, `sound_off`, `borrow`).
   - 20-criterion, 9-group, 100-point creative `scorecard`.
2. **`AlphaaCode/reels-analyzer` (`ecf7282`, MIT)**: `src/lib/signals.ts`:
   - Local `ffprobe`/`ffmpeg` technical signal extraction (`duration_seconds`, `is_vertical`, `cut_times`, `cut_count`, `cuts_per_minute`, `cuts_per_10s`, `cuts_in_first_3s`, `shot_lengths`, `avg_shot_seconds`, `loudness_lufs`, `silences`, `silence_ratio`, `duration_fit`) using `subprocess.run([...], shell=False)`.
3. **`social-media-skills/instagram-reel-to-script` (`c033190`, MIT)**: `scripts/video-eyes.py` & `references/remake-framework.md`:
   - Dense `0.5s` hook-window frame extraction (`0.0s..2.5s`) + body keyframes in memory, plus counterfactual `viral_driver` ("the one element the reel could not lose without flopping") and `share_trigger`.
4. **`Jakeschincariol/instagram-agent-skill` (`d03c56b`, MIT)**: `skills/ig-reel/hookscore.py` & `skills/ig-reel/hooks.json`:
   - Deterministic 5-feature hook text heuristics (`length`, `specificity`, `stakes`, `front_load`, `viewer_target`, `dealbreakers`) and 26-formula regex hook classifier (`formula_id`, `formula_name`).

---

## Public Contract (`researcher/why_viral.py`)

### Constants

- `SCHEMA = "why_viral/1"`
- `SHARE_TRIGGERS = ("practical_save", "identity_share", "high_arousal_emotion", "social_currency", "story_turn", "other")`
- `REWARD_TYPES = ("education", "entertainment", "inspiration", "other")`
- `CRITERIA`: tuple/list of 20 `(key, label, description, group_key)` tuples matching `viral-scout/viral_scout/scorecard.py`:
  `hook`, `first_frame`, `audience`, `engagement`, `retention`, `watch_time`, `pacing`, `storytelling`, `pattern_interrupts`, `clarity`, `value`, `emotion`, `credibility`, `authenticity`, `cta`, `conversion`, `visual`, `audio`, `platform_fit`, `shareability`.
- `GROUPS`: tuple/list of 9 `(group_key, label, max_points)` tuples summing to 100:
  `hook` (15), `audience` (15), `retention` (15), `clarity` (15), `proof` (10), `cta` (10), `production` (10), `platform` (5), `compliance` (5).

### 1. `score_hook_text(text: str) -> dict` (Pure, no network, no LLM)

 Evaluates the opening spoken/on-screen hook string:
- Non-string or empty/whitespace `text` returns:
  ```python
  {
    "score": 0.0,
    "word_count": 0,
    "spoken_seconds": 0.0,
    "checks": {"length": 0.0, "specificity": 0.0, "stakes": 0.0, "front_load": 0.0, "viewer_target": 0.0},
    "dealbreakers": [],
    "formula_id": None,
    "formula_name": None,
  }
  ```
- For non-empty text:
  - Words are tokenized treating comma-separated numbers like `$18,000` as one token (`spoken_seconds = round(word_count / 2.75, 1)`).
  - Each check in `checks` (`length`, `specificity`, `stakes`, `front_load`, `viewer_target`) is a `float` clamped to `[0.0, 100.0]`, rounded to 1 decimal:
    - `length`: `100.0` when `5 <= word_count <= 12`; `max(0.0, 100.0 - (5 - word_count) * 20.0)` when `< 5`; `max(0.0, 100.0 - (word_count - 12) * 11.0)` when `> 12`; minus `12.0` if `len(text.strip()) > 60`, clamped to `[0.0, 100.0]`.
    - `specificity`: starts at `20.0`; `+45.0` if text has a digit/currency/unit number or spoken number (`two`..`billion`, `half`, `twice`, `triple`) or money word (`dollars`, `bucks`, `grand`, `percent`, `revenue`, `profit`, `salary`, `rent`); `+25.0` if it has a mid-sentence capitalized proper noun (`[A-Z][a-z]{2,}`) or concrete time/tool marker; `+15.0` if both; clamped to `[0.0, 100.0]`.
    - `stakes`: `90.0` if 2+ stake/tension words (`stop`, `never`, `wrong`, `mistake`, `lost`, `cost`, `broke`, `failed`, `nobody`, `secret`, `truth`, `replace`, `replaced`, `quit`, `warning`, `scam`, `waste`, `wasted`, `instead`, `without`, `vs`, `versus`, `actually`, `don't`, `can't`, `won't`), `70.0` if 1 stake word, else `20.0`.
    - `front_load`: starts at `90.0`; if text begins with a weak preamble opener (`hey`, `hi`, `hello`, `so`, `okay`, `ok`, `guys`, `welcome`, `today`, `in this`, `let's`, `i wanted`, `have you`, `do you`), subtract `55.0`; if first word is a strong imperative (`stop`, `steal`, `copy`, `delete`, `try`, `watch`, `use`, `build`, `never`, `don't`, `save`), add `10.0`; clamped to `[0.0, 100.0]`.
    - `viewer_target`: `90.0` if second-person (`you`, `your`, `you're`, `yours`) or explicit audience noun (`creators`, `founders`, `dads`, `editors`, `beginners`, `clients`), `55.0` if first-person (`i`, `my`, `me`, `we`, `our`) with stakes/numbers, else `25.0`.
  - `dealbreakers`: list of reason strings matched from:
    1. Opens with `"stop scrolling"` / `"don't scroll"`
    2. Contains `"in this video"` / `"in today's video"` / `"in this reel"` / `"i'm going to show you"` / `"i'll show you how"`
    3. Opens with greeting (`"hey "`, `"hi "`, `"what's up "`, `"welcome "`)
    4. Contains hashtag (`#word`)
    5. Contains emoji (`[\U0001F300-\U0001FAFF\u2600-\u27BF]`)
  - `score`: `clamp(0.20 * length + 0.25 * specificity + 0.25 * stakes + 0.20 * front_load + 0.10 * viewer_target - 20.0 * len(dealbreakers), 0.0, 100.0)`, rounded to 1 decimal.
  - `formula_id` (`int | None`) and `formula_name` (`str | None`): first matching regex from the 26 hook formulas (`hooks.json`, loaded from `vendor/instagram-agent-skill/skills/ig-reel/hooks.json` with an embedded fallback list so it never fails if vendor path is absent).

### 2. `parse_ffmpeg_signals(probe_json: dict, scene_stderr: str = "", audio_stderr: str = "") -> dict` (Pure)

Parses `ffprobe` JSON (`streams`, `format`), `ffmpeg` scene-detection stderr (`pts_time:<float>`), and `ffmpeg` `silencedetect` + `ebur128` stderr:
- Rotation of `±90` or `±270` degrees (from `tags.rotate` or `side_data_list[].rotation`) swaps effective display width and height when testing `is_vertical` (`abs(eff_w / eff_h - 9 / 16) < 0.05` when `eff_h > 0`).
- `cut_times`: sorted unique floats strictly in `(0.0, duration_seconds)` rounded to 2 decimals.
- `cut_count = len(cut_times)`.
- `cuts_per_minute = round(cut_count / (duration_seconds / 60.0), 1)` if `duration_seconds > 0` else `0.0`.
- `cuts_per_10s = round(cut_count / (duration_seconds / 10.0), 2)` if `duration_seconds > 0` else `0.0`.
- `cuts_in_first_3s = sum(1 for t in cut_times if t <= 3.0)`.
- `shot_lengths`: consecutive intervals between `[0.0, *cut_times, duration_seconds]`, each rounded to 2 decimals (`[]` when `duration_seconds <= 0`).
- `avg_shot_seconds = round(duration_seconds / (cut_count + 1), 2)` if `duration_seconds > 0` else `0.0`.
- `loudness_lufs`: last `I:\s*(-?\d+(?:\.\d+)?)\s*LUFS` float in `audio_stderr`, or `None` if absent / no audio stream.
- `silences`: list of `{"start": float, "end": float, "duration": float}` parsed from `silence_start:` / `silence_end:` pairs in `audio_stderr` (an unpaired trailing `silence_start` at EOF is closed at `duration_seconds`; spans are clamped within `[0.0, duration_seconds]`, ignoring zero/negative spans).
- `silence_ratio`: `round(min(1.0, max(0.0, sum(s["duration"] for s in silences) / duration_seconds)), 3)` if `duration_seconds > 0` else `0.0`.
- `duration_fit`: `"short"` if `duration_seconds < 15.0`, `"long"` if `duration_seconds > 60.0`, else `"optimal"`.
- `"status": "extracted"`.

### 3. `extract_ffmpeg_signals(video_path: str) -> dict`

- Raises `FileNotFoundError` if `video_path` does not exist on disk.
- Runs `ffprobe` and `ffmpeg` via `subprocess.run([...], shell=False)` (never `shell=True`, safe on filenames with spaces or quotes) and returns `parse_ffmpeg_signals(...)`.
- Never modifies or copies `video_path`.

### 4. `compute_scorecard(card: dict) -> dict` (Pure)

Ported from `viral-scout/viral_scout/scorecard.py`:
- Copies `card` without mutating caller's nested dicts.
- Rejects unknown criterion keys in `criteria` with `ValueError`.
- Rejects `bool` scores (`True`/`False`) or non-numeric scores or scores outside `[1, 5]` (both in `criteria` and in `compliance` when `compliance.score` is present) with `ValueError`.
- Computes `groups` (`{group_key: {"label": str, "rating": float, "points": float, "max": int}}`), `total` (`int` in `0..100` scaled over `possible` points, or `None` if `possible == 0`), and `verdict`:
  - `>= 85`: `"Excellent"`
  - `>= 70`: `"Strong"`
  - `>= 55`: `"Promising, needs improvement"`
  - `>= 40`: `"Needs work"`
  - `< 40`: `"Weak"`
  - `None`: `""`

### 5. `ground_breakdown(raw: dict, source_text: str, frame_texts: list[str] | None = None, has_frames: bool = False) -> tuple[dict, list[str]]` (Pure)

Enforces grounding invariants on an LLM breakdown reply:
- Allowed number corpus `num_src` = `source_text` joined with `frame_texts` ONLY when `has_frames` is `True` (Ruling 9: model prose is never a source for numbers; frame text counts only when `has_frames` is `True`).
- Normalizes `share_trigger` to `SHARE_TRIGGERS` (invalid/missing -> `"other"`).
- Normalizes `reward.type` to `REWARD_TYPES` (invalid/missing -> `"other"`).
- `hook.on_screen_text`: if non-empty, when `not has_frames` and `norm(on_screen_text)` is not a substring of `norm(source_text)` (and `norm(on_screen_text).strip(' ."!?')` is not in `norm(source_text)`), clears `hook.on_screen_text = ""` and appends a problem string `"ungrounded on_screen_text"`. When `has_frames` is `True`, `hook.on_screen_text` is also added to `num_src` if it matches `frame_texts` or `source_text`.
- Every prose field: `concept`, `format`, `viral_driver`, `hook.visual`, `hook.audio`, `hook.why`, `reward.what`, `ending`, `sound_off`, `borrow`: must be a string (non-strings become `""`), checked for number and currency grounding both before and after trimming to at most 400 chars (`decide.grounded_numbers` plus strict grounding for any explicit `$`/`€`/`£` amount including `<= 20`). If ungrounded, the field is cleared to `""` and a problem string naming the field is appended to `problems`.
- `retention`: up to 5 strings; each string with ungrounded numbers/currencies against `num_src` is dropped and logged in `problems`.
- `beats`: up to 8 dicts `{"t": float, "what": str}` sorted chronologically by `t`:
  - `t` must be an `int` or `float` (not `bool`), finite, `>= 0.0`, rounded to 1 decimal (`-0.0` normalized to `0.0`); invalid `t` drops the beat and appends a problem.
  - `what` must be a non-empty string passing number and currency grounding against `num_src`; if ungrounded, the beat is dropped and a problem is appended.
- Returns `(cleaned_breakdown, problems)`.

### 6. Storage, `analyze_item`, `enrich_references_result`, and CLI

- `ensure_table(db)` creates `viral_analyses(item_id TEXT PRIMARY KEY, run_id INT, analyzed_at INT, payload TEXT)` idempotently without altering existing tables.
- `analyze_item(db, run_id, item: dict, video_path: str | None = None, niche_label: str = "", force: bool = False) -> dict`:
  - Returns cached `why_viral/1` dict from `viral_analyses` when present, error-free, `not force`, and `video_path is None`.
  - Computes `hook_score = score_hook_text(...)` from `hook.quote` / `description.hook_quote` / `description.onscreen_text[0]`, falling back to `title` or `text` with caption `#hashtag` tags and emojis stripped.
  - Computes `signals = extract_ffmpeg_signals(video_path)` when `video_path` is provided (`FileNotFoundError` propagates; corrupt/unreadable container `RuntimeError` degrades gracefully to `{"status": "error", "error": ...}`), else `{"status": "not_extracted"}`.
  - Extracts frames (`dense 0.5s` hook frames `0..2.8s` + cut-boundary/body frames in memory via `ffmpeg image2pipe` when `video_path` is provided, else `describe.frames_for(item)`), calls `llm.chat` (`stage="why_viral"`, falling back cleanly to deterministic empty breakdown with `payload["error"]` if the LLM call fails or returns no JSON/breakdown, and never caching failed/empty replies into `viral_analyses`), runs `ground_breakdown` + `compute_scorecard`, records grounding drops via `db.ground(db, run_id, "why_viral", problem, detail)`, saves valid analyses to `viral_analyses`, and returns the `why_viral/1` dict.
- `enrich_references_result(db, run_id, result: dict, force: bool = False) -> dict`:
  - Attaches `"why_viral"` (`why_viral/1` dict) to each entry in `result["references"]` (strong references). If `signals["status"] == "extracted"`, also populates the reference's `cuts` field (`status: "extracted"`, `cut_times`, `shot_lengths`). Leaves `schema == "references/1"` intact (`RES-1.5` compatible).
- CLI subcommand in `researcher/__main__.py`:
  - `python3 -m researcher why-viral <target> [--niche "..."] [--force] [--out FILE]`
    - If `<target>` is an existing `.json` file with `"schema": "references/1"`, loads it, enriches `references` via `enrich_references_result`, writes `--out` (or prints JSON), and exits `0`.
    - If `<target>` is an existing video file on disk, runs `extract_ffmpeg_signals` + frame sampling + `score_hook_text` + LLM breakdown without modifying or copying the video file, writes `why_viral/1` JSON to `--out` (or stdout), and exits `0`.
    - If `<target>` is a stored `item_id` (or canonical URL present in `items`), loads the item from `store.sqlite`, runs `analyze_item`, writes `why_viral/1` JSON to `--out` (or stdout), and exits `0`.
    - Missing/unknown target exits `1` with a plain error message.
- Optional `--why-viral` flag on `python3 -m researcher niche ...`:
  - Default is `False` (all existing `niche` calls and tests behave identically).
  - When `--why-viral` is passed, enriches `result["references"]` via `why_viral.enrich_references_result` (attaching `why_viral/1` breakdowns, archetype analysis, small-creator replicability bonuses, and comparative soft-Elo viral rank) before writing output JSON.

### 7. Consumer-Scale Signals & Archetypes Integration

- **Consumer-Scale Guardrails (`researcher/scale_signals.py`):** `why_viral.py` delegates subtitle/transcript parsing (`_extract_spoken_hook_safe`, `compute_speech_metrics`, `save_transcript_to_db`) and consumer-scale signal extraction (`extract_scale_signals`) to `scale_signals.py`. Under `SCALE_PROFILE` (`MAX_CONCURRENT_PROBES = 3` via `_PROBE_SEMAPHORE`, `MAX_PROBE_TIMEOUT_SEC = 8.0`, `MAX_LOCAL_PROBE_SECONDS = 15.0`, `zero_gpu = True`, `allow_remote_video_download_default = False`), remote URLs are never downloaded when `consumer_scale=True` and missing `ffmpeg`/local media falls back to `zero_compute_metadata` in `< 5 ms/item`.
- **4 Target Archetypes & Excluded Formats (`researcher/archetypes.py`):** `why_viral.py` aligns scoring and breakdown mechanics with the 4 concrete archetypes (`ugc`, `talking_head`, `product_demo`, `viral_clip`) and excludes `skit`, `visual_montage`, and `generic_viral_junk` via `archetypes.detect_excluded_format`.
