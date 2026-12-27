/**
 * Browser-door tests: the seed endpoint and REQUIRE_AUTH read scoping.
 * Run: npm run test:http
 *
 * 1. Creates a temp ledger, bootstraps a root admin, registers two teams
 *    with worker, lead and monitor members, and mints real tokens by
 *    spawning the agent-auth module exactly as the runtime does.
 * 2. Appends task fixtures directly to the ledger.
 * 3. Starts the runtime with REQUIRE_AUTH=true: no token is 401, a garbage
 *    token is 401, and a verified role scopes the read — worker sees own
 *    tasks only (other members as bare blocks), lead sees own team only,
 *    monitor sees all. Stats, activity and KPIs follow the same gate.
 * 4. Exercises POST /api/seed: 401 without a token, 403 for a non-admin,
 *    200 seeded for the admin, 200 ALREADY_SEEDED on the second call.
 * 5. Starts a second runtime, same ledger, REQUIRE_AUTH unset: the
 *    anonymous read still sees the full org.
 */
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, open } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const AUTH_DIR = path.join(REPO_ROOT, "modules", "agent-auth-lego-module");
const AUTH_ID = "orgmap.agent-auth";
const PORT_A = 8377 + Math.floor(Math.random() * 100);
const PORT_B = 8477 + Math.floor(Math.random() * 100);

function check(label: string, condition: boolean, detail = "") {
  if (!condition) {
    console.error(`FAIL  ${label} ${detail}`);
    process.exitCode = 1;
  } else {
    console.log(`PASS  ${label} ${detail}`);
  }
}

/** One contract invocation of a lego module, as the runtime does it. */
function moduleCall(
  dir: string,
  moduleId: string,
  op: string,
  payload: Record<string, unknown>,
  ledger: string,
): Promise<Record<string, unknown>> {
  const request = {
    contract: "1.0",
    callId: `http-test-${op}-${Math.random().toString(36).slice(2, 8)}`,
    moduleId,
    op,
    input: payload,
    context: { cwd: dir, env: { LEDGER_PATH: ledger } },
  };
  return new Promise((resolve, reject) => {
    const child = spawn("python3", [path.join(dir, "src", "main.py")], {
      cwd: dir,
      stdio: ["pipe", "pipe", "pipe"],
      env: { LEDGER_PATH: ledger },
    });
    let out = "";
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (c: string) => { out += c; });
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (c: string) => process.stderr.write(`[${moduleId}] ${c}`));
    child.on("close", () => {
      try {
        resolve(JSON.parse(out) as Record<string, unknown>);
      } catch (err) {
        reject(new Error(`${moduleId} ${op}: no envelope: ${out.slice(0, 200)}`));
      }
    });
    child.on("error", reject);
    child.stdin.end(JSON.stringify(request), "utf8");
  });
}

function authCall(op: string, payload: Record<string, unknown>, ledger: string) {
  return moduleCall(AUTH_DIR, AUTH_ID, op, payload, ledger) as Promise<{
    status: string;
    output?: Record<string, unknown>;
  }>;
}

async function appendEvent(ledger: string, event: Record<string, unknown>) {
  const handle = await open(ledger, "a");
  await handle.write(JSON.stringify(event) + "\n");
  await handle.close();
}

function startRuntime(port: number, ledger: string, requireAuth: boolean) {
  const env: Record<string, string | undefined> = { ...process.env, PORT: String(port), LEDGER_PATH: ledger };
  if (requireAuth) env.REQUIRE_AUTH = "true";
  else delete env.REQUIRE_AUTH;
  const child = spawn("npx", ["tsx", "src/server.ts"], {
    cwd: path.join(REPO_ROOT, "app"),
    env: env as NodeJS.ProcessEnv,
    stdio: ["ignore", "pipe", "pipe"],
  });
  child.stdout.setEncoding("utf8");
  child.stdout.on("data", (c: string) => process.stdout.write(`[runtime:${port}] ${c}`));
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (c: string) => process.stderr.write(`[runtime:${port}] ${c}`));
  return child;
}

async function waitUp(port: number): Promise<boolean> {
  let up = false;
  for (let i = 0; i < 150 && !up; i++) {
    await new Promise((r) => setTimeout(r, 100));
    up = await fetch(`http://127.0.0.1:${port}/api/health`).then((r) => r.ok).catch(() => false);
  }
  return up;
}

async function killRuntime(child: ReturnType<typeof spawn>) {
  child.kill("SIGTERM");
  await new Promise<void>((resolve) => {
    child.on("close", () => resolve());
    setTimeout(() => { child.kill("SIGKILL"); resolve(); }, 2000).unref();
  });
}

/** One HTTP call to the browser API. `auth` is the raw token or null. */
async function call(
  port: number,
  method: "GET" | "POST",
  endpoint: string,
  auth: string | null,
  body?: Record<string, unknown>,
): Promise<{ status: number; body: any }> {
  const headers: Record<string, string> = { "content-type": "application/json" };
  if (auth !== null) headers["authorization"] = `Bearer ${auth}`;
  const res = await fetch(`http://127.0.0.1:${port}${endpoint}`, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await res.text();
  return { status: res.status, body: text.length > 0 ? JSON.parse(text) : null };
}

function memberIn(org: any, id: string): any {
  return (org?.teams ?? []).flatMap((t: any) => t.members ?? []).find((m: any) => m.id === id);
}

async function main() {
  // -- 1. temp ledger, root admin, two teams with real tokens ---------------
  const tmp = await mkdtemp(path.join(os.tmpdir(), "org-fractal-http-"));
  const ledger = path.join(tmp, "ledger.jsonl");
  const rootToken = "root-token-http-test";
  await appendEvent(ledger, {
    ts: "2026-01-01T00:00:00.000Z",
    type: "root.bootstrap",
    admin_id: "root",
    credential_id: "cred_root",
    token_hash: createHash("sha256").update(rootToken).digest("hex"),
  });
  console.log(`ledger: ${ledger}`);

  const alpha = await authCall("register_team", {
    caller_token: rootToken, name: "Http Alpha", tagline: "Scoped reads, team one",
  }, ledger);
  check("register_team alpha ok", alpha.status === "ok");
  const alphaId = alpha.output?.team_id as string;

  const beta = await authCall("register_team", {
    caller_token: rootToken, name: "Http Beta", tagline: "Scoped reads, team two",
  }, ledger);
  check("register_team beta ok", beta.status === "ok");
  const betaId = beta.output?.team_id as string;

  async function addAgent(teamId: string, name: string, role: string): Promise<{ id: string; token: string }> {
    const member = await authCall("add_member", {
      caller_token: rootToken, team_id: teamId, name, type: "agent", role,
    }, ledger);
    check(`add_member ${name} (${role}) ok`, member.status === "ok");
    const id = member.output?.member_id as string;
    const cred = await authCall("issue_credential", { caller_token: rootToken, member_id: id }, ledger);
    check(`issue_credential ${name} ok`, cred.status === "ok");
    return { id, token: cred.output?.token as string };
  }

  const worker = await addAgent(alphaId, "Http Worker", "worker");
  const bea = await addAgent(alphaId, "Http Bea", "worker");
  const lead = await addAgent(alphaId, "Http Lead", "lead");
  const monitor = await addAgent(alphaId, "Http Monitor", "monitor");
  const betaWorker = await addAgent(betaId, "Http Beta Worker", "worker");

  // -- 2. task fixtures, appended directly ----------------------------------
  const now = new Date().toISOString();
  for (const [id, owner, title] of [
    ["task_w1", worker.id, "Worker task one"],
    ["task_w2", worker.id, "Worker task two"],
    ["task_b1", bea.id, "Bea task"],
    ["task_l1", lead.id, "Lead task"],
    ["task_x1", betaWorker.id, "Beta task"],
  ] as const) {
    await appendEvent(ledger, {
      ts: now, type: "task.assigned", task_id: id, member_id: owner,
      title, priority: "medium",
    });
  }
  // The worker's first task is done today; the KPI cap test below reads it.
  await appendEvent(ledger, {
    ts: now, type: "task.status_changed", task_id: "task_w1",
    status: "done", changed_by: worker.id,
  });

  // -- 3. runtime A: REQUIRE_AUTH=true --------------------------------------
  const runtimeA = startRuntime(PORT_A, ledger, true);
  try {
    check("runtime A came up (REQUIRE_AUTH=true)", await waitUp(PORT_A), `(port ${PORT_A})`);

    // -- auth at the door ---------------------------------------------------
    const noToken = await call(PORT_A, "GET", "/api/org", null);
    check("REQUIRE_AUTH: no token on /api/org is 401", noToken.status === 401, `(status=${noToken.status})`);
    const garbage = await call(PORT_A, "GET", "/api/org", "garbage-token");
    check("REQUIRE_AUTH: garbage token is 401", garbage.status === 401, `(status=${garbage.status})`);
    const noTokenStats = await call(PORT_A, "GET", "/api/stats", null);
    check("REQUIRE_AUTH: no token on /api/stats is 401", noTokenStats.status === 401);
    const noTokenSeed = await call(PORT_A, "POST", "/api/seed", null, {});
    check("seed without a token is 401", noTokenSeed.status === 401, `(status=${noTokenSeed.status})`);
    const garbageSeed = await call(PORT_A, "POST", "/api/seed", "garbage-token", { caller_token: "garbage-token" });
    check("seed with a garbage token is 401", garbageSeed.status === 401, `(status=${garbageSeed.status})`);

    // -- worker: own member with tasks, everyone else a bare block ----------
    const workerOrg = await call(PORT_A, "GET", "/api/org", worker.token);
    check("worker /api/org is 200", workerOrg.status === 200, JSON.stringify(workerOrg.body).slice(0, 200));
    check("worker sees both teams as blocks", (workerOrg.body?.teams ?? []).length === 2, `(${workerOrg.body?.teams?.length} teams)`);
    const own = memberIn(workerOrg.body, worker.id);
    check("worker sees own tasks only", own?.tasks?.length === 2 && own.tasks.every((t: any) => ["task_w1", "task_w2"].includes(t.id)), JSON.stringify(own?.tasks?.map((t: any) => t.id)));
    check("worker's own dailyDone counts the done task", own?.dailyDone === 1, `(dailyDone=${own?.dailyDone})`);
    const beaBlock = memberIn(workerOrg.body, bea.id);
    check("another member on the same team is a bare block: no tasks", beaBlock !== undefined && beaBlock.tasks.length === 0);
    check("a bare block has no focus and no daily counts", beaBlock?.currentFocus === "" && beaBlock?.dailyGoal === 0 && beaBlock?.dailyDone === 0);
    check("a bare block keeps its name", beaBlock?.name === "Http Bea");
    const betaBlock = memberIn(workerOrg.body, betaWorker.id);
    check("a member of another team is a bare block too", betaBlock !== undefined && betaBlock.tasks.length === 0);

    // -- lead: own team only -------------------------------------------------
    const leadOrg = await call(PORT_A, "GET", "/api/org", lead.token);
    check("lead /api/org is 200", leadOrg.status === 200);
    check("lead sees exactly one team", (leadOrg.body?.teams ?? []).length === 1 && leadOrg.body.teams[0]?.id === alphaId, `(${leadOrg.body?.teams?.length} teams)`);
    check("lead sees the full own team, tasks included", memberIn(leadOrg.body, bea.id)?.tasks?.length === 1 && memberIn(leadOrg.body, worker.id)?.tasks?.length === 2);

    // -- monitor: everything -------------------------------------------------
    const monitorOrg = await call(PORT_A, "GET", "/api/org", monitor.token);
    check("monitor /api/org is 200 with both teams", monitorOrg.status === 200 && (monitorOrg.body?.teams ?? []).length === 2);
    check("monitor sees task details across teams", memberIn(monitorOrg.body, betaWorker.id)?.tasks?.length === 1 && memberIn(monitorOrg.body, worker.id)?.tasks?.length === 2);

    // -- stats over the scoped org -------------------------------------------
    const workerStats = await call(PORT_A, "GET", "/api/stats", worker.token);
    check("worker /api/stats is 200 with own task count only", workerStats.status === 200 && workerStats.body?.totalTasks === 2, JSON.stringify(workerStats.body).slice(0, 200));
    const monitorStats = await call(PORT_A, "GET", "/api/stats", monitor.token);
    check("monitor /api/stats counts all five fixture tasks", monitorStats.status === 200 && monitorStats.body?.totalTasks === 5, `(totalTasks=${monitorStats.body?.totalTasks})`);

    // -- activity is gated ----------------------------------------------------
    const workerActivity = await call(PORT_A, "GET", "/api/activity", worker.token);
    check("worker /api/activity is 200 with items", workerActivity.status === 200 && Array.isArray(workerActivity.body?.items) && workerActivity.body.items.length > 0, `(items=${workerActivity.body?.items?.length})`);

    // -- kpis: the verified identity caps the requested scope -----------------
    const kpiBody = {
      kpis: [{ kpi_id: "kpi_done", name: "Done in window", metric: "tasks_done_in_window", target: 1, window_days: 1 }],
      member_id: bea.id,
    };
    const workerKpis = await call(PORT_A, "POST", "/api/kpis", worker.token, kpiBody);
    const workerRow = workerKpis.body?.results?.[0];
    check("worker /api/kpis asking for bea's scope is capped to own (1 done)", workerKpis.status === 200 && workerRow?.value === 1, JSON.stringify(workerRow));
    const monitorKpis = await call(PORT_A, "POST", "/api/kpis", monitor.token, kpiBody);
    const monitorRow = monitorKpis.body?.results?.[0];
    check("monitor /api/kpis reads bea's real scope (0 done)", monitorKpis.status === 200 && monitorRow?.value === 0, JSON.stringify(monitorRow));

    // -- the seed endpoint -----------------------------------------------------
    const forbiddenSeed = await call(PORT_A, "POST", "/api/seed", worker.token, { caller_token: worker.token });
    check("seed as a worker is 403", forbiddenSeed.status === 403, `(status=${forbiddenSeed.status} body=${JSON.stringify(forbiddenSeed.body)})`);
    const leadSeed = await call(PORT_A, "POST", "/api/seed", lead.token, { caller_token: lead.token });
    check("seed as a lead is 403", leadSeed.status === 403, `(status=${leadSeed.status})`);

    const seeded = await call(PORT_A, "POST", "/api/seed", rootToken, { caller_token: rootToken });
    check("seed as admin is 200 seeded:true", seeded.status === 200 && seeded.body?.seeded === true, `(status=${seeded.status} body=${JSON.stringify(seeded.body).slice(0, 200)})`);
    check("seed reports the demo dataset counts", seeded.body?.teams === 3 && seeded.body?.members === 13 && seeded.body?.tasks === 53, JSON.stringify(seeded.body));
    check("seed appended events including the marker", typeof seeded.body?.events === "number" && seeded.body.events > 0, `(events=${seeded.body?.events})`);

    const reseeded = await call(PORT_A, "POST", "/api/seed", rootToken, { caller_token: rootToken });
    check("second seed is 200 ALREADY_SEEDED, not an error", reseeded.status === 200 && reseeded.body?.seeded === false && reseeded.body?.reason === "ALREADY_SEEDED", `(status=${reseeded.status} body=${JSON.stringify(reseeded.body)})`);
  } finally {
    await killRuntime(runtimeA);
  }

  // -- 4. runtime B: REQUIRE_AUTH unset, same ledger --------------------------
  const runtimeB = startRuntime(PORT_B, ledger, false);
  try {
    check("runtime B came up (REQUIRE_AUTH unset)", await waitUp(PORT_B), `(port ${PORT_B})`);
    const anon = await call(PORT_B, "GET", "/api/org", null);
    check("anonymous /api/org is 200 without REQUIRE_AUTH", anon.status === 200, `(status=${anon.status})`);
    check("anonymous org has all five teams (2 fixture + 3 demo)", (anon.body?.teams ?? []).length === 5, `(${anon.body?.teams?.length} teams)`);
    const withTasks = (anon.body?.teams ?? []).flatMap((t: any) => t.members ?? []).find((m: any) => (m.tasks ?? []).length > 0);
    check("anonymous org shows full task details", withTasks !== undefined && withTasks.tasks.length > 0);
    const anonStats = await call(PORT_B, "GET", "/api/stats", null);
    check("anonymous /api/stats is 200", anonStats.status === 200);
  } finally {
    await killRuntime(runtimeB);
  }

  if (process.exitCode === 1) {
    console.error("http tests FAILED");
    process.exit(1);
  }
  console.log("http tests PASSED");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
