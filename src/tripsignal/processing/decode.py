"""Read the parts of GTFS-realtime that TripSignal uses.

Field numbers follow the public GTFS-realtime definition.
"""
from dataclasses import dataclass

from tripsignal.collector.fetch import _fields

SCHEDULED, ADDED, CANCELED, REPLACEMENT = 0, 1, 3, 5
SKIPPED, NO_DATA = 1, 2


@dataclass(frozen=True)
class StopUpdate:
    stop_id: str
    relationship: int
    arr_delay: int | None
    arr_time: int | None
    dep_delay: int | None
    dep_time: int | None


@dataclass(frozen=True)
class TripUpdate:
    trip_id: str
    route_id: str
    start_date: str
    relationship: int
    stops: tuple[StopUpdate, ...]


@dataclass(frozen=True)
class Alert:
    id: str
    periods: tuple[tuple[int | None, int | None], ...]
    routes: tuple[str, ...]
    stops: tuple[str, ...]
    url: str
    title: str
    text: str


def _message(b: bytes) -> dict[int, list]:
    out: dict[int, list] = {}
    for number, value in _fields(b):
        out.setdefault(number, []).append(value)
    return out


def _text(m: dict, n: int) -> str:
    return m[n][-1].decode("utf-8", "replace") if n in m else ""


def _signed(m: dict, n: int) -> int | None:
    if n not in m:
        return None
    v = m[n][-1]
    return v - (1 << 64) if v >> 63 else v


def _event(m: dict, n: int) -> tuple[int | None, int | None]:
    if n not in m:
        return None, None
    e = _message(m[n][-1])
    return _signed(e, 1), _signed(e, 2) or None


def entities(body: bytes) -> tuple[int, dict[str, bytes]]:
    """(feed timestamp, {entity ID: raw bytes}). Raw bytes make change checks cheap."""
    ts, out = 0, {}
    for number, value in _fields(body):
        if number == 1:
            ts = dict(_fields(value)).get(3, 0)
        elif number == 2:
            out[dict(_fields(value))[1].decode()] = value
    return ts, out


def trip_update(raw: bytes) -> TripUpdate | None:
    entity = _message(raw)
    if 3 not in entity:
        return None
    tu = _message(entity[3][-1])
    trip = _message(tu[1][-1])
    stops = []
    for b in tu.get(2, ()):
        s = _message(b)
        stops.append(StopUpdate(_text(s, 4), s.get(5, [0])[-1], *_event(s, 2), *_event(s, 3)))
    return TripUpdate(_text(trip, 1), _text(trip, 5), _text(trip, 3), trip.get(4, [0])[-1], tuple(stops))


def _translation(m: dict, n: int) -> str:
    """Plain English text. TfNSW also sends an en/html version."""
    if n not in m:
        return ""
    found = {}
    for b in _message(m[n][-1]).get(1, ()):
        t = _message(b)
        found[_text(t, 2)] = _text(t, 1).strip()
    return found.get("en") or next((v for k, v in found.items() if "html" not in k), "")


def alert(raw: bytes) -> Alert | None:
    entity = _message(raw)
    if 5 not in entity:
        return None
    a = _message(entity[5][-1])
    periods = [(_signed(p, 1) or None, _signed(p, 2) or None) for p in map(_message, a.get(1, ()))]
    routes, stops = {}, {}
    for e in map(_message, a.get(5, ())):
        if 2 in e:
            routes[_text(e, 2)] = None
        if 5 in e:
            stops[_text(e, 5)] = None
    return Alert(_text(entity, 1), tuple(periods), tuple(routes), tuple(stops),
                 _translation(a, 8), _translation(a, 10), _translation(a, 11))
