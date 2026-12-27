/**
 * The read chain: ledger-query → org-project (→ stats for /api/stats).
 *
 * Every endpoint here spawns modules per call and never touches the ledger
 * file itself; the ledger path travels inside the request envelope's
 * context.env allowlist.
 */
import type { ModuleRegistry } from "./modules.js";
import { runModule, type ModuleResult, type ModuleSpec } from "./runner.js";
import type { ActivityFeed, Org, OrgStats } from "./types.js";

/** What the caller passed: ledger-query caps at 20000 facts. */
const FACTS_LIMIT = 20_000;

/** The server's current local date, YYYY-MM-DD. */
export function today(): string {
  return new Date().toLocaleDateString("en-CA");
}

/** HTTP status for a module result. */
export function httpStatus(result: ModuleResult<unknown>): number {
  switch (result.kind) {
    case "ok":
      return 200;
    case "handled-error":
      return result.error.code === "TIMEOUT" ? 504 : 500;
    case "crash":
      return 500;
  }
}

/** Body for a non-ok module result. */
export function errorBody(result: ModuleResult<unknown>): {
  error: { code: string; message: string };
} {
  switch (result.kind) {
    case "handled-error":
      return { error: { code: result.error.code, message: result.error.message } };
    case "crash":
      return {
        error: { code: "MODULE_CRASH", message: result.reason },
      };
    case "ok":
      throw new Error("errorBody called with an ok result");
  }
}

export class ReadChain {
  constructor(
    private readonly registry: ModuleRegistry,
    private readonly ledgerPath: string,
  ) {}

  private env(): Record<string, string> {
    // The allowlist: exactly one variable.
    return { LEDGER_PATH: this.ledgerPath };
  }

  private run<T>(spec: ModuleSpec, input: Record<string, unknown>) {
    return runModule<T>(spec, "run", input, { env: this.env() });
  }

  /** ledger-query → org-project. Both steps must succeed. */
  async getOrg(): Promise<ModuleResult<Org>> {
    const facts = await this.run<{ facts: unknown[]; last_seq: number }>(
      this.registry.ledgerQuery,
      { limit: FACTS_LIMIT },
    );
    if (facts.kind !== "ok") return facts as ModuleResult<Org>;

    const org = await this.run<Org>(this.registry.orgProject, {
      facts: facts.output.facts,
      today: today(),
    });
    return org;
  }

  /** ledger-query → org-project → stats. */
  async getStats(): Promise<ModuleResult<OrgStats> | { kind: "unavailable" }> {
    if (this.registry.stats === null) {
      return {
        kind: "unavailable",
      } as const;
    }
    const org = await this.getOrg();
    if (org.kind !== "ok") return org as ModuleResult<OrgStats>;

    const stats = await this.run<OrgStats>(this.registry.stats, {
      org: org.output,
      today: today(),
    });
    return stats;
  }

  /** ledger-query → activity-feed. An empty ledger is an empty feed. */
  async getActivity(limit?: number): Promise<ModuleResult<ActivityFeed>> {
    const facts = await this.run<{ facts: unknown[]; last_seq: number }>(
      this.registry.ledgerQuery,
      { limit: FACTS_LIMIT },
    );
    if (facts.kind !== "ok") return facts as ModuleResult<ActivityFeed>;

    // The module clamps out-of-range limits and defaults to 20; only a
    // present limit is forwarded.
    const input: Record<string, unknown> = { facts: facts.output.facts };
    if (limit !== undefined) input.limit = limit;
    return this.run<ActivityFeed>(this.registry.activityFeed, input);
  }
}
