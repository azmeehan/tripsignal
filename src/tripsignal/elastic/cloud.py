"""Create, inspect and delete the Elastic Cloud Serverless project."""
import base64
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

from .http import Client, ElasticError

API = "https://api.elastic-cloud.com"
PROJECTS = "/api/v1/serverless/projects/elasticsearch"
NAME = "tripsignal"
READY_SECONDS, POLL_SECONDS = 900, 5
PATIENCE = 180      # seconds a new password or setup key may still be refused here and there
LOGINS_IN_A_ROW = 3     # a new password can work on one server before the next

LOADER = {"tripsignal": {"cluster": [], "indices": [
    {"names": ["transport-*"], "privileges": ["write", "view_index_metadata"]}]}}
# Can read the data and talk to the agent. Cannot write, or change the agent.
READER = {"tripsignal": {"cluster": ["monitor_inference"], "indices": [
    {"names": ["transport-*", "ai-index-idx-tripsignal-guide"], "privileges": ["read", "view_index_metadata"]}],
    "applications": [{"application": "kibana-.kibana", "resources": ["space:default"], "privileges": [
        "feature_agentBuilder.read", "feature_actions.read", "feature_workflowsManagement.read",
        "feature_workflowsManagement.workflow_execute", "feature_contextEngine.read"]}]}}


class Record:
    """What we know about our project. Private file, never the administrator password."""

    def __init__(self, data: Path):
        self.path = data / "elastic" / "project.json"

    def read(self) -> dict:
        try:
            return json.loads(self.path.read_bytes())
        except FileNotFoundError:
            return {}

    def write(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            json.dump(record, f, indent=1)
        os.replace(tmp, self.path)

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)


def _items(reply) -> list[dict]:
    return reply if isinstance(reply, list) else reply.get("items") or reply.get("regions") or []


def regions(cloud: Client) -> list[dict]:
    return [r for r in _items(cloud.send("GET", "/api/v1/serverless/regions"))
            if r.get("project_creation_enabled", True)]


def existing(cloud: Client) -> list[dict]:
    return [p for p in _items(cloud.send("GET", PROJECTS)) if p.get("name") == NAME]


def details(project: dict) -> dict:
    return {"id": project["id"], "name": project["name"], "region": project.get("region_id"),
            "endpoints": project["endpoints"],
            "created_at": (project.get("metadata") or {}).get("created_at") or datetime.now(UTC).isoformat()}


def create(cloud: Client, region: str) -> dict:
    # Not retried: a lost reply could otherwise leave two projects.
    return cloud.send("POST", PROJECTS, {"name": NAME, "region_id": region, "optimized_for": "general_purpose"},
                      retry=False, timeout=120)


def wait_ready(cloud: Client, project_id: str, say) -> None:
    end = time.monotonic() + READY_SECONDS
    while True:
        phase = cloud.send("GET", f"{PROJECTS}/{project_id}/status").get("phase")
        if phase == "initialized":
            return
        if time.monotonic() > end:
            raise ElasticError(None, f"The project is still {phase!r}. Run ./tripsignal up again in a few minutes")
        say(f"  {phase}...")
        time.sleep(POLL_SECONDS)


def admin(cloud: Client, project: dict) -> Client:
    """A short-lived administrator login. The password stays in memory."""
    reply = cloud.send("POST", f"{PROJECTS}/{project['id']}/_reset-credentials")
    c = reply.get("credentials") or reply
    token = base64.b64encode(f"{c['username']}:{c['password']}".encode()).decode()
    return Client(project["endpoints"]["elasticsearch"], f"Basic {token}", patience=PATIENCE)


def wait_login(es: Client, say) -> None:
    """Wait until the new password works, several times in a row.

    A reset password takes a while to work everywhere, and "/" answers without one, so ask something that needs it.
    """
    end, good, told = time.monotonic() + READY_SECONDS, 0, False
    while good < LOGINS_IN_A_ROW:
        try:
            es.send("GET", "/_security/_authenticate", retry=False)
            good += 1
        except ElasticError as e:
            good = 0
            if time.monotonic() > end or e.status not in (None, 401, 403, 404, *range(500, 600)):
                raise
            if not told:
                say("  waiting for the new login to work everywhere...")
                told = True
        if good < LOGINS_IN_A_ROW:
            time.sleep(POLL_SECONDS)


def make_key(es: Client, name: str, role: dict, **more) -> str:
    return es.send("POST", "/_security/api_key", {"name": name, "role_descriptors": role, **more}, retry=False)["encoded"]


def kibana_admin(es: Client, project: dict) -> Client:
    """A setup key with the administrator's rights. It expires in an hour and is never saved."""
    key = make_key(es, "tripsignal-setup", {}, expiration="1h")
    return Client(project["endpoints"]["kibana"], f"ApiKey {key}", kibana=True, patience=PATIENCE)


def age_days(record: dict) -> float:
    return (datetime.now(UTC) - datetime.fromisoformat(record["created_at"])).total_seconds() / 86400
