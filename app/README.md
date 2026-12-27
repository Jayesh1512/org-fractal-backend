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
| `LEDGER_BACKEND` | unset | Set to `agentledger` to switch the store from the JSONL file to the compforge agent-ledger SDK over SQLite (modules `agent-auth-lego`, `task-mutate`, `ledger-query`, `mock-seed`). Requires the SDK install: `pip install -r modules/<m>/requirements-agentledger.txt`. Unset keeps the stdlib JSONL store. |
| `LEDGER_SQLITE_PATH` | `./data/ledger.sqlite` | Database file for the agentledger backend. Used only when `LEDGER_BACKEND=agentledger`. |
| `CORS_ORIGIN` | `http://localhost:5173` | Comma-separated list of origins allowed to call the API from a browser. Set it to your deployed frontend origin, e.g. `https://fractal.130.210.100.165.sslip.io`. |
| `REQUIRE_AUTH` | unset | `"true"` makes the Bearer header required on the browser read endpoints (401 without a valid token) and scopes every read by the verified role. Unset keeps anonymous full reads — a deployment choice, see "Read scoping" below. |
| `AGENTINTERCOM_URL` | unset | Base URL of the agentintercom bus, forwarded to modules through the env allowlist (the same optional pattern as `LEDGER_BACKEND`). Optional: without it the MCP messaging tools answer `MESSAGING_UNAVAILABLE` (see "The messaging tools"). |
| `AGENTINTERCOM_TOKEN` | unset | Bearer token the agent-send bus adapter presents to agentintercom. Same optionality as `AGENTINTERCOM_URL`. |

## Endpoints

| Endpoint | Does |
|---|---|
| `GET /api/health` | `{ ok: true }`. Runs no module. |
| `GET /api/org` | `ledger-query` (limit 20000) → `org-project` (`today` = server's current date at call time). Returns the Org object. An optional `Authorization: Bearer` header scopes the read when `REQUIRE_AUTH=true` (see "Read scoping"). |
| `GET /api/stats` | Same chain, then `stats`. Returns the header totals. Optional Bearer, like `/api/org`; a scoped caller's totals describe the org they may see. |
| `POST /api/tasks` | Body `{ member_id, title, priority?, due?, caller_token }`. Runs `agent-auth` `verify`, then `task-mutate` `assign_task`. Returns `{ task_id }`. |
| `PATCH /api/tasks/:id` | Body `{ status?, progress?, caller_token }`. Runs `agent-auth` `verify`, then `task-mutate` `update_status` (a body with `status`; `progress_effective` is 100 for `done`) or `update_progress` (a body with `progress`). One op per call; `status` wins when both are present. |
| `GET /api/activity` | `ledger-query` (limit 20000) → `activity-feed`, with the `limit` query param forwarded when present (default 20; the module clamps out-of-range values and caps at 200). Returns `{ items }`, newest first. An empty ledger is an empty feed, still 200. Gated like the other reads when `REQUIRE_AUTH=true`, but the feed itself is not filtered per role yet — see "Read scoping". |
| `POST /api/kpis` | Body `{ kpis, member_id?, team_id? }`. `ledger-query` (limit 20000) → `kpi-eval`, with `today` = server's current date at call time. The KPI definitions pass through from the caller — each is `{ kpi_id, name, metric, target, window_days }` with `metric` one of `tasks_done_in_window`, `daily_completion_ratio`, `blocked_ratio`, `avg_progress`; exactly one of `member_id`/`team_id` scopes the eval. There is no `kpi_def` storage in the ledger yet. Returns `{ results }`. A module `BAD_INPUT` (unknown metric, missing scope, malformed definitions) is HTTP `400` with the module's error. With a verified identity the requested scope is capped to what that identity may read (see "Read scoping"). |
| `POST /api/seed` | Body `{ caller_token }`. Admin-only. Runs `agent-auth` `verify`, then `access-check` (action `admin`), then `mock-seed` op `seed` pointed at `LEDGER_PATH`. Returns the module's output: `{ seeded: true, teams, members, tasks, events }` on a fresh ledger, `{ seeded: false, reason: "ALREADY_SEEDED" }` on a seeded one — both `200`, the second is the idempotent answer, not an error. |
| `POST /mcp` | The MCP server, JSON-RPC 2.0 over Streamable HTTP. See "The MCP server" below. |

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

Both paths map handled errors by the module's error code:

| Error code | HTTP |
|---|---|
| `UNAUTHENTICATED` or `AUTH_FAILED` (unknown or rotated token) | `401` |
| `FORBIDDEN_ROLE` | `403` |
| `BAD_INPUT` (wrong shape, out-of-range progress, no `status`/`progress`) | `400` |
| `TIMEOUT` | `504` |
| any other handled error or a crash | `500` |

CORS is allowed for `http://localhost:5173` only.

### The seed endpoint

`POST /api/seed` is the one-time door to the `mock-seed` module, which fills
the ledger with the demo org (3 teams, 13 members, 53 tasks at mockData's
statuses) and stamps a `seed.marker`. Admin-only, with the same three steps
as every MCP tool call, in order:

1. `verify` — `agent-auth` resolves `caller_token` against the ledger.
   Missing or malformed `caller_token` is `401` before any module runs; a
   token that does not verify is `401`.
2. `gate` — the `access-check` module (pure) refuses any role but `admin`
   with `403`.
3. the work — `mock-seed` op `seed` with `LEDGER_PATH` in the envelope's
   `context.env` allowlist. The module re-verifies the token inside; that is
   the second lock, not duplication.

Both of the module's ok outcomes come back as `200`. `ALREADY_SEEDED` is the
idempotent answer for an already-seeded ledger, not an error. To re-seed,
point `LEDGER_PATH` at a fresh file (the module deletes nothing; see the
module's README). Each gate decision is one JSON Line on stderr, ids only.

## Read scoping and REQUIRE_AUTH

The browser read endpoints — `GET /api/org`, `GET /api/stats`,
`GET /api/activity`, `POST /api/kpis` — take an optional
`Authorization: Bearer <token>` header.

**Anonymous reads are a deployment choice.** With `REQUIRE_AUTH` unset (the
default), a request with no Authorization header behaves exactly as before:
full org, no auth modules run. This keeps the map working for anonymous
local use. A deployment that wants the map locked down sets
`REQUIRE_AUTH=true`.

With `REQUIRE_AUTH=true`:

- A request with no Authorization header is `401` before any module runs.
- A token that does not verify (unknown, rotated, malformed header) is
  `401`, from the `agent-auth` `verify` op — the ledger decides, never the
  request.
- The verified identity then goes through the `access-check` module
  (spawned per call, the same gate as the MCP path): action `read` at the
  breadth the role asks for — worker `own`, lead `team`, monitor and admin
  `all`. A denial is `403`. Gate decisions log as JSON Lines on stderr,
  ids only.
- The payload is then scoped in `src/scope.ts`, pure functions on the Org
  object after the read chain — never inside the modules:
  - **monitor, admin** — the Org unchanged.
  - **lead** — own team only; other teams are not in the payload. A lead
    whose team is unknown sees an empty org.
  - **worker** — every team and member stays visible as map blocks, but
    only the caller's own member keeps task details. Every other member is
    a bare block: no tasks, no focus, no daily counts.
- `GET /api/stats` computes the totals from the same scoped Org, so the
  header numbers describe the map the caller may see.
- `POST /api/kpis` caps the requested scope to the verified identity: a
  worker evaluates at own-member scope and a lead at own-team scope,
  whatever the body asked for; monitor and admin pass through.
- `GET /api/activity` is gated (401/403 like the rest) but the feed items
  are not filtered per role yet; the scoped view is the Org. Filtering the
  feed is a later refinement.

The scope filtering is payload shaping only; the allow-or-deny decision is
always the access-check module's, and the token check is always agent-
auth's. Nothing here re-implements the role matrix in TypeScript.

## The MCP server

`POST /mcp`, same Fastify server as the browser API. The door agents knock on
(docs/ARCHITECTURE.md, "Agent communication", channel 1). Implemented in
`src/mcp.ts` as a hand-rolled JSON-RPC 2.0 surface over Streamable HTTP —
no MCP SDK, on purpose: the runtime needs three methods, and the repo pins
every dependency exactly, so a dependency for three methods is not worth the
supply-chain surface. Requests and responses are `application/json`. The
server is stateless; an `Mcp-Session-Id` header a client sends is echoed
back, nothing more.

Bearer token in the `Authorization` header on every call. Missing or
malformed is `401` before any module runs; a token that does not verify
(unknown, rotated) is also `401`.

Methods: `initialize`, `tools/list`, `tools/call`. A notification (no
`id`) gets `202` with an empty body.

Every tool call is the same three steps, in order:

1. `verify` — `agent-auth` op `verify` resolves the token to
   `{ member_id, team_id, role }` against the ledger.
2. `gate` — the `access-check` module (pure) decides from the verified role.
   Its denial is `FORBIDDEN`, mapped to HTTP `403` as JSON-RPC error
   `-32002`. Verify failures map to `-32001`.
3. the work — the read or write chain, spawned per call like every other
   endpoint. The write modules re-verify the token inside; that is the
   second lock, not duplication.

Each gate decision is one JSON Line on stderr: ts, level, msg `gate
decision`, tool, member_id, role, action, scope, allowed, and the error code
when denied. Ids only — never tokens, never names.

### Tools

| Tool | Gate | Does |
|---|---|---|
| `read_my_tasks` | read `own` | `ledger-query` → `org-project`, filtered to the caller's member id. Returns `{ member_id, team_id, role, tasks }`. |
| `read_my_kpis` | read `own` | `ledger-query` → `kpi-eval` with the caller's member scope and the default KPI set below. Returns `{ member_id, team_id, role, results }`, one row per KPI with `value`, `target`, `met`, `attainment`. |
| `report_outcome` | write `own` | `task-mutate` `update_status` (a body with `status`; `progress_effective` is 100 for `done`) or `update_progress` (a body with `progress`) on the given `task_id`. The module re-verifies and scopes the write: a worker cannot report on another member's task — that is `FORBIDDEN_ROLE`, HTTP `403`. |
| `read_team_status` | read `team` for a lead, read `all` for monitor/admin | `ledger-query` → `org-project`; returns the full Org. A worker passes neither gate and is refused with `403`. |
| `send_message` | the messaging matrix: any role within its own team, lead/admin across teams (see "The messaging tools") | `agent-send` `send_message` with the caller's token. The body rides the bus only; the ledger gets `message.sent` — ids and subject, never the body. Returns `{ message_id, delivered }`. |
| `read_inbox` | verify only — the caller's own inbox | `agent-send` `read_inbox`: reserve and commit on the bus, `wait_ms` passed through (default 0). One row per message; appends `message.delivered` per message. The caller needs a registered bus identity, else `BUS_IDENTITY_MISSING`. |
| `register_agent` | lead/admin (`agentRegistrationGate` in `src/scope.ts`) | `agent-send` `register_agent`: appends `message.agent_registered`, mapping the caller's member id to its `agentintercom_agent_id`. Returns `{ member_id, agentintercom_agent_id, registered }`. |

### The messaging tools

`send_message`, `read_inbox` and `register_agent` wire the agent-send
module (`orgmap.agent-send`) to the MCP door. They need a running
agentintercom: `AGENTINTERCOM_URL` and `AGENTINTERCOM_TOKEN` in the
runtime's env. The bus is optional — a deployment without it still lists
the tools (their descriptions say so), and every call degrades cleanly to
a `200` tool error:

```
MESSAGING_UNAVAILABLE: agent-to-agent messaging needs the agent-send
module and a running agentintercom (AGENTINTERCOM_URL, AGENTINTERCOM_TOKEN)
```

The steps are the same three, in order:

1. `verify` — agent-auth, like every tool.
2. `gate` — the **messaging rule matrix, not the task matrix**. The decision
   does not go through the access-check module: its op contract (action
   read/write/admin at scope own/team/all) cannot say "any role within its
   own team" — `write/own` refuses monitors, `read/team` refuses workers,
   `admin` is admin-only. It is a small pure helper in `src/scope.ts`
   instead, same shape as a gate decision:
   - `messagingGate` — any role messages within its own team; lead and
     admin across teams. An unknown recipient defers to the module, so its
     `MEMBER_NOT_FOUND` stays reachable (the module checks existence
     before authorization; the gate refuses only a recipient it can see is
     on another team).
   - `agentRegistrationGate` — `register_agent` is lead or admin.
     access-check's action `admin` does not fit: it is admin-only.
   The module re-checks the same matrix inside; that is the second lock.
3. `the work` — the agent-send op with the caller's token. The module
   talks to the bus and appends the ledger event. The message body rides
   the bus only; the ledger records that a message happened.

Error mapping, on top of the shared table below: the module's
`FORBIDDEN_ROLE` is `403`. `MEMBER_NOT_FOUND` and the `BUS_*` family are
tool errors — `200`, `isError: true`, the code in the message — because
the tool ran and failed. `BUS_UNAVAILABLE` is retryable;
`BUS_IDENTITY_MISSING` is not: run `register_agent` first.

### The default KPI set

`read_my_kpis` evaluates a fixed default set for the caller's own member
scope. There is no `kpi_def` storage in the ledger yet (see "Deliberately
missing"), so the tool ships its own definitions:

| kpi_id | metric | target | window_days |
|---|---|---|---|
| `kpi_daily_completion` | `daily_completion_ratio` | `1.0` | 1 |
| `kpi_blocked` | `blocked_ratio` | `0.2` | 1 |
| `kpi_avg_progress` | `avg_progress` | `80` | 1 |

`POST /api/kpis` is the door for caller-defined KPI sets.

### MCP HTTP mapping

| Condition | HTTP | JSON-RPC |
|---|---|---|
| missing/malformed `Authorization` header, or a token that fails `verify` | `401` | error `-32001` |
| `access-check` `FORBIDDEN`, or a module `FORBIDDEN_ROLE` | `403` | error `-32002` |
| `BAD_INPUT` / invalid tool arguments | `400` | error `-32602` |
| unknown method or tool | `400` | error `-32601` / `-32602` |
| module crash | `500` | error `-32603` |
| the tool ran and failed (e.g. `TASK_NOT_FOUND`, `MEMBER_NOT_FOUND`, the `BUS_*` family) | `200` | result with `isError: true` |
| messaging unavailable (`MESSAGING_UNAVAILABLE`: no agent-send module or no bus env) | `200` | result with `isError: true` |
| success | `200` | result with `structuredContent` and `isError: false` |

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
| envelope `status: error` with code `BAD_INPUT` | `400` |
| envelope `status: error` | `500`, body carries the module's error `code` and `message` |
| envelope `status: error` with code `TIMEOUT` (runner killed the module) | `504` |
| no valid envelope (crash) | `500`, code `MODULE_CRASH` |

A missing or empty ledger is valid: `GET /api/org` returns a valid empty Org
with zero teams. A corrupt ledger line is a handled `LEDGER_CORRUPT` error,
surfaced as `500` with that code.

## Tests

```sh
npm run test:runner   # kill-path (504) and crash (500) against fixture modules in test/fixtures
npm run test:scope    # unit tests for the pure read-scoping functions in src/scope.ts
npm run test:mcp      # MCP over HTTP: initialize, tools/list, all seven
                      # tools, the gate refusals, the fixture agentintercom
                      # bus, the messaging error paths, minted tokens via
                      # agent-auth
npm run test:http     # the browser door: the seed endpoint (401/403, admin
                      # happy path, ALREADY_SEEDED) and REQUIRE_AUTH read
                      # scoping (worker/lead/monitor, 401s, anonymous baseline)
npm run smoke         # end-to-end: temp ledger, agent-auth via python3, runtime up,
                      # POST + PATCH through task-mutate, /api/* asserted
```

`npm test` runs all four suites in order.

## Deliberately missing

Later phases, on purpose:

- `kpi_def` storage in the ledger. `POST /api/kpis` passes the caller's KPI
  definitions straight through to the module, and `read_my_kpis` ships a
  fixed default set. Storing definitions as ledger events and evaluating
  them per member or team is future work.
- `GET /api/activity` is gated when `REQUIRE_AUTH=true` but its feed items
  are not filtered per role yet; only the Org object (and the stats and KPI
  scopes derived from it) is scoped. See "Read scoping".
- No auth at the HTTP door beyond the write chain's verify step and the MCP
  Bearer check. Registration is only reachable through the modules, and
  agent-auth enforces the admin token inside.
- `read_team_status` returns the full Org for a lead, gated at team scope.
  Filtering the payload to the lead's own team is a later refinement.

## Docker

The repo root has a multi-stage `Dockerfile` and a `docker-compose.yml`.
The image runs the compiled app (`node dist/server.js`) plus `python3`
(3.11, Debian bookworm) for the lego modules, as a non-root user
(uid/gid 10001). The image layout mirrors the repo exactly, because
`src/modules.ts` resolves `modules/` relative to the parent of `app/`:

```
/opt/org-fractal/app/dist/            compiled server
/opt/org-fractal/app/node_modules/    production deps only (fastify, cors)
/opt/org-fractal/modules/<module>/    all 10 lego modules, tests stripped
/data/                                volume — the ledger lives here
```

The image bakes in no tokens. The root admin is bootstrapped out-of-band,
the same way `npm run smoke` does it: one `root.bootstrap` JSON Line
appended to the ledger, holding the sha256 of the root token. The token
itself never enters the image or the ledger — only its hash.

### Build

```sh
docker build -t org-fractal-backend:0.1.0 .
```

### Run (docker)

```sh
docker volume create ofb-data
docker run -d --name org-fractal-backend \
  -p 8080:8080 \
  -v ofb-data:/data \
  org-fractal-backend:0.1.0

# Bootstrap the root admin. The token comes from your shell, not the image.
export OFB_ROOT_TOKEN="$(openssl rand -hex 32)"
docker exec -e ROOT_TOKEN="$OFB_ROOT_TOKEN" org-fractal-backend python3 -c "
import hashlib, json, os, time, pathlib
event = {'ts': time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime()),
         'type': 'root.bootstrap', 'admin_id': 'root',
         'credential_id': 'cred_root',
         'token_hash': hashlib.sha256(os.environ['ROOT_TOKEN'].encode()).digest().hex()}
with pathlib.Path('/data/ledger.jsonl').open('a') as f:
    f.write(json.dumps(event) + '\n')"

# Seed the demo org, then read it back
curl -s -X POST localhost:8080/api/seed \
  -H 'content-type: application/json' \
  -d "{\"caller_token\": \"$OFB_ROOT_TOKEN\"}"
curl -s localhost:8080/api/org
```

### Run (compose)

```sh
docker compose up -d --build
```

The compose service maps port 8080, bind-mounts `./data` to `/data`, and
passes `REQUIRE_AUTH`, `LEDGER_BACKEND`, `LEDGER_SQLITE_PATH`,
`AGENTINTERCOM_URL` and `AGENTINTERCOM_TOKEN` through from the host
environment (or an `.env` file next to `docker-compose.yml`). Unset vars
keep the defaults: JSONL ledger, anonymous reads, no bus.

### Volumes

| Path | Holds |
|---|---|
| `/data/ledger.jsonl` | The append-only ledger (`LEDGER_PATH` is set to this absolute path in the image — module processes run with the module dir as cwd, so a relative path would not land on the volume). |
| `/data/ledger.sqlite` | The SQLite store, only when `LEDGER_BACKEND=agentledger` (that path also needs the SDK inside the image — not shipped; see below). |

With the compose bind mount, the host `./data` dir must be writable by
uid 10001:

```sh
sudo chown -R 10001:10001 ./data
```

A fresh named volume needs no chown — the image creates `/data` owned by
uid 10001, and Docker copies that ownership on first use.

### Env vars the image sets

`LEDGER_PATH=/data/ledger.jsonl` and `LEDGER_SQLITE_PATH=/data/ledger.sqlite`
are baked in as defaults; override them per run if needed. `PORT` defaults
to 8080 as before. The `HEALTHCHECK` polls `GET /api/health` every 30 s.

### Not in the image

- The `agentledger` SDK backend (`pip install -r modules/<m>/requirements-agentledger.txt`):
  the JSONL store is the default and needs nothing beyond stdlib. A
  deployment that wants the SQLite backend must extend the image and set
  `LEDGER_BACKEND=agentledger`.
- An agentintercom bus. Point `AGENTINTERCOM_URL`/`AGENTINTERCOM_TOKEN`
  at a running bus for the messaging MCP tools.

### Optional: publish to ghcr

```sh
docker tag org-fractal-backend:0.1.0 ghcr.io/Jayesh1512/org-fractal-backend:0.1.0
docker tag org-fractal-backend:0.1.0 ghcr.io/Jayesh1512/org-fractal-backend:latest
docker push ghcr.io/Jayesh1512/org-fractal-backend:0.1.0
docker push ghcr.io/Jayesh1512/org-fractal-backend:latest
```
