# agent-send-module

`orgmap.agent-send` — the only module that knows agentintercom exists. It
delivers an agent-to-agent message through the bus and logs the fact in the
agent-ledger. The bus moves bytes; the ledger remembers that a message
happened. The message body never reaches the ledger.

Contract: lego 1.0 (`/tmp/lego-tools/spec/CONTRACT.md`). Structure: ports and
adapters (`spec/CONVENTIONS.md` section 7). The file-by-file shape, the verify
semantics and the ledger adapter are the same as in `task-mutate-module`;
the modules never import each other.

## Ops

| Op | Input | Output | Errors |
|---|---|---|---|
| `run` | `{ callId? }` | `{ ok: true, echoed }` | — |
| `send_message` | `{ caller_token, to_member_id, body, subject? }` | `{ message_id, delivered: true }` | `MEMBER_NOT_FOUND`, `BUS_IDENTITY_MISSING`, `BUS_UNAVAILABLE`, `BUS_REJECTED`, `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |
| `read_inbox` | `{ caller_token, wait_ms? }` | `{ messages: [...] }` | `BUS_IDENTITY_MISSING`, `BUS_UNAVAILABLE`, `BUS_REJECTED`, `UNAUTHENTICATED` |
| `register_agent` | `{ caller_token, agentintercom_agent_id }` | `{ member_id, agentintercom_agent_id, registered: true }` | `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |

`send_message` posts the documented `sendMessageInput` (`{to, body}`) to
`POST /v1/messages` with the caller's bus agent token as Bearer. A 202 with
`ok: true` counts as delivered; the durable receipt supplies the
`message_id`. `subject` is ledger-only: the bus rejects unknown fields, so
the subject travels in the `message.sent` event, not on the wire.
`read_inbox` reserves (`POST /v1/inbox/reserve`, optional `waitMs` 0..25000)
and commits (`POST /v1/inbox/{reservationId}/commit`), then appends one
`message.delivered` event per message.

## The messaging rule matrix

Messaging is coordination, not a write to shared state, so the gate is
looser than the task-write matrix. Any refusal is `FORBIDDEN_ROLE`, and
nothing is sent and nothing is appended:

| Caller role | message a member of own team | message across teams | register a bus identity |
|---|---|---|---|
| `admin` | yes | yes | yes |
| `lead` | yes | yes | yes |
| `worker` | yes | no | no |
| `monitor` | yes | no | no |

A monitor may message its own team: the task matrix forbids monitors
because they write nothing to the ledger, and here the ledger only records
that a message happened. Cross-team messaging is a lead or admin call.

Every op first verifies `caller_token` against the ledger with agent-auth's
semantics: unknown or rotated token → `UNAUTHENTICATED`, and the caller
never self-declares a role.

## Bus identity

The bus addresses agents, the ledger addresses members. `register_agent`
maps the caller's member id to its `agentintercom_agent_id` by appending
`message.agent_registered {member_id, agentintercom_agent_id}`; the newest
registration wins. `send_message` needs the recipient's identity and
`read_inbox` needs the caller's; a member without one gets
`BUS_IDENTITY_MISSING` (not retryable — register first).

## Bus errors are data

- Missing `AGENTINTERCOM_URL` or `AGENTINTERCOM_TOKEN` in `context.env`,
  or an unreachable runtime → `BUS_UNAVAILABLE`, `retryable: true`.
- An `{ok: false}` envelope, or a receipt without a message id →
  `BUS_REJECTED`. `retryable` is true only for the transient family:
  `BACKPRESSURE`, `INTERNAL`, or any HTTP 5xx. The module never crashes on
  a bus answer.

## Events

Event types this module writes: `message.sent` (`message_id`,
`from_member_id`, `to_member_id`, `subject?`), `message.delivered`
(`message_id`, `from_member_id?` — the sender's bus id mapped back to a
member id when it can be, `to_member_id`) and `message.agent_registered`
(`member_id`, `agentintercom_agent_id`). The module also reads the events
agent-auth writes (`root.bootstrap`, `credential.issued`, `member.added`)
to verify callers and resolve members.

## The ledger and the bus

The ledger adapter in `src/adapters.py` is an append-only JSON Lines event
store, identical to the one in `task-mutate-module`. The path comes from
`context.env.LEDGER_PATH` and defaults to `./data/ledger.jsonl`. The bus
adapter is a stdlib `urllib` client speaking the agentintercom 0.1 HTTP
protocol; the base URL is a loopback runtime, documented as
`http://127.0.0.1:4765`, taken from `context.env.AGENTINTERCOM_URL`. Both
adapters sit behind ports in `src/ports.py`; swapping either touches
`src/adapters.py` only.

## Determinism

The manifest declares `"nondeterministic": true`: the module talks to a
remote service whose answers change, mints nothing but reads wall-clock
time for event `ts`, and every inbox read depends on bus state.

## Run

```bash
python3 /tmp/lego-tools/tools/lego_conform.py modules/agent-send-module
cd modules/agent-send-module && python3 -m unittest discover
```

Seventeen tests spawn the module as a process per call against a fixture
agentintercom (stdlib `http.server` on a random loopback port): the ping;
a happy-path send that asserts the receipt, the `message.sent` event and
that the body text is absent from the ledger file; unknown recipient;
worker and monitor refused across teams; monitor and lead allowed on their
own or foreign teams; sending to a member without a bus identity; a
missing bus URL; a bus `ok: false` answer (`BACKPRESSURE`, retryable, and
`INVALID_ARGUMENT`, not retryable); an unknown token; a happy-path inbox
read with reserve, commit and a `message.delivered` event; an empty
reservation; reading without a registered identity; and `register_agent`
mapping the caller so a later `read_inbox` resolves its identity — plus
the worker and monitor refusals for that op.
