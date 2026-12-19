"""Setting up the agent, asking it questions and running the test, against the stand-in."""
import json

from test_elastic import TFNSW_KEY, elastic, go, root  # noqa: F401

from tripsignal.agent import scoring, setup
from tripsignal.collector.config import read_key

TOOLS, AGENTS = "/api/agent_builder/tools/", "/api/agent_builder/agents/"


def answer_like_the_model(e, root, spoil=None):  # noqa: F811
    """Give each test question its model answer, after checking that its own saved replies are in place."""
    def reply(body):
        s = next(s for s in scoring.load(root) if body["input"] == f"It is {s['now']}, Sydney time. {s['question']}")
        saved = sorted(e.docs["transport-frozen"].values(), key=lambda d: d["position"])
        assert [(d["tool"], d["about"], d["reply"]) for d in saved] == [
            (t, r["key"], r["reply"]) for t, rows in s["tools"].items() for r in rows]
        text = spoil[s["id"]] if spoil and s["id"] in spoil else s["answer"]
        return {"conversation_id": "c1", "response": {"message": text}, "model_usage": {"input_tokens": 900, "output_tokens": 100},
                "steps": [{"type": "reasoning"}, {"type": "tool_call", "tool_id": "test_plan_trip", "params": {}}]}
    e.reply = reply


def test_up_sets_up_the_agent_and_can_be_repeated(elastic, root, go):  # noqa: F811
    code, out = go("up", answers=["yes"])
    assert code == 0 and "Context Engine is on" in out and "OK    tool departures" in out and "3 agents saved" in out
    first = json.dumps(elastic.saved, sort_keys=True)
    assert go("up")[0] == 0 and json.dumps(elastic.saved, sort_keys=True) == first
    connector = elastic.saved["/api/actions/connector/tripsignal-tfnsw"]
    assert connector["secrets"] == {"secretHeaders": {"Authorization": f"apikey {TFNSW_KEY}"}}
    everything_else = {k: v for k, v in elastic.saved.items() if "actions" not in k}
    assert TFNSW_KEY not in json.dumps(everything_else) and TFNSW_KEY not in json.dumps(elastic.docs)
    live = elastic.saved[AGENTS + "tripsignal"]["configuration"]
    assert live["ai_indices"] == ["tripsignal-guide"] and "search_guide" not in json.dumps(live)
    assert live["enable_elastic_capabilities"] is False         # otherwise it could call any Elastic API
    record = (root / "data/elastic/project.json").read_text()
    assert TFNSW_KEY not in record and not any(k.removeprefix("ApiKey ") in record for k, r in elastic.keys.items() if "all" in r)


def test_without_context_engine_it_searches_the_guide(elastic, go):  # noqa: F811
    elastic.context = False
    code, out = go("up", answers=["yes"])
    assert code == 0 and "not available" in out and "2 agents saved" in out
    assert "search_guide" in elastic.saved[AGENTS + "tripsignal"]["configuration"]["tools"][0]["tool_ids"]
    assert go("test", "--context")[0] == 1


def test_test_agent_only_has_saved_replies(elastic, go):  # noqa: F811
    go("up", answers=["yes"])
    live, test = (elastic.saved[AGENTS + a]["configuration"] for a in ("tripsignal", "tripsignal-test"))
    ids = test["tools"][0]["tool_ids"]
    assert all(i.startswith("test_") for i in ids) and {i[5:] for i in ids} == {*live["tools"][0]["tool_ids"], "search_guide"}
    for i in ids:
        real, frozen = elastic.saved[TOOLS + i[5:]], elastic.saved[TOOLS + i]
        assert frozen["configuration"]["query"].startswith("FROM transport-frozen") and frozen["description"] == real["description"]
        assert i in test["instructions"] or i[5:] not in live["instructions"]
    assert "test_test_" not in test["instructions"]


def test_ask_and_follow_up(elastic, root, go):  # noqa: F811
    assert "Run ./tripsignal up first" in go("ask", "hello")[1]
    go("up", answers=["yes"])
    asked = []
    elastic.reply = lambda body: asked.append(body) or {
        "conversation_id": "c9", "response": {"message": "**Yes.** It is on time."}, "model_usage": {"input_tokens": 1200, "output_tokens": 34},
        "steps": [{"type": "tool_call", "tool_id": "departures", "params": {"station_id": "200060", "line": ""}}]}
    assert go("ask", "--more", "And then?")[0] == 1
    code, out = go("ask", "Is", "it", "running?")
    assert code == 0 and "It is on time." in out and "used departures (200060)" in out and "1,234 tokens" in out
    go("ask", "--more", "And then?")
    assert [(b["input"], b["agent_id"], b.get("conversation_id")) for b in asked] == [
        ("Is it running?", "tripsignal", None), ("And then?", "tripsignal", "c9")]
    elastic.reply = lambda body: {"response": {"message": ""}}
    assert "gave no answer" in go("ask", "hello")[1]


def test_the_twenty_questions(elastic, root, go):  # noqa: F811
    go("up", answers=["yes"])
    answer_like_the_model(elastic, root)
    for flags in ((), ("--context",)):
        code, out = go("test", *flags)
        assert code == 0 and "20 of 20 passed. 0 had an invented fact." in out and "20,000 tokens" not in out
    reports = sorted((root / "data/agent").glob("*.md"))
    assert len(reports) == 2 and reports[0].read_text().count("### Model answer") == 20


def test_one_invented_fact_fails_the_whole_test(elastic, root, go):  # noqa: F811
    go("up", answers=["yes"])
    good = {s["id"]: s["answer"] for s in scoring.load(root)}
    answer_like_the_model(elastic, root, {4: good[4] + " There is also a 4:33 pm."})
    code, out = go("test")
    assert code == 1 and "19 of 20 passed. 1 had an invented fact." in out and "invented time" in out
    answer_like_the_model(elastic, root, {4: "It is cancelled."})
    assert go("test")[0] == 0                               # 19 of 20, nothing invented
    assert go("test", "--only", "4")[0] == 1 and go("test", "--only", "99")[0] == 1


def test_stops_when_the_agent_keeps_failing_and_never_asks_twice(elastic, root, go):  # noqa: F811
    go("up", answers=["yes"])
    elastic.fail, before = [("converse", 429)] * 9, len(elastic.calls)
    code, out = go("test")
    assert code == 1 and "Three questions in a row" in out and "0 of 20 passed" in out
    assert sum("converse" in path for _, path in elastic.calls[before:]) == 3
    assert list((root / "data/agent").glob("*.md"))


def test_each_key_is_read_by_its_own_name(tmp_path, monkeypatch):
    for name in ("TFNSW_API_KEY", "ELASTIC_CLOUD_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text("# TFNSW_API_KEY=old\nexport TFNSW_API_KEY=one\nELASTIC_CLOUD_API_KEY=two\n# ELASTIC_CLOUD_API_KEY=\n")
    assert (read_key(tmp_path), read_key(tmp_path, "ELASTIC_CLOUD_API_KEY")) == ("one", "two")


def test_a_rejected_connector_never_shows_the_key(elastic, go):  # noqa: F811
    real = elastic.kibana
    elastic.kibana = lambda m, p, a, b: (400, {"message": f"bad header apikey {TFNSW_KEY}"}) if "actions" in p and m == "POST" else real(m, p, a, b)
    assert "bad header apikey [key]" in go("up", answers=["yes"])[1]


def test_setup_files_agree(root):  # noqa: F811
    assert len(setup.live_tools(root)) == 9 and len(setup.test_tools(root)) == 9
