"""A small local timetable built from each GTFS bundle."""
import csv
import io
import os
import sqlite3
import tomllib
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path

VERSION = 2       # change when the local database layout changes
EMPTY = "Empty Train"     # the timetable's label for a train that ends by running without passengers
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass(frozen=True)
class Lines:
    covered_operators: frozenset[str]
    non_passenger: tuple[str, ...]
    names: dict[str, str]
    prefixes: dict[str, str]


def load_lines(root: Path) -> Lines:
    raw = tomllib.loads((root / "config" / "lines.toml").read_text())
    return Lines(frozenset(raw["covered_operators"]), tuple(raw["non_passenger_prefixes"]),
                 raw["lines"], raw["route_prefixes"])


@dataclass(frozen=True)
class Route:
    id: str
    line: str
    name: str
    operator: str
    covered: bool


@dataclass(frozen=True)
class Call:
    stop_id: str
    arr: int
    dep: int
    boards: bool       # passengers can get on
    alights: bool      # passengers can get off
    sign: str          # destination shown at this stop

    @property
    def passing(self) -> bool:
        return not self.boards and not self.alights


def service_time(day: date, seconds: int, tz) -> datetime:
    """GTFS times count from noon minus 12 hours, which keeps them right on clock-change days."""
    noon = datetime.combine(day, time(12), tz).astimezone(UTC)
    return noon + timedelta(seconds=seconds - 43200)


def _seconds(t: str) -> int:
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + int(s)


def build(bundle: Path, out: Path, lines: Lines) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("""
        PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
        CREATE TABLE routes(id TEXT PRIMARY KEY, line TEXT, name TEXT, operator TEXT, covered INT);
        CREATE TABLE stops(id TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL, parent TEXT);
        CREATE TABLE trips(id TEXT PRIMARY KEY, route TEXT, service TEXT, headsign TEXT) WITHOUT ROWID;
        CREATE TABLE calls(trip TEXT, seq INT, stop TEXT, arr INT, dep INT, boards INT, alights INT, sign TEXT,
                           PRIMARY KEY(trip, seq)) WITHOUT ROWID;
        CREATE TABLE services(id TEXT PRIMARY KEY, first TEXT, last TEXT, days TEXT);
        CREATE TABLE exceptions(id TEXT, day TEXT, added INT, PRIMARY KEY(id, day));
    """)
    with zipfile.ZipFile(bundle) as z:
        def rows(name):
            if name not in z.namelist():
                return
            with z.open(name) as f:
                yield from csv.DictReader(io.TextIOWrapper(f, "utf-8-sig", newline=""))

        covered = set()
        for r in rows("routes.txt"):
            ok = r["agency_id"] in lines.covered_operators and not r["route_id"].startswith(lines.non_passenger)
            if ok:
                covered.add(r["route_id"])
            db.execute("INSERT INTO routes VALUES(?,?,?,?,?)", (
                r["route_id"], r["route_short_name"], r["route_long_name"], r["agency_id"], ok))
        db.executemany("INSERT INTO stops VALUES(?,?,?,?,?)", (
            (s["stop_id"], s["stop_name"], float(s["stop_lat"]), float(s["stop_lon"]),
             s.get("parent_station") or s["stop_id"]) for s in rows("stops.txt")))
        db.executemany("INSERT INTO services VALUES(?,?,?,?)", (
            (c["service_id"], c["start_date"], c["end_date"], "".join(c[d] for d in DAYS))
            for c in rows("calendar.txt")))
        db.executemany("INSERT OR REPLACE INTO exceptions VALUES(?,?,?)", (
            (c["service_id"], c["date"], c["exception_type"] == "1") for c in rows("calendar_dates.txt")))
        kept = set()
        for t in rows("trips.txt"):
            if t["route_id"] in covered:
                kept.add(t["trip_id"])
                db.execute("INSERT INTO trips VALUES(?,?,?,?)", (
                    t["trip_id"], t["route_id"], t["service_id"], t["trip_headsign"]))
        db.executemany("INSERT INTO calls VALUES(?,?,?,?,?,?,?,?)", (
            (s["trip_id"], int(s["stop_sequence"]), s["stop_id"], _seconds(s["arrival_time"]),
             _seconds(s["departure_time"]), s.get("pickup_type") != "1", s.get("drop_off_type") != "1",
             s.get("stop_headsign") or "")
            for s in rows("stop_times.txt") if s["trip_id"] in kept and s["arrival_time"]))
    db.execute(f"PRAGMA user_version={VERSION}")
    db.commit()
    db.close()
    os.replace(tmp, out)


class Timetable:
    def __init__(self, path: Path):
        self.path = path
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.routes = {r[0]: Route(*r[:4], bool(r[4])) for r in self.db.execute("SELECT * FROM routes")}
        self.stops = {s[0]: s[1:] for s in self.db.execute("SELECT * FROM stops")}
        self.services = {s[0]: s[1:] for s in self.db.execute("SELECT * FROM services")}
        self.exceptions = {(e[0], e[1]): e[2] for e in self.db.execute("SELECT * FROM exceptions")}
        self.trip = lru_cache(4096)(self._trip)

    def station(self, stop_id: str) -> str:
        s = self.stops.get(stop_id)
        return s[3] if s else stop_id

    def station_name(self, stop_id: str) -> str:
        s = self.stops.get(self.station(stop_id)) or self.stops.get(stop_id)
        return s[0].removesuffix(" Station") if s else stop_id

    def platform(self, stop_id: str) -> str | None:
        _, sep, number = self.stops.get(stop_id, ("",))[0].rpartition(" Platform ")
        return number if sep else None

    def _trip(self, trip_id: str) -> tuple[str, str, tuple[Call, ...]] | None:
        """(service, destination, calls)"""
        t = self.db.execute("SELECT service, headsign FROM trips WHERE id=?", (trip_id,)).fetchone()
        if not t:
            return None
        calls = self.db.execute("SELECT stop, arr, dep, boards, alights, sign FROM calls WHERE trip=? ORDER BY seq", (trip_id,))
        return t[0], t[1], tuple(Call(a, b, c, bool(d), bool(e), f) for a, b, c, d, e, f in calls)

    def runs_on(self, service: str, day: date) -> bool:
        key = day.strftime("%Y%m%d")
        if (service, key) in self.exceptions:
            return bool(self.exceptions[service, key])
        s = self.services.get(service)
        return bool(s) and s[0] <= key <= s[1] and s[2][day.weekday()] == "1"

    def service_day(self, service: str, calls: tuple[Call, ...], at: datetime, tz) -> date | None:
        """The running day whose trip is closest to this moment. After midnight that can be yesterday."""
        today, best = at.astimezone(tz).date(), None
        for offset in (0, -1, 1):
            day = today + timedelta(days=offset)
            if calls and self.runs_on(service, day):
                start, end = service_time(day, calls[0].dep, tz), service_time(day, calls[-1].arr, tz)
                away = max((start - at).total_seconds(), (at - end).total_seconds(), 0)
                if best is None or away < best[0]:
                    best = away, day
        return best[1] if best else None


class Timetables:
    """Pick the bundle that was current at a given moment, building it the first time."""

    def __init__(self, data: Path, lines: Lines, say=lambda text: None):
        self.data, self.lines, self.say = data, lines, say
        self.open: dict[Path, Timetable] = {}

    def at(self, feed: str, stamp: str, back: int = 0) -> Timetable | None:
        """The bundle current at `stamp`, or with back=1 the one before it."""
        bundles = sorted((self.data / "raw" / feed).glob("*/*.zip"), key=lambda p: p.name)
        # The first polls can arrive just before the first bundle has finished downloading.
        current = max(0, sum(b.stem <= stamp for b in bundles) - 1)
        if not bundles or current - back < 0:
            return None
        bundle = bundles[current - back]
        path = self.data / "timetable" / f"{feed}-{bundle.stem}-v{VERSION}.sqlite"
        if path not in self.open:
            if not path.exists():
                self.say(f"Preparing {feed} from {bundle.stem}")
                build(bundle, path, self.lines)
                for old in path.parent.glob(f"{feed}-*.sqlite"):      # lookup files from an earlier version
                    if not old.stem.endswith(f"-v{VERSION}"):
                        old.unlink()
            self.open[path] = Timetable(path)
        return self.open[path]
