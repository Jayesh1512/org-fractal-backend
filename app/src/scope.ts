/**
 * The verified identity shared by the HTTP door's chains, and the read
 * breadth a verified role asks access-check for.
 *
 * Pure functions only. The allow-or-deny decision itself is not made in
 * TypeScript: it goes through the access-check module, spawned per call
 * (see src/access.ts).
 */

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
