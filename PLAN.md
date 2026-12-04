# Plan and status

## Result

One command makes a "Hot now" page that ranks real short-form formats and real news for each app, weighted by live app use. Research only.

## Status

| # | Milestone | State |
|---|---|---|
| M0 | Repository, store, live app weights | Done |
| M1 | Free collectors: YouTube Shorts, TikTok accounts, Hacker News, Google News, Google Trends, GDELT | Done |
| M2 | Performance and heat from fetched numbers, with snapshots for velocity | Done |
| M3 | Describe and group stages with grounding checks and tests | Done |
| M4 | Relevance and ranking for each app and for the public | Done |
| M5 | "Hot now" page with in-page players | Done |
| M6 | Verify step. Full run passes 3 times in a row. | Done |

## Next

| # | Item | Note |
|---|---|---|
| 1 | Instagram and TikTok search through a paid scraper | Planned as a line of publik API. Not started. Needs a decision on spend. |
| 2 | Audio transcript for the hook | The LLM sees frames and captions only. |
| 3 | Auto-discovery of TikTok accounts | The account list is in `config/apps.json` now. |
| 4 | Hosted page | Local only now. |
| 5 | Editor | Out of scope for the researcher. |

## Estimated spend for paid scraping

Assumption: 3 focus apps, about 900 Instagram reels and 900 TikTok videos for each run. Prices are list prices from the Apify store pages and can change.

| Plan | Price for 1,000 results | Daily run, each month | 2 runs each week, each month |
|---|---|---|---|
| Instagram, official Apify actor | $2.30 | about $62 | about $18 |
| TikTok, Clockworks actor | from $1.70 | about $46 | about $13 |
| Both, low-price community actors | $0.25 to $0.50 | about $14 to $27 | about $4 to $8 |

The LLM cost of one run is about $0.50 (measured).
