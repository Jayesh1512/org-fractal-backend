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
- agentintercom is reached through the BusPort only; this module is the sole
  door to the bus (docs/ARCHITECTURE.md, "Agent communication").

The messaging rule matrix is NOT the task-write matrix. Messaging is
coordination, not a write to shared state, so the gate is looser:

| Caller role | message a member of own team | message a member of another team |
|---|---|---|
| admin       | yes | yes |
| lead        | yes | yes |
| worker      | yes | no  |
| monitor     | yes | no  |

Any refusal is FORBIDDEN_ROLE, and nothing is sent and nothing is appended.
A monitor may message its own team: it coordinates too, and messaging is not
gated by the task matrix, which forbids monitors because they write nothing
to the ledger. Here the ledger records that a message happened, and the
monitor caused it like any other member.

Events this module appends:
- message.sent {message_id, from_member_id, to_member_id, subject?, ts}
- message.delivered {message_id, from_member_id?, to_member_id, ts}
- message.agent_registered {member_id, agentintercom_agent_id, ts}

The message body is never written to the ledger (PII and volume discipline):
the ledger notes that a message happened, the bus holds the content.
"""
from __future__ import annotations

import hashlib

from errors import LegoError
from ports import BusPort, ClockPort, LedgerPort
from wire import (
    Read_inboxInput, Read_inboxOutput, Register_agentInput,
    Register_agentOutput, RunInput, RunOutput, Send_messageInput,
    Send_messageOutput,
)

MESSAGING_ROLES = ("worker", "lead", "monitor", "admin")
CROSS_TEAM_ROLES = ("lead", "admin")
REGISTER_ROLES = ("lead", "admin")


def token_hash(token: str) -> str:
    """The ledger stores this and never the raw token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AgentSendService:
    def __init__(self, ledger: LedgerPort, clock: ClockPort, bus: BusPort,
                 log) -> None:
        self._ledger = ledger
        self._clock = clock
        self._bus = bus
        self._log = log

    # -- ops ---------------------------------------------------------------

    def run(self, payload: RunInput) -> RunOutput:
        """The 'run' op: a ping and a self-description."""
        self._log.info("run started")
        output: RunOutput = {"ok": True, "echoed": payload.get("callId", "")}
        self._log.info("run finished")
        return output

    def send_message(self, payload: Send_messageInput) -> Send_messageOutput:
        """Deliver a message through the bus, then log that it happened."""
        caller = self._authenticate(payload["caller_token"], "send_message")
        events = self._ledger.events()

        to_member_id = payload["to_member_id"]
        recipient = self._member(events, to_member_id)
        if recipient is None:
            raise LegoError(
                "MEMBER_NOT_FOUND",
                f"no member added with id {to_member_id!r}",
                retryable=False)
        self._authorize_message(caller, recipient, to_member_id)

        recipient_agent = self._agent_identity(events, to_member_id)
        if recipient_agent is None:
            raise LegoError(
                "BUS_IDENTITY_MISSING",
                f"member {to_member_id!r} has no registered agentintercom "
                "agent identity; register_agent first",
                retryable=False)

        bus_body: dict = {"to": recipient_agent, "body": payload["body"]}
        receipt = self._bus.post("/v1/messages", bus_body)
        message_id = self._receipt_id(receipt)

        event_fields: dict = {
            "message_id": message_id,
            "from_member_id": caller["member_id"],
            "to_member_id": to_member_id,
        }
        if "subject" in payload:
            event_fields["subject"] = payload["subject"]
        self._append(events, "message.sent", event_fields)
        self._log.info("message sent", message_id=message_id,
                       to_member_id=to_member_id)
        return {"message_id": message_id, "delivered": True}

    def read_inbox(self, payload: Read_inboxInput) -> Read_inboxOutput:
        """Reserve and commit the caller's inbox, then log each delivery."""
        caller = self._authenticate(payload["caller_token"], "read_inbox")
        events = self._ledger.events()

        agent_id = self._agent_identity(events, caller["member_id"])
        if agent_id is None:
            raise LegoError(
                "BUS_IDENTITY_MISSING",
                f"member {caller['member_id']!r} has no registered "
                "agentintercom agent identity; register_agent first",
                retryable=False)

        reserve_body: dict = {}
        if "wait_ms" in payload:
            # The bus waits up to 25000 ms; give the transport room for the
            # wait plus overhead, under the module's own 30 s budget.
            reserve_body["waitMs"] = payload["wait_ms"]
            timeout = 5.0 + payload["wait_ms"] / 1000.0
        else:
            timeout = 10.0
        reservation = self._bus.post("/v1/inbox/reserve", reserve_body,
                                     timeout=timeout)
        if reservation is None:
            self._log.info("inbox empty")
            return {"messages": []}

        reservation_id = self._reservation_id(reservation)
        delivered = self._bus.post(
            f"/v1/inbox/{reservation_id}/commit", {}, timeout=timeout)
        messages = list(delivered) if isinstance(delivered, list) else []

        for message in messages:
            fields: dict = {
                "message_id": self._message_id(message),
                "to_member_id": caller["member_id"],
            }
            sender = message.get("from") if isinstance(message, dict) else None
            if sender:
                # The bus knows sender agent ids; the ledger speaks member
                # ids. Map when the sender registered, else keep the bus id.
                fields["from_member_id"] = \
                    self._member_for_agent(events, sender) or sender
            self._append(events, "message.delivered", fields)
        self._log.info("inbox read", count=len(messages))
        return {"messages": messages}

    def register_agent(self,
                       payload: Register_agentInput) -> Register_agentOutput:
        """Map the caller's member id to its bus identity, lead or admin only."""
        caller = self._authenticate(payload["caller_token"], "register_agent")
        if caller["role"] not in REGISTER_ROLES:
            raise self._forbidden(
                caller,
                f"role {caller['role']!r} may not register an agentintercom "
                "identity; lead or admin required")

        events = self._ledger.events()
        agent_id = payload["agentintercom_agent_id"]
        self._append(events, "message.agent_registered", {
            "member_id": caller["member_id"],
            "agentintercom_agent_id": agent_id,
        })
        self._log.info("agent registered on the bus", member_id=caller["member_id"])
        return {
            "member_id": caller["member_id"],
            "agentintercom_agent_id": agent_id,
            "registered": True,
        }

    # -- authentication ------------------------------------------------------

    def _authenticate(self, caller_token: str, op: str) -> dict:
        """Verify the caller token before any work.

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

    # -- authorization -------------------------------------------------------

    def _forbidden(self, caller: dict, why: str) -> LegoError:
        return LegoError(
            "FORBIDDEN_ROLE",
            why,
            retryable=False,
            details={"member_id": caller["member_id"], "role": caller["role"]})

    def _authorize_message(self, caller: dict, recipient: dict,
                           to_member_id: str) -> None:
        """Who may message whom: own team for every role, cross team for
        lead and admin only. See the matrix in the module docstring."""
        if recipient.get("team_id", "") == caller["team_id"]:
            return
        if caller["role"] in CROSS_TEAM_ROLES:
            return
        raise self._forbidden(
            caller,
            f"messaging across teams needs lead or admin; member "
            f"{to_member_id!r} is not in the caller's team")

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

    def _agent_identity(self, events: list, member_id: str) -> str | None:
        """The member's newest registered agentintercom identity, if any."""
        found = None
        for event in events:
            if (event.get("type") == "message.agent_registered"
                    and event.get("member_id") == member_id):
                found = event  # keep the newest registration
        if found is None:
            return None
        return found.get("agentintercom_agent_id") or None

    def _member_for_agent(self, events: list, agent_id: str) -> str | None:
        """Reverse lookup: the member a bus agent id is registered to."""
        for event in reversed(events):
            if (event.get("type") == "message.agent_registered"
                    and event.get("agentintercom_agent_id") == agent_id):
                return event.get("member_id") or None
        return None

    def _receipt_id(self, receipt) -> str:
        """The message id from a durable delivery receipt."""
        if isinstance(receipt, dict):
            message_id = receipt.get("messageId") or receipt.get("id")
            if message_id:
                return str(message_id)
        raise LegoError(
            "BUS_REJECTED",
            "the delivery receipt carried no message id",
            retryable=False)

    def _reservation_id(self, reservation: dict) -> str:
        reservation_id = reservation.get("id") \
            or reservation.get("reservationId")
        if not reservation_id:
            raise LegoError(
                "BUS_REJECTED",
                "the inbox reservation carried no id",
                retryable=False)
        return str(reservation_id)

    def _message_id(self, message: dict) -> str:
        return str(message.get("id") or message.get("messageId") or "")
