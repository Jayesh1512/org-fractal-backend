# mock-seed-module

`orgmap.mock-seed` — the one-time loader of the demo org. It seeds the
agent-ledger with the teams, members and tasks the frontend map renders from
its mock data (`src/data/mockData.ts` in the frontend repo), then stamps a
`seed.marker` so it never seeds the same ledger twice. It reads and writes
only the ledger, which is the source of truth.

Contract: lego 1.0 (`/tmp/lego-tools/spec/CONTRACT.md`). Structure: ports and
adapters (`spec/CONVENTIONS.md` section 7). The file-by-file shape, the verify
semantics and the ledger adapter are the same as in `task-mutate-module`;
the modules never import each other.

## Ops

| Op | Input | Output | Errors |
|---|---|---|---|
| `run` | `{ callId? }` | `{ ok: true, echoed }` | — |
| `seed` | `{ caller_token, ledger_path? }` | `{ seeded: true, teams, members, tasks, events }` or `{ seeded: false, reason: "ALREADY_SEEDED" }` | `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |
| `reset` | `{ caller_token }` | — (never succeeds) | `RESET_UNSUPPORTED`, `UNAUTHENTICATED`, `FORBIDDEN_ROLE` |

`seed` is ok in both outcomes: an already-seeded ledger is not an error, it is
the idempotent answer. `events` counts the events appended by this call,
including the final `seed.marker`. `ledger_path` is an optional override; the
default stays `context.env.LEDGER_PATH`, which is how the app normally points
the module at its ledger.

## What seed writes

One batch, in this order, then the marker last:

1. `team.registered` × 3 — teams `Ravi`, `JC`, `JS`, with mockData's taglines.
2. `member.added` × 13 — the same people and agents as mockData, same order.
3. `task.assigned` × 53 — mockData's titles, priorities and due hints.
4. `task.status_changed` and `task.progress_changed` — only the events needed
   to bring each task to its mockData status and progress. A `todo` task at
   progress 0 needs none; a `done` task needs one `task.status_changed` (the
   fold sets progress 100); the rest get the two change events.
5. `seed.marker` — `{ teams, members, tasks, seeded_by }`, the flag that makes
   the seed one-time.

Attribution follows the architecture's rule that the ledger records who caused
every fact: `registered_by` on teams, `added_by` on members, `assigned_by` and
`changed_by` on tasks, `seeded_by` on the marker. All carry the caller's
member id (`root` for the bootstrap admin).

## Authorization

`seed` and `reset` take `caller_token` and verify it against the ledger with
agent-auth's semantics, copied from `task-mutate-module`: unknown or rotated
token → `UNAUTHENTICATED`, and the caller never self-declares a role. Both ops
are admin-only; any other role is `FORBIDDEN_ROLE`, and nothing is appended.

## Reset is refused, on purpose

The ledger is append-only: nothing is ever edited or removed, so a reset would
have to break the one rule the store has. `reset` therefore always refuses
with `RESET_UNSUPPORTED` (after the admin check, so a non-admin learns nothing
from the attempt). To re-seed, point `LEDGER_PATH` at a fresh file and call
`seed` there. The module deletes nothing.

## Idempotency and crash recovery

Every id is derived deterministically from name slugs — team `Ravi` →
`team-ravi`, member `sourcer` → `mem-sourcer`, and tasks as
`task-<member-slug>-<n>` with `n` the task's 1-based position for that member.
The ids are stable across runs; the module invents none.

That makes the seed recoverable. If the process dies mid-seed, the ledger may
hold a partial seed without a marker. The next `seed` call:

- finds no marker, so it proceeds;
- skips every fact the ledger already holds (existing `team_id` in
  `team.registered`, existing `member_id` in `member.added`, existing
  `task_id` in `task.assigned`);
- re-derives each task's folded state and appends only the change events that
  still move it toward its mockData status and progress;
- writes the marker.

A ledger that already has a marker returns `{ seeded: false,
reason: "ALREADY_SEEDED" }` and nothing is appended.

## Determinism

The manifest declares no `nondeterministic` flag, because the module's output
is deterministic: ids come from name slugs, counts come from the fixed demo
dataset, and the `run` op is a pure ping. The events themselves carry a
wall-clock `ts`, like every writer in this repo; that is ledger content, not
module output. Two identical `seed` calls on the same ledger agree byte for
byte (the second is the `ALREADY_SEEDED` answer).

## The demo dataset

`src/demo_data.py` is plain Python dicts mirroring the frontend's
`src/data/mockData.ts`: 3 teams, 13 members (7 people, 6 agents), 53 tasks
with mockData's exact titles, priorities, statuses, progress values and due
hints, in mockData's order. The mapping notes are at the top of that file:

- mockData's counter ids (`team-1`, `m-1`, `t-1`) become slugged ids, because
  the ledger needs stable ids for crash recovery.
- mockData's free-text roles map onto the ledger vocabulary: "Team lead" →
  `lead`, everything else → `worker` (the vocabulary has no sourcer role).
- Fields the event vocabulary cannot carry are dropped, because `org-project`
  derives them: handle, member status, currentFocus, dailyGoal/dailyDone, and
  the team color.

## Events

Event types this module writes: `team.registered`, `member.added`,
`task.assigned`, `task.status_changed`, `task.progress_changed` and
`seed.marker`. The first five are the vocabulary `org-project` folds; the
attribution fields are ignored by the fold. `seed.marker` is a mock-seed
private type — org-project skips unknown event types, so the marker is
tolerated no-op data in any projection.

The module also reads the events agent-auth writes (`root.bootstrap`,
`credential.issued`, `member.added`) to verify callers.

## The ledger

The adapter in `src/adapters.py` is an append-only JSON Lines event store,
one JSON object per line, identical to the one in `task-mutate-module`,
plus `append_batch` so the dataset lands through one open handle. Nothing
ever edits or removes a line. The path comes from `context.env.LEDGER_PATH`
or the `seed` input's `ledger_path`, and defaults to `./data/ledger.jsonl`
under the process cwd. Swapping in the real ledger SDK touches
`src/adapters.py` only: it must satisfy `LedgerPort` in `src/ports.py`.

### Optional agent-ledger SDK adapter

The compforge/agent-ledger SDK (0.2.0, commit
`60420820fe4a09fcd968538418ac1e2f74acd899`) ships as a second `LedgerPort`
adapter, `AgentLedgerStore`, in the same `src/adapters.py`. The default
stays stdlib-only; the SDK adapter is opt-in. Its `append_batch` maps to one
atomic SDK append, so the whole dataset still lands as one write.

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
  append uses the SDK's lane-local optimistic concurrency
  (`expected_last_seq` = the lane head read in the same call); read =
  `read_lane` from seq 0.
- **Install**: `pip install -r requirements-agentledger.txt` from this
  directory. Exact pins only; the default mode installs nothing and never
  imports the SDK — the import is lazy, inside the adapter's methods.
- **Tests**: `tests/test_ledger_adapters.py` runs the same append scenario
  through both adapters and asserts equal reads. SDK-backed cases skip when
  the SDK is absent; the suite is green in both modes.

## Run

```bash
python3 /tmp/lego-tools/tools/lego_conform.py modules/mock-seed-module
cd modules/mock-seed-module && python3 -m unittest discover
```

Eleven tests spawn the module as a process per call: the ping, a full seed on
an empty ledger (counts, marker last, attribution), the folded status and
progress of all 53 tasks, a re-seed answering `ALREADY_SEEDED` without
writing, a partial seed being completed, a worker refused with
`FORBIDDEN_ROLE`, an unknown token refused, reset refused for an admin and
for a non-admin, and a fold round-trip that seeds, runs `org-project` over
the events as a process, and asserts the Org shows the 3 teams Ravi, JC and
JS with the right member counts and every task at its mockData status and
progress.
