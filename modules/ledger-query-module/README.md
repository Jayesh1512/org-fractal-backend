# Ledger Query — orgmap.ledger-query

Reads the append-only ledger and returns its events as a `facts` array for
projection. It is a read module: it never writes anything. The ledger is the
source of truth (see `docs/ARCHITECTURE.md`, "Data in the ledger"); this module
turns its raw events into the fact stream that `org-project`, `stats` and
`kpi-eval` build the map from.

One op: `run`.

## Input

All fields optional; the input object itself is required.

| Field | Type | Meaning |
|---|---|---|
| `kinds` | string[] | Keep events whose `type` equals a kind or starts with it on a dot boundary. `"task."` matches `task.assigned` and `task.status_changed`; `"team.registered"` matches only that exact type. |
| `team_id` | string | Keep only events carrying this `team_id` at the top level or inside `payload`. |
| `since_seq` | integer ≥ 0 | Keep only events after this sequence number. An event's seq is its position in the ledger file, counted from 1. |
| `limit` | integer 1–20000 | Cap on the returned count. Default 5000, maximum 20000. |

Filters compose; `limit` applies last. Output is
`{ "facts": [events in append order, oldest first], "last_seq": <newest seq in the ledger, 0 when empty> }`.

`last_seq` counts the whole ledger, not the returned slice, so
`since_seq = last_seq` is the cursor for "only what is new next time".

## The LEDGER_PATH contract

The ledger path comes from `context.env.LEDGER_PATH`. Default:
`./data/ledger.jsonl` — the same default and the same JSON Lines format as
`agent-auth-lego-module`'s `JsonlLedger` writer: one JSON object per line,
append-only, oldest first. The reading logic is copied from that module
(modules never import each other) and differs in two ways: it never appends,
and a corrupt line raises `LEDGER_CORRUPT` instead of being skipped.

An empty or missing ledger file is a valid empty ledger: the op returns
`{ "facts": [], "last_seq": 0 }`.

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
  whole org event JSON is the Event payload, so `events()` returns exactly
  the JSONL shape; the Event type is `lane.org.fractal/<type>` (the SDK
  requires its own subject prefix); read = `read_lane` from seq 0, oldest
  first. The adapter also carries the write half of the port for the shared
  shape; this read module never calls it.
- **Install**: `pip install -r requirements-agentledger.txt` from this
  directory. Exact pins only; the default mode installs nothing and never
  imports the SDK — the import is lazy, inside the adapter's methods.
- **Tests**: `tests/test_ledger_adapters.py` runs the same append scenario
  through both adapters and asserts equal reads. SDK-backed cases skip when
  the SDK is absent; the suite is green in both modes.

## Errors

| Code | Exit | When |
|---|---|---|
| `LEDGER_CORRUPT` | 1 | A ledger line is not JSON. The line number is in the message. Never a crash, never silently skipped. |
| `BAD_INPUT` | 2 | Input is not an object, `since_seq` is negative, or `limit` is out of range. |

## Nondeterminism

The manifest declares `"nondeterministic": true`. The ledger is external
state: the same call can return different facts as soon as any writer appends
an event. Apps should not cache or replay this module's output across ledger
changes.

## Tests

```bash
python3 -m unittest discover            # from this module's directory
# or explicitly:
python3 -m unittest discover -s tests
```

Two files:

- `tests/test_ledger_query.py` — behaviour: empty and missing ledgers,
  kinds / team_id / since_seq / limit filters, append order, `LEDGER_CORRUPT`,
  `BAD_INPUT` cases. Spawns the module as a process per call.
- `tests/test_roundtrip_with_agent_auth.py` — round-trip proof: writes a real
  ledger through `agent-auth-lego-module`'s own service class (read-only
  import; that module is not modified), then runs `ledger-query` against the
  same file and asserts the events come back in append order.

Conformance: `python3 /tmp/lego-tools/tools/lego_conform.py <this module dir>`.
