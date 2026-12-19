import re
from pathlib import Path

from tripsignal.agent import guide
from tripsignal.collector.main import main
from tripsignal.processing.timetable import load_lines

ROOT = Path(__file__).parents[2]


def test_every_covered_line_has_a_guide():
    covered = {"T1", "T2", "T3", "T4", "T5", "T6", "T7", "T8", "T9", "M1"}
    docs = {d["_id"]: d for d in guide.documents(ROOT)}
    assert {k[5:] for k in docs if k.startswith("line-")} == covered
    names = load_lines(ROOT).names
    assert all(names[x] in docs[f"line-{x}"]["title"] for x in covered)


def test_places_point_to_real_stations():
    stations = set()
    for p in (ROOT / "elastic/guide").glob("line-*.md"):
        text = re.search(r"## Stations\n\n(.*?)\.\n", p.read_text(), re.S)[1]
        stations |= set(text.split(", "))
    rows = (ROOT / "elastic/guide/places.md").read_text().splitlines()
    named = [x for r in rows if r.startswith("| ") and "Traveller says" not in r
             for x in re.split(r", | or ", r.split("|")[2].strip())]
    assert len(named) > 12 and [n for n in named if n not in stations] == []


def test_guide_describes_lines_and_changes(tmp_path, monkeypatch):
    facts = {"T1": {"trips": 100, "patterns": {("A", "B", "C"): 60, ("C", "B", "A"): 38, ("A", "D"): 2}, "stations": {}},
             "T2": {"trips": 10, "patterns": {("B", "E"): 10}, "stations": {}}}
    text = guide.document("T1", "North", facts["T1"], facts, {"T1": {"A", "B", "C"}, "T2": {"B", "E"}})
    assert "- **A and C:** A, B, C." in text and "- T2: B." in text and "D" not in text.split("## Usual")[1].split("Taken")[0]
    assert "only by this line\n\nA, C." in text


def test_guide_needs_timetables(tmp_path, capsys):
    import shutil
    shutil.copytree(ROOT / "config", tmp_path / "config")
    assert main(["--root", str(tmp_path), "guide"]) == 1
