/**
 * The thin Fastify runtime. It composes modules; it has no domain logic.
 */
import cors from "@fastify/cors";
import Fastify from "fastify";
import { loadConfig } from "./config.js";
import { loadRegistry } from "./modules.js";
import { errorBody, httpStatus, ReadChain } from "./read-chain.js";

const config = loadConfig();
const registry = await loadRegistry();
const chain = new ReadChain(registry, config.ledgerPath);

const app = Fastify({
  logger: true,
  // Read-path payloads are capped by ledger-query's own 20000-fact limit.
  bodyLimit: 1_048_576,
});

await app.register(cors, {
  origin: "http://localhost:5173",
});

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

const address = await app.listen({ port: config.port, host: "0.0.0.0" });
app.log.info(`org-fractal runtime listening on ${address}`);
