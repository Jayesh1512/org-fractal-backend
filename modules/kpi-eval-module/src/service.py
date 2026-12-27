"""The domain. One class, one public method per op.

Spec: spec/CONVENTIONS.md section 7.

This is the only file you should need to change to make the module do its job. It
receives its collaborators already constructed, depends only on the Protocols in
ports.py, and raises typed errors. It never touches stdin, stdout, or the exit code.

The fold, in one paragraph: the request carries the ledger's events, oldest first,
already read by the caller -- the same fold orgmap.org-project runs, minus the
rendering. One pass over the array builds members and tasks. The array order is the
truth: for every mutable field the latest event in the array wins. Existence is
established once: the first team.registered, member.added or task.assigned for an id
wins and later ones are ignored. Events that point at an unknown team, member or
task are skipped, never errors. 'done' stamps the task's done date from ts[:10] and
a later non-done status clears it, so a task's done date is the date of its latest
transition to done. Nothing here reads a clock: 'today' arrives in the request,
which is what keeps the fold deterministic (spec/CONTRACT.md section 5).

The eval, in one paragraph: each KPI picks the tasks in scope -- the member's own,
or every task owned by a member of the team -- and computes one metric over them.
Attainment is value/target clamped to 0..1; 'met' is the honest comparison before
the clamp. A ratio or mean is rounded to 4 decimals, the same convention the
orgmap.stats module uses, so callers see one rounding rule across the read path.
"""
from __future__ import annotations

import datetime

from errors import LegoError
from wire import RunInput, RunOutput

TASK_STATUSES = ("todo", "in-progress", "review", "done", "blocked")

METRICS = (
    "tasks_done_in_window",
    "daily_completion_ratio",
    "blocked_ratio",
    "avg_progress",
)


def date_part(ts) -> str | None:
    """The YYYY-MM-DD part of an RFC 3339 timestamp, or None when absent."""
    if isinstance(ts, str) and len(ts) >= 10:
        return ts[:10]
    return None


class KpiEvalService:
    def __init__(self, log) -> None:
        self._log = log

    # -- ops ---------------------------------------------------------------

    def run(self, payload: RunInput) -> RunOutput:
        """The 'run' op: evaluate KPIs over folded outcome events. Pure."""
        self._log.info("run started")
        facts = self._facts(payload)
        kpis = self._kpis(payload)
        today = self._today(payload)
        member_id, team_id = self._scope(payload)

        members, teams, tasks = self._fold(facts)
        owned = self._in_scope(member_id, team_id, members, teams, tasks)

        results = []
        for kpi in kpis:
            results.append(self._eval_kpi(kpi, owned, today))
            self._log.debug("kpi evaluated", kpi_id=kpi["kpi_id"],
                            metric=kpi["metric"], value=results[-1]["value"])

        self._log.info("kpis evaluated", kpis=len(results),
                       tasks_in_scope=len(owned))
        return {"results": results}

    # -- input checks ------------------------------------------------------
    # These live in the service, not in the JSON Schema, so malformed input is
    # reported as BAD_INPUT with exit 1 -- a handled error, not a usage refusal.

    def _facts(self, payload: RunInput) -> list:
        facts = payload.get("facts")
        if not isinstance(facts, list):
            raise LegoError(
                "BAD_INPUT",
                f"facts must be an array of ledger events, got {type(facts).__name__}",
                retryable=False)
        for index, fact in enumerate(facts):
            if not isinstance(fact, dict):
                raise LegoError(
                    "BAD_INPUT",
                    f"facts[{index}] must be an object, got {type(fact).__name__}",
                    retryable=False,
                    details={"index": index})
        return facts

    def _kpis(self, payload: RunInput) -> list:
        kpis = payload.get("kpis")
        if not isinstance(kpis, list):
            raise LegoError(
                "BAD_INPUT",
                f"kpis must be an array of KPI definitions, got {type(kpis).__name__}",
                retryable=False)
        for index, kpi in enumerate(kpis):
            if not isinstance(kpi, dict):
                raise LegoError(
                    "BAD_INPUT",
                    f"kpis[{index}] must be an object, got {type(kpi).__name__}",
                    retryable=False,
                    details={"index": index})
            self._kpi_fields(index, kpi)
        return kpis

    @staticmethod
    def _kpi_fields(index: int, kpi: dict) -> None:
        """One KPI definition: id, name, a known metric, a numeric target and a
        whole-number window. An unknown metric is BAD_INPUT, not a zero: a
        silently zero row would look like real underperformance."""
        where = f"kpis[{index}]"
        if not (isinstance(kpi.get("kpi_id"), str) and kpi["kpi_id"]):
            raise LegoError(
                "BAD_INPUT", f"{where}.kpi_id must be a non-empty string",
                retryable=False, details={"field": f"{where}.kpi_id"})
        if not isinstance(kpi.get("name"), str):
            raise LegoError(
                "BAD_INPUT", f"{where}.name must be a string",
                retryable=False, details={"field": f"{where}.name"})
        metric = kpi.get("metric")
        if metric not in METRICS:
            raise LegoError(
                "BAD_INPUT",
                f"{where}.metric must be one of {', '.join(METRICS)}, got {metric!r}",
                retryable=False, details={"field": f"{where}.metric"})
        target = kpi.get("target")
        if isinstance(target, bool) or not isinstance(target, (int, float)):
            raise LegoError(
                "BAD_INPUT", f"{where}.target must be a number",
                retryable=False, details={"field": f"{where}.target"})
        if target < 0:
            raise LegoError(
                "BAD_INPUT", f"{where}.target must be 0 or more",
                retryable=False, details={"field": f"{where}.target"})
        window = kpi.get("window_days")
        if isinstance(window, bool) or not isinstance(window, int) or window < 0:
            raise LegoError(
                "BAD_INPUT", f"{where}.window_days must be a whole number of days",
                retryable=False, details={"field": f"{where}.window_days"})

    def _today(self, payload: RunInput) -> datetime.date:
        """'today' must parse as a date: the window arithmetic needs a real one."""
        today = payload.get("today")
        if not isinstance(today, str) or not today:
            raise LegoError(
                "BAD_INPUT",
                "today must be a non-empty string such as '2026-12-27'",
                retryable=False)
        try:
            return datetime.date.fromisoformat(today)
        except ValueError:
            raise LegoError(
                "BAD_INPUT",
                f"today must be a date like '2026-12-27', got {today!r}",
                retryable=False) from None

    @staticmethod
    def _scope(payload: RunInput) -> tuple:
        """(member_id, team_id). Exactly one is used: the member wins when both
        are given, because it is the narrower scope. Neither is BAD_INPUT."""
        member_id = payload.get("member_id")
        team_id = payload.get("team_id")
        if isinstance(member_id, str) and member_id:
            return member_id, None
        if isinstance(team_id, str) and team_id:
            return None, team_id
        raise LegoError(
            "BAD_INPUT",
            "one of member_id or team_id is required: KPIs are evaluated for a scope",
            retryable=False)

    # -- the fold ----------------------------------------------------------

    def _fold(self, facts: list) -> tuple:
        """Fold events into members and tasks, org-project's rules exactly."""
        teams: dict = {}    # team_id -> {"member_ids": []}
        members: dict = {}  # member_id -> {"team_id": ...}
        tasks: dict = {}    # task_id -> {"member_id", "status", "progress", "done_date"}

        for fact in facts:
            self._fold_event(fact, teams, members, tasks)
        return members, teams, tasks

    def _fold_event(self, fact: dict, teams: dict, members: dict,
                    tasks: dict) -> None:
        """Fold one event. Known-but-irrelevant events (credential.issued) and
        events pointing at unknown ids are skipped on purpose: skipping is the
        rule, an error is not. See the module README for the event vocabulary."""
        event_type = fact.get("type")

        if event_type == "team.registered":
            team_id = fact.get("team_id")
            if not self._is_id(team_id):
                self._skip(event_type, "missing team_id")
                return
            if team_id in teams:
                self._skip(event_type, "duplicate team id, first one wins")
                return
            teams[team_id] = {"member_ids": []}

        elif event_type == "member.added":
            member_id = fact.get("member_id")
            team_id = fact.get("team_id")
            if not self._is_id(member_id):
                self._skip(event_type, "missing member_id")
                return
            if team_id not in teams:
                self._skip(event_type, "unknown team")
                return
            if member_id in members:
                self._skip(event_type, "duplicate member id, first one wins")
                return
            members[member_id] = {"team_id": team_id}
            teams[team_id]["member_ids"].append(member_id)

        elif event_type == "task.assigned":
            task_id = fact.get("task_id")
            member_id = fact.get("member_id")
            if not self._is_id(task_id) or not self._is_id(member_id):
                self._skip(event_type, "missing task_id or member_id")
                return
            if member_id not in members:
                self._skip(event_type, "unknown member")
                return
            if task_id in tasks:
                self._skip(event_type, "duplicate task id, first one wins")
                return
            tasks[task_id] = {
                "member_id": member_id,
                "status": "todo",
                "progress": 0,
                "done_date": None,
            }

        elif event_type == "task.status_changed":
            task = tasks.get(fact.get("task_id"))
            status = fact.get("status")
            if task is None:
                self._skip(event_type, "unknown task")
                return
            if status not in TASK_STATUSES:
                self._skip(event_type, "unknown status")
                return
            task["status"] = status
            if status == "done":
                # The date decides whether the done counts for a window or day.
                task["progress"] = 100
                task["done_date"] = date_part(fact.get("ts"))
            else:
                task["done_date"] = None

        elif event_type == "task.progress_changed":
            task = tasks.get(fact.get("task_id"))
            progress = fact.get("progress")
            if task is None:
                self._skip(event_type, "unknown task")
                return
            if isinstance(progress, bool) or not isinstance(progress, (int, float)):
                self._skip(event_type, "progress must be a number")
                return
            task["progress"] = max(0, min(100, int(round(progress))))

        else:
            # credential.issued, kpi.measured, message.sent, anything else.
            self._skip(event_type, "not a KPI event")

    # -- the eval ----------------------------------------------------------

    def _in_scope(self, member_id, team_id, members: dict, teams: dict,
                  tasks: dict) -> list:
        """The task dicts the KPIs are computed over. An unknown member or team
        id owns no tasks: the metrics come out zero, mirroring org-project's
        rule that unknown ids are skipped, never errors."""
        if member_id is not None:
            return [task for task in tasks.values()
                    if task["member_id"] == member_id]
        member_ids = set(teams.get(team_id, {"member_ids": []})["member_ids"])
        return [task for task in tasks.values()
                if task["member_id"] in member_ids]

    def _eval_kpi(self, kpi: dict, owned: list, today: datetime.date) -> dict:
        metric = kpi["metric"]
        if metric == "tasks_done_in_window":
            value = self._tasks_done_in_window(owned, today, kpi["window_days"])
        elif metric == "daily_completion_ratio":
            value = self._daily_completion_ratio(owned, today)
        elif metric == "blocked_ratio":
            value = self._blocked_ratio(owned)
        else:  # avg_progress; METRICS is the closed set checked in _kpi_fields
            value = self._avg_progress(owned)

        target = kpi["target"]
        met = value >= target
        attainment = 1.0 if target <= 0 else max(0.0, min(1.0, value / target))
        return {
            "kpi_id": kpi["kpi_id"],
            "metric": metric,
            "value": value,
            "target": target,
            "met": met,
            "attainment": round(attainment, 4),
        }

    @staticmethod
    def _in_window(done_date, today: datetime.date, window_days: int) -> bool:
        """A done counts when its date parses and sits between today and
        window_days ago, both ends included: an event exactly window_days old
        counts. A date in the future is not a completion any window covers."""
        if done_date is None:
            return False
        try:
            done = datetime.date.fromisoformat(done_date)
        except ValueError:
            return False
        age = (today - done).days
        return 0 <= age <= window_days

    def _tasks_done_in_window(self, owned: list, today: datetime.date,
                              window_days: int) -> int:
        return sum(1 for task in owned
                   if self._in_window(task["done_date"], today, window_days))

    def _daily_completion_ratio(self, owned: list, today: datetime.date) -> float:
        """dailyDone / dailyGoal, both folded exactly as org-project computes
        them at render time: goal is the owned-task count, done today is the
        owned tasks whose done date is today. No tasks means no goal, so 0."""
        if not owned:
            return 0.0
        done_today = sum(1 for task in owned if task["done_date"] == today.isoformat())
        return round(done_today / len(owned), 4)

    def _blocked_ratio(self, owned: list) -> float:
        if not owned:
            return 0.0
        blocked = sum(1 for task in owned if task["status"] == "blocked")
        return round(blocked / len(owned), 4)

    def _avg_progress(self, owned: list) -> float:
        if not owned:
            return 0.0
        return round(sum(task["progress"] for task in owned) / len(owned), 4)

    # -- helpers -----------------------------------------------------------

    def _skip(self, event_type, reason: str) -> None:
        self._log.debug("event skipped", event_type=event_type, reason=reason)

    @staticmethod
    def _is_id(value) -> bool:
        return isinstance(value, str) and value != ""
