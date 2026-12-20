# Where TripSignal stands

Updated 20 December 2026. Claude reads this at the start of every session. Keep it current: when something here is done or answered, change it in the same commit.

## Now

Everything is built up to the point where the Elastic trial starts. All 128 tests pass, but **nothing has run against real Elastic**, only a stand-in. Expect to fix a few things on the first real day.

We follow the AI-native SDLC playbook (https://claude.com/resources/articles/the-ai-native-sdlc-playbook): intent, spec, plan, build, test, deploy, maintain. The user approves each step before the next. The intent, the spec, plans 0001 to 0004 and the 20 model answers are approved. We are between test and deploy.

New to the project? Start with `docs/data-collection.md`.

## Weekend data, checked 20 December

- **Saturday 19 December, 1:10 pm to 9:11 pm: good.** Polls every 30 seconds. 8 TfNSW server errors (502, 504) around 1 pm, handled by retries.
- **After 9:11 pm the Mac slept** with the lid closed on battery (power log: "Clamshell Sleep"). The run was meant to end about 8 pm, so nothing planned was lost. Polls after that came only in short bursts until 10:53 am Sunday. They are kept, but Saturday's daily totals undercount trains after 9 pm.
- `load --dry-run`: 9,132 documents, 13.7 MB, all fit their indexes. Processing is caught up.
- **Only 74% of Sydney Trains trips matched the timetable on Saturday afternoon** (Friday 99.5%, Sunday 100%; plan 0002 needs 99%). TfNSW's new timetable, fetched 1:10 pm, dropped every trip with timetable version 666, but the live feed kept sending about 120 of them all afternoon. All were in Friday's timetable. Processing only looks in the newest one. Being fixed on branch `fix/timetable-switch`; Saturday must be reprocessed afterwards. Until then these trains have no due times, and cancelled ones have no stations, so `probe --watch` cannot see them.
- `probe --watch` caught no cancellations overnight. The newest are 140H and 140J on Saturday.
- Plan 0001 replaced the 24-hour run with three runs (Friday night, Saturday afternoon, Monday peak). Plan 0002 still says "24 hours" in places; it means those three runs.

## Next, in order

1. **Collect Monday's morning peak,** 21 December, 6:30 to 9:30 am. **Lid open, charger in:** `caffeinate -i` does not stop sleep when the lid closes. Three terminals: `caffeinate -i ./tripsignal run`, `./tripsignal process` and `./tripsignal probe --watch`. An afternoon run from 3:30 to 6:30 pm is optional. Stop the watcher first, then `run`, wait a minute, then `process`. Afterwards check `status --hours 4`: at least 99% of polls should succeed while it runs. Also check that at least 99% of Sydney Trains trips match the timetable (plan 0002).
2. **Settle how cancelled trains appear in Trip Planner** (see below), and change the agent if they are not marked.
3. **Start the Elastic trial and run `up`.** It lasts 14 days, so not before step 1. It needs an Elastic Cloud API key in `.env`. Fix what differs from the stand-in. The list to prove is in plan 0004's build notes and plan 0003.
4. **Run `test --only 1 4 20`** to measure tokens, then all 20, then all 20 with `--context`. Pass: 17 of 20, with nothing invented.
5. **Ask five live questions** and check them with `compare`.

## Open questions

- **Does Trip Planner mark a train cancelled before it leaves?** Unknown. Looking up old trains proves nothing, because Trip Planner drops live data once they have gone. `probe --watch` catches one in time. Warning can be short: 140H on 19 December was marked 13 minutes before it was due. If Trip Planner does not mark them, the agent needs cancellations from our own collector, which means the Mac must be running during a demo. Look for a better way first.
- **Scenario 4 assumes the answer is yes.** Its saved reply says CANCELLED, which we have not seen for real.
- **Can Context Engine be switched on in a trial project?** `up` tries. If not, the agent uses `search_guide`. The user was asked to request access.
- **May we publish TfNSW timetable and Trip Planner data?** The licence for those is unconfirmed. `tests/scenarios/` contains real replies, so keep any GitHub repo private until it is.
- **Is `elastic/guide/places.md` right?** The user has not commented on it yet.

## Decided, and why

- **Live answers are fetched when asked,** from Trip Planner through Elastic Workflows. Alerts and history are loaded in batches. Streaming everything from the Mac is the fallback; it would cost several times more.
- **Elastic cannot poll the live feeds itself:** they are protobuf, which needs decoding first. That is what the collector and processing are for.
- **The project is created and deleted on demand** (`up`, `down`) to keep costs low. Rough estimates, not quotes: US$20 a month on demand, US$40 with on-request live answers, US$160 to US$260 if always streaming.
- **The collector avoids midnight** only by choice of run times. It refused to continue once at 23:59:52 on 18 December after an HTTP 401; the cause at TfNSW is unknown. It now retries for an hour.

## Working with the user

- In Sydney, on a MacBook Air, comfortable with some Terminal. Explain which command does what, and which window it belongs in.
- Write like a person: plain words, short sentences. Lead with the answer.
- Say when something is a guess, has not been tested, or was wrong earlier.
- They care that the agent's answers are complete. The standard is in `elastic/agent/instructions.md`, with examples in `tests/scenarios/README.md`.
- Tell them before anything that costs money, deletes data or starts the trial.
