"""Turn clean documents into the shape stored in Elastic, and check them against the mappings."""
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

INDICES = ("transport-routes", "transport-stops", "transport-alerts", "transport-line-days",
           "transport-trips", "transport-feed-status")


GUIDE = "transport-guide"     # written from elastic/guide/, not from the feeds


def mappings(root: Path) -> dict[str, dict]:
    return {n: json.loads((root / "elastic" / "indices" / f"{n}.json").read_text()) for n in (*INDICES, GUIDE)}


def queries(root: Path) -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text()) for p in sorted((root / "elastic" / "queries").glob("*.json"))}


def shape(index: str, doc: dict) -> list[tuple[str, dict]]:
    """[(ID, document)] as stored. Empty values are left out."""
    key = doc["_id"]
    doc = {k: v for k, v in doc.items() if k != "_id"}
    if index == "transport-trips":
        stops = doc["stops"]
        doc["run"] = doc["trip_id"].split(".")[0]
        doc["stations"] = list(dict.fromkeys(s["station"] for s in stops if not s.get("skipped")))
        doc["skipped_stations"] = list(dict.fromkeys(s["station"] for s in stops if s.get("skipped")))
        doc["station_ids"] = list(dict.fromkeys(s["station_id"] for s in stops if not s.get("skipped")))
        if stops:
            doc["origin"] = stops[0]["station"]
            doc["depart_due"] = stops[0].get("depart_due") or stops[0].get("arrive_due")
            doc["arrive_due"] = stops[-1].get("arrive_due")
            doc["departs"] = sydney(doc["depart_due"])
    elif index == "transport-alerts":
        # One document per period, so "in force now" can be asked in a simple query.
        doc["alert_id"] = key
        periods = doc.pop("periods") or [{"start": None, "end": None}]
        return [(f"{key}_{i}", _tidy({**doc, "period": i, "starts": p["start"], "ends": p["end"],
                                   "from_time": sydney(p["start"]), "until_time": sydney(p["end"])}))
                for i, p in enumerate(periods)]
    return [(key, _tidy(doc))]


def sydney(when: str | None) -> str | None:
    """The time as people here would say it. Elastic returns dates in UTC, which an agent could repeat by mistake."""
    return f"{datetime.fromisoformat(when).astimezone(ZoneInfo('Australia/Sydney')):%a %d %b %Y %H:%M}" if when else None


def _tidy(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if v not in (None, [], "")}


def _date(v) -> bool:
    try:
        return isinstance(v, str) and bool(datetime.fromisoformat(v))
    except ValueError:
        return False


_number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
CHECKS = {
    "keyword": lambda v: isinstance(v, str) and len(v.encode()) <= 32766, "text": lambda v: isinstance(v, str),
    "date": _date, "boolean": lambda v: isinstance(v, bool), "float": _number,
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool) and abs(v) < 2**31,
    "geo_point": lambda v: isinstance(v, dict) and set(v) == {"lat", "lon"} and abs(v["lat"]) <= 90 and abs(v["lon"]) <= 180}


def problems(mapping: dict, doc: dict) -> list[str]:
    """What Elastic would reject. A local check, so mistakes show up before the trial."""
    found, fields = [], mapping["mappings"]["properties"]
    for name, value in doc.items():
        kind = fields.get(name)
        if kind is None:
            found.append(f"{name}: not in the mapping")
        elif kind.get("enabled", True):
            for v in value if isinstance(value, list) else [value]:
                if not CHECKS[kind["type"]](v):
                    found.append(f"{name}: {str(v)[:60]!r} is not a valid {kind['type']}")
                    break
    return found
