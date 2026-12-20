"""Work through the poll log in order, producing clean documents.

The collector's log drives everything, so a replay sees exactly what happened, in the same order.
"""
import gzip
import json
import os
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from tripsignal.collector.store import write_atomic

from . import alerts, decode, trips
from .timetable import Lines, Timetables

TIMETABLE = {"trains": "trains-timetable", "metro": "metro-timetable"}
OUTPUT_VERSION = 5      # change when clean documents change shape, so they are rebuilt
KEEP_HOURS = 6      # how long finished trips stay in memory


class Engine:
    def __init__(self, data: Path, out: Path, lines: Lines, tz, say=lambda text: None):
        self.data, self.out, self.lines, self.tz, self.say = data, out, lines, tz, say
        self.tables = Timetables(data, lines, say)
        self.position = ["", 0]                     # log file name, byte offset
        self.trips: dict[str, dict] = {}            # last written document per trip
        self.alerts: dict[str, dict] = {}           # last written document per alert
        self.seen: dict[str, dict] = {}             # alerts now in each feed
        self.first_seen: dict[str, str] = {}
        self.days: dict[str, dict] = {}             # service date -> line -> trip -> facts
        self.loaded: dict[str, str] = {}            # timetable last exported, per feed
        self.unmapped: set[str] = set()
        self.counts: dict[str, int] = {}
        self.bytes: dict[str, int] = {}
        self.now: str | None = None
        self._raw: dict[str, dict] = {}             # entity -> (raw bytes, class); not saved
        self._raw_table: dict[str, str] = {}
        self._files: dict[Path, object] = {}

    # --- output and saved state ---

    def write(self, index: str, doc: dict, at: datetime) -> None:
        path = self.out / index / f"{at:%Y-%m-%d}.ndjson"
        f = self._files.get(path)
        if f is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            f = self._files[path] = open(path, "ab")
        line = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        f.write(line)
        self.counts[index] = self.counts.get(index, 0) + 1
        self.bytes[index] = self.bytes.get(index, 0) + len(line)

    STATE = ("position", "trips", "alerts", "seen", "first_seen", "days", "loaded", "counts", "bytes", "now")

    def save(self) -> None:
        for f in self._files.values():
            f.flush()
        sizes = {str(p.relative_to(self.out)): p.stat().st_size for p in self.out.glob("*/*.ndjson")}
        for f in self._files.values():
            f.close()
        self._files.clear()
        state = {k: getattr(self, k) for k in self.STATE} | {"sizes": sizes, "unmapped": sorted(self.unmapped),
            "version": OUTPUT_VERSION}
        write_atomic(self.out / "state.json", json.dumps(state, ensure_ascii=False).encode())

    def load(self) -> bool:
        try:
            state = json.loads((self.out / "state.json").read_bytes())
        except FileNotFoundError:
            return False
        if state.get("version") != OUTPUT_VERSION:
            self.say("The clean data format has changed, so it will be rebuilt from the raw files.")
            return False
        for k in self.STATE:
            setattr(self, k, state[k])
        self.unmapped = set(state["unmapped"])
        self.sizes = state["sizes"]
        return True

    def trim(self) -> None:
        """After a crash, cut back anything written since the last save. It will be produced again."""
        for path in self.out.glob("*/*.ndjson"):
            size = getattr(self, "sizes", {}).get(str(path.relative_to(self.out)), 0)
            if path.stat().st_size > size:
                os.truncate(path, size)

    # --- reading the log ---

    def catch_up(self, since: datetime | None = None, until: datetime | None = None, stop=lambda: False,
                 save_every: int = 400) -> int:
        """Handle every complete log line not yet handled. Returns the number of polls."""
        done = 0
        for path in sorted((self.data / "log").glob("*.jsonl")):
            if path.name < self.position[0]:
                continue
            offset = self.position[1] if path.name == self.position[0] else 0
            with open(path, "rb") as f:
                f.seek(offset)
                for line in f:
                    if stop() or not line.endswith(b"\n"):
                        break
                    offset += len(line)
                    self.position = [path.name, offset]
                    try:
                        rec = json.loads(line)
                        at = datetime.fromisoformat(rec["at"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    if (since and at < since) or (until and at >= until):
                        continue
                    self.poll(rec, at)
                    done += 1
                    if save_every and done % save_every == 0:
                        self.save()
                        self.say(f"{done} polls done, up to {at.astimezone(self.tz):%d %b %H:%M}")
        return done

    def poll(self, rec: dict, at: datetime) -> None:
        feed, info, outcome = rec["feed"], {}, "ok" if rec["ok"] else "failed"
        self.now = trips.iso(at)
        mode, _, kind = feed.partition("-")
        if rec["ok"] and rec.get("saved") and mode in TIMETABLE:
            try:
                if kind == "timetable":
                    info = self.timetable(mode, at)
                else:
                    body = gzip.decompress((self.data / rec["saved"]).read_bytes())
                    info = (self.trip_feed if kind == "trip-updates" else self.alert_feed)(mode, body, at)
            except (OSError, EOFError, ValueError, KeyError, IndexError) as e:
                outcome = "unreadable"
                self.say(f"{feed} at {rec['at']}: {type(e).__name__}, skipped")
        ts = rec.get("feed_timestamp")
        self.write("transport-feed-status", {
            "_id": f"{feed}_{rec['at']}", "feed": feed, "checked_at": self.now, "outcome": outcome,
            "feed_time": trips.iso(datetime.fromtimestamp(ts, UTC)) if ts else None,
            "error": rec.get("error"), **info}, at)
        self.finish_days(at)

    def _table(self, mode: str, at: datetime, back: int = 0):
        stamp = f"{at.astimezone(UTC):%Y%m%dT%H%M%S}{at.microsecond // 1000:03d}Z"
        return self.tables.at(TIMETABLE[mode], stamp, back)

    def _tables(self, at: datetime) -> list:
        return [t for t in (self._table(m, at) for m in TIMETABLE) if t]

    # --- one feed at a time ---

    def timetable(self, mode: str, at: datetime) -> dict:
        """Export stations and lines when a new bundle arrives."""
        tt = self._table(mode, at)
        if self.loaded.get(mode) == tt.path.name:
            return {}
        self.loaded[mode] = tt.path.name
        used = {}
        for stop, line in tt.db.execute("""SELECT DISTINCT c.stop, r.line FROM calls c JOIN trips t ON t.id=c.trip
                                           JOIN routes r ON r.id=t.route WHERE c.boards OR c.alights"""):
            station = used.setdefault(tt.station(stop), (set(), set()))
            station[0].add(line)
            if tt.platform(stop):
                station[1].add(tt.platform(stop))
        for sid in sorted(used):
            s = tt.stops.get(sid)
            if s:
                self.write("transport-stops", {
                    "_id": f"{mode}_{sid}", "station_id": sid, "station": tt.station_name(sid), "mode": mode,
                    "location": {"lat": s[1], "lon": s[2]}, "lines": sorted(used[sid][0]),
                    "platforms": sorted(used[sid][1], key=lambda p: (len(p), p))}, at)
        groups = {}
        for r in tt.routes.values():
            if not r.id.startswith(self.lines.non_passenger):
                groups.setdefault(r.line, []).append(r)
        for line, rs in sorted(groups.items()):
            self.write("transport-routes", {
                "_id": line, "line": line, "name": self.lines.names.get(line, rs[0].name), "mode": mode,
                "operator": rs[0].operator, "covered": rs[0].covered, "routes": sorted({r.name for r in rs})}, at)
        return {"stations": len(used), "lines": len(groups)}

    def trip_feed(self, mode: str, body: bytes, at: datetime) -> dict:
        tt = self._table(mode, at)
        if tt is None:
            raise ValueError("no timetable yet")
        self.timetable(mode, at)        # a replay may start after the bundle was fetched
        ts, entities = decode.entities(body)
        feed_at = datetime.fromtimestamp(ts, UTC)
        old = self._raw.get(mode, {}) if self._raw_table.get(mode) == tt.path.name else {}
        now, tally = {}, {"live": 0, "added": 0, "cancelled": 0, "no_live_data": 0}
        skipped = unknown = unmatched = writes = 0
        for eid, raw in entities.items():
            was = old.get(eid)
            if was and was[0] == raw:       # most records do not change between polls
                now[eid] = was
            else:
                now[eid] = raw, self.trip(mode, raw, feed_at, tt, at)
            result = now[eid][1]
            if not result:
                skipped += 1
                unknown += result is False
                continue
            tally[result[0]] += 1
            unmatched += result[1]
            writes += result[2] and now[eid] is not was
        self._raw[mode], self._raw_table[mode] = now, tt.path.name
        return {"trips": sum(tally.values()), **tally, "unmatched": unmatched, "not_covered": skipped,
                "unknown_routes": unknown, "written": writes}

    def trip(self, mode, raw, feed_at, tt, at):
        """(status, unmatched, written) or None when not covered, False when its route is unknown."""
        u = decode.trip_update(raw)
        if not u:
            return False
        if not tt.trip(u.trip_id):
            # When a new timetable arrives, the live feed can go on sending trips from the one before it
            # for hours. Trip IDs include the timetable version, so a match there is the same trip.
            older = self._table(mode, at, back=1)
            if older and older.trip(u.trip_id):
                tt = older
        route = tt.routes.get(u.route_id)
        if not route:
            return False
        if not route.covered:
            return None
        known = tt.trip(u.trip_id)
        if known and all(c.passing for c in known[2]):
            self.withdraw(u.trip_id, at)
            return None         # never stops for passengers
        doc = trips.build(mode, u, feed_at, tt, self.tz)
        if not doc["in_timetable"] and not any(s["arrive_expected"] or s["depart_expected"] for s in doc["stops"]):
            return doc["status"], doc["status"] != "added", False       # no times at all, so nothing to tell anyone yet
        old = self.trips.get(doc["_id"])
        # Once a trip finishes, its detail disappears. Keep what we last knew.
        if old and doc["status"] == "no_live_data" and old["status"] != "no_live_data":
            return old["status"], not doc["in_timetable"], False
        if at >= self._day_end(doc["service_date"]):
            return doc["status"], False, False      # yesterday's trip, already summarised
        line = self.days.setdefault(doc["service_date"], {}).setdefault(doc["line"], {})
        if old is None and doc["trip_id"] in line:
            return doc["status"], False, False      # finished hours ago and dropped from memory
        facts = line.setdefault(doc["trip_id"], [False, 0, False])      # cancelled, worst delay, ever live
        facts[0] = doc["status"] == "cancelled"
        facts[1] = max(facts[1], doc["max_delay_seconds"] or 0)
        facts[2] = facts[2] or doc["status"] in ("live", "added")
        write = trips.changed(old, doc)
        if write:
            self.trips[doc["_id"]] = doc
            # Leave out empty values. Elastic charges by the size of what it receives.
            self.write("transport-trips", {**doc, "stops": [
                {k: v for k, v in s.items() if v is not None and v is not False} for s in doc["stops"]]}, at)
        # An added trip is not expected to be in the timetable.
        return doc["status"], not doc["in_timetable"] and doc["status"] != "added", write

    def withdraw(self, trip_id: str, at: datetime) -> None:
        """A newer timetable shows that a train we stored takes no passengers."""
        for key in [k for k, d in self.trips.items() if d["trip_id"] == trip_id]:
            old = self.trips.pop(key)
            self.days.get(old["service_date"], {}).get(old["line"], {}).pop(trip_id, None)
            self.write("transport-trips", {**old, "status": "withdrawn", "stops": []}, at)

    def alert_feed(self, mode: str, body: bytes, at: datetime) -> dict:
        tables, (_, entities) = self._tables(at), decode.entities(body)
        current, dropped, now = {}, 0, trips.iso(at)
        for raw in entities.values():
            a = decode.alert(raw)
            if not a:
                continue
            doc, unmapped = alerts.build(a, tables, self.lines)
            for code in sorted(unmapped - self.unmapped):
                self.say(f"Alert route code {code!r} has no line. Add it to config/lines.toml")
            self.unmapped |= unmapped
            if doc:
                current[a.id] = doc
            else:
                dropped += 1
        self.seen[mode] = current
        merged = {}
        for m in ("metro", "trains"):       # the same alert can be in both; trains wins
            merged.update(self.seen.get(m, {}))
        writes = 0
        for aid, doc in merged.items():
            old = self.alerts.get(aid)
            first = self.first_seen.setdefault(aid, now)
            if not old or not old["in_feed"] or any(old[k] != v for k, v in doc.items()):
                self.alerts[aid] = {**doc, "first_seen": first, "last_seen": now, "in_feed": True}
                self.write("transport-alerts", self.alerts[aid], at)
                writes += 1
        for aid, old in self.alerts.items():
            if old["in_feed"] and aid not in merged:
                old.update(in_feed=False, last_seen=now)
                self.write("transport-alerts", old, at)
                writes += 1
        live = sum(alerts.in_force(self.alerts[a], now) for a in current)
        return {"alerts": len(current), "in_force": live, "not_covered": dropped, "written": writes}

    # --- end of day ---

    def _day_end(self, day: str) -> datetime:
        """5 am the next morning, when the last trains of a service day have finished."""
        return datetime.combine(datetime.fromisoformat(day).date() + timedelta(days=1), time(5), self.tz)

    def finish_days(self, at: datetime) -> None:
        for day in sorted(self.days):
            if at >= self._day_end(day):
                self.summarise(day, at, True)
                del self.days[day]
        if len(self.trips) > 500 and at.second < 30 and at.minute % 10 == 0:
            cut = trips.iso(at - timedelta(hours=KEEP_HOURS))
            self.trips = {k: d for k, d in self.trips.items() if _ends(d) >= cut}

    def summarise(self, day: str, at: datetime, complete: bool) -> None:
        for line, seen in sorted(self.days[day].items()):
            ran = [f for f in seen.values() if f[2] and not f[0]]
            late = sum(f[1] >= trips.LATE for f in ran)
            self.write("transport-line-days", {
                "_id": f"{day}_{line}", "service_date": day, "line": line, "trips_seen": len(seen),
                "cancelled": sum(f[0] for f in seen.values()), "with_live_data": len(ran),
                "late_5_min": late, "late_share": round(late / len(ran), 4) if ran else None,
                "complete": complete}, at)


def _ends(doc: dict) -> str:
    last = doc["stops"][-1] if doc["stops"] else {}
    return last.get("arrive_expected") or last.get("arrive_due") or doc["feed_time"]
