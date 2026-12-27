# org-fractal app runtime

A thin Fastify server that composes the lego modules. It spawns modules per
call. It never imports them.

## Run

```sh
cd app
npm ci          # installs exactly the locked versions
npm run build   # typecheck + compile to dist/
npm start       # node dist/server.js
```

Or in development, without a build:

```sh
npm run dev     # tsx src/server.ts
```

## Env vars

| Var | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | HTTP port the server listens on. |
| `LEDGER_PATH` | `./data/ledger.jsonl` | Path of the append-only ledger. Relative to the repo root. Passed to modules only, never opened by the runtime itself. |

## Endpoints

| Endpoint | Does |
|---|---|
| `GET /api/health` | `{ ok: true }`. Runs no module. |
| `GET /api/org` | `ledger-query` (limit 20000) → `org-project` (`today` = server's current date at call time). Returns the Org object. |
| `GET /api/stats` | Same chain, then `stats`. Returns the header totals. |
| `POST /api/tasks` | Body `{ member_id, title, priority?, due?, caller_token }`. Runs `agent-auth` `verify`, then `task-mutate` `assign_task`. Returns `{ task_id }`. |
| `PATCH /api/tasks/:id` | Body `{ status?, progress?, caller_token }`. Runs `agent-auth` `verify`, then `task-mutate` `update_status` (a body with `status`; `progress_effective` is 100 for `done`) or `update_progress` (a body with `progress`). One op per call; `status` wins when both are present. |

The runtime opens the door; the module decides again inside. That is the
two-lock rule of docs/ARCHITECTURE.md, not duplication:

1. `WriteChain` calls `agent-auth` op `verify` with `{ token: caller_token }`.
   The ledger resolves the caller's identity and role. A handled error here
   ends the request at once — nothing has been written.
2. The matching `task-mutate` op runs with the original `caller_token` in its
   input. The module re-verifies against the ledger and scopes the write by
   role: admin anywhere, lead for own team, worker for own member id and own
   tasks only, monitor refused.

### Write-path HTTP mapping

Read-path results keep the mapping below. Write-path handled errors map by
the module's error code:

| Error code | HTTP |
|---|---|
| `UNAUTHENTICATED` or `AUTH_FAILED` (unknown or rotated token) | `401` |
| `FORBIDDEN_ROLE` | `403` |
| `BAD_INPUT` (wrong shape, out-of-range progress, no `status`/`progress`) | `400` |
| `TIMEOUT` | `504` |
| any other handled error or a crash | `500` |

CORS is allowed for `http://localhost:5173` only.

## The module runner

`src/runner.ts` implements the lego contract, version 1.0:

- It spawns the module's `command` argv array from `lego.json`, with cwd set
  to the module's directory. Never a shell string.
- It writes one request envelope to stdin, then closes stdin. The envelope's
  `context.env` is an explicit allowlist: `LEDGER_PATH` only.
- It reads stdout to EOF and parses one response envelope. `callId` is
  `crypto.randomUUID()`, echoed and checked.
- **The envelope, not the exit code, is authoritative.** A valid envelope with
  `status: "error"` is a handled error. No parseable envelope is a crash,
  whatever the exit code claims.
- It enforces `deadlineMs` (default: the manifest's `limits.timeoutMs`, then
  30 s) by killing the child with SIGTERM, then SIGKILL after a 2 s grace.

### HTTP mapping

| Runner result | HTTP |
|---|---|
| envelope `status: ok` | `200` |
| envelope `status: error` | `500`, body carries the module's error `code` and `message` |
| envelope `status: error` with code `TIMEOUT` (runner killed the module) | `504` |
| no valid envelope (crash) | `500`, code `MODULE_CRASH` |

A missing or empty ledger is valid: `GET /api/org` returns a valid empty Org
with zero teams. A corrupt ledger line is a handled `LEDGER_CORRUPT` error,
surfaced as `500` with that code.

## Tests

```sh
npm run test:runner   # kill-path (504) and crash (500) against fixture modules in test/fixtures
npm run smoke         # end-to-end: temp ledger, agent-auth via python3, runtime up,
                      # POST + PATCH through task-mutate, /api/* asserted
```

## Deliberately missing

Later phases, on purpose:

- The MCP server and its four tools.
- The access-check integration. No role checks exist yet on the read path;
  every read is open.
- No auth at the HTTP door beyond the write chain's verify step. Registration
  is only reachable through the modules, and agent-auth enforces the admin
  token inside.
