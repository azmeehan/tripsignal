# Plan: TripSignal feed collector

Status: approved 18 December 2026. Code built; checks on the Mac are outstanding.
Implements step 1 of the build order in `specs/0001-tripsignal.md`.
Repo: `tripsignal`. Path: `plans/0001-tripsignal-collector.md`

## Goal

Save Sydney Trains and Metro feeds on the Mac, reliably and unchanged, so every later stage can be built and replayed from real data. No Elastic account is needed.

## Feeds

Base URL: `https://api.transport.nsw.gov.au`

| Feed | Path | Frequency |
|---|---|---|
| Trains, trip updates | `/v2/gtfs/realtime/sydneytrains` | 30 seconds |
| Metro, trip updates | `/v2/gtfs/realtime/metro` | 30 seconds |
| Trains, alerts | `/v2/gtfs/alerts/sydneytrains` | 30 seconds |
| Metro, alerts | `/v2/gtfs/alerts/metro` (confirm in step 1) | 30 seconds |
| Trains, timetable | `/v1/gtfs/schedule/sydneytrains` | Daily, after 04:00 Sydney time |
| Metro, timetable | `/v2/gtfs/schedule/metro` | Daily, after 04:00 Sydney time |

Real-time polling uses 11,520 calls a day, about 19% of the 60,000 quota.

## Files

| File | Purpose |
|---|---|
| `CLAUDE.md` | Project rules, commands and known mistakes, under one page |
| `README.md` | Setup, running, stopping, data credit |
| `pyproject.toml` | Python version and dependencies |
| `.gitignore`, `.env.example` | Keep the API key and data out of Git |
| `config/feeds.toml` | Feed list and frequencies |
| `src/tripsignal/collector/config.py` | Load and check settings |
| `src/tripsignal/collector/fetch.py` | Requests, timeouts and retries |
| `src/tripsignal/collector/store.py` | Save files and the poll log |
| `src/tripsignal/collector/main.py` | Schedule and commands |
| `scripts/install_launchd.sh` | Optional: start the collector at login |
| `tests/` | Tests using a fake server and generated feeds |

Commands: `check` (one request per feed), `run` (collect until stopped), `status` (age, gaps and disk use), `verify` (read back saved files).

## Behaviour

- **Save first.** Store the exact response, compressed, before decoding. A decoding bug can then be fixed and replayed.
- **Skip repeats.** If a response is identical to the last one, log the poll without saving another copy.
- **Log every poll.** Record feed, UTC time, HTTP status, size, checksum, feed timestamp, and whether a file was saved.
- **Write safely.** Use a temporary file, then rename it, so a crash leaves no half-written file.
- **Retry politely.** Wait longer after each failure, up to five minutes. One failing feed does not stop the others.
- **Stop on a rejected key.** Show a clear message instead of retrying all day.
- **Protect the disk.** Stop saving at 10 GB by default and say so. Never delete data automatically.
- **Hide the key.** Never print it, log it or put it in a URL.

## Order of work

1. Project files and `check`. **You run it** to confirm all six endpoints with your key.
2. Saving, repeat detection and the poll log.
3. Scheduling, retries and the disk limit.
4. `status`, then the optional login service.
5. A 24-hour run on the Mac, then a review of volume and gaps.

## Risks

| Risk | Response |
|---|---|
| The Mac sleeps | Gaps are recorded. Keep it plugged in, awake and with the lid open during the 24-hour run |
| TfNSW counts limits differently than expected | Space requests out; watch for quota errors |
| Feed definition changes | Raw files remain usable |
| Raw files use more disk than expected | Measure at one hour and 24 hours; adjust the limit |
| Daylight saving | Store all times in UTC; convert only for display |

## Proof it works

**Automated**
- Identical responses create one file and two log entries.
- A crash during saving leaves no broken file.
- Timeouts, quota errors and rejected keys each behave as described.
- The key never appears in output, logs or file names.
- The daily timetable job is correct across both daylight saving changes.

**On your Mac**
- `check` succeeds for all six endpoints.
- Over about 14 hours in three runs (Friday night, Saturday afternoon, Monday morning peak), at least 99% of scheduled polls succeed while the collector is running. Changed from one 24-hour run, which would have missed a weekday peak.
- 100 saved real-time files, chosen at random, all decode.
- Data volume is measured, to settle the Elastic ingest estimate.

## Build notes

Differences from the approved plan:
- No third-party packages. A small built-in reader checks each feed's outer structure, timestamp and record count. Reading the details of trips and alerts comes with the next plan.
- Added `verify`, which reads back random saved files.
- Changed after the first night: one refusal (HTTP 401) had ended a healthy run. A key that has been working now gets an hour of retries. A key refused from the start still stops the collector at once.
- At the size limit the collector stops completely, since polling without saving would only use quota. It also stops if the disk has under 1 GB free.

## Not in this plan

Timetable matching, sending data to Elastic, Context Engine and the agent. Each follows in a later plan.

## Decision

- [x] Approved 18 December 2026: start Build
