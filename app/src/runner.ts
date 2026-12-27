/**
 * Module runner — the only place that spawns lego modules.
 *
 * Contract (spec/CONTRACT.md, version 1.0):
 * - Spawn the module's `command` argv array from its manifest. Never a shell
 *   string. cwd is the module's directory.
 * - Write exactly one request envelope to stdin, then close stdin.
 * - Read stdout to EOF, parse exactly one response envelope.
 * - The envelope, not the exit code, is authoritative. A valid envelope with
 *   status "error" is a handled error; no parseable envelope is a crash,
 *   whatever the exit code claims.
 * - deadlineMs is wall clock. We enforce it by killing the child with
 *   SIGTERM (then SIGKILL after a grace period).
 */
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";

export const CONTRACT_VERSION = "1.0";

/** Wall-clock budget for one module call, when the caller gives none. */
const DEFAULT_DEADLINE_MS = 30_000;
/** Grace period between SIGTERM and SIGKILL. */
const KILL_GRACE_MS = 2_000;

export interface ModuleManifest {
  manifestVersion: string;
  id: string;
  version: string;
  contract: string;
  command: string[];
  limits?: { timeoutMs?: number; maxInputBytes?: number; maxOutputBytes?: number };
}

export interface ModuleError {
  code: string;
  message: string;
  retryable: boolean;
  details?: unknown;
}

/** How a module call ended. `kind` decides the HTTP mapping. */
export type ModuleResult<T> =
  | { kind: "ok"; callId: string; output: T }
  | { kind: "handled-error"; callId: string; error: ModuleError }
  | { kind: "crash"; callId: string; reason: string; stderr: string };

/** The error envelope the runner itself produces when it kills a module. */
export function timeoutError(deadlineMs: number): ModuleError {
  return {
    code: "TIMEOUT",
    message: `module did not answer within ${deadlineMs} ms`,
    // Honest: the module may or may not have done its work before the kill,
    // so an identical retry is only safe for idempotent ops.
    retryable: false,
  };
}

export interface RunOptions {
  /** Allowlisted env vars handed to the module through context.env. */
  env?: Record<string, string>;
  /** Wall-clock budget in ms. Defaults to the manifest limit, then 30 s. */
  deadlineMs?: number;
}

export interface ModuleSpec {
  manifest: ModuleManifest;
  /** Absolute directory the module's command runs in. */
  dir: string;
}

function envelopeError(raw: unknown): ModuleError | null {
  if (typeof raw !== "object" || raw === null) return null;
  const e = raw as Record<string, unknown>;
  if (typeof e.code !== "string" || typeof e.message !== "string") return null;
  return {
    code: e.code,
    message: e.message,
    retryable: e.retryable === true,
    details: e.details,
  };
}

/**
 * Run one op on a module and classify the outcome.
 *
 * Classification order, per the contract:
 * 1. A parseable, well-formed envelope wins — status decides ok vs handled error.
 * 2. A kill at the deadline becomes a TIMEOUT error envelope for the caller.
 * 3. Anything without a parseable envelope is a crash, regardless of exit code.
 */
export function runModule<T>(
  spec: ModuleSpec,
  op: string,
  input: Record<string, unknown>,
  options: RunOptions = {},
): Promise<ModuleResult<T>> {
  const { manifest, dir } = spec;
  const callId = randomUUID();
  const deadlineMs = options.deadlineMs
    ?? manifest.limits?.timeoutMs
    ?? DEFAULT_DEADLINE_MS;

  const request = {
    contract: CONTRACT_VERSION,
    callId,
    moduleId: manifest.id,
    op,
    input,
    context: {
      cwd: dir,
      env: options.env ?? {},
      deadlineMs,
    },
  };
  const stdinPayload = JSON.stringify(request);

  return new Promise((resolve) => {
    // argv array from the manifest, never a shell string.
    const child = spawn(manifest.command[0] as string, manifest.command.slice(1), {
      cwd: dir,
      stdio: ["pipe", "pipe", "pipe"],
      // context.env is an explicit allowlist. Nothing else is inherited.
      env: options.env ?? {},
    });

    let stdout = "";
    let stderr = "";
    let settled = false;
    let killed = false;

    const finish = (result: ModuleResult<T>) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      clearTimeout(killTimer);
      resolve(result);
    };

    const kill = () => {
      if (killed || child.exitCode !== null || child.signalCode !== null) return;
      killed = true;
      child.kill("SIGTERM");
      // A module that traps SIGTERM and keeps working is SIGKILLed, and its
      // output is discarded: it already missed the deadline.
      killTimer = setTimeout(() => {
        if (child.exitCode === null && child.signalCode === null) {
          child.kill("SIGKILL");
        }
      }, KILL_GRACE_MS);
      killTimer.unref();
    };

    let timer: NodeJS.Timeout = setTimeout(kill, deadlineMs);
    timer.unref();
    let killTimer: NodeJS.Timeout;

    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk: string) => { stdout += chunk; });
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk: string) => { stderr += chunk; });

    child.on("error", (err: Error) => {
      // Spawn failure: command not found, permission denied, and friends.
      finish({
        kind: "crash",
        callId,
        reason: `failed to start module ${manifest.id}: ${err.message}`,
        stderr,
      });
    });

    child.on("close", (code) => {
      if (killed) {
        // Killed at the deadline: the runner answers for the silent module.
        finish({
          kind: "handled-error",
          callId,
          error: timeoutError(deadlineMs),
        });
        return;
      }

      // 1. A valid envelope is authoritative, exit code advisory.
      let envelope: Record<string, unknown> | null = null;
      try {
        const parsed: unknown = JSON.parse(stdout);
        if (typeof parsed === "object" && parsed !== null) {
          envelope = parsed as Record<string, unknown>;
        }
      } catch {
        envelope = null;
      }

      const valid =
        envelope !== null &&
        envelope.contract === CONTRACT_VERSION &&
        envelope.callId === callId &&
        (envelope.status === "ok" || envelope.status === "error");

      if (valid && envelope !== null) {
        if (envelope.status === "ok") {
          finish({ kind: "ok", callId, output: envelope.output as T });
          return;
        }
        const error = envelopeError(envelope.error);
        if (error) {
          finish({ kind: "handled-error", callId, error });
          return;
        }
        // status error without a usable error object: the envelope is broken.
        finish({
          kind: "crash",
          callId,
          reason: `module ${manifest.id} returned a malformed error envelope`,
          stderr: stdout,
        });
        return;
      }

      // 2. No parseable envelope: crash, whatever the exit code says.
      const why = killed
        ? `killed at the ${deadlineMs} ms deadline`
        : code === null
          ? "exited without an exit code"
          : `exited with code ${code}`;
      finish({
        kind: "crash",
        callId,
        reason: `module ${manifest.id} produced no valid response envelope (${why})`,
        stderr: stderr || stdout,
      });
    });

    // One request on stdin, then close. stdin is a stream on the module side:
    // it must read to EOF, which closing lets it detect.
    child.stdin.on("error", () => {
      // EPIPE if the module exits before reading us. The close handler
      // classifies from what stdout has.
    });
    child.stdin.end(stdinPayload, "utf8");
  });
}
