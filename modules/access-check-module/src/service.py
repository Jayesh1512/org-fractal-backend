"""The domain. One class, one public method per op.

Spec: spec/CONVENTIONS.md section 7.

This module is PURE: no I/O, no clock, no randomness, no ports. The caller
passes already-verified facts — the actor's role comes from agent-auth's
verify op, never from the caller's own claim — and this module answers one
question: may this role do this action at this scope?

It is the single place the role matrix lives (docs/ARCHITECTURE.md, "Actors
and roles"):

    action read   own  : worker, lead, monitor, admin
    action read   team : lead, monitor, admin
    action read   all  : monitor, admin
    action write  own  : worker, lead, admin
    action write  team : lead, admin
    action write  all  : admin
    action admin       : admin   (register_team, add_member, issue_credential)

A monitor never writes. Every denial is the FORBIDDEN error, exit 1; the
output on ok is always {"allowed": true}.
"""
from __future__ import annotations

from errors import LegoError
from wire import RunInput, RunOutput

ROLES = ("worker", "lead", "monitor", "admin")
ACTIONS = ("read", "write", "admin")
SCOPES = ("own", "team", "all")

READ_MATRIX: dict[str, set[str]] = {
    "own": {"worker", "lead", "monitor", "admin"},
    "team": {"lead", "monitor", "admin"},
    "all": {"monitor", "admin"},
}

WRITE_MATRIX: dict[str, set[str]] = {
    "own": {"worker", "lead", "admin"},
    "team": {"lead", "admin"},
    "all": {"admin"},
}


class AccessCheckService:
    """The gate. Pure: same input, same answer, every time."""

    def run(self, payload: RunInput) -> RunOutput:
        role = payload["actor_role"]
        action = payload["action"]
        scope = payload.get("scope")

        if action == "admin":
            # Registration ops stay admin-only, whatever scope is passed.
            self._allow(role, "admin", role == "admin", scope)
            return {"allowed": True}

        # read and write need a scope; the schema cannot say that conditionally.
        if scope not in SCOPES:
            raise LegoError(
                "BAD_INPUT",
                f"action {action!r} needs a scope: own, team or all",
                retryable=False)

        matrix = READ_MATRIX if action == "read" else WRITE_MATRIX
        assert scope is not None  # narrowed above; for the type checker
        self._allow(role, action, role in matrix[scope], scope)
        self._check_team_scope(payload, scope)
        return {"allowed": True}

    # -- internals -----------------------------------------------------------

    def _allow(self, role: str, action: str, ok: bool,
               scope: str | None) -> None:
        """The one denial path. Everything refused here is FORBIDDEN."""
        if ok:
            return
        if action == "admin":
            why = f"role {role!r} may not run admin ops (registration is admin-only)"
        elif action == "write" and role == "monitor":
            why = "role monitor may not write anything"
        else:
            why = (f"role {role!r} may not {action} at scope {scope!r}")
        raise LegoError(
            "FORBIDDEN",
            why,
            retryable=False,
            details={"actor_role": role, "action": action, "scope": scope})

    def _check_team_scope(self, payload: RunInput, scope: str) -> None:
        """A team-scoped action reaches only the actor's own team.

        Both ids are already-verified facts. When either is missing the role
        matrix alone decides; when both are present and differ, the resource
        is outside the actor's team and the answer is FORBIDDEN.
        """
        if scope != "team":
            return
        resource = payload.get("resource_team_id")
        actor = payload.get("actor_team_id")
        if resource is not None and actor is not None and resource != actor:
            raise LegoError(
                "FORBIDDEN",
                "team-scoped action refused: the resource belongs to another team",
                retryable=False,
                details={
                    "actor_team_id": actor,
                    "resource_team_id": resource,
                })
