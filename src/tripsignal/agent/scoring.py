"""Check an answer against the replies the agent was given. Code checks facts; people judge usefulness."""
import json
import re
from pathlib import Path

TIME = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)\b(?:\s*([ap])\.?m\b)?", re.I)
HOUR = re.compile(r"(?<![:.\d])(1[0-2]|[1-9])\s*([ap])\.?m\b", re.I)
PLATFORM = re.compile(r"\bplatforms?\s+(\d+)", re.I)
RUN = re.compile(r"\b(?=\w*\d)(?=\w*[A-Z])[0-9A-Z-]{4,5}\b")


def clock(text: str) -> list[set[int]]:
    """Each clock time, as the minutes since midnight it could mean. "4:05" could be morning or afternoon."""
    found = []
    for h, m, half in TIME.findall(text):
        h, m = int(h), int(m)
        if half and 1 <= h <= 12:
            found.append({(h % 12 + (12 if half.lower() == "p" else 0)) * 60 + m})
        elif 1 <= h <= 12:
            found.append({h % 12 * 60 + m, (h % 12 + 12) * 60 + m})
        else:
            found.append({h * 60 + m})
    for h, half in HOUR.findall(text):
        found.append({(int(h) % 12 + (12 if half.lower() == "p" else 0)) * 60})
    return found


def exact(text: str) -> set[int]:
    """Times in tool replies, which use a 24-hour clock unless they say am or pm."""
    found = {int(h) * 60 + int(m) for h, m, half in TIME.findall(text) if not half}
    return found | {t for options in clock(text) if len(options) == 1 for t in options}


def asked_hours(question: str) -> set[int]:
    """Hours the person gave without am or pm, as in "by 5"."""
    hours = re.findall(r"\b(?:by|at|before|after|around|until)\s+(1[0-2]|[1-9])\b(?![:.]\d)", question, re.I)
    return {int(h) % 12 * 60 + half for h in hours for half in (0, 720)}


def known_text(scenario: dict) -> str:
    return "\n".join([scenario["now"], *(r["reply"] for rows in scenario["tools"].values() for r in rows)])


def invented(scenario: dict, answer: str) -> list[str]:
    """Times, platforms and train runs in the answer that appear in nothing the agent saw."""
    source, question = known_text(scenario), scenario["question"]
    seen = exact(source) | asked_hours(question) | {t for options in clock(question) for t in options}
    wrong = {min(options) for options in clock(answer) if not options & seen}
    source += "\n" + question
    bad = [f"time {t // 60:02}:{t % 60:02}" for t in sorted(wrong)]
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
