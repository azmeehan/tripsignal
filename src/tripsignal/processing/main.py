"""Commands: process, replay, show."""
import fcntl
import gzip
import shutil
import signal
import sys
import threading
import time
from datetime import UTC, datetime, timedelta

from tripsignal.collector.config import Config, ConfigError

from . import decode
from .alerts import in_force
from .engine import TIMETABLE, Engine
from .timetable import Timetables, load_lines
from .trips import iso


def add_commands(sub) -> None:
    p = sub.add_parser("process", help="turn new raw files into clean data, then keep up")
    p.add_argument("--once", action="store_true", help="stop when caught up")
    r = sub.add_parser("replay", help="rebuild a period from raw files")
    r.add_argument("--from", dest="since", required=True, help="Sydney time, such as 2026-12-18T17:00")
    r.add_argument("--to", dest="until", required=True)
    s = sub.add_parser("show", help="current alerts and departures for a station")
    s.add_argument("station", nargs="+")
    s.add_argument("--minutes", type=int, default=60)
    sub.add_parser("guide", help="write the line guides from the timetable")
    t = sub.add_parser("trace", help="explain what happened to a train")
    t.add_argument("trips", nargs="+", help="trip ID or run code, such as 615J")


def run(cfg: Config, a) -> int:
    return {"process": process, "replay": replay, "show": show, "trace": trace, "guide": write_guide}[a.cmd](cfg, a)


def write_guide(cfg: Config, a) -> int:
    from tripsignal.agent.guide import write     # it uses this package, so it is imported late
    return write(cfg)


def _say(text: str) -> None:
    print(f"{datetime.now():%H:%M:%S}  {text}", flush=True)


def _lock(cfg: Config):
    clean = cfg.data / "clean"
    clean.mkdir(parents=True, exist_ok=True)
    f = open(clean / ".lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


def _engine(cfg: Config, say) -> Engine:
    return Engine(cfg.data, cfg.data / "clean", load_lines(cfg.root), cfg.tz, say)


def _report(e: Engine) -> None:
    for index in sorted(e.counts):
        print(f"  {index:<22} {e.counts[index]:>8,} documents  {e.bytes[index] / 1e6:7.1f} MB")


def process(cfg: Config, a) -> int:
    lock = _lock(cfg)
    if not lock:
        print("TripSignal is already processing in this folder.", file=sys.stderr)
        return 1
    with lock:
        stop = threading.Event()
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, lambda *_: stop.set())
        e = _engine(cfg, _say)
        e.load()
        e.trim()
        _say("Catching up with the raw files.")
        done = e.catch_up(stop=stop.is_set)
        e.save()
        _say(f"{'Stopped' if stop.is_set() else 'Caught up'}: {done} polls.")
        saved = time.monotonic()
        if not a.once and not stop.is_set():
            _say("Following the collector. Press Ctrl-C to stop.")
            pending = 0
            while not stop.wait(2):
                pending += e.catch_up(stop=stop.is_set, save_every=0)
                if pending and time.monotonic() - saved > 20:
                    e.save()
                    pending, saved = 0, time.monotonic()
            e.save()
        _report(e)
    return 0


def _local(text: str, tz) -> datetime:
    try:
        return datetime.fromisoformat(text).replace(tzinfo=tz).astimezone(UTC)
    except ValueError:
        raise ConfigError(f"{text!r} is not a date. Use 2026-12-18 or 2026-12-18T17:00.") from None


def replay(cfg: Config, a) -> int:
    since, until = _local(a.since, cfg.tz), _local(a.until, cfg.tz)
    out = cfg.data / "replay" / f"{since:%Y%m%dT%H%MZ}_{until:%Y%m%dT%H%MZ}"
    shutil.rmtree(out, ignore_errors=True)      # only ever this replay's own earlier output
    out.mkdir(parents=True)
    e = Engine(cfg.data, out, load_lines(cfg.root), cfg.tz, _say)
    done = e.catch_up(since, until)
    if not done:
        print("No polls in that period.")
        return 1
    for day in sorted(e.days):
        e.summarise(day, datetime.fromisoformat(e.now), False)
    e.save()
    _say(f"Replayed {done} polls into {out.relative_to(cfg.root)}")
    _report(e)
    return 0


def show(cfg: Config, a) -> int:
    e = _engine(cfg, _say)
    lock = _lock(cfg)
    e.load()
    if lock:        # nothing else is processing, so catch up first
        with lock:
            e.trim()
            e.catch_up()
            e.save()
    if not e.now:
        print("No data yet. Run ./tripsignal run first.")
        return 1
    return print_station(e, " ".join(a.station), a.minutes, datetime.now(UTC), cfg.tz)


def print_station(e: Engine, query: str, minutes: int, now: datetime, tz) -> int:
    q = query.lower().removesuffix(" station").strip()
    names = {s["station"] for d in e.trips.values() for s in d["stops"]}
    names |= {n for d in e.alerts.values() for n in d["stations"]}
    found = sorted({n for n in names if n.lower() == q} or {n for n in names if q in n.lower()})
    if len(found) != 1:
        print(f"Which station? {', '.join(found[:12])}" if found else f"No station matches {query!r}.")
        return 1
    name = found[0]
    clock = lambda t: f"{datetime.fromisoformat(t).astimezone(tz):%H:%M}"  # noqa: E731
    age = (now - datetime.fromisoformat(e.now)).total_seconds()
    print(f"{name}, {now.astimezone(tz):%a %d %b %H:%M}. Latest data is {age:.0f} seconds old.")
    if age > 300:
        print("WARNING: live data is more than 5 minutes old, so treat the status below as unknown.")

    start, end, rows = iso(now - timedelta(minutes=1)), iso(now + timedelta(minutes=minutes)), []
    for d in e.trips.values():
        for s in d["stops"]:
            when = s["depart_expected"] or s["depart_due"]
            if s["station"] == name and when and start <= when <= end:
                rows.append((when, d, s))
    print(f"\nDepartures in the next {minutes} minutes")
    for when, d, s in sorted(rows, key=lambda r: (r[0], r[1]["_id"])):
        late = round((s["delay_seconds"] or 0) / 60)
        state = ("CANCELLED" if d["status"] == "cancelled" else "does not stop" if s["skipped"]
                 else "no live data" if s["depart_expected"] is None
                 else f"{late} min late" if late > 0 else f"{-late} min early" if late < 0 else "on time")
        if d["planned_destination"]:
            state += f", ends early (normally {d['planned_destination']})"
        if d["status"] == "added":
            state += ", extra service"
        due = clock(s["depart_due"]) if s["depart_due"] else "  -  "
        print(f"  {due}  {clock(when)}  {d['line']:<3} {s['sign'] or d['destination'] or '?':<36.36} "
              f"{'P' + s['platform'] if s['platform'] else '':<4} {state}")
    if not rows:
        print("  None in the live feeds.")

    lines = {d["line"] for d in e.trips.values() for s in d["stops"] if s["station"] == name}
    # Trackwork can already be under way before its alert's official start, so today's alerts go together.
    soon, week = iso(now + timedelta(hours=24)), iso(now + timedelta(days=7))
    near = [d for d in e.alerts.values() if d["in_feed"] and (
        name in d["stations"] if d["stations"] else lines & set(d["lines"]))]


    def current(d: dict) -> bool:
        return in_force(d, iso(now)) or any(p["start"] and iso(now) < p["start"] <= soon for p in d["periods"])
    print(f"\nAlerts for {name} and its lines ({', '.join(sorted(lines)) or 'none seen'})")
    for label, chosen in (("In force or starting within 24 hours", [d for d in near if current(d)]), ("Next 7 days", [
            d for d in near if not current(d) and any(p["start"] and soon < p["start"] < week for p in d["periods"])])):
        print(f"  {label}: {len(chosen)}")
        for d in sorted(chosen, key=lambda d: (d["periods"][0]["start"] or "" if d["periods"] else "", d["_id"])):
            print(f"    [{', '.join(d['lines'])}] {d['title']}")
    return 0


def trace(cfg: Config, a) -> int:
    """Say what the newest raw feeds hold for a train, and what processing does with it."""
    tables = Timetables(cfg.data, load_lines(cfg.root), _say)
    for wanted in a.trips:
        found = 0
        for mode in TIMETABLE:
            files = sorted((cfg.data / "raw" / f"{mode}-trip-updates").glob("*/*.pb.gz"), key=lambda p: p.name)
            if not files:
                continue
            tt = tables.at(TIMETABLE[mode], files[-1].name.split(".")[0])
            for raw in decode.entities(gzip.decompress(files[-1].read_bytes()))[1].values():
                u = decode.trip_update(raw)
                if not u or not (u.trip_id == wanted or u.trip_id.split(".")[0] == wanted.split(".")[0]):
                    continue
                found += 1
                route, known = tt.routes.get(u.route_id), tt.trip(u.trip_id)
                if not route:
                    result = "dropped: route is not in the timetable"
                elif not route.covered:
                    result = f"dropped: {route.name} ({route.operator}) is not covered"
                elif known and all(c.passing for c in known[2]):
                    result = "dropped: never stops for passengers"
                else:
                    result = "kept"
                print(f"{u.trip_id}  {result}\n    route {u.route_id!r}, relationship {u.relationship}, "
                      f"{len(u.stops)} live stops, {'in' if known else 'not in'} the timetable, seen {files[-1].name}")
                if u.stops:
                    print(f"    next: {', '.join(tt.station_name(s.stop_id) for s in u.stops[:5])}")
        if not found:
            print(f"{wanted}  not in the newest live feeds")
    return 0
