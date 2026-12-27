/**
 * Which modules the runtime composes, and where they live.
 *
 * The runtime never imports module code. It reads each module's manifest and
 * spawns `command` from it, relative to the module's own directory.
 */
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { ModuleManifest, ModuleSpec } from "./runner.js";

const APP_DIR = path.dirname(path.dirname(fileURLToPath(import.meta.url))); // app/
const REPO_ROOT = path.dirname(APP_DIR);

/** Directory names under modules/, in read-chain order. */
const MODULE_DIRS = {
  accessCheck: "access-check-module",
  agentAuth: "agent-auth-lego-module",
  ledgerQuery: "ledger-query-module",
  orgProject: "org-project-module",
  stats: "stats-module",
  activityFeed: "activity-feed-module",
  kpiEval: "kpi-eval-module",
  taskMutate: "task-mutate-module",
  mockSeed: "mock-seed-module",
  agentSend: "agent-send-module",
} as const;

export { REPO_ROOT };

async function loadModule(dirName: string): Promise<ModuleSpec | null> {
  const dir = path.join(REPO_ROOT, "modules", dirName);
  try {
    const raw = await readFile(path.join(dir, "lego.json"), "utf8");
    const manifest = JSON.parse(raw) as ModuleManifest;
    if (manifest.id === undefined || !Array.isArray(manifest.command)) {
      throw new Error("manifest has no id or command");
    }
    return { manifest, dir };
  } catch (err) {
    // A module still being built by another agent must not stop the runtime.
    // Callers decide what a missing module means for their endpoint.
    return null;
  }
}

export interface ModuleRegistry {
  accessCheck: ModuleSpec;
  agentAuth: ModuleSpec;
  ledgerQuery: ModuleSpec;
  orgProject: ModuleSpec;
  taskMutate: ModuleSpec;
  activityFeed: ModuleSpec;
  kpiEval: ModuleSpec;
  mockSeed: ModuleSpec;
  /**
   * Present only when the module dir has a valid manifest. The bus is
   * optional at runtime: the messaging MCP tools degrade to
   * MESSAGING_UNAVAILABLE when it is absent.
   */
  agentSend: ModuleSpec | null;
  /** Present only when the stats module dir has a valid manifest. */
  stats: ModuleSpec | null;
}

export async function loadRegistry(): Promise<ModuleRegistry> {
  const [accessCheck, agentAuth, ledgerQuery, orgProject, stats, activityFeed, kpiEval, taskMutate, mockSeed, agentSend] =
    await Promise.all([
      loadModule(MODULE_DIRS.accessCheck),
      loadModule(MODULE_DIRS.agentAuth),
      loadModule(MODULE_DIRS.ledgerQuery),
      loadModule(MODULE_DIRS.orgProject),
      loadModule(MODULE_DIRS.stats),
      loadModule(MODULE_DIRS.activityFeed),
      loadModule(MODULE_DIRS.kpiEval),
      loadModule(MODULE_DIRS.taskMutate),
      loadModule(MODULE_DIRS.mockSeed),
      loadModule(MODULE_DIRS.agentSend),
    ]);

  for (const [name, spec] of [
    ["access-check", accessCheck],
    ["agent-auth", agentAuth],
    ["ledger-query", ledgerQuery],
    ["org-project", orgProject],
    ["activity-feed", activityFeed],
    ["kpi-eval", kpiEval],
    ["task-mutate", taskMutate],
    ["mock-seed", mockSeed],
  ] as const) {
    if (spec === null) {
      throw new Error(`required module ${name} is missing or has no lego.json`);
    }
  }

  return {
    accessCheck: accessCheck as ModuleSpec,
    agentAuth: agentAuth as ModuleSpec,
    ledgerQuery: ledgerQuery as ModuleSpec,
    orgProject: orgProject as ModuleSpec,
    taskMutate: taskMutate as ModuleSpec,
    activityFeed: activityFeed as ModuleSpec,
    kpiEval: kpiEval as ModuleSpec,
    mockSeed: mockSeed as ModuleSpec,
    agentSend,
    stats,
  };
}
