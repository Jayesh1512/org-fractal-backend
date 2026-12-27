/**
 * The thin Fastify runtime. It composes modules; it has no domain logic.
 */
import cors from "@fastify/cors";
import type { FastifyReply, FastifyRequest } from "fastify";
import Fastify from "fastify";
import { AccessChain, bearerToken } from "./access.js";
import { loadConfig } from "./config.js";
import { loadRegistry } from "./modules.js";
import { registerMcp } from "./mcp.js";
import { errorBody, httpStatus, ReadChain } from "./read-chain.js";
import { scopeOrg, type VerifiedIdentity } from "./scope.js";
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
  // Origins allowed to call the API from a browser. Comma-separated list
  // via CORS_ORIGIN; the default keeps local development working.
  origin: (config.corsOrigins.length === 1
    ? config.corsOrigins[0]
    : config.corsOrigins),
});

// The MCP door for agents, on the same server as the browser API.
// Every tool call is verify (agent-auth) → gate (access-check) → the work.
registerMcp(app, { registry, ledgerPath: config.ledgerPath });

/**
 * The browser read door. An optional Bearer token upgrades the read to a
 * scoped one:
 *
 * - No Authorization header at all: with REQUIRE_AUTH unset this is the
 *   anonymous local use of the map — full org, no modules for auth. With
 *   REQUIRE_AUTH=true it is 401.
 * - A Bearer token: verify (agent-auth) → gate (access-check, action read at
 *   the role's breadth) → the read chain, then the payload scoped by
 *   src/scope.ts. A token that does not verify is 401; a gate denial is 403.
 *
 * Returns null when the reply is already sent; otherwise the verified
 * identity, or null inside for an anonymous read.
 */
async function readAccess(
  request: FastifyRequest,
  reply: FastifyReply,
  endpoint: string,
): Promise<{ identity: VerifiedIdentity | null } | null> {
  const token = bearerToken(request);
  if (token === null) {
    if (config.requireAuth) {
      await reply.code(401).send({
        error: {
          code: "UNAUTHENTICATED",
          message:
            "REQUIRE_AUTH is on: the Authorization header must be 'Bearer <token>'",
        },
      });
      return null;
    }
    return { identity: null };
  }
  const verified = await access.verify(token);
  if (verified.kind !== "ok") {
    await reply.code(verified.status).send({
      error: {
        code: verified.status === 401 ? "UNAUTHENTICATED" : "MODULE_CRASH",
        message: verified.message,
      },
    });
    return null;
  }
  const gate = await access.gate(endpoint, verified.identity, "read");
  if (gate.kind === "forbidden") {
    await reply.code(403).send({
      error: { code: "FORBIDDEN", message: gate.message },
    });
    return null;
  }
  return { identity: verified.identity };
}

/**
 * The requested KPI scope, capped by the verified identity: a worker
 * evaluates at own-member scope, a lead at own-team scope, whatever the body
 * asked for; monitor and admin pass through. The allow-or-deny decision was
 * access-check's; this applies the verified identity to the eval scope.
 */
function cappedKpiScope(
  body: Record<string, unknown>,
  identity: VerifiedIdentity,
): Record<string, unknown> {
  switch (identity.role) {
    case "monitor":
    case "admin":
      return body;
    case "lead":
      return identity.team_id === null
        ? { ...body, team_id: undefined, member_id: identity.member_id }
        : { ...body, member_id: undefined, team_id: identity.team_id };
    case "worker":
      return { ...body, team_id: undefined, member_id: identity.member_id };
  }
}

app.get("/api/health", async () => {
  // No module runs here.
  return { ok: true };
});

app.get("/api/org", async (request, reply) => {
  const reader = await readAccess(request, reply, "GET /api/org");
  if (reader === null) return;
  const result = await chain.getOrg();
  if (result.kind !== "ok") {
    return reply.code(httpStatus(result)).send(errorBody(result));
  }
  return reader.identity === null
    ? result.output
    : scopeOrg(result.output, reader.identity);
});

app.get("/api/stats", async (request, reply) => {
  const reader = await readAccess(request, reply, "GET /api/stats");
  if (reader === null) return;
  const org = await chain.getOrg();
  if (org.kind !== "ok") {
    return reply.code(httpStatus(org)).send(errorBody(org));
  }
  // The totals describe the map the caller may see: the scoped Org when a
  // verified identity asked, the full Org otherwise.
  const scoped = reader.identity === null
    ? org.output
    : scopeOrg(org.output, reader.identity);
  const result = await chain.statsFromOrg(scoped);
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
  const reader = await readAccess(request, reply, "GET /api/activity");
  if (reader === null) return;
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
  const reader = await readAccess(request, reply, "POST /api/kpis");
  if (reader === null) return;
  // The KPI definitions pass through from the caller; there is no kpi_def
  // storage in the ledger yet. The module owns every check on them, so a
  // bad definition comes back as its BAD_INPUT, mapped to 400.
  const body = (request.body ?? {}) as Record<string, unknown>;
  const scoped = reader.identity === null ? body : cappedKpiScope(body, reader.identity);
  const result = await chain.getKpis(scoped);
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
