"""Create or update the agent in Elastic from the files in elastic/. Safe to repeat."""
import json
import re
from pathlib import Path

from tripsignal.collector.config import Config, read_key
from tripsignal.elastic.documents import GUIDE, queries
from tripsignal.elastic.http import Client, ElasticError

from .guide import documents

CONNECTOR = "tripsignal-tfnsw"
CONTEXT_ID = "tripsignal-guide"
CONTEXT_INDEX = f"ai-index-idx-{CONTEXT_ID}"    # Context Engine requires this prefix
FROZEN = "transport-frozen"                     # holds the saved replies for one test question at a time
LIVE, TEST, TEST_CONTEXT = "tripsignal", "tripsignal-test", "tripsignal-test-context"
TEST_RULE = ("\n\nThe time now\nEach message starts with the current Sydney time. Treat it as the time now, "
             "and ignore any other date you have been given.\n")


def settings(root: Path) -> dict:
    return json.loads((root / "elastic/agent/settings.json").read_text())


def _param(p: dict) -> dict:
    out = {"type": p["type"], "description": p["description"]}
    return out | ({"optional": True, "defaultValue": p["default"]} if "default" in p else {})


def live_tools(root: Path) -> dict[str, dict]:
    tools = {name: {"type": "workflow", "description": t["description"],
                    "configuration": {"workflow_id": workflow_id(t["workflow"]), "wait_for_completion": True}}
             for name, t in settings(root)["workflow_tools"].items()}
    found = queries(root)
    for name in settings(root)["query_tools"]:
        q = found[name]
        tools[name] = {"type": "esql", "description": q["description"], "configuration": {
            "query": "\n".join(q["query"]), "params": {k: _param(p) for k, p in q["params"].items()}}}
    return tools


def test_tools(root: Path) -> dict[str, dict]:
    """The same names, descriptions and inputs, but they return the saved replies."""
    config, found = settings(root), queries(root)
    inputs = {n: t["params"] for n, t in config["workflow_tools"].items()} | {
        n: found[n]["params"] for n in config["query_tools"]}
    tools = {}
    for name, live in live_tools(root).items():
        # The inputs change nothing, but the query has to mention them.
        asked = [f"| EVAL {', '.join(f'asked_{k} = ?{k}' for k in inputs[name])}"] if inputs[name] else []
        tools[f"test_{name}"] = {"type": "esql", "description": live["description"], "configuration": {
            "query": "\n".join([f"FROM {FROZEN}", f'| WHERE tool == "{name}"', *asked,
                                "| SORT position ASC", "| KEEP about, reply", "| LIMIT 20"]),
            "params": {k: _param(p) for k, p in inputs[name].items()}}}
    return tools


def workflow_id(name: str) -> str:
    return f"tripsignal-{name.replace('_', '-')}"


def agent(root: Path, test: bool, context: bool) -> dict:
    """One agent. With Context Engine it reads the guide from there, without search_guide."""
    config = settings(root)
    tools = [*config["workflow_tools"], *config["query_tools"]]
    text = (root / "elastic/agent/instructions.md").read_text()
    if context:
        tools.remove("search_guide")
        text = text.replace("search_guide", "your knowledge of the network guide")
    if test:
        text = re.sub(rf"\b({'|'.join(tools)})\b", r"test_\1", text) + TEST_RULE
        tools = [f"test_{t}" for t in tools]
    inner = {"instructions": text, "tools": [{"tool_ids": tools}], "enable_elastic_capabilities": False}
    if context:
        inner["ai_indices"] = [CONTEXT_ID]
    about = config["agent"]
    return {"name": about["name"] + (" test" if test else "") + (" with Context Engine" if test and context else ""),
            "description": about["description"] + (" Answers from saved replies." if test else ""),
            "labels": about["labels"], "configuration": inner}


def _save(kibana: Client, path: str, body: dict, create: dict, at_id: bool = False) -> None:
    """Update it if it exists, create it if not."""
    parent, _, key = path.rpartition("/")
    try:
        kibana.send("GET", path)
    except ElasticError as e:
        if e.status != 404:
            raise
        kibana.send("POST", path if at_id else parent, ({} if at_id else {"id": key}) | body | create, retry=False)
    else:
        kibana.send("PUT", path, body)


def _connector(cfg: Config, kibana: Client) -> None:
    key = read_key(cfg.root)
    body = {"name": "TripSignal: Transport for NSW", "config": {"url": f"{cfg.base_url}/v1/tp", "hasAuth": False, "authType": None},
            "secrets": {"secretHeaders": {"Authorization": f"apikey {key}"}}}
    try:
        _save(kibana, f"/api/actions/connector/{CONNECTOR}", body, {"connector_type_id": ".http"}, at_id=True)
    except ElasticError as e:
        raise ElasticError(e.status, e.reason.replace(key, "[key]")) from None


def _index(es: Client, name: str, fields: dict) -> None:
    try:
        es.send("PUT", f"/{name}", {"mappings": {"dynamic": "strict", "properties": fields}})
    except ElasticError as e:
        if "already exists" not in str(e):
            raise


def _context(cfg: Config, es: Client, kibana: Client) -> None:
    """Put the guide into Context Engine. Our reviewed text goes in as it is, so no AI rewrites it."""
    kibana.send("POST", "/internal/kibana/settings", {"changes": {"contextEngine:enabled": True}},
                headers={"x-elastic-internal-origin": "kibana"})
    _index(es, CONTEXT_INDEX, {
        "title": {"type": "text"}, "description": {"type": "text"}, "type": {"type": "keyword"}, "tags": {"type": "keyword"},
        "content": {"type": "text", "fields": {"semantic": {"type": "semantic_text"}}}})
    lines = []
    for d in documents(cfg.root):
        lines += [{"index": {"_id": d["_id"]}}, {"title": d["title"], "type": d["kind"], "tags": ["tripsignal", *d["lines"]],
                  "description": f"Network guide: {d['title']}", "content": d["text"]}]
    reply = es.send("POST", f"/{CONTEXT_INDEX}/_bulk?refresh=wait_for",
                    "".join(json.dumps(x) + "\n" for x in lines).encode(), timeout=300)
    if reply.get("errors"):
        raise ElasticError(None, "some guide documents were rejected")
    kibana.send("PUT", f"/api/context_engine/ai_index/{CONTEXT_ID}", {
        "description": "Sydney Trains and Metro lines, stations, places, changes, and what TripSignal covers.",
        "dest": {"type": "index", "value": CONTEXT_INDEX}, "automations": [], "sources": []})


def install(cfg: Config, es: Client, kibana: Client, say) -> bool:
    """Everything the agent needs. Returns whether Context Engine is in use."""
    _connector(cfg, kibana)
    say("  Connection to Transport for NSW saved. Its key is encrypted in Elastic.")
    for t in settings(cfg.root)["workflow_tools"].values():
        _save(kibana, f"/api/workflows/workflow/{workflow_id(t['workflow'])}",
              {"yaml": (cfg.root / f"elastic/workflows/{t['workflow']}.yaml").read_text()}, {})
    _index(es, FROZEN, {"tool": {"type": "keyword"}, "position": {"type": "integer"},
                        "about": {"type": "keyword"}, "reply": {"type": "text"}})
    tools = live_tools(cfg.root) | test_tools(cfg.root)
    for name, t in tools.items():
        body = {k: v for k, v in t.items() if k != "type"} | {"tags": ["tripsignal"]}
        _save(kibana, f"/api/agent_builder/tools/{name}", body, {"type": t["type"]})
    say(f"  2 workflows and {len(tools)} tools saved.")
    try:
        _context(cfg, es, kibana)
        context = True
        say("  Context Engine is on, using the network guide.")
    except ElasticError as e:
        context = False
        say(f"  Context Engine is not available ({e}).")
        say(f"  The agent searches {GUIDE} instead. To try again, turn on Context Engine in Kibana's")
        say("  Advanced Settings, then run ./tripsignal up.")
    wanted = {LIVE: agent(cfg.root, False, context), TEST: agent(cfg.root, True, False)}
    if context:
        wanted[TEST_CONTEXT] = agent(cfg.root, True, True)
    for key, body in wanted.items():
        # "shared" lets you see the agent in Kibana, where you sign in as a different user.
        # The name can only be given when the agent is created. Elastic refuses it in an update.
        name = body.pop("name")
        _save(kibana, f"/api/agent_builder/agents/{key}", body, {"name": name, "access_control": {"access_mode": "shared"}})
    say(f"  {len(wanted)} agents saved: {', '.join(wanted)}.")
    return context
