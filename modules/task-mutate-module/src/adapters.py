"""Concrete implementations of the ports.

Spec: spec/CONVENTIONS.md section 7. This is the only layer allowed to touch the
network, the disk, or the clock -- and therefore the only layer whose behaviour has
to match `effects` in lego.json. Keep it thin: parse and translate, do not decide.

The ledger adapter here is a JSON-file-backed append-only event store so this
module runs with the standard library alone. Swapping in the real agent-ledger
SDK is a change to this file only: it must satisfy LedgerPort in ports.py and
nothing else in the module may change.
"""
from __future__ import annotations

import datetime
import json
import os
import secrets
import time

from errors import LegoError

DEFAULT_LEDGER_PATH = "./data/ledger.jsonl"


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


class TimeOrderedIds:
    """Task ids in UUIDv7 shape: 48 bits of unix milliseconds, then random bits.

    Time-ordered, so sorting ids sorts tasks by creation time. The random tail
    keeps two ids minted in the same millisecond apart.
    """

    def new_task_id(self) -> str:
        ms = time.time_ns() // 1_000_000
        rand = secrets.token_bytes(10)  # 80 random bits: 12 for rand_a, 62+ for rand_b
        rand_a = int.from_bytes(rand[0:2], "big") & 0x0FFF
        rand_b = int.from_bytes(rand[2:10], "big")
        value = (ms & 0xFFFF_FFFF_FFFF) << 80
        value |= 0x7 << 76                    # version 7
        value |= rand_a << 64
        value |= 0b10 << 62                   # RFC 4122 variant
        value |= rand_b & ((1 << 62) - 1)
        h = f"{value:032x}"
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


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
