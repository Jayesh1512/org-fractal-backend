/**
 * The write chain: agent-auth verify → task-mutate.
 *
 * Two locks, on purpose (docs/ARCHITECTURE.md, "Trust: bootstrap and the
 * token chain"): the runtime checks the token at the HTTP door with agent-auth's
 * verify op, and the task-mutate module checks it again inside. A module must
 * trust nothing about who called it, not even the runtime.
 *
 * Like the read chain, every step spawns modules per call and never touches
 * the ledger file itself; the ledger path travels inside the request
 * envelope's context.env allowlist.
 */
import type { ModuleRegistry } from "./modules.js";
import { runModule, type ModuleResult, type ModuleSpec } from "./runner.js";

/** The task-mutate error codes the write path maps to their own HTTP status. */
const ERROR_STATUS: Record<string, number> = {
  UNAUTHENTICATED: 401,
  AUTH_FAILED: 401, // agent-auth's verify code for an unknown or rotated token
  FORBIDDEN_ROLE: 403,
  BAD_INPUT: 400,
};

/** HTTP status for a write-path module result. */
export function writeHttpStatus(result: ModuleResult<unknown>): number {
  if (result.kind === "ok") return 200;
  if (result.kind === "crash") return 500;
  if (result.error.code === "TIMEOUT") return 504;
  return ERROR_STATUS[result.error.code] ?? 500;
}

export class WriteChain {
  constructor(
    private readonly registry: ModuleRegistry,
    private readonly ledgerPath: string,
  ) {}

  private env(): Record<string, string> {
    // The allowlist: where the ledger lives, and which backend backs it.
    // LEDGER_BACKEND/LEDGER_SQLITE_PATH are optional; absent means the
    // default JSONL store. Pass through only when set.
    const env: Record<string, string> = { LEDGER_PATH: this.ledgerPath };
    for (const key of ["LEDGER_BACKEND", "LEDGER_SQLITE_PATH"]) {
      if (process.env[key] !== undefined) env[key] = process.env[key]!;
    }
    return env;
  }

  private run<T>(spec: ModuleSpec, op: string, input: Record<string, unknown>) {
    return runModule<T>(spec, op, input, { env: this.env() });
  }

  /** agent-auth verify: who does this token belong to, and may it write? */
  verify(token: string): Promise<ModuleResult<unknown>> {
    return this.run(this.registry.agentAuth, "verify", { token });
  }

  /** POST /api/tasks: assign a task. The module re-verifies and scopes by role. */
  async createTask(
    body: Record<string, unknown>,
  ): Promise<ModuleResult<unknown>> {
    const gate = await this.verify(String(body.caller_token ?? ""));
    if (gate.kind !== "ok") return gate;

    const input: Record<string, unknown> = {
      caller_token: body.caller_token,
      member_id: body.member_id,
      title: body.title,
    };
    if (typeof body.priority === "string") input.priority = body.priority;
    if (typeof body.due === "string") input.due = body.due;
    return this.run(this.registry.taskMutate, "assign_task", input);
  }

  /**
   * PATCH /api/tasks/:id: move a task. One op per call; a body carrying both
   * status and progress applies the status. Neither field is BAD_INPUT.
   */
  async patchTask(
    taskId: string,
    body: Record<string, unknown>,
  ): Promise<ModuleResult<unknown>> {
    const gate = await this.verify(String(body.caller_token ?? ""));
    if (gate.kind !== "ok") return gate;

    if (typeof body.status === "string") {
      return this.run(this.registry.taskMutate, "update_status", {
        caller_token: body.caller_token,
        task_id: taskId,
        status: body.status,
      });
    }
    if (body.progress !== undefined) {
      return this.run(this.registry.taskMutate, "update_progress", {
        caller_token: body.caller_token,
        task_id: taskId,
        progress: body.progress,
      });
    }
    return {
      kind: "handled-error",
      callId: "",
      error: {
        code: "BAD_INPUT",
        message: "the body must carry status or progress",
        retryable: false,
      },
    };
  }
}
