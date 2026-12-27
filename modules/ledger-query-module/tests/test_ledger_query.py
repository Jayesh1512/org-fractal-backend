#!/usr/bin/env python3
"""Behaviour test for orgmap.ledger-query.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually does what it claims.

The ledger here is written directly in the JSON Lines format that
agent-auth-lego-module's JsonlLedger appends: one JSON object per line. The
round-trip with that module's own writer lives in test_roundtrip_with_agent_auth.py.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.ledger-query"


def call(payload, ledger_path: str, call_id: str = "query-1",
         op: str = "run", module_id: str = MODULE_ID) -> tuple[int, dict]:
    """One contract invocation: one request in, one envelope out."""
    request = {
        "contract": "1.0",
        "callId": call_id,
        "moduleId": module_id,
        "op": op,
        "input": payload,
        "context": {
            "cwd": MODULE_DIR,
            "env": {"LEDGER_PATH": ledger_path},
        },
    }
    proc = subprocess.run(
        ["python3", MAIN],
        input=json.dumps(request).encode("utf-8"),
        capture_output=True,
        cwd=MODULE_DIR,
        timeout=30,
    )
    body = json.loads(proc.stdout.decode("utf-8"))
    return proc.returncode, body


def write_ledger(path: str, events: list) -> None:
    """Append events the way JsonlLedger does: one JSON object per line."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event) + "\n")


def event(n: int, event_type: str, team_id: str | None = None,
          payload: dict | None = None) -> dict:
    """A synthetic ledger event. `n` marks its append position."""
    out = {"ts": "2026-01-01T00:00:00.000Z", "type": event_type, "n": n}
    if team_id is not None:
        out["team_id"] = team_id
    if payload is not None:
        out["payload"] = payload
    return out


MIXED = [
    event(1, "team.registered", "team_a"),
    event(2, "member.added", "team_a"),
    event(3, "task.assigned", "team_a"),
    event(4, "task.status_changed", "team_b"),
    event(5, "kpi.measured", "team_b", payload={"team_id": "team_b"}),
]


class LedgerQuerySmokeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="ledger-query-smoke-")
        self.ledger = os.path.join(self._tmp.name, "ledger.jsonl")
        self.addCleanup(self._tmp.cleanup)

    # -- empty and missing ledgers ------------------------------------------

    def test_a_missing_ledger_returns_empty_facts_and_last_seq_zero(self):
        code, body = call({}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["output"], {"facts": [], "last_seq": 0})

    def test_an_empty_ledger_returns_empty_facts_and_last_seq_zero(self):
        os.makedirs(os.path.dirname(self.ledger), exist_ok=True)
        open(self.ledger, "w").close()
        code, body = call({}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"], {"facts": [], "last_seq": 0})

    # -- order and the unfiltered read --------------------------------------

    def test_events_come_back_in_append_order(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({}, self.ledger)
        self.assertEqual(code, 0, body)
        facts = body["output"]["facts"]
        self.assertEqual([f["n"] for f in facts], [1, 2, 3, 4, 5])
        self.assertEqual(body["output"]["last_seq"], 5)

    # -- kinds filter ---------------------------------------------------------

    def test_a_trailing_dot_kind_matches_its_prefixes(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"kinds": ["task."]}, self.ledger)
        self.assertEqual(code, 0, body)
        facts = body["output"]["facts"]
        self.assertEqual([f["type"] for f in facts],
                         ["task.assigned", "task.status_changed"])

    def test_an_exact_kind_matches_only_that_type(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"kinds": ["team.registered"]}, self.ledger)
        self.assertEqual(code, 0, body)
        facts = body["output"]["facts"]
        self.assertEqual([f["type"] for f in facts], ["team.registered"])

    def test_kind_prefix_without_a_dot_matches_the_family(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"kinds": ["task"]}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(len(body["output"]["facts"]), 2)

    # -- team_id filter -------------------------------------------------------

    def test_team_id_matches_top_level_and_nested_payload(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"team_id": "team_b"}, self.ledger)
        self.assertEqual(code, 0, body)
        facts = body["output"]["facts"]
        self.assertEqual([f["n"] for f in facts], [4, 5])

    def test_team_id_with_no_matches_returns_only_last_seq(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"team_id": "team_nope"}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"]["facts"], [])
        self.assertEqual(body["output"]["last_seq"], 5)

    # -- since_seq ------------------------------------------------------------

    def test_since_seq_returns_only_events_after_the_cursor(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"since_seq": 3}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual([f["n"] for f in body["output"]["facts"]], [4, 5])
        self.assertEqual(body["output"]["last_seq"], 5)

    def test_since_seq_at_last_seq_returns_no_facts_but_keeps_last_seq(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"since_seq": 5}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"]["facts"], [])
        self.assertEqual(body["output"]["last_seq"], 5)

    # -- limit ----------------------------------------------------------------

    def test_limit_caps_the_returned_count_but_not_last_seq(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"limit": 2}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual([f["n"] for f in body["output"]["facts"]], [1, 2])
        self.assertEqual(body["output"]["last_seq"], 5)

    def test_limit_applies_after_the_filters(self):
        write_ledger(self.ledger, MIXED)
        code, body = call({"kinds": ["task."], "limit": 1}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual([f["type"] for f in body["output"]["facts"]],
                         ["task.assigned"])

    def test_the_default_limit_is_five_thousand(self):
        write_ledger(self.ledger, [event(i, "task.assigned") for i in range(1, 6)])
        code, body = call({}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(len(body["output"]["facts"]), 5)

    # -- corrupt ledger -------------------------------------------------------

    def test_a_corrupt_line_is_reported_as_ledger_corrupt(self):
        write_ledger(self.ledger, MIXED[:2])
        with open(self.ledger, "a", encoding="utf-8") as handle:
            handle.write('{"type": "torn", "n": 3\n')  # never closed
        write_ledger(self.ledger, MIXED[3:])
        code, body = call({}, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "LEDGER_CORRUPT")
        self.assertIn("line 3", body["error"]["message"])

    # -- bad input ------------------------------------------------------------

    def test_a_non_object_input_is_bad_input(self):
        request = {
            "contract": "1.0",
            "callId": "bad-1",
            "moduleId": MODULE_ID,
            "op": "run",
            "input": [1, 2, 3],
            "context": {"cwd": MODULE_DIR, "env": {"LEDGER_PATH": self.ledger}},
        }
        proc = subprocess.run(
            ["python3", MAIN],
            input=json.dumps(request).encode("utf-8"),
            capture_output=True, cwd=MODULE_DIR, timeout=30,
        )
        body = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(proc.returncode, 2, body)
        self.assertEqual(body["error"]["code"], "BAD_INPUT")

    def test_a_negative_since_seq_is_bad_input(self):
        code, body = call({"since_seq": -1}, self.ledger)
        self.assertEqual(code, 2, body)
        self.assertEqual(body["error"]["code"], "BAD_INPUT")

    def test_a_limit_of_zero_is_bad_input(self):
        code, body = call({"limit": 0}, self.ledger)
        self.assertEqual(code, 2, body)
        self.assertEqual(body["error"]["code"], "BAD_INPUT")

    def test_a_limit_over_twenty_thousand_is_bad_input(self):
        code, body = call({"limit": 20001}, self.ledger)
        self.assertEqual(code, 2, body)
        self.assertEqual(body["error"]["code"], "BAD_INPUT")


if __name__ == "__main__":
    unittest.main()
