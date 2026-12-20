# TripSignal

An agent that explains how current disruptions affect a Sydney Trains or Metro trip.

**Status:** running on an Elastic trial project since 20 December 2026. See `STATUS.md` for what is next.

## Set up (macOS)

You need Python 3.11 or newer (`python3 --version`) and a [Transport for NSW Open Data](https://opendata.transport.nsw.gov.au) API token.

Put this folder at `~/tripsignal`, then:

```bash
cd ~/tripsignal
cp .env.example .env
chmod 600 .env
open -e .env        # paste your token after the = sign, then save
./tripsignal check
```

`check` requests each of the six feeds once and saves nothing. You want six lines starting with `OK`.

## Collect

```bash
caffeinate -i ./tripsignal run
```

`caffeinate -i` stops the Mac sleeping while idle. It does not help if you close the lid. Press Ctrl-C to stop.

In a second Terminal window:

| Command | Shows |
|---|---|
| `./tripsignal status` | Age of the latest data, missed polls, gaps and disk use |
| `./tripsignal verify` | Whether 100 random saved files can be read |

Data is saved in `data/raw/`, which Git ignores. Collection stops at 10 GB and deletes nothing. Change `max_gb` in `config/feeds.toml` if needed.

## Process

With the collector still running, in another Terminal window:

```bash
./tripsignal process            # catch up, then keep going
./tripsignal show Parramatta    # alerts and departures, to compare with a departure board
```

| Command | Does |
|---|---|
| `./tripsignal process --once` | Catches up, then stops |
| `./tripsignal show Central --minutes 20` | Shows a shorter period |
| `./tripsignal replay --from 2026-12-18T17:00 --to 2026-12-18T19:00` | Rebuilds any period into `data/replay/`, in Sydney time |

Clean data goes to `data/clean/`. Everything outside `data/raw/` and `data/log/` can be rebuilt. Line names and old route codes are in `config/lines.toml`.

To check what the Trip Planner service returns, run `./tripsignal probe`. It makes 8 requests and saves the replies in `data/probe/`. `./tripsignal trace 615J` explains what the live feeds say about a train. `./tripsignal compare` checks our departures against Trip Planner, train by train, at five stations. `./tripsignal probe --gaps` checks alerts, and compares cancelled services with the live feeds; `process` must be running. `./tripsignal probe --watch` waits for trains to be cancelled before they leave, and looks each one up in Trip Planner.

NSW Trains services are not covered: Central Coast & Newcastle, Blue Mountains, South Coast, Southern Highlands, Hunter and regional lines.

## Elastic

To check that your data would load, without sending anything:

```bash
./tripsignal load --dry-run
```

### First time

1. Sign up at [cloud.elastic.co](https://cloud.elastic.co) and start the free trial yourself in the console, choosing **Serverless**. Do not create a project: `up` does that. The key below cannot start the trial.
2. In the console, create an **Elastic Cloud API key** with no organization role, **Admin** on Elasticsearch projects, **Cloud API** access only, and an expiry of about 30 days.
3. Add it to `.env` on a line starting `ELASTIC_CLOUD_API_KEY=`.
4. Run `./tripsignal up` and type `yes` when asked. On a new project it waits a few minutes for the login to work; that is normal.

`up` also saves your Transport for NSW key in Elastic, encrypted, in a connector called "TripSignal: Transport for NSW", so Elastic can fetch live times when the agent is asked. `down` deletes it with the project.

| Command | Does |
|---|---|
| `./tripsignal up` | Creates the Elastic project and the agent, loads the data and checks it all. Asks before creating anything. Run it again after changing a file in `elastic/` |
| `./tripsignal ask "..."` | Asks the agent a question. Add `--more` to follow up the last one |
| `./tripsignal test` | Asks the 20 test questions, checks the answers and writes a report. `--only 1 4 20` asks just those; `--context` uses Context Engine |
| `./tripsignal load` | Sends anything new |
| `./tripsignal elastic` | Shows the project and what is in it |
| `./tripsignal down` | Deletes the project, after you type its name |

`up` and `down` need the Elastic Cloud API key in `.env`. `up` can be run again if it stops part way: it carries on with the same project.

You can also chat with the agent in Kibana, Elastic's web app; `up` prints the address. Open **Agents**, then use the agent dropdown to switch from Elastic's default agent to **TripSignal**. The two test agents only return the saved replies from the last test question, so do not chat with them. `ask` and `test` use AI tokens, which the trial covers up to its limit.

Test questions use saved replies, so the right answers never change. The reports are in `data/agent/`, with each answer next to its model answer.

The agent's background knowledge is in `elastic/guide/`. `up` puts it into Elastic's Context Engine when it can (it could on the trial project); otherwise the agent searches it with the `search_guide` tool. `./tripsignal guide` rewrites the ten line guides from the latest timetable. `places.md`, `questions.md` and `limits.md` are written by hand.

## Daily demo routine

Live train times come from Transport for NSW when the agent is asked, so they need nothing from the Mac. **Alerts do:** Elastic only has the alerts our collector saw at the last `load`. The collector gets the full list of current alerts on its first poll, so starting about 20 minutes before a demo is enough.

**Before (about 20 minutes ahead).** Lid open, charger in. Four Terminal windows, in this order:

| Window | Command | Does |
|---|---|---|
| 1 | `caffeinate -i ./tripsignal run` | Collects alerts and live data, and the day's timetable if not yet fetched |
| 2 | `./tripsignal process` | Turns them into clean records |
| 3 | `./tripsignal probe --watch` | Optional: looks up any train cancelled before it leaves |
| 4 | `while true; do ./tripsignal load; sleep 600; done` | Sends new data to Elastic every 10 minutes |

When the first load in window 4 has finished, check `./tripsignal elastic` (project up, last load time) and `./tripsignal compare` (our departures agree with Trip Planner).

**During.** Chat in Kibana: Agents, then **TripSignal** in the agent dropdown. Or use `./tripsignal ask "..."`, which also shows the tools used. Alerts will be about 10 minutes old at most, plus processing. Each question uses AI tokens.

**After.** Stop window 4, then 3, then 1. Wait a minute, stop 2, then run `./tripsignal load` once more.

**Once a day.** Check `./tripsignal elastic` for the project's age: the free trial lasts 14 days. Look in `data/probe/` for new `cancelled-*.json` files. Leaving windows 1 and 2 running all day, if the Mac can stay awake, gives the agent more history.

**When finished with Elastic.** Run `./tripsignal down`. It asks you to type the project's name, and keeps all data on the Mac.

## Start at login (optional)

```bash
scripts/install_launchd.sh           # install
scripts/install_launchd.sh remove    # undo
```

The Mac can still sleep, which leaves gaps in the data.

## If something fails

| Message | Try |
|---|---|
| `key rejected` | Check the token in `.env`, with no spaces or line breaks |
| `key refused (HTTP 401)` | Nothing, at first; the collector retries for an hour. If it then stops, run `./tripsignal check` |
| `HTTP 404` | The feed address has changed; update `config/feeds.toml` |
| `rate limit or daily quota reached` | Wait; the collector slows down by itself |
| `permission denied: ./tripsignal` | Run `chmod +x tripsignal scripts/*.sh` |
| `must start a trial before creating projects` | Start the trial yourself in the Elastic Cloud console, then run `up` again |
| `waiting for the new login to work everywhere` | Nothing: normal on a new project. `up` waits up to 15 minutes |
| `HTTP 401` from Elastic during `up` | Run `up` again; it carries on with the same project |

## Tests

```bash
python3 -m venv .venv
.venv/bin/pip install pytest pyyaml jinja2
.venv/bin/python -m pytest
```

All 135 tests should run, with one skipped: it compares our feed reader with Google's `protobuf` library, which is optional. Without pyyaml and jinja2, the agent's workflow and scenario checks are skipped.

## Data credit

Contains transport data from Transport for NSW. TfNSW lists its real-time trip update and alert feeds under Creative Commons Attribution. TripSignal is not an official TfNSW service.
