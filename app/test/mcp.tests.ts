/**
 * MCP surface tests. Run: npm run test:mcp
 *
 * 1. Creates a temp ledger, bootstraps a root admin, and mints real tokens
 *    by spawning the agent-auth module exactly as the runtime does: one
 *    JSON request envelope on stdin, one response envelope on stdout.
 * 2. Appends task fixtures directly to the ledger, the way any ledger
 *    writer would.
 * 3. Starts the runtime and speaks MCP over HTTP: initialize, tools/list,
 *    then all four tools, the allowed and the refused paths.
 *
 * Every tool call is verify (agent-auth) → gate (access-check) → the work;
 * these tests pin that order from the outside.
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
const PORT = 8277 + Math.floor(Math.random() * 100);
const URL = `http://127.0.0.1:${PORT}/mcp`;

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
    callId: `mcp-test-${op}-${Math.random().toString(36).slice(2, 8)}`,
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

/** One MCP call over HTTP. `auth` is the raw token, or null to send none. */
async function mcp(
  body: Record<string, unknown>,
  auth: string | null,
): Promise<{ status: number; headers: Record<string, string>; body: any }> {
  const headers: Record<string, string> = {
    "content-type": "application/json",
    accept: "application/json",
  };
  if (auth !== null) headers["authorization"] = `Bearer ${auth}`;
  const res = await fetch(URL, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
  });
  const text = await res.text();
  return {
    status: res.status,
    headers: Object.fromEntries(res.headers.entries()),
    body: text.length > 0 ? JSON.parse(text) : null,
  };
}

function callTool(
  name: string,
  args: Record<string, unknown>,
  token: string,
  id: number | string = 1,
) {
  return mcp({ jsonrpc: "2.0", id, method: "tools/call", params: { name, arguments: args } }, token);
}

async function getOrg(): Promise<any> {
  const res = await fetch(`http://127.0.0.1:${PORT}/api/org`);
  return res.json();
}

async function main() {
  // -- 1. temp ledger, root admin, real minted tokens -----------------------
  const tmp = await mkdtemp(path.join(os.tmpdir(), "org-fractal-mcp-"));
  const ledger = path.join(tmp, "ledger.jsonl");
  const rootToken = "root-token-mcp-test";
  await appendEvent(ledger, {
    ts: "2026-01-01T00:00:00.000Z",
    type: "root.bootstrap",
    admin_id: "root",
    credential_id: "cred_root",
    token_hash: createHash("sha256").update(rootToken).digest("hex"),
  });
  console.log(`ledger: ${ledger}`);

  const team = await authCall("register_team", {
    caller_token: rootToken, name: "MCP Test Team", tagline: "Proves the MCP door",
  }, ledger);
  check("register_team ok", team.status === "ok");
  const teamId = team.output?.team_id as string;

  async function addAgent(name: string, role: string): Promise<{ id: string; token: string }> {
    const member = await authCall("add_member", {
      caller_token: rootToken, team_id: teamId, name, type: "agent", role,
    }, ledger);
    check(`add_member ${name} (${role}) ok`, member.status === "ok");
    const id = member.output?.member_id as string;
    const cred = await authCall("issue_credential", {
      caller_token: rootToken, member_id: id,
    }, ledger);
    check(`issue_credential ${name} ok`, cred.status === "ok");
    return { id, token: cred.output?.token as string };
  }

  const worker = await addAgent("Mcp Worker", "worker");
  const bea = await addAgent("Mcp Bea", "worker");
  const lead = await addAgent("Mcp Lead", "lead");
  const monitor = await addAgent("Mcp Monitor", "monitor");

  // -- 2. task fixtures, appended directly ----------------------------------
  for (const [id, owner, title] of [
    ["task_w1", worker.id, "Worker task one"],
    ["task_w2", worker.id, "Worker task two"],
    ["task_b1", bea.id, "Bea task"],
    ["task_l1", lead.id, "Lead task"],
  ] as const) {
    await appendEvent(ledger, {
      ts: "2026-01-01T09:00:00.000Z", type: "task.assigned",
      task_id: id, member_id: owner, title, priority: "medium",
    });
  }

  // -- 3. start the runtime --------------------------------------------------
  const runtime = spawn("npx", ["tsx", "src/server.ts"], {
    cwd: path.join(REPO_ROOT, "app"),
    env: { ...process.env, PORT: String(PORT), LEDGER_PATH: ledger },
    stdio: ["ignore", "pipe", "pipe"],
  });
  runtime.stdout.setEncoding("utf8");
  runtime.stdout.on("data", (c: string) => process.stdout.write(`[runtime] ${c}`));
  runtime.stderr.setEncoding("utf8");
  runtime.stderr.on("data", (c: string) => process.stderr.write(`[runtime] ${c}`));

  try {
    let up = false;
    for (let i = 0; i < 150 && !up; i++) {
      await new Promise((r) => setTimeout(r, 100));
      up = await fetch(`http://127.0.0.1:${PORT}/api/health`).then((r) => r.ok).catch(() => false);
    }
    check("runtime came up", up, `(port ${PORT})`);

    // -- initialize ----------------------------------------------------------
    const init = await mcp({
      jsonrpc: "2.0", id: 1, method: "initialize",
      params: { protocolVersion: "2024-11-05", capabilities: {} },
    }, rootToken);
    check("initialize is 200 with protocolVersion", init.status === 200 && typeof init.body?.result?.protocolVersion === "string", JSON.stringify(init.body).slice(0, 200));

    // -- tools/list ----------------------------------------------------------
    const list = await mcp({ jsonrpc: "2.0", id: 2, method: "tools/list" }, rootToken);
    const names: string[] = (list.body?.result?.tools ?? []).map((t: any) => t.name);
    check("tools/list returns exactly the four tools", list.status === 200 && JSON.stringify(names.sort()) === JSON.stringify(["read_my_kpis", "read_my_tasks", "read_team_status", "report_outcome"]), JSON.stringify(names));

    // -- read_my_tasks: only own tasks ----------------------------------------
    const mine = await callTool("read_my_tasks", {}, worker.token);
    const myTasks = mine.body?.result?.structuredContent?.tasks ?? [];
    check("read_my_tasks is 200 ok", mine.status === 200 && mine.body?.result?.isError === false);
    check("read_my_tasks returns only own tasks", myTasks.length === 2 && myTasks.every((t: any) => ["task_w1", "task_w2"].includes(t.id)), JSON.stringify(myTasks.map((t: any) => t.id)));

    // -- read_my_kpis: the default KPI set, computed by kpi-eval --------------
    const kpis = await callTool("read_my_kpis", {}, worker.token);
    const k = kpis.body?.result?.structuredContent ?? {};
    const rows: any[] = Array.isArray(k.results) ? k.results : [];
    check("read_my_kpis is 200 ok with three result rows", kpis.status === 200 && kpis.body?.result?.isError === false && rows.length === 3, JSON.stringify(k).slice(0, 300));
    check("read_my_kpis rows are the default KPI set", JSON.stringify(rows.map((r: any) => r.kpi_id).sort()) === JSON.stringify(["kpi_avg_progress", "kpi_blocked", "kpi_daily_completion"]), JSON.stringify(rows.map((r: any) => r.kpi_id)));
    const dailyBefore = rows.find((r: any) => r.kpi_id === "kpi_daily_completion");
    check("read_my_kpis daily_completion_ratio is 0 and unmet before any done", dailyBefore?.value === 0 && dailyBefore?.met === false, JSON.stringify(dailyBefore));

    // -- report_outcome: own task works and shows in /api/org -----------------
    const report = await callTool("report_outcome", { task_id: "task_w1", status: "done" }, worker.token);
    check("report_outcome on own task is ok at progress_effective 100", report.status === 200 && report.body?.result?.isError === false && report.body?.result?.structuredContent?.progress_effective === 100, JSON.stringify(report.body).slice(0, 300));
    const org = await getOrg();
    const w = (org.teams ?? []).flatMap((t: any) => t.members ?? []).find((m: any) => m.id === worker.id);
    const w1 = (w?.tasks ?? []).find((t: any) => t.id === "task_w1");
    check("reported task is done in /api/org", w1?.status === "done" && w1?.progress === 100, JSON.stringify(w1));

    // -- read_my_kpis: a member with every own task done today is met ---------
    // daily_completion_ratio is dailyDone / dailyGoal, so the worker's second
    // task must be done too before the 1.0 target shows met: true.
    const reportTwo = await callTool("report_outcome", { task_id: "task_w2", status: "done" }, worker.token);
    check("report_outcome on the second own task is ok", reportTwo.status === 200 && reportTwo.body?.result?.isError === false, JSON.stringify(reportTwo.body).slice(0, 300));
    const kpisAfter = await callTool("read_my_kpis", {}, worker.token);
    const rowsAfter: any[] = kpisAfter.body?.result?.structuredContent?.results ?? [];
    const dailyAfter = rowsAfter.find((r: any) => r.kpi_id === "kpi_daily_completion");
    check("read_my_kpis daily_completion_ratio is 1 and met with a done task today", dailyAfter?.value === 1 && dailyAfter?.met === true, JSON.stringify(dailyAfter));

    // -- report_outcome: another member's task is FORBIDDEN -------------------
    const forbidden = await callTool("report_outcome", { task_id: "task_b1", status: "done" }, worker.token);
    check("report_outcome on another member's task is 403", forbidden.status === 403, `(status=${forbidden.status} body=${JSON.stringify(forbidden.body)})`);

    // -- read_team_status ------------------------------------------------------
    const asWorker = await callTool("read_team_status", {}, worker.token);
    check("read_team_status as worker is refused (403)", asWorker.status === 403);
    const asLead = await callTool("read_team_status", {}, lead.token);
    check("read_team_status as lead succeeds", asLead.status === 200 && Array.isArray(asLead.body?.result?.structuredContent?.teams), `(status=${asLead.status})`);
    const asMonitor = await callTool("read_team_status", {}, monitor.token);
    check("read_team_status as monitor succeeds", asMonitor.status === 200 && Array.isArray(asMonitor.body?.result?.structuredContent?.teams));

    // -- auth at the door ------------------------------------------------------
    const noAuth = await mcp({ jsonrpc: "2.0", id: 3, method: "tools/list" }, null);
    check("missing Authorization header is 401", noAuth.status === 401);
    const badHeader = await mcp({ jsonrpc: "2.0", id: 4, method: "tools/list" }, "tok extra");
    check("malformed Authorization header is 401", badHeader.status === 401, `(status=${badHeader.status})`);
    const garbage = await callTool("read_my_tasks", {}, "garbage-token");
    check("garbage token is 401", garbage.status === 401, `(status=${garbage.status})`);
  } finally {
    runtime.kill("SIGTERM");
    await new Promise<void>((resolve) => {
      runtime.on("close", () => resolve());
      setTimeout(() => { runtime.kill("SIGKILL"); resolve(); }, 2000).unref();
    });
  }

  if (process.exitCode === 1) {
    console.error("mcp tests FAILED");
    process.exit(1);
  }
  console.log("mcp tests PASSED");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
