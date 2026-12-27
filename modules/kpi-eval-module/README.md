# orgmap.kpi-eval — KPI Eval

Python, standard library only. Contract: lego 1.0.

Computes KPI attainment for one member or one team from ledger outcome events.
The caller reads the ledger, passes the events in as `facts`, and lists the KPI
definitions to evaluate. KPI values are never stored — they are computed from
outcome events on every read, so they cannot drift from the truth. The module
is pure: it touches no store, reads no clock, uses no randomness. Same facts
in, same numbers out, byte for byte.

## The op

One op: `run`.

Input:

```json
{
  "facts": [ "…ledger events, oldest first…" ],
  "kpis": [ { "kpi_id": "kpi_done", "name": "Done today", "metric": "tasks_done_in_window", "target": 1, "window_days": 1 } ],
  "member_id": "mem_ravi",
  "today": "2026-12-27"
}
```

- `facts` — the ledger events, exactly as the caller read them. The module
  folds the task-bearing subset (`team.registered`, `member.added`,
  `task.assigned`, `task.status_changed`, `task.progress_changed`) with
  org-project's rules. Everything else — `credential.issued`, `kpi.measured`,
  `message.sent`, unknown types — is skipped, never an error.
- `kpis` — the definitions to evaluate. Exactly these fields per KPI:
  `kpi_id`, `name`, `metric`, `target`, `window_days`.
- `member_id` / `team_id` — the scope. Exactly one is required. When both are
  given the member wins, because it is the narrower scope. A team scope
  aggregates across every member of the team. An unknown id owns no tasks, so
  every metric comes out 0 — mirroring org-project's rule that unknown ids are
  skipped, never errors.
- `today` — the caller's date, `YYYY-MM-DD`. Must parse as a date. The module
  never reads a clock.

Output: `{ "results": [ …one row per KPI, in the order given… ] }`.

## Supported metrics

| Metric | Value | Meaning |
|---|---|---|
| `tasks_done_in_window` | integer ≥ 0 | Count of tasks in scope whose latest transition to done is dated within `window_days` of `today`, both ends included: an event exactly `window_days` old counts. A date in the future counts for no window. |
| `daily_completion_ratio` | number 0..1 | `dailyDone / dailyGoal`, folded exactly as org-project computes them at render time: the goal is the owned-task count, done-today is the owned tasks whose done date is `today`. No tasks means no goal, so 0. |
| `blocked_ratio` | number 0..1 | Share of in-scope tasks whose current status is `blocked`. 0 when nothing is in scope. |
| `avg_progress` | number 0..100 | Mean of the in-scope tasks' current progress. 0 when nothing is in scope. |

Any other `metric` is `BAD_INPUT`, not a zero row: a silently zero KPI would
look like real underperformance.

Ratios and means are rounded to 4 decimals — the same convention
`orgmap.stats` uses, so callers see one rounding rule across the read path.

## Fold rules

Identical to `orgmap.org-project`, so the two modules never disagree about the
state of a task:

1. **The array order is the truth.** For every mutable field the latest event
   in the array wins.
2. **Existence is established once.** The first `team.registered`,
   `member.added` or `task.assigned` for an id wins; later ones are ignored.
3. **`done` stamps the done date from `ts[:10]`.** A later non-done status
   clears it, so a task's done date is the date of its latest transition to
   done — which is exactly what `tasks_done_in_window` counts. A task done
   in the window and reopened after is therefore not counted.
4. **Out-of-vocabulary values are skipped.** An unknown status, a
   non-numeric progress, an event pointing at an unknown team, member or
   task: all skipped, never errors.

## Output fields

| Field | Type | Meaning |
|---|---|---|
| `kpi_id` | string | Echo of the definition's `kpi_id`. |
| `metric` | string | Echo of the definition's `metric`. |
| `value` | number ≥ 0 | The computed metric for the scope. |
| `target` | number ≥ 0 | Echo of the definition's `target`. |
| `met` | boolean | `value >= target`, compared before any clamping. |
| `attainment` | number 0..1 | `value/target` clamped to 0..1, rounded to 4 decimals. 1 when the target is 0, since nothing is missing. |

## Errors

- `BAD_INPUT` (exit 2) — the input failed the schema check at the boundary:
  a missing `facts`, `kpis` or `today`, or extra fields.
- `BAD_INPUT` (exit 1) — malformed shape the schema cannot express: `facts`
  or `kpis` not an array, an event or KPI not an object, a KPI with a missing
  `kpi_id`, an unknown `metric`, a non-numeric `target`, a negative or
  fractional `window_days`, a `today` that does not parse as a date, and no
  `member_id`/`team_id` to scope to.
- `INTERNAL` (exit 1) — the output failed the module's own schema. A bug,
  not a caller problem.

## Structure

Ports and adapters, per spec/CONVENTIONS.md section 7. `src/main.py` is the
boundary, `src/service.py` holds `KpiEvalService`, the one class with the one
`run` method. `src/ports.py` is empty on purpose — the module is pure and
needs no port; the file is kept so the structure matches every other module.
`src/adapters.py` is empty for the same reason. `src/wire.py` is generated
from the schemas by `tools/lego_types.py`; regenerate it whenever the schemas
change, in the same commit.

## Run the tests

```sh
cd modules/kpi-eval-module
python3 -m unittest discover
```

Twenty-five tests spawn the module as a process per call: no KPIs, each
metric's happy path on the shared walkthrough facts, the window boundary
(exactly `window_days` old counts, one day older does not), the today-only
ratio, team aggregation across members, attainment clamping and the
`target: 0` rule, unknown-scope tolerance, byte-identical idempotency, and
`BAD_INPUT` codes.

Conformance, from the lego-tools checkout:

```sh
python3 /tmp/lego-tools/tools/lego_conform.py modules/kpi-eval-module
```
