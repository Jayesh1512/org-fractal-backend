#!/usr/bin/env python3
"""Behaviour tests for orgmap.activity-feed.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually renders the feed the way the module README claims.

The walkthrough fixture is copied from
modules/org-project-module/tests/test_projection.py (never imported across
modules), so the feed below is the activity stream of the same ledger the
read path's other tests fold.
"""
from __future__ import annotations

import json
import os
import subprocess
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.activity-feed"
ACTOR_NAMES = {"mem_ravi": "Ravi", "mem_sourcer": "Sourcer"}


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
    """One team, two members, three tasks, one done today. Copied from the
    org-project walkthrough fixture."""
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


def render(facts: list, **extra) -> list:
    payload = {"facts": facts, "actor_names": ACTOR_NAMES, **extra}
    code, body, _ = call(payload)
    assert code == 0, body
    return body["output"]["items"]


class EmptyFactsTest(unittest.TestCase):
    def test_empty_facts_render_an_empty_feed(self):
        items = render([])
        self.assertEqual(items, [])


class MessageFormTest(unittest.TestCase):
    """One test per known kind: the exact message and the ids it carries."""

    def test_team_registered(self):
        items = render([ev("2026-12-27T08:00:00.000Z", "team.registered",
                           team_id="team_outbound", name="Outbound")])
        self.assertEqual(items, [{
            "ts": "2026-12-27T08:00:00.000Z", "kind": "team.registered",
            "message": "team Outbound registered", "team_id": "team_outbound",
        }])

    def test_team_renamed(self):
        items = render([ev("2026-12-27T08:00:00.000Z", "team.renamed",
                           team_id="team_outbound", name="Outbound Team")])
        self.assertEqual(items, [{
            "ts": "2026-12-27T08:00:00.000Z", "kind": "team.renamed",
            "message": "team team_outbound renamed to Outbound Team",
            "team_id": "team_outbound",
        }])

    def test_member_added(self):
        items = render([ev("2026-12-27T08:01:00.000Z", "member.added",
                           member_id="mem_ravi", team_id="team_outbound",
                           name="Ravi", member_type="person", role="lead")])
        self.assertEqual(items, [{
            "ts": "2026-12-27T08:01:00.000Z", "kind": "member.added",
            "message": "Ravi joined team team_outbound",
            "member_id": "mem_ravi", "team_id": "team_outbound",
        }])

    def test_member_removed(self):
        items = render([ev("2026-12-27T08:03:00.000Z", "member.removed",
                           member_id="mem_gone", team_id="team_x", name="Gone")])
        self.assertEqual(items, [{
            "ts": "2026-12-27T08:03:00.000Z", "kind": "member.removed",
            "message": "Gone left team team_x",
            "member_id": "mem_gone", "team_id": "team_x",
        }])

    def test_task_assigned(self):
        items = render([ev("2026-12-27T08:10:00.000Z", "task.assigned",
                           task_id="task_1", member_id="mem_ravi",
                           title="Draft outreach sequence", priority="high")])
        self.assertEqual(items, [{
            "ts": "2026-12-27T08:10:00.000Z", "kind": "task.assigned",
            "message": "task 'Draft outreach sequence' assigned to Ravi",
            "member_id": "mem_ravi", "task_id": "task_1",
        }])

    def test_task_status_changed(self):
        """The status event carries no title: it is looked up from the
        task.assigned that created the task."""
        items = render([
            ev("2026-12-27T08:10:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_ravi",
               title="Draft outreach sequence", priority="high"),
            ev("2026-12-27T10:00:00.000Z", "task.status_changed",
               task_id="task_1", status="done"),
        ])
        self.assertEqual(items[0], {
            "ts": "2026-12-27T10:00:00.000Z", "kind": "task.status_changed",
            "message": "task 'Draft outreach sequence' moved to done",
            "task_id": "task_1",
        })

    def test_task_progress_changed(self):
        items = render([
            ev("2026-12-27T08:10:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_ravi",
               title="Draft outreach sequence", priority="high"),
            ev("2026-12-27T09:30:00.000Z", "task.progress_changed",
               task_id="task_1", progress=50),
        ])
        self.assertEqual(items[0], {
            "ts": "2026-12-27T09:30:00.000Z", "kind": "task.progress_changed",
            "message": "task 'Draft outreach sequence' at 50 percent",
            "task_id": "task_1",
        })

    def test_credential_issued(self):
        items = render([ev("2026-12-27T08:03:00.000Z", "credential.issued",
                           credential_id="cred_1", member_id="mem_ravi",
                           token_hash="deadbeef",
                           parent_credential_id="cred_root")])
        self.assertEqual(items, [{
            "ts": "2026-12-27T08:03:00.000Z", "kind": "credential.issued",
            "message": "credentials issued for Ravi",
            "member_id": "mem_ravi",
        }])


class NameResolutionTest(unittest.TestCase):
    def test_without_actor_names_the_id_is_the_fallback(self):
        items = render([ev("2026-12-27T08:01:00.000Z", "member.added",
                           member_id="mem_ravi", team_id="team_outbound",
                           name="Ravi", member_type="person", role="lead")],
                       actor_names={})
        self.assertEqual(items[0]["message"], "mem_ravi joined team team_outbound")

    def test_an_empty_or_non_string_mapping_value_falls_back_to_the_id(self):
        items = render([ev("2026-12-27T08:03:00.000Z", "credential.issued",
                           member_id="mem_ravi"),],
                       actor_names={"mem_ravi": ""})
        self.assertEqual(items[0]["message"], "credentials issued for mem_ravi")

    def test_a_member_without_a_mapping_falls_back_to_the_id(self):
        items = render([ev("2026-12-27T08:03:00.000Z", "credential.issued",
                           member_id="mem_ravi")],
                       actor_names={"mem_sourcer": "Sourcer"})
        self.assertEqual(items[0]["message"], "credentials issued for mem_ravi")


class WalkthroughTest(unittest.TestCase):
    def test_the_full_walkthrough_renders_newest_first(self):
        items = render(walkthrough_facts())
        self.assertEqual([item["message"] for item in items], [
            "task 'Research target account' at 30 percent",
            "task 'Research target account' moved to in-progress",
            "task 'Draft outreach sequence' moved to done",
            "task 'Draft outreach sequence' at 55 percent",
            "task 'Draft outreach sequence' moved to in-progress",
            "task 'Score new leads' assigned to Ravi",
            "task 'Research target account' assigned to Ravi",
            "task 'Draft outreach sequence' assigned to Ravi",
            "credentials issued for Sourcer",
            "Sourcer joined team team_outbound",
            "Ravi joined team team_outbound",
            "team Outbound registered",
        ])

    def test_events_with_ts_out_of_order_still_render_newest_first(self):
        """The ledger is normally append-ordered; the feed must not depend on
        it. An event appended early but timestamped late sorts late."""
        facts = [
            ev("2026-12-27T10:00:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_ravi", title="T1"),
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_outbound", name="Outbound"),
        ]
        items = render(facts)
        self.assertEqual([item["kind"] for item in items],
                         ["task.assigned", "team.registered"])

    def test_events_with_equal_ts_keep_the_append_order_later_first(self):
        """A tie is not a licence to shuffle: the later append happened after
        the earlier one, so it is the newer fact."""
        facts = [
            ev("2026-12-27T09:00:00.000Z", "task.status_changed",
               task_id="task_1", status="in-progress"),
            ev("2026-12-27T09:00:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_ravi", title="T1"),
        ]
        items = render(facts)
        self.assertEqual([item["kind"] for item in items],
                         ["task.assigned", "task.status_changed"])


class LimitTest(unittest.TestCase):
    def test_limit_returns_the_newest_n_items(self):
        items = render(walkthrough_facts(), limit=3)
        self.assertEqual([item["message"] for item in items], [
            "task 'Research target account' at 30 percent",
            "task 'Research target account' moved to in-progress",
            "task 'Draft outreach sequence' moved to done",
        ])

    def test_the_default_limit_is_20(self):
        facts = [ev(f"2026-12-27T09:{i // 60:02d}:{i % 60:02d}.000Z",
                    "team.registered", team_id=f"team_{i}", name=f"T{i}")
                 for i in range(25)]
        items = render(facts)
        self.assertEqual(len(items), 20)
        self.assertEqual(items[0]["team_id"], "team_24")  # newest first

    def test_limit_is_capped_at_200(self):
        facts = [ev(f"2026-12-27T09:{i // 60:02d}:{i % 60:02d}.000Z",
                    "team.registered", team_id=f"team_{i}", name=f"T{i}")
                 for i in range(210)]
        items = render(facts, limit=500)
        self.assertEqual(len(items), 200)

    def test_an_out_of_range_limit_clamps_instead_of_erroring(self):
        """A negative limit means 'show nothing', not 'caller is broken': the
        range is a cap, not a validation rule."""
        items = render(walkthrough_facts(), limit=-5)
        self.assertEqual(items, [])


class ToleranceTest(unittest.TestCase):
    def test_unknown_event_kinds_are_skipped_not_errors(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "kpi.measured",
               kpi_id="kpi_1", value=3),
            {"type": "message.sent", "body": "hello"},
            ev("2026-12-27T08:01:00.000Z", "team.registered",
               team_id="team_x", name="X"),
        ]
        items = render(facts)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["kind"], "team.registered")

    def test_a_known_kind_missing_its_required_id_is_skipped(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "task.status_changed",
               status="done"),  # no task_id
            ev("2026-12-27T08:01:00.000Z", "credential.issued",
               credential_id="cred_1"),  # no member_id
            ev("2026-12-27T08:02:00.000Z", "team.registered",
               team_id="team_x", name="X"),
        ]
        items = render(facts)
        self.assertEqual([item["kind"] for item in items], ["team.registered"])

    def test_an_event_without_a_ts_sorts_last_and_echoes_an_empty_ts(self):
        facts = [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="X"),
            {"type": "member.added", "member_id": "mem_a",
             "team_id": "team_x", "name": "A", "member_type": "person",
             "role": "worker"},
        ]
        items = render(facts)
        self.assertEqual([item["ts"] for item in items],
                         ["2026-12-27T08:00:00.000Z", ""])


class DeterminismTest(unittest.TestCase):
    def test_the_same_input_gives_byte_identical_output(self):
        request = {"facts": walkthrough_facts(), "actor_names": ACTOR_NAMES}
        _, _, first = call(request, call_id="idem-1")
        _, _, second = call(request, call_id="idem-1")
        self.assertEqual(first, second)


class BadInputTest(unittest.TestCase):
    def assert_bad_input(self, payload: dict, exit_code: int):
        code, body, _ = call(payload)
        self.assertEqual(code, exit_code, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "BAD_INPUT")

    def test_facts_that_are_not_an_array_fail_with_bad_input(self):
        self.assert_bad_input({"facts": "not-an-array"}, 1)

    def test_facts_that_are_not_objects_fail_with_bad_input(self):
        self.assert_bad_input({"facts": ["not-an-object"]}, 1)

    def test_a_non_integer_limit_fails_with_bad_input(self):
        self.assert_bad_input({"facts": [], "limit": "all"}, 1)

    def test_a_boolean_limit_fails_with_bad_input(self):
        """A bool is an int in Python but not on the wire: true is not a 1."""
        self.assert_bad_input({"facts": [], "limit": True}, 1)

    def test_actor_names_that_are_not_an_object_fail_with_bad_input(self):
        self.assert_bad_input({"facts": [], "actor_names": ["Ravi"]}, 1)

    def test_missing_facts_fail_as_bad_input(self):
        """A missing required field is caught by the boundary schema check,
        which is a usage refusal: exit 2, code BAD_INPUT (CONVENTIONS 9.4)."""
        self.assert_bad_input({"limit": 5}, 2)


if __name__ == "__main__":
    unittest.main()
