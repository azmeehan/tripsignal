"""Turn one live trip record into one clean document."""
from datetime import UTC, date, datetime, timedelta

from .decode import ADDED, CANCELED, NO_DATA, SKIPPED, TripUpdate
from .timetable import EMPTY, Call, Timetable, service_time

LATE = 300      # seconds; used for "share at least 5 minutes late"
CHANGE = 60     # a smaller movement than this is not worth a new write


def iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if t else None


def _find(calls: tuple[Call, ...], start: int, stop_id: str, tt: Timetable) -> int | None:
    """Next timetable call at this platform or, after a platform change, this station."""
    for i in range(start, len(calls)):
        if calls[i].stop_id == stop_id:
            return i
    station = tt.station(stop_id)
    for i in range(start, len(calls)):
        if tt.station(calls[i].stop_id) == station:
            return i
    return None


def _event(day: date, seconds: int | None, delay: int | None, live: int | None, tz):
    """(due, expected, delay) for one arrival or departure."""
    due = service_time(day, seconds, tz) if seconds is not None else None
    expected = datetime.fromtimestamp(live, UTC) if live else None
    if expected is None and due and delay is not None:
        expected = due + timedelta(seconds=delay)
    if delay is None and expected and due:
        delay = round((expected - due).total_seconds())
    return iso(due), iso(expected), delay


def build(feed: str, u: TripUpdate, at: datetime, tt: Timetable, tz) -> dict:
    """Build the document for a covered trip. `at` is the feed's own timestamp."""
    route, known = tt.routes[u.route_id], tt.trip(u.trip_id)
    service, headsign, calls = known or (None, None, ())
    if u.start_date:
        day = datetime.strptime(u.start_date, "%Y%m%d").date()
    else:
        day = (tt.service_day(service, calls, at, tz) if known else None) or at.astimezone(tz).date()

    # Cancellation is checked first: cancelled Metro trips still carry delays.
    if u.relationship == CANCELED:
        status = "cancelled"
    elif not u.stops:
        status = "no_live_data"
    elif u.relationship == ADDED:
        status = "added"
    else:
        status = "live"       # includes "replacement", which is not a disruption by itself

    stops, unmatched_stops = [], 0

    def add(stop_id, call, s=None, dropped=False):
        live = s is not None and status != "cancelled" and s.relationship not in (SKIPPED, NO_DATA)
        arr_due, arr, arr_delay = _event(day, call and call.arr, s.arr_delay if live else None,
                                         s.arr_time if live else None, tz)
        dep_due, dep, dep_delay = _event(day, call and call.dep, s.dep_delay if live else None,
                                         s.dep_time if live else None, tz)
        if call and not call.boards:        # set down only: not a departure
            dep_due = dep = None
        if call and not call.alights:
            arr_due = arr = None
        stops.append({
            "stop_id": stop_id, "station_id": tt.station(stop_id), "station": tt.station_name(stop_id),
            "platform": tt.platform(stop_id), "arrive_due": arr_due, "arrive_expected": arr,
            "depart_due": dep_due, "depart_expected": dep,
            "delay_seconds": arr_delay if arr_delay is not None else dep_delay,
            "skipped": dropped or (s is not None and s.relationship == SKIPPED),
            "sign": call.sign if call and call.sign else None})

    if status in ("cancelled", "no_live_data") and calls:
        for c in calls:
            if not c.passing:
                add(c.stop_id, c)
    else:
        position, started = 0, False
        for s in u.stops:
            i = _find(calls, position, s.stop_id, tt)
            if i is None:
                unmatched_stops += bool(calls)
                add(s.stop_id, None, s)
                continue
            # The feed says nothing when a train drops a station: the station is simply absent.
            # Stations before the first one listed have been passed, so they are not "dropped".
            for c in calls[position:i] if started else ():
                if not c.passing:
                    add(c.stop_id, c, dropped=True)
            position, started = i + 1, True
            if not calls[i].passing:
                add(s.stop_id, calls[i], s)
        for c in calls[position:] if started else ():       # the train now ends early
            if not c.passing:
                add(c.stop_id, c, dropped=True)
    if stops:       # true even when the timetable does not say so
        if calls and stops[0]["stop_id"] == calls[0].stop_id:
            stops[0]["arrive_due"] = stops[0]["arrive_expected"] = None
        stops[-1]["depart_due"] = stops[-1]["depart_expected"] = None
    if not headsign or headsign == EMPTY:
        headsign = stops[-1]["station"] if stops else None
    planned = None
    served = [s for s in stops if not s["skipped"]]
    if served and served[-1] is not stops[-1]:      # terminates before its usual destination
        planned, headsign = headsign, served[-1]["station"]
        served[-1]["depart_due"] = served[-1]["depart_expected"] = None
        for s in stops:
            s["sign"] = None
    for s in stops:
        if s["sign"] == headsign:
            s["sign"] = None

    delays = [s["delay_seconds"] for s in stops if s["delay_seconds"] is not None]
    now = iso(at)
    ahead = [s["delay_seconds"] for s in stops if s["delay_seconds"] is not None
             and (s["depart_expected"] or s["arrive_expected"] or "") >= now]
    return {
        "_id": f"{day:%Y%m%d}_{u.trip_id}", "trip_id": u.trip_id, "service_date": day.isoformat(),
        "mode": feed, "line": route.line, "route_id": route.id, "route": route.name,
        "destination": headsign, "planned_destination": planned, "status": status,
        "in_timetable": known is not None, "delay_seconds": (ahead or delays[-1:] or [None])[0],
        "max_delay_seconds": max(delays, default=None), "stops": stops,
        "unmatched_stops": unmatched_stops, "feed_time": now}


def _moved(a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a != b
    return abs((datetime.fromisoformat(a) - datetime.fromisoformat(b)).total_seconds()) >= CHANGE


def changed(old: dict | None, new: dict) -> bool:
    """Worth writing again? Passing a station is not a change."""
    if old is None or old["status"] != new["status"] or old["in_timetable"] != new["in_timetable"]:
        return True
    before = {}
    for s in old["stops"]:
        before.setdefault(s["stop_id"], []).append(s)
    for s in reversed(new["stops"]):        # from the end, as earlier stops drop off
        was = before.get(s["stop_id"])
        if not was:
            return True
        was = was.pop()
        a, b = was["delay_seconds"], s["delay_seconds"]
        # Due times change when a newer timetable arrives. Expected times can move without a delay
        # being given, as happens with extra services.
        if was["arrive_due"] != s["arrive_due"] or was["depart_due"] != s["depart_due"] \
                or _moved(was["arrive_expected"], s["arrive_expected"]) \
                or _moved(was["depart_expected"], s["depart_expected"]):
            return True
        if was["skipped"] != s["skipped"] or (a is None) != (b is None) or (a is not None and abs(a - b) >= CHANGE):
            return True
    return False
