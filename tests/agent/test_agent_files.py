import json
import re
from pathlib import Path

import pytest

from tripsignal.agent import scoring
from tripsignal.elastic.documents import queries

yaml = pytest.importorskip("yaml")
pytest.importorskip("jinja2")
from liquid import render  # noqa: E402

ROOT = Path(__file__).parents[2]
FLOWS = {p.stem: yaml.safe_load(p.read_text()) for p in (ROOT / "elastic/workflows").glob("*.yaml")}
SETTINGS = json.loads((ROOT / "elastic/agent/settings.json").read_text())
SCENARIOS = scoring.load(ROOT)


def reply(flow, data, **inputs):
    given = {"line": "", **inputs}
    return render(FLOWS[flow]["steps"][-1]["with"]["text"], inputs=given, now="2026-12-19T02:27:30Z",
                  steps={"get": {"output": {"data": data}} if data is not None else {"error": "failed"}})


def event(due, live, line="T1", **more):
    e = {"departureTimePlanned": due, "location": {"properties": {"platformName": "Platform 16"}},
         "transportation": {"disassembledName": line, "destination": {"name": "Berowra via Gordon"}},
         "properties": {"RealtimeTripId": "150H.1247.157"}} | more
    return e | ({"departureTimeEstimated": live} if live else {})


def test_departures_reply():
    data = {"stopEvents": [event("2026-12-19T02:27:00Z", "2026-12-19T02:31:20Z"), event("2026-12-19T02:40:00Z", None, "T4"),
                           event("2026-12-19T02:41:00Z", None, isCancelled=True)]}
    text = reply("departures", data)
    assert "- due 13:27, expected 13:31, T1 to Berowra via Gordon, Platform 16, run 150H\n" in text
    assert "due 13:40, no live time, T4" in text and text.count("CANCELLED") == 1 and "asked Sat 19 Dec 13:27" in text
    only = reply("departures", data, line="T4")
    assert only.count("- due") == 1 and "T4" in only


@pytest.mark.parametrize("flow", ["departures", "plan_trip"])
@pytest.mark.parametrize("data", [None, {}, {"stopEvents": [], "journeys": []}])
def test_a_failed_request_never_looks_like_good_news(flow, data):
    assert "Live status is unknown" in reply(flow, data)


def test_plan_trip_reply():
    def end(name, kind, due, live):
        return {"disassembledName": name, f"{kind}TimePlanned": due, f"{kind}TimeEstimated": live}
    ride = {"isRealtimeControlled": True, "transportation": {"disassembledName": "T1", "destination": {"name": "City"}, "product": {"class": 1}},
            "origin": end("Parramatta Station, Platform 3", "departure", "2026-12-19T02:28:00Z", "2026-12-19T02:29:18Z"),
            "destination": end("Central Station, Platform 16", "arrival", "2026-12-19T02:56:00Z", "2026-12-19T02:56:48Z")}
    later = ride | {"isRealtimeControlled": False}
    walk = {"duration": 240, "transportation": {"product": {"class": 100}}, "destination": {"name": "Town Hall"}, "origin": {}}
    text = reply("plan_trip", {"journeys": [{"interchanges": 1, "legs": [ride, walk]}, {"interchanges": 0, "legs": [later]}]})
    assert "Option 1, 1 changes" in text and "Option 2, 0 changes" in text and "walk about 4 min to Town Hall" in text
    assert "leave Parramatta Station, Platform 3 due 13:28, expected 13:29; arrive Central Station, Platform 16 due 13:56, expected 13:56" in text
    assert "due 13:28, no live time" in text


def test_workflows_follow_elastics_rules():
    for name, flow in FLOWS.items():
        assert "inputs" not in flow and flow["triggers"][0]["inputs"], name      # ignored at the top level
        assert flow["steps"][0]["connector-id"] == "tripsignal-tfnsw"
        assert "apikey" not in json.dumps(flow).lower()
        used = set(re.findall(r"inputs\.(\w+)", json.dumps(flow)))
        assert used == {i["name"] for i in flow["triggers"][0]["inputs"]}, name
    assert {t["workflow"] for t in SETTINGS["workflow_tools"].values()} == set(FLOWS)


def test_agent_tools_and_instructions_agree():
    tools = {*SETTINGS["workflow_tools"], *SETTINGS["query_tools"]}
    assert set(SETTINGS["query_tools"]) == set(queries(ROOT))
    text = (ROOT / "elastic/agent/instructions.md").read_text()
    assert {t for t in tools if t not in text} <= {"upcoming_alerts"}


def test_scenarios_are_complete():
    tools = {*SETTINGS["workflow_tools"], *SETTINGS["query_tools"]}
    assert [s["id"] for s in SCENARIOS] == list(range(1, 21))
    for s in SCENARIOS:
        assert set(s["tools"]) <= tools and s["expect"] and s["must"] and s["source"], s["id"]
        for p in (*s["must"], *s["must_not"]):
            re.compile(p)
        assert not scoring.invented(s, "Nothing to add."), s["id"]


def test_scenario_replies_look_like_real_ones():
    row = re.compile(r"- due \d\d:\d\d, (expected \d\d:\d\d|no live time), \w\d to .+, (Platform \d+|platform not given), run \w+(, CANCELLED)?$")
    for s in SCENARIOS:
        for r in s["tools"].get("departures", []):
            assert all(row.match(x) for x in r["reply"].splitlines() if x.startswith("- ")), s["id"]


def test_scoring():
    s = next(x for x in SCENARIOS if x["id"] == 4)
    good = "Affected. The 3:57 pm to North Sydney is cancelled. Take the 4:05 pm T1 from platform 16, due and expected 16:05."
    assert scoring.check(s, good) == []
    assert scoring.invented(s, "Take the 4:09 pm from platform 12, train 999X.") == ["time 16:09", "platform 12", "train 999X"]
    assert "missing: cancel" in scoring.check(s, "Take the 4:05.")
    assert scoring.times("at 5pm, 5:07 pm, 17:30 and 12:15 am") == {1020, 1027, 1050, 15}
