/**
 * The Org shape GET /api/org must return.
 * Mirrors the frontend's src/types.ts (agents repo) and the org-project
 * module's schemas/run.output.json.
 */
export type TaskStatus = "todo" | "in-progress" | "review" | "done" | "blocked";
export type TaskPriority = "low" | "medium" | "high" | "critical";
export type MemberStatus = "active" | "busy" | "idle" | "offline";

export interface Task {
  id: string;
  title: string;
  progress: number;
  status: TaskStatus;
  priority: TaskPriority;
  due: string;
  owner: string;
}

export interface Member {
  id: string;
  type: "person" | "agent";
  name: string;
  handle: string;
  role: string;
  status: MemberStatus;
  currentFocus: string;
  dailyGoal: number;
  dailyDone: number;
  tasks: Task[];
}

export interface Team {
  id: string;
  name: string;
  tagline: string;
  color: string;
  lead: string;
  members: Member[];
}

export interface Org {
  name: string;
  teams: Team[];
}

/** Header totals, produced by the stats module. */
export interface OrgStats {
  totalTeams: number;
  people: number;
  agents: number;
  totalMembers: number;
  totalTasks: number;
  running: number;
  blocked: number;
  doneToday: number;
  doneTodayRatio: number;
}

/** One activity-feed row, from the activity-feed module's schemas. */
export interface ActivityItem {
  ts: string;
  kind: string;
  message: string;
  member_id?: string;
  team_id?: string;
  task_id?: string;
}

/** The activity stream GET /api/activity returns. */
export interface ActivityFeed {
  items: ActivityItem[];
}

/** One kpi-eval result row, from the kpi-eval module's schemas. */
export interface KpiResult {
  kpi_id: string;
  metric: string;
  value: number;
  target: number;
  met: boolean;
  attainment: number;
}

/** KPI attainment, computed by the kpi-eval module from outcome events. */
export interface KpiEval {
  results: KpiResult[];
}
