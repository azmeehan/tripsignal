"""Commands: up, load, elastic, down, ask, test."""
import json
import sys
from datetime import datetime

from tripsignal.agent import chat, setup
from tripsignal.collector.config import Config, read_key

from . import cloud
from .documents import GUIDE, INDICES, mappings, queries
from .http import Client, ElasticError
from .load import Pending, dry_run, guide, load, load_guide, read_state


COMMANDS = ("up", "load", "elastic", "down", "ask", "test")


def add_commands(sub) -> None:
    sub.add_parser("up", help="create the Elastic project and agent, and load the data")
    q = sub.add_parser("ask", help="ask the agent a question")
    q.add_argument("question", nargs="+")
    q.add_argument("--more", action="store_true", help="follow up the last question")
    t = sub.add_parser("test", help="ask the agent the 20 test questions and check its answers")
    t.add_argument("--only", nargs="+", type=int, metavar="N", help="only these question numbers")
    t.add_argument("--context", action="store_true", help="use the agent that has Context Engine")
    sub.add_parser("load", help="send new clean data to Elastic").add_argument(
        "--dry-run", action="store_true", help="check and measure the data without contacting Elastic")
    sub.add_parser("elastic", help="show the Elastic project and what is in it")
    sub.add_parser("down", help="delete the Elastic project")


def run(cfg: Config, a) -> int:
    try:
        return {"up": up, "load": send, "elastic": status, "down": down, "ask": chat.ask, "test": chat.test}[a.cmd](cfg, a)
    except ElasticError as e:
        print(f"Elastic: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. It is safe to run the same command again.", file=sys.stderr)
        return 130


def _cloud(cfg: Config) -> Client:
    return Client(cloud.API, f"ApiKey {read_key(cfg.root, 'ELASTIC_CLOUD_API_KEY')}")


def _es(record: dict, key: str) -> Client:
    return Client(record["endpoints"]["elasticsearch"], f"ApiKey {record[key]}")


def _state(cfg: Config):
    return cfg.data / "elastic" / "loaded.json"


def _ask_region(api: Client) -> str | None:
    offered = cloud.regions(api)
    sydney = [r for r in offered if "ap-southeast-2" in r["id"]]
    if not sydney:
        print("Elastic does not list Sydney for new projects. Regions offered:")
        for r in offered:
            print(f"  {r['id']:<28} {r.get('name', '')}")
    region = sydney[0]["id"] if sydney else input("Region to use: ").strip()
    if region not in {r["id"] for r in offered}:
        print("That region is not in the list. Nothing was created.")
        return None
    print(f"This creates an Elastic Cloud project called {cloud.NAME!r} in {region}.")
    print("It uses your trial, or costs money if the trial has ended.")
    return region if input("Type yes to create it: ").strip().lower() == "yes" else None


def up(cfg: Config, a) -> int:
    book, api = cloud.Record(cfg.data), _cloud(cfg)
    record = book.read()
    if not record:
        found = cloud.existing(api)
        if found:
            print(f"Your Elastic account already has a project called {cloud.NAME!r} ({found[0]['id']}).")
            if len(found) > 1 or input("Type yes to use it: ").strip().lower() != "yes":
                print("Nothing was changed.")
                return 1
            project = found[0]
        else:
            region = _ask_region(api)
            if not region:
                print("Nothing was created.")
                return 1
            project = cloud.create(api, region)
        record = cloud.details(project)
        book.write(record)
    print(f"Project {record['name']} ({record['id']})")
    cloud.wait_ready(api, record["id"], print)

    es = cloud.admin(api, record)
    cloud.wait_login(es, print)
    if "reader_key" not in record:
        for index, body in mappings(cfg.root).items():
            try:
                es.send("PUT", f"/{index}", body)
            except ElasticError as e:
                if "already exists" not in str(e):
                    raise
        record["loader_key"] = cloud.make_key(es, "tripsignal-loader", cloud.LOADER)
        record["reader_key"] = cloud.make_key(es, "tripsignal-reader", cloud.READER)
        book.write(record)
        print("Indices and limited keys created.")
    code = send(cfg, None)
    print("Agent")
    record["agent"] = {"context": setup.install(cfg, es, cloud.kibana_admin(es, record), print)}
    book.write(record)
    code = checks(cfg, record) or code
    if not code:
        print('Try: ./tripsignal ask "When is the next train from Central to Parramatta?"')
        print(f"Or chat in your browser: {record['endpoints']['kibana']}")
    return code


def _clean_ready(cfg: Config) -> bool:
    if (cfg.data / "clean" / "state.json").exists():
        return True
    print("No clean data yet. Run ./tripsignal process --once first.")
    return False


def send(cfg: Config, a) -> int:
    if not _clean_ready(cfg):
        return 1
    if a and a.dry_run:
        docs, size, bad = dry_run(cfg.root, cfg.data / "clean")
        for index in (*INDICES, GUIDE):
            print(f"  {index:<22} {docs[index]:>8,} documents  {size[index] / 1e6:7.1f} MB")
        print(f"  {'Total':<22} {docs.total():>8,} documents  {size.total() / 1e6:7.1f} MB")
        for problem, n in bad.most_common(20):
            print(f"  PROBLEM  {n:,} x {problem}")
        print("Nothing was sent." + ("" if bad else " Every document fits its index."))
        return 1 if bad else 0
    record = cloud.Record(cfg.data).read()
    if "loader_key" not in record:
        print("There is no Elastic project yet. Run ./tripsignal up first.")
        return 1
    es = _es(record, "loader_key")
    sent, rejected = load(es, record["id"], cfg.data / "clean", _state(cfg))
    guides, refused = load_guide(es, cfg.root)
    print(f"  {GUIDE:<22} {guides:>8,} refreshed")
    rejected += [f"{GUIDE} {r}" for r in refused]
    print(f"Loaded {sent.total():,} documents." if sent else "Nothing new to load.")
    for r in rejected[:10]:
        print(f"  REJECTED  {r}")
    if rejected:
        print(f"{len(rejected):,} documents were rejected.")
    return 1 if rejected else 0


def run_query(es: Client, query: dict, params: dict) -> list[dict]:
    reply = es.send("POST", "/_query", {"query": "\n".join(query["query"]), "params": [{k: v} for k, v in params.items()]})
    names = [c["name"] for c in reply["columns"]]
    return [dict(zip(names, row, strict=True)) for row in reply["values"]]


def checks(cfg: Config, record: dict) -> int:
    """Counts match, every query runs, and the reader key cannot write."""
    es, failed = _es(record, "reader_key"), 0

    def result(ok: bool, text: str) -> None:
        nonlocal failed
        failed += not ok
        print(f"{'OK  ' if ok else 'FAIL'}  {text}")
    print("Checks")
    everything = Pending(cfg.data / "clean", {})
    for index in INDICES:
        if index != "transport-alerts":     # stored once per period, so its count differs
            want, have = len(everything.latest[index]), es.send("POST", f"/{index}/_count")["count"]
            # Processing may still be adding documents, so Elastic can be slightly behind, never ahead.
            result(have <= want and want - have <= max(50, want * 0.02), f"{index}: {have:,} of {want:,} documents")
    have, want = es.send("POST", f"/{GUIDE}/_count")["count"], len(guide(cfg.root))
    result(have == want, f"{GUIDE}: {have} of {want} documents")
    run = next((d["trip_id"].split(".")[0] for d in everything.documents("transport-trips")), "")
    for name, query in queries(cfg.root).items():
        try:
            rows = run_query(es, query, {k: p["example"] or run for k, p in query["params"].items()})
            result(True, f"query {name}: {len(rows)} rows")
        except ElasticError as e:
            result(False, f"query {name}: {e}")
    kibana = Client(record["endpoints"]["kibana"], f"ApiKey {record['reader_key']}", kibana=True)
    for name, t in setup.settings(cfg.root)["workflow_tools"].items():      # a real request to TfNSW, with no AI
        try:
            reply = json.dumps(kibana.send("POST", "/api/agent_builder/tools/_execute", {
                "tool_id": name, "tool_params": {k: p["example"] for k, p in t["params"].items() if "example" in p}}, timeout=90))
            result("Sydney time" in reply, f"tool {name}" + ("" if "Sydney time" in reply else f": no live answer. It said {reply[:300]}"))
        except ElasticError as e:
            result(False, f"tool {name}: {e}")
    try:
        es.send("POST", "/transport-routes/_doc/should-fail", {"line": "X"}, retry=False)
        result(False, "the reader key was able to write")
    except ElasticError as e:
        result(e.status == 403, "the reader key cannot write")
    print("Everything works." if not failed else f"{failed} checks failed.")
    return 1 if failed else 0


def status(cfg: Config, a) -> int:
    record = cloud.Record(cfg.data).read()
    if not record:
        print("There is no Elastic project. Nothing is running or costing money through TripSignal.")
        return 0
    days = cloud.age_days(record)
    print(f"Project {record['name']} ({record['id']}) in {record['region']}, {days:.1f} days old")
    if days > 11:
        print("The free trial lasts 14 days. Run ./tripsignal down before it ends if you are finished.")
    if "agent" not in record:
        print("Setup has not finished. Run ./tripsignal up.")
        return 1
    es = _es(record, "reader_key")
    for index in (*INDICES, GUIDE):
        print(f"  {index:<22} {es.send('POST', f'/{index}/_count')['count']:>8,} documents")
    loaded = read_state(_state(cfg), record["id"]).get("loaded_at")
    print(f"Last load: {datetime.fromisoformat(loaded).astimezone(cfg.tz):%a %d %b %H:%M}" if loaded else "Nothing loaded yet.")
    return 0


def down(cfg: Config, a) -> int:
    book = cloud.Record(cfg.data)
    record = book.read()
    if not record:
        print("There is no Elastic project to delete.")
        return 0
    api, path = _cloud(cfg), f"{cloud.PROJECTS}/{record['id']}"
    try:
        live = api.send("GET", path)
    except ElasticError as e:
        if e.status != 404:
            raise
        print("The project is already gone.")
        live = None
    if live:
        if live.get("name") != record["name"] or live.get("id") != record["id"]:
            print("The project in Elastic does not match the one TripSignal created. Nothing was deleted.")
            return 1
        print(f"This permanently deletes the Elastic project {record['name']} ({record['id']}), {cloud.age_days(record):.1f} days old,")
        print("with everything in it, including agents and conversations. It cannot be undone.")
        print("The raw and clean data on this Mac are kept.")
        if input(f"Type {record['name']} to delete it: ").strip() != record["name"]:
            print("Nothing was deleted.")
            return 1
        api.send("DELETE", path)
        print("Deleted.")
    book.remove()
    _state(cfg).unlink(missing_ok=True)
    return 0
