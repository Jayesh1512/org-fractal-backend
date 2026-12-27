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
npm run smoke         # end-to-end: temp ledger, agent-auth via python3, runtime up, /api/* asserted
```

## Deliberately missing

Later phases, on purpose:

- `PATCH /api/tasks` — waits for the task-mutate module.
- The MCP server and its four tools.
- The access-check integration. No role checks exist yet; every read is open.
- No auth at the HTTP door. Registration is only reachable through the
  modules, and agent-auth enforces the admin token inside.
