# Film Format, Edit Style and Saturation

Two different questions, two separate engines.

| | Film Format | Edit Style |
|---|---|---|
| Question | What should I film? | I already have footage. How do I cut it? |
| Module | `researcher/formats.py`, `format_reader.py`, `format_library.py`, `evidence.py` | `researcher/edit_styles.py` |
| Groups by | structure: hook, picture, order of beats, payoff | kind of raw footage, pace, captions |
| Gives | what to film step by step, hits out of videos checked, examples, saturation | steps to copy, real references |
| Output | `out/formats.json` (`formats/1`) | `out/edit_styles.json` (`edit_styles/1`) |
| Command | `read-formats`, `format-library`, `formats` | `edit-styles`, `match-edit` |
| API | `GET /api/formats?days=14` | `GET /api/edit-styles?days=14`, `GET /api/edit-match?footage=...&seconds=...&about=...&speech=0or1&days=14&k=3` |

They share the store and nothing else. Neither imports results of the other.

## Pipeline

```sh
python3 -m researcher discover --wide                      # free: YouTube Shorts across 12 verticals
python3 -m researcher discover --paid-only --max-usd 0.95 --tiktok-per-query 8 --ig-creators a,b,c
python3 -m researcher discover --wide --queries "excel trick,cheap vs expensive"   # free: your own phrases
python3 -m researcher discover --tiktok-accounts a,b,c     # free: newest TikToks of these creators
python3 -m researcher read-formats --limit 400             # a model reads frames, hits and misses alike
python3 -m researcher format-library --build --assign      # find the shared structures, then give each video one or none
python3 -m researcher edit-probe --limit 40                # download, measure with ffmpeg, delete
python3 -m researcher refresh                              # formats, edit styles, recent videos, page
python3 -m researcher match-edit --footage talking_head_selfie --seconds 90 --about "budgeting tips"
python3 -m researcher match-edit raw.mov --about "me talking to camera about sleep"
```

## Recency

`researcher/recency.py` holds the only window: 14 days by default, presets 3, 7, 14 and 21, and a hard cap of 21 that no option can pass.
`refresh` measures every preset on its own videos and writes them to `out/windows.json`, so 3 days is a real 3 day result and not the 14 day result with rows hidden.
A video without an upload time is never recent. The page checks ages again when it is served, so an old output file cannot show old videos.

## Which formats are proven

A hit rate means nothing when only hits were read. So the engine works in this order:

1. **Fair sample.** For each creator, the 5 recent videos whose id has the lowest hash. The hash knows nothing about views, so hits and misses enter alike, and a busy account cannot fill the sample.
2. **Blind reading.** `read-formats` shows a model up to four frames and the caption of each video, and asks for its structure: hook, what is on screen, beats, payoff. The model never sees views, likes or the account.
3. **Library.** `format-library --build` groups these structures into named formats that a stranger could film. A topic is not a format, and editing advice is taken out. `--assign` then gives every reading one format of the library, or none.
4. **Evidence.** The hit rate is hits / videos checked, inside the fair sample only. A format is **proven** when it has at least 12 videos checked, 5 creators, 3 creators with a hit, 3 misses, half of the fair sample read on each of its platforms, and a cautious hit rate above what an ordinary video of the same platforms gets.

Everything else is **not proven yet**. It is shown apart, with the reason, and has no rank and no crowding level. The rules are FR1 to FR3, EV1 to EV6 and FL1 to FL4 in `INVARIANTS.md`.

Limits: creators come from searches and from lists of known accounts, so the ordinary rate is that of this store and not of the platform. Frames and captions do not hold the speech, so a format that lives in what is said can be missed.

## Money

Paid searches go through one ledger with a total and a per-run cap. A request never authorizes more than was reserved (S8). Before each paid call the engine also reads the live usage of the whole Apify account, because other projects use it too, and refuses when usage plus this call could pass `social.max_usd_account` in `config/apps.json`, or when the usage cannot be read (S9).

## Saturation

A 50K hit rate says that a format works. It does not say that there is room left. `saturation.py` looks at every recent video we stored for a format,
the misses included, and measures supply, new entrants, view decay and dilution. The formulas are SAT1 to SAT8 in `INVARIANTS.md`.

Read it with care:

- Counts are what this store has seen, not what the platform has. More collection finds more creators. Compare formats inside one run, not across stores.
- The channels come from searches, so well-known creators are over-represented.
- The view trend compares each platform with itself, so a half with more Instagram in it does not look like growth.
- Views of videos younger than 2 days are left out of the decay, because they are still growing. Some growth after day 2 remains, so decay is slightly pessimistic.
- Crowding is given to proven formats only, and is measured on videos that were read. When a format shows no miss, dilution is unknown, and the page says so.
- Fewer than 4 creators is always emerging, fewer than 8 is never crowded, fewer than 12 is never saturated.
- A part that cannot be measured is left out and lowers the confidence. The ranking bonus for an open format is scaled by that confidence. The penalty is not.

## Edit evidence

- **measured**: `edit_probe.py` downloads the clip to a temporary folder, runs ffmpeg (scene threshold 0.3, silence below -30 dB for 0.5 s, EBU R128 loudness) and deletes it.
  A scene detector can miss a soft cut or count a flash as a cut.
- **seen**: caption style, hook edit, overlays and setting come from a vision model that read real frames, with a fixed list of labels (`describe.py`).
- A video needs both to become a reference. A mechanic with no evidence is not shown.
