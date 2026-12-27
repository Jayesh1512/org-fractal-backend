# org-fractal backend design

Lego-style backend: small modules, JSON on stdio, composed by a thin runtime.

```mermaid
flowchart LR
    UI["Browser (map)"]

    subgraph R["App runtime - thin Fastify server"]
        H["HTTP endpoints"]
        RT["module runner - spawn per call, JSON stdio"]
    end

    subgraph M["Lego modules - one job each"]
        RD["read: ledger-query + org-project + stats"]
        WR["write: task-mutate"]
        MSG["send: agent-send"]
        SEED["setup: mock-seed"]
    end

    LEDGER[("agent-ledger<br/>source of truth")]
    BUS["agentintercom<br/>agent message bus"]

    UI <-- HTTP --> H
    H --> RT

    RT --> RD
    RD -- reads --> LEDGER
    RD -- "org snapshot" --> RT

    RT --> WR
    WR -- appends events --> LEDGER

    RT --> MSG
    MSG -- delivers --> BUS
    MSG -- logs --> LEDGER

    SEED -- one-time seed --> LEDGER
```

## Modules

| Module | Job | Reads | Writes |
|---|---|---|---|
| `ledger-query` + `org-project` + `stats` | Turn ledger events into the map: teams, members, tasks, progress, header stats | agent-ledger | nothing |
| `task-mutate` | Record a task status or progress change | nothing | agent-ledger |
| `agent-send` | Deliver an agent-to-agent message, then log it | agentintercom | agent-ledger |
| `activity-feed` | Recent ledger events as the activity stream | agent-ledger | nothing |
| `mock-seed` | One-time load of mock data | nothing | agent-ledger |

## Rules

- The runtime spawns modules per call. It never imports them.
- Modules speak JSON on stdin and stdout. Logs go to stderr.
- The ledger is the only source of truth. Modules 2 and 3 above are the only writers.
- `agent-send` is the only module that knows agentintercom exists.

## Build order

1. Read path: query, project, stats. Map renders from the ledger.
2. Write path: `task-mutate` + `PATCH /api/tasks/:id`.
3. Activity feed and header stats endpoint.
4. `mock-seed` from `src/data/mockData.ts`.
5. `agent-send` last, needs a running agentintercom workspace.
