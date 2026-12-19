"""Send new clean documents to Elastic. Safe to stop and repeat."""
import json
import time
from collections import Counter
from pathlib import Path

from tripsignal.agent.guide import documents
from tripsignal.collector.store import write_atomic

from .documents import GUIDE, INDICES, mappings, problems, shape
from .http import RETRY, WAITS, Client, ElasticError

BATCH_DOCS, BATCH_BYTES = 500, 2_000_000


class Pending:
    """The newest version of every document written since the last load."""

    def __init__(self, clean: Path, done: dict):
        self.clean, self.offsets = clean, {}
        self.latest: dict[str, dict[str, tuple[Path, int]]] = {n: {} for n in INDICES}
        version = self._version()
        offsets = done.get("offsets", {}) if done.get("version") == version else {}
        sizes = {p: p.stat().st_size for n in INDICES for p in sorted((clean / n).glob("*.ndjson"))}
        if any(offsets.get(self._name(p), 0) > size for p, size in sizes.items()):
            offsets = {}        # the clean data was rebuilt, so start again
        self.version = version
        for path in sizes:
            name, start = self._name(path), offsets.get(self._name(path), 0)
            with open(path, "rb") as f:
                f.seek(start)
                for line in f:
                    if not line.endswith(b"\n"):    # still being written
                        break
                    self.latest[path.parent.name][json.loads(line)["_id"]] = path, start
                    start += len(line)
            self.offsets[name] = start

    def _name(self, path: Path) -> str:
        return f"{path.parent.name}/{path.name}"

    def _version(self):
        try:
            return json.loads((self.clean / "state.json").read_bytes()).get("version")
        except FileNotFoundError:
            return None

    def documents(self, index: str):
        """Newest day first, so a trial limit costs us the oldest data."""
        refs = sorted(self.latest[index].values(), key=lambda r: (r[0].name, r[1]), reverse=True)
        files = {}
        try:
            for path, offset in refs:
                f = files.get(path) or files.setdefault(path, open(path, "rb"))
                f.seek(offset)
                yield json.loads(f.readline())
        finally:
            for f in files.values():
                f.close()


def read_state(path: Path, project: str) -> dict:
    try:
        state = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    return state if state.get("project") == project else {}


def dry_run(root: Path, clean: Path) -> tuple[Counter, Counter, Counter]:
    """(documents, bytes, problems) without contacting Elastic."""
    maps, pending = mappings(root), Pending(clean, {})
    docs, size, bad = Counter(), Counter(), Counter()
    for index in INDICES:
        for doc in pending.documents(index):
            for key, body in shape(index, doc):
                docs[index] += 1
                size[index] += len(_line(key, body))
                bad.update(f"{index}: {p}" for p in problems(maps[index], body))
    for key, body in guide(root):
        docs[GUIDE] += 1
        size[GUIDE] += len(_line(key, body))
        bad.update(f"{GUIDE}: {p}" for p in problems(maps[GUIDE], body))
    return docs, size, bad


def guide(root: Path) -> list[tuple[str, dict]]:
    return [(d["_id"], {k: v for k, v in d.items() if k != "_id" and v}) for d in documents(root)]


def load_guide(client: Client, root: Path) -> tuple[int, list[str]]:
    """The guide is tiny, so it is always sent in full."""
    batch = [(k, _line(k, b)) for k, b in guide(root)]
    return _bulk(client, GUIDE, batch, True) if batch else (0, [])


def _line(key: str, body: dict) -> bytes:
    return (json.dumps({"index": {"_id": key}}) + "\n" + json.dumps(body, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


def load(client: Client, project: str, clean: Path, state_path: Path, say=print) -> tuple[Counter, list[str]]:
    """(documents sent per index, rejections)."""
    state = read_state(state_path, project)
    pending, periods = Pending(clean, state), dict(state.get("periods", {}))
    sent, rejected = Counter(), []
    for index in INDICES:
        batch: list[tuple[str, bytes]] = []

        def flush(last: bool = False):
            if batch:
                good, bad = _bulk(client, index, batch, last)
                sent[index] += good
                rejected.extend(f"{index} {b}" for b in bad)
                batch.clear()
        for doc in pending.documents(index):
            items = [(k, _line(k, b)) for k, b in shape(index, doc)]
            if index == "transport-alerts":     # remove periods the alert no longer has
                for i in range(len(items), periods.get(doc["_id"], 0)):
                    items.append((f"{doc['_id']}_{i}", json.dumps({"delete": {"_id": f"{doc['_id']}_{i}"}}).encode() + b"\n"))
                periods[doc["_id"]] = sum(b'"index"' in line[:10] for _, line in items)
            for item in items:
                if batch and (len(batch) >= BATCH_DOCS or sum(len(b) for _, b in batch) + len(item[1]) > BATCH_BYTES):
                    flush()
                batch.append(item)
        flush(True)
        if sent[index]:
            say(f"  {index:<22} {sent[index]:>8,} sent")
    write_atomic(state_path, json.dumps({
        "project": project, "version": pending.version, "offsets": pending.offsets, "periods": periods,
        "loaded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}).encode())
    return sent, rejected


def _bulk(client: Client, index: str, batch: list[tuple[str, bytes]], last: bool) -> tuple[int, list[str]]:
    """Send one batch, retrying only the items Elastic was too busy for."""
    good, bad, left = 0, [], list(batch)
    for wait in (*WAITS, None):
        reply = client.send("POST", f"/{index}/_bulk" + ("?refresh=wait_for" if last else ""),
                            b"".join(line for _, line in left), timeout=120)
        again = []
        for item, result in zip(left, reply["items"], strict=True):
            (action, r), = result.items()
            if r["status"] < 300:
                good += action == "index"
            elif r["status"] in RETRY:
                again.append(item)
            elif not (action == "delete" and r["status"] == 404):
                bad.append(f"{item[0]}: {(r.get('error') or {}).get('reason', r['status'])}"[:300])
        left = again
        if not left:
            return good, bad
        if wait is None:
            raise ElasticError(429, f"Elastic is still too busy for {len(left)} documents. Run load again later")
        time.sleep(wait)
    raise AssertionError
