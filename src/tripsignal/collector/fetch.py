"""Request one feed and describe the result. Never raises for a failed request."""
import http.client
import os
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import urlsplit

from .config import Config, Feed

REALTIME_TIMEOUT, TIMETABLE_TIMEOUT = 20, 120
MAX_RESPONSE = 500_000_000


class KeyRejected(Exception):
    """TfNSW refused the API key."""

    def __init__(self, feed: str, status: int):
        super().__init__(f"{feed}: HTTP {status}")
        self.status = status


@dataclass
class Result:
    status: int | None = None
    body: bytes = b""
    error: str | None = None
    feed_timestamp: int | None = None
    entities: int | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never carry the key to another host or to plain http."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new:
            a, b = urlsplit(req.full_url), urlsplit(newurl)
            if (a.scheme, a.netloc) != (b.scheme, b.netloc):
                new.remove_header("Authorization")
        return new


def _opener():
    ctx = ssl.create_default_context()
    # Python from python.org has no certificates until a setup script is run. Use macOS's own.
    if not ctx.get_ca_certs() and os.path.exists("/etc/ssl/cert.pem"):
        ctx.load_verify_locations("/etc/ssl/cert.pem")
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), _Redirects)


_open = _opener().open


def _varint(b: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if i >= len(b) or shift > 63:
            raise ValueError("bad number")
        value |= (b[i] & 127) << shift
        i += 1
        if b[i - 1] < 128:
            return value, i
        shift += 7


def _fields(b: bytes):
    """Yield (field number, value) from one protobuf message."""
    i = 0
    while i < len(b):
        tag, i = _varint(b, i)
        wire = tag & 7
        if wire == 0:
            value, i = _varint(b, i)
        elif wire in (1, 2, 5):
            size = {1: 8, 5: 4}.get(wire)
            if size is None:
                size, i = _varint(b, i)
            if i + size > len(b):
                raise ValueError("cut short")
            value, i = b[i:i + size], i + size
        else:
            raise ValueError("unknown field type")
        yield tag >> 3, value


def read_feed(body: bytes) -> tuple[int | None, int]:
    """Check the outer structure of a GTFS-realtime feed: (timestamp, entity count)."""
    header, entities = None, 0
    for number, value in _fields(body):
        if number == 1 and isinstance(value, bytes):
            header = dict(_fields(value))
        elif number == 2 and isinstance(value, bytes):
            if not isinstance(dict(_fields(value)).get(1), bytes):
                raise ValueError("entity without an ID")
            entities += 1
    if header is None or not isinstance(header.get(1), bytes):
        raise ValueError("no feed header")
    ts = header.get(3)
    return (ts if isinstance(ts, int) else None), entities


def fetch(cfg: Config, feed: Feed) -> Result:
    req = urllib.request.Request(cfg.base_url + feed.path, headers={
        "Authorization": f"apikey {cfg.api_key}", "User-Agent": "TripSignal/0.1"})
    timeout = REALTIME_TIMEOUT if feed.kind == "realtime" else TIMETABLE_TIMEOUT
    try:
        with _open(req, timeout=timeout) as r:
            body = r.read(MAX_RESPONSE + 1)
            res = Result(r.status, body)
    except urllib.error.HTTPError as e:
        with e:
            try:
                detail = (e.headers.get("X-Error-Detail") or "") + e.read(2000).decode("utf-8", "replace")
            except (OSError, http.client.HTTPException):
                detail = ""
        # TfNSW reports "over rate limit" and "over quota" as 403, the same code as a bad key.
        if e.code == 429 or (e.code == 403 and "over" in detail.lower()
                             and ("limit" in detail.lower() or "quota" in detail.lower())):
            return Result(e.code, error="rate limit or daily quota reached")
        if e.code in (401, 403):
            raise KeyRejected(feed.name, e.code) from None
        return Result(e.code, error=f"HTTP {e.code}")
    except (OSError, http.client.HTTPException) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, ssl.SSLCertVerificationError):
            return Result(error="could not verify the server's certificate")
        return Result(error="timed out" if isinstance(reason, TimeoutError)
                      else f"connection failed ({type(reason).__name__})")
    if len(body) > MAX_RESPONSE:
        return Result(res.status, error="response too large")
    if feed.kind == "timetable":
        if not body.startswith(b"PK"):
            res.error = "not a zip file"
    else:
        try:
            res.feed_timestamp, res.entities = read_feed(body)
        except ValueError as e:
            res.error = f"not a readable feed: {e}"
    return res
