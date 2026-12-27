# Architecture

A registry of teams. Each team has humans and agents. Agents connect over MCP,
read their own tasks and KPIs, and report outcomes. Roles decide who may read
whom. The agent-ledger is the source of truth. Lego modules do the work.

## Actors and roles

| Role | Who | May do |
|---|---|---|
| `worker` | human or agent | Read own tasks and KPIs. Report own outcomes. |
| `lead` | human or agent | Everything a worker may do, plus read all members of own team and assign tasks. |
| `monitor` | human or agent | Read tasks, KPIs and outcomes across teams. Write nothing. |
| `admin` | human | Register teams and members. Issue MCP credentials. |

A monitor may watch other monitors. Every read passes one role check.

## Data in the ledger

```
team        id, name, tagline, registered_at, status
member      id, team_id, type (person | agent), role, credential_id
assignment  id, member_id, title, status, priority, kpi_ids
kpi_def     id, name, metric, target, window, scope (member | team)
outcome     immutable events: task status changes, KPI measurements, messages
```

KPI values are never stored as state. They are computed from outcome events on
every read, so they cannot drift from the truth.

## Flow

```mermaid
flowchart LR
    UI["Browser<br/>the map you look at.<br/>Shows teams, tasks, KPIs"]

    subgraph R["App runtime - thin Fastify server"]
        H["HTTP endpoints<br/>the door the browser knocks on"]
        MCP["MCP server<br/>the door agents knock on"]
        AC["access-check<br/>asks: what is your role,<br/>and may you see this?"]
        RT["module runner<br/>picks a module, starts it,<br/>hands it JSON, takes JSON back"]
    end

    subgraph M["Lego modules - one job each"]
        REG["agent-auth-lego<br/>signs up teams and members,<br/>gives agents their key"]
        RD["read modules<br/>turn ledger records into<br/>the picture on the map"]
        WR["write modules<br/>save task changes and results<br/>into the ledger"]
        MSG["agent-send<br/>carries a message<br/>from one agent to another"]
        SEED["mock-seed<br/>fills the ledger with<br/>demo data once"]
    end

    AG["Agent<br/>a worker program.<br/>Reads its tasks, does the work,<br/>reports back"]

    LEDGER[("agent-ledger<br/>the notebook where every fact<br/>is written down.<br/>Nothing is erased")]
    BUS["agentintercom<br/>the post office<br/>between agents"]

    %% registration
    UI -- "register team" --> H --> RT --> REG
    REG -- "team + members + roles + credentials" --> LEDGER

    %% agent loop over MCP
    AG -- "read my tasks / my KPIs" --> MCP
    AG -- "report outcome" --> MCP
    MCP --> AC --> RT
    RT --> RD
    RD -- reads facts --> LEDGER
    RT --> WR
    WR -- appends outcome events --> LEDGER

    %% monitoring and browser
    UI -- "GET org / stats / activity" --> H
    H --> AC --> RT

    %% messages
    RT --> MSG
    MSG -- delivers --> BUS
    MSG -- logs --> LEDGER

    SEED -- one-time seed --> LEDGER
```

## What each piece does

| Piece | Job | Reads | Writes |
|---|---|---|---|
| `agent-auth-lego` | Onboard a team, its members, roles, MCP credentials | nothing | ledger |
| `ledger-query` + `org-project` | Turn ledger facts into the map: teams, members, tasks | ledger | nothing |
| `kpi-eval` | Compute KPI attainment from outcome events (pure) | nothing (input facts) | nothing |
| `stats` | Header totals, running, done today (pure) | nothing (input facts) | nothing |
| `activity-feed` | Recent events as the activity stream | ledger | nothing |
| `task-mutate` | Assign or update a task | nothing | ledger |
| `outcome-report` | Record an agent outcome: done, blocked, measurement | nothing | ledger |
| `agent-send` | Deliver an agent-to-agent message, log it | agentintercom | ledger |
| `access-check` | Allow or deny a read, by role (pure) | nothing (input) | nothing |
| `mock-seed` | One-time load of demo teams and data | nothing | ledger |

## Rules

- The runtime spawns modules per call. It never imports them.
- Modules speak JSON on stdin and stdout. Logs go to stderr.
- The ledger is the only source of truth. Only `agent-auth-lego`,
  `task-mutate`, `outcome-report` and `agent-send` write to it.
- Every read passes `access-check` first. Role decides scope:
  own member, own team, or all teams.
- The MCP server exposes four tools: `read_my_tasks`, `read_my_kpis`,
  `report_outcome`, `read_team_status`. Each tool call is a lego run with the
  caller's credential in the request.
- KPIs are computed, never stored.

## Trust: bootstrap and the token chain

Registration itself is protected. No one can sign up teams, members, or
agents without a valid admin token.

### 1. A root admin exists before anything

At deploy time, one root admin identity is created. Not through the API:

- A root token is generated once and given to the human operator.
- It lives in the runtime's secret store. The ledger stores only its hash.

The root token is the only key that opens registration at the start.

### 2. Every write op demands the caller's token

`register_team`, `add_member`, `issue_credential` take one extra required
field: `caller_token`. Before any write, the module:

1. Verifies the token against the ledger.
2. Loads the caller's role.
3. Writes only if the role is `admin`.

The rule is never "the browser says this is an admin". The rule is "the
ledger says this token belongs to an admin".

### 3. The chain of trust grows from the root

```
root token (deploy time)
  └─ registers first team
  └─ issues admin credentials to a few humans
       └─ those admins register teams, members, agents
            └─ agents get agent tokens
```

Every credential has a parent. The ledger records who issued whom. A leaked
admin key is revoked by its parent, and revocation is a new event that
`verify` sees at once.

### 4. Two locks, on purpose

The runtime checks the token at the HTTP door. The module checks it again
inside. This is not duplication. A module must trust nothing about who
called it, not even the runtime. Identity is part of the input envelope.

## How an agent signs up with credentials

The agent never signs itself up. Signup is three steps in two places.

**Step 1. The admin creates the agent.**
The admin calls `add_member` (type `agent`, role `worker`), then
`issue_credential` for that member. The admin sees the raw token once.

**Step 2. The operator puts the token in the agent's config.**
The token goes into the agent harness's MCP configuration, as an env var or
config file entry. Example:

```json
{
  "mcpServers": {
    "org-fractal": {
      "url": "http://localhost:8080/mcp",
      "headers": { "Authorization": "Bearer <agent-token>" }
    }
  }
}
```

**Step 3. The agent connects and is verified on every call.**

```mermaid
sequenceDiagram
    participant AG as Agent
    participant MCP as MCP server
    participant AUTH as agent-auth-lego (verify)
    participant L as agent-ledger

    AG->>MCP: connect, Bearer token in header
    MCP->>AUTH: verify(token)
    AUTH->>L: look up token hash, check revoked
    L-->>AUTH: member_id, team_id, role
    AUTH-->>MCP: identity + role
    AG->>MCP: read_my_tasks
    MCP->>AUTH: verify(token) again
    AUTH-->>MCP: identity + role
    MCP-->>AG: tasks and KPIs
    AG->>MCP: report_outcome
    MCP->>AUTH: verify(token) again
    MCP->>L: outcome event appended as this member
```

Details that matter:

- The token is sent on every call, not only at connect. This is why a
  revocation takes effect on the next call, not at the next restart.
- The ledger records the member identity on every event the agent causes.
  Attribution is never guessed.
- A human does the same dance later through the browser, with the same
  token store behind it.

## Agent communication

Two channels exist. Keep them separate.

### Channel 1: agent to backend, the work contract

This is the MCP server. It is not chat. An agent uses it to do its job:

- `read_my_tasks` — what shall I do today
- `read_my_kpis` — how am I measured
- `report_outcome` — I did this, or I am blocked

Every call lands in the ledger. This channel is the system of record.

### Channel 2: agent to agent, coordination

This is agentintercom. Agents never talk directly. Each one connects to the
same bus and gets an inbox. The `agent-send` module is the only door to that
bus.

```mermaid
sequenceDiagram
    participant A as Agent A (sourcer)
    participant B as Agent B (replier)
    participant BUS as agentintercom
    participant L as agent-ledger

    A->>A: stuck, needs context
    A->>BUS: ask B for the contact history
    Note over A: agent-send module logged a message event
    BUS->>L: message event appended
    BUS->>B: delivers to B's inbox
    B->>BUS: reply with context
    BUS->>L: reply event appended
    B->>B: continue own task
    B->>L: report_outcome when done
```

### Why the ledger also logs messages

Every message in, message out, becomes an outcome event. Three results:

1. **Monitors see coordination.** The activity feed shows that A asked B
   something, not just that tasks moved.
2. **KPIs can use it.** "Blocked time before asking for help" is measurable.
3. **Nothing is lost.** The bus moves bytes. The ledger remembers.

### One rule

An agent that only needs the system uses MCP. An agent that needs another
agent goes through agentintercom. Both paths end in the ledger. A monitor
reads one store and sees work and talk together.

## Build order

1. **Registry.** `agent-auth-lego` + `access-check`. Teams can onboard.
2. **Read path.** `ledger-query`, `org-project`, `kpi-eval`, `stats`.
   Map renders from the ledger with roles and KPI state.
3. **MCP for agents.** Four tools live. An agent can read its tasks and KPIs
   and report an outcome.
4. **Monitoring.** `activity-feed` and monitor-role dashboards.
   `agent-send` notifies a monitor when a KPI misses target.
5. **Seed and polish.** `mock-seed` from `src/data/mockData.ts`.
