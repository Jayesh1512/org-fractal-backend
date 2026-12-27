/**
 * Read scoping for the browser endpoints, active when REQUIRE_AUTH=true.
 *
 * Pure functions on the Org object AFTER the read chain — the modules are
 * never scoped, only their output here. The allow-or-deny decision itself is
 * not made in TypeScript: it goes through the access-check module (spawned
 * per call, see src/access.ts). These functions only shape the payload the
 * gate already allowed, from the identity agent-auth's verify op returned.
 */
import type { Member, Org } from "./types.js";

/** The verified identity agent-auth's verify op returns. */
export interface VerifiedIdentity {
  member_id: string;
  team_id: string | null;
  role: "worker" | "lead" | "monitor" | "admin";
}

/** The read breadth the caller's verified role asks for. */
export type GateScope = "own" | "team" | "all";

/**
 * The scope to ask access-check for. The module owns the answer; this only
 * translates the verified role into the breadth to request (docs/
 * ARCHITECTURE.md, "Actors and roles": worker own, lead team, monitor and
 * admin all).
 */
export function gateScope(identity: VerifiedIdentity): GateScope {
  switch (identity.role) {
    case "worker":
      return "own";
    case "lead":
      return "team";
    case "monitor":
    case "admin":
      return "all";
  }
}

/**
 * The Org a verified caller may see.
 *
 * - monitor, admin: the Org unchanged.
 * - lead: own team only. Other teams are not in the payload at all. A lead
 *   whose team is unknown sees an empty org — nothing of theirs to read.
 * - worker: every team and member stays visible as map blocks, but only the
 *   caller's own member keeps task details. Every other member is a bare
 *   block: no tasks, no focus, no daily counts.
 */
export function scopeOrg(org: Org, identity: VerifiedIdentity): Org {
  switch (identity.role) {
    case "monitor":
    case "admin":
      return org;
    case "lead":
      return {
        ...org,
        teams: org.teams.filter((team) => team.id === identity.team_id),
      };
    case "worker":
      return {
        ...org,
        teams: org.teams.map((team) => ({
          ...team,
          members: team.members.map((member) =>
            member.id === identity.member_id ? member : bareMember(member)),
        })),
      };
  }
}

/**
 * The messaging rule matrix (modules/agent-send-module/README.md). Messaging
 * is coordination, not a write to shared state, so it is looser than the
 * task-write matrix — deliberately a different matrix, not a new access-check
 * action.
 *
 * The decision lives here as a pure helper, NOT as access-check calls: the
 * access-check module's op contract is action read/write/admin at scope
 * own/team/all, and no cell of those matrices says "any role within its own
 * team" — write/own refuses monitors, read/team refuses workers, and admin is
 * admin-only. A disjunction of two access-check calls could fake it, but it
 * would hide the denial reason behind whichever call tripped. The helper is
 * the outer lock only; agent-send re-checks the same matrix inside (the
 * second lock) and refuses with FORBIDDEN_ROLE.
 */
export interface MessagingDecision {
  allowed: boolean;
  message: string;
}

/**
 * May this verified caller message that member?
 *
 * - lead, admin: yes, within and across teams.
 * - worker, monitor: yes, and only within their own team.
 *
 * targetTeamId is the recipient's team from the org projection. null means
 * the recipient could not be found there — the gate stays out of the way for
 * every role and the module decides, so an unknown recipient comes back as
 * the module's MEMBER_NOT_FOUND and not as a gate refusal. The module checks
 * existence before authorization; the gate mirrors that order and refuses
 * only a recipient it can see is on another team.
 */
export function messagingGate(
  identity: VerifiedIdentity,
  targetTeamId: string | null,
): MessagingDecision {
  if (identity.role === "lead" || identity.role === "admin") {
    return { allowed: true, message: "" };
  }
  if (targetTeamId === null || targetTeamId === identity.team_id) {
    return { allowed: true, message: "" };
  }
  return {
    allowed: false,
    message:
      `role '${identity.role}' may message within its own team only; ` +
      "cross-team messaging needs lead or admin",
  };
}

/**
 * May this verified caller map its member id to an agentintercom agent
 * identity? Registration writes to the ledger, so it is lead or admin —
 * a worker or monitor is refused. access-check's action `admin` does not
 * fit: it is admin-only, and registration is lead or admin.
 */
export function agentRegistrationGate(
  identity: VerifiedIdentity,
): MessagingDecision {
  const allowed = identity.role === "lead" || identity.role === "admin";
  return {
    allowed,
    message: allowed
      ? ""
      : `role '${identity.role}' may not register an agentintercom ` +
        "identity; lead or admin required",
  };
}

/** A member block with no work details: shape intact, content stripped. */
function bareMember(member: Member): Member {
  return {
    ...member,
    currentFocus: "",
    dailyGoal: 0,
    dailyDone: 0,
    tasks: [],
  };
}
