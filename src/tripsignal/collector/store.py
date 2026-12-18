"""Save raw responses and the poll log under data/."""
import gzip
import hashlib
import json
import os
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path

from .config import Config, Feed
from .fetch import Result

MIN_FREE = 1_000_000_000


class StorageFull(Exception):
    """Collecting more would pass the size limit or fill the disk."""


def write_atomic(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_log(data: Path):
    """Yield poll records, oldest first. Skips a line cut short by a crash."""
    for path in sorted((data / "log").glob("*.jsonl")):
        with open(path, "rb") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                    rec["at"] = datetime.fromisoformat(rec["at"])
                    rec["feed"], rec["ok"]
                except (ValueError, KeyError, TypeError):
                    continue
                yield rec


class Store:
    def __init__(self, cfg: Config):
        self.data, self.max_bytes = cfg.data, cfg.max_bytes
        self.lock = threading.Lock()
        self.data.mkdir(parents=True, exist_ok=True)
        for tmp in self.data.rglob("*.tmp"):
            tmp.unlink()
        self.used = sum(p.stat().st_size for p in self.data.rglob("*") if p.is_file())
        self.last_hash: dict[str, str] = {}
        self.last_ok: dict[str, datetime] = {}
        for rec in read_log(self.data):
            if rec.get("sha256"):
                self.last_hash[rec["feed"]] = rec["sha256"]
            if rec["ok"]:
                self.last_ok[rec["feed"]] = rec["at"]

    def record(self, feed: Feed, at: datetime, res: Result) -> dict:
        """Save the response if it is new, then log the poll."""
        at = at.astimezone(UTC)
        digest = hashlib.sha256(res.body).hexdigest() if res.body else None
        with self.lock:
            saved = None
            if digest and digest != self.last_hash.get(feed.name):
                zipped = feed.kind == "timetable"
                content = res.body if zipped else gzip.compress(res.body, 6, mtime=0)
                free = shutil.disk_usage(self.data).free
                if self.used + len(content) > self.max_bytes or free - len(content) < MIN_FREE:
                    raise StorageFull
                path = (self.data / "raw" / feed.name / f"{at:%Y-%m-%d}" /
                        f"{at:%Y%m%dT%H%M%S}{at.microsecond // 1000:03d}Z{'.zip' if zipped else '.pb.gz'}")
                write_atomic(path, content)
                self.used += len(content)
                saved = str(path.relative_to(self.data))
            rec = {"feed": feed.name, "at": at.isoformat(timespec="milliseconds"), "ok": res.ok,
                   "status": res.status, "bytes": len(res.body), "sha256": digest,
                   "feed_timestamp": res.feed_timestamp, "entities": res.entities,
                   "saved": saved, "error": res.error}
            self._log(at, rec)
            if digest:
                self.last_hash[feed.name] = digest
            if res.ok:
                self.last_ok[feed.name] = at
        return rec

    def _log(self, at: datetime, rec: dict) -> None:
        path = self.data / "log" / f"{at:%Y-%m-%d}.jsonl"
        path.parent.mkdir(exist_ok=True)
        line = json.dumps(rec).encode() + b"\n"
        with open(path, "a+b") as f:
            if f.tell():
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":  # a crash cut the last line short
                    line = b"\n" + line
            f.write(line)
        self.used += len(line)
