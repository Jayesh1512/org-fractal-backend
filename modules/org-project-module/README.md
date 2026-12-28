# orgmap.org-project — Org Projector

Python, standard library only. Contract: lego 1.0.

Projects append-only ledger facts into the Org tree the frontend map renders.
The caller reads the ledger, passes the events in, and gets back a tree of
teams, members and tasks. The module is pure: it touches no store, reads no
clock, uses no randomness. Same facts in, same tree out, every time.

## The op

One op: `run`.

Input:

```json
{
  "facts": [ { "ts": "2026-12-27T08:00:00.000Z", "type": "team.registered", "...": "..." } ],
  "today": "2026-12-27"
}
```

- `facts` — the ledger events, oldest first, in append order. Read from the
  ledger by the caller; this module never opens a file.
- `today` — the caller's date, `YYYY-MM-DD`. Used to decide which finished
  tasks count for `dailyDone`. Passed in so the module never reads a clock.

Output: the Org tree. See "Output shape".

## Event vocabulary

The fold knows these event types. Field names follow the events that
`orgmap.agent-auth` appends (`ts`, `type`, then payload fields).

| Event | Fields | Effect |
|---|---|---|
| `team.registered` | `team_id`, `name`, `tagline?` | Creates the team. |
| `team.renamed` | `team_id`, `name`, `tagline?` | Renames an existing team; latest wins. |
| `member.added` | `member_id`, `team_id`, `name`, `member_type` (`person` \| `agent`), `role` | Adds a member to a known team. |
| `credential.issued` | `credential_id`, `member_id`, `token_hash`, `parent_credential_id` | Tolerated no-op. Credential state is real ledger data but not part of the map. |
| `task.assigned` | `task_id`, `member_id`, `title`, `priority?`, `due?` | Creates a task for a known member, status `todo`, progress 0. Absent `priority` defaults to `medium`. |
| `task.status_changed` | `task_id`, `status` | Sets task status. Status `done` sets progress to 100 and stamps the done date from the event's `ts`. |
| `task.progress_changed` | `task_id`, `progress` | Sets task progress, clamped to 0..100. |

Any other event type is skipped. Events are data from the wild, so the fold
skips rather than fails when an event cannot apply:

- Event points at an unknown team, member or task → skipped.
- An id field (`team_id`, `member_id`, `task_id`) is missing or empty → skipped.
- An enum field is out of vocabulary (`status: "finished"`, `priority: "urgent"`,
  `member_type: "robot"`) → skipped. The task or member keeps its previous state.
- `progress` is not a number → skipped.

### Folding rules

1. **Order is the array order.** The caller reads the ledger in append order;
   the fold trusts that and never sorts by `ts`.
2. **Latest event wins** for mutable fields (`status`, `progress`). A task is
   what the last applicable event says it is.
3. **First event wins** for existence: a second `team.registered`,
   `member.added` or `task.assigned` with an id that already exists is ignored.
   Conflicts resolve deterministically, not by timestamp.
4. **Skipping is not an error.** Unknown or inapplicable events never fail the
   run; the response stays `ok`. A `warn`-free run can still have skipped
   events; the summary log line counts them (`skipped`).
5. **`done` completes the task.** A `task.status_changed` to `done` sets
   progress to 100 unless a later `task.progress_changed` says otherwise, and
   stamps the done date from the event `ts` (`ts[:10]`).
6. **`dailyDone` counts only today.** A task counts for `dailyDone` when its
   status is `done` and the `ts` of its latest transition to `done` starts with
   the input `today` date. An event without a usable `ts` never counts.
7. **`dailyGoal` is the assigned count.** The number of tasks the member owns.
8. **Colors are derived, never random.** A team color is picked from a fixed
   8-color palette by `sha256(team_id)`, so the same ledger always paints the
   same map and two runs of the module agree byte for byte.

## Output shape

The output is the `Org` type the frontend map renders — `src/types.ts` in the
frontend repo:

```
Org    { name, teams }
Team   { id, name, tagline, color, lead, members }
Member { id, type, name, handle, role, status, currentFocus,
         dailyGoal, dailyDone, tasks }
Task   { id, title, progress, status, priority, due, owner }
```

Values the event vocabulary cannot carry are derived deterministically:

- `Org.name` is the fixed string `"org-fractal"`.
- `Team.lead` is the first member with role `lead`, else the first member,
  else `""`.
- `Member.handle` is `@` plus the lowercased name without spaces.
- `Member.status` is `busy` when the member has an `in-progress` task,
  else `active`.
- `Member.currentFocus` is the title of the first `in-progress` task, else
  the first unfinished task, else `""`.
- `Task.due` comes from `task.assigned` and is `""` when the event had none.
- `Task.owner` is the member id the task is assigned to; the nesting
  (tasks inside members, members inside teams) carries the `member_id` and
  `team_id` relations the frontend's flat mock data stores in `owner` and
  `teamId`.

The walkthrough fixture in `tests/test_projection.py` carries the expected
output as a literal dict; it was checked field for field against
`src/types.ts` (`Org`, `Team`, `Member`, `Task`) by eye. The frontend's own
`TaskStatus`, `TaskPriority` and `MemberStatus` unions are the enums in
`schemas/run.output.json`. No TypeScript compiler runs in this repo; the
check is manual and recorded here.

## Errors

- `BAD_INPUT` (exit 1) — malformed input: `facts` is not an array, a fact is
  not an object, or `today` is missing or not a string. Skipped events are
  never an error; malformed *input* is.
- `INTERNAL` (exit 1) — the output failed the module's own schema. A bug,
  not a caller problem.

## Structure

Ports and adapters, per spec/CONVENTIONS.md section 7. `src/main.py` is the
boundary, `src/service.py` holds `OrgProjectService`, the one class with the
one `run` method. `src/ports.py` declares `PalettePort`; `src/adapters.py`
implements it with `HashPalette`. That is the whole adapter layer — the module
is pure, so there is no ledger, clock or id adapter to swap. `src/wire.py` is
generated from the schemas by `tools/lego_types.py`; regenerate it whenever
the schemas change, in the same commit.

## Run the tests

```sh
cd modules/org-project-module
python3 -m unittest discover
```

Twelve tests spawn the module as a process per call: empty facts, the full
walkthrough, byte-identical determinism, unknown-event tolerance, first-event-
wins conflicts, today-only `dailyDone`, `BAD_INPUT` codes, and a 5000-event
stream that proves the fold is linear.

Conformance, from the lego-tools checkout:

```sh
python3 /tmp/lego-tools/tools/lego_conform.py modules/org-project-module
```
