#!/usr/bin/env python3
"""Behaviour tests for orgmap.mock-seed.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually authorizes the caller, seeds the demo dataset, and stays idempotent.

The ledger fixtures (root.bootstrap, credential.issued) are appended directly,
the way deploy tooling writes them. The fold round-trip talks to org-project as
a process over the wire contract, the same way the app runtime does: no
cross-module imports.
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
MODULE_ID = "orgmap.mock-seed"

# The sibling projector module, used as a process in the fold round-trip.
ORG_PROJECT_MAIN = os.path.join(
    os.path.dirname(MODULE_DIR), "org-project-module", "src", "main.py")
ORG_PROJECT_ID = "orgmap.org-project"

# The demo dataset lives in src/demo_data.py; the round-trip asserts the
# projection matches it field for field.
sys.path.insert(0, os.path.join(MODULE_DIR, "src"))
from demo_data import DEMO_TEAMS  # noqa: E402

ROOT_TOKEN = "root-token-smoke-test"
TODAY = "2026-01-01"

DATASET_TEAMS = len(DEMO_TEAMS)
DATASET_MEMBERS = sum(len(t["members"]) for t in DEMO_TEAMS)
DATASET_TASKS = sum(len(m["tasks"]) for t in DEMO_TEAMS
                    for m in t["members"])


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


def credential_event(ledger_path: str, member_id: str, token: str) -> None:
    """Issue a credential the way agent-auth would, hash only."""
    append_events(ledger_path, [{
        "ts": "2026-01-01T00:00:00.000Z", "type": "credential.issued",
        "credential_id": f"cred_{member_id}", "member_id": member_id,
        "token_hash": digest(token), "parent_credential_id": "cred_root",
    }])


class MockSeedTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mock-seed-smoke-")
        self.ledger = os.path.join(self._tmp.name, "ledger.jsonl")
        # Deploy-time step: the ledger learns the root admin's token hash.
        append_events(self.ledger, [{
            "ts": "2026-01-01T00:00:00.000Z", "type": "root.bootstrap",
            "admin_id": "root", "credential_id": "cred_root",
            "token_hash": digest(ROOT_TOKEN),
        }])
        self.addCleanup(self._tmp.cleanup)

    # -- run ----------------------------------------------------------------

    def test_run_pings_and_echoes_callid(self):
        code, body = call("run", {"callId": "hello-42"}, self.ledger,
                          call_id="ping-abc")
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["callId"], "ping-abc")
        self.assertEqual(body["output"], {"ok": True, "echoed": "hello-42"})
        self.assertEqual(len(read_events(self.ledger)), 1)  # only the fixture

    # -- seed ---------------------------------------------------------------

    def test_seed_on_an_empty_ledger_writes_the_demo_dataset(self):
        code, body = call("seed", {"caller_token": ROOT_TOKEN}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        out = body["output"]
        self.assertTrue(out["seeded"])
        self.assertEqual(out["teams"], DATASET_TEAMS)
        self.assertEqual(out["members"], DATASET_MEMBERS)
        self.assertEqual(out["tasks"], DATASET_TASKS)

        events = read_events(self.ledger)
        self.assertEqual(events[-1]["type"], "seed.marker")
        self.assertEqual(out["events"], len(events) - 1)  # fixture minus root.bootstrap
        types = [e["type"] for e in events]
        self.assertEqual(types.count("team.registered"), DATASET_TEAMS)
        self.assertEqual(types.count("member.added"), DATASET_MEMBERS)
        self.assertEqual(types.count("task.assigned"), DATASET_TASKS)
        self.assertEqual(types.count("seed.marker"), 1)
        self.assertEqual(types[0], "root.bootstrap")  # existing facts stay first

    def test_every_seeded_task_reaches_its_mockdata_status_and_progress(self):
        _, body = call("seed", {"caller_token": ROOT_TOKEN}, self.ledger)
        self.assertEqual(body["status"], "ok", body)

        folded: dict = {}
        for event in read_events(self.ledger):
            task_id = event.get("task_id")
            etype = event.get("type")
            if etype == "task.assigned":
                folded[task_id] = {"status": "todo", "progress": 0}
            elif etype == "task.status_changed" and task_id in folded:
                folded[task_id]["status"] = event["status"]
                if event["status"] == "done":
                    folded[task_id]["progress"] = 100
            elif etype == "task.progress_changed" and task_id in folded:
                folded[task_id]["progress"] = event["progress"]

        for team in DEMO_TEAMS:
            for member in team["members"]:
                for position, task in enumerate(member["tasks"], start=1):
                    task_id = (
                        f"task-{member['name'].lower().replace(' ', '-')}"
                        f"-{position}"
                    )
                    self.assertEqual(folded[task_id]["status"], task["status"],
                                     task_id)
                    self.assertEqual(folded[task_id]["progress"],
                                     task["progress"], task_id)

    def test_attribution_names_the_caller_on_every_seeded_event(self):
        _, body = call("seed", {"caller_token": ROOT_TOKEN}, self.ledger)
        self.assertEqual(body["status"], "ok", body)
        for event in read_events(self.ledger):
            etype = event.get("type")
            if etype == "team.registered":
                self.assertEqual(event.get("registered_by"), "root")
            elif etype == "member.added":
                self.assertEqual(event.get("added_by"), "root")
            elif etype in ("task.assigned", "task.status_changed",
                           "task.progress_changed", "seed.marker"):
                by = event.get("assigned_by") or event.get("changed_by") \
                    or event.get("seeded_by")
                self.assertEqual(by, "root", etype)

    def test_reseeding_a_seeded_ledger_returns_already_seeded(self):
        _, first = call("seed", {"caller_token": ROOT_TOKEN}, self.ledger)
        self.assertTrue(first["output"]["seeded"], first)
        count = len(read_events(self.ledger))

        code, body = call("seed", {"caller_token": ROOT_TOKEN}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"], {"seeded": False,
                                          "reason": "ALREADY_SEEDED"})
        self.assertEqual(len(read_events(self.ledger)), count)

    def test_seeding_completes_a_partial_seed(self):
        """A crash mid-seed leaves events without a marker; the next seed call
        skips the facts already written and finishes the job."""
        append_events(self.ledger, [{
            "ts": "2026-01-01T00:00:00.000Z", "type": "team.registered",
            "team_id": "team-ravi", "name": "Ravi",
            "tagline": "Outbound pipeline", "registered_by": "root",
        }])

        code, body = call("seed", {"caller_token": ROOT_TOKEN}, self.ledger)
        self.assertEqual(code, 0, body)
        self.assertTrue(body["output"]["seeded"], body)

        events = read_events(self.ledger)
        teams = [e for e in events if e.get("type") == "team.registered"]
        self.assertEqual(len(teams), DATASET_TEAMS)  # Ravi not duplicated
        self.assertEqual([e["team_id"] for e in teams],
                         ["team-ravi", "team-inbound", "team-outbound-team"])
        members = [e for e in events if e.get("type") == "member.added"]
        self.assertEqual(len(members), DATASET_MEMBERS)
        self.assertEqual(events[-1]["type"], "seed.marker")

    def test_a_non_admin_is_refused_with_forbidden_role(self):
        append_events(self.ledger, [{
            "ts": "2026-01-01T00:00:00.000Z", "type": "team.registered",
            "team_id": "team_x", "name": "Team X", "tagline": "",
        }, {
            "ts": "2026-01-01T00:00:00.000Z", "type": "member.added",
            "member_id": "mem_a", "team_id": "team_x", "name": "Worker A",
            "member_type": "agent", "role": "worker",
        }])
        credential_event(self.ledger, "mem_a", "token-a")

        code, body = call("seed", {"caller_token": "token-a"}, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE")
        # Nothing was appended: only the four fixture events exist.
        self.assertEqual(len(read_events(self.ledger)), 4)

    def test_an_unknown_caller_token_is_unauthenticated(self):
        code, body = call("seed", {"caller_token": "garbage"}, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "UNAUTHENTICATED")
        self.assertEqual(len(read_events(self.ledger)), 1)

    # -- reset ----------------------------------------------------------------

    def test_reset_is_refused_with_reset_unsupported(self):
        code, body = call("reset", {"caller_token": ROOT_TOKEN}, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "RESET_UNSUPPORTED")
        self.assertEqual(len(read_events(self.ledger)), 1)  # nothing changed

    def test_reset_demands_an_admin_token(self):
        append_events(self.ledger, [{
            "ts": "2026-01-01T00:00:00.000Z", "type": "team.registered",
            "team_id": "team_x", "name": "Team X", "tagline": "",
        }, {
            "ts": "2026-01-01T00:00:00.000Z", "type": "member.added",
            "member_id": "mem_a", "team_id": "team_x", "name": "Worker A",
            "member_type": "agent", "role": "worker",
        }])
        credential_event(self.ledger, "mem_a", "token-a")

        code, body = call("reset", {"caller_token": "token-a"}, self.ledger)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE")

    # -- the fold round-trip --------------------------------------------------

    def test_the_seeded_ledger_projects_into_the_demo_org(self):
        """Seed through the module as a process, then run org-project as a
        process over the events and assert the Org shows the demo org:
        3 teams named Ravi, JC and JS, with every member and every task at
        its mockData status and progress.

        No cross-module imports: org-project runs over the wire contract,
        the same way the app runtime calls it.
        """
        _, seeded = call("seed", {"caller_token": ROOT_TOKEN}, self.ledger)
        self.assertEqual(seeded["status"], "ok", seeded)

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

        org = body["output"]
        self.assertEqual(len(org["teams"]), DATASET_TEAMS)
        self.assertEqual([t["name"] for t in org["teams"]],
                         [t["name"] for t in DEMO_TEAMS])

        for demo_team, team in zip(DEMO_TEAMS, org["teams"]):
            self.assertEqual(team["tagline"], demo_team["tagline"])
            self.assertEqual(len(team["members"]), len(demo_team["members"]))
            for demo_member, member in zip(demo_team["members"], team["members"]):
                self.assertEqual(member["name"], demo_member["name"])
                self.assertEqual(member["type"], demo_member["type"])
                self.assertEqual(member["role"], demo_member["role"])
                self.assertEqual(len(member["tasks"]), len(demo_member["tasks"]))
                for position, (demo_task, task) in enumerate(
                        zip(demo_member["tasks"], member["tasks"]), start=1):
                    self.assertEqual(task["title"], demo_task["title"])
                    self.assertEqual(task["status"], demo_task["status"])
                    self.assertEqual(task["progress"], demo_task["progress"])
                    self.assertEqual(task["priority"], demo_task["priority"])
                    self.assertEqual(task["due"], demo_task["due"])
                    self.assertEqual(task["id"],
                                     f"task-{demo_member['name'].lower().replace(' ', '-')}-{position}")

        # Lead roles survive the fold: each demo team's "Team lead" is first.
        for team in org["teams"]:
            self.assertEqual(team["lead"], team["members"][0]["id"])


if __name__ == "__main__":
    unittest.main()
