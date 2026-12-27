/**
 * The read chain: ledger-query → org-project (→ stats for /api/stats).
 *
 * Every endpoint here spawns modules per call and never touches the ledger
 * file itself; the ledger path travels inside the request envelope's
 * context.env allowlist.
 */
import type { ModuleRegistry } from "./modules.js";
import { runModule, type ModuleResult, type ModuleSpec } from "./runner.js";
import type { ActivityFeed, KpiEval, Org, OrgStats } from "./types.js";

/** What the caller passed: ledger-query caps at 20000 facts. */
const FACTS_LIMIT = 20_000;

/** The server's current UTC date, YYYY-MM-DD.
 *
 *  Modules stamp event timestamps in UTC, and "done today" compares the
 *  event's date part against this value. It must be the same clock:
 *  a local date ahead of UTC made doneToday read 0 after local midnight. */
export function today(): string {
  return new Date().toISOString().slice(0, 10);
}

/** HTTP status for a module result. */
export function httpStatus(result: ModuleResult<unknown>): number {
  switch (result.kind) {
    case "ok":
      return 200;
    case "handled-error":
      if (result.error.code === "TIMEOUT") return 504;
      // The module refused the caller's input; the caller can fix it.
      if (result.error.code === "BAD_INPUT") return 400;
      return 500;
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
    // The allowlist: where the ledger lives, and which backend backs it.
    // LEDGER_BACKEND/LEDGER_SQLITE_PATH are optional; absent means the
    // default JSONL store. Pass through only when set.
    const env: Record<string, string> = { LEDGER_PATH: this.ledgerPath };
    for (const key of ["LEDGER_BACKEND", "LEDGER_SQLITE_PATH"]) {
      if (process.env[key] !== undefined) env[key] = process.env[key]!;
    }
    return env;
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
    return this.statsFromOrg(org.output);
  }

  /**
   * stats over an Org the caller already has. The scoped browser read (see
   * src/scope.ts) passes the scoped Org here, so the header totals describe
   * exactly the map the caller may see.
   */
  async statsFromOrg(
    org: Org,
  ): Promise<ModuleResult<OrgStats> | { kind: "unavailable" }> {
    if (this.registry.stats === null) {
      return {
        kind: "unavailable",
      } as const;
    }
    return this.run<OrgStats>(this.registry.stats, {
      org,
      today: today(),
    });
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

  /**
   * ledger-query → kpi-eval. The KPI definitions pass through from the
   * caller unchanged — there is no kpi_def storage in the ledger yet — and
   * a BAD_INPUT from the module (unknown metric, missing scope, malformed
   * definitions) reaches the caller as HTTP 400.
   */
  async getKpis(body: Record<string, unknown>): Promise<ModuleResult<KpiEval>> {
    const facts = await this.run<{ facts: unknown[]; last_seq: number }>(
      this.registry.ledgerQuery,
      { limit: FACTS_LIMIT },
    );
    if (facts.kind !== "ok") return facts as ModuleResult<KpiEval>;

    const input: Record<string, unknown> = {
      facts: facts.output.facts,
      kpis: body.kpis,
      today: today(),
    };
    if (typeof body.member_id === "string") input.member_id = body.member_id;
    if (typeof body.team_id === "string") input.team_id = body.team_id;
    return this.run<KpiEval>(this.registry.kpiEval, input);
  }
}
