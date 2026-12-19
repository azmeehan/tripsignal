"""One-off check: does the TfNSW Trip Planner API give TripSignal what it needs?

Makes eight requests, prints a summary, and saves the replies in data/probe/.
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import UTC, datetime, timedelta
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


def depart(cfg: Config, name: str, stop_id: str, at: datetime | None = None) -> dict | None:
    when = {}
    if at:
        local = at.astimezone(cfg.tz)
        when = {"depArrMacro": "dep", "itdDate": f"{local:%Y%m%d}", "itdTime": f"{local:%H%M}"}
    return call(cfg, name, "departure_mon", {
        "mode": "direct", "type_dm": "stop", "name_dm": stop_id, "departureMonitorMacro": "true",
        "TfNSWDM": "true", "excludedMeans": "checkbox", **{f"exclMOT_{n}": 1 for n in (4, 5, 7, 9, 11)}, **when})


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
        reply = depart(cfg, f"Departures {name}", best["id"])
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


def look_up(cfg: Config, trip: dict, stop: dict, at: datetime, now: datetime) -> None:
    """Show how Trip Planner lists a train that the live feeds say is cancelled."""
    print(f"\n{trip['line']} to {trip['destination']}, due {stop['station']} {at.astimezone(cfg.tz):%H:%M}"
          + (" (in the past, so a missing result proves little)" if at < now else ""))
    reply = depart(cfg, f"Cancelled {trip['trip_id']}", stop["station_id"], at - timedelta(minutes=2))
    events = (reply or {}).get("stopEvents") or []
    match = [e for e in events if (e.get("properties") or {}).get("RealtimeTripId") == trip["trip_id"]]
    if match:
        e = match[0]
        fields = ", ".join(sorted(status_fields(e, Counter()))) or "no status shown"
        others = [x for x in events if x is not e]
        print(f"      LISTED: {fields}; live time {'given' if e.get('departureTimeEstimated') else 'absent'}")
        print(f"      {sum(bool(x.get('departureTimeEstimated')) for x in others)} of the {len(others)} other departures have live times")
    elif reply:
        print(f"      MISSING from {len(events)} departures")


def watch(cfg: Config, wait=time.sleep, every: int = 30, again: int = 600) -> int:
    """Wait for trains to be cancelled before they leave, and save how Trip Planner lists each one."""
    print("Watching for cancelled trains that have not left yet. Press Ctrl-C to stop.", flush=True)
    asked, warned, found = {}, False, set()
    try:
        while True:
            now = datetime.now(UTC)
            try:
                state = json.loads((cfg.data / "clean" / "state.json").read_bytes())
                fresh = now - datetime.fromisoformat(state["now"]) < timedelta(minutes=5)
            except (OSError, ValueError, KeyError):
                state, fresh = {}, False
            if not fresh and not warned:
                print("No fresh data yet. Check that run and process are both going. Still watching.", flush=True)
            warned = not fresh
            for trip in state.get("trips", {}).values() if fresh else ():
                ahead = [x for x in trip["stops"] if x["depart_due"]
                         and now < datetime.fromisoformat(x["depart_due"]) < now + timedelta(hours=2)]
                last = asked.get(trip["trip_id"])
                if trip["status"] == "cancelled" and ahead and (not last or (now - last).total_seconds() >= again):
                    asked[trip["trip_id"]] = now
                    found.add(trip["trip_id"])
                    look_up(cfg, trip, ahead[0], datetime.fromisoformat(ahead[0]["depart_due"]), now)
                    sys.stdout.flush()
            wait(every)
    except KeyboardInterrupt:
        print(f"\nStopped. {len(found)} cancelled trains checked. Replies are in data/probe/.")
    return 0


def gaps(cfg: Config, now: datetime | None = None) -> int:
    """Follow-up: how to get alerts, and what happens to a service the live feeds say is cancelled."""
    now = now or datetime.now(UTC)
    print("Alerts, asked in different ways")
    today = f"{now.astimezone(cfg.tz):%d-%m-%Y}"
    for name, query in (("no filter", {}), ("date only", {"filterDateValid": today}),
                        ("current only", {"filterPublicationStatus": "current"}),
                        ("trains", {"filterMOTType": 1}), ("trains and date", {"filterMOTType": 1, "filterDateValid": today}),
                        ("as documented", {"filterDateValid": today, "filterMOTType": 1,
                                           "filterPublicationStatus": "current", "version": "10.2.1.42"})):
        infos = (call(cfg, f"Alerts {name}", "add_info", query) or {}).get("infos") or {}
        print("      " + (", ".join(f"{k}: {len(v)}" for k, v in infos.items() if isinstance(v, (list, dict))) or "none"))

    print("\nCancelled services, according to the live feeds")
    try:
        state = json.loads((cfg.data / "clean" / "state.json").read_bytes())
    except FileNotFoundError:
        print("No processed data yet. Start ./tripsignal process, wait a minute, and try again.")
        return 1
    age = (now - datetime.fromisoformat(state["now"])).total_seconds()
    print(f"Processed data is {age:.0f} seconds old.")
    if age > 600:
        print("That is too old to compare. Check that run and process are both going, then try again.")
        return 1
    chosen = []
    for trip in state["trips"].values():
        ahead = [x for x in trip["stops"] if x["depart_due"]
                 and now - timedelta(hours=6) < datetime.fromisoformat(x["depart_due"]) < now + timedelta(hours=2)]
        if trip["status"] == "cancelled" and ahead:
            chosen.append((ahead[0]["depart_due"], trip, ahead[0]))
    if not chosen:
        print("None in the last 6 hours or the next 2, so there is nothing to compare. Try again later.")
        return 0
    chosen.sort(key=lambda c: c[0], reverse=True)       # upcoming first, then the most recent
    for due, trip, stop in chosen[:8]:
        at = datetime.fromisoformat(due)
        look_up(cfg, trip, stop, at, now)
    print("\nReplies saved in data/probe/.")
    return 0


def compare(cfg: Config, stations: list[str], minutes: int = 30, now: datetime | None = None) -> int:
    """Check our departures against Trip Planner, train by train."""
    now = now or datetime.now(UTC)
    try:
        state = json.loads((cfg.data / "clean" / "state.json").read_bytes())
    except FileNotFoundError:
        print("No processed data yet. Start ./tripsignal process first.")
        return 1
    age = (now - datetime.fromisoformat(state["now"])).total_seconds()
    print(f"Comparing the next {minutes} minutes. Processed data is {age:.0f} seconds old.")
    if age > 180:
        print("That is too old for a fair comparison. Check that run and process are both going.")
        return 1
    when = datetime.fromisoformat
    start, end = now + timedelta(minutes=1), now + timedelta(minutes=minutes)
    covered = {t["route_id"]: t["line"] for t in state["trips"].values()}
    total, report = Counter(), []
    for name in stations:
        ours = [(t, s) for t in state["trips"].values() for s in t["stops"]
                if s["station"].lower() == name.lower() and (s["depart_due"] or s["depart_expected"])]
        ids = {s["station_id"] for _, s in ours}
        if not ids:
            print(f"\n{name}: not seen in the live feeds")
            continue
        events = (depart(cfg, f"Compare {name}", sorted(ids)[0]) or {}).get("stopEvents") or []
        used, notes = set(), []
        for e in events:
            line = e["transportation"].get("disassembledName")
            planned = when(e["departureTimePlanned"])
            theirs = e.get("departureTimeEstimated")
            shown = when(theirs or e["departureTimePlanned"])
            if line not in covered.values() or not start <= shown <= end:
                continue
            label = f"{planned.astimezone(cfg.tz):%H:%M} {line} {e['transportation'].get('destination', {}).get('name')}"
            tid = (e.get("properties") or {}).get("RealtimeTripId")
            same = [(t, s) for t, s in ours if t["trip_id"] == tid]
            if not same:
                total["live in theirs, missing in ours" if theirs else "not started yet, so not in the live feeds"] += 1
                if theirs:
                    notes.append(f"MISSING  {label} ({tid})")
                continue
            t, s = min(same, key=lambda x: abs((when(x[1]["depart_due"] or x[1]["depart_expected"]) - planned).total_seconds()))
            used.add((t["trip_id"], s["depart_due"]))
            if t["status"] == "cancelled":
                fields = ", ".join(sorted(status_fields(e, Counter()))) or "no status"
                total["we say cancelled, they list it"] += 1
                notes.append(f"CANCELLED in ours, listed by them: {label} ({fields})")
            elif not theirs or not s["depart_expected"]:
                total["no live time on one side"] += 1
            else:
                gap = abs((when(theirs) - when(s["depart_expected"])).total_seconds())
                total["times agree within 1 minute" if gap <= 60 else "times within 2 minutes" if gap <= 120
                      else "times differ by more"] += 1
                if gap > 120:
                    notes.append(f"TIME  {label}: ours {when(s['depart_expected']).astimezone(cfg.tz):%H:%M:%S}, "
                                 f"theirs {shown.astimezone(cfg.tz):%H:%M:%S}")
        # Their list stops at 40 departures, so only look for our extras inside the period it covers.
        last = max((when(e["departureTimePlanned"]) for e in events), default=start)
        for t, s in ours:
            at = when(s["depart_expected"] or s["depart_due"])
            if start <= at <= min(end, last) and (t["trip_id"], s["depart_due"]) not in used and not s["skipped"]:
                key = "cancelled in ours, dropped by them" if t["status"] == "cancelled" else "in ours, missing in theirs"
                total[key] += 1
                notes.append(f"{'CANCELLED in ours, dropped by them' if t['status'] == 'cancelled' else 'EXTRA'}  "
                             f"{at.astimezone(cfg.tz):%H:%M} {t['line']} {s['sign'] or t['destination']} ({t['trip_id']}, {t['status']})")
        print("".join(f"      {n}\n" for n in notes), end="")
        report.append({"station": name, "notes": notes})
    print("\nTotals")
    for key, n in total.most_common():
        print(f"  {n:>4}  {key}")
    write_atomic(cfg.data / "probe" / f"compare-{now:%Y%m%dT%H%M%SZ}.json",
                 json.dumps({"at": now.isoformat(), "totals": total, "stations": report}, indent=1).encode())
    return 0
