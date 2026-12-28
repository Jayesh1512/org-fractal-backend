"""The demo dataset, as plain Python dicts.

This file mirrors the frontend's mock data (org-fractal frontend repo,
src/data/mockData.ts) as closely as the ledger's event vocabulary allows.
It is data only: no logic, no randomness, nothing read at runtime beyond
these literals.

What was mapped, and how:

- mockData builds 3 teams (Ravi, Inbound, Outbound Team) with people and agents as members,
  and deterministic per-member task lists. This file holds the same teams,
  members and tasks with the same titles, priorities, statuses, progress
  values and due hints, in the same order.
- mockData's ids (team-1, m-1, t-1) come from a running counter. The ledger
  needs stable ids that survive a partial seed and a re-run, so ids here are
  derived from name slugs instead: team "Ravi" becomes team id "team-ravi",
  member "sourcer" becomes "mem-sourcer", and a task becomes
  "task-<member-slug>-<position>" (position is 1-based within the member).
  The service never invents ids; it reads them from this file.
- mockData's display roles ("Team lead", "Sourcer", ...) are free text. The
  ledger role vocabulary is worker | lead | monitor | admin, so "Team lead"
  maps to "lead" and every other display role maps to "worker". The fold in
  org-project picks the team lead from the "lead" role.
- mockData fields the event vocabulary cannot carry are dropped, because
  org-project derives them: handle (from the name), member status
  (from the tasks), currentFocus (from the tasks), dailyGoal/dailyDone
  (counted), team color (sha256 of the team id).
"""

# Teams, oldest first, in mockData.ts order. Each member keeps mockData's
# task list order; the service assigns one task id per position.
DEMO_TEAMS = [
    {
        "name": "Ravi",
        "tagline": "Outbound pipeline",
        "members": [
            {
                "name": "Ravi",
                "type": "person",
                "tasks": [
                    {
                        "title": "Research target account",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "2h",
                    },
                    {
                        "title": "Map decision makers",
                        "progress": 0,
                        "status": "todo",
                        "priority": "low",
                        "due": "tomorrow",
                    },
                    {
                        "title": "Score new leads",
                        "progress": 37,
                        "status": "review",
                        "priority": "critical",
                        "due": "Fri",
                    },
                    {
                        "title": "Schedule discovery call",
                        "progress": 50,
                        "status": "blocked",
                        "priority": "high",
                        "due": "Mon",
                    },
                ],
                "role": "lead",
            },
            {
                "name": "Maya",
                "type": "person",
                "tasks": [
                    {
                        "title": "Build enrichment dossier",
                        "progress": 12,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "tomorrow",
                    },
                    {
                        "title": "Annotate call notes",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "Fri",
                    },
                    {
                        "title": "Reply to inbound thread",
                        "progress": 0,
                        "status": "todo",
                        "priority": "low",
                        "due": "Mon",
                    },
                    {
                        "title": "Backfill company roles",
                        "progress": 51,
                        "status": "review",
                        "priority": "critical",
                        "due": "today",
                    },
                    {
                        "title": "Write follow-up note",
                        "progress": 64,
                        "status": "blocked",
                        "priority": "high",
                        "due": "2h",
                    },
                ],
                "role": "worker",
            },
            {
                "name": "sourcer",
                "type": "agent",
                "tasks": [
                    {
                        "title": "Research target account",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "2h",
                    },
                    {
                        "title": "Map decision makers",
                        "progress": 0,
                        "status": "todo",
                        "priority": "low",
                        "due": "tomorrow",
                    },
                    {
                        "title": "Score new leads",
                        "progress": 57,
                        "status": "review",
                        "priority": "critical",
                        "due": "Fri",
                    },
                    {
                        "title": "Schedule discovery call",
                        "progress": 70,
                        "status": "blocked",
                        "priority": "high",
                        "due": "Mon",
                    },
                ],
                "role": "worker",
            },
            {
                "name": "researcher",
                "type": "agent",
                "tasks": [
                    {
                        "title": "Build enrichment dossier",
                        "progress": 32,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "tomorrow",
                    },
                    {
                        "title": "Annotate call notes",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "Fri",
                    },
                    {
                        "title": "Reply to inbound thread",
                        "progress": 0,
                        "status": "todo",
                        "priority": "low",
                        "due": "Mon",
                    },
                    {
                        "title": "Backfill company roles",
                        "progress": 71,
                        "status": "review",
                        "priority": "critical",
                        "due": "today",
                    },
                    {
                        "title": "Write follow-up note",
                        "progress": 84,
                        "status": "blocked",
                        "priority": "high",
                        "due": "2h",
                    },
                ],
                "role": "worker",
            },
        ],
    },
    {
        "name": "Inbound",
        "tagline": "Data and enrichment",
        "members": [
            {
                "name": "Jordan Cole",
                "type": "person",
                "tasks": [
                    {
                        "title": "Build enrichment dossier",
                        "progress": 12,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "tomorrow",
                    },
                    {
                        "title": "Annotate call notes",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "Fri",
                    },
                    {
                        "title": "Reply to inbound thread",
                        "progress": 0,
                        "status": "todo",
                        "priority": "low",
                        "due": "Mon",
                    },
                    {
                        "title": "Backfill company roles",
                        "progress": 51,
                        "status": "review",
                        "priority": "critical",
                        "due": "today",
                    },
                    {
                        "title": "Write follow-up note",
                        "progress": 64,
                        "status": "blocked",
                        "priority": "high",
                        "due": "2h",
                    },
                ],
                "role": "lead",
            },
            {
                "name": "Priya",
                "type": "person",
                "tasks": [
                    {
                        "title": "Score new leads",
                        "progress": 13,
                        "status": "blocked",
                        "priority": "critical",
                        "due": "Fri",
                    },
                    {
                        "title": "Schedule discovery call",
                        "progress": 26,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "Mon",
                    },
                    {
                        "title": "Verify contact data",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "today",
                    },
                ],
                "role": "worker",
            },
            {
                "name": "messenger",
                "type": "agent",
                "tasks": [
                    {
                        "title": "Build enrichment dossier",
                        "progress": 32,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "tomorrow",
                    },
                    {
                        "title": "Annotate call notes",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "Fri",
                    },
                    {
                        "title": "Reply to inbound thread",
                        "progress": 0,
                        "status": "todo",
                        "priority": "low",
                        "due": "Mon",
                    },
                    {
                        "title": "Backfill company roles",
                        "progress": 71,
                        "status": "review",
                        "priority": "critical",
                        "due": "today",
                    },
                    {
                        "title": "Write follow-up note",
                        "progress": 84,
                        "status": "blocked",
                        "priority": "high",
                        "due": "2h",
                    },
                ],
                "role": "worker",
            },
            {
                "name": "replier",
                "type": "agent",
                "tasks": [
                    {
                        "title": "Score new leads",
                        "progress": 33,
                        "status": "blocked",
                        "priority": "critical",
                        "due": "Fri",
                    },
                    {
                        "title": "Schedule discovery call",
                        "progress": 46,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "Mon",
                    },
                    {
                        "title": "Verify contact data",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "today",
                    },
                ],
                "role": "worker",
            },
        ],
    },
    {
        "name": "Outbound Team",
        "tagline": "Infrastructure",
        "members": [
            {
                "name": "Sam Whitaker",
                "type": "person",
                "tasks": [
                    {
                        "title": "Score new leads",
                        "progress": 13,
                        "status": "blocked",
                        "priority": "critical",
                        "due": "Fri",
                    },
                    {
                        "title": "Schedule discovery call",
                        "progress": 26,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "Mon",
                    },
                    {
                        "title": "Verify contact data",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "today",
                    },
                ],
                "role": "lead",
            },
            {
                "name": "Diego",
                "type": "person",
                "tasks": [
                    {
                        "title": "Reply to inbound thread",
                        "progress": 14,
                        "status": "review",
                        "priority": "low",
                        "due": "Mon",
                    },
                    {
                        "title": "Backfill company roles",
                        "progress": 27,
                        "status": "blocked",
                        "priority": "critical",
                        "due": "today",
                    },
                    {
                        "title": "Write follow-up note",
                        "progress": 40,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "2h",
                    },
                    {
                        "title": "Curate source list",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "tomorrow",
                    },
                ],
                "role": "worker",
            },
            {
                "name": "Aisha",
                "type": "person",
                "tasks": [
                    {
                        "title": "Verify contact data",
                        "progress": 0,
                        "status": "todo",
                        "priority": "medium",
                        "due": "today",
                    },
                    {
                        "title": "Monitor deliverability",
                        "progress": 28,
                        "status": "review",
                        "priority": "low",
                        "due": "2h",
                    },
                    {
                        "title": "Run pipeline sweep",
                        "progress": 41,
                        "status": "blocked",
                        "priority": "critical",
                        "due": "tomorrow",
                    },
                    {
                        "title": "Triage support queue",
                        "progress": 54,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "Fri",
                    },
                    {
                        "title": "Prepare weekly digest",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "Mon",
                    },
                ],
                "role": "worker",
            },
            {
                "name": "digest",
                "type": "agent",
                "tasks": [
                    {
                        "title": "Score new leads",
                        "progress": 33,
                        "status": "blocked",
                        "priority": "critical",
                        "due": "Fri",
                    },
                    {
                        "title": "Schedule discovery call",
                        "progress": 46,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "Mon",
                    },
                    {
                        "title": "Verify contact data",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "today",
                    },
                ],
                "role": "worker",
            },
            {
                "name": "mgr",
                "type": "agent",
                "tasks": [
                    {
                        "title": "Reply to inbound thread",
                        "progress": 34,
                        "status": "review",
                        "priority": "low",
                        "due": "Mon",
                    },
                    {
                        "title": "Backfill company roles",
                        "progress": 47,
                        "status": "blocked",
                        "priority": "critical",
                        "due": "today",
                    },
                    {
                        "title": "Write follow-up note",
                        "progress": 60,
                        "status": "in-progress",
                        "priority": "high",
                        "due": "2h",
                    },
                    {
                        "title": "Curate source list",
                        "progress": 100,
                        "status": "done",
                        "priority": "medium",
                        "due": "tomorrow",
                    },
                ],
                "role": "worker",
            },
        ],
    },
]
