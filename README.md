# organic-content-researcher

One command makes a "Hot now" page. The page shows the short-form video formats and the news that are hot now, and ranks them for each app. A person uses the page to decide what to post. Research only: no editor, no auto-post.

Each item on the page is real. It has a source link that opens and numbers from the fetch. An LLM describes real videos and judges relevance. It never adds an item or a number.

## Run

```sh
./setup.sh                    # one time: installs yt-dlp and ffmpeg with Homebrew when they are missing
python3 -m researcher serve   # then open http://localhost:8765/
./run.sh                      # the same run from the terminal: fetch, score, describe, group, evaluate, rank, build the page, verify
python3 -m researcher apps    # the list of apps; also: apps sync | add owner/repo | on SLUG | off SLUG | remove SLUG
python3 -m researcher status  # last runs and the number of passes in a row
python3 -m unittest discover tests
```

The bug button at the top right of both pages opens "Report a Bug". The report goes to the people who build the app. It holds only what the page shows: your text, your screenshots, your email if you give one, and the lines under "Also sent". The server on this computer adds the publik key of this app.

The page at `http://localhost:8765/setup` has 4 steps:

1. Sign in with publik.
2. Select the apps to research. Your publik apps appear in the list automatically.
3. Add a GitHub repo, if the project is not on publik.
4. Press Run now. Then open the Hot now page.

A run takes 8 to 18 minutes. The page is `out/hot-now.html`. The server listens on this computer only.

## What you need

| Thing | Why |
|---|---|
| Python 3.11 or later | No packages to install. Standard library only. |
| `yt-dlp` and `ffmpeg` on the PATH | Public list pages and video frames. Frames stay in memory. No video goes to disk. |
| A publik account (or your own keys) | Sign in with publik on the page, or set your own AI and search keys. |

To use a key of your own for the AI calls: set `LLM_API_KEY` and `LLM_BASE_URL` (an OpenAI-compatible chat API), or set `LLM_COMMAND` for a local model. For paid Instagram and TikTok search without a publik key, set `APIFY_TOKEN` or `SEARCH_API_KEY` (see "Bring your own search key" below).

## Find references for one niche

```sh
python3 -m researcher niche "fitness coaching for busy dads" --tags busydadfitness,dadworkout --queries "busy dad workout;fitness for dads"
python3 -m researcher niche --app cue --k 10 --max-usd 1
python3 -m researcher niche "home espresso" --tags espresso,coffee --free-only --out out/espresso.json
```

This command finds up to `k` reference short videos (default 10) for one niche and writes `out/references.json` (schema `references/1`). It does not sign in on its own: set `LLM_API_KEY`, `LLM_COMMAND` or `PUBLIK_API_KEY`, or run `python3 -m researcher signin` first.

- `--app SLUG`: use a built-in profile from `config/apps.json`.
- `--tags a,b`: comma-separated hashtags without `#`.
- `--queries "q1;q2"`: semicolon-separated YouTube search queries.
- `--accounts x,y`: comma-separated TikTok account handles.
- With no `--tags` and no `--queries`, an LLM builds the search words from the niche label.
- `--k N`: target number of references (default 10, smallest value 3).
- `--max-usd N`: lower the paid search limit for this run. `--max-usd 0` skips paid search.
- `--free-only`: skip paid search and use only free sources.
- `--out FILE`: output JSON file path (default `out/references.json`).
- `--why-viral`: enrich each strong reference with a Layer 2 `why_viral/1` breakdown, hook score, and scorecard before writing output JSON.
- `--recompute RUN_ID`: apply the present rules to a finished niche run again. It reads the stored data only: no fetch, no model call, no paid search, and no new run row. `--k` and `--out` still apply.

The run checks free sources first (YouTube Shorts, TikTok accounts, Instagram seed reels), scores them with stored numbers, runs paid searches only while the pool needs more videos, judges fit from captions, describes only the shortlisted videos with frames, has every shortlisted video that could be listed judged a second time by a stronger model that also sees the frame description (what the frames show wins over the caption), checks links fresh, and verifies every number against the store. If there is not enough evidence, it returns status `not_enough_evidence` with an empty list instead of padding with weak videos.

Strong and loosely related videos are kept apart. A strong reference has relevance 4 or 5: the topic of the niche itself is shown or taught in the video. A loosely related video has relevance 3. It is listed in `loosely_related`, is never counted toward the status, and never fills up the references. Relevance 2 or lower is rejected.

Free search runs in two steps when the strong pool is below `3k`. First, a precise YouTube round: the light model writes up to 6 exact search phrases for the niche, and YouTube is read with those phrases only. Then, if fewer than `k` strong videos are found, one wider free YouTube round runs (up to 60 additional channels, cached separately). Both run at most once per run, also with `--free-only`.

Confidence is at most 0.74 for a video that is loosely related, has no judgement, or whose channel median is unknown or below 500 views. Such a video can never show level "high". The result lists the reasons in `confidence.limited_by`.

## Analyze why a video went viral

```sh
python3 -m researcher why-viral out/references.json --out out/references-viral.json
python3 -m researcher why-viral path/to/reel.mp4 --niche "home espresso" --out out/viral.json
python3 -m researcher why-viral <item_id_or_url> --force
```

Layer 2 (`why_viral/1`, documented in `docs/WHY_VIRAL.md`) explains *why* a short video worked using deterministic hook scoring (`score_hook_text`), local `ffprobe`/`ffmpeg` technical signals for local video files (cut cadence, vertical check, loudness, silences; source files are never modified or copied), grounded multimodal shot-by-shot breakdowns (`viral_driver`, `share_trigger`, 3-channel `hook`, timestamped `beats`, `retention`, `reward`, `borrow`), and a 20-criterion 100-point creative scorecard. Results are cached in SQLite (`viral_analyses`).

## What to film, and how to edit it

```sh
python3 -m researcher discover --wide      # free: YouTube Shorts across 12 topics
python3 -m researcher read-formats --limit 400          # a model reads hits and misses, without seeing the views
python3 -m researcher format-library --build --assign   # shared structures, then one or none for each video
python3 -m researcher talk-types --limit 100            # a model sorts recent talking videos: camera, product, news
python3 -m researcher pick --talk-type news --niche ai_tools --json   # recent viral reels of that type, stored data only
python3 -m researcher diary --reel <id> --json   # one reel beat by beat: words, feeling, stress, pictures, sounds (docs/MCP.md)
python3 -m researcher sounds <folder>       # take in measured sound of Instagram reels (reels.jsonl, events.jsonl)
python3 -m researcher instagram            # free: newest reels of the Instagram creators already known, or --accounts a,b
python3 -m researcher edit-probe --limit 40 # measure cuts, silence and loudness of recent hits
python3 -m researcher refresh              # writes out/*.json and out/niche-research.html
python3 -m researcher serve                # http://127.0.0.1:8765/niche-research.html
python3 -m researcher match-edit --footage talking_head_selfie --seconds 90 --about "an AI tool"
```

The page answers two separate questions:

- **Film Format: what should I film?** A format is a structure that a stranger can film: hook, what is on screen, beats, payoff, with real examples. It shows how many of the videos checked passed 50K, misses included. A format with too little proof is listed apart as not proven yet, without a rank. Each proven format has a crowding score (emerging, active, crowded, saturated) from the number of creators, new entrants, falling views and creators who miss. Crowded formats rank lower.
- **Edit Style: I have footage, how do I cut it?** Choose the kind of raw footage. The matcher returns edits that worked on the same kind: length, first 3 seconds, cut rhythm, captions, inserts and sound, each with the clips it was read from.

Everything uses the last 14 days by default (choose 3, 7, 14 or 21). Nothing older than 21 days is ever shown. A click on a video shows that video with Open Source Video as the first action.

APIs: `GET /api/formats`, `GET /api/edit-styles`, `GET /api/edit-match`, all with `days=3|7|14|21`. Rules and limits: `docs/EDIT_STYLES_AND_SATURATION.md`.

## Ask it from any agent

`python3 -m researcher mcp` is an MCP server. Claude Code, Codex or any MCP client can then ask what to film, how to edit a clip, or for recent hit videos, and gets an answer with links in one call. `python3 -m researcher improve` collects more, from free sources only, for the topics that came back thin and the search words agents queued. Setup, tools and the loop: [docs/MCP.md](docs/MCP.md).

## Repeatable Formats, Within-Account Diff & Business Briefs

```sh
python3 -m researcher formats --days 14 --min-views 50000 --out out/formats.json
python3 -m researcher account-diff instagram aidendjohnston --min-views 50000
python3 -m researcher brief https://publikhq.com --platform instagram --out out/brief.json
```

- **`formats` (`researcher/formats.py`, `GET /api/formats`):** Clusters fresh (`<= 14 days`, never above 21) repeatable short-form video structures consistently hitting `>= 50,000` views across multiple episodes (`single_creator_series`, `cross_creator_format`, or `hybrid_series_and_niche`), scoring consistency (`0-100`) and rejecting stale clips, unverified timestamps, and repost/meme/bot slop.
- **`account-diff` (`researcher/account_diff.py`, `GET /api/account-diff?platform=...&author=...`):** Runs a multi-step differential comparison of a creator's winning format reels against their own non-viral catalog (`X/Y` viral hits vs `0/N` baseline buckets, lift ratio, proof/receipt signals, hook & pacing contrast) and distills 2-3 plain-English takeaways.
- **`brief` (`researcher/business_brief.py`, `GET /api/business-brief?url=...`):** Fetches a business's homepage and key subpages (pure stdlib HTML parser with HTTP 403 `curl` fallback), extracts vertical, pains, pricing signals, and Instagram-first UGC seed angles, and matches only on-niche repeatable formats (strictly rejecting cross-niche mismatches and labeling `instagram_native` vs `cross_platform_transfer`).
- **Zero-key public Instagram Reel ingestion (`researcher/providers/instagram_public.py`):** Ingests public `instagram.com/reel/<shortcode>/` URLs via local `yt-dlp` into SQLite with the same recency window when `APIFY_TOKEN` or paid search balance is unavailable.

## Bring your own search key

Paid hashtag search for Instagram and TikTok goes through a provider layer (`researcher/providers/`). You do not need a publik key to run paid search.

Environment variables:

- `SEARCH_PROVIDER`: `apify`, `publik`, or `none`. When unset, the code picks `apify` if `APIFY_TOKEN` or `SEARCH_API_KEY` is set, else `publik` if a publik key is present, else `none`.
- `APIFY_TOKEN` or `SEARCH_API_KEY`: API token for the Apify provider. Sent only in the `Authorization` header.
- `PUBLIK_API_KEY`: API key for the publik provider (or use Sign in with publik).
- `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_COMMAND`: bring your own chat model or local command.
- `LLM_MODEL_JUDGE`, `LLM_MODEL_JUDGE_STRONG`: override the light and strong judge models (defaults: `publik-fast` and `publik-balanced`).

Providers and upper-bound costs:

- `apify`: runs `apify~instagram-hashtag-scraper` ($0.0026 per result) and `clockworks~tiktok-scraper` ($0.005 per result) with `maxTotalChargeUsd` set to the reserved maximum.
- `publik`: calls `POST /api/v1/social` ($0.005 per Instagram result, $0.01 per TikTok result).
- `none`: disables paid search.

Limits and spend ledger:

- `social.max_usd_per_run` (default $2.00) limits one run. `--max-usd` can only lower it.
- `social.max_usd_total` (default $25.00) is a hard cap across all runs, recorded in `out/spend_ledger.jsonl`.
- `max_llm_calls` (default 80) caps total model calls for one niche run, including frame descriptions.

Cache:

- Paid hashtag searches are cached in SQLite (`search_cache`) for `social.search_ttl_hours` (default 72 hours).
- Free niche collector results are cached in `search_cache` for 6 hours.
- Cached items keep their first fetch time (`fetched_at`) so old numbers are never shown as fresh or used as velocity.

What is not tested live:

- Two Apify calls have run with a real key: recent TikTok search and recent Reels of named creators. The hashtag calls of the `niche` command are tested offline only.

## Apps

| Source | How it gets into the list |
|---|---|
| Built-in profiles | `config/apps.json`, written by hand. |
| Your publik apps | Automatic after Sign in with publik. The app reads `GET /api/v1/account/sources` of publik API. |
| A GitHub repo | Step 3 of the page. When your publik account has a GitHub sign-in, the page lists your public repos. If not, press Connect GitHub one time. You can also type any public `owner/name`. |

An imported app gets its search words (audience, hashtags, queries) from an LLM that reads the real description and README. The words only steer the searches. Each video and each number still comes from a fetch. Imported apps are stored in `config/apps.local.json` (not in git). Edit that file to correct the words.

A run researches 10 apps at most. A GitHub repo has no installs, so it gets the lowest app weight.

## Pipeline

| # | Stage | LLM? | What it does |
|---|---|---|---|
| 1 | App context | No | Reads live installs and rank from the public publik feed. Gives each app a weight. |
| 2 | Collect | No | YouTube Shorts, TikTok accounts, seed Instagram reels, Hacker News, Google News, Google Trends, GDELT. |
| 3 | Measure | No | Video performance and news heat from the fetched numbers. |
| 4 | Describe | Yes | The LLM sees real frames and the caption of each top video. It writes the hook, the visual type and the beats. |
| 5 | Evaluate videos | Yes | Is the video in the niche of the app? 0 to 5. |
| 6 | Group | Yes, then code check | Groups niche videos into formats. A format needs 3 real examples from 2 accounts. |
| 7 | Evaluate | Yes | Relevance of each format and each story for each app and for the general public. 0 to 5. |
| 8 | Rank | No | `final = performance x (relevance / 5) x app weight`. |
| 9 | Page | No | Builds `out/hot-now.html`. Only items whose source link opens go on the page. |
| 10 | Verify | No | Independent checks. A failed check fails the run. |

## Numbers

| Number | Formula |
|---|---|
| Outlier | Views of the video / median views of the account's other recent videos |
| Pace | Views / age in days |
| Velocity | Growth of views between two runs, for each hour |
| Engagement | (Likes + comments + shares + saves) / views |
| Performance | Weighted mean of the percentile of each number above (0.4, 0.3, 0.2, 0.1), reduced with age. Videos older than 21 days are not used. |
| News heat | Rank and volume on each source, combined. A story on more than one source type gets more heat. |
| App weight | log(installs) of the app / log(installs) of the largest app, from the live publik feed |

## Grounding rules

1. Each video and each news item comes from a fetch. The store keeps its URL, fetch time and numbers.
2. The LLM gets short ids. Code removes a reply that names an id that was not in the request, and logs it.
3. A quote must be in the fetched caption, or the LLM must have read it from a real frame. The page labels which one. Code removes other quotes.
4. A format needs 3 or more examples from 2 or more accounts, and each example link must open.
5. Performance and heat never come from the LLM.
6. An idea for an app is labelled "Suggestion (LLM, not a fact)".

The "Sources and checks" tab on the page shows each thing that the checks removed.

## Verify

| Check | Meaning |
|---|---|
| The page holds this report | The page and `out/report.json` are from the same run. |
| Each source link opens | A fresh request for each link on the page. |
| Each item has numbers from the fetch | The numbers on the page are equal to the stored fetch of this run. |
| Grounding check: zero invented items | Each id, URL, title, relevance and quote on the page is in the store. |
| Each format has 3 or more real examples | From 2 or more accounts. |
| Ranked lists | Formats and news for each focus app and for the public. |
| Live app weights | Read from publik in this run. |
| Sources delivered | 1 or more video source and 2 or more news sources. |

## Configuration

`config/apps.json` holds a hand-written profile for each built-in app: what it is, its audience, YouTube hashtags and search queries, TikTok accounts, news queries. Change this file to change the niches. Live numbers never come from this file.

`config/seeds.local.json` (not in git) can hold your own reels: `{"seed_reels": ["https://www.instagram.com/reel/..."]}`.

## Daily run on a Mac

```sh
# every day at 08:00
(crontab -l; echo "0 8 * * * cd $PWD && ./run.sh >> data/cron.log 2>&1") | crontab -
```

## Paid Instagram and TikTok search

The collector `researcher/collectors/social.py` uses the active search provider (Apify with your own key, or `POST /api/v1/social` of publik API) for the first hashtags of each app.

| Platform | What it asks for | Price |
|---|---|---|
| Instagram | Reels of the hashtag | $0.005 for each result |
| TikTok | Videos of the last month for the hashtag, most liked first (`recent: true`) | $0.01 for each result |

`social` in `config/apps.json` sets the number of hashtags, the results for each search and `max_usd_per_run`, which is a hard limit (default $2.00). When the line is not available, the run continues with the free sources and the page shows the failed source.

## Limits

- Instagram has no public search and no public view count. Instagram data comes only from the paid search and from seed reels. Seed reels have likes and comments and get no performance score.
- TikTok has no public search. The free collector reads the accounts in the config. The paid search reads hashtags.
- YouTube is read through public list pages and channel feeds. When a channel feed fails, yt-dlp reads the video page (no download) for at most 4 Shorts of the channel whose list views are at least 2x the channel median and at least 1,000. A Short is used only when an exact upload time is available. When yt-dlp omits Shorts list view counts, channel medians use rounded counts from the public page (labelled "rounded" in the outlier basis), while each video's own views stay exact.
- The LLM sees frames and the caption, not the audio.
- GDELT refuses many requests. The run continues without it.
- Platforms change their pages. A source can fail. The page shows which sources failed.

## Licence

MIT
