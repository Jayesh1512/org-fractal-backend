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
