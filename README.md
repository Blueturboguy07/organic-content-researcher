# organic-content-researcher

One command makes a "Hot now" page. The page shows the short-form video formats and the news that are hot now, and ranks them for each app. A person uses the page to decide what to post. Research only: no editor, no auto-post.

Each item on the page is real. It has a source link that opens and numbers from the fetch. An LLM describes real videos and judges relevance. It never adds an item or a number.

## Run

```sh
./run.sh                      # fetch, score, describe, group, evaluate, rank, build the page, verify
python3 -m researcher serve   # then open http://localhost:8765/hot-now.html
python3 -m researcher status  # last runs and the number of passes in a row
python3 -m unittest discover tests
```

A run takes about 8 minutes. The page is `out/hot-now.html`. Use `serve` to play the videos inside the page: the YouTube player does not start from a `file://` address.

## What you need

| Thing | Why |
|---|---|
| Python 3.11 or later | No packages to install. Standard library only. |
| `yt-dlp` and `ffmpeg` on the PATH | Public list pages and video frames. Frames stay in memory. No video goes to disk. |
| A key for an OpenAI-compatible chat API | Default: publik API. Put the key in `~/.config/publik/api-key`, or set `LLM_API_KEY`. Set `LLM_BASE_URL` for a different provider. |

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

`config/apps.json` holds a profile for each app: what it is, its audience, YouTube hashtags and search queries, TikTok accounts, news queries. Change this file to change the niches. Live numbers never come from this file.

`config/seeds.local.json` (not in git) can hold your own reels: `{"seed_reels": ["https://www.instagram.com/reel/..."]}`.

## Daily run on a Mac

```sh
# every day at 08:00
(crontab -l; echo "0 8 * * * cd $PWD && ./run.sh >> data/run.log 2>&1") | crontab -
```

## Limits

- Instagram has no public search and no public view count. Only seed reels are fetched, with likes and comments. They get no performance score.
- TikTok has no public search. The researcher reads the accounts in the config.
- YouTube is read through public list pages and channel feeds. A Short is used only when the channel feed gives its exact upload time (the last 15 uploads of the channel).
- The LLM sees frames and the caption, not the audio.
- GDELT refuses many requests. The run continues without it.
- Platforms change their pages. A source can fail. The page shows which sources failed.

## Licence

MIT
