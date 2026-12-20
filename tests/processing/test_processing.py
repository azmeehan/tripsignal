import gzip
import io
import json
import re
import shutil
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tripsignal.collector.main import main
from tripsignal.processing import alerts, decode, trips
from tripsignal.processing.engine import Engine
from tripsignal.processing.main import print_station
from tripsignal.processing.timetable import load_lines, service_time

SYD, ROOT = ZoneInfo("Australia/Sydney"), Path(__file__).parents[2]


# --- write GTFS-realtime bytes ---

def varint(v):
    v, out = v & (1 << 64) - 1, b""
    while v > 127:
        out += bytes([v & 127 | 128])
        v >>= 7
    return out + bytes([v])


def f(n, value):
    if value is None:
        return b""
    if isinstance(value, int):
        return varint(n << 3) + varint(value)
    value = value.encode() if isinstance(value, str) else value
    return varint(n << 3 | 2) + varint(len(value)) + value


def stop(stop_id, delay=None, at=None, rel=None):
    e = f(1, delay) + f(2, at)
    return f(2, f(2, e) + f(3, e) + f(4, stop_id) + f(5, rel))


def trip(trip_id, route="R1", rel=0, day=None, stops=b""):
    return f(2, f(1, trip_id) + f(3, f(1, f(1, trip_id) + f(3, day) + f(4, rel) + f(5, route)) + stops))


def an_alert(aid, title, routes=(), stops=(), start=None, end=None):
    text = lambda t: f(1, f(1, f"<b>{t}</b>") + f(2, "en/html")) + f(1, f(1, t) + f(2, "en"))  # noqa: E731
    return f(2, f(1, aid) + f(5, f(1, f(1, start) + f(2, end)) + b"".join(
        f(5, f(2, r)) for r in routes) + b"".join(f(5, f(5, s)) for s in stops) + f(10, text(title)) + f(11, text("Body"))))


def message(at, *entities):
    return f(1, f(1, "2.0") + f(3, int(at.timestamp()))) + b"".join(entities)


# --- a tiny railway: A, (X, not stopping), B, C ---

def bundle(agency, route, line, prefix):
    stops = "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station\n" + "".join(
        f"{s},{n} Station,-33.8,151.2,1,\n{s}1,{n} Station Platform 1,-33.8,151.2,0,{s}\n{s}2,{n} Station Platform 2,-33.8,151.2,0,{s}\n"
        for s, n in (("A", "Alpha"), ("X", "Xray"), ("B", "Bravo"), ("C", "Charlie")))
    calls = ""
    for t, h in ((prefix + "day", 10), (prefix + "night", 24), (prefix + "gone", 9)):
        calls += (f"{t},{h}:00:00,{h}:00:00,A1,1,0,0\n{t},{h}:05:00,{h}:05:00,X1,2,1,1\n"
                  f"{t},{h}:10:00,{h}:11:00,B1,3,0,0\n{t},{h}:20:00,{h}:20:00,C1,4,0,0\n")
    p = prefix      # runs empty to C after its last passenger stop, B; and a train that never takes passengers
    calls += (f"{p}part,10:00:00,10:00:00,A1,1,0,1,Bravo via X\n{p}part,10:10:00,10:11:00,B1,2,1,0,\n"
              f"{p}part,10:20:00,10:20:00,C1,3,1,1,\n{p}ghost,10:00:00,10:00:00,A1,1,1,1,\n{p}ghost,10:20:00,10:20:00,C1,2,1,1,\n")
    files = {
        "routes.txt": f"route_id,agency_id,route_short_name,route_long_name\n{route},{agency},{line},Alpha to Charlie\n"
                      "RTTA_REV,SydneyTrains,,Empty\nBMT_1,NSWTrains,BMT,Mountains\n",
        "stops.txt": stops,
        "trips.txt": "route_id,service_id,trip_id,trip_headsign\n" + "".join(
            f"{route},s,{prefix}{t},Charlie\n" for t in ("day", "night", "gone"))
            + "".join(f"{route},s,{prefix}{t},Empty Train\n" for t in ("part", "ghost")) + "RTTA_REV,s,empty,Empty\nBMT_1,s,bm,Lithgow\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                        "s,1,1,1,1,1,1,1,20260101,20271231\n",
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,drop_off_type,stop_headsign\n" + calls}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return out.getvalue()


class World:
    """Writes raw files and log lines the way the collector does."""

    def __init__(self, root):
        self.root, self.data = root, root / "data"
        shutil.copytree(ROOT / "config", root / "config")
        self.lines = load_lines(root)

    def save(self, feed, at, body, ok=True, newline="\n"):
        at = at.astimezone(UTC)
        ext = ".zip" if "timetable" in feed else ".pb.gz"
        path = self.data / "raw" / feed / f"{at:%Y-%m-%d}" / f"{at:%Y%m%dT%H%M%S}000Z{ext}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body if ext == ".zip" else gzip.compress(body))
        rec = {"feed": feed, "at": at.isoformat(timespec="milliseconds"), "ok": ok,
               "saved": str(path.relative_to(self.data)), "feed_timestamp": int(at.timestamp()), "error": None}
        log = self.data / "log" / f"{at:%Y-%m-%d}.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a") as out:
            out.write(json.dumps(rec) + newline)

    def engine(self, out="clean"):
        (self.data / out).mkdir(parents=True, exist_ok=True)
        return Engine(self.data, self.data / out, self.lines, SYD)


def read(e, index):
    e.save()
    return [json.loads(x) for p in sorted((e.out / index).glob("*")) for x in p.read_text().splitlines()]


def syd(text):
    return datetime.fromisoformat(text).replace(tzinfo=SYD)


DAY = syd("2026-12-18T10:00")


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path)
    w.save("trains-timetable", syd("2026-12-18T04:00"), bundle("SydneyTrains", "R1", "T1", "t-"))
    w.save("metro-timetable", syd("2026-12-18T04:01"), bundle("SMNW", "SMNW_M1", "M1", "m-"))
    return w


def one(world, *entities, at=DAY, feed="trains-trip-updates"):
    world.save(feed, at, message(at, *entities))
    e = world.engine()
    e.catch_up()
    docs = read(e, "transport-trips")
    return docs[-1] if docs else None


# --- trips ---

def test_expected_time_is_timetable_plus_delay(world):
    d = one(world, trip("t-day", stops=stop("A1", 60) + stop("B1", 120) + stop("C1", -30)))
    a, b, c = d["stops"]
    assert (a["depart_due"], a["depart_expected"]) == ("2026-12-17T23:00:00Z", "2026-12-17T23:01:00Z")
    assert b["depart_expected"] == "2026-12-17T23:13:00Z" and c["arrive_expected"] == "2026-12-17T23:19:30Z"
    assert "arrive_due" not in a and "depart_due" not in c and d["max_delay_seconds"] == 120
    assert d["status"] == "live" and d["line"] == "T1" and a["station"] == "Alpha" and a["platform"] == "1"


def test_cancellation_beats_a_listed_delay(world):
    d = one(world, trip("m-day", "SMNW_M1", 3, "20261218", stop("A1", 436) + stop("B1", 436)), feed="metro-trip-updates")
    assert d["status"] == "cancelled" and d["delay_seconds"] is None
    assert not any("delay_seconds" in s or "depart_expected" in s for s in d["stops"])


def test_cancelled_train_lists_its_timetable_stations_without_pass_through(world):
    d = one(world, trip("t-day", rel=3))
    assert [s["station"] for s in d["stops"]] == ["Alpha", "Bravo", "Charlie"]


def test_replacement_is_not_a_disruption(world):
    d = one(world, trip("t-day", rel=5, stops=stop("A1", 0) + stop("X1", 0) + stop("B1", 0) + stop("C1", 0)))
    assert d["status"] == "live" and len(d["stops"]) == 3 and d["unmatched_stops"] == 0


def test_no_detail_is_never_on_time(world):
    d = one(world, trip("t-day"))
    assert d["status"] == "no_live_data" and d["delay_seconds"] is None


def test_train_that_finishes_empty_shows_its_passenger_destination(world, capsys):
    e = world.engine()
    world.save("trains-trip-updates", DAY, message(
        DAY, trip("t-part", stops=stop("A1", 0) + stop("B1", 0) + stop("C1", 0)), trip("t-ghost", stops=stop("A1", 0))))
    e.catch_up()
    d, = read(e, "transport-trips")
    assert d["destination"] == "Bravo" and [s["station"] for s in d["stops"]] == ["Alpha", "Bravo"]
    assert d["stops"][0]["sign"] == "Bravo via X" and "depart_due" not in d["stops"][1]
    print_station(e, "Alpha", 60, DAY, SYD)
    assert "Bravo via X" in capsys.readouterr().out


def test_output_in_an_old_format_is_rebuilt(world):
    world.save("trains-trip-updates", DAY, message(DAY, trip("t-day", stops=stop("B1", 0))))
    e = world.engine()
    e.catch_up()
    before = read(e, "transport-trips")
    path = e.out / "state.json"
    path.write_text(re.sub(r'"version": \d+', '"version": 1', path.read_text()))
    again = world.engine()
    assert not again.load()
    again.trim()
    again.catch_up()
    assert read(again, "transport-trips") == before


def test_platform_change_keeps_the_timetable_time(world):
    s = one(world, trip("t-day", stops=stop("B2", 60)))["stops"][0]
    assert s["platform"] == "2" and s["arrive_due"] == "2026-12-17T23:10:00Z"


def test_skipped_stop_has_no_expected_time(world):
    d = one(world, trip("t-day", stops=stop("A1", 0) + stop("B1", 0, rel=1) + stop("C1", 0)))
    assert d["stops"][1]["skipped"] and "depart_expected" not in d["stops"][1]


def test_station_left_out_by_the_feed_is_shown_as_skipped(world, capsys):
    e = world.engine()
    world.save("trains-trip-updates", DAY, message(DAY, trip("t-day", rel=5, stops=stop("A1", 0) + stop("C1", 0))))
    e.catch_up()
    d, = read(e, "transport-trips")
    assert [(s["station"], s.get("skipped", False)) for s in d["stops"]] == [("Alpha", False), ("Bravo", True), ("Charlie", False)]
    print_station(e, "Bravo", 60, DAY, SYD)
    assert "does not stop" in capsys.readouterr().out


def test_train_that_ends_early(world, capsys):
    e = world.engine()
    world.save("trains-trip-updates", DAY, message(DAY, trip("t-day", rel=5, stops=stop("A1", 0) + stop("B1", 0))))
    e.catch_up()
    d, = read(e, "transport-trips")
    assert d["destination"] == "Bravo" and d["planned_destination"] == "Charlie" and "depart_due" not in d["stops"][1]
    print_station(e, "Alpha", 60, DAY, SYD)
    assert "ends early (normally Charlie)" in capsys.readouterr().out


def test_stations_already_passed_are_not_skipped(world):
    d = one(world, trip("t-day", stops=stop("B1", 0) + stop("C1", 0)))
    assert not any(s.get("skipped") for s in d["stops"])


def test_only_covered_passenger_trips_are_kept(world):
    assert one(world, trip("empty", "RTTA_REV"), trip("bm", "BMT_1"), trip("odd", "UNKNOWN")) is None


def test_trip_missing_from_the_timetable_is_kept_and_counted(world):
    at = int(DAY.timestamp())
    d = one(world, trip("new", stops=stop("A1", at=at)), trip("extra", rel=1, stops=stop("A1", at=at)))
    status = read(world.engine(), "transport-feed-status")[-1]
    assert status["unmatched"] == 1 and status["added"] == 1 and not d["in_timetable"]


def test_train_after_midnight_belongs_to_the_day_before(world):
    d = one(world, trip("t-night", stops=stop("B1", 60)), at=syd("2026-12-19T00:05"))
    assert d["service_date"] == "2026-12-18" and d["stops"][0]["arrive_due"] == "2026-12-18T13:10:00Z"


@pytest.mark.parametrize("day,expected", [
    (date(2027, 4, 4), "10:00 +10:00"), (date(2027, 10, 3), "10:00 +11:00")])
def test_times_are_right_on_clock_change_days(day, expected):
    local = service_time(day, 36000, SYD).astimezone(SYD)
    assert f"{local:%H:%M} {local.isoformat()[-6:]}" == expected


# --- what is worth writing ---

def test_small_movements_and_passed_stations_are_not_rewritten(world):
    e = world.engine()
    for minute, stops in enumerate((stop("A1", 0) + stop("B1", 0) + stop("C1", 0),
                                    stop("A1", 59) + stop("B1", 59) + stop("C1", 59),     # under a minute
                                    stop("B1", 59) + stop("C1", 59),                      # passed Alpha
                                    stop("B1", 60) + stop("C1", 60),                      # a minute in total
                                    stop("B2", 60) + stop("C1", 60))):                    # new platform
        at = DAY + timedelta(minutes=minute)
        world.save("trains-trip-updates", at, message(at, trip("t-day", stops=stops)))
    e.catch_up()
    assert [d["feed_time"][14:16] for d in read(e, "transport-trips")] == ["00", "03", "04"]


def test_trip_seen_before_its_timetable_gets_its_times(tmp_path):
    """19 December 2026: half the trains had no departure times until their delay next moved."""
    w = World(tmp_path)
    w.save("trains-timetable", DAY - timedelta(days=1), bundle("SydneyTrains", "R1", "T1", "old-"))
    live = trip("t-day", stops=stop("A1", 0) + stop("B1", 0) + stop("C1", 0))
    w.save("trains-trip-updates", DAY, message(DAY, live))
    w.save("trains-timetable", DAY + timedelta(seconds=10), bundle("SydneyTrains", "R1", "T1", "t-"))
    w.save("trains-trip-updates", DAY + timedelta(seconds=30), message(DAY, live))
    e = w.engine()
    e.catch_up()
    after, = read(e, "transport-trips")         # the first sighting had no times, so it was not stored
    assert after["in_timetable"] and after["stops"][0]["depart_expected"]
    assert [d["unmatched"] for d in read(e, "transport-feed-status") if d["feed"] == "trains-trip-updates"] == [1, 0]


def test_trip_from_the_previous_timetable_still_matches(tmp_path):
    """19 December 2026: the new timetable dropped version 666, but the live feed sent its trips all afternoon."""
    w = World(tmp_path)
    w.save("trains-timetable", DAY - timedelta(days=1), bundle("SydneyTrains", "R1", "T1", "old-"))
    w.save("trains-timetable", DAY - timedelta(hours=1), bundle("SydneyTrains", "R1", "T1", "t-"))
    w.save("trains-trip-updates", DAY, message(DAY, trip("old-day", stops=stop("A1", 120) + stop("B1", 120) + stop("C1", 120)),
                                                   trip("old-gone", rel=3, day="20261218")))
    e = w.engine()
    e.catch_up()
    late, cancelled = sorted(read(e, "transport-trips"), key=lambda d: d["trip_id"])
    assert late["in_timetable"] and late["stops"][0]["depart_due"] == "2026-12-17T23:00:00Z" and late["delay_seconds"] == 120
    assert cancelled["status"] == "cancelled" and [s["station"] for s in cancelled["stops"]] == ["Alpha", "Bravo", "Charlie"]
    assert read(e, "transport-feed-status")[-1]["unmatched"] == 0


def test_stored_train_is_withdrawn_when_it_takes_no_passengers(tmp_path):
    w, t = World(tmp_path), int(DAY.timestamp())
    w.save("trains-timetable", DAY - timedelta(days=1), bundle("SydneyTrains", "R1", "T1", "old-"))
    ghost = trip("t-ghost", stops=stop("A1", at=t))
    w.save("trains-trip-updates", DAY, message(DAY, ghost))
    w.save("trains-timetable", DAY + timedelta(seconds=10), bundle("SydneyTrains", "R1", "T1", "t-"))
    w.save("trains-trip-updates", DAY + timedelta(seconds=30), message(DAY, ghost))
    e = w.engine()
    e.catch_up()
    assert [d["status"] for d in read(e, "transport-trips")] == ["live", "withdrawn"] and not e.trips


def test_extra_service_is_rewritten_when_its_time_moves(world):
    e, t = world.engine(), int(DAY.timestamp())
    for i, late in enumerate((0, 30, 90)):
        at = DAY + timedelta(minutes=i)
        world.save("metro-trip-updates", at, message(at, trip("x", "SMNW_M1", 1, "20261218", stop("A1", at=t + 600 + late))))
    e.catch_up()
    assert [d["stops"][0]["arrive_expected"][14:19] for d in read(e, "transport-trips")] == ["10:00", "11:30"]


def test_finished_trip_keeps_what_was_known(world):
    e = world.engine()
    live = trip("t-day", stops=stop("A1", 0) + stop("C1", 600))
    for at, entity in ((DAY, live), (DAY + timedelta(hours=1), trip("t-day"))):
        world.save("trains-trip-updates", at, message(at, entity))
    e.catch_up()
    e.trips.clear()         # dropped from memory hours later, then the collector restarts
    e._raw.clear()
    at = DAY + timedelta(hours=9)
    world.save("trains-trip-updates", at, message(at, trip("t-day")))
    e.catch_up()
    assert [d["status"] for d in read(e, "transport-trips")] == ["live"]


def test_daily_summary_is_written_once_at_the_end_of_the_day(world):
    late, quiet = trip("t-day", stops=stop("A1", 0) + stop("C1", 300)), trip("t-night", stops=stop("C1", 0))
    for at in (DAY, syd("2026-12-19T04:59"), syd("2026-12-19T05:01"), syd("2026-12-19T05:02")):
        world.save("trains-trip-updates", at, message(
            at, late, trip("t-gone", rel=3), quiet if at != DAY else b""))
    e = world.engine()
    e.catch_up()
    d, = [d for d in read(e, "transport-line-days") if d["service_date"] == "2026-12-18"]
    assert (d["trips_seen"], d["cancelled"], d["with_live_data"], d["late_5_min"], d["complete"]) == (3, 1, 2, 1, True)


# --- alerts ---

def test_alerts_are_merged_cleaned_and_closed(world):
    e, t = world.engine(), int(DAY.timestamp())
    works = an_alert("w", "Works", ["R1", "BMT_1", "BNK_1a"], ["A1", "A2"], t + 3600)
    for i, (feed, items) in enumerate((("trains-alerts", [works, an_alert("bm", "Hills", ["BMT_1"])]),
                                       ("metro-alerts", [works]), ("trains-alerts", []), ("metro-alerts", []))):
        at = DAY + timedelta(minutes=i)
        world.save(feed, at, message(at, *items))
    e.catch_up()
    first, closed = read(e, "transport-alerts")     # one write, then one when both feeds have dropped it
    assert first["title"] == "Works" and first["text"] == "Body" and first["stations"] == ["Alpha"]
    assert first["lines"] == ["T1"] or first["lines"] == ["T1", "T3"]
    assert first["other_lines"][0] == "BMT" and first["in_feed"] and not closed["in_feed"]
    assert closed["first_seen"] == first["first_seen"]


def test_upcoming_is_not_in_force():
    doc = {"in_feed": True, "periods": [{"start": "2026-12-19T00:00:00Z", "end": "2026-12-20T00:00:00Z"}]}
    assert [alerts.in_force(doc, f"2026-12-{d}T00:00:00Z") for d in (18, 19, 20)] == [False, True, False]
    assert alerts.in_force({"in_feed": True, "periods": []}, "2026-12-18T00:00:00Z")


def test_unknown_route_code_is_reported(world):
    e = world.engine()
    said = []
    e.say = said.append
    world.save("trains-alerts", DAY, message(DAY, an_alert("a", "Odd", ["ZZZ_1"])))
    e.catch_up()
    assert any("ZZZ_1" in s for s in said) and read(e, "transport-alerts")[0]["lines"] == []


# --- running ---

def busy(world, polls=30):
    for i in range(polls):
        at = DAY + timedelta(seconds=30 * i)
        world.save("trains-trip-updates", at, message(at, trip("t-day", stops=stop("B1", 20 * i) + stop("C1", 20 * i))))


def test_stopping_and_crashing_give_the_same_output_as_one_run(world):
    busy(world)
    whole = world.engine("whole")
    whole.catch_up()
    n = iter(range(99))
    part = world.engine("part")
    part.catch_up(stop=lambda: next(n) >= 12)
    part.save()
    part.catch_up(stop=lambda: next(n) >= 20)      # written, never saved: a crash
    for x in part._files.values():
        x.close()
    again = world.engine("part")
    again.load()
    again.trim()
    again.catch_up()
    for index in ("transport-trips", "transport-feed-status", "transport-stops", "transport-routes"):
        assert read(again, index) == read(whole, index)


def test_replay_is_repeatable(world, capsys):
    busy(world)
    args = ["--root", str(world.root), "replay", "--from", "2026-12-18T09:00", "--to", "2026-12-18T10:05"]
    outputs = []
    for _ in range(2):
        assert main(args) == 0
        outputs.append({p.name + p.parent.name: p.read_bytes() for p in (world.data / "replay").rglob("*.ndjson")})
    assert outputs[0] == outputs[1]
    assert {p.parent.name for p in (world.data / "replay").rglob("*.ndjson")} == {
        "transport-feed-status", "transport-line-days", "transport-trips", "transport-stops", "transport-routes"}
    assert main(args[:-4] + ["--from", "nonsense", "--to", "x"]) == 2


def test_damaged_file_and_half_line_do_not_stop_processing(world):
    world.save("trains-trip-updates", DAY, message(DAY, trip("t-day", stops=stop("B1", 0))))
    bad = DAY + timedelta(minutes=1)
    world.save("trains-trip-updates", bad, b"")
    next((world.data / "raw/trains-trip-updates").rglob("*0100000Z.pb.gz")).write_bytes(b"not gzip")
    world.save("trains-trip-updates", DAY + timedelta(minutes=2), message(DAY, trip("t-day", rel=3)), newline="")
    e = world.engine()
    e.catch_up()
    assert [d["outcome"] for d in read(e, "transport-feed-status")][-2:] == ["ok", "unreadable"]
    with open(next((world.data / "log").iterdir()), "a") as log:     # the collector finishes its line
        log.write("\n")
    e.catch_up()
    assert read(e, "transport-trips")[-1]["status"] == "cancelled"


def test_station_view(world, capsys):
    t = int(DAY.timestamp())
    world.save("trains-trip-updates", DAY, message(DAY, trip("t-day", stops=stop("A1", 180) + stop("C1", 180))))
    world.save("metro-trip-updates", DAY, message(DAY, trip("m-day", "SMNW_M1", 3, "20261218", stop("A1", 436))))
    world.save("trains-alerts", DAY, message(DAY, an_alert("now", "Lift closed", ["R1"], ["A1"], t - 60),
                                             an_alert("soon", "Trackwork", ["R1"], (), t + 90000, t + 99000)))
    e = world.engine()
    e.catch_up()
    assert print_station(e, "alpha", 60, DAY, SYD) == 0
    out = capsys.readouterr().out
    assert "10:00  10:03  T1" in out and "3 min late" in out and "CANCELLED" in out and "436" not in out
    assert out.index("within 24 hours: 1") < out.index("Lift closed") < out.index("Next 7 days: 1") < out.index("Trackwork")
    assert "WARNING" not in out
    print_station(e, "Alpha", 60, DAY + timedelta(minutes=10), SYD)
    assert "WARNING" in capsys.readouterr().out


def test_negative_delay_decodes():
    _, found = decode.entities(message(DAY, trip("x", stops=stop("A1", -45))))
    assert decode.trip_update(found["x"]).stops[0].arr_delay == -45


def test_changed_notices_a_return_to_service():
    doc = {"status": "cancelled", "stops": [], "in_timetable": True}
    assert trips.changed(doc, doc | {"status": "live"}) and not trips.changed(doc, dict(doc))
