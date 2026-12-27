#!/usr/bin/env python3
"""Behaviour tests for orgmap.agent-send.

Spawns the module as a process per call, exactly like the app runtime will:
one JSON request on stdin, one JSON envelope on stdout, exit code checked.
Conformance is proven by tools/lego_conform.py; this file proves the module
actually authorizes callers, talks to the bus, and appends the events it
claims -- and that the message body never reaches the ledger.

No real bus is needed: a fixture agentintercom (stdlib http.server on a
random loopback port) speaks the documented envelope, {ok: true, result}
with 202 on POST /v1/messages, and can be told to answer {ok: false} or go
silent per test.

The ledger fixtures (root.bootstrap, team.registered, member.added,
credential.issued) are appended directly, the way deploy tooling and the
agent-auth module write them. This module never writes those event types
itself.
"""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import subprocess
import tempfile
import threading
import unittest

MODULE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(MODULE_DIR, "src", "main.py")
MODULE_ID = "orgmap.agent-send"

ROOT_TOKEN = "root-token-smoke-test"
BUS_TOKEN = "bus-token-smoke-test"

RECEIPT = {"messageId": "msg_bus_1", "state": "queued",
           "acceptedAt": "2026-01-01T00:00:00.000Z"}
IN_MESSAGE = {
    "id": "msg_in_1", "scopeId": "scope_1",
    "from": "agt_sender", "fromKind": "agent",
    "to": "agt_me", "toKind": "agent",
    "mode": "notify", "body": "the sender says hello",
    "context": [], "state": "reserved",
    "createdAt": "2026-01-01T00:00:00.000Z",
}
RESERVATION = {"id": "res_1", "expiresAt": "2026-01-01T00:01:00.000Z",
               "messages": [IN_MESSAGE]}


class FakeBusState:
    """What the fixture bus answers, and what it has been asked."""

    def __init__(self):
        self.requests = []  # {"path", "authorization", "body"}
        self.overrides = []  # (predicate(path) -> bool, [(status, payload)])
        self._lock = threading.Lock()

    def respond(self, path: str) -> tuple[int, dict]:
        with self._lock:
            for predicate, script in self.overrides:
                if predicate(path) and script:
                    status, payload = script.pop(0)
                    if script:
                        continue  # consumed; next call falls through
                    return status, payload
        return self.default(path)

    def default(self, path: str) -> tuple[int, dict]:
        if path == "/v1/messages":
            return 202, {"ok": True, "result": dict(RECEIPT)}
        if path == "/v1/inbox/reserve":
            return 200, {"ok": True, "result": json.loads(json.dumps(RESERVATION))}
        if path.startswith("/v1/inbox/") and path.endswith("/commit"):
            message = json.loads(json.dumps(IN_MESSAGE))
            message["state"] = "delivered"
            return 200, {"ok": True, "result": [message]}
        return 404, {"ok": False, "error": {"code": "NOT_FOUND",
                                            "message": f"no route {path}"}}

    def hit(self, path_prefix: str) -> list[dict]:
        return [r for r in self.requests if r["path"].startswith(path_prefix)]


class _FixtureHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - http.server spells it this way
        state = self.server.state
        length = int(self.headers.get("Content-Length", 0) or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            body = None
        state.requests.append({
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "body": body,
        })
        status, payload = state.respond(self.path)
        payload_bytes = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload_bytes)))
        self.end_headers()
        self.wfile.write(payload_bytes)

    def log_message(self, *args):  # silence the per-request chatter
        pass


def start_bus() -> tuple[FakeBusState, str, http.server.ThreadingHTTPServer]:
    state = FakeBusState()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    server.state = state
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return state, f"http://127.0.0.1:{server.server_address[1]}", server


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AgentSendTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="agent-send-smoke-")
        self.ledger = os.path.join(self._tmp.name, "ledger.jsonl")
        self._bus_state, self.bus_url, self._bus_server = start_bus()
        self.state = self._bus_state
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self._stop_bus)
        # Deploy-time step: the ledger learns the root admin's token hash.
        self.append_events([{
            "ts": "2026-01-01T00:00:00.000Z", "type": "root.bootstrap",
            "admin_id": "root", "credential_id": "cred_root",
            "token_hash": digest(ROOT_TOKEN),
        }])

    def _stop_bus(self):
        self._bus_server.shutdown()
        self._bus_server.server_close()

    # -- helpers -------------------------------------------------------------

    def call(self, op: str, payload: dict, call_id: str = "smoke-1",
             with_bus: bool = True) -> tuple[int, dict]:
        """One contract invocation: one request in, one envelope out."""
        env = {"LEDGER_PATH": self.ledger}
        if with_bus:
            env["AGENTINTERCOM_URL"] = self.bus_url
            env["AGENTINTERCOM_TOKEN"] = BUS_TOKEN
        request = {
            "contract": "1.0",
            "callId": call_id,
            "moduleId": MODULE_ID,
            "op": op,
            "input": payload,
            "context": {"cwd": MODULE_DIR, "env": env},
        }
        proc = subprocess.run(
            ["python3", MAIN],
            input=json.dumps(request).encode("utf-8"),
            capture_output=True,
            cwd=MODULE_DIR,
            timeout=30,
        )
        body = json.loads(proc.stdout.decode("utf-8"))
        return proc.returncode, body

    def read_events(self) -> list:
        with open(self.ledger, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def ledger_text(self) -> str:
        with open(self.ledger, encoding="utf-8") as handle:
            return handle.read()

    def append_events(self, events: list) -> None:
        with open(self.ledger, "a", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event) + "\n")

    def event_types(self) -> list:
        return [e.get("type") for e in self.read_events()]

    def seed_team(self, team_id: str) -> None:
        self.append_events([{
            "ts": "2026-01-01T00:00:00.000Z", "type": "team.registered",
            "team_id": team_id, "name": f"Team {team_id}", "tagline": "",
        }])

    def seed_member(self, team_id: str, member_id: str, name: str,
                    role: str) -> None:
        self.seed_team(team_id)
        self.append_events([{
            "ts": "2026-01-01T00:00:00.000Z", "type": "member.added",
            "member_id": member_id, "team_id": team_id, "name": name,
            "member_type": "agent", "role": role,
        }])

    def credential_event(self, member_id: str, token: str) -> None:
        """Issue a credential the way agent-auth would, hash only."""
        self.append_events([{
            "ts": "2026-01-01T00:00:00.000Z", "type": "credential.issued",
            "credential_id": f"cred_{member_id}", "member_id": member_id,
            "token_hash": digest(token), "parent_credential_id": "cred_root",
        }])

    def register(self, member_id: str, agent_id: str) -> None:
        """A bus identity mapping, as register_agent would write it."""
        self.append_events([{
            "ts": "2026-01-01T00:00:00.000Z", "type": "message.agent_registered",
            "member_id": member_id, "agentintercom_agent_id": agent_id,
        }])

    def registered_pair(self, role: str = "worker") -> tuple[str, str]:
        """A credentialed sender in team_x and a registered recipient:
        (recipient_member_id, sender_token)."""
        self.seed_member("team_x", "mem_a", "Sender", role)
        self.seed_member("team_x", "mem_b", "Recipient", "worker")
        self.credential_event("mem_a", "token-a")
        self.register("mem_b", "agt_recipient")
        return "mem_b", "token-a"

    # -- run -------------------------------------------------------------------

    def test_run_pings_and_echoes_callid(self):
        code, body = self.call("run", {"callId": "hello-42"}, call_id="ping-abc")
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["callId"], "ping-abc")
        self.assertEqual(body["output"], {"ok": True, "echoed": "hello-42"})

    # -- send_message ----------------------------------------------------------

    def test_send_message_delivers_and_logs_the_event_without_the_body(self):
        to_member_id, token = self.registered_pair()
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": to_member_id,
            "body": "secret handover text", "subject": "handover",
        })
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["output"],
                         {"message_id": "msg_bus_1", "delivered": True})

        # The bus got the agent-token bearer and the documented body shape.
        sent = self.state.hit("/v1/messages")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["authorization"], f"Bearer {BUS_TOKEN}")
        self.assertEqual(sent[0]["body"], {"to": "agt_recipient",
                                           "body": "secret handover text"})

        # The ledger notes that a message happened -- and nothing else.
        self.assertIn("message.sent", self.event_types())
        event = [e for e in self.read_events()
                 if e.get("type") == "message.sent"][0]
        self.assertEqual(event["message_id"], "msg_bus_1")
        self.assertEqual(event["from_member_id"], "mem_a")
        self.assertEqual(event["to_member_id"], "mem_b")
        self.assertEqual(event["subject"], "handover")
        self.assertNotIn("secret handover text", self.ledger_text())

    def test_send_message_to_an_unknown_member_is_member_not_found(self):
        _, token = self.registered_pair()
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": "mem_nope",
            "body": "anyone there?",
        })
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "MEMBER_NOT_FOUND")
        self.assertNotIn("message.sent", self.event_types())
        self.assertEqual(self.state.hit("/v1/messages"), [])

    def test_a_worker_cannot_message_across_teams(self):
        _, token = self.registered_pair()
        self.seed_member("team_y", "mem_c", "Outsider", "worker")
        self.register("mem_c", "agt_outsider")
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": "mem_c", "body": "hello?",
        })
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE")
        self.assertNotIn("message.sent", self.event_types())
        self.assertEqual(self.state.hit("/v1/messages"), [])

    def test_a_monitor_may_message_its_own_team(self):
        to_member_id, token = self.registered_pair(role="monitor")
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": to_member_id,
            "body": "coordinate, not write",
        })
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"]["delivered"], True)

    def test_a_monitor_cannot_message_across_teams(self):
        _, token = self.registered_pair(role="monitor")
        self.seed_member("team_y", "mem_c", "Outsider", "worker")
        self.register("mem_c", "agt_outsider")
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": "mem_c", "body": "hello?",
        })
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE")

    def test_a_lead_may_message_across_teams(self):
        _, token = self.registered_pair(role="lead")
        self.seed_member("team_y", "mem_c", "Outsider", "worker")
        self.register("mem_c", "agt_outsider")
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": "mem_c", "body": "cross-team",
        })
        self.assertEqual(code, 0, body)

    def test_sending_to_a_member_without_a_bus_identity_is_bus_identity_missing(self):
        _, token = self.registered_pair()
        self.seed_member("team_x", "mem_d", "No identity", "worker")
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": "mem_d", "body": "hello?",
        })
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "BUS_IDENTITY_MISSING")
        self.assertEqual(self.state.hit("/v1/messages"), [])

    def test_a_missing_bus_url_is_bus_unavailable_and_retryable(self):
        to_member_id, token = self.registered_pair()
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": to_member_id,
            "body": "no bus configured",
        }, with_bus=False)
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "BUS_UNAVAILABLE")
        self.assertEqual(body["error"]["retryable"], True)
        self.assertNotIn("message.sent", self.event_types())

    def test_a_bus_error_envelope_is_bus_rejected_not_a_crash(self):
        """A {ok: false} answer from the bus is data, never a traceback."""
        to_member_id, token = self.registered_pair()
        self.state.overrides.append((
            lambda path: path == "/v1/messages",
            [(429, {"ok": False, "error": {
                "code": "BACKPRESSURE", "message": "slow down"}})],
        ))
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": to_member_id,
            "body": "pressured",
        })
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "BUS_REJECTED")
        self.assertEqual(body["error"]["retryable"], True)
        self.assertEqual(body["error"]["details"]["bus_code"], "BACKPRESSURE")
        self.assertNotIn("message.sent", self.event_types())

    def test_a_firm_bus_error_is_not_retryable(self):
        to_member_id, token = self.registered_pair()
        self.state.overrides.append((
            lambda path: path == "/v1/messages",
            [(400, {"ok": False, "error": {
                "code": "INVALID_ARGUMENT", "message": "bad body"}})],
        ))
        code, body = self.call("send_message", {
            "caller_token": token, "to_member_id": to_member_id,
            "body": "rejected outright",
        })
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["retryable"], False)

    def test_an_unknown_caller_token_is_unauthenticated(self):
        to_member_id, _ = self.registered_pair()
        code, body = self.call("send_message", {
            "caller_token": "garbage", "to_member_id": to_member_id,
            "body": "who am I",
        })
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "UNAUTHENTICATED")
        self.assertNotIn("message.sent", self.event_types())

    # -- read_inbox ------------------------------------------------------------

    def test_read_inbox_reserves_commits_and_logs_deliveries(self):
        self.seed_member("team_x", "mem_me", "Receiver", "worker")
        self.credential_event("mem_me", "token-me")
        self.register("mem_me", "agt_me")

        code, body = self.call("read_inbox", {
            "caller_token": "token-me", "wait_ms": 0,
        })
        self.assertEqual(code, 0, body)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(len(body["output"]["messages"]), 1)
        self.assertEqual(body["output"]["messages"][0]["id"], "msg_in_1")

        reserve = self.state.hit("/v1/inbox/reserve")
        self.assertEqual(len(reserve), 1)
        self.assertEqual(reserve[0]["body"], {"waitMs": 0})
        commit = self.state.hit("/v1/inbox/res_1/commit")
        self.assertEqual(len(commit), 1)

        delivered = [e for e in self.read_events()
                     if e.get("type") == "message.delivered"]
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0]["message_id"], "msg_in_1")
        self.assertEqual(delivered[0]["to_member_id"], "mem_me")
        # The sender's bus id is mapped back to a member id when it can be.
        self.assertIn("from_member_id", delivered[0])

    def test_read_inbox_with_an_empty_reservation_returns_no_messages(self):
        self.seed_member("team_x", "mem_me", "Receiver", "worker")
        self.credential_event("mem_me", "token-me")
        self.register("mem_me", "agt_me")
        self.state.overrides.append((
            lambda path: path == "/v1/inbox/reserve",
            [(200, {"ok": True, "result": None})],
        ))
        code, body = self.call("read_inbox", {"caller_token": "token-me"})
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"], {"messages": []})
        self.assertEqual(self.state.hit("/commit"), [])
        self.assertNotIn("message.delivered", self.event_types())

    def test_read_inbox_without_a_registered_identity_is_bus_identity_missing(self):
        self.seed_member("team_x", "mem_me", "Receiver", "worker")
        self.credential_event("mem_me", "token-me")
        code, body = self.call("read_inbox", {"caller_token": "token-me"})
        self.assertEqual(code, 1, body)
        self.assertEqual(body["error"]["code"], "BUS_IDENTITY_MISSING")
        self.assertEqual(self.state.hit("/v1/inbox/reserve"), [])

    # -- register_agent ----------------------------------------------------------

    def test_register_agent_maps_the_caller_then_read_inbox_resolves_it(self):
        self.seed_member("team_x", "mem_lead", "Lead", "lead")
        self.credential_event("mem_lead", "token-lead")

        code, body = self.call("register_agent", {
            "caller_token": "token-lead",
            "agentintercom_agent_id": "agt_lead_9",
        })
        self.assertEqual(code, 0, body)
        self.assertEqual(body["output"], {
            "member_id": "mem_lead", "agentintercom_agent_id": "agt_lead_9",
            "registered": True,
        })
        registered = [e for e in self.read_events()
                      if e.get("type") == "message.agent_registered"]
        self.assertEqual(len(registered), 1)
        self.assertEqual(registered[0]["member_id"], "mem_lead")
        self.assertEqual(registered[0]["agentintercom_agent_id"], "agt_lead_9")

        # The fresh mapping is enough for the inbox to resolve the identity.
        code, body = self.call("read_inbox", {"caller_token": "token-lead"})
        self.assertEqual(code, 0, body)
        self.assertEqual(self.state.hit("/v1/inbox/reserve"), [
            {"path": "/v1/inbox/reserve",
             "authorization": f"Bearer {BUS_TOKEN}", "body": {}},
        ])

    def test_register_agent_needs_lead_or_admin(self):
        self.seed_member("team_x", "mem_a", "Worker", "worker")
        self.credential_event("mem_a", "token-a")
        self.seed_member("team_x", "mem_mon", "Monitor", "monitor")
        self.credential_event("mem_mon", "token-mon")
        for token in ("token-a", "token-mon"):
            code, body = self.call("register_agent", {
                "caller_token": token, "agentintercom_agent_id": "agt_x",
            })
            self.assertEqual(code, 1, body)
            self.assertEqual(body["error"]["code"], "FORBIDDEN_ROLE")
        self.assertNotIn("message.agent_registered", self.event_types())


if __name__ == "__main__":
    unittest.main()
