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
