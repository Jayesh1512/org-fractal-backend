/**
 * Browser-door tests: the seed endpoint. Run: npm run test:http
 *
 * 1. Creates a temp ledger, bootstraps a root admin, and registers teams
 *    with worker, lead and monitor members, minting real tokens by
 *    spawning the agent-auth module exactly as the runtime does.
 * 2. Starts the runtime and exercises POST /api/seed: 401 without a token,
 *    401 with a garbage token, 403 for a non-admin, 200 seeded for the
 *    admin, 200 ALREADY_SEEDED on the second call.
 * 3. Pins the anonymous read: without REQUIRE_AUTH, GET /api/org is a full,
 *    unauthenticated org.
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
const PORT = 8377 + Math.floor(Math.random() * 100);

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
    caller_token: rootToken, name: "Http Alpha", tagline: "Seed endpoint team",
  }, ledger);
  check("register_team alpha ok", alpha.status === "ok");
  const alphaId = alpha.output?.team_id as string;

  const worker = await authCall("add_member", {
    caller_token: rootToken, team_id: alphaId, name: "Http Worker",
    type: "agent", role: "worker",
  }, ledger);
  check("add_member worker ok", worker.status === "ok");
  const workerId = worker.output?.member_id as string;
  const workerCred = await authCall("issue_credential", {
    caller_token: rootToken, member_id: workerId,
  }, ledger);
  check("issue_credential worker ok", workerCred.status === "ok");
  const workerToken = workerCred.output?.token as string;

  // -- 2. the runtime, REQUIRE_AUTH unset ------------------------------------
  const env: Record<string, string | undefined> = { ...process.env, PORT: String(PORT), LEDGER_PATH: ledger };
  delete env.REQUIRE_AUTH;
  const runtime = spawn("npx", ["tsx", "src/server.ts"], {
    cwd: path.join(REPO_ROOT, "app"),
    env: env as NodeJS.ProcessEnv,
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

    // -- the anonymous read is today's behaviour ----------------------------
    const anon = await fetch(`http://127.0.0.1:${PORT}/api/org`);
    const anonBody = await anon.json();
    check("anonymous /api/org is 200 without REQUIRE_AUTH", anon.status === 200);
    check("anonymous org shows the registered team", (anonBody?.teams ?? []).some((t: any) => t.id === alphaId));

    // -- the seed endpoint ---------------------------------------------------
    async function seed(auth: string | null, body: Record<string, unknown>) {
      const headers: Record<string, string> = { "content-type": "application/json" };
      if (auth !== null) headers["authorization"] = `Bearer ${auth}`;
      const res = await fetch(`http://127.0.0.1:${PORT}/api/seed`, {
        method: "POST", headers, body: JSON.stringify(body),
      });
      return { status: res.status, body: await res.json() };
    }

    const noToken = await seed(null, {});
    check("seed without a token is 401", noToken.status === 401, `(status=${noToken.status})`);
    const garbage = await seed("garbage-token", { caller_token: "garbage-token" });
    check("seed with a garbage token is 401", garbage.status === 401, `(status=${garbage.status})`);
    const asWorker = await seed(workerToken, { caller_token: workerToken });
    check("seed as a worker is 403", asWorker.status === 403, `(status=${asWorker.status} body=${JSON.stringify(asWorker.body)})`);

    const seeded = await seed(rootToken, { caller_token: rootToken });
    check("seed as admin is 200 seeded:true", seeded.status === 200 && seeded.body?.seeded === true, `(status=${seeded.status} body=${JSON.stringify(seeded.body).slice(0, 200)})`);
    check("seed reports the demo dataset counts", seeded.body?.teams === 3 && seeded.body?.members === 13 && seeded.body?.tasks === 53, JSON.stringify(seeded.body));
    check("seed appended events including the marker", typeof seeded.body?.events === "number" && seeded.body.events > 0, `(events=${seeded.body?.events})`);

    const reseeded = await seed(rootToken, { caller_token: rootToken });
    check("second seed is 200 ALREADY_SEEDED, not an error", reseeded.status === 200 && reseeded.body?.seeded === false && reseeded.body?.reason === "ALREADY_SEEDED", `(status=${reseeded.status} body=${JSON.stringify(reseeded.body)})`);

    // -- the seeded ledger shows in the anonymous org ------------------------
    const after = await fetch(`http://127.0.0.1:${PORT}/api/org`);
    const afterBody = await after.json();
    check("the demo teams show in /api/org after the seed", (afterBody?.teams ?? []).length >= 4, `(${afterBody?.teams?.length} teams)`);
  } finally {
    runtime.kill("SIGTERM");
    await new Promise<void>((resolve) => {
      runtime.on("close", () => resolve());
      setTimeout(() => { runtime.kill("SIGKILL"); resolve(); }, 2000).unref();
    });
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
