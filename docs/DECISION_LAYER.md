# Decision layer

Input: one niche. Output: up to 10 real reference videos with links, stored numbers and a reason, or "not enough evidence".
Code decides everything a formula can decide. A model only answers "does this video fit the niche?" and describes frames.

## Flow

```
niche -> free sources (cache first) -> measure (upstream formulas)
  loop: pool good enough? -> stop | else one more paid search -> measure
-> dedupe -> numeric gate -> light model: fit 0 to 5 from caption (batches of 20)
-> shortlist -> describe with real frames (upstream stage 4)
-> stronger model: only uncertain shortlisted videos, at most 10
-> link check -> recommend -> out/references.json -> independent check against the store
```

## What upstream does about keys (checked in code)

`llm._key()` takes `LLM_API_KEY` first. `collectors/social.py` calls only publik's `POST /social` with `account.publik_key()`.
So paid search had no bring-your-own-key path, and `max_usd_per_run` was an estimate made before the calls, with no record across runs.

## Public contract

All money is an integer number of micro-USD (1 USD = 1_000_000). All functions in `decide` are pure: same input, same output, no clock, no network.

### `researcher/spend.py`

- `class SpendLimit(RuntimeError)`
- `class Ledger(path, total_cap_micros, run_cap_micros=None)`: append-only JSON Lines file, shared by threads and processes (file lock).
  - `reserve(max_micros, note="") -> str`: atomically records a reservation and returns its id. Raises `SpendLimit`, and records nothing, when
    `committed() + max_micros > total_cap_micros`, or when this Ledger object's own commitments would pass `run_cap_micros`. `ValueError` for a negative or non-integer amount.
  - `settle(rid, charge_micros)`: records the real charge. Each reservation settles once; an unknown or settled id is a `ValueError`; a negative or non-integer charge is a `ValueError`. A charge above the reservation is recorded in full (truth first).
  - `committed() -> int`: sum over reservations of (charge if settled, else the reserved maximum). Read from the file, so a crash or a new process never forgets money.
  - `spent() -> int`: sum of settled charges. `remaining() -> int`: `max(0, total_cap_micros - committed())`.
  - A line that cannot be parsed makes every method raise `SpendLimit` (fail closed).
  - No key and no header value is ever written.
- `paid_call(ledger, max_micros, fn, note="")`: reserve, call `fn()` which returns `(result, charge_micros)`, settle, return `result`. When `fn` raises `NotCharged` (a subclass of RuntimeError in this module) settle 0 and re-raise. On any other exception leave the reservation open (the money may be gone) and re-raise. `fn` is never called when the reservation is refused.

### `researcher/providers/`

- `class SearchProvider`: `name`; `platforms` (tuple); `max_cost_micros(platform, limit) -> int` (upper bound of one search); `search(platform, tag, limit) -> (items, charge_micros)`. Items have the upstream collector shape.
- `get_provider(env=None) -> SearchProvider | None`: `SEARCH_PROVIDER` in {`publik`, `apify`, `none`}. Not set: `apify` when `APIFY_TOKEN` or `SEARCH_API_KEY` is set, else `publik` when `account.publik_key()` gives a key, else None. An unknown name is a `ValueError`. A chosen provider with no key is a `RuntimeError` that names the missing variable and never contains a key.
- `publik`: upstream behaviour moved behind the interface.
- `apify`: `APIFY_TOKEN` or `SEARCH_API_KEY`. Actors `apify~instagram-hashtag-scraper` and `clockworks~tiktok-scraper` through `run-sync-get-dataset-items`, token in the Authorization header only, `maxTotalChargeUsd` = the reserved maximum, so the vendor also refuses to pass it. The answer does not carry the real charge, so the charge is the reserved maximum (never under-counted).

### `researcher/search_cache.py`

- `key(platform, tag, limit) -> str`: tag is case folded, leading `#` and outer spaces removed. Same key for the same search.
- `get(db, platform, tag, limit, ttl_seconds, now) -> (items, fetched_at) | None`: a stored search of the same platform and tag, with stored limit >= limit, and `0 <= now - fetched_at < ttl_seconds`. Newest wins.
- `put(db, platform, tag, limit, items, now)`.
- A cached item keeps its first `fetched_at`: a cached number is never shown as a fresh one, and never makes a velocity.

### `researcher/decide.py`

A video is a dict: `id, platform, url, author, title, text, published_at, fetched_at, views, likes, comments, shares, saves, outlier (or None), baseline_n (int, 0 when none), age_days, perf`.
A judgement is a dict: `relevance (int 0..5), sure (float 0..1), reason, source ("light" or "strong")`.

- `canonical_url(url) -> str`: scheme https, lower-case host without `www.`/`m.`, no query, no fragment, no trailing slash; `youtu.be/X` and `youtube.com/watch?v=X` and `/shorts/X` give `https://youtube.com/shorts/X`; instagram `/reels/X`, `/p/X`, `/reel/X` (also after a user name) give `https://instagram.com/reel/X`.
- `dedupe(videos) -> list`: one video for each canonical URL, and one for each (platform, lower-case author, normalised caption) when the caption has 20 or more characters. Groups are the connected components of these two relations. Each group keeps the one with the most views (None counts as -1), then the smallest id. Keeps input order of the kept ones. Input ids are unique.
- `lift(video) -> float`: 0.0 when `outlier` is None, or `outlier <= 1`, or `baseline_n < 3`. Else `log2(outlier) * n / (n + 4)`.
- `gate(video) -> (bool, str)`: numeric gate, no model. Fails with a reason when views, published_at, fetched_at or url is missing, age_days > 60, views < 1000, or the video is not shown to work: needs `outlier >= 2 and baseline_n >= 5`, or, when there is no outlier at all (`outlier is None`), `views >= 100_000` ("views only", weaker).
- `confidence(video, judgement) -> float` in 0..1: `0.5 * base + 0.2 * reach + 0.3 * fit`, `base = n/(n+4)` when outlier is known else 0, `reach = min(1, log10(1+views)/6)`, `fit = clamp(sure) * relevance/5`. Rounded to 3 places. No judgement: fit = 0.
- `level(c)`: "high" when c >= 0.75, "medium" when c >= 0.5, else "low".
- `score(video, judgement) -> float`: `(relevance/5)**2 * strength * recency`, `strength = 0.5 + 0.5 * min(1, lift/5)`, or 0.5 for a "views only" video, `recency = 0.5 + 0.5 * 0.5**(age_days/21)`. Fit leads and performance orders: a relevance 5 video at 2x beats a relevance 3 video at any outlier of the same age. A video without a judgement, or with relevance 0, scores 0.
- `uncertain(judgement) -> bool`: None, or sure < 0.6, or relevance in {2, 3}.
- `to_analyse(videos, judgements, k) -> list of ids`: which videos get the expensive frame description. Gated videos whose light judgement is missing or has relevance >= 2, best first by (score with relevance max(relevance, 3) and 3 when missing), ties by id, at most 2k.
- `to_escalate(ids, judgements, cap=10) -> list`: the uncertain ones, in the given order, at most cap.
- `recommend(videos, judgements, links_ok, k=10, max_per_author=2, max_per_format=4, formats=None, min_refs=3, min_authors=2) -> dict` with `status`, `why`, `references` (list of {id, score, confidence, level}), `rejected` (id -> reason for every video not in references).
  - Eligible: gate passes, `links_ok.get(id) is True`, judgement present with relevance >= 3, and confidence >= 0.5, or >= 0.3 for "views only".
  - Greedy by (-score, id) under the author and format caps. `formats` maps id -> label; None or "" is not capped.
  - status: "ok" when k references; "partial" when min_refs <= n < k; else "not_enough_evidence" and `references` is empty (what there was goes in `rejected` with the reason "only N strong references, M accounts: not enough evidence", the same text as `why`, see ruling 37). Fewer than min_authors different authors is also "not_enough_evidence".
  - A video gets the first reason that applies, in this order: gate, no judgement, relevance, confidence, link not checked (id not in links_ok), link check failed, caps, outside top k.
- `next_search(state) -> dict`: `{"action": "search", "platform", "tag", "why"}` or `{"action": "stop", "why"}`. `state`: `k`, `pool` (count of distinct videos that pass the gate and are not judged off niche), `queries` (list of {platform, tag, max_micros}), `done` (list of {platform, tag, found, passed, changed}), `remaining_micros`, `limit`.
  Rules in order: stop when pool >= 3k; only queries not done and with max_micros <= remaining_micros (none left: stop); drop platforms whose last two done searches on that platform both have changed == 0 (none left: stop, "last two searches changed nothing", see ruling 48); expected = limit * (passed_p + 1) / (found_p + 10) for platform p; only queries with expected >= 0.5; none left: stop. Choose the largest expected/max(1, max_micros), ties by list order.
- `grounded_reason(reason, source_text) -> str`: "" when the reason has a number (digits, also with , . % x k m) that is not in source_text as a number, else the trimmed reason, at most 300 characters.
- `apply_judgements(reply, asked_ids, sources, source) -> (dict, problems)`: accepts only a list of dicts whose id is in asked_ids (first one wins); relevance must be an int or an integral float and is clamped to 0..5, a bool or other value is dropped; sure is a number clamped to 0..1, 0.0 when missing or not finite; the reason goes through grounded_reason with sources[id]. Each drop gives one problem text.
- `select_creators_for_baseline(candidates, judgements=None, max_creators=2, already_baselined=None) -> list[str]`: picks up to `max_creators` promising IG/TikTok authors lacking a creator baseline (`baseline_n < 5`) for targeted Apify creator-feed backfill, prioritizing breakout view counts and archetype fit.
- `editor_rank_score(video, judgement=None, *, archetype=None) -> float`: additive small-creator & archetype-aware ranking score combining reach, creator outlier lift, `archetype_outlier`, `views_to_followers`, `breakout_score`, creator-size-tier multiplier, relevance, and archetype weight.

### `researcher/account.py` (social hashtag normalization)

- `clean_social_hashtags(tags, label="", *, max_tags=8, preserve_long=False) -> list[str]`: normalizes social hashtags to lowercase alphanumeric tokens without `#` or punctuation. Caller-provided tags keep `3..22` characters (`<= 40` when `preserve_long=True`), dropping concatenated multi-word junk (`> 22` chars). When fewer than 4 usable tags survive, `_synthesize_hashtags_from_label` generates crisp `3..20` char fallback root/domain/modifier tags from `label` and dropped phrase tokens.

### `researcher/niche.py` and the command

`python3 -m researcher niche "fitness coaching for busy dads" --tags a,b --queries "q1;q2" --accounts x,y [--app cue] [--k 10] [--max-usd 2] [--free-only] [--content-type auto|ugc|talking_head|product_demo|viral_clip] [--demo-submode ...] [--why-viral] [--out FILE]`
With no tags and queries, upstream `make_profile` writes the search words (they only steer the search) and runs social tags through `account.clean_social_hashtags`.
`--max-usd` can only lower the limit. The total limit is `social.max_usd_total` in config (default 25), counted over all runs in `out/spend_ledger.jsonl`.
During Apify paid search, `niche.py` runs budget-gated **creator baseline backfill** for up to 2 promising Instagram creators (`apify.instagram_creator_reels`, 12 items) and up to 2 promising TikTok creators (`apify.tiktok_creator_videos`, 12 items) chosen by `decide.select_creators_for_baseline`, enabling true per-creator `baseline_median` and `outlier` ratios on IG and TikTok.

### Result: `out/references.json`, schema `references/1` (v5 additive contract)

```
{schema: "references/1", niche, generated_at, status, why, k,
 content_type {requested, resolved, submode, ...}, demo_submode,
 spend {paid_search_micros_this_run, paid_search_micros_total, cap_micros, llm_calls},
 decisions [{action, platform, tag, why}], sources [{source, ok, count, error}], rejected {reason: count}, grounding [{problem, detail}],
 references [{rank, id, platform, url, link_checked_at, author, title, published_at, fetched_at, duration_seconds, language, language_mark,
   numbers {views, likes, comments, shares, saves, age_days, outlier, outlier_basis, baseline_n, baseline_median, pace, engagement,
            author_followers, views_to_followers, creator_size_tier, archetype_outlier, small_creator_breakout, breakout_score},
   hook {quote, source, type}, beats [..], format {label, visual}, what_happens,
   reason {why_it_works (code, from stored numbers), fit (model words, grounded or ""), relevance, [model_relevance], judged_by},
   confidence {value, level, limited_by},
   audio {status: "not_extracted", transcript: null, music: null, speech: null},
   cuts {status: "not_extracted" | "extracted", cut_times, shot_lengths, caption_changes},
   [why_viral {schema: "why_viral/1", ...}]}],
 loosely_related [ ... same reference shape, relevance == 3 ... ]}
```
`niche.check(db, result) -> list of problems`: every id, url, `language_mark`, required number, and present optional v5 number (`author_followers`, `views_to_followers`, `creator_size_tier`, `archetype_outlier`, `small_creator_breakout`, `breakout_score`) is equal to the store, and every reference has a link check of this run that passed. A problem fails the command.

## Model use

`judge` (light) and `judge_strong` are stage names in `models` of the config, so `LLM_MODEL_JUDGE` and `LLM_MODEL_JUDGE_STRONG` work like upstream.
`LLM_COMMAND`: optional. A local program gets the chat request JSON on stdin and prints the reply text. For local models and test rigs.
`max_llm_calls` (default 80 for one niche run) is a hard count. After it, missing judgements mean "not recommended".

Functions of `researcher/niche.py` used by tests:
`build_result(db, run_id, niche_label, recommendation, judgements, links, spend, decisions, now) -> dict` and `check(db, result) -> list`.
`recommendation` is the return of `decide.recommend`, `judgements` is id -> judgement, `links` is url -> bool, `spend` is the schema's spend dict, `decisions` a list.

## Rulings (orchestrator, after the first test round and the first real run)

1. Booleans are not money: `reserve(True)` and `settle(rid, False)` raise ValueError. Negative caps raise ValueError. Blank or non-record lines are corrupt (fail closed).
2. `run_cap_micros` counts this Ledger object's committed money: a lower settled charge frees room.
3. `key` includes the limit. Outer spaces and all leading `#` are removed.
4. `db.upsert_item` uses the item's `fetched_at` when it has one.
5. Dedupe uses `text`, else `title`; author compare is case-insensitive everywhere. Videos with an empty author and the same long caption are merged.
6. `gate` fails a known outlier with baseline_n < 5, whatever the views. A negative age counts as 0 in `score`.
7. `1,500` = `1500` = `1.5k`. The first valid entry for an id wins. A reason that is not text becomes "".
8. `grounded_reason` returns at most 300 characters; a cut that ends in a space is trimmed, so it can be shorter.
9. The sources for the number check hold fetched text and text read from frames only. Words that a model wrote (what_happens, beats) are never a source for a number.
10. The pool for `next_search` is counted after the light judgement: gated videos whose light relevance is >= 2. New videos are judged inside the loop, so off-niche hits never stop a search early. No light judgement yet, because the model failed: the video counts.
11. The YouTube median includes the video itself when it is in the list, so the text never says "other Shorts".
12. When a YouTube channel feed fails, the exact upload time, views, likes and comments come from the video page (yt-dlp, no download) for at most 4 Shorts of the channel: those with list views >= 2 x the channel median and >= 1000, most views first. No exact time: not used.
13. Locks work on Windows too (`util.run_lock`).
14. The free TikTok source reads only the named accounts. With no accounts it is not called.
15. `util.run_lock(path=None)` is a context manager. It refuses at once with BlockingIOError (at the call or on entry) when another process holds the lock.
16. A free source result goes into the cache only when it is healthy: it has items, and at most a quarter of its channel, account or tag reads failed. A poor result is used for this run and is fetched again in the next one.
17. `not_enough_evidence` is an honest answer, so the command exits with 0. When model calls failed, `why` says so: "... (N model calls failed)".
18. yt-dlp gives no view counts for YouTube Shorts lists since December 2026. When a list entry has none, the count comes from the same public page (`/shorts` of the channel, or the hashtag page): `accessibilityText` "..., 30 million views - play Short". These counts are rounded, so they are used for the median and for choosing channels only. `video.shorts_page_views(html) -> dict` (id -> int) reads them: "1,234 views", "12K views", "1.2 million views", "2 billion views", "1 view", "No views" = 0. Text that does not match gives no entry. `outlier_basis` then says "rounded".
19. Provider details. `apify.max_cost_micros` = limit x 2600 (Instagram) or x 5000 (TikTok); `maxTotalChargeUsd` and `maxItems` are URL query parameters; HTTP 400, 401, 402, 403, 404 and 429 raise NotCharged, everything else keeps the reservation open. Fields: Instagram shortCode (id "ig:" + shortCode), url, caption, timestamp, ownerUsername, videoDuration, videoPlayCount, likesCount (-1 = hidden = None), commentsCount, sharesCount; TikTok id ("tt:" + id), webVideoUrl, text, createTimeISO, authorMeta.name, videoMeta.duration, playCount, diggCount, commentCount, shareCount, collectCount. Items with no id or url are skipped, more than `limit` items are cut. `publik.max_cost_micros` = limit x 5000 or x 10000; HTTP 401, 402, 403 and 503 raise NotCharged.
20. `niche.check` wants a passed link check with `checked_at >= runs.started_at` and `link_checked_at` equal to it.
21. A reply with no usable JSON list counts as a failed model call (ruling 17).
22. The niche command never signs in and never registers a key by itself. With no LLM_COMMAND, LLM_API_KEY or stored publik key it stops before any fetch, exit code 1, and says which of these to set or to run `python3 -m researcher signin`. Tests never reach the real home folder or the network.
23. Wider free round. When the pool of ruling 10 is below 3k after the first free round, the niche command reads YouTube once more, wider, before any paid search: `video.youtube(db, wide=True)` takes up to 24 channels per niche from the hashtag pages and up to 20 new channels per search query, 60 entries per hashtag page, and skips channels already read in this run. It is recorded in decisions as {"action": "search", "platform": "youtube", "tag": "", "why": "free, wider: pool N < 3k"}. It runs at most once for a run, also with --free-only, and is cached like the first round under its own key. `video.youtube(db)` alone keeps the old behaviour.
24. The YouTube channel feed gives 0 likes for videos that have likes. A feed like count of 0 is stored as unknown (None), never as 0.
25. Fit means the same as upstream: the topic or the audience of the video is the same as the niche, so a creator in this niche can learn from it. Scale in both prompts: 5 = same topic and same audience; 4 = same topic, and this audience would watch it; 3 = close topic for the same audience, or the same topic for a wider audience; 2 = only loosely related; 1 = weak; 0 = off niche or not in English. Views are never part of the question.
26. Every final judgement of a run is stored in `evals` (run_id, video id, niche slug, relevance, reason, angle = "light" or "strong").
27. Upstream divides by max(median, 100). When the median is below 100 the text must say so: `outlier_basis` "views / 100, because the median of the channel's last N Shorts is only M (rounded)" (TikTok: "... of N other videos of the account is only M"), and `why_it_works` "42.3x a floor of 100 views, since the median of this channel's last 19 Shorts is only 5; ...". The outlier number stays.
28. Numbers in `what_happens` and the beats: a number above 20, or one with a comma, %, k, m or x, must be in the fetched text or in text read from a frame (only with `_frames` > 0). Otherwise `what_happens` becomes "" and the beat is dropped, and it is logged. Small counts such as "3 exercises" are allowed. When a hook quote is removed, `hook_source` becomes "none". The niche result applies this to old stored descriptions too.
29. Arguments are checked before the run row, the lock and any fetch: `--max-usd` must be finite and >= 0, an unknown `--app` or an unknown or keyless `SEARCH_PROVIDER` stops with one clear line on stderr and exit code 2 (not with --free-only for the provider). Keys of only spaces count as missing, and outer spaces of keys are removed. When the model gives no search words, the command says so in one line, exit code 1, no traceback.
30. `niche.check` also finds: relevance below 3, more than 2 references of one author, more than 4 of one non-empty format label, a number in `reason.fit` that is not in the stored title, text, author, or frame text of the video, and a status that does not fit the number of references.
31. `--k` must be at least 3 (the smallest honest set, `min_refs`): a smaller value stops with one clear line on stderr and exit code 2, like the checks of ruling 29, instead of a run that can only answer "not enough evidence".
32. (dispute on ruling 28, the test was wrong) The rule for hook quotes stays as in upstream: with `_frames` > 0, a quote the model marks with `hook_source` "frame" is kept, also when it is not repeated in `onscreen_text`. With `_frames` = 0 such a quote is removed and `hook_source` becomes "none". Known limit: a quote from a frame rests on the word of the model.
33. (from the second tester round, adds to ruling 28) A decimal number such as 3.5 always needs a source; only whole numbers 0 to 20 are free. A hook quote that is kept as read from a frame (`_frames` > 0) is frame text too, so its numbers are a source for `what_happens` and the beats. Empty or blank entries of `onscreen_text` never match a quote: a quote marked "caption" that is not in the fetched text and not in a real on-screen text is removed, and `hook_source` becomes "none".
34. (written down after the mutation run; the code already behaves so) Provider answers, per status. Apify: each of HTTP 400, 401, 402, 403, 404, 429 raises `spend.NotCharged`; any other error status (405, 408, 430, 500, 502, 503) raises a RuntimeError that is not NotCharged; a success answer is status 200 or 201 with a JSON list, any other 2xx status (202, 204) raises RuntimeError. Publik: each of HTTP 401, 402, 403, 503 raises `spend.NotCharged`; any other status that is not 200 (400, 404, 429, 500, 504) raises a RuntimeError that is not NotCharged; the error text holds "HTTP <status>" and the message of the server, for the body shapes {"error": {"message": m}}, {"error": m} and a body that is a JSON string (a body that is not JSON is dropped by the upstream HTTP helper, so only the status is shown). A 200 answer with a truthy "error" raises a RuntimeError with "publik error" and the message. `charge_micros` of a publik answer: missing means 0; a whole number >= 0 (0 too) is taken as it is; a negative number, a bool, a float or a string means the reserved maximum `max_cost_micros(platform, limit)`.
35. (written down after the mutation run; the code already behaves so) `social.collect(slugs)`: when the first search of a round is refused without a charge and the text names HTTP 401, 402, 403 or 503 (bad key, no balance, service off), the whole round stops with a RuntimeError holding that text and no further search is asked. The same refusal on a later search, or a NotCharged with another status (HTTP 404, 429) on the first search, is only listed in the fails and the round goes on. When the run limit lets only `len(todo)` of `wanted` searches in, the fails hold exactly one line "N searches left out by the spend limit (social.max_usd_per_run)" with N = wanted - len(todo), and no such line when nothing is left out. `social.jobs(slugs)` with no provider given asks `get_provider()` for the configured one.
36. (written down after the mutation run; the code already behaves so) A video without a known `age_days` fails the gate. `links_ok` that is missing or empty means no link was checked, so nothing is recommended. `canonical_url` cuts anything after the id of a Short, and leaves other Instagram paths (such as `/user/photo/X`) as they are.

### Strong references only (second owner review, 16 December 2026)

These rulings replace earlier text where they differ (eligibility in `recommend`, `confidence`, `uncertain`, rulings 10, 23 and 30, the schema).

37. **Strong means relevance 4 or 5** (`decide.STRONG_RELEVANCE = 4`). Only strong videos are `references`, and only they count for `status`, `why`, `min_refs` and `min_authors`. `recommend` has a new key `loosely_related` (list of {id, score, confidence, level}, same order rule): videos with relevance exactly 3 that pass the same gate, confidence and link rules. It has its own author and format caps and at most k entries; what is over them goes to `rejected` with the same reasons as for references. Relevance below 3 is rejected with "relevance < 3". The loose list is also given when the status is "not_enough_evidence". `why` speaks of strong references: "10 strong references from 7 accounts" (ok); "4 of 10 strong references from 4 accounts" (partial); "only 2 strong references, 2 accounts: not enough evidence"; with a loose list of n > 0 it ends with "; n loosely related listed apart". The "(N model calls failed)" part comes last.
38. **Confidence is capped.** `confidence` is at most 0.74 (so `level` is never "high") when relevance <= 3, when there is no judgement, or when the outlier rests on a channel median that is unknown or below 500 views (`decide.MIN_HIGH_MEDIAN = 500`; exactly 500 is not capped). A video has the new key `baseline_median` (number or None). Why 500: the gate asks for 2 x the median and for at least 1,000 views. Below a median of 500 the fixed 1,000 views decide and not the comparison with the channel, so one lucky share is enough to pass. New pure function `decide.confidence_limits(video, judgement) -> list of str`, empty when nothing caps: "relevance 3 is only loosely related" (with the real relevance), "no judgement", "channel median 199 is below 500 views", "channel median unknown". A video without any outlier ("views only") has no median reason. The result holds the list as `confidence.limited_by`.
39. `measure.videos` stores the median as `baseline_median` in the score parts for YouTube and TikTok, when there is an outlier. For older runs without it, niche reads it from the `outlier_basis` text (both wordings, the floor of 100 too). `numbers.baseline_median` is in the result and checked against the store like the other numbers.
40. **Schema.** `references/1` gets `loosely_related`: entries with the same shape as references, own ranks from 1. `niche.check` also finds: a reference with relevance outside {4, 5}, a loose entry with relevance other than 3, an id in both lists, a `level` that is not `decide.level(value)`, a "high" level where ruling 38 caps, a missing `loosely_related` list. All the store, link, number, cap and empty-field checks hold for both lists.
41. **The border is checked twice.** `uncertain` is now: no judgement, or sure < 0.6, or relevance in {3, 4}. Both prompts say: 4 and 5 need the topic of the niche itself, shown or taught in the video; hashtags and a similar audience alone are not enough; when in doubt give the lower number. The niche command escalates at most 2k videos.
42. **Precise before wide.** The pool of ruling 10 counts strong videos only: gated with light relevance >= 4, or without a judgement because the model failed. When it is below 3k after the first free round and the niche has YouTube words, the niche command asks the light model once (stage "profile") for exact YouTube search phrases, with the titles of at most 8 strong videos as good examples and at most 8 of relevance 2 or 3 as too broad (amended 17 December: the good examples are the gated strong videos by `decide.score` from high to low, ties by id; the too broad ones are the gated videos of relevance 2 or 3 by views from high to low, ties by id; relevance here is the one used for decisions, so after ruling 47), then reads YouTube with these phrases only: `video.youtube(db, wide=True)` while the active profile has `youtube_queries` = the phrases and no hashtags and no channels. Decision: {"action": "search", "platform": "youtube", "tag": "<phrases joined with '; '>", "why": "free, precise: strong pool N < 3k"} (N and 3k as numbers). `niche.clean_queries(value) -> list` is pure: from any JSON value it keeps at most 6 distinct phrases (case-insensitive) of 2 to 8 words and at most 80 characters, outer and double spaces removed, no line breaks or control characters. No usable phrase or a failed call: no precise round, and the failed call counts as in ruling 17.
43. The wide round of ruling 23 comes after the precise one and only when the strong pool is then below k ("free, wider: strong pool N < k"). Each of the two runs at most once, also with --free-only. Nothing is ever filled up with loose videos.
44. **Recompute without fetching.** `python3 -m researcher niche --recompute RUN_ID [--k N] [--out FILE]` applies the present rules to a stored niche run: stored items, snapshots, scores, judgements, descriptions and link checks. It makes no network request, no model call and no paid search, needs no model key, and adds no run row. `decisions` is one entry {"action": "recompute", "platform": "", "tag": "", "why": "from stored run N: no search, no model call"}, `spend` holds that run's numbers with `llm_calls` 0, k comes from --k, else the stored run, else 10. The new table `judgements(run_id, item_id, relevance, sure, reason, source)` is written by every niche run and read here; for runs without rows in it `evals` is used with sure 0.0 (unknown is never invented). A RUN_ID that is not a finished niche run: one line on stderr, exit 2. With --recompute the niche words and the search options are not needed.
45. **No reference on the word of a caption alone.** `uncertain` (replaces ruling 41 here): no judgement, or sure < 0.6, or relevance >= 3. So a light 5 gets the second look too, with the frame description, and the second judgement replaces the first one, up or down. The strong prompt says: what the frames show wins where it contradicts the caption. Reason: in the run of 16 December a video of sled pushes on gym turf had a light 5 as "at home". When the second call fails, the light judgement stays and `reason.judged_by` says "light".
46. **Status can be checked from the file.** The result written by the niche command holds `k` (the number asked for). When `k` is there, `niche.check` also finds: k that is not a whole number of at least 3, more references than k, status "ok" with fewer than k references, and another status with exactly k references. The number of failed model calls (failed and unreadable replies) is stored in `runs.stats.failed_calls`, so `--recompute` gives the same "(N model calls failed)" as the run itself.
47. **The platform's own language mark.** Reason: on 16 December YouTube marked the one publikclip video that was strong in every run as Hindi ("hi"), while the model, which sees only stills and captions, called it English. Nobody heard the audio, so the mark is evidence, not proof: it keeps a video out of the references, not out of sight.
  - Reading. After the second judgement and before the link check, the niche command reads YouTube's own mark for gated YouTube videos with final relevance >= 3 whose item has no key `platform_language` in `extra` yet: best score first, at most 3k reads in one run, 4 at a time, one `util.ytdlp_json(["--skip-download", url], timeout=60)` each. The value of the field `language` is stored in `items.extra.platform_language`: the string as given, or null when the answer has no usable string (missing, empty, "NA", "none"). An answer that is not a JSON object (null, a list, a number) is a failed read (amended 17 December). When the read fails nothing is stored (so a later run tries again) and the run goes on; the count of failed reads is one line in `sources` ({"source": "youtube language", "ok": true when no read failed, "count": reads that succeeded, "error": "N reads failed" or ""}), and that line is only there when at least one read was tried. TikTok and Instagram are not read. `--recompute` reads nothing and uses what is stored.
  - Decision. New pure function `decide.foreign_mark(video) -> str or None`: the stored mark when it is a non-empty string whose main part (before the first "-" or "_", case ignored, outer spaces removed) is not "en"; else None ("en", "EN", "en-US", "en_GB", null, missing, a number: None). A video with a foreign mark is judged as relevance min(r, 3) for every decision (references, loose list, rejected reason, score, confidence and its caps, status, why); the stored judgement and `evals` keep the model's own number. So it can be loosely related at most, never a reference. `decide.confidence_limits` adds "the platform marks the language as <mark>" (the mark as stored) for such a video, after the relevance reason.
  - Result. Every reference and loose entry has `language_mark`: the stored mark, or null. `reason.relevance` is the number used for the decision; for every video with a foreign mark `reason.model_relevance` holds the model's own number, also when that is 3 (only then). A mark that is empty after removing outer spaces counts as no mark; `foreign_mark` returns the mark as stored, outer spaces included. "NA" and "none" are matched with case ignored.
  - `niche.check` also finds: a reference with a foreign `language_mark`; a loose entry with a foreign mark whose `limited_by` lacks that text; a `language_mark` that differs from the store.
48. **Per-platform two-strike stop in `next_search`.** Reason: Instagram hashtag searches are cheaper than TikTok ($0.039 vs $0.075), so `next_search` tries two Instagram tags first; stopping globally when the last two searches overall had `changed == 0` starved TikTok before a single TikTok tag was ever tried.
  - Platform `p` is stalled iff at least two `done` entries have `platform == p` and the last two `done` entries for `p` both have `(changed or 0) == 0` (a later `done` entry on `p` with `changed > 0` clears the stall).
  - Order in `decide.next_search(state)`: (1) if `pool >= 3 * k`, stop (`"pool full ({pool} >= {3 * k})"`). (2) Filter `queries` to undone entries with numeric `max_micros <= remaining_micros`; if none, stop (`"no affordable undone queries"`). (3) Remove queries whose `platform` is stalled; if none remain, stop (`"last two searches changed nothing"`). (4) Compute `expected = limit * (passed_p + 1) / (found_p + 10)` for each remaining query, keep `expected >= 0.5` (if none, stop with `"expected yield below 0.5"`), and choose the largest `expected / max(1, max_micros)`, ties by list order.

