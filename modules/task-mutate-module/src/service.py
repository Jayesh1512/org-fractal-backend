"""The domain. One class, one public method per op.

Spec: spec/CONVENTIONS.md section 7.

This is the only file you should need to change to make the module do its job. It
receives its collaborators already constructed, depends only on the Protocols in
ports.py, and raises typed errors. It never touches stdin, stdout, or the exit code.

Trust model (docs/ARCHITECTURE.md, "Trust: bootstrap and the token chain"):
- The ledger says who a token belongs to. The caller never self-declares a role.
- The module reuses agent-auth's verify semantics: the token hash is looked up
  in the ledger, rotation revokes at once, and an unknown or rotated token is
  UNAUTHENTICATED.
- Writes are scoped by role. A monitor writes nothing. A worker touches only
  what belongs to its own member id. A lead touches its own team. An admin
  writes anywhere.

The events this module appends follow the vocabulary org-project folds:
task.assigned {task_id, member_id, title, priority?, due?},
task.status_changed {task_id, status} and task.progress_changed {task_id,
progress}. Every event also carries the caller's member id, because the ledger
records who caused each fact.
"""
from __future__ import annotations

import hashlib

from errors import LegoError
from ports import ClockPort, IdPort, LedgerPort
from wire import (
    Assign_taskInput, Assign_taskOutput, RunInput, RunOutput,
    Update_progressInput, Update_progressOutput, Update_statusInput,
    Update_statusOutput,
)

TASK_STATUSES = ("todo", "in-progress", "review", "done", "blocked")
TASK_PRIORITIES = ("low", "medium", "high", "critical")


def token_hash(token: str) -> str:
    """The ledger stores this and never the raw token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class TaskMutateService:
    def __init__(self, ledger: LedgerPort, clock: ClockPort, ids: IdPort,
                 log) -> None:
        self._ledger = ledger
        self._clock = clock
        self._ids = ids
        self._log = log

    # -- ops ---------------------------------------------------------------

    def run(self, payload: RunInput) -> RunOutput:
        """The 'run' op: a ping and a self-description."""
        self._log.info("run started")
        output: RunOutput = {"ok": True, "echoed": payload.get("callId", "")}
        self._log.info("run finished")
        return output

    def assign_task(self, payload: Assign_taskInput) -> Assign_taskOutput:
        caller = self._authenticate(payload["caller_token"], "assign_task")
        self._refuse_monitor(caller, "assign_task")
        events = self._ledger.events()
        member_id = payload["member_id"]
        member = self._member(events, member_id)
        if member is None:
            raise LegoError(
                "MEMBER_NOT_FOUND",
                f"no member added with id {member_id!r}",
                retryable=False)
        self._authorize_assign(caller, member, member_id)

        task_id = self._ids.new_task_id()
        fields = {
            "task_id": task_id,
            "member_id": member_id,
            "title": payload["title"],
            "assigned_by": caller["member_id"],
        }
        if "priority" in payload:
            fields["priority"] = payload["priority"]
        if "due" in payload:
            fields["due"] = payload["due"]
        self._append(events, "task.assigned", fields)
        self._log.info("task assigned", task_id=task_id, member_id=member_id,
                       assigned_by=caller["member_id"])
        return {"task_id": task_id}

    def update_status(self, payload: Update_statusInput) -> Update_statusOutput:
        caller = self._authenticate(payload["caller_token"], "update_status")
        self._refuse_monitor(caller, "update_status")
        events = self._ledger.events()
        task_id = payload["task_id"]
        state = self._task_state(events, task_id)
        if state is None:
            raise LegoError(
                "TASK_NOT_FOUND",
                f"no task assigned with id {task_id!r}",
                retryable=False)
        self._authorize_task_write(caller, events, state["member_id"])

        status = payload["status"]
        self._append(events, "task.status_changed", {
            "task_id": task_id,
            "status": status,
            "changed_by": caller["member_id"],
        })
        # org-project clamps a done transition to progress 100; say so here so
        # the caller sees the effective value without a read round-trip.
        progress_effective = 100 if status == "done" else state["progress"]
        self._log.info("task status changed", task_id=task_id, status=status)
        return {
            "task_id": task_id,
            "status": status,
            "progress_effective": progress_effective,
        }

    def update_progress(self, payload: Update_progressInput) -> Update_progressOutput:
        caller = self._authenticate(payload["caller_token"], "update_progress")
        self._refuse_monitor(caller, "update_progress")
        events = self._ledger.events()
        task_id = payload["task_id"]
        state = self._task_state(events, task_id)
        if state is None:
            raise LegoError(
                "TASK_NOT_FOUND",
                f"no task assigned with id {task_id!r}",
                retryable=False)
        self._authorize_task_write(caller, events, state["member_id"])

        progress = payload["progress"]
        if isinstance(progress, bool) or not isinstance(progress, int) \
                or progress < 0 or progress > 100:
            raise LegoError(
                "BAD_INPUT",
                f"progress must be an integer from 0 to 100, got {progress!r}",
                retryable=False)
        self._append(events, "task.progress_changed", {
            "task_id": task_id,
            "progress": progress,
            "changed_by": caller["member_id"],
        })
        self._log.info("task progress changed", task_id=task_id,
                       progress=progress)
        return {"task_id": task_id, "progress": progress}

    # -- authentication ------------------------------------------------------

    def _authenticate(self, caller_token: str, op: str) -> dict:
        """Verify the caller token before any write.

        Reuses agent-auth's verify semantics: the ledger says who the token
        belongs to, and a rotated credential is a dead credential. Returns the
        caller's identity, or raises UNAUTHENTICATED. Role scoping happens in
        the authorize helpers, because worker and lead callers may write here.
        """
        events = self._ledger.events()
        digest = token_hash(caller_token)

        for event in reversed(events):
            if (event.get("type") == "root.bootstrap"
                    and event.get("token_hash") == digest):
                return {
                    "member_id": event.get("admin_id", "root"),
                    "team_id": None,
                    "role": "admin",
                }

        match_index = None
        for index, event in enumerate(events):
            if (event.get("type") == "credential.issued"
                    and event.get("token_hash") == digest):
                match_index = index  # keep the newest match
        if match_index is None:
            raise LegoError(
                "UNAUTHENTICATED",
                f"caller_token does not verify against the ledger; op {op!r} not run",
                retryable=False)

        # A rotated token is a dead token, even for writes it used to own.
        credential = events[match_index]
        member_id = credential.get("member_id", "")
        for event in events[match_index + 1:]:
            if (event.get("type") == "credential.issued"
                    and event.get("member_id") == member_id):
                raise LegoError(
                    "UNAUTHENTICATED",
                    f"caller credential for member {member_id!r} was rotated",
                    retryable=False)

        member = self._member(events, member_id)
        if member is None:
            raise LegoError(
                "UNAUTHENTICATED",
                f"caller credential points at unknown member {member_id!r}",
                retryable=False)
        return {
            "member_id": member_id,
            "team_id": member.get("team_id", ""),
            "role": member.get("role", "worker"),
        }

    # -- authorization -------------------------------------------------------

    def _forbidden(self, caller: dict, why: str) -> LegoError:
        return LegoError(
            "FORBIDDEN_ROLE",
            why,
            retryable=False,
            details={"member_id": caller["member_id"], "role": caller["role"]})

    def _refuse_monitor(self, caller: dict, op: str) -> None:
        """Monitors write nothing, and learn nothing from a write attempt:
        this check runs before any existence probe."""
        if caller["role"] == "monitor":
            raise self._forbidden(
                caller, f"role monitor may not write; op {op!r} refused")

    def _authorize_assign(self, caller: dict, member: dict,
                          member_id: str) -> None:
        """Who may put a task on which member.

        admin anywhere; lead for any member of own team; worker only for its
        own member id; monitor never.
        """
        role = caller["role"]
        if role == "admin":
            return
        if role == "lead":
            if member.get("team_id") != caller["team_id"]:
                raise self._forbidden(
                    caller,
                    f"member {member_id!r} is not in the lead's team")
            return
        # worker
        if member_id != caller["member_id"]:
            raise self._forbidden(
                caller,
                f"a worker may assign tasks only to itself, not to {member_id!r}")

    def _authorize_task_write(self, caller: dict, events: list,
                              owner_member_id: str) -> None:
        """Who may update which task.

        admin anywhere; lead for tasks owned by members of own team; worker
        for its own tasks; monitor never.
        """
        role = caller["role"]
        if role == "admin":
            return
        if role == "lead":
            owner = self._member(events, owner_member_id)
            owner_team = owner.get("team_id", "") if owner else ""
            if owner_team != caller["team_id"]:
                raise self._forbidden(
                    caller,
                    f"task owner {owner_member_id!r} is not in the lead's team")
            return
        # worker
        if owner_member_id != caller["member_id"]:
            raise self._forbidden(
                caller,
                "a worker may update only its own tasks, "
                f"not a task of {owner_member_id!r}")

    # -- internals -----------------------------------------------------------

    def _append(self, events: list, event_type: str, fields: dict) -> None:
        self._ledger.append({
            "ts": self._clock.now_iso(),
            "type": event_type,
            **fields,
        })

    def _member(self, events: list, member_id: str) -> dict | None:
        found = None
        for event in events:
            if (event.get("type") == "member.added"
                    and event.get("member_id") == member_id):
                found = event  # keep the newest record
        return found

    def _task_state(self, events: list, task_id: str) -> dict | None:
        """The task's current state, folded from the events that touch it.

        Mirrors the org-project fold: the assignment creates the task with
        progress 0, a done transition sets progress 100, later events win, and
        progress is clamped to 0..100. Returns None when the id was never
        assigned.
        """
        state = None
        for event in events:
            if event.get("task_id") != task_id:
                continue
            event_type = event.get("type")
            if event_type == "task.assigned" and state is None:
                state = {
                    "member_id": event.get("member_id", ""),
                    "status": "todo",
                    "progress": 0,
                }
            elif state is not None and event_type == "task.status_changed":
                status = event.get("status")
                if status in TASK_STATUSES:
                    state["status"] = status
                    if status == "done":
                        state["progress"] = 100
            elif state is not None and event_type == "task.progress_changed":
                progress = event.get("progress")
                if isinstance(progress, (int, float)) \
                        and not isinstance(progress, bool):
                    state["progress"] = max(0, min(100, int(round(progress))))
        return state
