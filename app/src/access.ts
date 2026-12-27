/**
 * The HTTP door's verify-and-gate chain, for the browser read endpoints and
 * POST /api/seed. The reference pattern is the MCP path (src/mcp.ts): every
 * call is
 *
 *   1. verify   — agent-auth op `verify` resolves the Bearer token to
 *                 { member_id, team_id, role } against the ledger.
 *   2. gate     — the access-check module (pure) decides from the verified
 *                 role. Its denial is FORBIDDEN, mapped to HTTP 403.
 *   3. the work — the read or seed chain, spawned per call like every other
 *                 endpoint.
 *
 * Two locks, on purpose: the mock-seed module re-verifies the caller_token
 * inside, so a wrong token gets nowhere even if this file were wrong.
 *
 * Gate decisions are logged as JSON Lines on stderr, ids only — no tokens,
 * no member names (CONVENTIONS §8.5).
 */
import type { FastifyRequest } from "fastify";
import type { ModuleRegistry } from "./modules.js";
import { runModule, type ModuleError, type ModuleResult, type ModuleSpec } from "./runner.js";
import { gateScope, type VerifiedIdentity } from "./scope.js";

/** The mock-seed seed op's output (modules/mock-seed-module/schemas). */
export interface SeedOutput {
  seeded: boolean;
  reason?: "ALREADY_SEEDED";
  teams?: number;
  members?: number;
  tasks?: number;
  events?: number;
}

/** What one gated HTTP call produced; `kind` decides the status mapping. */
export type HttpOutcome<T> =
  | { kind: "result"; value: T }
  | { kind: "http-error"; status: number; code: string; message: string };

/** Extract the Bearer token, or null when missing or malformed. */
export function bearerToken(request: FastifyRequest): string | null {
  const header = request.headers.authorization;
  if (typeof header !== "string") return null;
  const match = /^Bearer ([^\s]+)$/.exec(header);
  return match?.[1] ?? null;
}

/** One gate decision, JSON Lines on stderr. Ids only, never tokens. */
function gateLog(fields: {
  endpoint: string;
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
    module: "app.http",
    ...fields,
  };
  try {
    process.stderr.write(JSON.stringify(record) + "\n");
  } catch {
    // Logging never changes behaviour.
  }
}

export class AccessChain {
  constructor(
    private readonly registry: ModuleRegistry,
    private readonly ledgerPath: string,
  ) {}

  private env(): Record<string, string> {
    // The allowlist: exactly one variable, like every other chain.
    return { LEDGER_PATH: this.ledgerPath };
  }

  private run<T>(
    spec: ModuleSpec,
    op: string,
    input: Record<string, unknown>,
  ): Promise<ModuleResult<T>> {
    return runModule<T>(spec, op, input, { env: this.env() });
  }

  /** Step 1: agent-auth verify. Handled errors become HTTP 401 (or 500). */
  async verify(
    token: string,
  ): Promise<
    { kind: "ok"; identity: VerifiedIdentity } | { kind: "failed"; status: number; message: string }
  > {
    const result = await this.run<VerifiedIdentity>(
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
      endpoint: "verify", member_id: "", role: "", action: "verify",
      scope: null, allowed: false, code: error.code,
    });
    const authFailed = error.code === "UNAUTHENTICATED" || error.code === "AUTH_FAILED";
    return { kind: "failed", status: authFailed ? 401 : 500, message: error.message };
  }

  /** Step 2: the access-check gate. A denial becomes HTTP 403. */
  async gate(
    endpoint: string,
    identity: VerifiedIdentity,
    action: "read" | "write" | "admin",
  ): Promise<{ kind: "ok" } | { kind: "forbidden"; message: string }> {
    // The admin action takes no scope (access-check ignores it); read and
    // write ask for the breadth the verified role is entitled to.
    const scope = action === "admin" ? null : gateScope(identity);
    const input: Record<string, unknown> = {
      actor_role: identity.role,
      action,
    };
    if (scope !== null) {
      input.scope = scope;
      if (scope === "team" && identity.team_id !== null) {
        input.actor_team_id = identity.team_id;
      }
    }
    const result = await this.run<{ allowed: boolean }>(
      this.registry.accessCheck, "run", input);
    if (result.kind === "ok" && result.output.allowed === true) {
      gateLog({
        endpoint, member_id: identity.member_id, role: identity.role,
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
      endpoint, member_id: identity.member_id, role: identity.role,
      action, scope, allowed: false, code,
    });
    return { kind: "forbidden", message };
  }

  /**
   * POST /api/seed: verify → gate (admin) → mock-seed op `seed`. The module
   * re-verifies the caller_token inside (the second lock). Both of its ok
   * outcomes come back as 200: `{ seeded: true, ... }` on a fresh ledger and
   * `{ seeded: false, reason: "ALREADY_SEEDED" }` on a seeded one — an
   * already-seeded ledger is the idempotent answer, not an error.
   */
  async seed(body: Record<string, unknown>): Promise<HttpOutcome<SeedOutput>> {
    // Missing or malformed at the door is 401 before any module runs, like
    // the MCP door's missing Authorization header. An empty string would
    // otherwise die inside verify as BAD_INPUT, which is not an auth answer.
    const token = body.caller_token;
    if (typeof token !== "string" || token.length === 0) {
      return {
        kind: "http-error", status: 401, code: "UNAUTHENTICATED",
        message: "the body must carry caller_token",
      };
    }

    const verified = await this.verify(token);
    if (verified.kind !== "ok") {
      return {
        kind: "http-error",
        status: verified.status,
        code: verified.status === 401 ? "UNAUTHENTICATED" : "MODULE_CRASH",
        message: verified.message,
      };
    }
    const identity = verified.identity;

    const gate = await this.gate("POST /api/seed", identity, "admin");
    if (gate.kind === "forbidden") {
      return {
        kind: "http-error", status: 403, code: "FORBIDDEN", message: gate.message,
      };
    }

    const result = await this.run<SeedOutput>(
      this.registry.mockSeed, "seed", { caller_token: token });    switch (result.kind) {
      case "ok":
        return { kind: "result", value: result.output };
      case "crash":
        return {
          kind: "http-error", status: 500, code: "MODULE_CRASH",
          message: `module crash: ${result.reason}`,
        };
      case "handled-error":
        return handledToHttp(result.error);
    }
  }
}

/** Handled module errors map like the write path does (app/README.md). */
function handledToHttp(error: ModuleError): HttpOutcome<never> {
  const status = httpStatusFor(error.code);
  return {
    kind: "http-error",
    status,
    code: status === 500 ? error.code : mappedCode(error.code),
    message: error.message,
  };
}

function httpStatusFor(code: string): number {
  switch (code) {
    case "UNAUTHENTICATED":
    case "AUTH_FAILED":
      return 401;
    case "FORBIDDEN_ROLE":
    case "FORBIDDEN":
      return 403;
    case "BAD_INPUT":
      return 400;
    case "TIMEOUT":
      return 504;
    default:
      return 500;
  }
}

/** The error body's code: the runner's own names for the errors it raised. */
function mappedCode(code: string): string {
  switch (code) {
    case "UNAUTHENTICATED":
    case "AUTH_FAILED":
      return "UNAUTHENTICATED";
    case "FORBIDDEN_ROLE":
    case "FORBIDDEN":
      return "FORBIDDEN";
    default:
      return code;
  }
}
