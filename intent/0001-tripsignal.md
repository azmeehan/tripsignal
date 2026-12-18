# Intent: TripSignal

Author: [your name]. Status: accepted 18 December 2026.
Repo path: `intent/0001-tripsignal.md`

Items marked **(assumed)** are Claude's proposals. Confirm or change them before accepting.

## Problem

When a Sydney trip goes wrong, the information is scattered. Service alerts, live delays, vehicle positions and road hazards sit in separate feeds, and none of them answers the question a traveller has: "Does this affect me, and what should I do?"

## Proposed outcome

TripSignal is a Sydney transport disruption agent. A traveller asks, in plain English, about a trip they are about to take. For example: "I'm at Parramatta and need to be at the airport by 5. What's going wrong?"

TripSignal replies with:

1. Whether current disruptions affect that trip.
2. The best option now, and one fallback.
3. The evidence: which alerts and delays it used, and how old that data is.

When the data is missing or stale, it says so instead of guessing.

### Success measures (assumed)

| Measure | Target |
|---|---|
| Correct on a fixed set of 20 test questions | At least 17 |
| Answers citing at least one source record and its age | 100% |
| Invented alerts, routes or times in the test set | 0 |
| Age of real-time data when queried, in normal running | Trip updates under 60 seconds; alerts under 3 minutes |
| Fresh clone to working system | One command, plus API keys |

## Affected users and systems

**Users**
- Traveller: asks the questions.
- Operator (you): deploys, runs and monitors it from a MacBook Air.

**Source systems: Transport for NSW Open Data**
- Realtime Alerts v2: disruptions by stop, trip or line.
- Realtime Trip Updates: delays to active trips.
- Trip Planner API: route options.
- GTFS timetable bundles: stops, routes and schedules.

**Elastic components (assumed)**
- Elasticsearch: live alerts, delays and stops, queried with ES|QL.
- Kibana: an operations dashboard.
- Context Engine: precomputed knowledge about the network. It supplies context; it does not run the agent.
- Agent Builder: runs the agent and its tools.
- Workflows: calls the Trip Planner API when the agent needs route options.

## Constraints

- **Free or open APIs only.** No paid data. Elastic Cloud and its models are free only within the trial. Continuing after it needs a separate decision.
- **API quota.** The default plan allows 60,000 calls a day and 5 a second. Polling one endpoint every 15 seconds uses 5,760 calls a day, so about 10 endpoints would use the whole quota.
- **Limited history.** TfNSW describes its real-time archive as covering Metro and ferries, with no mention of Sydney Trains. An "is this normal?" comparison for trains needs data we collect ourselves.
- **Trial window.** The Elastic Cloud trial lasts 14 days from sign-up. Anything that can be built without Elastic is built first.
- **Experimental dependency.** Context Engine is experimental. The agent must still answer, with less background knowledge, if it is unavailable.
- **Light local footprint.** The Mac runs only the data collector and tests, with no local Elastic cluster or language model.
- **The model does not calculate routes or times.** Those come from the Trip Planner API or a query. The model selects tools and explains results.
- **Real-time and timetable data do not always match.** Trip IDs can change between timetable versions, and some rail services are duplicated. The design must handle both.
- **Secrets stay out of the repo.** The agent gets a read-only, least-privilege API key.
- **Location is personal.** Traveller questions and locations are not stored beyond what testing needs.

## Out of scope for version 1 (assumed)

- Buses, because of their volume. Start with Sydney Trains and Metro.
- Services that TfNSW assigns to the NSW Trains feed.
- Vehicle positions and road hazards, which a train and metro answer does not need yet.
- Building a journey planner.
- Mobile app, user accounts or ticketing.
- Predicting delays with machine learning.

## Answered

- **Start:** Immediately.
- **Hosting:** Elastic Cloud, using Context Engine with Agent Builder.
- **Hardware:** MacBook Air only, so the language model is hosted.
- **Modes:** Sydney Trains and Metro.
- **Access:** Operator only in version 1.
- **Data terms:** TfNSW lists its real-time trip update and alert feeds as Creative Commons Attribution. Credit TfNSW. Confirm terms for the timetable bundles and Trip Planner before publishing samples.

## Open questions

1. **After the trial:** Stop, pay, or move?

## Decision

- [x] Accepted 18 December 2026: merge, then move to Design (`spec.md`)
- [ ] Closed: record the reason
