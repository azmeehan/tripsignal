# How TripSignal collects its data

An introduction for anyone new to the project. The decisions themselves are in `plans/0001-tripsignal-collector.md`, `plans/0002-tripsignal-processing.md` and `plans/0003-tripsignal-elastic.md`. If this page and a plan disagree, the plan wins.

Written 20 December 2026.

## The goal

TripSignal is an assistant for Sydney Trains and Metro passengers. You ask something like "Is my train from Parramatta to Chatswood affected?" It answers using what is happening on the network now, and shows where the answer came from and how old that information is.

That needs data about the network. Transport for NSW (TfNSW) publishes it free, with an API key. The **collector** is the small program that fetches that data and saves it.

## 1. Choose what to collect

TfNSW offers three kinds of data, for both trains and Metro.

| What | What it tells you | How often we fetch it |
|---|---|---|
| Trip updates | Where each train is, how late it is, whether it is cancelled | Every 30 seconds |
| Alerts | Messages such as "Trackwork at Revesby this weekend" | Every 30 seconds |
| Timetable | What should happen: every scheduled train and stop | Once a day, after 4 am Sydney time |

All three are needed. Live data only makes sense against the timetable. "This train is 6 minutes late" needs to know when it was due. A cancelled train lists no stops, so the timetable tells us which stations it would have served.

**Why every 30 seconds?** It is fresh enough for a passenger, and it uses about 19% of TfNSW's daily limit of 60,000 requests.

The feed list is in `config/feeds.toml`.

## 2. Save first, understand later

This is the most important rule. **Every reply from TfNSW is saved exactly as it arrived, before anything tries to read it.**

Reading the data is where bugs happen. If we kept only our interpretation and it was wrong, the real data would be gone. Because the originals are kept, a bug can be fixed and the old data replayed through the corrected code. That has already happened: on 19 December, a timing problem left 152 trains without departure times. The code was fixed and the whole afternoon reprocessed from the saved files.

Habits that support this:

- **Skip repeats.** If a reply is identical to the last one, the poll is logged but no second copy is saved. Alerts often do not change for minutes.
- **Log every poll.** Each request records its time (UTC), result, size and a checksum of the content. The log shows exactly when collection ran and when it did not.
- **Write safely.** Each file is written under a temporary name, then renamed, so a crash cannot leave a half-written file.
- **Never delete data automatically.** At 10 GB, or under 1 GB of free disk, the collector stops and says so.

Raw files are in `data/raw/`, the poll log in `data/log/`. Git ignores both.

## 3. Handle the unreliable parts calmly

TfNSW's servers fail sometimes, and so do home networks.

- **Retry politely.** Wait longer after each failure, up to five minutes. One failing feed does not stop the others.
- **Know the trap.** TfNSW reports "too many requests" as HTTP 403, the same code as a rejected key.
- **Tolerate a refused key, briefly.** A key that has been working gets an hour of retries; one refusal once ended a healthy overnight run. A key refused from the start stops the collector at once.
- **Protect the key.** It is never printed, logged or put in a web address.

## 4. Keep it simple and local

The collector runs on a MacBook and uses only Python's standard library: nothing extra to install or maintain. Its job is narrow: fetch, save, log.

Making the data useful happens in a **separate step, processing** (see `docs/data-processing.md`): matching trains to the timetable, dropping NSW Trains services, working out delays, separating alerts in force now from future ones. Keeping the two apart means a processing bug can never stop collection.

## 5. Test against real conditions

Automated tests use a fake TfNSW server for the tricky cases: crashes, timeouts, bad keys, daylight saving. The real network behaves differently at different times, so we also collect real data in three runs, about 14 hours in all:

| Run | Why | State |
|---|---|---|
| Friday night, 18 December | A quiet evening | Done |
| Saturday afternoon, 19 December | Weekend services and trackwork | Done, 1:10 pm to 9:11 pm |
| Monday morning peak, 21 December | The busiest time | To come |

The original plan was one continuous 24-hour run. It changed because a weekend 24 hours would miss a weekday rush, when disruption matters most.

The runs answer practical questions:

- Is the collector reliable? Target: 99% of polls succeed while it is running.
- How much data is there a day? That sets the Elastic cost.
- Do at least 99% of Sydney Trains trips match the timetable?

**Keep the Mac's lid open and the charger in during a run.** `caffeinate -i` stops idle sleep but not sleep from closing the lid. On 19 December the lid was closed after the planned run, and the poll log shows only short bursts after that.

## 6. Where the data goes

The first idea was to stream everything from the Mac into Elastic, the search and AI platform the assistant runs on. The Mac would run all day and Elastic would ingest all day: roughly US$160 to US$260 a month.

Testing showed TfNSW's **Trip Planner** can answer live questions directly, such as next departures or routes from A to B, with delays. So the approach changed:

| Need | Source |
|---|---|
| Live answers | Elastic asks Trip Planner when a question comes in. No Mac needed |
| Alerts | Our collector. Trip Planner's alerts were unreliable: in one test it showed 2 when our feed had 5 in force at Central alone |
| History, such as "is this train usually late?" | Our saved data, loaded into Elastic in batches |

That brings the estimate to roughly US$20 to US$40 a month. These are rough figures, not quotes. Streaming from the Mac remains the fallback.

## The open question

We do not yet know whether **Trip Planner marks a train cancelled before it leaves**. If it does, the live approach works fully. If not, the assistant needs our collector's cancellations, and the Mac must be running during a demo.

Looking up old trains cannot settle it, because Trip Planner drops a train's live details once it has gone. During collection runs, `./tripsignal probe --watch` waits for a cancellation and asks Trip Planner about it straight away. Warning can be short: a train on 19 December was marked cancelled 13 minutes before it was due.

## In one sentence

Fetch everything often, save it unchanged, keep collecting separate from interpreting, test against quiet and busy periods, and use the saved data for alerts and history while live answers come from Trip Planner.
