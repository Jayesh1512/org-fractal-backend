/**
 * End-to-end smoke test. Run: npm run smoke
 *
 * 1. Creates a temp ledger and bootstraps a root admin token, the way deploy
 *    tooling would (one root.bootstrap line, see agent-auth's own tests).
 * 2. Registers a team "Smoke Team" with one agent member by spawning the
 *    agent-auth module exactly like its own tests do: one JSON request
 *    envelope on stdin, one response envelope on stdout.
 * 3. Appends two task.assigned events to the ledger directly, the way any
 *    ledger writer would, so the read path is tested independently of the
 *    write path.
 * 4. Starts the runtime on a scratch port and calls /api/health, /api/org and
 *    /api/stats, then POST /api/tasks (task-mutate assign_task through the
 *    runtime) and PATCH /api/tasks/:id (update_status through the runtime).
 * 5. Asserts the org contains the team, the member, the right task counts,
 *    that the module-assigned task is done with dailyDone 1, then kills the
 *    runtime.
 * 6. Calls the new read endpoints: GET /api/activity (feed over the seeded
 *    events, and the limit=1 case) and POST /api/kpis (one result row, and
 *    an unknown metric as 400).
 */
import { spawn } from "node:child_process";
import { mkdtemp, open } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const REPO_ROOT = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const AUTH_DIR = path.join(REPO_ROOT, "modules", "agent-auth-lego-module");
const AUTH_ID = "orgmap.agent-auth";
const TASK_DIR = path.join(REPO_ROOT, "modules", "task-mutate-module");
const TASK_ID = "orgmap.task-mutate";
const PORT = 8177 + Math.floor(Math.random() * 100);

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
    callId: `smoke-${op}-${Math.random().toString(36).slice(2, 8)}`,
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

/** One contract invocation of the agent-auth module, as its tests do it. */
function authCall(op: string, payload: Record<string, unknown>, ledger: string) {
  return moduleCall(AUTH_DIR, AUTH_ID, op, payload, ledger);
}

async function appendEvent(ledger: string, event: Record<string, unknown>) {
  const handle = await open(ledger, "a");
  await handle.write(JSON.stringify(event) + "\n");
  await handle.close();
}

function startRuntime(ledger: string) {
  const child = spawn("node", [path.join(REPO_ROOT, "app", "dist", "server.js")], {
    cwd: path.join(REPO_ROOT, "app"),
    env: { ...process.env, PORT: String(PORT), LEDGER_PATH: ledger },
    stdio: ["ignore", "pipe", "pipe"],
  });
  child.stdout.setEncoding("utf8");
  child.stdout.on("data", (c: string) => process.stdout.write(`[runtime] ${c}`));
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (c: string) => process.stderr.write(`[runtime] ${c}`));
  return child;
}

async function get(endpoint: string): Promise<{ status: number; body: any }> {
  const res = await fetch(`http://127.0.0.1:${PORT}${endpoint}`);
  return { status: res.status, body: await res.json() };
}

async function send(
  method: "POST" | "PATCH",
  endpoint: string,
  payload: Record<string, unknown>,
): Promise<{ status: number; body: any }> {
  const res = await fetch(`http://127.0.0.1:${PORT}${endpoint}`, {
    method,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
  return { status: res.status, body: await res.json() };
}

async function main() {
  // -- 1. temp ledger with a root admin ------------------------------------
  const tmp = await mkdtemp(path.join(os.tmpdir(), "org-fractal-smoke-"));
  const ledger = path.join(tmp, "ledger.jsonl");
  const rootToken = "root-token-smoke";
  await appendEvent(ledger, {
    ts: "2026-01-01T00:00:00.000Z",
    type: "root.bootstrap",
    admin_id: "root",
    credential_id: "cred_root",
    token_hash: (await import("node:crypto")).createHash("sha256").update(rootToken).digest("hex"),
  });
  console.log(`ledger: ${ledger}`);

  // -- 2. team + agent member via the agent-auth module ---------------------
  const team = await authCall("register_team", {
    caller_token: rootToken, name: "Smoke Team", tagline: "Proves the runtime",
  }, ledger);
  check("register_team ok", team.status === "ok", `(status=${team.status})`);
  const teamId = (team.output as any).team_id;

  const member = await authCall("add_member", {
    caller_token: rootToken, team_id: teamId, name: "Smoke Agent", type: "agent", role: "worker",
  }, ledger);
  check("add_member ok", member.status === "ok", `(status=${member.status})`);
  const memberId = (member.output as any).member_id;

  // -- 3. two tasks, appended directly: the read path must not depend on
  // --    the write path. The third task below goes through task-mutate.
  await appendEvent(ledger, {
    ts: new Date().toISOString(), type: "task.assigned", task_id: "task_smoke_1",
    member_id: memberId, title: "First smoke task", priority: "high",
  });
  await appendEvent(ledger, {
    ts: new Date().toISOString(), type: "task.assigned", task_id: "task_smoke_2",
    member_id: memberId, title: "Second smoke task", priority: "low",
  });

  // -- 4. start the runtime --------------------------------------------------
  const runtime = startRuntime(ledger);
  try {
    let up = false;
    for (let i = 0; i < 100 && !up; i++) {
      await new Promise((r) => setTimeout(r, 100));
      up = await fetch(`http://127.0.0.1:${PORT}/api/health`).then((r) => r.ok).catch(() => false);
    }
    check("runtime came up", up, `(port ${PORT})`);

    const health = await get("/api/health");
    check("GET /api/health is 200 {ok:true}", health.status === 200 && health.body.ok === true, JSON.stringify(health.body));

    const org = await get("/api/org");
    check("GET /api/org is 200", org.status === 200);
    const teams = org.body?.teams ?? [];
    const smokeTeam = teams.find((t: any) => t.name === "Smoke Team");
    check("/api/org contains team 'Smoke Team'", smokeTeam !== undefined, JSON.stringify(org.body).slice(0, 200));
    const agents = smokeTeam?.members ?? [];
    const smokeAgent = agents.find((m: any) => m.id === memberId);
    check("/api/org contains the agent member", smokeAgent !== undefined);
    check("member has the right task count", smokeAgent?.tasks?.length === 2, `(${smokeAgent?.tasks?.length} tasks)`);
    check("member dailyGoal equals the task count", smokeAgent?.dailyGoal === 2, `(dailyGoal=${smokeAgent?.dailyGoal})`);
    check("member dailyDone is 0 (no task done)", smokeAgent?.dailyDone === 0, `(dailyDone=${smokeAgent?.dailyDone})`);
    check("member type is agent", smokeAgent?.type === "agent");

    const stats = await get("/api/stats");
    check("GET /api/stats is 200", stats.status === 200, JSON.stringify(stats.body).slice(0, 200));
    check("stats count 1 team", stats.body?.totalTeams === 1, `(totalTeams=${stats.body?.totalTeams})`);
    check("stats count 1 agent", stats.body?.agents === 1, `(agents=${stats.body?.agents})`);
    check("stats count 2 tasks", stats.body?.totalTasks === 2, `(totalTasks=${stats.body?.totalTasks})`);
    check("stats running 0 doneToday 0", stats.body?.running === 0 && stats.body?.doneToday === 0);

    // -- 5. the write path: POST and PATCH run task-mutate --------------------
    const created = await send("POST", "/api/tasks", {
      caller_token: rootToken, member_id: memberId,
      title: "Module-assigned task", priority: "high",
    });
    check("POST /api/tasks is 200 with a task_id", created.status === 200 && typeof created.body?.task_id === "string", JSON.stringify(created.body).slice(0, 200));
    const taskId = created.body?.task_id as string;

    const patched = await send("PATCH", `/api/tasks/${taskId}`, {
      caller_token: rootToken, status: "done",
    });
    check("PATCH /api/tasks/:id is 200, done at progress_effective 100", patched.status === 200 && patched.body?.status === "done" && patched.body?.progress_effective === 100, JSON.stringify(patched.body).slice(0, 200));

    const denied = await send("PATCH", `/api/tasks/${taskId}`, {
      caller_token: "not-a-token", status: "todo",
    });
    check("PATCH with an unknown token is 401", denied.status === 401, `(status=${denied.status})`);

    const orgAfter = await get("/api/org");
    const memberAfter = (orgAfter.body?.teams ?? [])
      .flatMap((t: any) => t.members ?? [])
      .find((m: any) => m.id === memberId);
    const moduleTask = memberAfter?.tasks?.find((t: any) => t.id === taskId);
    check("PATCHed task is done at progress 100 in the org", moduleTask?.status === "done" && moduleTask?.progress === 100, JSON.stringify(moduleTask));
    check("member dailyDone counts the task done today", memberAfter?.dailyDone === 1, `(dailyDone=${memberAfter?.dailyDone})`);
    check("member dailyGoal is now 3", memberAfter?.dailyGoal === 3, `(dailyGoal=${memberAfter?.dailyGoal})`);

    // -- 6. the activity feed: ledger-query → activity-feed -------------------
    const activity = await get("/api/activity");
    const items = activity.body?.items ?? [];
    check("GET /api/activity is 200 with items", activity.status === 200 && Array.isArray(items), JSON.stringify(activity.body).slice(0, 200));
    check("activity includes the seeded task.assigned events", items.some((i: any) => i.kind === "task.assigned" && typeof i.message === "string" && i.message.includes("First smoke task")), JSON.stringify(items.slice(0, 3)));

    const activityOne = await get("/api/activity?limit=1");
    check("GET /api/activity?limit=1 returns exactly 1 item", activityOne.status === 200 && Array.isArray(activityOne.body?.items) && activityOne.body.items.length === 1, JSON.stringify(activityOne.body).slice(0, 200));

    // -- 7. KPI eval: ledger-query → kpi-eval ---------------------------------
    const kpis = await send("POST", "/api/kpis", {
      kpis: [{ kpi_id: "kpi_done", name: "Done in window", metric: "tasks_done_in_window", target: 1, window_days: 1 }],
      member_id: memberId,
    });
    const row = kpis.body?.results?.[0];
    check("POST /api/kpis is 200 with one result row", kpis.status === 200 && Array.isArray(kpis.body?.results) && kpis.body.results.length === 1, JSON.stringify(kpis.body).slice(0, 200));
    check("POST /api/kpis row counts the task done today as met", row?.value === 1 && row?.met === true, JSON.stringify(row));

    const badKpis = await send("POST", "/api/kpis", {
      kpis: [{ kpi_id: "kpi_bad", name: "Bad metric", metric: "not_a_metric", target: 1, window_days: 1 }],
      member_id: memberId,
    });
    check("POST /api/kpis with an unknown metric is 400", badKpis.status === 400, `(status=${badKpis.status} body=${JSON.stringify(badKpis.body).slice(0, 200)})`);
  } finally {
    // -- 5. kill the runtime -------------------------------------------------
    runtime.kill("SIGTERM");
    await new Promise<void>((resolve) => {
      runtime.on("close", () => resolve());
      setTimeout(() => { runtime.kill("SIGKILL"); resolve(); }, 2000).unref();
    });
  }

  if (process.exitCode === 1) {
    console.error("smoke FAILED");
    process.exit(1);
  }
  console.log("smoke PASSED");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
