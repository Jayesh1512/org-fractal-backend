/**
 * The thin Fastify runtime. It composes modules; it has no domain logic.
 */
import cors from "@fastify/cors";
import Fastify from "fastify";
import { AccessChain } from "./access.js";
import { loadConfig } from "./config.js";
import { loadRegistry } from "./modules.js";
import { registerMcp } from "./mcp.js";
import { errorBody, httpStatus, ReadChain } from "./read-chain.js";
import { WriteChain, writeHttpStatus } from "./write-chain.js";

const config = loadConfig();
const registry = await loadRegistry();
const chain = new ReadChain(registry, config.ledgerPath);
const writes = new WriteChain(registry, config.ledgerPath);
const access = new AccessChain(registry, config.ledgerPath);

const app = Fastify({
  logger: true,
  // Read-path payloads are capped by ledger-query's own 20000-fact limit.
  bodyLimit: 1_048_576,
});

await app.register(cors, {
  origin: "http://localhost:5173",
});

// The MCP door for agents, on the same server as the browser API.
// Every tool call is verify (agent-auth) → gate (access-check) → the work.
registerMcp(app, { registry, ledgerPath: config.ledgerPath });

app.get("/api/health", async () => {
  // No module runs here.
  return { ok: true };
});

app.get("/api/org", async (_request, reply) => {
  const result = await chain.getOrg();
  if (result.kind !== "ok") {
    return reply.code(httpStatus(result)).send(errorBody(result));
  }
  return result.output;
});

app.get("/api/stats", async (_request, reply) => {
  const result = await chain.getStats();
  if (result.kind === "unavailable") {
    return reply.code(503).send({
      error: {
        code: "STATS_UNAVAILABLE",
        message:
          "the stats module (modules/stats-module) is not available yet; it is being finished by another agent",
      },
    });
  }
  if (result.kind !== "ok") {
    return reply.code(httpStatus(result)).send(errorBody(result));
  }
  return result.output;
});

app.get("/api/activity", async (request, reply) => {
  // A non-integer limit is refused at the door; in-range work (clamping,
  // the default 20, the cap at 200) is the module's contract, not ours.
  const raw = (request.query as { limit?: string }).limit;
  let limit: number | undefined;
  if (raw !== undefined) {
    limit = Number(raw);
    if (!Number.isInteger(limit) || limit < 0) {
      return reply.code(400).send({
        error: {
          code: "BAD_INPUT",
          message: "limit must be a non-negative integer",
        },
      });
    }
  }
  const result = await chain.getActivity(limit);
  if (result.kind !== "ok") {
    return reply.code(httpStatus(result)).send(errorBody(result));
  }
  return result.output;
});

app.post("/api/kpis", async (request, reply) => {
  // The KPI definitions pass through from the caller; there is no kpi_def
  // storage in the ledger yet. The module owns every check on them, so a
  // bad definition comes back as its BAD_INPUT, mapped to 400.
  const body = (request.body ?? {}) as Record<string, unknown>;
  const result = await chain.getKpis(body);
  if (result.kind !== "ok") {
    return reply.code(httpStatus(result)).send(errorBody(result));
  }
  return result.output;
});

// Admin-only, per the mock-seed contract: verify → access-check (admin) →
// mock-seed op `seed`. The module re-verifies the token inside. Both of its
// ok outcomes are 200; ALREADY_SEEDED is the idempotent answer, not an error.
app.post("/api/seed", async (request, reply) => {
  const body = (request.body ?? {}) as Record<string, unknown>;
  const result = await access.seed(body);
  if (result.kind === "http-error") {
    return reply.code(result.status).send({
      error: { code: result.code, message: result.message },
    });
  }
  return result.value;
});

app.post("/api/tasks", async (request, reply) => {
  // The module re-verifies the token inside; this is the second lock.
  const body = (request.body ?? {}) as Record<string, unknown>;
  const result = await writes.createTask(body);
  if (result.kind !== "ok") {
    return reply.code(writeHttpStatus(result)).send(errorBody(result));
  }
  return result.output;
});

app.patch("/api/tasks/:id", async (request, reply) => {
  const body = (request.body ?? {}) as Record<string, unknown>;
  const { id } = request.params as { id: string };
  const result = await writes.patchTask(id, body);
  if (result.kind !== "ok") {
    return reply.code(writeHttpStatus(result)).send(errorBody(result));
  }
  return result.output;
});

const address = await app.listen({ port: config.port, host: "0.0.0.0" });
app.log.info(`org-fractal runtime listening on ${address}`);
