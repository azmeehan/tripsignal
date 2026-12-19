"""Commands: check, run, status, verify. Processing adds process, replay and show."""
import argparse
import fcntl
import gzip
import random
import signal
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tripsignal import probe
from tripsignal.elastic import main as elastic
from tripsignal.processing import main as processing

from .config import Config, ConfigError, Feed, load
from .fetch import KeyRejected, Result, fetch, read_feed
from .store import StorageFull, Store, read_log

MAX_BACKOFF = 300
KEY_GRACE = 3600     # keep trying this long when a key that was working is refused


def backoff(interval: float, failures: int) -> float:
    """Seconds to wait after this many failures in a row."""
    return min(MAX_BACKOFF, interval * 2 ** min(failures, 20))


def daily_due(now: datetime, last_ok: datetime | None, feed: Feed, tz) -> bool:
    """Has the daily time passed, in local time, since the last good fetch?"""
    local = now.astimezone(tz)
    boundary = datetime.combine(local.date(), feed.daily_after, tz)
    if local < boundary:
        boundary = datetime.combine(local.date() - timedelta(days=1), feed.daily_after, tz)
    return last_ok is None or last_ok < boundary.astimezone(UTC)


class Runner:
    def __init__(self, cfg: Config, store: Store):
        self.cfg, self.store = cfg, store
        self.stop = threading.Event()
        self.reason: str | None = None
        self.key_worked: float | None = None     # when any feed last accepted the key

    def say(self, text: str) -> None:
        print(f"{datetime.now():%H:%M:%S}  {text}", flush=True)

    def halt(self, reason: str) -> None:
        self.reason = self.reason or reason
        self.stop.set()

    def loop(self, feed: Feed, start_delay: float) -> None:
        failures, realtime = 0, feed.kind == "realtime"
        base = feed.interval_seconds if realtime else 60
        self.stop.wait(start_delay)
        due = time.monotonic()
        while not self.stop.is_set():
            if not realtime and not daily_due(datetime.now(UTC), self.store.last_ok.get(feed.name),
                                              feed, self.cfg.tz):
                self.stop.wait(60)
                continue
            at = datetime.now(UTC)
            try:
                try:
                    res = fetch(self.cfg, feed)
                    if res.ok:
                        self.key_worked = time.monotonic()
                except KeyRejected as e:
                    # TfNSW can refuse a good key for a while, so one refusal is not proof.
                    if self.key_worked is None or time.monotonic() - self.key_worked > KEY_GRACE:
                        return self.halt(f"TfNSW rejected the API key ({e}). "
                                         "Check .env, then run: ./tripsignal check")
                    res = Result(e.status, error=f"key refused (HTTP {e.status})")
                rec = self.store.record(feed, at, res)
                error = rec["error"]
            except StorageFull:
                return self.halt("Storage limit reached. Nothing was deleted. Move files out of data/, "
                                 "or raise max_gb in config/feeds.toml.")
            except OSError as e:
                return self.halt(f"Could not write to data/ ({e.strerror}).")
            except Exception as e:  # keep the other feeds running
                error = f"unexpected problem ({type(e).__name__})"
            if error:
                failures += 1
                wait = backoff(base, failures)
                self.say(f"{feed.name}: {error}. Trying again in {wait:.0f}s")
                self.stop.wait(wait)
                due = time.monotonic()
                continue
            if failures or not realtime:
                self.say(f"{feed.name}: {'working again' if failures else 'timetable fetched'}")
            failures = 0
            due = max(due + base, time.monotonic())  # skip missed polls rather than bunching them
            self.stop.wait(due - time.monotonic())

    def run(self) -> None:
        threads = [threading.Thread(target=self.loop, args=(f, i * 0.5), daemon=True)
                   for i, f in enumerate(self.cfg.feeds)]
        for t in threads:
            t.start()
        while not self.stop.wait(1):
            pass
        for t in threads:
            t.join(2)


def cmd_run(cfg: Config, service: bool) -> int:
    cfg.data.mkdir(parents=True, exist_ok=True)
    with open(cfg.data / ".lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("TripSignal is already collecting in this folder.", file=sys.stderr)
            return 0 if service else 1
        runner = Runner(cfg, Store(cfg))
        for s in (signal.SIGINT, signal.SIGTERM):
            signal.signal(s, lambda *_: runner.stop.set())
        runner.say(f"Collecting {len(cfg.feeds)} feeds into {cfg.data}. Press Ctrl-C to stop.")
        runner.run()
        runner.say(runner.reason or "Stopped.")
        # launchd restarts on a non-zero exit, which cannot fix a rejected key or a full disk.
        return 1 if runner.reason and not service else 0


def cmd_check(cfg: Config) -> int:
    failed = 0
    for feed in cfg.feeds:
        try:
            res = fetch(cfg, feed)
            text = res.error
            if res.ok and feed.kind == "timetable":
                text = f"{len(res.body) / 1e6:.1f} MB timetable"
            elif res.ok:
                text = f"{res.entities} records, {len(res.body) / 1e3:.0f} KB"
                if res.feed_timestamp:
                    text += f", {max(0, time.time() - res.feed_timestamp):.0f}s old"
            ok = res.ok
        except KeyRejected as e:
            ok, text = False, f"key rejected ({e})"
        failed += not ok
        print(f"{'OK  ' if ok else 'FAIL'}  {feed.name:<20}  {text}", flush=True)
    print("All feeds work." if not failed else f"{failed} of {len(cfg.feeds)} feeds failed.")
    return 1 if failed else 0


def cmd_status(cfg: Config, hours: float, now: datetime | None = None) -> int:
    now = now or datetime.now(UTC)
    since, polls = now - timedelta(hours=hours), {}
    for rec in read_log(cfg.data):
        if rec["at"] >= since:
            polls.setdefault(rec["feed"], []).append(rec)
    print(f"Last {hours:g} hours, from the first poll in that time")
    for feed in cfg.feeds:
        recs = polls.get(feed.name, [])
        good = [r["at"] for r in recs if r["ok"]]
        if not good:
            print(f"{feed.name:<20}  no successful polls ({len(recs)} tried)")
            continue
        line = f"{feed.name:<20}  last good {_span(now - good[-1])} ago"
        if feed.kind == "realtime":
            first = min(r["at"] for r in recs)
            expected = int((now - first).total_seconds() // feed.interval_seconds) + 1
            times = [first, *good, now]
            gaps = [b - a for a, b in zip(times, times[1:])
                    if (b - a).total_seconds() > 3 * feed.interval_seconds]
            line += (f", {min(100, 100 * len(good) / expected):.1f}% of {expected} polls, "
                     f"{sum(bool(r.get('saved')) for r in recs)} files, {len(gaps)} gaps")
            if gaps:
                line += f" (longest {_span(max(gaps))})"
        print(line)
    raw = cfg.data / "raw"
    for feed in cfg.feeds:
        size = sum(p.stat().st_size for p in (raw / feed.name).rglob("*") if p.is_file())
        print(f"  {feed.name:<20} {size / 1e6:8.1f} MB")
    used = sum(p.stat().st_size for p in cfg.data.rglob("*") if p.is_file())
    print(f"Total {used / 1e9:.2f} GB of {cfg.max_bytes / 1e9:g} GB")
    return 0


def _span(d: timedelta) -> str:
    s = max(0, int(d.total_seconds()))
    return f"{s}s" if s < 120 else f"{s // 60}m" if s < 7200 else f"{s // 3600}h {s % 3600 // 60}m"


def cmd_verify(cfg: Config, sample: int) -> int:
    files = sorted((cfg.data / "raw").rglob("*.pb.gz"))
    chosen = random.sample(files, min(sample, len(files)))
    bad = []
    for path in chosen:
        try:
            read_feed(gzip.decompress(path.read_bytes()))
        except (OSError, EOFError, ValueError) as e:
            bad.append(f"{path.relative_to(cfg.data)}: {e}")
    print(*bad, f"{len(chosen) - len(bad)} of {len(chosen)} files are readable.", sep="\n")
    return 1 if bad or not chosen else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tripsignal")
    p.add_argument("--root", type=Path, default=Path.cwd(), help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="request each feed once, saving nothing")
    run = sub.add_parser("run", help="collect until stopped")
    run.add_argument("--service", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("status", help="age, gaps and disk use").add_argument("--hours", type=float, default=24)
    sub.add_parser("verify", help="read back random saved files").add_argument("--sample", type=int, default=100)
    b = sub.add_parser("probe", help="check what the Trip Planner API returns")
    b.add_argument("--gaps", action="store_true", help="only alerts and cancelled services")
    b.add_argument("--watch", action="store_true", help="wait for cancelled trains and look each one up")
    c = sub.add_parser("compare", help="check our departures against Trip Planner")
    c.add_argument("stations", nargs="*", default=["Central", "Chatswood", "Parramatta", "Strathfield", "Sydenham"])
    processing.add_commands(sub)
    elastic.add_commands(sub)
    a = p.parse_args(argv)
    try:
        cfg = load(a.root.resolve(), need_key=a.cmd in ("check", "run", "probe", "compare"))
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 0 if getattr(a, "service", False) else 2
    if a.cmd in ("show", "status"):     # allow "./tripsignal show Central | head"
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    if a.cmd in ("process", "replay", "show", "trace", "guide", "up", "load", "elastic", "down"):
        try:
            return (elastic if a.cmd in ("up", "load", "elastic", "down") else processing).run(cfg, a)
        except ConfigError as e:
            print(e, file=sys.stderr)
            return 2
    if a.cmd == "compare":
        return probe.compare(cfg, a.stations)
    if a.cmd == "probe":
        return probe.watch(cfg) if a.watch else probe.gaps(cfg) if a.gaps else probe.run(cfg)
    if a.cmd == "check":
        return cmd_check(cfg)
    if a.cmd == "run":
        return cmd_run(cfg, a.service)
    if a.cmd == "status":
        return cmd_status(cfg, a.hours)
    return cmd_verify(cfg, a.sample)


if __name__ == "__main__":
    sys.exit(main())
