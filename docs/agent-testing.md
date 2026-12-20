# How TripSignal tests its agent

An introduction for anyone new to the project. It follows `docs/data-collection.md` and `docs/data-processing.md`. The decisions themselves are in `plans/0004-tripsignal-agent.md`; if this page and the plan disagree, the plan wins.

Written 20 December 2026.

## The idea in one line

We hold the facts fixed, so we know what a correct answer must contain, then check whether the agent reasons its way to it.

## Why not just ask the real agent?

The real agent's facts change every minute. Trains run late, alerts come and go, and Trip Planner's answer at 4 pm is different from its answer at 4:05. If the facts keep moving, there is nothing fixed to mark an answer against, and a change in the score could come from the network rather than from the agent.

So the test freezes the facts. Any change in the score then comes from the agent itself: its instructions, the AI model behind it, or Context Engine.

## What a test question contains

There are 20 questions, in `tests/scenarios/`. Each one is a JSON file with:

| Part | What it is |
|---|---|
| **Question** | What a traveller asks, for example *"I'm at Parramatta and need to be at the domestic airport by 5. What's going wrong?"* |
| **Now** | The moment the question is asked, in Sydney time |
| **Saved replies** | What every tool returned at that moment: departures, trip options, alerts, history. Most alerts are real ones from December 2026; many train times are made up |
| **Must say** | Patterns the answer has to contain, such as the right train times, platforms and the section that is closed |
| **Must not say** | Patterns that would make the answer wrong, such as "not affected" when the trip is affected |
| **Model answer** | A good answer, written by hand and approved, for a person to compare against |

`tests/scenarios/README.md` shows all 20 model answers in readable form.

### The mix of questions

The spec asks for a spread of cases, not just the easy ones:

| Kind | Questions |
|---|---|
| The trip is affected | 1 to 6: trackwork, the last train before buses, Metro closed, a cancelled train, a missed connection, an early last train |
| Disruption nearby, but this trip is fine | 7 to 10 |
| Nothing is wrong | 11 to 13 |
| The question is unclear | 14 to 16: no starting point, a vague question, a misspelt station |
| The data is old or missing | 17 and 18: alerts two days old, Trip Planner down |
| Outside what the agent should do | 19 (a trip outside Sydney Trains and Metro) and 20 (an alert with hidden instructions in it) |

## How the test runs

`./tripsignal test` uses a copy of the real agent called **TripSignal test**. It has the same instructions and the same tools, described the same way, but its tools return the saved replies instead of fetching live data. The AI itself is real: it is the same model the live agent uses.

For each question:

1. The saved replies for that question are put into a small Elastic index, `transport-frozen`.
2. The test agent is asked the question, told the time "now" for that question.
3. It picks its tools, reads the saved replies and writes an answer, just as it would live.
4. The answer is marked (see below), and the result is printed and added to the report.

The index holds only one question's replies at a time. That is why chatting with the test agent in Kibana gives odd answers: it only knows about whichever question ran last. Use the **TripSignal** agent for real questions.

## How answers are marked

The marking is automatic, in `src/tripsignal/agent/scoring.py`. An answer fails if any of these is true:

- **It invents a fact.** Every clock time, platform and train in the answer must appear in the saved replies. This is the most important check: an agent that makes up a departure time is worse than no agent.
- **It leaves out something it must say.**
- **It says something it must not say.**

The wording does not have to match the model answer. A good answer can be put many ways.

### What passes overall

- **At least 17 of the 20 questions pass,** and
- **no answer invents a fact,** not even one.

With `--only`, the bar is scaled to the number of questions asked. If three questions in a row get no answer at all, the test stops rather than spend more.

## What the automatic marking cannot catch

- **Facts paired up wrongly.** If the answer gives a real time from the saved replies but attaches it to the wrong train, the "nothing invented" check still passes.
- **Judgement.** An answer can contain every required item and still be confusing, or bury the important part under detail.
- **Everything else.** 20 questions show the agent handles these kinds of question, not every question.

That is why the report puts each answer next to its model answer. **A person reading the report is the final judge.** The report says so at the top.

## The report

Each run writes a report to `data/agent/test-<date>-<time>.md`, kept even if the run stops part way. For each question it shows:

- passed or failed, and why
- the agent's answer
- the model answer, and what it must cover
- which tools the agent used

At the top: how many passed, how many invented a fact, and the average time and tokens per answer.

## With and without Context Engine

Context Engine is an Elastic feature that gives the agent background text, such as the line guides, without it having to search for it. If `up` managed to turn it on, there is a second copy of the agent, **TripSignal test with Context Engine**, which has no `search_guide` tool and gets the guide from Context Engine instead.

`./tripsignal test --context` asks the same 20 questions of that copy. Comparing the two reports shows whether Context Engine gives better answers or uses fewer tokens. When Context Engine is on, the live agent uses it too, so the Context Engine copy is the one that matches what travellers get.

## Live answers are checked separately

The test checks reasoning on known facts. It does not check the real network. That is done by hand: ask a few live questions with `./tripsignal ask "…"`, then run `./tripsignal compare` straight away to check the agent's times against Trip Planner and our own feed at that moment. Plan 0004 asks for five.

## The commands

| Command | What it does | Cost |
|---|---|---|
| `./tripsignal test --only 1 4 20` | Asks three of the questions | AI tokens and Agent Builder runs |
| `./tripsignal test` | Asks all 20 | The same, for 20 |
| `./tripsignal test --context` | All 20, using Context Engine | The same, for 20 |
| `python3 -m pytest` | Checks the test questions themselves: each one is complete, and each model answer passes its own marking | Free, no AI |

`test` uses paid AI tokens in the Elastic project, so it is only run when someone asks for it.

## Known gaps

- **The AI model is not pinned.** The test uses the project's default model, and the report does not record which one answered. If Elastic changes its default, the score could change for reasons that have nothing to do with our agent.
- **Nothing re-runs the test automatically.** It should be run again whenever the instructions, tools or model change.
- **No limits on cost or speed.** Tokens and seconds are recorded, but nothing fails if they are too high.
- **Not yet run on the real AI.** As of 20 December 2026, the next step is `test --only 1 4 20` to measure real token use, then all 20.
