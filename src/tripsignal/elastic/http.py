"""Small JSON client for Elastic: retries, short errors, and no keys in messages."""
import http.client
import json
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from tripsignal.collector.config import ConfigError
from tripsignal.collector.fetch import _open

RETRY = (429, 502, 503, 504)
WAITS = (1, 2, 4, 8, 16)
LOGIN_WAIT = 5      # seconds between tries while a new login is refused


class ElasticError(Exception):
    def __init__(self, status: int | None, message: str):
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status, self.reason = status, message


class Client:
    def __init__(self, base: str, auth: str, kibana: bool = False, patience: float = 0):
        """patience: seconds to keep retrying a refused login, for a password or key that is still new."""
        url = urlsplit(base)
        if url.scheme != "https" and url.hostname not in ("127.0.0.1", "localhost"):
            raise ConfigError("Elastic addresses must use https.")
        self.base, self.auth, self.kibana, self.patience = base.rstrip("/"), auth, kibana, patience

    def __repr__(self) -> str:
        return f"Client({self.base})"

    def send(self, method: str, path: str, body=None, retry: bool = True, timeout: int = 60, headers=None):
        """Return the decoded reply. Only requests that are safe to repeat should use retry."""
        ndjson = isinstance(body, bytes)
        data = body if ndjson or body is None else json.dumps(body).encode()
        headers = {"Authorization": self.auth, "Accept": "application/json", "User-Agent": "TripSignal/0.1"} | (headers or {})
        if data is not None:
            headers["Content-Type"] = "application/x-ndjson" if ndjson else "application/json"
        if self.kibana:
            headers["kbn-xsrf"] = "true"
        waits, until = iter((*(WAITS if retry else ()), None)), time.monotonic() + self.patience
        while True:
            try:
                req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
                with _open(req, timeout=timeout) as r:
                    reply = r.read()
                return json.loads(reply) if reply else {}
            except urllib.error.HTTPError as e:
                with e:
                    error = ElasticError(e.code, _reason(e))
                if e.code == 401 and time.monotonic() < until:
                    time.sleep(LOGIN_WAIT)      # a refused login did nothing, so this is safe even with retry off
                    continue
                if e.code not in RETRY:
                    raise error from None
            except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:
                error = ElasticError(None, f"connection failed ({type(getattr(e, 'reason', e)).__name__})")
            wait = next(waits)
            if wait is None:
                raise error
            time.sleep(wait)


def _reason(e) -> str:
    try:
        reply = json.loads(e.read(20000))
        error = reply.get("error") or reply.get("errors") or reply.get("message") or ""
        if isinstance(error, list):
            error = error[0]
        if isinstance(error, dict):
            error = error.get("reason") or error.get("message") or error.get("type")
        if isinstance(reply.get("message"), str) and reply["message"].strip():
            error = reply["message"]        # Kibana: "error" is only a label such as "Bad Request"
        return str(error)[:300] or e.reason
    except (OSError, ValueError, AttributeError, IndexError):
        return str(e.reason)
