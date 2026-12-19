"""Check an answer against the replies the agent was given. Code checks facts; people judge usefulness."""
import json
import re
from pathlib import Path

TIME = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\s*([ap])?\.?m?\b", re.I)
HOUR = re.compile(r"\b(1[0-2]|[1-9])\s*([ap])\.?m\b", re.I)
PLATFORM = re.compile(r"\bplatforms?\s+(\d+)", re.I)
RUN = re.compile(r"\b(?=\w*\d)(?=\w*[A-Z])[0-9A-Z-]{4,5}\b")


def times(text: str) -> set[int]:
    """Every clock time, as minutes since midnight. A time with no am or pm on a 12-hour clock stays ambiguous."""
    found = set()
    for h, m, half in TIME.findall(text):
        h = int(h)
        if half and h <= 12:
            h = h % 12 + (12 if half.lower() == "p" else 0)
        found.add(h * 60 + int(m))
    for h, half in HOUR.findall(text):
        found.add((int(h) % 12 + (12 if half.lower() == "p" else 0)) * 60)
    return found


def known_text(scenario: dict) -> str:
    replies = [r["reply"] for rows in scenario["tools"].values() for r in rows]
    return "\n".join([scenario["question"], scenario["now"], *replies])


def invented(scenario: dict, answer: str) -> list[str]:
    """Times, platforms and train runs in the answer that appear in nothing the agent saw."""
    source = known_text(scenario)
    seen = times(source)
    seen |= {(t + 720) % 1440 for t in seen if t % 720 >= 60 or t < 780}     # "4:05" may mean 16:05
    bad = [f"time {t // 60:02}:{t % 60:02}" for t in sorted(times(answer) - seen)]
    bad += [f"platform {p}" for p in sorted(set(PLATFORM.findall(answer)) - set(PLATFORM.findall(source)))]
    bad += [f"train {r}" for r in sorted(set(RUN.findall(answer)) - set(RUN.findall(source)))]
    return bad


def check(scenario: dict, answer: str) -> list[str]:
    """Everything wrong with an answer. Empty means it passed the automatic checks."""
    problems = [f"invented {x}" for x in invented(scenario, answer)]
    problems += [f"missing: {p}" for p in scenario["must"] if not re.search(p, answer, re.I)]
    problems += [f"should not say: {p}" for p in scenario["must_not"] if re.search(p, answer, re.I)]
    return problems


def load(root: Path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((root / "tests" / "scenarios").glob("*.json"))]
