#!/usr/bin/env python3
"""Behaviour tests for orgmap.kpi-eval.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually evaluates KPIs the way the module README claims.

The walkthrough fixture below is copied from
modules/org-project-module/tests/test_projection.py (never imported across
modules), so the expected numbers describe the same ledger the read path's
other tests fold. Its fold rules are the ones this module must mirror.
"""
from __future__ import annotations

import json
import os
import subprocess
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.kpi-eval"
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


def kpi(kpi_id: str, metric: str, target, window_days: int = 1) -> dict:
    return {
        "kpi_id": kpi_id,
        "name": f"KPI {kpi_id}",
        "metric": metric,
        "target": target,
        "window_days": window_days,
    }


def walkthrough_facts() -> list:
    """One team, two members, three tasks for mem_ravi: one done today at
    100, one in progress at 30, one todo at 0. Copied from the org-project
    walkthrough fixture."""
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


def eval_one(facts: list, one_kpi: dict, **scope) -> tuple[int, dict]:
    """Evaluate a single KPI and return (exit code, its result row)."""
    payload = {"facts": facts, "kpis": [one_kpi], "today": TODAY, **scope}
    code, body, _ = call(payload)
    if code != 0:
        return code, body
    results = body["output"]["results"]
    return code, results[0]


class NoKpisTest(unittest.TestCase):
    def test_no_kpis_give_empty_results(self):
        code, body, _ = call({"facts": walkthrough_facts(), "kpis": [],
                              "member_id": "mem_ravi", "today": TODAY})
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["output"], {"results": []})


class MetricHappyPathTest(unittest.TestCase):
    """Each metric over the walkthrough facts, mem_ravi's three tasks:
    task_1 done today at 100, task_2 in progress at 30, task_3 todo at 0."""

    def test_tasks_done_in_window_counts_todays_done(self):
        code, result = eval_one(walkthrough_facts(),
                                kpi("k1", "tasks_done_in_window", 1),
                                member_id="mem_ravi")
        self.assertEqual(code, 0)
        self.assertEqual(result, {
            "kpi_id": "k1", "metric": "tasks_done_in_window",
            "value": 1, "target": 1, "met": True, "attainment": 1.0,
        })

    def test_daily_completion_ratio_is_daily_done_over_daily_goal(self):
        code, result = eval_one(walkthrough_facts(),
                                kpi("k1", "daily_completion_ratio", 0.5),
                                member_id="mem_ravi")
        self.assertEqual(code, 0)
        self.assertEqual(result, {
            "kpi_id": "k1", "metric": "daily_completion_ratio",
            "value": 0.3333, "target": 0.5, "met": False, "attainment": 0.6666,
        })

    def test_blocked_ratio_counts_currently_blocked_tasks(self):
        code, result = eval_one(walkthrough_facts(),
                                kpi("k1", "blocked_ratio", 0.5),
                                member_id="mem_ravi")
        self.assertEqual(code, 0)
        self.assertEqual(result, {
            "kpi_id": "k1", "metric": "blocked_ratio",
            "value": 0.0, "target": 0.5, "met": False, "attainment": 0.0,
        })

    def test_avg_progress_is_the_mean_current_progress(self):
        code, result = eval_one(walkthrough_facts(),
                                kpi("k1", "avg_progress", 40),
                                member_id="mem_ravi")
        self.assertEqual(code, 0)
        self.assertEqual(result, {
            "kpi_id": "k1", "metric": "avg_progress",
            "value": 43.3333, "target": 40, "met": True, "attainment": 1.0,
        })


class WindowTest(unittest.TestCase):
    def done_facts(self, done_ts: str) -> list:
        return [
            ev("2026-12-01T08:00:00.000Z", "team.registered",
               team_id="team_x", name="X"),
            ev("2026-12-01T08:01:00.000Z", "member.added",
               member_id="mem_a", team_id="team_x",
               name="A", member_type="person", role="worker"),
            ev("2026-12-01T08:02:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_a", title="T1"),
            ev(done_ts, "task.status_changed", task_id="task_1", status="done"),
        ]

    def test_an_event_exactly_window_days_old_counts(self):
        facts = self.done_facts("2026-12-20T14:00:00.000Z")  # 7 days before today
        code, result = eval_one(facts, kpi("k1", "tasks_done_in_window", 1,
                                           window_days=7),
                                member_id="mem_a")
        self.assertEqual(code, 0)
        self.assertEqual(result["value"], 1)

    def test_an_event_one_day_past_the_window_does_not_count(self):
        facts = self.done_facts("2026-12-19T14:00:00.000Z")  # 8 days before today
        code, result = eval_one(facts, kpi("k1", "tasks_done_in_window", 1,
                                           window_days=7),
                                member_id="mem_a")
        self.assertEqual(code, 0)
        self.assertEqual(result["value"], 0)
        self.assertFalse(result["met"])

    def test_a_done_before_today_counts_for_the_window_but_not_the_ratio(self):
        """Today-only rule: yesterday's done sits inside a 7-day window but is
        not today's completion, so the two metrics disagree on purpose."""
        facts = self.done_facts("2026-12-26T17:00:00.000Z")
        code, done_result = eval_one(facts, kpi("k1", "tasks_done_in_window", 1,
                                                window_days=7),
                                     member_id="mem_a")
        code, ratio_result = eval_one(facts, kpi("k2", "daily_completion_ratio", 1,
                                                 window_days=7),
                                      member_id="mem_a")
        self.assertEqual(code, 0)
        self.assertEqual(done_result["value"], 1)
        self.assertEqual(ratio_result["value"], 0.0)


class ScopeTest(unittest.TestCase):
    def team_facts(self) -> list:
        return [
            ev("2026-12-27T08:00:00.000Z", "team.registered",
               team_id="team_x", name="X"),
            ev("2026-12-27T08:01:00.000Z", "member.added",
               member_id="mem_a", team_id="team_x",
               name="A", member_type="person", role="worker"),
            ev("2026-12-27T08:02:00.000Z", "member.added",
               member_id="mem_b", team_id="team_x",
               name="B", member_type="agent", role="worker"),
            ev("2026-12-27T08:03:00.000Z", "task.assigned",
               task_id="task_1", member_id="mem_a", title="T1"),
            ev("2026-12-27T08:04:00.000Z", "task.assigned",
               task_id="task_2", member_id="mem_b", title="T2"),
            ev("2026-12-27T09:00:00.000Z", "task.status_changed",
               task_id="task_1", status="done"),
            ev("2026-12-27T09:01:00.000Z", "task.progress_changed",
               task_id="task_2", progress=50),
        ]

    def test_a_team_scope_aggregates_across_its_members(self):
        facts = self.team_facts()
        code, done_result = eval_one(facts, kpi("k1", "tasks_done_in_window", 1),
                                     team_id="team_x")
        code, ratio_result = eval_one(facts, kpi("k2", "daily_completion_ratio", 1),
                                      team_id="team_x")
        code, progress_result = eval_one(facts, kpi("k3", "avg_progress", 75),
                                         team_id="team_x")
        self.assertEqual(code, 0)
        self.assertEqual(done_result["value"], 1)     # mem_a's done today
        self.assertEqual(ratio_result["value"], 0.5)  # 1 of 2 tasks done today
        self.assertEqual(progress_result["value"], 75.0)  # (100 + 50) / 2

    def test_a_member_scope_ignores_their_teammates_tasks(self):
        code, result = eval_one(self.team_facts(),
                                kpi("k1", "avg_progress", 100),
                                member_id="mem_b")
        self.assertEqual(code, 0)
        self.assertEqual(result["value"], 50.0)

    def test_an_unknown_scope_id_yields_zero_metrics_not_an_error(self):
        """Mirrors org-project: an unknown id is skipped, never an error. The
        KPI row still comes back, with every zero."""
        code, result = eval_one(walkthrough_facts(),
                                kpi("k1", "tasks_done_in_window", 1),
                                member_id="mem_ghost")
        self.assertEqual(code, 0)
        self.assertEqual(result["value"], 0)
        self.assertFalse(result["met"])


class AttainmentTest(unittest.TestCase):
    def test_attainment_is_clamped_to_the_0_1_range(self):
        code, result = eval_one(walkthrough_facts(),
                                kpi("k1", "avg_progress", 40),
                                member_id="mem_ravi")
        self.assertEqual(code, 0)
        self.assertLessEqual(result["attainment"], 1.0)
        self.assertTrue(result["met"])

    def test_a_zero_target_is_always_met_with_full_attainment(self):
        """Nothing is missing when nothing is asked for: attainment 1 avoids a
        division by zero and reads as 'target satisfied'."""
        code, result = eval_one(walkthrough_facts(),
                                kpi("k1", "blocked_ratio", 0),
                                member_id="mem_ravi")
        self.assertEqual(code, 0)
        self.assertTrue(result["met"])
        self.assertEqual(result["attainment"], 1.0)


class DeterminismTest(unittest.TestCase):
    def test_the_same_input_gives_byte_identical_output(self):
        request = {"facts": walkthrough_facts(),
                   "kpis": [
                       kpi("k1", "tasks_done_in_window", 1),
                       kpi("k2", "daily_completion_ratio", 0.5),
                       kpi("k3", "avg_progress", 40),
                   ],
                   "member_id": "mem_ravi", "today": TODAY}
        _, _, first = call(request, call_id="idem-1")
        _, _, second = call(request, call_id="idem-1")
        self.assertEqual(first, second)


class BadInputTest(unittest.TestCase):
    def base(self, **override) -> dict:
        payload = {
            "facts": walkthrough_facts(),
            "kpis": [kpi("k1", "tasks_done_in_window", 1)],
            "member_id": "mem_ravi",
            "today": TODAY,
        }
        payload.update(override)
        return {k: v for k, v in payload.items() if v is not None}

    def assert_bad_input(self, payload: dict, exit_code: int):
        code, body, _ = call(payload)
        self.assertEqual(code, exit_code, body)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error"]["code"], "BAD_INPUT")

    def test_facts_that_are_not_an_array_fail_with_bad_input(self):
        self.assert_bad_input(self.base(facts="not-an-array"), 1)

    def test_facts_that_are_not_objects_fail_with_bad_input(self):
        self.assert_bad_input(self.base(facts=["not-an-object"]), 1)

    def test_kpis_that_are_not_an_array_fail_with_bad_input(self):
        self.assert_bad_input(self.base(kpis="nope"), 1)

    def test_a_kpi_that_is_not_an_object_fails_with_bad_input(self):
        self.assert_bad_input(self.base(kpis=["not-a-kpi"]), 1)

    def test_a_kpi_without_an_id_fails_with_bad_input(self):
        bad = kpi("k1", "tasks_done_in_window", 1)
        del bad["kpi_id"]
        self.assert_bad_input(self.base(kpis=[bad]), 1)

    def test_an_unknown_metric_fails_with_bad_input(self):
        self.assert_bad_input(self.base(kpis=[kpi("k1", "tasks_closed", 1)]), 1)

    def test_a_non_numeric_target_fails_with_bad_input(self):
        self.assert_bad_input(self.base(kpis=[kpi("k1", "avg_progress", "high")]), 1)

    def test_a_fractional_window_fails_with_bad_input(self):
        self.assert_bad_input(self.base(kpis=[kpi("k1", "tasks_done_in_window", 1,
                                                  window_days=1.5)]), 1)

    def test_a_missing_scope_fails_with_bad_input(self):
        self.assert_bad_input(self.base(member_id=None), 1)

    def test_a_today_that_does_not_parse_fails_with_bad_input(self):
        self.assert_bad_input(self.base(today="soon"), 1)

    def test_a_missing_today_fails_as_bad_input(self):
        """A missing required field is caught by the boundary schema check,
        which is a usage refusal: exit 2, code BAD_INPUT (CONVENTIONS 9.4)."""
        payload = self.base()
        del payload["today"]
        self.assert_bad_input(payload, 2)


if __name__ == "__main__":
    unittest.main()
