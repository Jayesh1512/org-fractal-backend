# The Stack

One system, three pieces. Work happens, events land in a ledger, the map is rebuilt from those events.

```
Browser (map)          Agents (MCP)             (agents bring their own LLM)
     │                      │
     └──────────┬───────────┘
                ▼
   Backend container  :8080
   Fastify runtime — spawns lego modules per call
   verify → access-check → work
                │
                ▼
   Ledger (append-only file, /data/ledger.jsonl)
   every fact: teams, members, tasks, outcomes
```

## Pieces

| Piece | What it is | Where |
|---|---|---|
| **Frontend** | React + Vite map. Fetches `GET /api/org` every 5 s, falls back to demo data when the backend is down. Builds to 248 KB of static files. | [Jayesh1512/org-fractal](https://github.com/Jayesh1512/org-fractal) |
| **Backend runtime** | Fastify server. Owns the doors (8 HTTP endpoints + `POST /mcp` with 7 tools). Holds no business logic — it chains small modules per call. | [Jayesh1512/org-fractal-backend](https://github.com/Jayesh1512/org-fractal-backend), dir `app/` |
| **Lego modules ×10** | One job each: identity, read path, write path, role gate, KPIs, activity feed, messaging, seed. Spawned as `python3 src/main.py` per call, JSON in/out. | Same repo, dir `modules/`; also standalone: `Jayesh1512/<module>-module` |

## Run it

Backend (Docker, recommended):

```sh
git clone https://github.com/Jayesh1512/org-fractal-backend && cd org-fractal-backend
docker compose up -d --build          # serves :8080, ledger on ./data
```

Bootstrap the root admin, then seed the demo org:

```sh
ROOT_TOKEN=$(openssl rand -hex 24)
docker exec -e ROOT_TOKEN=$ROOT_TOKEN <container> python3 -c "..."   # see app/README.md
curl -X POST :8080/api/seed -d "{\"caller_token\":\"$ROOT_TOKEN\"}"
```

Frontend (static):

```sh
cd org-fractal && npm ci && npm run build   # deploy dist/ anywhere
```

## Key env vars (backend)

| Var | Default | Meaning |
|---|---|---|
| `LEDGER_PATH` | `/data/ledger.jsonl` | The append-only ledger. Mount a volume here. |
| `REQUIRE_AUTH` | unset | `true` = browser reads need a Bearer token and are scoped by role |
| `LEDGER_BACKEND` | unset | `agentledger` = SQLite store via the agent-ledger SDK |
| `AGENTINTERCOM_URL` / `_TOKEN` | unset | Enables the agent messaging tools; absent = tools answer `MESSAGING_UNAVAILABLE` |

## Who may do what

Verified on every call by `agent-auth` (token) + `access-check` (matrix):

- **worker** — reads and writes own tasks only
- **lead** — own team, may register agents and message cross-team
- **monitor** — reads all teams, writes nothing
- **admin** — registration only (humans); issues every credential

## Size

Image 445 MB. Backend at idle: ~32 MiB RAM, ~0 CPU. A burst of 40 requests uses one core. The smallest VM tier (1 vCPU / 1 GB) runs the whole stack.
