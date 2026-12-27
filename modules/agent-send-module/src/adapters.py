"""Concrete implementations of the ports.

Spec: spec/CONVENTIONS.md section 7. This is the only layer allowed to touch the
network, the disk, or the clock -- and therefore the only layer whose behaviour has
to match `effects` in lego.json. Keep it thin: parse and translate, do not decide.

The ledger adapter here is a JSON-file-backed append-only event store so this
module runs with the standard library alone. Swapping in the real agent-ledger
SDK is a change to this file only: it must satisfy LedgerPort in ports.py and
nothing else in the module may change. The same holds for the bus adapter: it
speaks the agentintercom 0.1 HTTP protocol over urllib, stdlib only.
"""
from __future__ import annotations

import datetime
import json
import os
import urllib.error
import urllib.request
from typing import Any

from errors import LegoError

DEFAULT_LEDGER_PATH = "./data/ledger.jsonl"

# The documented default agentintercom base URL: a loopback runtime.
DEFAULT_BUS_URL = "http://127.0.0.1:4765"

# Bus error codes worth retrying: the 429 and 5xx family of the HTTP status
# mapping in the agentintercom spec. Everything else is a firm no.
RETRYABLE_BUS_CODES = {"BACKPRESSURE", "INTERNAL"}


class SystemClock:
    """The real clock. Tests pass a FakeClock instead."""

    def now_iso(self) -> str:
        return (datetime.datetime.now(datetime.timezone.utc)
                .isoformat(timespec="milliseconds").replace("+00:00", "Z"))


class FakeClock:
    """A clock frozen at a chosen instant. Ships so tests do not reach for patching."""

    def __init__(self, fixed: str = "2026-01-01T00:00:00.000Z"):
        self.fixed = fixed

    def now_iso(self) -> str:
        return self.fixed


class JsonlLedger:
    """Append-only event store, one JSON object per line.

    The path comes from context.env.LEDGER_PATH so the app decides where the
    ledger lives; it defaults to ./data/ledger.jsonl under the process cwd.
    Existing lines are never edited or removed -- append is the only write.
    """

    def __init__(self, path: str = DEFAULT_LEDGER_PATH):
        self._path = path

    def append(self, event: dict) -> None:
        directory = os.path.dirname(self._path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        line = json.dumps(event, separators=(",", ":"), sort_keys=True)
        with open(self._path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def events(self) -> list:
        if not os.path.exists(self._path):
            return []
        out = []
        with open(self._path, "r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError as err:
                    # A torn or corrupt line is a bug in whoever wrote the ledger.
                    # Say so instead of silently skipping facts.
                    raise LegoError(
                        "INTERNAL",
                        f"ledger line {number} is not JSON: {err}",
                        retryable=False)
        return out


class AgentintercomBus:
    """The agentintercom 0.1 HTTP client, stdlib urllib only.

    Base URL and bearer token come from context.env (AGENTINTERCOM_URL,
    AGENTINTERCOM_TOKEN); neither is inherited from the ambient environment.
    A missing value or an unreachable runtime is BUS_UNAVAILABLE and honestly
    retryable: the operator fixes the config or restarts the bus and the same
    call can go through. An {ok: false} envelope is BUS_REJECTED, retryable
    only for the transient family (BACKPRESSURE, INTERNAL, HTTP 5xx).

    The token is sent, never logged; errors carry codes and statuses only.
    """

    def __init__(self, base_url: str | None, token: str | None):
        self._base_url = (base_url or "").rstrip("/")
        self._token = token or ""

    def post(self, path: str, body: Any, timeout: float = 10.0) -> Any:
        if not self._base_url:
            raise LegoError(
                "BUS_UNAVAILABLE",
                "AGENTINTERCOM_URL is not set in context.env; the bus base "
                f"url is documented as {DEFAULT_BUS_URL}",
                retryable=True)
        if not self._token:
            raise LegoError(
                "BUS_UNAVAILABLE",
                "AGENTINTERCOM_TOKEN is not set in context.env; the bus "
                "agent token for the calling member is missing",
                retryable=True)

        request = urllib.request.Request(
            self._base_url + path,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._token}",
            },
            method="POST")

        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as err:
            # An HTTP error can still carry the bus envelope; read it.
            status, raw = err.code, err.read()
        except (urllib.error.URLError, OSError, TimeoutError) as err:
            raise LegoError(
                "BUS_UNAVAILABLE",
                f"agentintercom at {self._base_url} is unreachable: {err}",
                retryable=True)

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as err:
            raise LegoError(
                "BUS_REJECTED",
                f"agentintercom answered HTTP {status} with a body that is "
                f"not the documented envelope: {err}",
                retryable=status >= 500,
                details={"http_status": status})

        if isinstance(payload, dict) and payload.get("ok") is True:
            return payload.get("result")

        code, message = "UNKNOWN", "no error detail given"
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            code = str(payload["error"].get("code", code))
            message = str(payload["error"].get("message", message))
        raise LegoError(
            "BUS_REJECTED",
            f"agentintercom refused {path}: {code} {message}",
            retryable=status >= 500 or code in RETRYABLE_BUS_CODES,
            details={"bus_code": code, "http_status": status})
