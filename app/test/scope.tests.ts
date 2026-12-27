/**
 * Unit tests for the pure read-scoping functions. Run: npm run test:scope
 *
 * scopeOrg operates on the Org object after the read chain; nothing here
 * spawns a module. The allow-or-deny decision is access-check's (tested
 * through the HTTP surface in test/http.tests.ts); these tests pin how the
 * verified identity shapes the payload.
 */
import {
  scopeOrg, gateScope, messagingGate, agentRegistrationGate,
  type VerifiedIdentity,
} from "../src/scope.js";
import type { Member, Org, Task } from "../src/types.js";

function check(label: string, condition: boolean, detail = "") {
  if (!condition) {
    console.error(`FAIL  ${label} ${detail}`);
    process.exitCode = 1;
  } else {
    console.log(`PASS  ${label} ${detail}`);
  }
}

function task(id: string, title: string): Task {
  return {
    id, title, progress: 40, status: "in-progress",
    priority: "medium", due: "2026-01-01", owner: "x",
  };
}

function member(id: string, tasks: Task[]): Member {
  return {
    id, type: "person", name: `Name of ${id}`, handle: id,
    role: "worker", status: "active", currentFocus: `focus of ${id}`,
    dailyGoal: tasks.length, dailyDone: 1, tasks,
  };
}

function fixtureOrg(): Org {
  return {
    name: "Test Org",
    teams: [
      {
        id: "team-a", name: "Team A", tagline: "", color: "#fff",
        lead: "mem-lead",
        members: [
          member("mem-worker", [task("task_w1", "Own task one"), task("task_w2", "Own task two")]),
          member("mem-peer", [task("task_p1", "Peer task")]),
        ],
      },
      {
        id: "team-b", name: "Team B", tagline: "", color: "#000",
        lead: "mem-lead-b",
        members: [member("mem-other", [task("task_o1", "Other team task")])],
      },
    ],
  };
}

const worker: VerifiedIdentity = { member_id: "mem-worker", team_id: "team-a", role: "worker" };
const lead: VerifiedIdentity = { member_id: "mem-lead", team_id: "team-a", role: "lead" };
const monitor: VerifiedIdentity = { member_id: "mem-mon", team_id: null, role: "monitor" };
const admin: VerifiedIdentity = { member_id: "mem-admin", team_id: null, role: "admin" };

function findMember(org: Org, id: string): Member | undefined {
  return org.teams.flatMap((t) => t.members).find((m) => m.id === id);
}

function main() {
  // -- gateScope: the breadth each verified role asks access-check for ------
  check("gateScope worker is own", gateScope(worker) === "own");
  check("gateScope lead is team", gateScope(lead) === "team");
  check("gateScope monitor is all", gateScope(monitor) === "all");
  check("gateScope admin is all", gateScope(admin) === "all");

  // -- monitor and admin: the Org unchanged ---------------------------------
  const org = fixtureOrg();
  check("monitor sees the Org unchanged", scopeOrg(org, monitor) === org);
  check("admin sees the Org unchanged", scopeOrg(org, admin) === org);

  // -- lead: own team only ---------------------------------------------------
  const leadOrg = scopeOrg(org, lead);
  check("lead sees exactly one team", leadOrg.teams.length === 1 && leadOrg.teams[0]?.id === "team-a", `(${leadOrg.teams.length} teams)`);
  check("lead's own team keeps every member with task details", (leadOrg.teams[0]?.members.length ?? 0) === 2 && (findMember(leadOrg, "mem-peer")?.tasks.length ?? 0) === 1);
  check("lead scoping keeps the org name", leadOrg.name === "Test Org");

  // -- lead with no team: nothing to read ------------------------------------
  const lostLead: VerifiedIdentity = { ...lead, team_id: null };
  check("lead with unknown team sees an empty org", scopeOrg(org, lostLead).teams.length === 0);

  // -- worker: own member keeps details, others are bare blocks --------------
  const workerOrg = scopeOrg(org, worker);
  const own = findMember(workerOrg, "mem-worker");
  check("worker sees both teams", workerOrg.teams.length === 2);
  check("worker's own member keeps the tasks", (own?.tasks.length ?? 0) === 2 && own?.tasks[0]?.id === "task_w1");
  check("worker's own member keeps focus and daily counts", own?.currentFocus === "focus of mem-worker" && own?.dailyGoal === 2 && own?.dailyDone === 1);

  const peer = findMember(workerOrg, "mem-peer");
  check("a peer on the same team is a bare block: no tasks", peer !== undefined && peer.tasks.length === 0);
  check("a bare block keeps name, handle and role", peer?.name === "Name of mem-peer" && peer?.handle === "mem-peer" && peer?.role === "worker");
  check("a bare block has no focus and no daily counts", peer?.currentFocus === "" && peer?.dailyGoal === 0 && peer?.dailyDone === 0);

  const other = findMember(workerOrg, "mem-other");
  check("a member of another team is a bare block too", other !== undefined && other.tasks.length === 0 && other.dailyDone === 0);

  // -- a worker missing from the projection: nothing is theirs ---------------
  const ghost: VerifiedIdentity = { member_id: "mem-ghost", team_id: "team-a", role: "worker" };
  const ghostOrg = scopeOrg(org, ghost);
  const allBare = ghostOrg.teams.every((t) => t.members.every((m) => m.tasks.length === 0));
  check("a worker absent from the projection sees only bare blocks", allBare, JSON.stringify(ghostOrg).slice(0, 120));
  check("a ghost worker still sees the team structure", ghostOrg.teams.length === 2);

  // -- messagingGate: any role within its own team, lead/admin across --------
  // The messaging matrix is NOT the task matrix: a monitor may message its
  // own team, a worker may not message across teams.
  check("messagingGate worker to own team is allowed",
    messagingGate(worker, "team-a").allowed === true);
  check("messagingGate monitor to own team is allowed",
    messagingGate({ ...monitor, team_id: "team-a" }, "team-a").allowed === true);
  check("messagingGate worker across teams is refused",
    messagingGate(worker, "team-b").allowed === false);
  check("messagingGate monitor across teams is refused",
    messagingGate({ ...monitor, team_id: "team-a" }, "team-b").allowed === false);
  check("messagingGate lead across teams is allowed",
    messagingGate(lead, "team-b").allowed === true);
  check("messagingGate admin across teams is allowed",
    messagingGate(admin, "team-b").allowed === true);
  check("messagingGate worker with no team is refused on a known other team",
    messagingGate({ ...worker, team_id: null }, "team-b").allowed === false);
  // An unknown recipient stays out of the gate's way: the module owns
  // MEMBER_NOT_FOUND, so null defers instead of refusing.
  check("messagingGate worker to an unknown recipient defers to the module",
    messagingGate(worker, null).allowed === true);

  // -- agentRegistrationGate: lead or admin only ------------------------------
  check("agentRegistrationGate worker is refused",
    agentRegistrationGate(worker).allowed === false);
  check("agentRegistrationGate monitor is refused",
    agentRegistrationGate(monitor).allowed === false);
  check("agentRegistrationGate lead is allowed",
    agentRegistrationGate(lead).allowed === true);
  check("agentRegistrationGate admin is allowed",
    agentRegistrationGate(admin).allowed === true);

  if (process.exitCode === 1) {
    console.error("scope tests FAILED");
    process.exit(1);
  }
  console.log("scope tests PASSED");
}

main();
