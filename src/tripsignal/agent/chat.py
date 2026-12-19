"""Commands: ask and test."""
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime

from tripsignal.collector.config import Config
from tripsignal.collector.store import write_atomic
from tripsignal.elastic import cloud
from tripsignal.elastic.http import Client, ElasticError
from tripsignal.elastic.load import _bulk

from . import scoring
from .setup import FROZEN, LIVE, TEST, TEST_CONTEXT

PASS = 17


@dataclass
class Reply:
    text: str
    seconds: float
    conversation: str = ""
    tools: list[tuple[str, dict]] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0


def clients(cfg: Config) -> tuple[Client, Client] | None:
    """(Elasticsearch for saving test replies, Kibana for asking), both with limited keys."""
    record = cloud.Record(cfg.data).read()
    if "agent" not in record:
        print("The agent is not set up yet. Run ./tripsignal up first.")
        return None
    return (Client(record["endpoints"]["elasticsearch"], f"ApiKey {record['loader_key']}"),
            Client(record["endpoints"]["kibana"], f"ApiKey {record['reader_key']}", kibana=True))


def converse(kibana: Client, agent: str, text: str, conversation: str = "") -> Reply:
    start = time.monotonic()
    # Not retried: a repeat would be charged again.
    r = kibana.send("POST", "/api/agent_builder/converse", {"input": text, "agent_id": agent} | (
        {"conversation_id": conversation} if conversation else {}), retry=False, timeout=300)
    answer = (r.get("response") or {}).get("message") or ""
    if not answer.strip():
        raise ElasticError(None, "the agent gave no answer")
    used = r.get("model_usage") or {}
    return Reply(answer.strip(), time.monotonic() - start, r.get("conversation_id", ""),
                 [(s.get("tool_id", "?"), s.get("params") or {}) for s in r.get("steps") or [] if s.get("type") == "tool_call"],
                 used.get("input_tokens") or 0, used.get("output_tokens") or 0)


def _bold(text: str) -> str:
    if not sys.stdout.isatty():
        return text
    parts = text.split("**")
    return text if len(parts) % 2 == 0 else "".join(f"\033[1m{p}\033[0m" if i % 2 else p for i, p in enumerate(parts))


def ask(cfg: Config, a) -> int:
    both = clients(cfg)
    if not both:
        return 1
    last = cfg.data / "elastic" / "conversation"
    before = ""
    if a.more:
        if not last.exists():
            print("There is no earlier question to follow up.")
            return 1
        before = last.read_text()
    reply = converse(both[1], LIVE, " ".join(a.question), before)
    if reply.conversation:
        write_atomic(last, reply.conversation.encode())
    print(f"\n{_bold(reply.text)}\n")
    for name, params in reply.tools:
        print(f"  used {name}" + (f" ({', '.join(str(v) for v in params.values() if v)})" if params else ""))
    print(f"  {reply.seconds:.0f} seconds, {reply.tokens_in + reply.tokens_out:,} tokens")
    return 0


def freeze(es: Client, scenario: dict, size: int) -> None:
    """Replace whatever the test tools return with this question's saved replies."""
    rows = [{"tool": tool, "about": r["key"], "reply": r["reply"]} for tool, found in scenario["tools"].items() for r in found]
    batch = [(str(i), f"{json.dumps({'index': {'_id': str(i)}})}\n{json.dumps({'position': i, **row})}\n".encode())
             for i, row in enumerate(rows)]
    batch += [(str(i), f"{json.dumps({'delete': {'_id': str(i)}})}\n".encode()) for i in range(len(rows), size)]
    _, bad = _bulk(es, FROZEN, batch, True)
    if bad:
        raise ElasticError(None, f"could not save the test replies: {bad[0]}")


def test(cfg: Config, a) -> int:
    both = clients(cfg)
    if not both:
        return 1
    es, kibana = both
    if a.context and not cloud.Record(cfg.data).read()["agent"]["context"]:
        print("Context Engine is not set up, so there is nothing to compare. Run ./tripsignal up to try again.")
        return 1
    scenarios = scoring.load(cfg.root)
    size = max(sum(len(v) for v in s["tools"].values()) for s in scenarios)
    chosen = [s for s in scenarios if not a.only or s["id"] in a.only]
    if not chosen:
        print(f"Choose questions from 1 to {len(scenarios)}.")
        return 1
    agent, results, failures = TEST_CONTEXT if a.context else TEST, [], 0
    path = cfg.data / "agent" / f"test-{datetime.now(cfg.tz):%Y%m%d-%H%M%S}{'-context' if a.context else ''}.md"
    print(f"Asking {len(chosen)} questions, {'with' if a.context else 'without'} Context Engine.")
    try:
        for s in chosen:
            try:
                freeze(es, s, size)
                reply = converse(kibana, agent, f"It is {s['now']}, Sydney time. {s['question']}")
                problems, failures = scoring.check(s, reply.text), 0
            except ElasticError as e:
                reply, problems, failures = Reply("", 0), [f"no answer: {e}"], failures + 1
            results.append((s, reply, problems))
            print(f"{'PASS' if not problems else 'FAIL'}  {s['id']:>2}. {s['title']}"
                  + (f"  ({reply.seconds:.0f}s, {reply.tokens_in + reply.tokens_out:,} tokens)" if reply.text else ""), flush=True)
            for p in problems:
                print(f"          {p}")
            write_atomic(path, report(results, a.context, len(chosen)).encode())     # kept even if a later one fails
            if failures == 3:
                print("Three questions in a row got no answer, so the test stopped.")
                break
    except KeyboardInterrupt:
        print("\nStopped early.")
    if not results:
        return 1
    print(f"\n{summary(results, len(chosen))}\nFull answers, next to the model answers: {path.relative_to(cfg.root)}")
    return 0 if passed(results, len(chosen)) else 1


def passed(results: list, wanted: int) -> bool:
    good = sum(not p for _, _, p in results)
    return good >= wanted * PASS / 20 and not any(x.startswith("invented") for _, _, p in results for x in p)


def summary(results: list, wanted: int) -> str:
    answered = [r for _, r, _ in results if r.text]
    made_up = sum(any(x.startswith("invented") for x in p) for _, _, p in results)
    text = f"{sum(not p for _, _, p in results)} of {wanted} passed. {made_up} had an invented fact."
    if answered:
        text += (f" Average: {sum(r.seconds for r in answered) / len(answered):.0f} seconds and "
                 f"{sum(r.tokens_in + r.tokens_out for r in answered) / len(answered):,.0f} tokens. "
                 f"Total: {sum(r.tokens_in for r in answered):,} tokens in, {sum(r.tokens_out for r in answered):,} out.")
    return text


def report(results: list, context: bool, wanted: int) -> str:
    out = [f"# TripSignal test, {'with' if context else 'without'} Context Engine", "", summary(results, wanted), "",
           "The checks catch missing and invented facts. Whether an answer is useful is for you to judge.", ""]
    for s, reply, problems in results:
        out += [f"## {s['id']}. {s['question']}", "", f"**{'Passed' if not problems else 'Failed'}**"
                + (": " + "; ".join(problems) if problems else ""), "", "### The agent's answer", "", reply.text or "None.", "",
                "### Model answer", "", s["answer"], "", "**Must cover:** " + "; ".join(s["covers"]) + ".", "",
                "**Tools used:** " + (", ".join(n for n, _ in reply.tools) or "none") + ".", ""]
    return "\n".join(out)
