"""The domain. One class, one public method per op.

Spec: spec/CONVENTIONS.md section 7.

This is the only file you should need to change to make the module do its job. It
receives its collaborators already constructed, depends only on the Protocols in
ports.py, and raises typed errors. It never touches stdin, stdout, or the exit code.

Trust model (docs/ARCHITECTURE.md, "Trust: bootstrap and the token chain"):
- The ledger says who a token belongs to. The caller never self-declares a role.
- The module reuses agent-auth's verify semantics, copied from task-mutate: the
  token hash is looked up in the ledger, rotation revokes at once, and an unknown
  or rotated token is UNAUTHENTICATED.
- Seeding is an admin act, like registering teams. Any other role is
  FORBIDDEN_ROLE, and nothing is appended.

What seed writes, in one batch (docs/ARCHITECTURE.md lists mock-seed as the
one-time loader of the demo org from src/data/mockData.ts):

  team.registered  x3  (Ravi, Inbound, Outbound Team)
  member.added     x13 (people and agents, roles mapped to the ledger's)
  task.assigned    x53 (mockData titles, priorities, due hints)
  task.status_changed / task.progress_changed, to bring every task to its
                   mockData status and progress
  seed.marker      last, the "this ledger is seeded" flag

Idempotency: every id is derived deterministically from name slugs (see
demo_data.py), so a re-run after a crash mid-seed finds the same ids. The seed
skips facts the ledger already holds -- a team id already registered, a member
id already added, a task already assigned, a task already at its target status
and progress -- then writes the marker. A ledger with a marker is left alone.
"""
from __future__ import annotations

import hashlib

from demo_data import DEMO_TEAMS
from errors import LegoError
from ports import ClockPort, LedgerPort
from wire import (
    ResetInput, ResetOutput, RunInput, RunOutput, SeedInput, SeedOutput,
)

TASK_STATUSES = ("todo", "in-progress", "review", "done", "blocked")


def token_hash(token: str) -> str:
    """The ledger stores this and never the raw token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def slug(name: str) -> str:
    """The deterministic id part for a team or member name."""
    return name.lower().replace(" ", "-")


class MockSeedService:
    def __init__(self, ledger: LedgerPort, clock: ClockPort, log) -> None:
        self._ledger = ledger
        self._clock = clock
        self._log = log

    # -- ops ---------------------------------------------------------------

    def run(self, payload: RunInput) -> RunOutput:
        """The 'run' op: a ping and a self-description."""
        self._log.info("run started")
        output: RunOutput = {"ok": True, "echoed": payload.get("callId", "")}
        self._log.info("run finished")
        return output

    def seed(self, payload: SeedInput) -> SeedOutput:
        """Write the demo dataset once, then the marker. Admin only."""
        caller = self._authenticate(payload["caller_token"], "seed")
        if caller["role"] != "admin":
            raise self._forbidden(
                caller, f"role {caller['role']!r} may not seed; seed is admin-only")

        events = self._ledger.events()
        if any(e.get("type") == "seed.marker" for e in events):
            self._log.info("ledger already seeded, nothing written")
            return {"seeded": False, "reason": "ALREADY_SEEDED"}

        existing_teams = {e.get("team_id") for e in events
                          if e.get("type") == "team.registered"}
        existing_members = {e.get("member_id") for e in events
                            if e.get("type") == "member.added"}
        task_states = self._task_states(events)

        by = caller["member_id"]
        ts = self._clock.now_iso()
        batch: list = []
        teams = members = tasks = 0

        for team in DEMO_TEAMS:
            team_id = f"team-{slug(team['name'])}"
            if team_id not in existing_teams:
                batch.append({
                    "ts": ts, "type": "team.registered",
                    "team_id": team_id, "name": team["name"],
                    "tagline": team["tagline"], "registered_by": by,
                })
                teams += 1
            for member in team["members"]:
                member_id = f"mem-{slug(member['name'])}"
                if member_id not in existing_members:
                    batch.append({
                        "ts": ts, "type": "member.added",
                        "member_id": member_id, "team_id": team_id,
                        "name": member["name"], "member_type": member["type"],
                        "role": member["role"], "added_by": by,
                    })
                    members += 1
                for position, task in enumerate(member["tasks"], start=1):
                    task_id = f"task-{slug(member['name'])}-{position}"
                    if task_id not in task_states:
                        batch.append({
                            "ts": ts, "type": "task.assigned",
                            "task_id": task_id, "member_id": member_id,
                            "title": task["title"], "priority": task["priority"],
                            "due": task["due"], "assigned_by": by,
                        })
                        task_states[task_id] = {
                            "status": "todo", "progress": 0,
                        }
                        tasks += 1
                    state = task_states[task_id]
                    # Bring the task to its mockData status and progress. Only
                    # the events that change something are appended, so a
                    # partial seed is completed and a full one is not duplicated.
                    if state["status"] != task["status"]:
                        batch.append({
                            "ts": ts, "type": "task.status_changed",
                            "task_id": task_id, "status": task["status"],
                            "changed_by": by,
                        })
                        state["status"] = task["status"]
                        if task["status"] == "done":
                            state["progress"] = 100
                    if state["progress"] != task["progress"]:
                        batch.append({
                            "ts": ts, "type": "task.progress_changed",
                            "task_id": task_id, "progress": task["progress"],
                            "changed_by": by,
                        })
                        state["progress"] = task["progress"]

        # The marker is written last: a ledger without it is a ledger the next
        # seed call may finish, never one that reports itself seeded.
        batch.append({
            "ts": ts, "type": "seed.marker",
            "teams": len(DEMO_TEAMS), "members": members, "tasks": tasks,
            "seeded_by": by,
        })
        self._ledger.append_batch(batch)
        self._log.info("seeded the demo dataset", teams=teams, members=members,
                       tasks=tasks, events=len(batch))
        return {
            "seeded": True,
            "teams": len(DEMO_TEAMS),
            "members": members,
            "tasks": tasks,
            "events": len(batch),
        }

    def reset(self, payload: ResetInput) -> ResetOutput:
        """Refuse: the ledger is append-only and reset would have to delete.

        The admin check comes first, so a non-admin learns nothing about the
        module from a refused attempt. No caller, admin or not, gets a reset.
        """
        caller = self._authenticate(payload["caller_token"], "reset")
        if caller["role"] != "admin":
            raise self._forbidden(
                caller, f"role {caller['role']!r} may not reset; reset is admin-only")
        raise LegoError(
            "RESET_UNSUPPORTED",
            "the ledger is append-only, so nothing is deleted; to re-seed, "
            "point LEDGER_PATH at a fresh file and call seed again",
            retryable=False)

    # -- authentication ------------------------------------------------------
    # Copied from task-mutate-module so both modules verify the same way. The
    # modules never import each other; if the verify semantics change, change
    # both files in the same spirit.

    def _authenticate(self, caller_token: str, op: str) -> dict:
        """Verify the caller token before any write.

        Reuses agent-auth's verify semantics: the ledger says who the token
        belongs to, and a rotated credential is a dead credential. Returns the
        caller's identity, or raises UNAUTHENTICATED.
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

    # -- internals -----------------------------------------------------------

    def _forbidden(self, caller: dict, why: str) -> LegoError:
        return LegoError(
            "FORBIDDEN_ROLE",
            why,
            retryable=False,
            details={"member_id": caller["member_id"], "role": caller["role"]})

    def _member(self, events: list, member_id: str) -> dict | None:
        found = None
        for event in events:
            if (event.get("type") == "member.added"
                    and event.get("member_id") == member_id):
                found = event  # keep the newest record
        return found

    def _task_states(self, events: list) -> dict:
        """Every known task's folded state: task_id -> {status, progress}.

        Mirrors the org-project fold: the assignment creates the task with
        progress 0, a done transition sets progress 100, later events win, and
        progress is clamped to 0..100.
        """
        states: dict = {}
        for event in events:
            event_type = event.get("type")
            task_id = event.get("task_id")
            if not task_id:
                continue
            if event_type == "task.assigned":
                if task_id not in states:
                    states[task_id] = {"status": "todo", "progress": 0}
            elif event_type == "task.status_changed" and task_id in states:
                status = event.get("status")
                if status in TASK_STATUSES:
                    states[task_id]["status"] = status
                    if status == "done":
                        states[task_id]["progress"] = 100
            elif event_type == "task.progress_changed" and task_id in states:
                progress = event.get("progress")
                if isinstance(progress, (int, float)) \
                        and not isinstance(progress, bool):
                    states[task_id]["progress"] = max(
                        0, min(100, int(round(progress))))
        return states
