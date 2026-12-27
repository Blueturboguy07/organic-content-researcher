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

The page at `http://localhost:8765/` has 4 steps:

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
| A publik account | Sign in with publik on the page. The account pays for the AI calls and for the Instagram and TikTok search. |

To use a key of your own for the AI calls: set `LLM_API_KEY` and `LLM_BASE_URL` (an OpenAI-compatible chat API). The paid Instagram and TikTok search always needs a publik key.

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
| Performance | Weighted mean of the percentile of each number above (0.4, 0.3, 0.2, 0.1), reduced with age. Videos older than 60 days are not used. |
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

The collector `researcher/collectors/social.py` calls `POST /api/v1/social` of publik API for the first hashtags of each app.

| Platform | What it asks for | Price |
|---|---|---|
| Instagram | Reels of the hashtag | $0.005 for each result |
| TikTok | Videos of the last month for the hashtag, most liked first (`recent: true`) | $0.01 for each result |

`social` in `config/apps.json` sets the number of hashtags, the results for each search and `max_usd_per_run`, which is a hard limit (default $2.00). When the line is not available, the run continues with the free sources and the page shows the failed source.

## Limits

- Instagram has no public search and no public view count. Instagram data comes only from the paid search and from seed reels. Seed reels have likes and comments and get no performance score.
- TikTok has no public search. The free collector reads the accounts in the config. The paid search reads hashtags.
- YouTube is read through public list pages and channel feeds. A Short is used only when the channel feed gives its exact upload time (the last 15 uploads of the channel).
- The LLM sees frames and the caption, not the audio.
- GDELT refuses many requests. The run continues without it.
- Platforms change their pages. A source can fail. The page shows which sources failed.

## Licence

MIT
