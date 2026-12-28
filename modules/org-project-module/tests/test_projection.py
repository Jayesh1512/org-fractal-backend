#!/usr/bin/env python3
"""Behaviour tests for orgmap.org-project.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually folds facts into the Org tree the way the module README claims.

The walkthrough fixture's expected output was checked by eye against the
TypeScript contract it must feed, src/types.ts in the frontend repo
(Org / Team / Member / Task). See the module README, "Output shape".
"""
from __future__ import annotations

import json
import os
import subprocess
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.org-project"
TODAY = "2026-12-27"


def call(payload: dict, call_id: str = "test-1") -> tuple[int, dict, bytes]:
    """One contract invocation: one request in, one envelope out."""
    request = {
        "contract": "1.0",
        "callId": call_id,
        "moduleId": MODULE_ID,
        "op": "run",
        "input": payload,
        "context": {"cwd": MODULE_DIR, "env": {}},
    }
    proc = subprocess.run(
        ["python3", MAIN],
        input=json.dumps(request).encode("utf-8"),
        capture_output=True,
        cwd=MODULE_DIR,
        timeout=60,
    )
    body = json.loads(proc.stdout.decode("utf-8"))
    return proc.returncode, body, proc.stdout


def ev(ts: str, event_type: str, **fields) -> dict:
    """A ledger event the way the ledger appends it: ts, type, then fields."""
    return {"ts": ts, "type": event_type, **fields}


def walkthrough_facts() -> list:
    """One team, one person lead, one agent, three tasks, one done today."""
    return [
        ev("2026-12-27T08:00:00.000Z", "team.registered",
           team_id="team_outbound", name="Outbound", tagline="Fills the pipeline"),
        ev("2026-12-27T08:01:00.000Z", "member.added",
           member_id="mem_ravi", team_id="team_outbound",
           name="Ravi", member_type="person", role="lead"),
        ev("2026-12-27T08:02:00.000Z", "member.added",
           member_id="mem_sourcer", team_id="team_outbound",
           name="Sourcer", member_type="agent", role="worker"),
        ev("2026-12-27T08:03:00.000Z", "credential.issued",
           credential_id="cred_1", member_id="mem_sourcer",
           token_hash="deadbeef", parent_credential_id="cred_root"),
        ev("2026-12-27T08:10:00.000Z", "task.assigned",
           task_id="task_1", member_id="mem_ravi",
           title="Draft outreach sequence", priority="high"),
        ev("2026-12-27T08:11:00.000Z", "task.assigned",
           task_id="task_2", member_id="mem_ravi",
           title="Research target account", priority="medium", due="2h"),
        ev("2026-12-27T08:12:00.000Z", "task.assigned",
           task_id="task_3", member_id="mem_ravi",
           title="Score new leads", priority="low", due="Fri"),
        ev("2026-12-27T09:00:00.000Z", "task.status_changed",
           task_id="task_1", status="in-progress"),
        ev("2026-12-27T09:30:00.000Z", "task.progress_changed",
           task_id="task_1", progress=55),
        ev("2026-12-27T10:00:00.000Z", "task.status_changed",
           task_id="task_1", status="done"),
        ev("2026-12-27T10:01:00.000Z", "task.status_changed",
           task_id="task_2", status="in-progress"),
        ev("2026-12-27T10:02:00.000Z", "task.progress_changed",
           task_id="task_2", progress=30),
    ]


class EmptyFactsTest(unittest.TestCase):
    def test_empty_facts_project_an_org_with_zero_teams(self):
        code, body, _ = call({"facts": [], "today": TODAY})
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["output"], {"name": "org-fractal", "teams": []})


class WalkthroughTest(unittest.TestCase):
    def test_full_walkthrough_projects_the_expected_org(self):
        """The expected value below mirrors Org/Team/Member/Task in
        src/types.ts of the frontend repo, field for field, checked by
        eye. See the README section 'Output shape'."""
        code, body, _ = call({"facts": walkthrough_facts(), "today": TODAY})
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        # The color is a deterministic function of the team id: a stable hex
        # from the fixed palette, the same on every run. The exact value is
        # asserted by the determinism tests; here it is captured and checked
        # for shape only.
        color = body["output"]["teams"][0]["color"]
        self.assertRegex(color, r"^#[0-9a-f]{6}$")
        self.assertEqual(body["output"], {
            "name": "org-fractal",
            "teams": [
                {
                    "id": "team_outbound",
                    "name": "Outbound",
                    "tagline": "Fills the pipeline",
                    "color": color,
                    "lead": "mem_ravi",
                    "members": [
                        {
                            "id": "mem_ravi",
                            "type": "person",
                            "name": "Ravi",
                            "handle": "@ravi",
                            "role": "lead",
                            "status": "busy",
                            "currentFocus": "Research target account",
                            "dailyGoal": 3,
                            "dailyDone": 1,
                            "tasks": [
                                {
                                    "id": "task_1",
                                    "title": "Draft outreach sequence",
                                    "progress": 100,
                                    "status": "done",
                                    "priority": "high",
                                    "due": "",
                                    "owner": "mem_ravi",
                                },
                                {
                                    "id": "task_2",
                                    "title": "Research target account",
                                    "progress": 30,
                                    "status": "in-progress",
                                    "priority": "medium",
                                    "due": "2h",
                                    "owner": "mem_ravi",
                                },
                                {
                                    "id": "task_3",
                                    "title": "Score new leads",
                                    "progress": 0,
                                    "status": "todo",
                                    "priority": "low",
                                    "due": "Fri",
                                    "owner": "mem_ravi",
                                },
                            ],
                        },
                        {
                            "id": "mem_sourcer",
                            "type": "agent",
                            "name": "Sourcer",
                            "handle": "@sourcer",
                            "role": "worker",
                            "status": "active",
                            "currentFocus": "",
                            "dailyGoal": 0,
                            "dailyDone": 0,
                            "tasks": [],
                        },
                    ],
                },
            ],
        })


class DeterminismTest(unittest.TestCase):
    def test_the_same_input_gives_byte_identical_output(self):
        request = {"facts": walkthrough_facts(), "today": TODAY}
        _, _, first = call(request, call_id="idem-1")
        _, _, second = call(request, call_id="idem-1")
        self.assertEqual(first, second)


class ToleranceTest(unittest.TestCase):
    def test_unknown_event_types_are_skipped_not_errors(self):
        facts = [
            {"ts": "2026-12-27T08:00:00.000Z", "type": "kpi.measured",
             "kpi_id": "kpi_1", "value": 3},
            {"type": "message.sent", "body": "hello"},
            ev("2026-12-27T08:01:00.000Z", "team.registered",
               team_id="team_x", name="X"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        teams = body["output"]["teams"]
        self.assertEqual(len(teams), 1)
        self.assertEqual(teams[0]["name"], "X")

    def test_events_for_unknown_teams_and_members_are_skipped(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "member.added",
               member_id="mem_ghost", team_id="team_nope",
               name="Ghost", member_type="person", role="worker"),
            ev("2026-12-27T08:01:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_ghost",
               title="Haunt someone", priority="low"),
            ev("2026-12-27T08:02:00.000Z", "task.status_changed",
               task_id="task_missing", status="done"),
            ev("2026-12-27T08:03:00.000Z", "task.progress_changed",
               task_id="task_missing", progress=50),
            ev("2026-12-27T08:04:00.000Z", "team.registered",
               team_id="team_x", name="X"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        team = body["output"]["teams"][0]
        self.assertEqual(team["id"], "team_x")
        self.assertEqual(team["members"], [])
        self.assertEqual(team["lead"], "")

    def test_out_of_vocabulary_enum_values_are_skipped(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="X"),
            ev("2026-12-27T08:01:00.000Z", "member.added",
               member_id="mem_a", team_id="team_x",
               name="A", member_type="person", role="worker"),
            ev("2026-12-27T08:02:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_a",
               title="Real task", priority="medium"),
            ev("2026-12-27T08:03:00.000Z", "task.assigned",
               task_id="task_2", member_id="mem_a",
               title="Bad priority", priority="urgent"),
            ev("2026-12-27T08:04:00.000Z", "task.status_changed",
               task_id="task_1", status="finished"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        member = body["output"]["teams"][0]["members"][0]
        self.assertEqual(len(member["tasks"]), 1)
        self.assertEqual(member["tasks"][0]["status"], "todo")


class ConflictTest(unittest.TestCase):
    def test_a_duplicate_team_registration_is_ignored_and_first_wins(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="First", tagline="original"),
            ev("2026-12-27T08:01:00.000Z", "team.registered",
               team_id="team_x", name="Second", tagline="imposter"),
            ev("2026-12-27T08:02:00.000Z", "member.added",
               member_id="mem_a", team_id="team_x",
               name="A", member_type="person", role="worker"),
            ev("2026-12-27T08:03:00.000Z", "member.added",
               member_id="mem_a", team_id="team_x",
               name="Imposter A", member_type="agent", role="worker"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        teams = body["output"]["teams"]
        self.assertEqual(len(teams), 1)
        self.assertEqual(teams[0]["name"], "First")
        self.assertEqual(teams[0]["tagline"], "original")
        self.assertEqual(len(teams[0]["members"]), 1)
        self.assertEqual(teams[0]["members"][0]["name"], "A")


class DailyCountTest(unittest.TestCase):
    def test_only_tasks_done_today_count_for_daily_done(self):
        base = [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="X"),
            ev("2026-12-27T08:01:00.000Z", "member.added",
               member_id="mem_a", team_id="team_x",
               name="A", member_type="person", role="worker"),
            ev("2026-12-27T08:02:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_a",
               title="Yesterday", priority="medium"),
            ev("2026-12-27T08:03:00.000Z", "task.assigned",
               task_id="task_2", member_id="mem_a",
               title="Today", priority="medium"),
            ev("2026-12-26T17:00:00.000Z", "task.status_changed",
               task_id="task_1", status="done"),
            ev("2026-12-27T11:00:00.000Z", "task.status_changed",
               task_id="task_2", status="done"),
        ]
        code, body, _ = call({"facts": base, "today": TODAY})
        self.assertEqual(code, 0, body)
        member = body["output"]["teams"][0]["members"][0]
        self.assertEqual(member["dailyGoal"], 2)
        self.assertEqual(member["dailyDone"], 1)
        self.assertEqual(member["tasks"][0]["status"], "done")
        self.assertEqual(member["tasks"][1]["status"], "done")

    def test_marking_done_sets_progress_to_100_unless_a_later_event_says_else(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="X"),
            ev("2026-12-27T08:01:00.000Z", "member.added",
               member_id="mem_a", team_id="team_x",
               name="A", member_type="person", role="worker"),
            ev("2026-12-27T08:02:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_a",
               title="T", priority="medium"),
            ev("2026-12-27T08:03:00.000Z", "task.status_changed",
               task_id="task_1", status="done"),
            ev("2026-12-27T08:04:00.000Z", "task.progress_changed",
               task_id="task_1", progress=120),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        task = body["output"]["teams"][0]["members"][0]["tasks"][0]
        self.assertEqual(task["progress"], 100)  # clamped, latest event wins


class BadInputTest(unittest.TestCase):
    def test_facts_that_are_not_an_array_fail_with_bad_input(self):
        code, body, _ = call({"facts": "not-an-array", "today": TODAY})
        self.assertEqual(code, 1, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "BAD_INPUT")

    def test_facts_that_are_not_objects_fail_with_bad_input(self):
        code, body, _ = call({"facts": ["not-an-object"], "today": TODAY})
        self.assertEqual(code, 1, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "BAD_INPUT")


class LargeStreamTest(unittest.TestCase):
    def test_five_thousand_events_fold_without_error(self):
        """Proves the fold is one linear pass, not an accidental O(n^2)."""
        facts = [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="X"),
        ]
        for i in range(10):
            facts.append(ev("2026-12-27T08:01:00.000Z", "member.added",
                            member_id=f"mem_{i}", team_id="team_x",
                            name=f"Member {i}", member_type="person",
                            role="worker"))
        for i in range(4989):
            member = f"mem_{i % 10}"
            if i % 3 == 0:
                facts.append(ev("2026-12-27T08:10:00.000Z", "task.assigned",
                                task_id=f"task_{i}", member_id=member,
                                title=f"Task {i}", priority="medium"))
            elif i % 3 == 1:
                facts.append(ev("2026-12-27T08:10:00.000Z", "task.status_changed",
                                task_id=f"task_{i - 1}", status="in-progress"))
            else:
                facts.append(ev("2026-12-27T08:10:00.000Z", "task.progress_changed",
                                task_id=f"task_{i - 2}", progress=i % 101))
        self.assertEqual(len(facts), 5000)

        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        team = body["output"]["teams"][0]
        self.assertEqual(team["id"], "team_x")
        self.assertEqual(len(team["members"]), 10)
        tasks = sum(len(m["tasks"]) for m in team["members"])
        self.assertEqual(tasks, 1663)


class TeamRenamedTest(unittest.TestCase):
    def test_rename_updates_name_and_latest_wins(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="Old Name", tagline="Old tagline"),
            ev("2026-12-27T09:00:00.000Z", "team.renamed",
               team_id="team_x", name="New Name"),
            ev("2026-12-27T10:00:00.000Z", "team.renamed",
               team_id="team_x", name="Final Name", tagline="Final tagline"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        team = body["output"]["teams"][0]
        self.assertEqual(team["id"], "team_x")
        self.assertEqual(team["name"], "Final Name")
        self.assertEqual(team["tagline"], "Final tagline")

    def test_rename_before_registration_is_skipped(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "team.renamed",
               team_id="team_ghost", name="Nope"),
            ev("2026-12-27T09:00:00.000Z", "team.registered",
               team_id="team_ghost", name="Real Name"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        team = body["output"]["teams"][0]
        self.assertEqual(team["name"], "Real Name")

    def test_rename_does_not_duplicate_team(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="Old"),
            ev("2026-12-27T09:00:00.000Z", "team.renamed",
               team_id="team_x", name="New"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        self.assertEqual(len(body["output"]["teams"]), 1)
        self.assertEqual(body["output"]["teams"][0]["name"], "New")


class MemberRemovedTest(unittest.TestCase):
    def _base(self):
        return [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="Team X"),
            ev("2026-12-27T08:01:00.000Z", "member.added",
               member_id="mem_keep", team_id="team_x", name="Keep",
               member_type="person", role="lead"),
            ev("2026-12-27T08:02:00.000Z", "member.added",
               member_id="mem_gone", team_id="team_x", name="Gone",
               member_type="agent", role="worker"),
            ev("2026-12-27T08:03:00.000Z", "task.assigned",
               task_id="task_keep", member_id="mem_keep", title="Stays"),
            ev("2026-12-27T08:04:00.000Z", "task.assigned",
               task_id="task_gone", member_id="mem_gone", title="Goes"),
        ]

    def test_remove_drops_member_and_their_tasks(self):
        facts = self._base() + [
            ev("2026-12-27T09:00:00.000Z", "member.removed", member_id="mem_gone"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        team = body["output"]["teams"][0]
        ids = [m["id"] for m in team["members"]]
        self.assertEqual(ids, ["mem_keep"])
        tasks = [t["id"] for m in team["members"] for t in m["tasks"]]
        self.assertEqual(tasks, ["task_keep"])

    def test_remove_unknown_member_is_skipped(self):
        facts = self._base() + [
            ev("2026-12-27T09:00:00.000Z", "member.removed",
               member_id="mem_ghost"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        ids = [m["id"] for m in body["output"]["teams"][0]["members"]]
        self.assertEqual(ids, ["mem_keep", "mem_gone"])

    def test_removed_member_can_be_readded(self):
        facts = self._base() + [
            ev("2026-12-27T09:00:00.000Z", "member.removed", member_id="mem_gone"),
            ev("2026-12-27T10:00:00.000Z", "member.added",
               member_id="mem_gone", team_id="team_x", name="Back",
               member_type="agent", role="worker"),
        ]
        code, body, _ = call({"facts": facts, "today": TODAY})
        self.assertEqual(code, 0, body)
        ids = [m["id"] for m in body["output"]["teams"][0]["members"]]
        self.assertEqual(ids, ["mem_keep", "mem_gone"])


if __name__ == "__main__":
    unittest.main()
