"""Write the network guide: short, reviewable documents built from the timetable. No AI is used."""
import sys
from collections import Counter, defaultdict
from pathlib import Path

from tripsignal.collector.config import Config
from tripsignal.processing.engine import TIMETABLE
from tripsignal.processing.timetable import EMPTY, Timetables, load_lines

MIN_SHARE = 0.03        # ignore stations and patterns seen on fewer trips than this
MAX_PATTERNS = 6


def line_facts(tables: list) -> dict[str, dict]:
    """For each covered line: how often each run of stations is used, and who else calls there."""
    facts = defaultdict(lambda: {"patterns": Counter(), "trips": 0, "stations": Counter()})
    for tt in tables:
        for tid, route in tt.db.execute("SELECT id, route FROM trips"):
            r = tt.routes[route]
            calls = [c for c in tt.trip(tid)[2] if not c.passing]
            if len(calls) < 2:
                continue
            names = tuple(dict.fromkeys(tt.station_name(c.stop_id) for c in calls))
            f = facts[r.line]
            f["trips"] += 1
            f["patterns"][names] += 1
            f["stations"].update(set(names))
        tt.trip.cache_clear()
    return dict(sorted(facts.items()))


def document(line: str, name: str, f: dict, facts: dict, usual: dict[str, set]) -> str:
    ends, example = Counter(), {}
    for stations, n in f["patterns"].items():
        ends[stations[0], stations[-1]] += n
    for (a, b) in ends:     # describe each pair of ends by its fullest common stopping pattern
        options = [(p, n) for p, n in f["patterns"].items() if (p[0], p[-1]) == (a, b)]
        top = max(n for _, n in options)
        example[a, b] = max((p for p, n in options if n >= top * 0.25), key=len)
    pairs, seen = [], set()
    for (a, b), n in ends.most_common():
        both = n + ends.get((b, a), 0)
        if (b, a) not in seen and both >= f["trips"] * MIN_SHARE:
            seen.add((a, b))
            pairs.append((a, b, both))
    pairs.sort(key=lambda p: -p[2])
    served = sorted(usual[line])
    shared = {s: sorted(x for x in usual if x != line and s in usual[x]) for s in served}
    text = [f"# {line} {name}", "", f"{line} is the {name}.", "", "## Usual services", ""]
    for a, b, _ in pairs[:MAX_PATTERNS]:
        stops = example[a, b]
        text.append(f"- **{a} and {b}:** {', '.join(stops)}.")
    if len(pairs) > MAX_PATTERNS:
        text.append(f"- Other services also run between: {'; '.join(f'{a} and {b}' for a, b, _ in pairs[MAX_PATTERNS:])}.")
    text += ["", "Taken from the published timetable, which includes planned trackwork. Some trains skip stations "
             "shown here. Use live departures to confirm where a train stops.",
             "", "## Stations", "", ", ".join(served) + ".", "", "## Changing to other lines", ""]
    groups = defaultdict(list)
    for s, others in shared.items():
        if others:
            groups[tuple(others)].append(s)
    for others, stations in sorted(groups.items(), key=lambda g: (-len(g[0]), g[0])):
        text.append(f"- {', '.join(others)}: {', '.join(stations)}.")
    if not groups:
        text.append("None.")
    alone = [s for s in served if not shared[s]]
    if alone:
        text += ["", "## Stations served only by this line", "", ", ".join(alone) + "."]
    return "\n".join(text) + "\n"


def write(cfg: Config) -> int:
    lines = load_lines(cfg.root)
    tables = [t for t in (Timetables(cfg.data, lines, print).at(feed, "9") for feed in TIMETABLE.values()) if t]
    if len(tables) < len(TIMETABLE):
        print("Both timetables are needed. Run ./tripsignal run for a minute first.", file=sys.stderr)
        return 1
    facts = line_facts(tables)
    usual = {line: {s for s, n in f["stations"].items() if n >= f["trips"] * MIN_SHARE and s != EMPTY}
             for line, f in facts.items()}
    out = cfg.root / "elastic" / "guide"
    out.mkdir(parents=True, exist_ok=True)
    for line, f in facts.items():
        (out / f"line-{line}.md").write_text(document(line, lines.names.get(line, line), f, facts, usual))
        print(f"  line-{line}.md  {len(usual[line])} stations")
    print(f"Wrote {len(facts)} line guides to elastic/guide/. Review them before loading.")
    return 0


def documents(root: Path) -> list[dict]:
    """Every guide document, ready to store."""
    return [{"_id": p.stem, "title": p.read_text().splitlines()[0].lstrip("# "),
             "kind": "line" if p.stem.startswith("line-") else p.stem,
             "lines": [p.stem[5:]] if p.stem.startswith("line-") else [],
             "text": p.read_text()} for p in sorted((root / "elastic" / "guide").glob("*.md"))]
