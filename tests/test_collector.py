import gzip
import http.server
import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tripsignal.collector import fetch as fetch_mod
from tripsignal.collector import store as store_mod
from tripsignal.collector.config import ConfigError, Feed, load
from tripsignal.collector.fetch import KeyRejected, Result, fetch, read_feed
from tripsignal.collector.main import backoff, cmd_status, daily_due, main
from tripsignal.collector.store import StorageFull, Store, read_log

KEY = "SECRET-key-123"
SYD = ZoneInfo("Australia/Sydney")


def field(n, value):
    if isinstance(value, int):
        return varint(n << 3) + varint(value)
    return varint(n << 3 | 2) + varint(len(value)) + value


def varint(v):
    out = b""
    while v > 127:
        out += bytes([v & 127 | 128])
        v >>= 7
    return out + bytes([v])


def feed_bytes(ts=1_797_000_000, ids=("a", "b")):
    return field(1, field(1, b"2.0") + field(3, ts)) + b"".join(
        field(2, field(1, i.encode())) for i in ids)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.routes, self.seen = {}, []
        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        r = self.server.routes.get(self.path, (404, {}, b""))
        status, headers, body = r() if callable(r) else r
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        if "Content-Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    s = Server()
    yield s
    s.shutdown()


@pytest.fixture
def project(tmp_path, server, monkeypatch):
    monkeypatch.delenv("TFNSW_API_KEY", raising=False)

    def make(interval=0.2, max_gb=1, extra=""):
        (tmp_path / "config").mkdir(exist_ok=True)
        (tmp_path / ".env").write_text(f"TFNSW_API_KEY={KEY}\n")
        (tmp_path / "config/feeds.toml").write_text(f'''base_url = "{server.url}"
max_gb = {max_gb}
[[feeds]]
name = "rt"
kind = "realtime"
path = "/rt"
interval_seconds = {interval}
{extra}''')
        return load(tmp_path)
    return make


TIMETABLE = '[[feeds]]\nname = "tt"\nkind = "timetable"\npath = "/tt"\n'


def test_identical_responses_make_one_file_and_two_log_entries(project, server):
    cfg = project()
    server.routes["/rt"] = (200, {}, feed_bytes())
    s = Store(cfg)
    for _ in range(2):
        s.record(cfg.feeds[0], datetime.now(UTC), fetch(cfg, cfg.feeds[0]))
    files = list(cfg.data.rglob("*.pb.gz"))
    assert len(files) == 1 and gzip.decompress(files[0].read_bytes()) == feed_bytes()
    recs = list(read_log(cfg.data))
    assert len(recs) == 2 and recs[0]["entities"] == 2 and recs[1]["saved"] is None
    # Still recognised as a repeat after a restart.
    assert Store(cfg).record(cfg.feeds[0], datetime.now(UTC), Result(200, feed_bytes()))["saved"] is None


def test_crash_while_saving_leaves_no_broken_file(project, monkeypatch):
    cfg = project()
    s = Store(cfg)
    monkeypatch.setattr(store_mod.os, "replace", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        s.record(cfg.feeds[0], datetime.now(UTC), Result(200, feed_bytes()))
    assert not list(cfg.data.rglob("*.pb.gz"))
    Store(cfg)
    assert not list(cfg.data.rglob("*.tmp"))


def test_half_written_log_line_does_not_spoil_the_next(project):
    cfg = project()
    Store(cfg).record(cfg.feeds[0], datetime.now(UTC), Result(200, feed_bytes()))
    log = next((cfg.data / "log").iterdir())
    with open(log, "ab") as f:
        f.write(b'{"feed": "r')
    Store(cfg).record(cfg.feeds[0], datetime.now(UTC), Result(200, feed_bytes(2)))
    assert len(list(read_log(cfg.data))) == 2


def test_timeout_is_reported(project, server, monkeypatch):
    cfg = project()
    monkeypatch.setattr(fetch_mod, "REALTIME_TIMEOUT", 0.2)
    server.routes["/rt"] = lambda: time.sleep(0.6) or (200, {}, b"")
    assert fetch(cfg, cfg.feeds[0]).error == "timed out"


def test_truncated_and_unreadable_responses_are_failures(project, server):
    cfg = project(extra=TIMETABLE)
    server.routes["/rt"] = (200, {"Content-Length": "999", "Connection": "close"}, b"short")
    assert not fetch(cfg, cfg.feeds[0]).ok
    for body in (b"", b"<html>down</html>", b'{"error": 1}', feed_bytes()[:-1]):
        server.routes["/rt"] = (200, {}, body)
        assert not fetch(cfg, cfg.feeds[0]).ok
    server.routes["/tt"] = (200, {}, b"<html>")
    assert fetch(cfg, cfg.feeds[1]).error == "not a zip file"


def test_quota_is_not_mistaken_for_a_bad_key(project, server):
    cfg = project()
    for reply in ((403, {"X-Error-Detail": "Account Over Rate Limit"}, b""),
                  (403, {}, b'{"message": "Account over quota limit"}'), (429, {}, b"")):
        server.routes["/rt"] = reply
        assert "quota" in fetch(cfg, cfg.feeds[0]).error
    for code in (401, 403):
        server.routes["/rt"] = (code, {}, b"Forbidden")
        with pytest.raises(KeyRejected):
            fetch(cfg, cfg.feeds[0])


def test_key_is_not_sent_to_another_host(project, server):
    cfg, other = project(), Server()
    other.routes["/file"] = (200, {}, feed_bytes())
    server.routes["/rt"] = (302, {"Location": other.url + "/file"}, b"")
    assert fetch(cfg, cfg.feeds[0]).ok
    assert server.seen[0][1] == f"apikey {KEY}" and other.seen == [("/file", None)]
    other.shutdown()


def test_backoff_grows_to_five_minutes():
    assert [backoff(30, n) for n in (1, 2, 3, 4, 99)] == [60, 120, 240, 300, 300]


@pytest.mark.parametrize("start", ["2027-04-02", "2027-10-01"])  # both clock changes
def test_timetable_is_due_once_a_day_across_daylight_saving(start):
    feed, last, fetched = Feed("tt", "timetable", "/"), None, []
    now = datetime.fromisoformat(start + "T04:00").replace(tzinfo=SYD).astimezone(UTC)
    for _ in range(4 * 24 * 60):
        if daily_due(now, last, feed, SYD):
            fetched.append(now.astimezone(SYD))
            last = now
        now += timedelta(minutes=1)
    days = [f"{d:%d %H:%M}" for d in fetched]
    assert all(d.endswith("04:00") for d in days) and len(days) == len(set(days)) and len(days) in (4, 5)


def test_storage_limit_stops_without_deleting(project):
    cfg = project(max_gb=0.000001)  # 1 KB
    s = Store(cfg)
    s.record(cfg.feeds[0], datetime.now(UTC), Result(200, feed_bytes()))
    with pytest.raises(StorageFull):
        s.record(cfg.feeds[0], datetime.now(UTC), Result(200, os.urandom(5000)))
    assert len(list(cfg.data.rglob("*.pb.gz"))) == 1


def start(cfg, *args):
    root = Path(__file__).parents[1]
    return subprocess.Popen([sys.executable, "-m", "tripsignal.collector.main", "--root", cfg.root, *args],
                            env={**os.environ, "PYTHONPATH": str(root / "src")}, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def test_run_survives_failures_and_never_shows_the_key(project, server):
    n = iter(range(10**6))
    server.routes["/rt"] = lambda: (500, {}, KEY.encode()) if (i := next(n)) in (2, 3) else (200, {}, feed_bytes(i + 1))
    server.routes["/tt"] = (200, {}, b"PK-timetable")
    cfg = project(extra=TIMETABLE + '[[feeds]]\nname = "broken"\nkind = "realtime"\npath = "/nope"\ninterval_seconds = 0.2\n')
    p = start(cfg, "run")
    time.sleep(5)
    second = start(cfg, "run")
    assert "already collecting" in second.communicate(timeout=10)[0]
    p.send_signal(signal.SIGTERM)
    out = p.communicate(timeout=10)[0]
    assert p.returncode == 0, out
    recs = list(read_log(cfg.data))
    assert "HTTP 500" in out and "rt: working again" in out and "Stopped." in out
    assert sum(r["feed"] == "rt" and r["ok"] for r in recs) >= 8
    assert sum(r["feed"] == "tt" for r in recs) == 1
    everything = out + "".join(str(f) + (f.read_bytes().decode("latin1")) for f in cfg.data.rglob("*") if f.is_file())
    assert KEY not in everything
    assert main(["--root", str(cfg.root), "verify"]) == 0


def test_rejected_key_stops_everything(project, server):
    server.routes["/rt"] = (401, {}, b"")
    cfg = project()
    for args, code in ((["run"], 1), (["run", "--service"], 0), (["check"], 1)):
        p = start(cfg, *args)
        out = p.communicate(timeout=10)[0]
        assert p.returncode == code and "rejected" in out and KEY not in out


def test_working_key_survives_a_brief_refusal(project, server):
    n = iter(range(10**6))
    server.routes["/rt"] = lambda: (401, {}, b"") if (i := next(n)) in (3, 4) else (200, {}, feed_bytes(i + 1))
    cfg = project()
    p = start(cfg, "run")
    time.sleep(4)
    p.send_signal(signal.SIGTERM)
    out = p.communicate(timeout=10)[0]
    assert p.returncode == 0 and "key refused (HTTP 401)" in out and "working again" in out
    recs = list(read_log(cfg.data))
    assert sum(r["status"] == 401 for r in recs) == 2 and recs[-1]["ok"]


def test_working_key_refused_for_too_long_stops(project, server, monkeypatch):
    from tripsignal.collector import main as main_mod
    monkeypatch.setattr(main_mod, "KEY_GRACE", 0.5)
    n = iter(range(10**6))
    server.routes["/rt"] = lambda: (200, {}, feed_bytes()) if next(n) == 0 else (401, {}, b"")
    cfg = project()
    runner = main_mod.Runner(cfg, Store(cfg))
    threading.Timer(10, runner.stop.set).start()
    runner.run()
    assert "rejected" in (runner.reason or "")


def test_bad_keys_are_refused_without_showing_them(project, tmp_path):
    project()
    for value in ("", "paste-your-token-here", "abc def", "abc\u2019d"):
        (tmp_path / ".env").write_text(f"TFNSW_API_KEY={value}\n")
        with pytest.raises(ConfigError) as e:
            load(tmp_path)
        assert "abc" not in str(e.value)
    (tmp_path / ".env").write_text(f'TFNSW_API_KEY="apikey {KEY}"\n')
    assert load(tmp_path).api_key == KEY and KEY not in repr(load(tmp_path))


def test_plain_http_is_refused(project, tmp_path):
    project()
    f = tmp_path / "config/feeds.toml"
    f.write_text(f.read_text().replace("127.0.0.1", "example.com"))
    with pytest.raises(ConfigError, match="https"):
        load(tmp_path)


def test_status_reports_a_sleep_gap(project, capsys):
    cfg = project(interval=30)
    s, t0 = Store(cfg), datetime(2026, 12, 18, 10, tzinfo=UTC)
    for i in [*range(10), *range(130, 140)]:  # an hour asleep
        s.record(cfg.feeds[0], t0 + timedelta(seconds=30 * i), Result(200, feed_bytes(i + 1)))
    cmd_status(cfg, 24, now=t0 + timedelta(seconds=30 * 140))
    out = capsys.readouterr().out
    assert "1 gaps (longest 60m)" in out and "14.2% of 141 polls" in out


def test_reader_matches_the_official_protobuf_library():
    pytest.importorskip("google.protobuf")
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    F = descriptor_pb2.FieldDescriptorProto
    d = descriptor_pb2.FileDescriptorProto(name="t.proto", package="t")
    for name, fields in {"H": [("v", 1, 9, 1), ("inc", 2, 5, 1), ("ts", 3, 4, 1)], "E": [("id", 1, 9, 1), ("gone", 2, 8, 1)],
                         "M": [("h", 1, 11, 1, ".t.H"), ("e", 2, 11, 3, ".t.E")]}.items():
        m = d.message_type.add(name=name)
        for n, num, typ, label, *ref in fields:
            m.field.add(name=n, number=num, type=typ, label=label, type_name=ref[0] if ref else None)
    pool = descriptor_pool.DescriptorPool()
    pool.Add(d)
    m = message_factory.GetMessageClass(pool.FindMessageTypeByName("t.M"))()
    m.h.v, m.h.ts = "2.0", 1_797_000_000
    for i in range(300):
        m.e.add(id=f"x{i}", gone=bool(i % 2))
    assert read_feed(m.SerializeToString()) == (1_797_000_000, 300)
