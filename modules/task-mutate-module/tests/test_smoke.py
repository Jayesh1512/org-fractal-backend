#!/usr/bin/env python3
"""Behaviour tests for orgmap.task-mutate.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually authorizes callers and appends the events it claims.

The ledger fixtures (root.bootstrap, team.registered, member.added,
credential.issued) are appended directly, the way deploy tooling and the
agent-auth module write them. This module never writes those event types
itself. The fold round-trip talks to org-project as a process over the wire
contract, the same way the app runtime does: no cross-module imports.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.task-mutate"

# The sibling projector module, used as a process in the fold round-trip.
ORG_PROJECT_MAIN = os.path.join(
    os.path.dirname(MODULE_DIR), "org-project-module", "src", "main.py")
ORG_PROJECT_ID = "orgmap.org-project"

ROOT_TOKEN = "root-token-smoke-test"
TODAY = "2026-01-01"


class FakeClock:
    """A clock frozen inside the smoke-test day, so the fold counts it."""

    def __init__(self, fixed: str = f"{TODAY}T09:00:00.000Z"):
        self.fixed = fixed

    def now_iso(self) -> str:
        return self.fixed


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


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


def read_events(ledger_path: str) -> list:
    with open(ledger_path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def append_events(ledger_path: str, events: list) -> None:
    with open(ledger_path, "a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event) + "\n")


def event_types(ledger_path: str) -> list:
    return [e.get("type") for e in read_events(ledger_path)]


def credential_event(ledger_path: str, member_id: str, token: str) -> None:
    """Issue a credential the way agent-auth would, hash only."""
    append_events(ledger_path, [{
        "ts": "2026-01-01T00:00:00.000Z", "type": "credential.issued",
        "credential_id": f"cred_{member_id}", "member_id": member_id,
        "token_hash": digest(token), "parent_credential_id": "cred_root",
    }])


class TaskMutateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="task-mutate-smoke-")
        self.ledger = os.path.join(self._tmp.name, "ledger.jsonl")
        # Deploy-time step: the ledger learns the root admin's token hash.
        append_events(self.ledger, [{
            "ts": "2026-01-01T00:00:00.000Z", "type": "root.bootstrap",
            "admin_id": "root", "credential_id": "cred_root",
            "token_hash": digest(ROOT_TOKEN),
        }])
        self.addCleanup(self._tmp.cleanup)

    def seed_member(self, team_id: str, member_id: str, name: str,
                    role: str) -> None:
        """A team (once per ledger) and a member, as agent-auth would write."""
        teams = {e.get("team_id") for e in read_events(self.ledger)
                 if e.get("type") == "team.registered"}
        events = []
        if team_id not in teams:
            events.append({
                "ts": "2026-01-01T00:00:00.000Z", "type": "team.registered",
                "team_id": team_id, "name": f"Team {team_id}", "tagline": "",
            })
        events.append({
            "ts": "2026-01-01T00:00:00.000Z", "type": "member.added",
            "member_id": member_id, "team_id": team_id, "name": name,
            "member_type": "agent", "role": role,
        })
        append_events(self.ledger, events)

    def worker_with_task(self) -> tuple[str, str]:
        """A credentialed worker with one own task: (task_id, token)."""
        self.seed_member("team_x", "mem_a", "Worker A", "worker")
        credential_event(self.ledger, "mem_a", "token-a")
        _, body = call("assign_task", {
            "caller_token": "token-a", "member_id": "mem_a",
            "title": "Own task", "priority": "medium",
        }, self.ledger)
        self.assertEqual(body["status"], "ok", body)
        return body["output"]["task_id"], "token-a"

    # -- run ----------------------------------------------------------------

    def test_run_pings_and_echoes_callid(self):
        code, body = call("run", {"callId": "hello-42"}, self.ledger,
                          call_id="ping-abc")
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["callId"], "ping-abc")
        self.assertEqual(body["output"], {"ok": True, "echoed": "hello-42"})

    # -- assign_task ----------------------------------------------------------

    def test_an_admin_assigns_a_task_and_the_ledger_gets_task_assigned(self):
        self.seed_member("team_x", "mem_a", "Worker A", "worker")
        code, body = call("assign_task", {
            "caller_token": ROOT_TOKEN, "member_id": "mem_a",
            "title": "Draft outreach sequence", "priority": "high", "due": "2h",
        }, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        task_id = body["output"]["task_id"]
        self.assertTrue(task_id)
        assigned = [e for e in read_events(self.ledger)
                    if e.get("type") == "task.assigned"]
        self.assertEqual(len(assigned), 1)
        self.assertEqual(assigned[0]["task_id"], task_id)
        self.assertEqual(assigned[0]["member_id"], "mem_a")
        self.assertEqual(assigned[0]["title"], "Draft outreach sequence")
        self.assertEqual(assigned[0]["priority"], "high")
        self.assertEqual(assigned[0]["due"], "2h")

    def test_assign_rejects_an_unknown_member(self):
        code, body = call("assign_task", {
            "caller_token": ROOT_TOKEN, "member_id": "mem_nope",
            "title": "Nothing", "priority": "low",
        }, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "MEMBER_NOT_FOUND")
        self.assertNotIn("task.assigned", event_types(self.ledger))

    def test_a_worker_may_assign_to_itself(self):
        task_id, _ = self.worker_with_task()
        self.assertTrue(task_id)
        self.assertIn("task.assigned", event_types(self.ledger))

    def test_a_lead_assigns_inside_the_team_but_not_outside(self):
        self.seed_member("team_x", "mem_lead", "Lead", "lead")
        self.seed_member("team_x", "mem_peer", "Peer", "worker")
        self.seed_member("team_y", "mem_other", "Other", "worker")
        credential_event(self.ledger, "mem_lead", "token-lead")

        code, body = call("assign_task", {
            "caller_token": "token-lead", "member_id": "mem_peer",
            "title": "Team task", "priority": "medium",
        }, self.ledger)
        self.assertEqual(code, 0, body)

        code, body = call("assign_task", {
            "caller_token": "token-lead", "member_id": "mem_other",
            "title": "Rogue task", "priority": "medium",
        }, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE")
        titles = [e.get("title") for e in read_events(self.ledger)
                  if e.get("type") == "task.assigned"]
        self.assertNotIn("Rogue task", titles)

    # -- update_status --------------------------------------------------------

    def test_a_worker_updates_its_own_task_status(self):
        task_id, token = self.worker_with_task()
        code, body = call("update_status", {
            "caller_token": token, "task_id": task_id, "status": "in-progress",
        }, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"], {
            "task_id": task_id, "status": "in-progress",
            "progress_effective": 0,
        })

    def test_done_reports_progress_effective_100(self):
        task_id, token = self.worker_with_task()
        code, body = call("update_status", {
            "caller_token": token, "task_id": task_id, "status": "done",
        }, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"]["progress_effective"], 100)

    def test_an_unknown_task_id_is_handled(self):
        code, body = call("update_status", {
            "caller_token": ROOT_TOKEN, "task_id": "task_nope",
            "status": "done",
        }, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "TASK_NOT_FOUND")

    # -- authorization: who may update what -----------------------------------

    def test_a_worker_gets_forbidden_role_on_another_members_task(self):
        self.seed_member("team_x", "mem_a", "Worker A", "worker")
        self.seed_member("team_x", "mem_b", "Worker B", "worker")
        credential_event(self.ledger, "mem_a", "token-a")
        _, body = call("assign_task", {
            "caller_token": ROOT_TOKEN, "member_id": "mem_b",
            "title": "Not mine", "priority": "low",
        }, self.ledger)
        task_id = body["output"]["task_id"]

        code, body = call("update_status", {
            "caller_token": "token-a", "task_id": task_id, "status": "done",
        }, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE")
        self.assertNotIn("task.status_changed", event_types(self.ledger))

    def test_a_monitor_gets_forbidden_role_on_every_write(self):
        self.seed_member("team_x", "mem_mon", "Monitor", "monitor")
        self.seed_member("team_x", "mem_a", "Worker A", "worker")
        credential_event(self.ledger, "mem_mon", "token-mon")
        for op, payload in (
            ("assign_task", {"member_id": "mem_mon", "title": "Spy task"}),
            ("update_status", {"task_id": "task_1", "status": "done"}),
            ("update_progress", {"task_id": "task_1", "progress": 50}),
        ):
            code, body = call(op, {"caller_token": "token-mon", **payload},
                              self.ledger)
            self.assertEqual(code, 1, body)
            self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE", op)
        self.assertNotIn("task.assigned", event_types(self.ledger))

    def test_an_unknown_caller_token_is_unauthenticated(self):
        self.seed_member("team_x", "mem_a", "Worker A", "worker")
        code, body = call("assign_task", {
            "caller_token": "garbage", "member_id": "mem_a", "title": "X",
        }, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "UNAUTHENTICATED")
        self.assertNotIn("task.assigned", event_types(self.ledger))

    # -- update_progress ------------------------------------------------------

    def test_a_worker_sets_progress_on_its_own_task(self):
        task_id, token = self.worker_with_task()
        code, body = call("update_progress", {
            "caller_token": token, "task_id": task_id, "progress": 55,
        }, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"], {"task_id": task_id, "progress": 55})
        changed = [e for e in read_events(self.ledger)
                   if e.get("type") == "task.progress_changed"]
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0]["progress"], 55)

    def test_progress_out_of_range_is_rejected(self):
        task_id, token = self.worker_with_task()
        for bad in (101, -1):
            code, body = call("update_progress", {
                "caller_token": token, "task_id": task_id, "progress": bad,
            }, self.ledger)
            self.assertEqual(body["error"]["code"], "BAD_INPUT", f"progress={bad}")
            self.assertNotEqual(code, 0, f"progress={bad}")
        self.assertNotIn("task.progress_changed", event_types(self.ledger))

    # -- the fold round-trip --------------------------------------------------

    def test_the_events_this_module_writes_fold_into_the_org_tree(self):
        """Write events through this module's service, project them with
        org-project as a process, and assert the Org shows the final state.

        No cross-module imports: org-project runs as a process over the wire
        contract, the same way the app runtime calls it.
        """
        sys.path.insert(0, os.path.join(MODULE_DIR, "src"))
        try:
            from adapters import JsonlLedger, TimeOrderedIds
            from log import NullLogger
            from service import TaskMutateService
        finally:
            sys.path.pop(0)

        self.seed_member("team_x", "mem_a", "Worker A", "worker")
        credential_event(self.ledger, "mem_a", "token-a")

        ledger = JsonlLedger(self.ledger)
        service = TaskMutateService(ledger=ledger, clock=FakeClock(),
                                    ids=TimeOrderedIds(), log=NullLogger())
        task_id = service.assign_task({
            "caller_token": "token-a", "member_id": "mem_a",
            "title": "Round-trip task", "priority": "high", "due": "2h",
        })["task_id"]
        service.update_status({
            "caller_token": "token-a", "task_id": task_id,
            "status": "in-progress",
        })
        service.update_progress({
            "caller_token": "token-a", "task_id": task_id, "progress": 70,
        })
        service.update_status({
            "caller_token": "token-a", "task_id": task_id, "status": "done",
        })

        request = {
            "contract": "1.0", "callId": "round-trip",
            "moduleId": ORG_PROJECT_ID, "op": "run",
            "input": {"facts": read_events(self.ledger), "today": TODAY},
            "context": {"cwd": os.path.dirname(ORG_PROJECT_MAIN), "env": {}},
        }
        proc = subprocess.run(
            ["python3", ORG_PROJECT_MAIN],
            input=json.dumps(request).encode("utf-8"),
            capture_output=True, timeout=30,
        )
        body = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(body["status"], "ok", body)
        member = body["output"]["teams"][0]["members"][0]
        self.assertEqual(member["id"], "mem_a")
        self.assertEqual(member["dailyGoal"], 1)
        self.assertEqual(member["dailyDone"], 1)
        task = member["tasks"][0]
        self.assertEqual(task["id"], task_id)
        self.assertEqual(task["status"], "done")
        self.assertEqual(task["progress"], 100)
        self.assertEqual(task["title"], "Round-trip task")
        self.assertEqual(task["priority"], "high")
        self.assertEqual(task["due"], "2h")


if __name__ == "__main__":
    unittest.main()
