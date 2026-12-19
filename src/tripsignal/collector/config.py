"""Load and check settings."""
import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


class ConfigError(Exception):
    """A setting the user needs to fix."""


@dataclass(frozen=True)
class Feed:
    name: str
    kind: str
    path: str
    interval_seconds: float = 30
    daily_after: time = time(4)


@dataclass(frozen=True)
class Config:
    root: Path
    base_url: str
    max_bytes: int
    tz: ZoneInfo
    feeds: tuple[Feed, ...]
    api_key: str = field(default="", repr=False)

    @property
    def data(self) -> Path:
        return self.root / "data"


def read_key(root: Path, name: str = "TFNSW_API_KEY") -> str:
    key = os.environ.get(name, "")
    env = root / ".env"
    if not key and env.exists():
        for line in env.read_text().splitlines():
            label, sep, value = line.partition("=")
            if sep and label.strip().removeprefix("export ").strip() == name:
                key = value
    key = key.strip().strip("\"'").strip()
    if key.lower().startswith("apikey "):
        key = key[7:].strip()
    if not key or key == "paste-your-token-here":
        if name != "TFNSW_API_KEY":
            raise ConfigError(f"No key found. Add a line to .env starting {name}=")
        raise ConfigError("No API key found. Copy .env.example to .env and add your token.")
    # Checked here because http.client would print a malformed header value, and so the key.
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        raise ConfigError("The API key in .env contains spaces or unusual characters.")
    return key


def load(root: Path, need_key: bool = True) -> Config:
    path = root / "config" / "feeds.toml"
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"Missing settings file: {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path.name} is not valid: {e}") from None
    try:
        base = raw["base_url"].rstrip("/")
        url = urlsplit(base)
        if url.scheme != "https" and url.hostname not in ("127.0.0.1", "localhost"):
            raise ConfigError("base_url must use https, because requests carry your key.")
        feeds = []
        for f in raw["feeds"]:
            if not f.get("enabled", True):
                continue
            if not re.fullmatch(r"[a-z0-9-]+", f["name"]):
                raise ConfigError(f"Feed name {f['name']!r}: use a-z, 0-9 and hyphens.")
            if f["kind"] not in ("realtime", "timetable"):
                raise ConfigError(f"{f['name']}: kind must be realtime or timetable.")
            interval = float(f.get("interval_seconds", 30))
            if interval <= 0:
                raise ConfigError(f"{f['name']}: interval_seconds must be above zero.")
            feeds.append(Feed(f["name"], f["kind"], f["path"], interval,
                              time.fromisoformat(f.get("daily_after", "04:00"))))
        if not feeds or len({f.name for f in feeds}) != len(feeds):
            raise ConfigError("feeds.toml needs at least one feed, each with a unique name.")
        return Config(root, base, int(float(raw.get("max_gb", 10)) * 1e9),
                      ZoneInfo(raw.get("timezone", "Australia/Sydney")), tuple(feeds),
                      read_key(root) if need_key else "")
    except (KeyError, ValueError, TypeError) as e:
        raise ConfigError(f"feeds.toml has a missing or invalid value: {e}") from None
