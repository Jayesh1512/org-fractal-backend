/**
 * Kill-path and crash tests for the module runner. Run: npm run test:runner
 *
 * 1. Timeout: a fixture module that sleeps past its deadline. The runner must
 *    SIGTERM it and return a handled TIMEOUT error, mapped to HTTP 504.
 * 2. Crash: a fixture module that prints garbage and exits 0. The envelope,
 *    not the exit code, is authoritative, so this is a crash, mapped to
 *    HTTP 500. The runner must not hang.
 * 3. Handled error: the real ledger-query module against a corrupt ledger
 *    reports LEDGER_CORRUPT, mapped to HTTP 500.
 */
import { mkdtemp, readFile, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { performance } from "node:perf_hooks";
import { fileURLToPath } from "node:url";
import { errorBody, httpStatus } from "../src/read-chain.js";
import { runModule, type ModuleResult } from "../src/runner.js";

const FIXTURES = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "test", "fixtures");

async function loadFixture(name: string) {
  const dir = path.join(FIXTURES, name);
  const manifest = JSON.parse(await readFile(path.join(dir, "lego.json"), "utf8"));
  return { manifest, dir };
}

function check(label: string, condition: boolean, detail = "") {
  if (!condition) {
    console.error(`FAIL  ${label} ${detail}`);
    process.exitCode = 1;
  } else {
    console.log(`PASS  ${label} ${detail}`);
  }
}

async function main() {
  // -- 1. kill path ---------------------------------------------------------
  const sleep = await loadFixture("sleep-module");
  const started = performance.now();
  const timeout: ModuleResult<unknown> = await runModule(sleep, "run", {}, { deadlineMs: 300 });
  const elapsedMs = Math.round(performance.now() - started);

  check("timeout classified as handled TIMEOUT error", timeout.kind === "handled-error" && timeout.error.code === "TIMEOUT", `(kind=${timeout.kind})`);
  check("timeout maps to HTTP 504", httpStatus(timeout) === 504);
  check("timeout error body is an envelope-shaped error", timeout.kind === "handled-error" && typeof errorBody(timeout).error.code === "string");
  check("child killed near the deadline, long before the module's own 30 s sleep", elapsedMs < 5000, `(${elapsedMs} ms)`);

  // -- 2. crash path --------------------------------------------------------
  const garbage = await loadFixture("garbage-module");
  const crash: ModuleResult<unknown> = await runModule(garbage, "run", {}, { deadlineMs: 5000 });
  check("garbage stdout with exit 0 is a crash", crash.kind === "crash", `(kind=${crash.kind})`);
  check("crash maps to HTTP 500", httpStatus(crash) === 500);
  check("crash names the fixture and carries stderr evidence", crash.kind === "crash" && crash.stderr.includes("not the envelope"));

  // -- 3. handled error from a real module ----------------------------------
  const tmp = await mkdtemp(path.join(os.tmpdir(), "runner-test-"));
  const corruptLedger = path.join(tmp, "ledger.jsonl");
  await writeFile(corruptLedger, '{"type":"team.registered"}\nNOT JSON AT ALL\n', "utf8");
  const modulesRoot = path.join(FIXTURES, "..", "..", "..", "modules");
  const ledgerQuery = {
    manifest: JSON.parse(await readFile(path.join(modulesRoot, "ledger-query-module", "lego.json"), "utf8")),
    dir: path.join(modulesRoot, "ledger-query-module"),
  };
  const corrupt = await runModule<{ facts: unknown[] }>(
    ledgerQuery, "run", { limit: 10 },
    { env: { LEDGER_PATH: corruptLedger } },
  );
  check("corrupt ledger is a handled error, not a crash", corrupt.kind === "handled-error" && corrupt.error.code === "LEDGER_CORRUPT", `(kind=${corrupt.kind})`);
  check("handled error maps to HTTP 500", httpStatus(corrupt) === 500);

  // -- 4. empty ledger is valid ---------------------------------------------
  const empty = path.join(tmp, "empty.jsonl");
  await writeFile(empty, "", "utf8");
  const emptyResult = await runModule<{ facts: unknown[]; last_seq: number }>(
    ledgerQuery, "run", { limit: 10 },
    { env: { LEDGER_PATH: empty } },
  );
  check("empty ledger returns ok with an empty facts array", emptyResult.kind === "ok" && Array.isArray(emptyResult.output.facts) && emptyResult.output.facts.length === 0);

  if (process.exitCode === 1) {
    console.error("runner tests FAILED");
    process.exit(1);
  }
  console.log("runner tests PASSED");
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
