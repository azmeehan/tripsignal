# Where TripSignal stands

Updated 20 December 2026. Claude reads this at the start of every session. Keep it current: when something here is done or answered, change it in the same commit.

## Now

Everything is built up to the point where the Elastic trial starts. All 128 tests pass, but **nothing has run against real Elastic**, only a stand-in. Expect to fix a few things on the first real day.

We follow the AI-native SDLC playbook (https://claude.com/resources/articles/the-ai-native-sdlc-playbook): intent, spec, plan, build, test, deploy, maintain. The user approves each step before the next. The intent, the spec, plans 0001 to 0004 and the 20 model answers are approved. We are between test and deploy.

## Next, in order

1. **Check the weekend's data.** The collector was stopped on Sunday 20 December, about 11 am. Run `./tripsignal status --hours 24` and `./tripsignal load --dry-run`. Ask whether `probe --watch` caught anything overnight.
2. **Collect Monday's morning peak,** 21 December, 6:30 to 9:30 am, in three terminals: `caffeinate -i ./tripsignal run`, `./tripsignal process` and `./tripsignal probe --watch`. An afternoon run from 3:30 to 6:30 pm is optional. Stop the watcher first, then `run`, wait a minute, then `process`.
3. **Settle how cancelled trains appear in Trip Planner** (see below), and change the agent if they are not marked.
4. **Start the Elastic trial and run `up`.** It lasts 14 days, so not before steps 1 and 2. It needs an Elastic Cloud API key in `.env`. Fix what differs from the stand-in. The list to prove is in plan 0004's build notes and plan 0003.
5. **Run `test --only 1 4 20`** to measure tokens, then all 20, then all 20 with `--context`. Pass: 17 of 20, with nothing invented.
6. **Ask five live questions** and check them with `compare`.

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
