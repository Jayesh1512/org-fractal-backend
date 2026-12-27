# task-mutate-module

`orgmap.task-mutate` — the write lego for tasks. It assigns tasks and moves
them: status and progress. Every op appends an event to the agent-ledger and
nothing else. It reads and writes only the ledger, which is the source of
truth.

Contract: lego 1.0 (`/tmp/lego-tools/spec/CONTRACT.md`). Structure: ports and
adapters (`spec/CONVENTIONS.md` section 7). The file-by-file shape, the verify
semantics and the ledger adapter are the same as in `agent-auth-lego-module`;
the modules never import each other.

## Ops

| Op | Input | Output | Errors |
|---|---|---|---|
| `run` | `{ callId? }` | `{ ok: true, echoed }` | — |
| `assign_task` | `{ caller_token, member_id, title, priority?, due? }` | `{ task_id }` | `MEMBER_NOT_FOUND`, `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |
| `update_status` | `{ caller_token, task_id, status }` | `{ task_id, status, progress_effective }` | `TASK_NOT_FOUND`, `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |
| `update_progress` | `{ caller_token, task_id, progress }` | `{ task_id, progress }` | `TASK_NOT_FOUND`, `BAD_INPUT`, `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |

`status` is `todo`, `in-progress`, `review`, `done` or `blocked`. `priority`
is `low`, `medium`, `high` or `critical`, and defaults to `medium` when
absent. `progress` is an integer, 0 to 100; out of range is rejected with
`BAD_INPUT`. `progress_effective` is 100 when the new status is `done` —
`org-project` clamps a done transition to 100 in the projection — and the
task's current progress otherwise.

## Authorization matrix

Every write op takes `caller_token`. The module verifies it against the
ledger with agent-auth's semantics: unknown or rotated token →
`UNAUTHENTICATED`, and the caller never self-declares a role. Role then
scopes the write:

| Caller role | `assign_task` | `update_status` / `update_progress` |
|---|---|---|
| `admin` (root or credential chain) | any member | any task |
| `lead` | any member of own team | tasks owned by members of own team |
| `worker` | own member id only | own tasks only |
| `monitor` | refused | refused |

Any refusal is `FORBIDDEN_ROLE`, and nothing is appended.

## Determinism

The manifest declares `"nondeterministic": true`. Two facts make that
honest:

1. `assign_task` mints a fresh time-ordered id per call, so two identical
   calls never produce byte-identical output.
2. The appended event's `ts` comes from the wall clock.

The `run` op alone is deterministic, so the conformance probe passes either
way; the flag is set for the write ops, where caching an output or replaying
a call would be wrong.

## Events

Event types this module writes: `task.assigned`
(`task_id`, `member_id`, `title`, `priority?`, `due?`, plus `assigned_by`),
`task.status_changed` (`task_id`, `status`, plus `changed_by`) and
`task.progress_changed` (`task_id`, `progress`, plus `changed_by`). The
vocabulary is the one `org-project` folds; the extra `assigned_by` /
`changed_by` fields carry attribution and are ignored by the fold. The
module also reads the events agent-auth writes (`root.bootstrap`,
`credential.issued`, `member.added`) to verify callers and resolve members.

Task ids are UUIDv7-shaped: 48 bits of unix milliseconds, then random bits.
Time-ordered, so sorting ids sorts tasks by creation time.

## The ledger

The adapter in `src/adapters.py` is an append-only JSON Lines event store,
one JSON object per line, identical to the one in `agent-auth-lego-module`.
Nothing ever edits or removes a line. The path comes from
`context.env.LEDGER_PATH` and defaults to `./data/ledger.jsonl` under the
process cwd. Swapping in the real ledger SDK touches `src/adapters.py` only:
it must satisfy `LedgerPort` in `src/ports.py`.

### Optional agent-ledger SDK adapter

The compforge/agent-ledger SDK (0.2.0, commit
`60420820fe4a09fcd968538418ac1e2f74acd899`) ships as a second `LedgerPort`
adapter, `AgentLedgerStore`, in the same `src/adapters.py`. The default
stays stdlib-only; the SDK adapter is opt-in.

- **Selection**: `context.env` `LEDGER_BACKEND=agentledger` selects the SDK
  adapter over SQLite at `LEDGER_SQLITE_PATH` (default
  `./data/ledger.sqlite`). Anything else, or a missing variable, keeps
  `JsonlLedger`. Because the runner starts the module with exactly the
  `context.env` allowlist as its process env, and `main.py` constructs the
  ledger at one fixed site, the constructor reads `LEDGER_BACKEND` from the
  process env; apps that hold the env dict call `adapters.make_ledger(env)`.
- **Mapping**: one org event = one SDK Event on one dedicated lane; the
  whole org event JSON is the Event payload; the Event type is
  `lane.org.fractal/<type>` (the SDK requires its own subject prefix);
  append uses the SDK's lane-local optimistic concurrency (`expected_last_seq`
  = the lane head read in the same call); read = `read_lane` from seq 0.
- **Install**: `pip install -r requirements-agentledger.txt` from this
  directory. Exact pins only; the default mode installs nothing and never
  imports the SDK — the import is lazy, inside the adapter's methods.
- **Tests**: `tests/test_ledger_adapters.py` runs the same append scenario
  through both adapters and asserts equal reads. SDK-backed cases skip when
  the SDK is absent; the suite is green in both modes.

## Run

```bash
python3 /tmp/lego-tools/tools/lego_conform.py modules/task-mutate-module
cd modules/task-mutate-module && python3 -m unittest discover
```

Fourteen tests spawn the module as a process per call: the ping, admin
assignment, a worker assigning to itself, a lead assigning inside but not
outside the team, a worker updating its own task, `done` reporting
`progress_effective` 100, an unknown task id, a worker refused on another
member's task, a monitor refused on every write, an unknown token, progress
101 and -1 rejected, and a fold round-trip that writes events through this
module's service and runs `org-project` over them as a process, asserting
the Org shows the final status and progress.
