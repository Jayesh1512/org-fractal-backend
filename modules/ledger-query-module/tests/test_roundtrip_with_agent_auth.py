#!/usr/bin/env python3
"""Round-trip proof: agent-auth writes the ledger, ledger-query reads it back.

This test imports agent-auth-lego-module's own service class and adapters
(READ ONLY -- nothing in that module is modified) to build a small ledger the
way the real write path does: register a team, add members, issue a
credential, and append task events the way task-mutate will. It then runs the
ledger-query module, as a process, against the same file and asserts the
events come back in append order.

This is what proves the two modules agree on the file format: the same bytes
one module appends are the facts the other returns.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.ledger-query"

# agent-auth-lego-module sits next to this module in modules/. Its src is not
# a package (flat imports), so its directory goes on sys.path directly.
SIBLING_SRC = os.path.join(
    os.path.dirname(MODULE_DIR), "agent-auth-lego-module", "src")

ROOT_TOKEN = "root-token-round-trip"


def query(payload: dict, ledger_path: str, call_id: str = "rt-1") -> tuple[int, dict]:
    """One contract invocation of ledger-query: one request in, one envelope out."""
    request = {
        "contract": "1.0",
        "callId": call_id,
        "moduleId": MODULE_ID,
        "op": "run",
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


@unittest.skipUnless(os.path.isdir(SIBLING_SRC),
                     "agent-auth-lego-module not found next to this module")
class RoundTripWithAgentAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # agent-auth's src is a flat module: service.py does "from ports import
        # ...", which would resolve against THIS module's src if both are
        # importable. Load the sibling with its src first on sys.path, then
        # purge the shared module names so no other test sees them.
        import hashlib  # noqa: F401  (used below)
        shared = ("adapters", "ports", "service", "log", "errors")
        saved = {k: sys.modules.pop(k) for k in shared if k in sys.modules}
        sys.path.insert(0, SIBLING_SRC)
        try:
            from adapters import (JsonlLedger, SecretIds, SecretTokens,
                                  SystemClock)
            from log import NullLogger
            from service import AgentAuthService
        finally:
            sys.path.remove(SIBLING_SRC)
            for name in shared:
                sys.modules.pop(name, None)
            sys.modules.update(saved)

        cls._tmp = tempfile.TemporaryDirectory(prefix="ledger-query-roundtrip-")
        cls.ledger_path = os.path.join(cls._tmp.name, "ledger.jsonl")

        ledger = JsonlLedger(cls.ledger_path)
        service = AgentAuthService(ledger=ledger, clock=SystemClock(),
                                   ids=SecretIds(), secrets=SecretTokens(),
                                   log=NullLogger())

        # Deploy-time step, exactly as agent-auth's own smoke test does it:
        # the root admin's token hash is appended before anything else runs.
        import hashlib
        ledger.append({
            "ts": "2026-01-01T00:00:00.000Z",
            "type": "root.bootstrap",
            "admin_id": "root",
            "credential_id": "cred_root",
            "token_hash": hashlib.sha256(ROOT_TOKEN.encode("utf-8")).hexdigest(),
        })

        # The write path proper: registration through agent-auth's service.
        cls.team_id = service.register_team({
            "caller_token": ROOT_TOKEN, "name": "Platform",
        })["team_id"]
        cls.member_id = service.add_member({
            "caller_token": ROOT_TOKEN, "team_id": cls.team_id,
            "name": "Sourcer", "type": "agent", "role": "worker",
        })["member_id"]

        # Task events, written the way the ledger format carries them: the
        # same JsonlLedger.append, the same envelope of ts + type + fields.
        ledger.append({
            "ts": "2026-01-01T00:00:01.000Z", "type": "task.assigned",
            "team_id": cls.team_id, "member_id": cls.member_id,
            "title": "Find leads", "status": "open",
        })
        ledger.append({
            "ts": "2026-01-01T00:00:02.000Z", "type": "task.status_changed",
            "team_id": cls.team_id, "member_id": cls.member_id,
            "title": "Find leads", "status": "done",
        })

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_the_events_agent_auth_wrote_come_back_in_append_order(self):
        code, body = query({}, self.ledger_path)
        self.assertEqual(code, 0, body)
        facts = body["output"]["facts"]
        types = [f["type"] for f in facts]
        self.assertEqual(types, [
            "root.bootstrap",
            "team.registered",
            "member.added",
            "task.assigned",
            "task.status_changed",
        ])
        self.assertEqual(body["output"]["last_seq"], 5)

    def test_the_team_registered_event_carries_the_returned_team_id(self):
        code, body = query({}, self.ledger_path)
        facts = body["output"]["facts"]
        registered = next(f for f in facts if f["type"] == "team.registered")
        self.assertEqual(registered["team_id"], self.team_id)
        self.assertEqual(registered["name"], "Platform")

    def test_since_seq_on_the_last_event_returns_only_what_is_new(self):
        code, body = query({"since_seq": 3}, self.ledger_path)
        self.assertEqual(code, 0, body)
        self.assertEqual([f["type"] for f in body["output"]["facts"]],
                         ["task.assigned", "task.status_changed"])
        self.assertEqual(body["output"]["last_seq"], 5)

    def test_the_kinds_filter_picks_task_events_out_of_the_real_ledger(self):
        code, body = query({"kinds": ["task."]}, self.ledger_path)
        self.assertEqual(code, 0, body)
        self.assertEqual([f["type"] for f in body["output"]["facts"]],
                         ["task.assigned", "task.status_changed"])

    def test_the_team_filter_matches_events_written_by_agent_auth(self):
        code, body = query({"team_id": self.team_id}, self.ledger_path)
        self.assertEqual(code, 0, body)
        facts = body["output"]["facts"]
        # team.registered, member.added and both task events carry this
        # team_id; root.bootstrap belongs to no team.
        self.assertEqual([f["type"] for f in facts],
                         ["team.registered", "member.added",
                          "task.assigned", "task.status_changed"])


if __name__ == "__main__":
    unittest.main()
