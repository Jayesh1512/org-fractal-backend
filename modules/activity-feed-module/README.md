# orgmap.activity-feed — Activity Feed

Python, standard library only. Contract: lego 1.0.

Turns recent ledger events into the activity stream a monitor reads: one
plain-language message per event, newest first. The caller reads the ledger
and passes the events in as `facts`; the module renders them. The module is
pure: it touches no store, reads no clock, uses no randomness. Same facts in,
same feed out, byte for byte.

## The op

One op: `run`.

Input:

```json
{
  "facts": [ "…ledger events, oldest first…" ],
  "limit": 20,
  "actor_names": { "mem_ravi": "Ravi" }
}
```

- `facts` — the ledger events, exactly as the caller read them.
- `limit` — optional, default 20, capped at 200. Out-of-range values clamp to
  the range; a non-integer is `BAD_INPUT`.
- `actor_names` — optional map of `member_id` to display name. A member
  without a mapping falls back to the id; a non-string or empty mapping value
  is no mapping at all.

Output: `{ "items": [ … ] }`, newest first, at most `limit` items. Each item
has `ts`, `kind` and `message`, plus the ids the event is about: `member_id`,
`team_id`, `task_id`. An event without a usable `ts` sorts last and echoes an
empty string.

## Message forms

| Event kind | Message | Ids carried |
|---|---|---|
| `team.registered` | `team Outbound registered` | `team_id` |
| `member.added` | `Ravi joined team team_outbound` | `member_id`, `team_id` |
| `task.assigned` | `task 'Draft outreach sequence' assigned to Ravi` | `member_id`, `task_id` |
| `task.status_changed` | `task 'Draft outreach sequence' moved to done` | `task_id` |
| `task.progress_changed` | `task 'Draft outreach sequence' at 50 percent` | `task_id` |
| `credential.issued` | `credentials issued for Ravi` | `member_id` |

Rules the table does not show:

1. **Titles come from the fold.** `task.assigned` is the only event that
   carries a title, so a first pass collects `task_id → title` from it and
   the status and progress events speak of the task by name. First wins,
   exactly like org-project's fold. A task with no assignment on record
   falls back to its id.
2. **A team's name comes from its registration.** The event carries it; the
   team id is the fallback. Members have no separate name field on the
   events, which is what `actor_names` is for.
3. **Progress is clamped 0..100 and rounded**, the same rule org-project's
   fold applies, so the feed never says 'at 250 percent' because one event
   said so.
4. **Unknown kinds are skipped, never errors** — `kpi.measured`,
   `message.sent`, anything the feed has no sentence for. A known kind
   missing the id its message needs (a status change with no `task_id`) is
   skipped too.
5. **Ordering.** Newest first by `ts`. Ties keep the ledger's append order
   with the later append first, because the ledger is the truth about what
   happened after what.

## Errors

- `BAD_INPUT` (exit 2) — the input failed the schema check at the boundary:
  missing `facts`, or extra fields.
- `BAD_INPUT` (exit 1) — malformed shape the schema cannot express: `facts`
  not an array, an event not an object, `limit` not an integer,
  `actor_names` not an object.
- `INTERNAL` (exit 1) — the output failed the module's own schema. A bug,
  not a caller problem.

## Structure

Ports and adapters, per spec/CONVENTIONS.md section 7. `src/main.py` is the
boundary, `src/service.py` holds `ActivityFeedService`, the one class with
the one `run` method. `src/ports.py` is empty on purpose — the module is pure
and needs no port; the file is kept so the structure matches every other
module. `src/adapters.py` is empty for the same reason. `src/wire.py` is
generated from the schemas by `tools/lego_types.py`; regenerate it whenever
the schemas change, in the same commit.

## Run the tests

```sh
cd modules/activity-feed-module
python3 -m unittest discover
```

Twenty-seven tests spawn the module as a process per call: empty facts, each
message form on the shared walkthrough facts, name resolution and id
fallback, newest-first ordering including out-of-order `ts` and equal-ts
ties, the limit rules (newest N, the default 20, the cap at 200, clamping),
unknown kinds and missing-id events skipped, byte-identical idempotency, and
`BAD_INPUT` codes.

Conformance, from the lego-tools checkout:

```sh
python3 /tmp/lego-tools/tools/lego_conform.py modules/activity-feed-module
```
