/**
 * The MCP server — the door agents knock on (docs/ARCHITECTURE.md, "Agent
 * communication", channel 1).
 *
 * Transport: JSON-RPC 2.0 over Streamable HTTP, implemented by hand on the
 * same Fastify server as the browser API. No MCP SDK: the surface this
 * runtime needs is initialize, tools/list and tools/call, and the repo pins
 * every dependency exactly — a dependency for three methods is not worth the
 * supply-chain surface. Accepted and returned content type is
 * application/json. The server runs stateless; an Mcp-Session-Id header a
 * client sends is echoed back, nothing more.
 *
 * Every tool call is the same three steps, in order:
 *
 *   1. verify   — agent-auth op `verify` resolves the Bearer token to
 *                 { member_id, team_id, role } against the ledger.
 *   2. gate     — the access-check module (pure) decides from the verified
 *                 role. Its denial is FORBIDDEN, mapped to HTTP 403.
 *   3. the work — the read or write chain, spawned per call like every
 *                 other endpoint.
 *
 * Two locks, on purpose: the write modules re-verify the token inside, so a
 * wrong token gets nowhere even if this file were wrong.
 *
 * Gate decisions are logged as JSON Lines on stderr, ids only — no tokens,
 * no member names (CONVENTIONS §8.5).
 */
import type { FastifyInstance, FastifyRequest } from "fastify";
import type { ModuleRegistry } from "./modules.js";
import { runModule, type ModuleError, type ModuleResult, type ModuleSpec } from "./runner.js";
import { agentRegistrationGate, messagingGate, type VerifiedIdentity } from "./scope.js";
import type { KpiEval, Member, Org } from "./types.js";

/** The one MCP protocol version this server speaks. */
const PROTOCOL_VERSION = "2024-11-05";

/** ledger-query's own fact cap; the read chain passes the same. */
const FACTS_LIMIT = 20_000;

/**
 * The default KPI set read_my_kpis evaluates for the caller's own member
 * scope. There is no kpi_def storage in the ledger yet, so the tool ships
 * this fixed set; POST /api/kpis is the door for caller-defined ones.
 */
const DEFAULT_KPIS = [
  {
    kpi_id: "kpi_daily_completion",
    name: "Daily completion",
    metric: "daily_completion_ratio",
    target: 1.0,
    window_days: 1,
  },
  {
    kpi_id: "kpi_blocked",
    name: "Blocked share",
    metric: "blocked_ratio",
    target: 0.2,
    window_days: 1,
  },
  {
    kpi_id: "kpi_avg_progress",
    name: "Average progress",
    metric: "avg_progress",
    target: 80,
    window_days: 1,
  },
];

/** JSON-RPC error codes: the standard four, plus two application codes. */
const RPC = {
  PARSE_ERROR: -32700,
  INVALID_REQUEST: -32600,
  METHOD_NOT_FOUND: -32601,
  INVALID_PARAMS: -32602,
  INTERNAL: -32603,
  UNAUTHENTICATED: -32001,
  FORBIDDEN: -32002,
} as const;

/** The verified identity agent-auth's verify op returns. */
interface Identity {
  member_id: string;
  team_id: string | null;
  role: "worker" | "lead" | "monitor" | "admin";
}

/**
 * The env vars the agent-send bus adapter needs. Both optional: without
 * them the messaging tools degrade to MESSAGING_UNAVAILABLE.
 */
const BUS_ENV_VARS = ["AGENTINTERCOM_URL", "AGENTINTERCOM_TOKEN"] as const;

interface JsonRpcRequest {
  jsonrpc?: string;
  id?: string | number | null;
  method?: string;
  params?: Record<string, unknown>;
}

interface JsonRpcError {
  jsonrpc: "2.0";
  id: string | number | null;
  error: { code: number; message: string };
}

/** What one tool run produced; `kind` decides the HTTP + JSON-RPC mapping. */
type ToolOutcome =
  | { kind: "result"; value: unknown }
  | { kind: "tool-error"; message: string }
  | { kind: "http-error"; status: number; code: number; message: string };

/** The tools: the four read/write ones, then the three messaging ones. */
const TOOLS = [
  {
    name: "read_my_tasks",
    description:
      "The caller's own tasks: id, title, status, progress, priority, due. " +
      "Requires a Bearer token that verifies against the ledger.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
  },
  {
    name: "read_my_kpis",
    description:
      "The caller's own KPI state: one row per default KPI " +
      "(daily_completion_ratio target 1.0, blocked_ratio target 0.2, " +
      "avg_progress target 0.8), each with value, target, met and " +
      "attainment, computed by the kpi-eval module from the ledger.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
  },
  {
    name: "report_outcome",
    description:
      "Report on one of the caller's OWN tasks: set status (todo, " +
      "in-progress, review, done, blocked) or progress (0-100). A worker " +
      "cannot report on another member's task.",
    inputSchema: {
      type: "object",
      required: ["task_id"],
      properties: {
        task_id: { type: "string", minLength: 1 },
        status: {
          enum: ["todo", "in-progress", "review", "done", "blocked"],
        },
        progress: { type: "integer", minimum: 0, maximum: 100 },
      },
      additionalProperties: false,
    },
  },
  {
    name: "read_team_status",
    description:
      "Read org status: teams, members, tasks. lead, monitor and admin may " +
      "read; a worker is refused.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
  },
  {
    name: "send_message",
    description:
      "Send an agent-to-agent message through the agentintercom bus: the " +
      "body travels on the bus, the ledger records only that a message " +
      "happened. Any role may message within its own team; cross-team " +
      "messaging needs lead or admin. Requires a running agentintercom " +
      "(AGENTINTERCOM_URL, AGENTINTERCOM_TOKEN); without one the tool " +
      "answers MESSAGING_UNAVAILABLE.",
    inputSchema: {
      type: "object",
      required: ["to_member_id", "body"],
      properties: {
        to_member_id: { type: "string", minLength: 1 },
        body: { type: "string", minLength: 1 },
        subject: { type: "string", minLength: 1 },
      },
      additionalProperties: false,
    },
  },
  {
    name: "read_inbox",
    description:
      "Read the caller's own agentintercom inbox: reserve and commit, one " +
      "row per message. Requires a registered bus identity " +
      "(register_agent) and a running agentintercom (AGENTINTERCOM_URL, " +
      "AGENTINTERCOM_TOKEN); without one the tool answers " +
      "MESSAGING_UNAVAILABLE.",
    inputSchema: {
      type: "object",
      properties: {
        wait_ms: { type: "integer", minimum: 0, maximum: 25000 },
      },
      additionalProperties: false,
    },
  },
  {
    name: "register_agent",
    description:
      "Map the caller's member id to its agentintercom agent identity so " +
      "send_message and read_inbox can resolve it. lead or admin only. " +
      "Requires a running agentintercom (AGENTINTERCOM_URL, " +
      "AGENTINTERCOM_TOKEN); without one the tool answers " +
      "MESSAGING_UNAVAILABLE.",
    inputSchema: {
      type: "object",
      required: ["agentintercom_agent_id"],
      properties: {
        agentintercom_agent_id: { type: "string", minLength: 1 },
      },
      additionalProperties: false,
    },
  },
];

function rpcError(
  id: string | number | null,
  code: number,
  message: string,
): JsonRpcError {
  return { jsonrpc: "2.0", id, error: { code, message } };
}

/** One gate decision, JSON Lines on stderr. Ids only, never tokens. */
function gateLog(fields: {
  tool: string;
  member_id: string;
  role: string;
  action: string;
  scope: string | null;
  allowed: boolean;
  code?: string;
}): void {
  const record = {
    ts: new Date().toISOString(),
    level: fields.allowed ? "info" : "warn",
    msg: "gate decision",
    module: "app.mcp",
    ...fields,
  };
  try {
    process.stderr.write(JSON.stringify(record) + "\n");
  } catch {
    // Logging never changes behaviour.
  }
}

/** Extract the Bearer token, or null when missing or malformed. */
function bearerToken(request: FastifyRequest): string | null {
  const header = request.headers.authorization;
  if (typeof header !== "string") return null;
  const match = /^Bearer ([^\s]+)$/.exec(header);
  return match?.[1] ?? null;
}

export class McpChain {
  constructor(
    private readonly registry: ModuleRegistry,
    private readonly ledgerPath: string,
  ) {}

  private env(): Record<string, string> {
    // The allowlist: exactly one variable, like every other chain.
    const env: Record<string, string> = { LEDGER_PATH: this.ledgerPath };
    for (const key of ["LEDGER_BACKEND", "LEDGER_SQLITE_PATH", ...BUS_ENV_VARS]) {
      if (process.env[key] !== undefined) env[key] = process.env[key]!;
    }
    return env;
  }

  private run<T>(
    spec: ModuleSpec,
    op: string,
    input: Record<string, unknown>,
  ): Promise<ModuleResult<T>> {
    return runModule<T>(spec, op, input, { env: this.env() });
  }

  /** Step 1: agent-auth verify. Handled errors become HTTP 401. */
  async verify(
    token: string,
  ): Promise<{ kind: "ok"; identity: Identity } | { kind: "failed"; error: ModuleError }> {
    const result = await this.run<Identity>(
      this.registry.agentAuth, "verify", { token });
    if (result.kind === "ok") {
      return { kind: "ok", identity: result.output };
    }
    const error = result.kind === "handled-error"
      ? result.error
      : {
          code: "MODULE_CRASH",
          message: "the agent-auth module produced no valid response",
          retryable: false,
        };
    gateLog({
      tool: "verify", member_id: "", role: "", action: "verify",
      scope: null, allowed: false, code: error.code,
    });
    return { kind: "failed", error };
  }

  /** Step 2: the access-check gate. A denial becomes HTTP 403. */
  async gate(
    tool: string,
    identity: Identity,
    action: "read" | "write",
    scope: "own" | "team" | "all",
  ): Promise<{ kind: "ok" } | { kind: "forbidden"; message: string }> {
    const input: Record<string, unknown> = {
      actor_role: identity.role,
      action,
      scope,
    };
    if (scope === "team" && identity.team_id !== null) {
      input.actor_team_id = identity.team_id;
    }
    const result = await this.run<{ allowed: boolean }>(
      this.registry.accessCheck, "run", input);
    if (result.kind === "ok" && result.output.allowed === true) {
      gateLog({
        tool, member_id: identity.member_id, role: identity.role,
        action, scope, allowed: true,
      });
      return { kind: "ok" };
    }
    const message = result.kind === "handled-error"
      ? result.error.message
      : "the access-check module produced no valid response";
    const code = result.kind === "handled-error"
      ? result.error.code
      : "MODULE_CRASH";
    gateLog({
      tool, member_id: identity.member_id, role: identity.role,
      action, scope, allowed: false, code,
    });
    return { kind: "forbidden", message };
  }

  /** ledger-query → org-project, the same chain GET /api/org runs. */
  private getOrg(): Promise<ModuleResult<Org>> {
    return this.run<{ facts: unknown[]; last_seq: number }>(
      this.registry.ledgerQuery, "run", { limit: FACTS_LIMIT },
    ).then((facts) => {
      if (facts.kind !== "ok") return facts as ModuleResult<Org>;
      return this.run<Org>(this.registry.orgProject, "run", {
        facts: facts.output.facts,
        today: new Date().toLocaleDateString("en-CA"),
      });
    });
  }

  /** The caller's own record in the projection, or null when absent. */
  private findMember(org: Org, memberId: string): Member | null {
    for (const team of org.teams) {
      for (const member of team.members) {
        if (member.id === memberId) return member;
      }
    }
    return null;
  }

  // -- the four read/write tools ---------------------------------------------

  async readMyTasks(identity: Identity): Promise<ToolOutcome> {
    const gateResult = await this.gate("read_my_tasks", identity, "read", "own");
    if (gateResult.kind === "forbidden") {
      return { kind: "http-error", status: 403, code: RPC.FORBIDDEN, message: gateResult.message };
    }
    const org = await this.getOrg();
    if (org.kind !== "ok") return moduleOutcome(org);
    const member = this.findMember(org.output, identity.member_id);
    if (member === null) {
      return {
        kind: "tool-error",
        message: `member ${identity.member_id} not found in the org projection`,
      };
    }
    return {
      kind: "result",
      value: {
        member_id: identity.member_id,
        team_id: identity.team_id,
        role: identity.role,
        tasks: member.tasks,
      },
    };
  }

  async readMyKpis(identity: Identity): Promise<ToolOutcome> {
    const gateResult = await this.gate("read_my_kpis", identity, "read", "own");
    if (gateResult.kind === "forbidden") {
      return { kind: "http-error", status: 403, code: RPC.FORBIDDEN, message: gateResult.message };
    }
    const facts = await this.run<{ facts: unknown[]; last_seq: number }>(
      this.registry.ledgerQuery, "run", { limit: FACTS_LIMIT });
    if (facts.kind !== "ok") return moduleOutcome(facts);

    // kpi-eval folds the facts itself, so org-project is not in this chain.
    // The verified member id is the scope; the module owns every check on
    // the KPI definitions, so its BAD_INPUT maps to 400 via handledToOutcome.
    const evalResult = await this.run<KpiEval>(this.registry.kpiEval, "run", {
      facts: facts.output.facts,
      kpis: DEFAULT_KPIS,
      member_id: identity.member_id,
      today: new Date().toLocaleDateString("en-CA"),
    });
    if (evalResult.kind !== "ok") return moduleOutcome(evalResult);
    return {
      kind: "result",
      value: {
        member_id: identity.member_id,
        team_id: identity.team_id,
        role: identity.role,
        results: evalResult.output.results,
      },
    };
  }

  async reportOutcome(
    token: string,
    identity: Identity,
    args: Record<string, unknown>,
  ): Promise<ToolOutcome> {
    const taskId = args.task_id;
    if (typeof taskId !== "string" || taskId.length === 0) {
      return {
        kind: "http-error", status: 400, code: RPC.INVALID_PARAMS,
        message: "report_outcome needs a task_id string",
      };
    }
    if (typeof args.status !== "string" && args.progress === undefined) {
      return {
        kind: "http-error", status: 400, code: RPC.INVALID_PARAMS,
        message: "report_outcome needs a status or a progress",
      };
    }
    const gateResult = await this.gate("report_outcome", identity, "write", "own");
    if (gateResult.kind === "forbidden") {
      return { kind: "http-error", status: 403, code: RPC.FORBIDDEN, message: gateResult.message };
    }

    // The write module re-verifies the token inside (the second lock) and
    // scopes the write: a worker on another member's task is FORBIDDEN_ROLE.
    const result = typeof args.status === "string"
      ? await this.run<Record<string, unknown>>(this.registry.taskMutate, "update_status", {
          caller_token: token,
          task_id: taskId,
          status: args.status,
        })
      : await this.run<Record<string, unknown>>(this.registry.taskMutate, "update_progress", {
          caller_token: token,
          task_id: taskId,
          progress: args.progress,
        });
    return moduleOutcome(result);
  }

  async readTeamStatus(identity: Identity): Promise<ToolOutcome> {
    // A lead reads at team scope (own team); monitor and admin at all scope.
    // A worker passes neither gate and is refused with FORBIDDEN.
    const scope = identity.role === "lead" ? "team" as const : "all" as const;
    const gateResult = await this.gate("read_team_status", identity, "read", scope);
    if (gateResult.kind === "forbidden") {
      return { kind: "http-error", status: 403, code: RPC.FORBIDDEN, message: gateResult.message };
    }
    const org = await this.getOrg();
    return moduleOutcome(org);
  }

  // -- the three messaging tools ---------------------------------------------

  /**
   * The agent-send module spec, or null when messaging is unavailable:
   * the module is not in the registry, or the bus env is not in the
   * process. The bus is optional at runtime; the tools degrade cleanly.
   */
  private messagingSpec(): ModuleSpec | null {
    if (this.registry.agentSend === null) return null;
    for (const key of BUS_ENV_VARS) {
      if (process.env[key] === undefined || process.env[key] === "") return null;
    }
    return this.registry.agentSend;
  }

  /** The clean degradation, as a tool error the caller can read. */
  private unavailableOutcome(): ToolOutcome {
    return {
      kind: "tool-error",
      message:
        "MESSAGING_UNAVAILABLE: agent-to-agent messaging needs the " +
        "agent-send module and a running agentintercom " +
        "(AGENTINTERCOM_URL, AGENTINTERCOM_TOKEN)",
    };
  }

  /** The recipient's team in the projection, or null when absent. */
  private findMemberTeam(org: Org, memberId: string): string | null {
    for (const team of org.teams) {
      for (const member of team.members) {
        if (member.id === memberId) return team.id;
      }
    }
    return null;
  }

  async sendMessage(
    token: string,
    identity: Identity,
    args: Record<string, unknown>,
  ): Promise<ToolOutcome> {
    const spec = this.messagingSpec();
    if (spec === null) return this.unavailableOutcome();
    if (typeof args.to_member_id !== "string" || args.to_member_id.length === 0) {
      return {
        kind: "http-error", status: 400, code: RPC.INVALID_PARAMS,
        message: "send_message needs a to_member_id string",
      };
    }
    if (typeof args.body !== "string" || args.body.length === 0) {
      return {
        kind: "http-error", status: 400, code: RPC.INVALID_PARAMS,
        message: "send_message needs a body string",
      };
    }
    if (args.subject !== undefined && typeof args.subject !== "string") {
      return {
        kind: "http-error", status: 400, code: RPC.INVALID_PARAMS,
        message: "send_message subject must be a string",
      };
    }

    // The gate is the messaging matrix, not the task matrix: any role
    // within its own team, lead/admin across teams. The helper decides
    // (src/scope.ts); the recipient's team comes from the projection, and
    // an unknown recipient stays out of the gate's way — the module owns
    // MEMBER_NOT_FOUND.
    const org = await this.getOrg();
    if (org.kind !== "ok") return moduleOutcome(org);
    const targetTeamId = this.findMemberTeam(org.output, args.to_member_id);
    const decision = messagingGate(identity, targetTeamId);
    const sameTeam = targetTeamId !== null && targetTeamId === identity.team_id;
    gateLog({
      tool: "send_message", member_id: identity.member_id, role: identity.role,
      action: "message", scope: sameTeam ? "team" : "all",
      allowed: decision.allowed, ...(decision.allowed ? {} : { code: "FORBIDDEN" }),
    });
    if (!decision.allowed) {
      return { kind: "http-error", status: 403, code: RPC.FORBIDDEN, message: decision.message };
    }

    const input: Record<string, unknown> = {
      caller_token: token,
      to_member_id: args.to_member_id,
      body: args.body,
    };
    if (args.subject !== undefined) input.subject = args.subject;
    // Second lock: the module re-verifies the token and re-checks the
    // matrix. Its FORBIDDEN_ROLE maps to 403, MEMBER_NOT_FOUND and the
    // BUS_* family to a 200 tool error (handledToOutcome).
    return moduleOutcome(
      await this.run<Record<string, unknown>>(spec, "send_message", input));
  }

  async readInbox(
    token: string,
    identity: Identity,
    args: Record<string, unknown>,
  ): Promise<ToolOutcome> {
    const spec = this.messagingSpec();
    if (spec === null) return this.unavailableOutcome();
    let waitMs = 0;
    if (args.wait_ms !== undefined) {
      if (
        typeof args.wait_ms !== "number" || !Number.isInteger(args.wait_ms) ||
        args.wait_ms < 0 || args.wait_ms > 25000
      ) {
        return {
          kind: "http-error", status: 400, code: RPC.INVALID_PARAMS,
          message: "read_inbox wait_ms must be an integer from 0 to 25000",
        };
      }
      waitMs = args.wait_ms;
    }
    // The caller's own inbox: no gate beyond verify. The module resolves
    // the caller's bus identity and refuses with BUS_IDENTITY_MISSING when
    // register_agent has not run for this member.
    return moduleOutcome(await this.run<Record<string, unknown>>(spec, "read_inbox", {
      caller_token: token,
      wait_ms: waitMs,
    }));
  }

  async registerAgent(
    token: string,
    identity: Identity,
    args: Record<string, unknown>,
  ): Promise<ToolOutcome> {
    const spec = this.messagingSpec();
    if (spec === null) return this.unavailableOutcome();
    if (
      typeof args.agentintercom_agent_id !== "string" ||
      args.agentintercom_agent_id.length === 0
    ) {
      return {
        kind: "http-error", status: 400, code: RPC.INVALID_PARAMS,
        message: "register_agent needs an agentintercom_agent_id string",
      };
    }
    const decision = agentRegistrationGate(identity);
    gateLog({
      tool: "register_agent", member_id: identity.member_id, role: identity.role,
      action: "admin", scope: null, allowed: decision.allowed,
      ...(decision.allowed ? {} : { code: "FORBIDDEN" }),
    });
    if (!decision.allowed) {
      return { kind: "http-error", status: 403, code: RPC.FORBIDDEN, message: decision.message };
    }
    // Second lock: the module re-verifies and re-checks lead/admin.
    return moduleOutcome(await this.run<Record<string, unknown>>(spec, "register_agent", {
      caller_token: token,
      agentintercom_agent_id: args.agentintercom_agent_id,
    }));
  }
}

/** Map a module result that is not a gate decision to a tool outcome. */
function moduleOutcome(result: ModuleResult<unknown>): ToolOutcome {
  switch (result.kind) {
    case "ok":
      return { kind: "result", value: result.output };
    case "crash":
      return {
        kind: "http-error", status: 500, code: RPC.INTERNAL,
        message: `module crash: ${result.reason}`,
      };
    case "handled-error":
      return handledToOutcome(result.error);
  }
}

/** Handled module errors map like the write path does (app/README.md). */
function handledToOutcome(error: ModuleError): ToolOutcome {
  switch (error.code) {
    case "UNAUTHENTICATED":
    case "AUTH_FAILED":
      return { kind: "http-error", status: 401, code: RPC.UNAUTHENTICATED, message: error.message };
    case "FORBIDDEN_ROLE":
      return { kind: "http-error", status: 403, code: RPC.FORBIDDEN, message: error.message };
    case "BAD_INPUT":
      return { kind: "http-error", status: 400, code: RPC.INVALID_PARAMS, message: error.message };
    default:
      // A tool-level failure (task not found, ledger trouble): the tool ran
      // and failed, which MCP reports as an error result, not a protocol error.
      return { kind: "tool-error", message: `${error.code}: ${error.message}` };
  }
}

/** Mount POST /mcp on the shared Fastify server. */
export function registerMcp(
  app: FastifyInstance,
  deps: { registry: ModuleRegistry; ledgerPath: string },
): void {
  const mcp = new McpChain(deps.registry, deps.ledgerPath);

  app.post("/mcp", async (request, reply) => {
    // The token is the door key: missing or malformed is 401, before any
    // module runs. An unknown or rotated token fails verify, also 401.
    const token = bearerToken(request);
    if (token === null) {
      return reply.code(401).send(
        rpcError(null, RPC.UNAUTHENTICATED,
          "the Authorization header must be 'Bearer <token>'"));
    }

    const body = request.body as JsonRpcRequest | undefined;
    if (
      typeof body !== "object" || body === null ||
      typeof body.method !== "string"
    ) {
      return reply.code(400).send(
        rpcError(null, RPC.INVALID_REQUEST,
          "the body must be one JSON-RPC 2.0 request object"));
    }

    // A notification carries no id and gets no response body.
    if (body.id === undefined) {
      return reply.code(202).send();
    }
    const id = body.id;

    // Stateless: a session header a client sends is echoed, nothing more.
    const session = request.headers["mcp-session-id"];
    if (typeof session === "string") {
      reply.header("mcp-session-id", session);
    }

    if (body.method === "initialize") {
      const params = (body.params ?? {}) as Record<string, unknown>;
      const wanted = typeof params.protocolVersion === "string"
        ? params.protocolVersion
        : PROTOCOL_VERSION;
      return reply.send({
        jsonrpc: "2.0",
        id,
        result: {
          protocolVersion: wanted,
          capabilities: { tools: { listChanged: false } },
          serverInfo: { name: "org-fractal", version: "0.1.0" },
        },
      });
    }

    if (body.method === "tools/list") {
      return reply.send({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
    }

    if (body.method === "tools/call") {
      const params = (body.params ?? {}) as Record<string, unknown>;
      const name = params.name;
      const args = (params.arguments ?? {}) as Record<string, unknown>;
      if (typeof name !== "string") {
        return reply.code(400).send(
          rpcError(id, RPC.INVALID_PARAMS, "tools/call needs a tool name"));
      }

      // Step 1: verify. Two locks — the write modules re-verify inside.
      const verified = await mcp.verify(token);
      if (verified.kind !== "ok") {
        const authFailed = verified.error.code === "UNAUTHENTICATED"
          || verified.error.code === "AUTH_FAILED";
        return reply.code(authFailed ? 401 : 500).send(
          rpcError(id, authFailed ? RPC.UNAUTHENTICATED : RPC.INTERNAL,
            verified.error.message));
      }
      const identity = verified.identity;

      let outcome: ToolOutcome;
      switch (name) {
        case "read_my_tasks":
          outcome = await mcp.readMyTasks(identity);
          break;
        case "read_my_kpis":
          outcome = await mcp.readMyKpis(identity);
          break;
        case "report_outcome":
          outcome = await mcp.reportOutcome(token, identity, args);
          break;
        case "read_team_status":
          outcome = await mcp.readTeamStatus(identity);
          break;
        case "send_message":
          outcome = await mcp.sendMessage(token, identity, args);
          break;
        case "read_inbox":
          outcome = await mcp.readInbox(token, identity, args);
          break;
        case "register_agent":
          outcome = await mcp.registerAgent(token, identity, args);
          break;
        default:
          return reply.code(400).send(
            rpcError(id, RPC.INVALID_PARAMS, `no such tool: ${name}`));
      }

      if (outcome.kind === "http-error") {
        return reply.code(outcome.status).send(
          rpcError(id, outcome.code, outcome.message));
      }
      if (outcome.kind === "tool-error") {
        return reply.send({
          jsonrpc: "2.0",
          id,
          result: {
            content: [{ type: "text", text: outcome.message }],
            isError: true,
          },
        });
      }
      return reply.send({
        jsonrpc: "2.0",
        id,
        result: {
          content: [{ type: "text", text: JSON.stringify(outcome.value) }],
          structuredContent: outcome.value,
          isError: false,
        },
      });
    }

    return reply.code(400).send(
      rpcError(id, RPC.METHOD_NOT_FOUND, `no such method: ${body.method}`));
  });
}
