"""The domain. One class, one public method per op.

Spec: spec/CONVENTIONS.md section 7.

This is the only file you should need to change to make the module do its job. It
receives its collaborators already constructed, depends only on the Protocols in
ports.py, and raises typed errors. It never touches stdin, stdout, or the exit code.

The fold, in one paragraph: the request carries the ledger's events, oldest first,
already read by the caller. One pass over the array builds teams, members and tasks.
The array order is the truth: for every mutable field the latest event in the array
wins. Existence is established once: the first team.registered or member.added for
an id wins and later ones are ignored. Events that point at an unknown team or
member are skipped, never errors -- the ledger may hold facts this projection does
not need. Nothing here reads a clock: 'today' arrives in the request, which is what
keeps the fold deterministic (spec/CONTRACT.md section 5).
"""
from __future__ import annotations

from errors import LegoError
from ports import PalettePort
from wire import RunInput, RunOutput

ORG_NAME = "org-fractal"

TASK_STATUSES = ("todo", "in-progress", "review", "done", "blocked")
TASK_PRIORITIES = ("low", "medium", "high", "critical")
MEMBER_TYPES = ("person", "agent")


def date_part(ts) -> str | None:
    """The YYYY-MM-DD part of an RFC 3339 timestamp, or None when absent."""
    if isinstance(ts, str) and len(ts) >= 10:
        return ts[:10]
    return None


class OrgProjectService:
    def __init__(self, palette: PalettePort, log) -> None:
        self._palette = palette
        self._log = log

    # -- ops ---------------------------------------------------------------

    def run(self, payload: RunInput) -> RunOutput:
        """The 'run' op: fold facts into the Org tree. Pure and deterministic."""
        self._log.info("run started")
        facts = self._facts(payload)
        today = self._today(payload)

        teams: dict = {}      # team_id -> {"name", "tagline", "member_ids": []}
        members: dict = {}    # member_id -> {"team_id", "name", "type", "role"}
        tasks: dict = {}      # task_id -> see _fold_event
        skipped = 0

        for fact in facts:
            folded = self._fold_event(fact, teams, members, tasks, today)
            if not folded:
                skipped += 1

        output = self._render(teams, members, tasks, today)
        self._log.info("org projected", teams=len(teams), members=len(members),
                       tasks=len(tasks), skipped=skipped)
        return output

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

    def _today(self, payload: RunInput) -> str:
        today = payload.get("today")
        if not isinstance(today, str) or not today:
            raise LegoError(
                "BAD_INPUT",
                "today must be a non-empty string such as '2026-12-27'",
                retryable=False)
        return today

    # -- the fold ----------------------------------------------------------

    def _fold_event(self, fact: dict, teams: dict, members: dict,
                    tasks: dict, today: str) -> bool:
        """Fold one event. Returns True when it changed the projection.

        Known-but-irrelevant events (credential.issued) and events pointing at
        unknown ids are skipped on purpose: skipping is the rule, an error is
        not. See the module README for the full event vocabulary.
        """
        event_type = fact.get("type")

        if event_type == "team.registered":
            team_id = fact.get("team_id")
            if not self._is_id(team_id) or not isinstance(fact.get("name"), str):
                return self._skip(event_type, "missing team_id or name")
            if team_id in teams:
                return self._skip(event_type, "duplicate team id, first one wins")
            tagline = fact.get("tagline")
            teams[team_id] = {
                "name": fact["name"],
                "tagline": tagline if isinstance(tagline, str) else "",
                "member_ids": [],
            }
            return True

        if event_type == "team.renamed":
            team_id = fact.get("team_id")
            if not self._is_id(team_id) or not isinstance(fact.get("name"), str):
                return self._skip(event_type, "missing team_id or name")
            if team_id not in teams:
                return self._skip(event_type, "unknown team")
            teams[team_id]["name"] = fact["name"]
            tagline = fact.get("tagline")
            if isinstance(tagline, str):
                teams[team_id]["tagline"] = tagline
            return True

        if event_type == "member.added":
            member_id = fact.get("member_id")
            team_id = fact.get("team_id")
            member_type = fact.get("member_type")
            if not self._is_id(member_id) or not isinstance(fact.get("name"), str):
                return self._skip(event_type, "missing member_id or name")
            if team_id not in teams:
                return self._skip(event_type, "unknown team")
            if member_type not in MEMBER_TYPES:
                return self._skip(event_type, "member_type must be person or agent")
            if member_id in members:
                return self._skip(event_type, "duplicate member id, first one wins")
            role = fact.get("role")
            members[member_id] = {
                "team_id": team_id,
                "name": fact["name"],
                "type": member_type,
                "role": role if isinstance(role, str) else "worker",
            }
            teams[team_id]["member_ids"].append(member_id)
            return True

        if event_type == "member.removed":
            member_id = fact.get("member_id")
            if not self._is_id(member_id):
                return self._skip(event_type, "missing member_id")
            member = members.get(member_id)
            if member is None:
                return self._skip(event_type, "unknown member")
            team_id = member["team_id"]
            if member_id in teams[team_id]["member_ids"]:
                teams[team_id]["member_ids"].remove(member_id)
            for task_id in [t for t, task in tasks.items()
                            if task["member_id"] == member_id]:
                del tasks[task_id]
            del members[member_id]
            return True

        if event_type == "task.assigned":
            task_id = fact.get("task_id")
            member_id = fact.get("member_id")
            if not self._is_id(task_id) or not self._is_id(member_id):
                return self._skip(event_type, "missing task_id or member_id")
            if member_id not in members:
                return self._skip(event_type, "unknown member")
            if not isinstance(fact.get("title"), str):
                return self._skip(event_type, "missing title")
            priority = fact.get("priority", "medium")
            if priority not in TASK_PRIORITIES:
                return self._skip(event_type, "unknown priority")
            if task_id in tasks:
                return self._skip(event_type, "duplicate task id, first one wins")
            due = fact.get("due")
            tasks[task_id] = {
                "member_id": member_id,
                "title": fact["title"],
                "priority": priority,
                "due": due if isinstance(due, str) else "",
                "status": "todo",
                "progress": 0,
                "done_date": None,
            }
            return True

        if event_type == "task.status_changed":
            task = tasks.get(fact.get("task_id"))
            status = fact.get("status")
            if task is None:
                return self._skip(event_type, "unknown task")
            if status not in TASK_STATUSES:
                return self._skip(event_type, "unknown status")
            task["status"] = status
            if status == "done":
                # Marking done completes the task unless a later progress event
                # says otherwise; the date decides whether it counts for today.
                task["progress"] = 100
                task["done_date"] = date_part(fact.get("ts"))
            else:
                task["done_date"] = None
            return True

        if event_type == "task.progress_changed":
            task = tasks.get(fact.get("task_id"))
            progress = fact.get("progress")
            if task is None:
                return self._skip(event_type, "unknown task")
            if isinstance(progress, bool) or not isinstance(progress, (int, float)):
                return self._skip(event_type, "progress must be a number")
            task["progress"] = max(0, min(100, int(round(progress))))
            return True

        if event_type == "credential.issued":
            # Credential state is real ledger data but not part of the map.
            return self._skip(event_type, "not part of the org shape")

        return self._skip(event_type, "unknown event type")

    # -- rendering ---------------------------------------------------------

    def _render(self, teams: dict, members: dict, tasks: dict,
                today: str) -> RunOutput:
        out_teams = []
        for team_id, team in teams.items():
            out_members = []
            for member_id in team["member_ids"]:
                member = members[member_id]
                owned = [(task_id, task) for task_id, task in tasks.items()
                         if task["member_id"] == member_id]
                out_members.append({
                    "id": member_id,
                    "type": member["type"],
                    "name": member["name"],
                    "handle": "@" + member["name"].lower().replace(" ", ""),
                    "role": member["role"],
                    "status": self._member_status(owned),
                    "currentFocus": self._current_focus(owned),
                    "dailyGoal": len(owned),
                    "dailyDone": sum(1 for _, task in owned
                                     if task["status"] == "done"
                                     and task["done_date"] == today),
                    "tasks": [self._task(task_id, task) for task_id, task in owned],
                })
            out_teams.append({
                "id": team_id,
                "name": team["name"],
                "tagline": team["tagline"],
                "color": self._palette.color_for(team_id),
                "lead": self._lead(team["member_ids"], members),
                "members": out_members,
            })
        return {"name": ORG_NAME, "teams": out_teams}

    def _task(self, task_id: str, task: dict) -> dict:
        return {
            "id": task_id,
            "title": task["title"],
            "progress": task["progress"],
            "status": task["status"],
            "priority": task["priority"],
            "due": task["due"],
            "owner": task["member_id"],
        }

    @staticmethod
    def _lead(member_ids: list, members: dict) -> str:
        """The first member with role 'lead', else the first member, else ''."""
        for member_id in member_ids:
            if members[member_id]["role"] == "lead":
                return member_id
        return member_ids[0] if member_ids else ""

    @staticmethod
    def _member_status(owned: list) -> str:
        for _, task in owned:
            if task["status"] == "in-progress":
                return "busy"
        return "active"

    @staticmethod
    def _current_focus(owned: list) -> str:
        """The first in-progress task, else the first unfinished one."""
        fallback = ""
        for _, task in owned:
            if task["status"] == "in-progress":
                return task["title"]
            if fallback == "" and task["status"] != "done":
                fallback = task["title"]
        return fallback

    # -- helpers -----------------------------------------------------------

    def _skip(self, event_type, reason: str) -> bool:
        self._log.debug("event skipped", event_type=event_type, reason=reason)
        return False

    @staticmethod
    def _is_id(value) -> bool:
        return isinstance(value, str) and value != ""
