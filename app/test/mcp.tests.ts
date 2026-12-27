/**
 * MCP surface tests. Run: npm run test:mcp
 *
 * 1. Creates a temp ledger, bootstraps a root admin, and mints real tokens
 *    by spawning the agent-auth module exactly as the runtime does: one
 *    JSON request envelope on stdin, one response envelope on stdout.
 * 2. Appends task fixtures directly to the ledger, the way any ledger
 *    writer would.
 * 3. Starts the runtime and speaks MCP over HTTP: initialize, tools/list,
 *    then all four read/write tools and the three messaging tools, the
 *    allowed and the refused paths.
 *
 * The messaging tools run against a fixture agentintercom bus (node:http on
 * a random loopback port, the pattern of modules/agent-send-module/tests/).
 * The degradation paths (module absent, bus env absent) run in-process
 * through fastify's inject(), against a registry with the module removed.
 *
 * Every tool call is verify (agent-auth) → gate (access-check / the
 * messaging matrix) → the work; these tests pin that order from the outside.
 */
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, open, readFile } from "node:fs/promises";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { AddressInfo } from "node:net";
import Fastify from "fastify";
import { registerMcp } from "../src/mcp.js";
import { loadRegistry } from "../src/modules.js";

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

function getOrg(): Promise<any> {
  return fetch(`http://127.0.0.1:${PORT}/api/org`).then((r) => r.json());
}

// -- the fixture agentintercom bus -------------------------------------------
// Speaks the documented envelope: {ok: true, result} with 202 on
// POST /v1/messages. Records every hit so the tests can assert what the
// module put on the wire.

const BUS_TOKEN = "bus-token-mcp-test";
const RECEIPT = {
  messageId: "msg_bus_1", state: "queued",
  acceptedAt: "2026-01-01T00:00:00.000Z",
};
const IN_MESSAGE = {
  id: "msg_in_1", scopeId: "scope_1",
  from: "agt_sender", fromKind: "agent",
  to: "agt_lead_1", toKind: "agent",
  mode: "notify", body: "the sender says hello",
  context: [], state: "reserved",
  createdAt: "2026-01-01T00:00:00.000Z",
};
const RESERVATION = {
  id: "res_1", expiresAt: "2026-01-01T00:01:00.000Z",
  messages: [IN_MESSAGE],
};

interface BusHit { path: string; authorization?: string; body: unknown }
const busRequests: BusHit[] = [];

const busServer = http.createServer((req, res) => {
  let raw = "";
  req.setEncoding("utf8");
  req.on("data", (chunk: string) => { raw += chunk; });
  req.on("end", () => {
    let body: unknown = null;
    try { body = raw ? JSON.parse(raw) : null; } catch { body = null; }
    busRequests.push({
      path: req.url ?? "",
      authorization: req.headers.authorization,
      body,
    });
    const answer = (status: number, payload: unknown) => {
      const bytes = Buffer.from(JSON.stringify(payload), "utf8");
      res.writeHead(status, {
        "content-type": "application/json",
        "content-length": bytes.length,
      });
      res.end(bytes);
    };
    if (req.url === "/v1/messages") return answer(202, { ok: true, result: RECEIPT });
    if (req.url === "/v1/inbox/reserve") return answer(200, { ok: true, result: RESERVATION });
    if ((req.url ?? "").startsWith("/v1/inbox/") && (req.url ?? "").endsWith("/commit")) {
      return answer(200, { ok: true, result: [{ ...IN_MESSAGE, state: "delivered" }] });
    }
    return answer(404, { ok: false, error: { code: "NOT_FOUND", message: `no route ${req.url}` } });
  });
});

function busHits(pathPrefix: string): BusHit[] {
  return busRequests.filter((hit) => hit.path.startsWith(pathPrefix));
}

function busClose(): Promise<void> {
  return new Promise((resolve, reject) => {
    busServer.close((err) => (err === undefined ? resolve() : reject(err)));
  });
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

  const readLedger = async (): Promise<any[]> => {
    const text = await readFile(ledger, "utf8");
    return text.split("\n").filter((line) => line.trim() !== "").map((line) => JSON.parse(line));
  };

  const team = await authCall("register_team", {
    caller_token: rootToken, name: "MCP Test Team", tagline: "Proves the MCP door",
  }, ledger);
  check("register_team ok", team.status === "ok");
  const teamId = team.output?.team_id as string;

  async function addAgent(
    name: string, role: string, team = teamId,
  ): Promise<{ id: string; token: string }> {
    const member = await authCall("add_member", {
      caller_token: rootToken, team_id: team, name, type: "agent", role,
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

  // A second team, for the cross-team messaging refusals.
  const other = await authCall("register_team", {
    caller_token: rootToken, name: "MCP Other Team", tagline: "Cross-team refusals",
  }, ledger);
  check("register_team (other) ok", other.status === "ok");
  const outsider = await addAgent("Mcp Outsider", "worker", other.output?.team_id as string);

  // Bus identities, appended the way deploy tooling writes them: a worker
  // cannot run register_agent, so its identity arrives from outside.
  for (const [memberId, agentId] of [
    [bea.id, "agt_bea"],
    [outsider.id, "agt_outsider"],
  ] as const) {
    await appendEvent(ledger, {
      ts: "2026-01-01T00:00:00.000Z", type: "message.agent_registered",
      member_id: memberId, agentintercom_agent_id: agentId,
    });
  }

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

  // -- 3. start the fixture bus and the runtime -------------------------------
  await new Promise<void>((resolve) => busServer.listen(0, "127.0.0.1", resolve));
  const busUrl = `http://127.0.0.1:${(busServer.address() as AddressInfo).port}`;
  console.log(`fixture bus: ${busUrl}`);

  const runtime = spawn("npx", ["tsx", "src/server.ts"], {
    cwd: path.join(REPO_ROOT, "app"),
    env: {
      ...process.env, PORT: String(PORT), LEDGER_PATH: ledger,
      AGENTINTERCOM_URL: busUrl, AGENTINTERCOM_TOKEN: BUS_TOKEN,
    },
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
    const tools: any[] = list.body?.result?.tools ?? [];
    const names: string[] = tools.map((t) => t.name);
    check("tools/list returns exactly the seven tools", list.status === 200 && JSON.stringify(names.sort()) === JSON.stringify([
      "read_inbox", "read_my_kpis", "read_my_tasks", "read_team_status",
      "register_agent", "report_outcome", "send_message",
    ]), JSON.stringify(names));
    const messaging = tools.filter((t) => ["send_message", "read_inbox", "register_agent"].includes(t.name));
    check("the messaging tools note the agentintercom requirement", messaging.length === 3 && messaging.every((t) => typeof t.description === "string" && t.description.includes("agentintercom")), JSON.stringify(messaging.map((t) => t.description.slice(0, 40))));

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

    // -- messaging: register_agent, read_inbox, send_message ------------------
    // Gate order: verify (the door) → the messaging matrix → the module,
    // which re-verifies and re-checks the matrix inside.
    const regAsWorker = await callTool("register_agent", { agentintercom_agent_id: "agt_worker" }, worker.token);
    check("register_agent as worker is refused (403)", regAsWorker.status === 403, `(status=${regAsWorker.status})`);
    check("register_agent as worker wrote nothing", !(await readLedger()).some((e) => e.type === "message.agent_registered" && e.member_id === worker.id));

    const regAsLead = await callTool("register_agent", { agentintercom_agent_id: "agt_lead_1" }, lead.token);
    check("register_agent as lead is ok", regAsLead.status === 200 && regAsLead.body?.result?.isError === false && regAsLead.body?.result?.structuredContent?.registered === true, JSON.stringify(regAsLead.body).slice(0, 300));
    const registeredEvents = (await readLedger()).filter((e) => e.type === "message.agent_registered");
    check("register_agent appended the mapping event", registeredEvents.some((e) => e.member_id === lead.id && e.agentintercom_agent_id === "agt_lead_1"), JSON.stringify(registeredEvents));

    const inbox = await callTool("read_inbox", {}, lead.token);
    const messages: any[] = inbox.body?.result?.structuredContent?.messages ?? [];
    check("read_inbox after register_agent returns the message", inbox.status === 200 && inbox.body?.result?.isError === false && messages.length === 1 && messages[0]?.id === "msg_in_1", JSON.stringify(inbox.body).slice(0, 300));
    check("read_inbox reserved on the bus with waitMs 0", busHits("/v1/inbox/reserve").length === 1 && JSON.stringify(busHits("/v1/inbox/reserve")[0]?.body) === JSON.stringify({ waitMs: 0 }), JSON.stringify(busHits("/v1/inbox/reserve")));
    check("read_inbox committed the reservation", busHits("/v1/inbox/res_1/commit").length === 1);

    const messageBody = "mcp-secret-handover-body";
    const sent = await callTool("send_message", { to_member_id: bea.id, body: messageBody, subject: "handover" }, worker.token);
    check("send_message same-team is 200 ok with the receipt", sent.status === 200 && sent.body?.result?.isError === false && sent.body?.result?.structuredContent?.message_id === "msg_bus_1" && sent.body?.result?.structuredContent?.delivered === true, JSON.stringify(sent.body).slice(0, 300));
    const wire = busHits("/v1/messages");
    check("send_message hit the bus once, bearer and documented shape", wire.length === 1 && wire[0]?.authorization === `Bearer ${BUS_TOKEN}` && JSON.stringify(wire[0]?.body) === JSON.stringify({ to: "agt_bea", body: messageBody }), JSON.stringify(wire));
    const sentEvents = (await readLedger()).filter((e) => e.type === "message.sent");
    check("send_message appended message.sent with ids and subject", sentEvents.some((e) => e.message_id === "msg_bus_1" && e.from_member_id === worker.id && e.to_member_id === bea.id && e.subject === "handover"), JSON.stringify(sentEvents));
    check("the message body never reaches the ledger", !(await readFile(ledger, "utf8")).includes(messageBody));

    const monSend = await callTool("send_message", { to_member_id: bea.id, body: "coordinate, not write" }, monitor.token);
    check("send_message monitor to own team is ok", monSend.status === 200 && monSend.body?.result?.isError === false, `(status=${monSend.status})`);

    const cross = await callTool("send_message", { to_member_id: outsider.id, body: "hello?" }, worker.token);
    check("send_message cross-team worker is refused (403)", cross.status === 403, `(status=${cross.status})`);
    check("the refused message never hit the bus", busHits("/v1/messages").length === 2, `${busHits("/v1/messages").length} hits`);

    const unknown = await callTool("send_message", { to_member_id: "mem_nope", body: "anyone there?" }, worker.token);
    check("send_message to an unknown member is 200 isError MEMBER_NOT_FOUND", unknown.status === 200 && unknown.body?.result?.isError === true && (unknown.body?.result?.content?.[0]?.text ?? "").startsWith("MEMBER_NOT_FOUND"), JSON.stringify(unknown.body).slice(0, 300));

    // The bus goes down after the happy paths: the tool ran and failed, so
    // the bus answer is data in a 200 tool error, not a protocol error.
    await busClose();
    const down = await callTool("send_message", { to_member_id: bea.id, body: "is anyone listening" }, worker.token);
    check("send_message with the bus down is 200 isError BUS_UNAVAILABLE", down.status === 200 && down.body?.result?.isError === true && (down.body?.result?.content?.[0]?.text ?? "").includes("BUS_UNAVAILABLE"), JSON.stringify(down.body).slice(0, 300));
  } finally {
    runtime.kill("SIGTERM");
    await new Promise<void>((resolve) => {
      runtime.on("close", () => resolve());
      setTimeout(() => { runtime.kill("SIGKILL"); resolve(); }, 2000).unref();
    });
  }

  // -- degradation: module absent, bus env absent -----------------------------
  // In-process fastify + inject, so the registry can be shaped directly and
  // the two causes stay isolated from the spawned runtime above.
  const registry = await loadRegistry();
  check("the agent-send module is in the registry", registry.agentSend !== null);

  const savedUrl = process.env.AGENTINTERCOM_URL;
  const savedToken = process.env.AGENTINTERCOM_TOKEN;
  process.env.AGENTINTERCOM_URL = busUrl;
  process.env.AGENTINTERCOM_TOKEN = BUS_TOKEN;
  try {
    const noModuleApp = Fastify({ logger: false });
    registerMcp(noModuleApp, { registry: { ...registry, agentSend: null }, ledgerPath: ledger });
    await noModuleApp.ready();
    const noModule = await noModuleApp.inject({
      method: "POST", url: "/mcp",
      headers: { authorization: `Bearer ${rootToken}` },
      payload: {
        jsonrpc: "2.0", id: 1, method: "tools/call",
        params: { name: "send_message", arguments: { to_member_id: bea.id, body: "x" } },
      },
    });
    const noModuleBody = noModule.json();
    check("module absent: send_message is 200 isError MESSAGING_UNAVAILABLE", noModule.statusCode === 200 && noModuleBody?.result?.isError === true && (noModuleBody?.result?.content?.[0]?.text ?? "").startsWith("MESSAGING_UNAVAILABLE"), JSON.stringify(noModuleBody).slice(0, 300));
    await noModuleApp.close();

    delete process.env.AGENTINTERCOM_URL;
    delete process.env.AGENTINTERCOM_TOKEN;
    const noEnvApp = Fastify({ logger: false });
    registerMcp(noEnvApp, { registry, ledgerPath: ledger });
    await noEnvApp.ready();
    const noEnv = await noEnvApp.inject({
      method: "POST", url: "/mcp",
      headers: { authorization: `Bearer ${rootToken}` },
      payload: { jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "read_inbox", arguments: {} } },
    });
    const noEnvBody = noEnv.json();
    check("bus env absent: read_inbox is 200 isError MESSAGING_UNAVAILABLE", noEnv.statusCode === 200 && noEnvBody?.result?.isError === true && (noEnvBody?.result?.content?.[0]?.text ?? "").startsWith("MESSAGING_UNAVAILABLE"), JSON.stringify(noEnvBody).slice(0, 300));
    await noEnvApp.close();
  } finally {
    if (savedUrl === undefined) delete process.env.AGENTINTERCOM_URL;
    else process.env.AGENTINTERCOM_URL = savedUrl;
    if (savedToken === undefined) delete process.env.AGENTINTERCOM_TOKEN;
    else process.env.AGENTINTERCOM_TOKEN = savedToken;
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
