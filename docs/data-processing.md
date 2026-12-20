# How TripSignal processes its data

An introduction for anyone new to the project. It follows `docs/data-collection.md`. The decisions themselves are in `plans/0002-tripsignal-processing.md`; if this page and the plan disagree, the plan wins.

Written 20 December 2026.

## Why it is needed

The collector saves exactly what Transport for NSW (TfNSW) sends. That is deliberate, but in that form the data is almost useless to the agent:

- **It is in a compact computer format** (protobuf), not readable text.
- **It uses codes, not names.** A train is `140H.1247.157.128.A.8.93750200`, and a station is `2000331`.
- **It does not give the timetable.** A train says "2 minutes late" but not when it was due. A cancelled train lists no stations at all.
- **It is mixed.** NSW Trains services, empty trains being moved around, and passenger trains arrive together.
- **It repeats.** Every train is sent every 30 seconds, mostly unchanged.

Processing turns that into clean records: one per train per day, one per alert, plus stations, lines and daily totals. That is what gets loaded into Elastic.

## What it does, step by step

### 1. Follow the collector's log, in order

Processing reads the poll log (`data/log/`) line by line and handles each saved file in the order it arrived. It remembers where it got to, so it can stop and restart, and a crash loses nothing. Because the log drives everything, any period can be **replayed** later with exactly the same result.

### 2. Decode the feeds

A small reader built into TripSignal turns protobuf into trips, stops, delays and alerts. No extra packages are needed. It was tested against Google's official library: all 19,185 trip records in the first sample decoded identically.

### 3. Build a lookup timetable

Each daily timetable download, a zip of about 14 MB for trains and 3 MB for Metro, becomes a local lookup database of about 80 MB in `data/timetable/`. Each live record is matched against the timetable that was current at that moment. If a train is missing from it, the previous timetable is checked too: on 19 December the live feed kept listing Friday's trains for hours after Saturday's timetable arrived.

### 4. Keep only what is covered

Kept: Sydney Trains and Metro. Dropped: empty-train movements, NSW Trains services, and trains that never take passengers. NSW Trains line names are kept, so the agent can say they are not covered. Which operators and lines count is set in `config/lines.toml`.

### 5. Work out each train's status

In order of priority:

| Status | Meaning |
|---|---|
| `cancelled` | Always wins, even when the feed also gives a delay, as cancelled Metro trips do |
| `no_live_data` | Unknown. Never shown as on time |
| `added` | An extra service, not in the timetable |
| `live` | Running. "Replacement" trips are normal timetable changes, not disruptions |

### 6. Work out the times and stations

- **Expected time = timetable time + delay**, because trains usually give only the delay.
- **Cancelled trains** get their stations from the timetable, since the feed lists none.
- **Dropped stations and trains ending early** are worked out from what the feed leaves out. The feed does not say so directly, and no alert is guaranteed.
- **Station names, platforms and destinations** come from the timetable. A train signed "Empty Train" shows its real passenger destination for each stop.
- **Set-down-only stops** are not listed as departures.
- **Trains after midnight** belong to the previous day's timetable.

### 7. Write only real changes

A train is written again only when its status changes, its stations change, or its delay moves by a minute or more. The original design would have written about 1.5 million records a day. This writes about 13,000.

### 8. Clean up the alerts

- Both alert feeds are merged by alert ID, because the same alert often appears in both.
- The plain-English text is kept; the HTML copy is dropped.
- Route codes are mapped to lines, including old codes, using `config/lines.toml`. Unknown codes are reported so they can be added.
- Alerts only about lines we do not cover are dropped.
- Each alert records when it was first and last seen, and whether it is still in the feed.
- Alerts in force are separated from upcoming ones. The full text is always kept, because the dates in the text are more reliable than the alert's official start: trackwork can be under way hours before its alert begins.

### 9. Summarise each day

At 5 am the next morning, when the last trains have finished, each line gets a daily total: trains seen, cancelled, and the share at least 5 minutes late. "Is this line usually late?" draws on these.

### 10. Record every poll

Every poll also gets a short health record: whether it worked, how old the feed was, and how many trains matched the timetable. That is how the 74% match on 19 December was found.

## What comes out

Files in `data/clean/`, one folder per Elastic index:

| Folder | One record per |
|---|---|
| `transport-trips` | Train and day, rewritten when it changes |
| `transport-alerts` | Alert, rewritten when it changes or leaves the feed |
| `transport-stops` | Station |
| `transport-routes` | Line |
| `transport-line-days` | Line and day |
| `transport-feed-status` | Poll |

`data/clean/state.json` records where processing got to.

Everything in `data/clean/` can be rebuilt from the raw files at any time. When the shape or meaning of the output changes, its format number goes up and the next run of `process` rebuilds it all.

### The file format: NDJSON

Each file is **newline-delimited JSON** (`.ndjson`): one complete record per line, with no brackets or commas between records.

```
{"line":"T1","status":"live"}
{"line":"T4","status":"cancelled"}
```

Each line is one version of one train or alert. A change adds a new line at the end; nothing is edited in place. This suits TripSignal because:

- **Adding is cheap and safe.** A crash can only leave a half-written last line, which is easy to spot and remove.
- **It can be read from where it left off.** `load` remembers a position in each file and sends only what is new.
- **Elastic speaks it.** Elastic's bulk-loading API takes NDJSON.
- **It is easy to inspect.** `head -2 data/clean/transport-alerts/2026-12-19.ndjson` shows two alerts; `wc -l` counts records.

The poll log in `data/log/` uses the same idea under another name, JSON Lines (`.jsonl`).

## The commands

| Command | Does |
|---|---|
| `./tripsignal process` | Catches up, then follows the collector. `--once` stops when caught up |
| `./tripsignal replay --from 2026-12-19T13:00 --to 2026-12-19T21:00` | Rebuilds a period, in Sydney time, into `data/replay/` |
| `./tripsignal show Central` | Departures and alerts for a station, like a departure board |
| `./tripsignal trace 140H` | What the newest feeds say about one train, and what processing does with it |

## In one sentence

Processing turns 30-second snapshots of coded, mixed data into one clean, named record per train and alert, saving only real changes and never turning "unknown" into "on time".

Next: how the agent is tested, in `docs/agent-testing.md`.
