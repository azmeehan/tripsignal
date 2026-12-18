# TripSignal

An agent that explains how current disruptions affect a Sydney Trains or Metro trip.

**Status:** the feed collector is built. The agent is not built yet.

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

Data is saved in `data/`, which Git ignores. Collection stops at 10 GB and deletes nothing. Change `max_gb` in `config/feeds.toml` if needed.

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
| `HTTP 404` | The feed address has changed; update `config/feeds.toml` |
| `rate limit or daily quota reached` | Wait; the collector slows down by itself |
| `permission denied: ./tripsignal` | Run `chmod +x tripsignal scripts/*.sh` |

## Tests

```bash
python3 -m venv .venv
.venv/bin/pip install pytest
.venv/bin/python -m pytest
```

## Data credit

Contains transport data from Transport for NSW. TfNSW lists its real-time trip update and alert feeds under Creative Commons Attribution. TripSignal is not an official TfNSW service.
