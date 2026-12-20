# Plan: TripSignal on Elastic, data and setup

Status: approved 19 December 2026. Code built and tested against a stand-in. Not yet run against real Elastic.
Implements step 3 of the build order in `specs/0001-tripsignal.md`.
Repo: `tripsignal`. Path: `plans/0003-tripsignal-elastic.md`

## Goal

One command creates the Elastic project and loads the clean data. Another deletes the project. The code is built and tested before the trial starts, so trial days go on the agent.

The agent, its tools and Context Engine documents follow in plan 0004.

## Decision to make: where live answers come from

**Proposed:** Elastic asks Transport for NSW when a question comes in. The Mac's data is loaded in batches for history and testing. Streaming from the Mac stays as a fallback.

| | Ask when needed | Stream from the Mac |
|---|---|---|
| Mac must stay on | No | Yes |
| Elastic's loading cost when idle | None | All day |
| A refused key | Affects one answer | Stops all live data |
| Depends on | Trip Planner returning delays and cancellations | Nothing new |

`./tripsignal probe` checks that last row. **If it shows Trip Planner lacks cancellations or delays, we keep streaming.** This plan works either way.

### First results, 19 December 2026

| Question | Result |
|---|---|
| Delays | Yes. Planned and expected times, in under a second |
| Same trips as our data | Yes. Trip Planner gives the same trip IDs and station IDs as the live feeds |
| Platform, occupancy | Yes, occupancy for some services |
| Alerts | Not reliable. Empty at first, then 2 alerts when our feed had 5 in force at Central alone. **Alerts will come from the collector's feed** |
| Cancellations | Not yet seen either way. `compare` reports them when they occur |
| Trains not yet started | Listed by Trip Planner, but mostly missing from the live feeds. A point in favour of asking on request |
| Reply size | About 63 KB for 40 departures, 261 KB for 5 routes. About half the route reply is stop lists and over a third is map coordinates, so the workflow must trim it |

`./tripsignal probe --gaps` tests the two open questions.

## What Elastic's documentation confirms

Checked 19 December 2026.

| Need | Finding |
|---|---|
| Create and delete a project by script | Yes, with an Elastic Cloud API key |
| Keep the TfNSW key safe | Yes. An HTTP connector stores encrypted headers, and workflow steps refer to the connector |
| Create agents, tools and workflows by script | Yes, documented APIs |
| Create a Context Engine index by script | Yes, once `contextEngine:enabled` is on |
| Create its sources and automations by script | Unclear. The API mentions them but has no separate endpoints |
| Export its reviewed documents | Not documented. Test early in the trial |
| Size and time limits on workflow requests | Not stated. `probe` measures reply sizes so we can test them |

## Commands

| Command | Does |
|---|---|
| `./tripsignal up` | Creates the project, waits until it is ready, creates the indices and limited keys, loads data, runs the checks |
| `./tripsignal load` | Sends clean data not yet loaded. Safe to repeat |
| `./tripsignal elastic` | Shows project health, document counts and the last load |
| `./tripsignal down` | Lists what will be deleted, asks you to type the project name, then deletes it |

- `up` carries on if it was interrupted. It never creates a second project.
- `up` shows the region and asks before creating anything. It offers Sydney if Elastic lists it.
- `down` only deletes the project that `up` created, and never touches `data/raw/`.

## Indices

| Index | Document ID | Kept |
|---|---|---|
| `transport-trips` | Service date and trip | Latest version only |
| `transport-alerts` | Alert ID | Latest version only |
| `transport-stops` | Mode and station | Latest |
| `transport-routes` | Line | Latest |
| `transport-feed-status` | Feed and time | 30 days |
| `transport-line-days` | Date and line | All |

- Mappings are fixed in files. Unknown fields are rejected, so mistakes show up at once.
- Only the latest version of each trip and alert is sent, which cuts the volume further.
- Alert text starts as ordinary searchable text. Semantic search uses AI tokens, so it waits until the trial limits are known.

## Keys

| Key | Can do | Lives in |
|---|---|---|
| Elastic Cloud key | Create and delete projects | `.env`, typed by you |
| Loader key | Write to `transport-*` | A private local file, ignored by Git |
| Reader key | Read `transport-*` | Same file; used for checks and later by the agent |

The project's administrator password is used once, to create the two limited keys, and is not saved. If it is needed later, reset it in the Elastic console.

## Files

| File | Purpose |
|---|---|
| `elastic/indices/*.json` | Mappings |
| `elastic/queries/*.json` | Tested queries: `find_stop`, `active_alerts`, `trip_history`, `line_history`, `feed_health` |
| `src/tripsignal/elastic/cloud.py` | Create, check and delete the project |
| `src/tripsignal/elastic/load.py` | Batching, retries and progress |
| `src/tripsignal/elastic/main.py` | Commands |
| `tests/elastic/` | Tests against a stand-in for Elastic |

Still no third-party packages.

## Order of work

1. You run `probe`. I check the replies and settle the live design.
2. Mappings, checked against all the clean data you have collected.
3. `load`, with retries and partial failures.
4. `up`, `elastic` and `down`, against the stand-in.
5. Monday's peak data: confirm volume.
6. Start the trial, run `up`, then run every query.

## Risks

| Risk | Response |
|---|---|
| Real Elastic behaves differently from the stand-in | Expected in places. Allow the first trial day for fixes. Queries can only be fully tested then |
| Trial limits stop the load | Load the newest day first; report exactly what was left out |
| A project is left running after the trial | `elastic` shows its age and a reminder to run `down` |
| `down` deletes the wrong project | It checks the stored project ID and name, and asks you to type the name |

## Proof it works

**Before the trial**
- Loading twice gives the same documents and counts.
- An interrupted `up` or `load` finishes correctly when run again.
- Temporary errors are retried; rejected documents are listed, not hidden.
- `down` refuses when the name does not match.
- No key appears in output, logs or Git.

**On the first trial day**
- `up` completes from a clean start with no manual steps, or each manual step is in the README.
- Counts in Elastic match the clean data.
- All five queries give the same answers as the local data for 3 stations.
- The reader key cannot write, and the loader key cannot read other indices.

## Build notes

- `compare` on 19 December: all 57 trains with live times on both sides agreed within 2 minutes, 55 of them within 1. Two T4 trains (615J and 609H) were live in Trip Planner and missing from ours. `trace` was added to find out why.
- Queries are stored as `elastic/queries/*.json`, with their descriptions and parameters, ready to become agent tools. `upcoming_alerts` was added.
- Alerts are stored once per period, so "in force now" is a simple query.
- The list of stops in each trip is stored but not searchable. Station names are searchable.
- `transport-feed-status` has no automatic 30-day deletion. It is too small to matter during a trial.
- `load --dry-run` checks every document against the mappings without Elastic.
- First trial day, 20 December: `up` created the project, then failed twice with HTTP 401 on its first request. Real Elastic answered "/" straight away but refused the newly reset admin password for a while; the stand-in had accepted it at once. `up` now waits until `/_security/_authenticate` works three times in a row, for up to 15 minutes.
- That was not enough: on the next run the password passed that check, then was refused for `/_security/api_key`. Requests with the new password, and with the new setup key in Kibana, now retry a refused login for up to 3 minutes. That is safe even for requests that create something, since a refused login does nothing.

## Not in this plan

The agent, Trip Planner workflow, Context Engine documents and the 20 test questions.

## Decision

- [x] Approved 19 December 2026, with live answers on request if cancellations prove reliable: start Build
