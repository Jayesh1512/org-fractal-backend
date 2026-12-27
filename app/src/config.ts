/**
 * Runtime config, read once from process env.
 *
 * PORT        — HTTP port the server listens on. Default 8080.
 * LEDGER_PATH — where the append-only ledger file lives. Default
 *               ./data/ledger.jsonl, relative to the repo root. Passed to
 *               modules only, through the request envelope's context.env
 *               allowlist: the runtime itself never opens the ledger.
 */
export interface Config {
  port: number;
  ledgerPath: string;
}

function intEnv(name: string, fallback: number): number {
  const raw = process.env[name];
  if (raw === undefined || raw === "") return fallback;
  const parsed = Number.parseInt(raw, 10);
  if (!Number.isFinite(parsed) || parsed <= 0) {
    throw new Error(`${name} must be a positive integer, got ${JSON.stringify(raw)}`);
  }
  return parsed;
}

export function loadConfig(): Config {
  return {
    port: intEnv("PORT", 8080),
    ledgerPath: process.env.LEDGER_PATH ?? "./data/ledger.jsonl",
  };
}
