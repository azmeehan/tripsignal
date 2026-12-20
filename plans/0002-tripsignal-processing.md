# Plan: TripSignal feed processing

Status: approved 18 December 2026. Code built; the 24-hour run and departure board check are outstanding.
Implements step 2 of the build order in `specs/0001-tripsignal.md`.
Repo: `tripsignal`. Path: `plans/0002-tripsignal-processing.md`

## Goal

Turn the saved raw feeds into clean alerts, trips and stations that are ready to load into Elastic. Everything runs on the Mac, with no Elastic account.

## What the sample showed

18 December 2026, about 17 minutes ending at 20:27: 35 polls of each trip feed, plus one timetable bundle each. One quiet Friday evening, so peak figures will differ.

| Finding | Design decision |
|---|---|
| 166 of 495 train records are empty or non-passenger movements | Drop routes starting `RTTA` |
| 88 more belong to NSW Trains: Central Coast, Blue Mountains, South Coast, Southern Highlands and regional lines | Drop by operator in the timetable, as agreed; keep the line names so the agent can say they are not covered |
| 1 of the 241 remaining Sydney Trains trips was missing from the timetable | Keep it, flag it as unmatched, and count it |
| Metro's 8 unmatched trips were all marked as added | Keep them; they carry their own times |
| Many trips are marked "replacement", but none skipped a real station. Missing rows were places the train passes without stopping | Do not treat "replacement" as a disruption. Ignore pass-through rows, about 38% of the train timetable rows checked |
| Cancelled trains list no stops | Take the affected stations from the timetable |
| Cancelled Metro trips still list delays | Cancellation always wins over delay |
| Standard train records give a delay but no clock time | Expected time = timetable time + delay |
| 40 of the 41 Sydney Trains trips with no live detail had already finished | Report "no live data", never "on time" |
| Only 7 of 102 train alerts were in force. The rest were future works | Separate "now" from "upcoming" |
| Some alerts are in force before the work starts, such as the Revesby footbridge closure | Pass the full text to the agent, not just the dates |
| No alert in force described a train delay, although 12 passenger trips (including NSW Trains) were at least 5 minutes late | Use alerts and trip delays together |
| The same 3 alerts appeared in both alert feeds | Merge by alert ID |
| Alerts name 24 routes missing from the trains timetable, mostly old T3 codes | Use a small, reviewed mapping; log anything unmapped |
| Alert files changed every 70-90 seconds, but their contents did not change | Compare contents, not whole files |

The standard feed fields were enough. TfNSW's own definition file is not needed so far.

## Data volume

| Rule | Writes a day | Data a day |
|---|---|---|
| Original spec: every change at every stop | About 1.5 million | Not measured |
| **Proposed:** one document per trip, rewritten when its status or stops change, or a delay moves by a minute or more | About 14,000 | About 19 MB |

These scale up from the sample. The first row includes NSW Trains; the second does not. Even at five times the volume, the proposed rule stays below the 140 MB daily target.

## Spec changes to approve with this plan

1. Replace `transport-delays` with `transport-trips`: one current document per trip and day.
2. Alerts count as fresh for up to 3 minutes. Trip updates keep the 60-second target.
3. Add a daily summary per line, for "is this worse than usual?"

## Output

| Output | Main fields |
|---|---|
| `transport-alerts` | ID, title, plain text, link, periods, lines, stations, first seen, last seen |
| `transport-trips` | Trip, date, line, destination, status, stations with due and expected times, delay, feed time |
| `transport-stops` | Station, platforms, location, lines |
| `transport-routes` | Line, name, operator, covered or not |
| `transport-feed-status` | Feed, time, outcome, counts, unmatched trips |
| `transport-line-days` | Line, date, trips seen, cancelled, share at least 5 minutes late |

Clean files go to `data/clean/`. They can always be rebuilt from `data/raw/`.

## Files

| File | Purpose |
|---|---|
| `src/tripsignal/processing/decode.py` | Read the feeds, extending the collector's reader |
| `src/tripsignal/processing/timetable.py` | Build a small local SQLite timetable from each bundle |
| `src/tripsignal/processing/trips.py` | Filter, match, work out times, detect changes |
| `src/tripsignal/processing/alerts.py` | Merge, clean and date alerts |
| `src/tripsignal/processing/main.py` | Commands |
| `config/lines.toml` | Line names, covered lines, old route codes |
| `tests/processing/` | Tests, with small real extracts credited to TfNSW |

Commands:
- `process`: handle new raw files, then keep up with the collector.
- `replay --from --to`: rebuild any period, with the same result every time.
- `show Parramatta`: print current alerts and trips for a station, to compare with a departure board.

Still no third-party packages.

## Order of work

1. Decode and check against the sample counts above.
2. Timetable database, filtering and matching.
3. Trip status, expected times and change detection.
4. Alerts and route mapping.
5. `process`, `replay` and `show`.
6. Run over the full 24 hours, then compare with live departure boards.

## Risks

| Risk | Response |
|---|---|
| Trip IDs change when a new timetable is published | Match against the bundle current at that moment; watch the unmatched count |
| Trains after midnight belong to the previous service day | Use service-day times; test past midnight and at both daylight saving changes |
| Peak hours behave differently | Check volume and match rate against the 24-hour data |
| A mapping is wrong | List every mapping in one file for review |

## Proof it works

- The sample gives exactly 241 Sydney Trains and 48 Metro trips in its last poll.
- At least 99% of Sydney Trains trips match the timetable across 24 hours.
- No cancelled trip is ever shown as delayed or on time.
- No trip without live data is shown as on time.
- Replaying the same files twice gives identical output.
- Measured output is under 140 MB a day.
- You compare `show` with a live departure board for 10 services at 3 stations. Cancellations agree, and times are within 2 minutes.

## Build notes

- **Volume is higher than planned.** Full documents, with station names and due and expected times, come to about 60 MB a day, not 19 MB: roughly 10,000 rewrites, 3,300 first writes and the poll records. That is under the 140 MB target, with about 2.3 times headroom instead of five. Confirm on the 24-hour data.
- The sample gives exactly 241 Sydney Trains and 48 Metro trips. All 19,185 trip records decoded the same as with Google's protobuf library.
- Found in use on 19 December: some trains were shown as going to "Empty Train", and set-down-only stops were listed as departures. Fixed by using the timetable's sign and boarding rules for each stop. Trains that never take passengers are now dropped.
- `compare` checks our departures against Trip Planner automatically, and replaces the manual departure board check.
- Found by `compare` on 19 December: 152 of 293 trains had no departure times after that day's first poll, because the new timetable arrived seconds later and the change check ignored it. Fixed. Replaying the whole afternoon, TripSignal then held 590 of 591 sampled departures due from running trains.
- Trains that drop stations or end early are now marked. The feed only leaves the stations out, and it happened on 5 of about 1,070 trips in the two samples. With this, all 591 sampled departures on Saturday afternoon are accounted for.
- Tests use a small made-up railway, not real extracts, until the timetable licence is confirmed.
- Each day's timetables become about 80 MB of local lookup files in `data/timetable/`. They can be deleted at any time and are rebuilt when needed.
- Found on 20 December: only 74% of Sydney Trains trips matched the timetable on Saturday afternoon. The timetable fetched at 1:10 pm dropped Friday's trips (version 666), but the live feed went on listing about 50 of Friday's after-midnight trains, with no live times, all afternoon. They were never stored, so no history was affected. Trips missing from the newest timetable are now looked up in the one before it; these are then recognised as Friday's and skipped. Replaying Saturday afternoon: 99.92% matched. The same lookup also keeps a still-running train's times if its version is dropped. Clean data format 5, so existing clean data is rebuilt.

## Not in this plan

Loading Elastic, Context Engine, the agent, and `up` and `down`.

## Decision

- [x] Approved 18 December 2026, including the three spec changes: start Build
