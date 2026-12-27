"""Behaviour tests for orgmap.access-check.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually enforces the role matrix of docs/ARCHITECTURE.md.

The module is pure: no ledger, no fixtures, no fixtures directory. Every case
is one request and one envelope.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.access-check"


def call(payload: dict, call_id: str = "t1") -> tuple[int, dict]:
    """One contract invocation: one request in, one envelope out."""
    request = {
        "contract": "1.0",
        "callId": call_id,
        "moduleId": MODULE_ID,
        "op": "run",
        "input": payload,
    }
    proc = subprocess.run(
        [sys.executable, MAIN], cwd=MODULE_DIR, input=json.dumps(request),
        capture_output=True, text=True, timeout=30)
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError:
        envelope = {}
    return proc.returncode, envelope


def gate(role: str, action: str, scope: str | None = None,
         resource_team_id: str | None = None,
         actor_team_id: str | None = None) -> tuple[int, dict]:
    payload: dict = {"actor_role": role, "action": action}
    if scope is not None:
        payload["scope"] = scope
    if resource_team_id is not None:
        payload["resource_team_id"] = resource_team_id
    if actor_team_id is not None:
        payload["actor_team_id"] = actor_team_id
    return call(payload)


class MatrixTests(unittest.TestCase):
    """Every cell of the matrix, allowed and refused."""

    def test_read_own_allowed_for_every_role(self):
        for role in ("worker", "lead", "monitor", "admin"):
            code, env = gate(role, "read", "own")
            self.assertEqual((code, env.get("status")), (0, "ok"), role)
            self.assertEqual(env["output"], {"allowed": True})

    def test_read_team_allowed_for_lead_monitor_admin(self):
        for role in ("lead", "monitor", "admin"):
            code, env = gate(role, "read", "team")
            self.assertEqual((code, env.get("status")), (0, "ok"), role)

    def test_read_team_refused_for_worker(self):
        code, env = gate("worker", "read", "team")
        self.assertEqual((code, env["status"]), (1, "error"))
        self.assertEqual(env["error"]["code"], "FORBIDDEN")

    def test_read_all_allowed_for_monitor_admin_only(self):
        for role in ("monitor", "admin"):
            code, env = gate(role, "read", "all")
            self.assertEqual((code, env.get("status")), (0, "ok"), role)
        for role in ("worker", "lead"):
            code, env = gate(role, "read", "all")
            self.assertEqual((code, env["status"]), (1, "error"), role)
            self.assertEqual(env["error"]["code"], "FORBIDDEN")

    def test_write_own_allowed_for_worker_lead_admin(self):
        for role in ("worker", "lead", "admin"):
            code, env = gate(role, "write", "own")
            self.assertEqual((code, env.get("status")), (0, "ok"), role)

    def test_monitor_never_writes(self):
        for scope in ("own", "team", "all"):
            code, env = gate("monitor", "write", scope)
            self.assertEqual((code, env["status"]), (1, "error"), scope)
            self.assertEqual(env["error"]["code"], "FORBIDDEN")

    def test_write_team_allowed_for_lead_admin_only(self):
        for role in ("lead", "admin"):
            code, env = gate(role, "write", "team")
            self.assertEqual((code, env.get("status")), (0, "ok"), role)
        code, env = gate("worker", "write", "team")
        self.assertEqual((code, env["status"]), (1, "error"))
        self.assertEqual(env["error"]["code"], "FORBIDDEN")

    def test_write_all_admin_only(self):
        code, env = gate("admin", "write", "all")
        self.assertEqual((code, env.get("status")), (0, "ok"))
        for role in ("worker", "lead", "monitor"):
            code, env = gate(role, "write", "all")
            self.assertEqual((code, env["status"]), (1, "error"), role)
            self.assertEqual(env["error"]["code"], "FORBIDDEN")

    def test_admin_action_admin_only(self):
        """Registration ops: register_team, add_member, issue_credential."""
        code, env = gate("admin", "admin")
        self.assertEqual((code, env.get("status")), (0, "ok"))
        for role in ("worker", "lead", "monitor"):
            code, env = gate(role, "admin")
            self.assertEqual((code, env["status"]), (1, "error"), role)
            self.assertEqual(env["error"]["code"], "FORBIDDEN")


class TeamScopeTests(unittest.TestCase):
    """A team-scoped action reaches only the actor's own team."""

    def test_team_scope_same_team_allowed(self):
        code, env = gate("lead", "read", "team",
                         resource_team_id="team_1", actor_team_id="team_1")
        self.assertEqual((code, env.get("status")), (0, "ok"))

    def test_team_scope_other_team_refused(self):
        code, env = gate("lead", "read", "team",
                         resource_team_id="team_2", actor_team_id="team_1")
        self.assertEqual((code, env["status"]), (1, "error"))
        self.assertEqual(env["error"]["code"], "FORBIDDEN")

    def test_team_scope_without_ids_still_decides_by_role(self):
        code, env = gate("monitor", "read", "team")
        self.assertEqual((code, env.get("status")), (0, "ok"))


class ContractTests(unittest.TestCase):
    """Caller mistakes are usage errors; denials are handled errors."""

    def test_missing_scope_for_read_is_bad_input(self):
        # A shape mistake the schema cannot express: handled BAD_INPUT,
        # same as task-mutate's out-of-range progress.
        code, env = gate("worker", "read")
        self.assertEqual(code, 1)
        self.assertEqual(env["error"]["code"], "BAD_INPUT")

    def test_unknown_role_is_bad_input(self):
        code, env = gate("root", "read", "own")
        self.assertEqual(code, 2)
        self.assertEqual(env["error"]["code"], "BAD_INPUT")

    def test_denial_is_exit_1_with_retryable_false(self):
        code, env = gate("worker", "read", "all")
        self.assertEqual(code, 1)
        self.assertFalse(env["error"]["retryable"])

    def test_unknown_op_is_usage_error(self):
        request = {
            "contract": "1.0", "callId": "t2", "moduleId": MODULE_ID,
            "op": "authorize", "input": {},
        }
        proc = subprocess.run(
            [sys.executable, MAIN], cwd=MODULE_DIR,
            input=json.dumps(request), capture_output=True, text=True,
            timeout=30)
        envelope = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(envelope["error"]["code"], "UNKNOWN_OP")


if __name__ == "__main__":
    unittest.main()
