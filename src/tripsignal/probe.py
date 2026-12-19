"""One-off check: does the TfNSW Trip Planner API give TripSignal what it needs?

Makes eight requests, prints a summary, and saves the replies in data/probe/.
"""
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import UTC, datetime
from urllib.parse import urlencode

from tripsignal.collector.config import Config
from tripsignal.collector.fetch import _open
from tripsignal.collector.store import write_atomic

BASE = {"outputFormat": "rapidJSON", "coordOutputFormat": "EPSG:4326"}
CLASSES = {1: "train", 2: "metro", 4: "light rail", 5: "bus", 7: "coach", 9: "ferry", 11: "school bus"}
STATIONS = ("Central Station", "Chatswood Station", "Parramatta Station")


def call(cfg: Config, name: str, path: str, query: dict) -> dict | None:
    req = urllib.request.Request(f"{cfg.base_url}/v1/tp/{path}?{urlencode(BASE | query)}", headers={
        "Authorization": f"apikey {cfg.api_key}", "User-Agent": "TripSignal/0.1", "Accept": "application/json"})
    start = time.monotonic()
    try:
        with _open(req, timeout=30) as r:
            body = r.read()
        reply = json.loads(body)
    except urllib.error.HTTPError as e:
        hint = "  The key may need the Trip Planner APIs added to it." if e.code in (401, 403) else ""
        print(f"FAIL  {name}: HTTP {e.code}.{hint}")
        return None
    except (OSError, ValueError) as e:
        print(f"FAIL  {name}: {type(e).__name__}")
        return None
    write_atomic(cfg.data / "probe" / f"{re.sub('[^a-z0-9]+', '-', name.lower())}.json", body)
    print(f"OK    {name}: {len(body) / 1000:.0f} KB in {time.monotonic() - start:.1f}s")
    time.sleep(0.3)
    return reply


def status_fields(node, found: Counter, path: str = "") -> Counter:
    """Count any field whose name or value looks like live status or cancellation."""
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, (dict, list)):
                if re.search("status", k, re.I) and isinstance(v, list):
                    found.update(f"{k}={x}" for x in v if isinstance(x, str))
                status_fields(v, found, k)
            elif re.search("cancel|realtime(status|controlled)", k, re.I):
                found[f"{k}={v}"] += 1
    elif isinstance(node, list):
        for x in node:
            status_fields(x, found, path)
    return found


def departures(reply: dict) -> None:
    events = reply.get("stopEvents") or []
    modes = Counter(CLASSES.get(e.get("transportation", {}).get("product", {}).get("class"), "other") for e in events)
    late = [(datetime.fromisoformat(e["departureTimeEstimated"]) - datetime.fromisoformat(e["departureTimePlanned"])
             ).total_seconds() / 60 for e in events if e.get("departureTimeEstimated") and e.get("departureTimePlanned")]
    print(f"      {len(events)} departures: {dict(modes)}; {len(late)} with live times"
          + (f", latest {max(late):.0f} min late" if late else ""))
    for field, n in sorted(status_fields(events, Counter()).items()):
        print(f"      {field}: {n}")


def run(cfg: Config) -> int:
    ok, found = True, {}
    for name in STATIONS:
        reply = call(cfg, f"Find {name}", "stop_finder", {"type_sf": "any", "name_sf": name, "TfNSWSF": "true"})
        places = [p for p in (reply or {}).get("locations") or [] if p.get("type") in ("stop", "platform")]
        if not places:
            ok = False
            continue
        best = max(places, key=lambda p: (bool(p.get("isBest")), p.get("matchQuality", 0)))
        found[name] = best["id"]
        print(f"      {best.get('name')} ({best['id']})")
        reply = call(cfg, f"Departures {name}", "departure_mon", {
            "mode": "direct", "type_dm": "stop", "name_dm": best["id"], "departureMonitorMacro": "true",
            "TfNSWDM": "true", "excludedMeans": "checkbox",
            **{f"exclMOT_{n}": 1 for n in (4, 5, 7, 9, 11)}})
        if reply:
            departures(reply)
        else:
            ok = False
    if len(found) == len(STATIONS):
        reply = call(cfg, "Trip Parramatta to Chatswood", "trip", {
            "depArrMacro": "dep", "type_origin": "any", "name_origin": found["Parramatta Station"],
            "type_destination": "any", "name_destination": found["Chatswood Station"],
            "calcNumberOfTrips": 4, "TfNSWTR": "true"})
        if reply:
            journeys = reply.get("journeys") or []
            print(f"      {len(journeys)} options, {sum(len(j.get('legs') or []) for j in journeys)} legs")
            for field, n in sorted(status_fields(journeys, Counter()).items()):
                print(f"      {field}: {n}")
        ok = ok and bool(reply)
    today = datetime.now(UTC).astimezone(cfg.tz)
    reply = call(cfg, "Alerts", "add_info", {"filterDateValid": f"{today:%d-%m-%Y}", "filterPublicationStatus": "current"})
    if reply:
        print(f"      {len((reply.get('infos') or {}).get('current') or [])} alerts valid today")
    print("\nReplies saved in data/probe/." if ok and reply else "\nSome requests failed. Anything received is in data/probe/.")
    return 0 if ok and reply else 1
