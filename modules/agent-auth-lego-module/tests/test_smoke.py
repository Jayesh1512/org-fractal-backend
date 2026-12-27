#!/usr/bin/env python3
"""Behaviour smoke test for orgmap.agent-auth.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually does what it claims.

The bootstrap root token is written the way deploy tooling would: one
root.bootstrap line appended directly to the ledger file. The module itself
never writes that event type.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.agent-auth"

ROOT_TOKEN = "root-token-smoke-test"


def call(op: str, payload: dict, ledger_path: str,
         call_id: str = "smoke-1") -> tuple[int, dict]:
    """One contract invocation: one request in, one envelope out."""
    request = {
        "contract": "1.0",
        "callId": call_id,
        "moduleId": MODULE_ID,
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


def bootstrap_root(ledger_path: str, token: str) -> None:
    """Deploy-time step: the ledger learns the root admin's token hash."""
    os.makedirs(os.path.dirname(ledger_path), exist_ok=True)
    event = {
        "ts": "2026-01-01T00:00:00.000Z",
        "type": "root.bootstrap",
        "admin_id": "root",
        "credential_id": "cred_root",
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
    }
    with open(ledger_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(event) + "\n")


class AgentAuthSmokeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="agent-auth-smoke-")
        self.ledger = os.path.join(self._tmp.name, "ledger.jsonl")
        bootstrap_root(self.ledger, ROOT_TOKEN)
        self.addCleanup(self._tmp.cleanup)

    # -- run ----------------------------------------------------------------

    def test_run_pings_and_echoes_callid(self):
        code, body = call("run", {"callId": "hello-42"}, self.ledger,
                          call_id="ping-abc")
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["callId"], "ping-abc")
        self.assertEqual(body["output"], {"ok": True, "echoed": "hello-42"})

    # -- register_team ------------------------------------------------------

    def test_register_team_returns_an_id_and_writes_the_ledger(self):
        code, body = call("register_team", {
            "caller_token": ROOT_TOKEN,
            "name": "Platform",
            "tagline": "Builds the runtime",
        }, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        team_id = body["output"]["team_id"]
        self.assertTrue(team_id.startswith("team_"))
        with open(self.ledger, encoding="utf-8") as handle:
            types = [json.loads(line)["type"] for line in handle if line.strip()]
        self.assertIn("team.registered", types)

    def test_register_team_rejects_a_duplicate_name(self):
        call("register_team", {"caller_token": ROOT_TOKEN, "name": "Platform"},
             self.ledger)
        code, body = call("register_team",
                          {"caller_token": ROOT_TOKEN, "name": "Platform"},
                          self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "TEAM_EXISTS")

    # -- add_member ---------------------------------------------------------

    def test_add_member_adds_a_person_and_an_agent(self):
        _, team = call("register_team",
                       {"caller_token": ROOT_TOKEN, "name": "Platform"},
                       self.ledger)
        code, body = call("add_member", {
            "caller_token": ROOT_TOKEN, "team_id": team["output"]["team_id"],
            "name": "Ada", "type": "person", "role": "lead",
        }, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertTrue(body["output"]["member_id"].startswith("mem_"))

        code, body = call("add_member", {
            "caller_token": ROOT_TOKEN, "team_id": team["output"]["team_id"],
            "name": "Sourcer", "type": "agent", "role": "worker",
        }, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertTrue(body["output"]["member_id"].startswith("mem_"))

    def test_add_member_rejects_an_unknown_team(self):
        code, body = call("add_member", {
            "caller_token": ROOT_TOKEN, "team_id": "team_nope",
            "name": "Ada", "type": "person", "role": "lead",
        }, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "TEAM_NOT_FOUND")

    # -- issue_credential and verify ---------------------------------------

    def issue_agent_token(self, team_id: str) -> tuple[str, str]:
        """Add an agent member and issue its first credential."""
        _, body = call("add_member", {
            "caller_token": ROOT_TOKEN, "team_id": team_id,
            "name": "Sourcer", "type": "agent", "role": "worker",
        }, self.ledger)
        member_id = body["output"]["member_id"]
        code, body = call("issue_credential",
                          {"caller_token": ROOT_TOKEN, "member_id": member_id},
                          self.ledger)
        self.assertEqual(code, 0, body)
        return member_id, body["output"]["token"]

    def test_issue_and_verify_a_credential(self):
        _, team = call("register_team",
                       {"caller_token": ROOT_TOKEN, "name": "Platform"},
                       self.ledger)
        member_id, token = self.issue_agent_token(team["output"]["team_id"])

        code, body = call("verify", {"token": token}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"], {
            "member_id": member_id,
            "team_id": team["output"]["team_id"],
            "role": "worker",
        })

    def test_the_ledger_stores_only_the_token_hash(self):
        _, team = call("register_team",
                       {"caller_token": ROOT_TOKEN, "name": "Platform"},
                       self.ledger)
        _, token = self.issue_agent_token(team["output"]["team_id"])
        with open(self.ledger, encoding="utf-8") as handle:
            raw = handle.read()
        self.assertNotIn(token, raw)

    def test_verify_a_bad_token_fails_with_auth_failed(self):
        code, body = call("verify", {"token": "not-a-real-token"}, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "AUTH_FAILED")

    def test_reissuing_rotates_and_revokes_the_old_token(self):
        _, team = call("register_team",
                       {"caller_token": ROOT_TOKEN, "name": "Platform"},
                       self.ledger)
        member_id, old_token = self.issue_agent_token(team["output"]["team_id"])

        _, body = call("issue_credential",
                       {"caller_token": ROOT_TOKEN, "member_id": member_id},
                       self.ledger)
        new_token = body["output"]["token"]
        self.assertNotEqual(old_token, new_token)

        code, body = call("verify", {"token": old_token}, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "AUTH_FAILED")

        code, body = call("verify", {"token": new_token}, self.ledger)
        self.assertEqual(code, 0, body)

    def test_issue_credential_for_a_person_is_rejected(self):
        _, team = call("register_team",
                       {"caller_token": ROOT_TOKEN, "name": "Platform"},
                       self.ledger)
        _, body = call("add_member", {
            "caller_token": ROOT_TOKEN, "team_id": team["output"]["team_id"],
            "name": "Ada", "type": "person", "role": "lead",
        }, self.ledger)
        code, body = call("issue_credential", {
            "caller_token": ROOT_TOKEN,
            "member_id": body["output"]["member_id"],
        }, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "BAD_INPUT")

    def test_issue_credential_for_an_unknown_member_is_rejected(self):
        code, body = call("issue_credential",
                          {"caller_token": ROOT_TOKEN, "member_id": "mem_nope"},
                          self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "MEMBER_NOT_FOUND")

    # -- who may write -------------------------------------------------------

    def test_an_unknown_caller_token_is_unauthenticated(self):
        code, body = call("register_team",
                          {"caller_token": "garbage", "name": "Platform"},
                          self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "UNAUTHENTICATED")
        with open(self.ledger, encoding="utf-8") as handle:
            self.assertNotIn("team.registered", handle.read())

    def test_a_non_admin_caller_gets_forbidden_role(self):
        _, team = call("register_team",
                       {"caller_token": ROOT_TOKEN, "name": "Platform"},
                       self.ledger)
        _, token = self.issue_agent_token(team["output"]["team_id"])

        code, body = call("register_team",
                          {"caller_token": token, "name": "Rogue"},
                          self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE")
        with open(self.ledger, encoding="utf-8") as handle:
            self.assertNotIn('"Rogue"', handle.read())

    def test_the_root_token_verifies_as_admin_with_no_team(self):
        code, body = call("verify", {"token": ROOT_TOKEN}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"],
                         {"member_id": "root", "team_id": None, "role": "admin"})


if __name__ == "__main__":
    unittest.main()
