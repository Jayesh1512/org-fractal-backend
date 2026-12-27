"""The domain. One class, one public method per op.

Spec: spec/CONVENTIONS.md section 7.

This is the only file you should need to change to make the module do its job. It
receives its collaborators already constructed, depends only on the Protocols in
ports.py, and raises typed errors. It never touches stdin, stdout, or the exit code.

Trust model (docs/ARCHITECTURE.md, "Trust: bootstrap and the token chain"):
- The ledger says who a token belongs to. The caller never self-declares a role.
- The root admin is the token whose hash sits in a root.bootstrap event with no
  parent credential. Every other credential chains from an issuer credential.
- Rotation revokes: the newest credential.issued for a member is the only
  active one, and verify sees the change at once because it re-reads the ledger.
"""
from __future__ import annotations

import hashlib

from errors import LegoError
from ports import ClockPort, IdPort, LedgerPort, SecretPort
from wire import (
    Add_memberInput, Add_memberOutput, Issue_credentialInput,
    Issue_credentialOutput, Register_teamInput, Register_teamOutput,
    RunInput, RunOutput, VerifyInput, VerifyOutput,
)

MEMBER_TYPES = ("person", "agent")
MEMBER_ROLES = ("worker", "lead", "monitor")


def token_hash(token: str) -> str:
    """The ledger stores this and never the raw token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AgentAuthService:
    def __init__(self, ledger: LedgerPort, clock: ClockPort, ids: IdPort,
                 secrets: SecretPort, log) -> None:
        self._ledger = ledger
        self._clock = clock
        self._ids = ids
        self._secrets = secrets
        self._log = log

    # -- ops ---------------------------------------------------------------

    def run(self, payload: RunInput) -> RunOutput:
        """The 'run' op: a ping and a self-description."""
        self._log.info("run started")
        output: RunOutput = {"ok": True, "echoed": payload.get("callId", "")}
        self._log.info("run finished")
        return output

    def register_team(self, payload: Register_teamInput) -> Register_teamOutput:
        caller = self._authenticate(payload["caller_token"], "register_team")
        events = self._ledger.events()
        name = payload["name"]
        for event in events:
            if event.get("type") == "team.registered" and event.get("name") == name:
                raise LegoError(
                    "TEAM_EXISTS",
                    f"a team named {name!r} is already registered",
                    retryable=False,
                    details={"team_id": event.get("team_id")})

        team_id = self._ids.new_id("team")
        self._append("team.registered", {
            "team_id": team_id,
            "name": name,
            "tagline": payload.get("tagline", ""),
            "issued_by": caller["member_id"],
            "issued_by_credential": caller["credential_id"],
        })
        self._log.info("team registered", team_id=team_id)
        return {"team_id": team_id}

    def add_member(self, payload: Add_memberInput) -> Add_memberOutput:
        caller = self._authenticate(payload["caller_token"], "add_member")
        events = self._ledger.events()
        team_id = payload["team_id"]
        if not self._team(events, team_id):
            raise LegoError(
                "TEAM_NOT_FOUND",
                f"no team registered with id {team_id!r}",
                retryable=False)

        member_id = self._ids.new_id("mem")
        self._append("member.added", {
            "member_id": member_id,
            "team_id": team_id,
            "name": payload["name"],
            "member_type": payload["type"],
            "role": payload["role"],
            "issued_by": caller["member_id"],
            "issued_by_credential": caller["credential_id"],
        })
        self._log.info("member added", member_id=member_id, team_id=team_id,
                       role=payload["role"])
        return {"member_id": member_id}

    def issue_credential(self, payload: Issue_credentialInput) -> Issue_credentialOutput:
        caller = self._authenticate(payload["caller_token"], "issue_credential")
        events = self._ledger.events()
        member_id = payload["member_id"]
        member = self._member(events, member_id)
        if member is None:
            raise LegoError(
                "MEMBER_NOT_FOUND",
                f"no member added with id {member_id!r}",
                retryable=False)
        if member.get("member_type") != "agent":
            raise LegoError(
                "BAD_INPUT",
                f"member {member_id!r} is of type {member.get('member_type')!r}; "
                "only agents get MCP credentials",
                retryable=False)

        # The raw token is shown once, in this response, and never stored.
        token = self._secrets.new_token()
        credential_id = self._ids.new_id("cred")
        self._append("credential.issued", {
            "credential_id": credential_id,
            "member_id": member_id,
            "token_hash": token_hash(token),
            "parent_credential_id": caller["credential_id"],
            "issued_by": caller["member_id"],
        })
        self._log.info("credential issued", member_id=member_id,
                       credential_id=credential_id, parent=caller["credential_id"])
        return {"token": token}

    def verify(self, payload: VerifyInput) -> VerifyOutput:
        events = self._ledger.events()
        digest = token_hash(payload["token"])

        for event in reversed(events):
            if (event.get("type") == "root.bootstrap"
                    and event.get("token_hash") == digest):
                # The root admin belongs to no team; its id comes from the event.
                self._log.info("verified root admin",
                               admin_id=event.get("admin_id", "root"))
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
            raise LegoError("AUTH_FAILED", "unknown token", retryable=False)

        credential = events[match_index]
        member_id = credential.get("member_id", "")
        # Rotation is revocation: any newer credential for the same member
        # makes this one invalid at once, because verify re-reads the ledger.
        for event in events[match_index + 1:]:
            if (event.get("type") == "credential.issued"
                    and event.get("member_id") == member_id):
                raise LegoError(
                    "AUTH_FAILED",
                    f"credential for member {member_id!r} was rotated",
                    retryable=False)

        member = self._member(events, member_id)
        if member is None:
            raise LegoError("AUTH_FAILED",
                            f"credential points at unknown member {member_id!r}",
                            retryable=False)
        self._log.info("verified", member_id=member_id, role=member.get("role"))
        return {
            "member_id": member_id,
            "team_id": member.get("team_id", ""),
            "role": member.get("role", ""),
        }

    # -- internals ---------------------------------------------------------

    def _authenticate(self, caller_token: str, op: str) -> dict:
        """Verify the caller token before any write.

        Returns the caller's identity, or raises UNAUTHENTICATED for an unknown
        or rotated token and FORBIDDEN_ROLE for a known non-admin caller.
        """
        events = self._ledger.events()
        digest = token_hash(caller_token)

        for event in reversed(events):
            if (event.get("type") == "root.bootstrap"
                    and event.get("token_hash") == digest):
                return {
                    "member_id": event.get("admin_id", "root"),
                    "credential_id": event.get("credential_id", ""),
                    "role": "admin",
                }

        match_index = None
        for index, event in enumerate(events):
            if (event.get("type") == "credential.issued"
                    and event.get("token_hash") == digest):
                match_index = index
        if match_index is None:
            raise LegoError(
                "UNAUTHENTICATED",
                f"caller_token does not verify against the ledger; op {op!r} not run",
                retryable=False)

        # A rotated token is a dead token, even for reads of own identity.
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
        if member.get("role") != "admin":
            raise LegoError(
                "FORBIDDEN_ROLE",
                f"op {op!r} needs role admin, caller has role {member.get('role')!r}",
                retryable=False,
                details={"member_id": member_id})
        return {
            "member_id": member_id,
            "credential_id": credential.get("credential_id", ""),
            "role": member.get("role", "admin"),
        }

    def _append(self, event_type: str, fields: dict) -> None:
        self._ledger.append({
            "ts": self._clock.now_iso(),
            "type": event_type,
            **fields,
        })

    def _team(self, events: list, team_id: str) -> dict | None:
        found = None
        for event in events:
            if (event.get("type") == "team.registered"
                    and event.get("team_id") == team_id):
                found = event  # keep the newest registration
        return found

    def _member(self, events: list, member_id: str) -> dict | None:
        found = None
        for event in events:
            if (event.get("type") == "member.added"
                    and event.get("member_id") == member_id):
                found = event  # keep the newest record
        return found
