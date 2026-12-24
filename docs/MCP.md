# Use this tool from any agent (MCP)

`python3 -m researcher mcp` is an MCP server on stdin and stdout. It uses the Python standard library only. It calls no model and makes no paid request. Every agent that speaks MCP can ask it what works in short video right now, and one call is enough for most questions.

## Add it

Use the absolute path of this folder as `PYTHONPATH`. The server works from any current directory.

Claude Code:

```
claude mcp add --scope user organic-research -e PYTHONPATH=/path/to/organic-content-researcher -- python3 -m researcher mcp
```

Codex (`~/.codex/config.toml`):

```
[mcp_servers.organic-research]
command = "python3"
args = ["-m", "researcher", "mcp"]
env = { PYTHONPATH = "/path/to/organic-content-researcher" }
```

Any other client: run the same command with the same variable. `--out-dir DIR` reads the page files from another folder. `OCR_DB` names another store.

## Tools

All arguments are optional unless marked. An unknown argument, a wrong type or a value outside its range gives a tool result with `isError: true` and text that names the argument. `null` and an empty optional string mean "not given".

| Tool | Arguments | Main result fields |
|---|---|---|
| `what_to_film` | `topic`, `platform`, `days`, `limit` 1 to 10 (3) | `formats[]`, `from_other_topics[]`, `note` |
| `how_to_edit` | `footage`, `about` (up to 500), `seconds` above 0, `has_speech`, `days`, `limit` 1 to 5 (2) | `status`, `footage`, `edits[]`, `footage_choices`, `note` |
| `find_videos` | `query` (up to 100), `topic`, `platform`, `days`, `min_views` (50000), `sort`: `views` (default), `newest`, `breakout`; `limit` 1 to 25 (8) | `videos[]`, `note` |
| `ideas_for_business` | exactly one of `url`, `description` (up to 2000); `platform`, `limit` 1 to 10 (3) | `business`, `formats[]`, `note` |
| `request_research` | `search_words` (required), `topic` | `request_id`, `search_words`, `topic`, `times_asked`, `status` |
| `report_result` | `answer_id`, `item_id`, `outcome` (all required): `useful`, `not_useful`, `posted`; `posted_url` and `views` only with `posted` | `saved`, `points`, `note` |
| `research_status` | none | `videos_last_7_days`, `thin_topics`, `answers_that_came_back_short`, `queued`, `queue_length`, `last_round` |

- `topic`: `fitness`, `food`, `beauty`, `ai_tools`, `money`, `business`, `creator`, `education`, `home`, `travel`, `wellness`, `family`. A label or plain words ("skincare") also work. When the words name no topic, `what_to_film` and `find_videos` answer for all topics and `note` says so. `request_research` refuses them.
- `platform`: `instagram`, `tiktok`, `youtube`. Default: all.
- `days`: 3, 7, 14 or 21. Default 14. Each window is measured on its own.

The four research answers (`what_to_film`, `how_to_edit`, `find_videos`, `ideas_for_business`) also have `answer_id`, `data_age_hours` and `stale` (older than 48 hours). `research_status` has the last two. For `find_videos` the age is that of the newest collected numbers. For the others it is that of the page files.

A **format** has `id`, `name`, `evidence` (`proven` or `unproven`), `passed_50k`, `videos_checked`, `creators`, `creators_past_50k`, `topics`, `hook`, `on_screen`, `beats[]`, `payoff` and `examples[]` (up to 3; 1 in `from_other_topics`). A proven one has `crowding`. An unproven one has `not_proven_because` instead. `feedback_points` and `your_own_posts` are there when they exist. In `ideas_for_business` it also has `fit` and `fit_words`.

An **edit** has `id`, `name`, `evidence`, `fit` (`exact` or `close`), `score`, `why[]`, `target_seconds`, `steps[]` (`part`, `do`) and `examples[]`, and `feedback_points` when there are any.

A **video** has `id`, `url`, `creator`, `platform`, `views`, `age_days`, `title`, and `times_usual` when the usual views of the creator are known. In `find_videos` it can have `hook` and `what_happens`.

Every result has readable text and the same facts in `structuredContent`.

## The loop

1. An answer is remembered as fixed terms: tool, topic, platform, days, how many were asked for, how many came back, and their ids. The words of `about`, `query`, `description` and `url` are never stored.
2. An answer that came back short marks its topic as wanted. For `what_to_film` and `ideas_for_business` only proven formats count as coming back.
3. `python3 -m researcher improve` runs one round: queued search words first, then wanted topics, then the topics with the fewest new videos. It reads free sources only, rebuilds the pages, and writes down what each search gained. `--max-queries N` is 1 to 40 (12). `--dry-run` shows the plan and writes nothing. Exit codes: 0 done, 1 nothing worked, 2 wrong argument, 3 another round is running.
4. `report_result` moves a format up or down among formats with the same evidence status. A vote on an edit does the same for edits. A vote on one video is kept but changes no order. It never changes a measured number and never makes an unproven format proven.

New videos can be found with `find_videos` after a round. A new format also needs the reading step (`read-formats`, then `format-library --assign`), which uses a model and is not part of `improve`.
