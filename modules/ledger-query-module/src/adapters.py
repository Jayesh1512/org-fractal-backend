"""Concrete implementations of the ports.

Spec: spec/CONVENTIONS.md section 7. This is the only layer allowed to touch the
network, the disk, or the clock -- and therefore the only layer whose behaviour has
to match `effects` in lego.json. Keep it thin: parse and translate, do not decide.

The ledger adapter is the read side of the same JSON Lines store that
agent-auth-lego-module's JsonlLedger writes: one JSON object per line, in the
path given by context.env.LEDGER_PATH. The reading logic is copied from that
module on purpose -- modules never import each other -- and differs in two
ways: it never appends, and a corrupt line is reported as LEDGER_CORRUPT, its
own handled error, instead of being silently skipped.
"""
from __future__ import annotations

import json
import os

from errors import LegoError

DEFAULT_LEDGER_PATH = "./data/ledger.jsonl"


class JsonlLedger:
    """Read-only view of the append-only event store, one JSON object per line.

    The path comes from context.env.LEDGER_PATH so the app decides where the
    ledger lives; it defaults to ./data/ledger.jsonl under the process cwd.
    A missing or empty file is a valid empty ledger, not an error.
    """

    def __init__(self, path: str = DEFAULT_LEDGER_PATH):
        self._path = path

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
                        "LEDGER_CORRUPT",
                        f"ledger line {number} is not JSON: {err}",
                        retryable=False)
        return out
