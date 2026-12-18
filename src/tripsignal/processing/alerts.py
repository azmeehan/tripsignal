"""Turn alerts into clean documents, merged across the two alert feeds."""
from datetime import UTC, datetime

from .decode import Alert
from .timetable import Lines, Timetable
from .trips import iso


def line_of(route_id: str, tables: list[Timetable], lines: Lines) -> tuple[str | None, bool]:
    """(line, covered) for a route code, or (None, False) when it cannot be mapped."""
    for tt in tables:
        r = tt.routes.get(route_id)
        if r:
            return r.line, r.covered
    for prefix, line in lines.prefixes.items():
        if route_id.startswith(prefix):
            covered = any(r.line == line and r.covered for tt in tables for r in tt.routes.values())
            return line, covered
    return None, False


def build(a: Alert, tables: list[Timetable], lines: Lines) -> tuple[dict | None, set[str]]:
    """(document, unmapped route codes). No document when the alert is only about lines we do not cover."""
    covered, other, unmapped = set(), set(), set()
    for route_id in a.routes:
        line, ok = line_of(route_id, tables, lines)
        if line is None:
            unmapped.add(route_id)
        else:
            (covered if ok else other).add(line)
    if not covered and other and not unmapped:
        return None, unmapped
    stations = {}
    for stop_id in a.stops:
        tt = next((t for t in tables if stop_id in t.stops), None)
        if tt:
            stations[tt.station(stop_id)] = tt.station_name(stop_id)
    when = [{"start": iso(datetime.fromtimestamp(s, UTC)) if s else None,
             "end": iso(datetime.fromtimestamp(e, UTC)) if e else None} for s, e in a.periods]
    return {
        "_id": a.id, "title": a.title, "text": a.text, "url": a.url, "periods": when,
        "lines": sorted(covered), "other_lines": sorted(other),
        "station_ids": sorted(stations), "stations": sorted(set(stations.values()))}, unmapped


def in_force(doc: dict, at: str) -> bool:
    return doc["in_feed"] and (not doc["periods"] or any(
        (not p["start"] or p["start"] <= at) and (not p["end"] or at < p["end"]) for p in doc["periods"]))
