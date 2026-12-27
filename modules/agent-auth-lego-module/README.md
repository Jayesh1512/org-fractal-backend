# agent-auth-lego-module

`orgmap.agent-auth` — the first lego module of the org-fractal backend.
It onboards teams, adds members with roles, and issues and verifies the MCP
credentials agents use. It reads and writes only the agent ledger, which is the
source of truth.

Contract: lego 1.0 (`/tmp/lego-tools/spec/CONTRACT.md`). Structure: ports and
adapters (`spec/CONVENTIONS.md` section 7).

## Ops

| Op | Input | Output | Errors |
|---|---|---|---|
| `run` | `{ callId? }` | `{ ok: true, echoed }` | — |
| `register_team` | `{ caller_token, name, tagline? }` | `{ team_id }` | `TEAM_EXISTS`, `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |
| `add_member` | `{ caller_token, team_id, name, type, role }` | `{ member_id }` | `TEAM_NOT_FOUND`, `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |
| `issue_credential` | `{ caller_token, member_id }` | `{ token }` | `MEMBER_NOT_FOUND`, `BAD_INPUT`, `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |
| `verify` | `{ token }` | `{ member_id, team_id, role }` | `AUTH_FAILED` |

`type` is `person` or `agent`. `role` is `worker`, `lead` or `monitor`.
Handled errors exit 1 with `status: "error"`; the code is stable and
machine-matchable. The manifest declares `"nondeterministic": true` because
`issue_credential` uses randomness.

## Trust

Every write op takes `caller_token`. Before any write the module verifies the
token against the ledger and writes only for role `admin`. A caller never
declares its own role.

The root admin is bootstrapped at deploy time: one `root.bootstrap` line is
appended to the ledger, holding the SHA-256 hash of the root token and no parent
credential. The root token itself lives in the operator's secret store. Every
issued credential records its parent credential, so the chain of trust grows
from the root.

Tokens: the ledger stores only `sha256(token)` as hex. The raw token appears
once, in the `issue_credential` response. Issuing again rotates: the new
`credential.issued` event revokes the old token at once, and `verify` re-reads
the ledger on every call, so it sees the revocation on the next call.

## The ledger

The adapter in `src/adapters.py` is an append-only JSON Lines event store, one
JSON object per line. Nothing ever edits or removes a line. The path comes from
`context.env.LEDGER_PATH` and defaults to `./data/ledger.jsonl` under the
process cwd.

The real agent-ledger Python SDK is not on PyPI, so this module ships with the
JSON-file store. Swapping in the real SDK touches `src/adapters.py` only: it
must satisfy `LedgerPort` in `src/ports.py` (`append(event)` and `events()`),
and no other file changes.

Event types this module writes: `team.registered`, `member.added`,
`credential.issued`. It reads one more, `root.bootstrap`, written only by
deploy tooling.

## Run

```bash
python3 tools/lego_conform.py modules/agent-auth-lego-module
cd modules/agent-auth-lego-module && python3 -m unittest discover -s tests -p 'test_*.py'
```

## Smoke test

`tests/test_smoke.py` spawns the module as a process per call, the same way the
app runtime will. It bootstraps a root token, then proves: team registration
and duplicate rejection, member adds, credential issue and verify, a bad token
failing with `AUTH_FAILED`, token rotation revoking the old token, and a
non-admin caller getting `FORBIDDEN_ROLE` instead of a write.
