import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import shutil
import stat
import threading
from pathlib import Path

import pytest

from tripsignal.collector.main import main
from tripsignal.elastic import cloud, http, load
from tripsignal.elastic import main as commands
from tripsignal.elastic.documents import INDICES, mappings, problems, queries, shape

ROOT, CLOUD_KEY, PASSWORD, TFNSW_KEY = Path(__file__).parents[2], "CLOUD-SECRET-1", "ADMIN-SECRET-2", "TFNSW-SECRET-3"


class Elastic(ThreadingHTTPServer):
    """Stands in for both the Elastic Cloud API and one Elasticsearch project."""
    daemon_threads = True

    def __init__(self):
        self.projects, self.indices, self.docs, self.keys, self.calls = {}, {}, {}, {}, []
        self.fail, self.lock, self.phases = [], threading.Lock(), ["initializing", "initialized"]
        self.saved, self.context, self.reply = {}, True, None
        self.open_root, self.slow_login = False, 0     # see test_up_waits_until_the_new_password_works
        self.flaky_login = 0        # see test_up_rides_out_a_login_that_comes_and_goes
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def answer(self, method, path, auth, body):
        self.calls.append((method, path))
        if self.fail and re.search(self.fail[0][0], f"{method} {path}"):
            _, status, *reply = self.fail.pop(0)
            return status, reply[0] if reply else {"error": {"reason": "asked to fail"}}
        if path.startswith("/api/v1/serverless"):
            return self.cloud(method, path, auth, body) if auth == f"ApiKey {CLOUD_KEY}" else (401, {})
        if path.startswith(("/api/", "/internal/")):
            return self.kibana(method, path, auth, body)
        return self.search(method, path.partition("?")[0], auth, body)

    def kibana(self, method, path, auth, body):
        """The documented rules we rely on. Real Elastic may differ; the first trial day proves it."""
        rights = self.keys.get(auth)
        if rights is None:
            return 401, {"message": "needs an API key"}
        if path.endswith("/tools/_execute"):
            assert "feature_workflowsManagement.workflow_execute" in rights or "all" in rights
            assert self.saved[f"/api/agent_builder/tools/{body['tool_id']}"]["type"] == "workflow"
            return 200, {"results": [{"type": "other", "data": {"text": "asked Sat 19 Dec 13:27 Sydney time."}}]}
        if path.endswith("/converse"):
            assert "feature_agentBuilder.read" in rights and f"/api/agent_builder/agents/{body['agent_id']}" in self.saved
            return 200, self.reply(body)
        if "all" not in rights:
            return 403, {"message": "not allowed"}
        if path == "/internal/kibana/settings":
            return (200, {}) if self.context else (400, {"message": "Context Engine cannot be turned on"})
        if path.startswith("/api/context_engine/ai_index/"):
            assert set(body) == {"description", "dest", "automations", "sources"} and body["dest"]["value"] in self.indices
            self.saved[path] = body
            return 200, {}
        if method == "POST" and not path.startswith("/api/actions/"):
            key = body.pop("id")
            path = f"{path}/{key}"
        if method == "GET":
            return (200, self.saved[path]) if path in self.saved else (404, {"message": "not found"})
        assert (method == "PUT") == (path in self.saved), f"{method} {path}"
        if method == "PUT" and path.startswith("/api/agent_builder/agents/") and "name" in body:
            return 400, {"statusCode": 400, "error": "Bad Request", "message": "[request body.name]: definition for this key is missing"}  # per Elastic's agent-skills notes
        fields = {"actions": {"name", "config", "secrets"}, "workflows": {"yaml"},
                  "tools": {"description", "tags", "configuration"},
                  "agents": {"description", "labels", "configuration"}}[
                      path.split("/")[3 if path.startswith("/api/agent_builder") else 2]]
        extra = {"actions": {"connector_type_id"}, "tools": {"type"}, "agents": {"name", "access_control"}}
        kind = path.split("/")[3 if path.startswith("/api/agent_builder") else 2]
        assert set(body) == fields | (extra.get(kind, set()) if method == "POST" else set()), path
        if kind == "actions" and body["config"].get("hasAuth", True) is False and body["config"].get("authType", "basic") is not None:
            return 400, {"statusCode": 400, "error": "Bad Request", "message": "error validating connector type config: error "
                         "validation http action config: authType must be null or undefined if hasAuth is false"}      # seen 20 December 2026
        if kind == "tools":
            c = body["configuration"]
            if "query" in c:
                assert set(re.findall(r"\?(\w+)", c["query"])) == set(c["params"]), path
            else:
                assert f"/api/workflows/workflow/{c['workflow_id']}" in self.saved
        if kind == "agents":
            for t in body["configuration"]["tools"][0]["tool_ids"]:
                assert f"/api/agent_builder/tools/{t}" in self.saved, t
        self.saved[path] = self.saved.get(path, {}) | body
        return 200, body

    def cloud(self, method, path, auth, body):
        if path.endswith("/regions"):
            return 200, [{"id": "aws-us-east-1"}, {"id": "aws-ap-southeast-2"}]
        pid = path.removeprefix(cloud.PROJECTS).strip("/").partition("/")[0]
        if not pid and method == "GET":
            return 200, {"items": list(self.projects.values())}
        if not pid:
            new = {"id": f"p{len(self.projects) + 1}", "name": body["name"], "region_id": body["region_id"],
                   "endpoints": {"elasticsearch": self.url, "kibana": self.url}, "metadata": {"created_at": "2026-12-19T00:00:00Z"}}
            self.projects[new["id"]] = new
            return 201, new | {"credentials": {"username": "admin", "password": PASSWORD}}
        if pid not in self.projects:
            return 404, {}
        if path.endswith("/status"):
            return 200, {"phase": self.phases.pop(0) if len(self.phases) > 1 else self.phases[0]}
        if path.endswith("/_reset-credentials"):
            return 200, {"username": "admin", "password": PASSWORD}
        if method == "DELETE":
            del self.projects[pid]
            self.docs.clear()
            return 200, None
        return 200, self.projects[pid]

    def search(self, method, path, auth, body):
        if path == "/" and self.open_root:
            return 200, {}
        admin = auth == "Basic " + base64.b64encode(f"admin:{PASSWORD}".encode()).decode()
        if admin and self.flaky_login and path != "/_security/_authenticate":
            self.flaky_login -= 1
            return 401, {"error": {"reason": f"unable to authenticate user [admin] for REST request [{path}]"}}
        if admin and self.slow_login:
            self.slow_login -= 1
            return 401, {"error": {"reason": "unable to authenticate user [admin]"}}
        rights = {"all"} if admin else self.keys.get(auth)
        if rights is None:
            return 401, {"error": {"reason": "bad login"}}
        allowed = lambda right: bool(rights & {"all", right})  # noqa: E731
        if path == "/":
            return 200, {}
        if path == "/_security/_authenticate":
            return 200, {"username": "admin"}
        if path == "/_security/api_key":
            token = f"key-{len(self.keys)}"
            if body["role_descriptors"]:
                role = body["role_descriptors"]["tripsignal"]
                assert all(n.startswith(("transport-", "ai-index-idx-tripsignal")) for n in role["indices"][0]["names"])
                self.keys[f"ApiKey {token}"] = {*role["indices"][0]["privileges"], *(
                    p for app in role.get("applications", []) for p in app["privileges"])}
            else:
                assert body["expiration"] == "1h"
                self.keys[f"ApiKey {token}"] = {"all"}
            return 200, {"encoded": token}
        if path == "/_query":
            return 200, {"columns": [{"name": "line"}], "values": [["T1"]]}
        index, _, action = path.strip("/").partition("/")
        if method == "PUT":
            if index in self.indices:
                return 400, {"error": {"reason": f"index [{index}] already exists"}}
            self.indices[index], self.docs[index] = body, {}
            return 200, {}
        if action == "_count":
            return (200, {"count": len(self.docs[index])}) if allowed("read") else (403, {})
        if not allowed("write"):
            return 403, {"error": {"reason": "not allowed"}}
        items, lines = [], iter(body.splitlines())
        for line in lines:
            (do, meta), = json.loads(line).items()
            status = 200
            if do == "delete":
                status = 200 if self.docs[index].pop(meta["_id"], None) else 404
            else:
                doc = json.loads(next(lines))
                if meta["_id"] in self.busy:
                    self.busy.discard(meta["_id"])
                    status = 429
                elif problems(self.indices[index], doc):
                    status = 400
                else:
                    self.docs[index][meta["_id"]] = doc
            items.append({do: {"status": status} | ({"error": {"reason": "does not fit"}} if status >= 400 else {})})
        return 200, {"items": items}

    busy: set = set()


class Handler(BaseHTTPRequestHandler):
    def handle_any(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = raw if "ndjson" in (self.headers.get("Content-Type") or "") else json.loads(raw or b"null")
        if self.path.startswith(("/api/actions", "/api/workflows", "/api/agent", "/api/context", "/internal")):
            assert self.headers.get("kbn-xsrf") == "true"
        with self.server.lock:
            status, reply = self.server.answer(self.command, self.path, self.headers.get("Authorization"), body)
        data = b"" if reply is None else json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = handle_any

    def log_message(self, *a):
        pass


def put(root, index, *docs, day="2026-12-18", mode="a"):
    path = root / "data/clean" / index / f"{day}.ndjson"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode) as f:
        f.writelines(json.dumps(d) + "\n" for d in docs)


def trip(n, status="live", delay=0):
    s = {"station": "Central", "station_id": "200060", "depart_due": "2026-12-18T09:00:00Z"}
    return {"_id": f"20261218_{n}.1", "trip_id": f"{n}.1", "service_date": "2026-12-18", "mode": "trains", "line": "T1",
            "status": status, "max_delay_seconds": delay, "destination": None, "stops": [s, s | {"station": "Redfern"}]}


def alert(aid, *periods, **more):
    return {"_id": aid, "title": "Works", "text": "Buses", "url": "", "periods": [{"start": p, "end": None} for p in periods],
            "lines": ["T1"], "other_lines": [], "station_ids": [], "stations": [], "in_feed": True} | more


@pytest.fixture
def elastic(monkeypatch):
    e = Elastic()
    e.busy = set()
    monkeypatch.setattr(cloud, "API", e.url)
    monkeypatch.setattr(cloud, "POLL_SECONDS", 0)
    monkeypatch.setattr(http, "WAITS", (0, 0))
    monkeypatch.setattr(http, "LOGIN_WAIT", 0, raising=False)
    monkeypatch.setattr(load, "WAITS", (0, 0))
    yield e
    e.shutdown()


@pytest.fixture
def root(tmp_path, monkeypatch):
    for name in ("config", "elastic"):
        shutil.copytree(ROOT / name, tmp_path / name)
    shutil.copytree(ROOT / "tests/scenarios", tmp_path / "tests/scenarios")
    (tmp_path / ".env").write_text(f"TFNSW_API_KEY={TFNSW_KEY}\nELASTIC_CLOUD_API_KEY={CLOUD_KEY}\n")
    monkeypatch.delenv("ELASTIC_CLOUD_API_KEY", raising=False)
    put(tmp_path, "transport-trips", trip("101A"), trip("102B"), trip("101A", "cancelled"))
    put(tmp_path, "transport-alerts", alert("w", "2026-12-18T00:00:00Z", "2026-12-19T00:00:00Z"))
    put(tmp_path, "transport-routes", {"_id": "T1", "line": "T1", "name": "North Shore", "covered": True})
    (tmp_path / "data/clean/state.json").write_text('{"version": 2}')
    return tmp_path


@pytest.fixture
def go(root, monkeypatch, capsys):
    def command(*args, answers=()):
        replies = iter(answers)
        monkeypatch.setattr("builtins.input", lambda prompt="": next(replies))
        code = main(["--root", str(root), *args])
        out = "".join(capsys.readouterr())
        assert CLOUD_KEY not in out and PASSWORD not in out and TFNSW_KEY not in out and "key-" not in out
        return code, out
    return command


def test_up_loads_the_latest_version_and_passes_its_checks(elastic, root, go):
    code, out = go("up", answers=["yes"])
    assert code == 0 and "Everything works." in out and "aws-ap-southeast-2" in out
    assert set(elastic.indices) == {*INDICES, "transport-guide", "transport-frozen", "ai-index-idx-tripsignal-guide"} and len(elastic.docs["transport-guide"]) == 13
    assert len(elastic.docs["transport-trips"]) == 2
    stored = elastic.docs["transport-trips"]["20261218_101A.1"]
    assert stored["status"] == "cancelled" and stored["run"] == "101A" and stored["stations"] == ["Central", "Redfern"]
    assert len(elastic.docs["transport-alerts"]) == 2
    path = root / "data/elastic/project.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and PASSWORD not in path.read_text()
    assert PASSWORD not in "".join(p.read_text() for p in (root / "data").rglob("*") if p.is_file())


def test_up_waits_until_the_new_password_works(elastic, root, go):
    """20 December 2026: real Elastic answered "/" at once, then refused the new admin password, twice."""
    elastic.open_root, elastic.slow_login = True, 3
    code, out = go("up", answers=["yes"])
    assert code == 0 and "Everything works." in out


def test_kibana_errors_show_their_reason(elastic, root, go):
    """20 December 2026: saving the connector failed with only "HTTP 400: HTTP 400: Bad Request"."""
    elastic.fail = [("POST /api/actions", 400, {"statusCode": 400, "error": "Bad Request", "message": "[config.url]: not allowed"})]
    code, out = go("up", answers=["yes"])
    assert code == 1 and "HTTP 400: [config.url]: not allowed" in out and out.count("HTTP 400") == 1


def test_connector_says_it_has_no_login(elastic, root, go):
    """20 December 2026: Elastic refused hasAuth false without authType given as null. The key goes in secretHeaders."""
    code, out = go("up", answers=["yes"])
    connector = elastic.saved["/api/actions/connector/tripsignal-tfnsw"]
    assert code == 0 and connector["config"]["hasAuth"] is False and connector["config"]["authType"] is None


def test_up_rides_out_a_login_that_comes_and_goes(elastic, root, go):
    """20 December 2026: the new password worked for _authenticate, then was refused for /_security/api_key."""
    elastic.flaky_login = 2
    code, out = go("up", answers=["yes"])
    assert code == 0 and "Everything works." in out


def test_up_needs_a_yes(elastic, go):
    assert go("up", answers=["no"])[0] == 1 and not elastic.projects


@pytest.mark.parametrize("where,status", [
    ("/status", 400), ("_reset-credentials", 400), ("PUT /transport-trips", 400), ("api_key", 500), ("_bulk", 400), ("api/actions", 400),
    ("api/workflows", 500), ("POST /api/agent_builder/tools", 400), ("POST /api/agent_builder/agents", 400)])
def test_up_carries_on_after_stopping_anywhere(elastic, go, where, status):
    elastic.fail = [(where, status)]
    assert go("up", answers=["yes"])[0] == 1
    assert go("up")[0] == 0         # asks nothing: the project is already ours
    assert len(elastic.projects) == 1 and len(elastic.docs["transport-trips"]) == 2


def test_lost_reply_when_creating_does_not_make_a_second_project(elastic, root, go):
    go("up", answers=["yes"])
    (root / "data/elastic/project.json").unlink()
    assert go("up", answers=["no"])[0] == 1
    assert go("up", answers=["yes"])[0] == 0 and len(elastic.projects) == 1
    assert sum(c == ("POST", cloud.PROJECTS) for c in elastic.calls) == 1


def test_loading_again_sends_only_what_is_new(elastic, root, go):
    go("up", answers=["yes"])
    assert "Nothing new" in go("load")[1]
    put(root, "transport-trips", trip("102B", delay=300), trip("103C"), day="2026-12-19")
    assert "Loaded 2 documents" in go("load")[1]
    assert elastic.docs["transport-trips"]["20261218_102B.1"]["max_delay_seconds"] == 300


def test_rebuilt_clean_data_is_sent_again(elastic, root, go):
    go("up", answers=["yes"])
    put(root, "transport-trips", trip("101A", delay=60), mode="w")
    assert "Nothing new" not in go("load")[1]
    assert elastic.docs["transport-trips"]["20261218_101A.1"]["max_delay_seconds"] == 60


def test_alert_periods_that_go_away_are_removed(elastic, root, go):
    go("up", answers=["yes"])
    put(root, "transport-alerts", alert("w", "2026-12-20T00:00:00Z", in_feed=False))
    assert go("load")[0] == 0
    assert [(k, d["in_feed"]) for k, d in elastic.docs["transport-alerts"].items()] == [("w_0", False)]


def test_busy_is_retried_and_rejected_is_reported(elastic, root, go):
    go("up", answers=["yes"])
    elastic.busy = {"20261218_105E.1"}
    elastic.fail = [("_bulk", 503), ("_bulk", 429)]
    put(root, "transport-trips", trip("105E"), trip("106F") | {"surprise": 1})
    code, out = go("load")
    assert code == 1 and "1 documents were rejected" in out and "106F" in out
    assert "20261218_105E.1" in elastic.docs["transport-trips"]


def test_half_written_line_waits_for_the_next_load(elastic, root, go):
    go("up", answers=["yes"])
    path = root / "data/clean/transport-trips/2026-12-18.ndjson"
    line = json.dumps(trip("107G")) + "\n"
    with open(path, "a") as f:
        f.write(line[:20])
    assert "Nothing new" in go("load")[1]
    with open(path, "a") as f:
        f.write(line[20:])
    assert "Loaded 1 documents" in go("load")[1]


def test_batches_split(elastic, root, go, monkeypatch):
    monkeypatch.setattr(load, "BATCH_DOCS", 7)
    put(root, "transport-trips", *(trip(f"{n}Z") for n in range(50)))
    assert go("up", answers=["yes"])[0] == 0 and len(elastic.docs["transport-trips"]) == 52


def test_down_needs_the_name_and_the_right_project(elastic, root, go):
    go("up", answers=["yes"])
    assert go("down", answers=["yes"])[0] == 1 and elastic.projects
    record = root / "data/elastic/project.json"
    saved = record.read_text()
    record.write_text(saved.replace('"name": "tripsignal"', '"name": "other"'))
    assert "does not match" in go("down", answers=["other"])[1] and elastic.projects
    record.write_text(saved)
    assert go("down", answers=["tripsignal"])[0] == 0 and not elastic.projects and not record.exists()
    assert (root / "data/clean/transport-trips").exists()
    assert "no Elastic project" in go("elastic")[1]


def test_status(elastic, go):
    go("up", answers=["yes"])
    out = go("elastic")[1]
    assert "days old" in out and "Last load" in out


def test_dry_run_finds_problems_without_elastic(root, go):
    assert "Every document fits" in go("load", "--dry-run")[1]
    put(root, "transport-trips", trip("108H") | {"delay_seconds": "late"})
    code, out = go("load", "--dry-run")
    assert code == 1 and "delay_seconds: 'late' is not a valid integer" in out


def test_times_reach_the_agent_in_sydney_time():
    (_, doc), = shape("transport-alerts", alert("x", "2026-12-19T12:00:00Z"))
    assert doc["from_time"] == "Sat 19 Dec 2026 23:00" and "until_time" not in doc
    (_, t), = shape("transport-trips", trip("1A"))
    assert t["departs"] == "Fri 18 Dec 2026 20:00"
    for name, q in queries(ROOT).items():       # dates come back in UTC, so no query may show one
        kept = q["query"][-1] if "KEEP" in q["query"][-1] else next((x for x in q["query"] if "KEEP" in x), "")
        fields = set(re.findall(r"\w+", kept)) - ({"starts"} if "| DROP starts" in q["query"] else set())
        dates = {f for m in mappings(ROOT).values() for f, p in m["mappings"]["properties"].items() if p["type"] == "date"}
        assert kept and not fields & (dates - {"service_date"}), name


def test_files_agree():
    maps = mappings(ROOT)
    for name, q in queries(ROOT).items():
        text = "\n".join(q["query"])
        source = re.search(r"FROM (\S+)", text)[1]
        assert set(re.findall(r"\?(\w+)", text)) == set(q["params"]), name
        assert source in maps, name
    assert shape("transport-alerts", alert("x"))[0][0] == "x_0"
    assert (*commands.INDICES, "transport-guide") == tuple(maps)
