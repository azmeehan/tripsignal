import json
from urllib.parse import parse_qs, urlsplit

from test_collector import KEY, project, server  # noqa: F401

from tripsignal.collector.main import main

REPLIES = {
    "stop_finder": {"locations": [{"id": "poi", "type": "poi", "isBest": True}, {"id": "1", "type": "stop", "name": "Central", "isBest": True}]},
    "departure_mon": {"stopEvents": [
        {"departureTimePlanned": "2026-12-19T02:00:00Z", "departureTimeEstimated": "2026-12-19T02:04:00Z",
         "realtimeStatus": ["MONITORED"], "transportation": {"product": {"class": 1}}},
        {"departureTimePlanned": "2026-12-19T02:05:00Z", "isCancelled": True, "transportation": {"product": {"class": 2}}}]},
    "trip": {"journeys": [{"legs": [{}, {}]}]},
    "add_info": {"infos": {"current": [{}, {}, {}]}}}


def test_probe(project, server, capsys, monkeypatch):  # noqa: F811
    cfg = project()
    real = server.routes
    seen = []

    class Routes(dict):
        def get(self, path, default=None):
            url = urlsplit(path)
            seen.append((url.path, parse_qs(url.query)))
            return real.get(url.path, default)
    for name, reply in REPLIES.items():
        real[f"/v1/tp/{name}"] = (200, {}, json.dumps(reply).encode())
    server.routes = Routes()
    assert main(["--root", str(cfg.root), "probe"]) == 0
    out = capsys.readouterr().out
    assert "latest 4 min late" in out and "isCancelled=True: 1" in out and "realtimeStatus=MONITORED: 1" in out
    assert "2 options" not in out and "1 options, 2 legs" in out and "3 alerts" in out and KEY not in out
    assert len(list((cfg.data / "probe").glob("*.json"))) == 8
    assert all(KEY not in str(q) for _, q in seen)
    real["/v1/tp/add_info"] = (403, {}, b"")
    assert main(["--root", str(cfg.root), "probe"]) == 1
    assert "may need the Trip Planner APIs" in capsys.readouterr().out


def test_gaps(project, server, capsys):  # noqa: F811
    from datetime import UTC, datetime

    from tripsignal import probe
    cfg, now = project(), datetime(2026, 12, 19, 2, tzinfo=UTC)
    real = server.routes

    class Routes(dict):
        def get(self, path, default=None):
            return real.get(urlsplit(path).path, default)
    real["/v1/tp/add_info"] = (200, {}, b'{"infos": {"current": [{}, {}], "historic": []}}')
    real["/v1/tp/departure_mon"] = (200, {}, json.dumps({"stopEvents": [
        {"isCancelled": True, "properties": {"RealtimeTripId": "a"}}]}).encode())
    server.routes = Routes()
    assert probe.gaps(cfg, now) == 1 and "No processed data" in capsys.readouterr().out

    def trip(tid, status, due):
        return {"trip_id": tid, "status": status, "line": "T1", "destination": "X",
                "stops": [{"depart_due": due, "station_id": "200060", "station": "Central"}]}
    state = {"now": "2026-12-19T01:59:30Z", "trips": {
        "1": trip("a", "cancelled", "2026-12-19T02:10:00Z"), "2": trip("b", "cancelled", "2026-12-19T02:20:00Z"),
        "3": trip("c", "live", "2026-12-19T02:20:00Z"), "4": trip("d", "cancelled", "2026-12-18T19:00:00Z")}}
    (cfg.data / "clean").mkdir(parents=True)
    (cfg.data / "clean/state.json").write_text(json.dumps(state))
    assert probe.gaps(cfg, now) == 0
    out = capsys.readouterr().out
    assert "current: 2, historic: 0" in out and out.count("due Central") == 2
    assert "LISTED: isCancelled=True; live time absent" in out and "MISSING from 1 departures" in out


def test_watch(project, server, capsys):  # noqa: F811
    from datetime import UTC, datetime, timedelta

    from tripsignal import probe
    cfg, now = project(), datetime.now(UTC)
    real = server.routes

    class Routes(dict):
        def get(self, path, default=None):
            return real.get(urlsplit(path).path, default)
    real["/v1/tp/departure_mon"] = (200, {}, json.dumps({"stopEvents": [
        {"realtimeStatus": ["TRIP_CANCELLED"], "properties": {"RealtimeTripId": "a"}},
        {"departureTimeEstimated": "x", "properties": {"RealtimeTripId": "b"}}]}).encode())
    server.routes = Routes()
    (cfg.data / "clean").mkdir(parents=True)

    def trip(tid, status, minutes):
        return {"trip_id": tid, "status": status, "line": "T1", "destination": "X", "stops": [
            {"depart_due": (now + timedelta(minutes=minutes)).isoformat(), "station_id": "200060", "station": "Central"}]}
    rounds = []

    def wait(_):
        rounds.append(1)
        if len(rounds) == 4:
            raise KeyboardInterrupt
        (cfg.data / "clean/state.json").write_text(json.dumps({"now": now.isoformat(), "trips": {
            "1": trip("a", "cancelled", 10), "2": trip("b", "live", 10), "3": trip("c", "cancelled", -10)}}))
    assert probe.watch(cfg, wait) == 0
    out = capsys.readouterr().out
    assert out.count("No fresh data yet") == 1 and out.count("due Central") == 1        # asked once, not every round
    assert "LISTED: realtimeStatus=TRIP_CANCELLED; live time absent" in out
    assert "1 of the 1 other departures have live times" in out and "1 cancelled trains checked" in out


def test_compare(project, server, capsys):  # noqa: F811
    from datetime import UTC, datetime

    from tripsignal import probe
    cfg, now = project(), datetime(2026, 12, 19, 2, tzinfo=UTC)
    real = server.routes

    class Routes(dict):
        def get(self, path, default=None):
            return real.get(urlsplit(path).path, default)
    server.routes = Routes()

    def event(tid, due, live, line="T1"):
        e = {"departureTimePlanned": f"2026-12-19T02:{due}:00Z", "properties": {"RealtimeTripId": tid},
             "transportation": {"disassembledName": line, "destination": {"name": "X"}}}
        return e | ({"departureTimeEstimated": f"2026-12-19T02:{live}:00Z"} if live else {})
    real["/v1/tp/departure_mon"] = (200, {}, json.dumps({"stopEvents": [
        event("same", "05", "05"), event("far", "06", "09"), event("cancelled", "07", None), event("gone", "08", "08"),
        event("later", "10", None), event("country", "11", "11", "SCO"), event("same", "25", "25")]}).encode())

    def trip(tid, status, *times):
        return {"trip_id": tid, "status": status, "line": "T1", "route_id": "R", "destination": "X", "stops": [
            {"station": "Central", "station_id": "200060", "skipped": False, "sign": None, "depart_due": f"2026-12-19T02:{t}:00Z",
             "depart_expected": f"2026-12-19T02:{t}:00Z" if status == "live" else None} for t in times]}
    trips = [trip("same", "live", "05", "25"), trip("far", "live", "06"), trip("cancelled", "cancelled", "07"),
             trip("extra", "live", "12"), trip("dropped", "cancelled", "13")]
    (cfg.data / "clean").mkdir(parents=True)
    (cfg.data / "clean/state.json").write_text(json.dumps({"now": "2026-12-19T01:59:40Z", "trips": {t["trip_id"]: t for t in trips}}))
    assert probe.compare(cfg, ["Central"], now=now) == 0
    out = capsys.readouterr().out
    for line in ("2  times agree", "1  times differ by more", "1  live in theirs, missing", "1  not started yet",
                 "1  we say cancelled, they list it", "1  cancelled in ours, dropped", "1  in ours, missing in theirs"):
        assert line in out, line
    assert "SCO" not in out and probe.compare(cfg, ["Central"], now=now.replace(hour=3)) == 1
