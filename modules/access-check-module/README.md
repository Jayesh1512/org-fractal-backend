# access-check

The role gate, pure. One op, `run`: the caller passes already-verified facts
and the module answers one question — may this role do this action at this
scope? No I/O, no ledger, no clock. Same input, same answer, every time.

It is the single place the role matrix of docs/ARCHITECTURE.md lives:

| action | scope `own` | scope `team` | scope `all` |
|---|---|---|---|
| `read` | worker, lead, monitor, admin | lead, monitor, admin | monitor, admin |
| `write` | worker, lead, admin | lead, admin | admin |
| `admin` | admin only (any scope ignored) | | |

A monitor never writes. Registration ops (`register_team`, `add_member`,
`issue_credential`) are action `admin`: admin only.

A team-scoped action with both `resource_team_id` and `actor_team_id` present
is refused when the ids differ: the resource is outside the actor's team.
Missing ids leave the decision to the role matrix alone.

## Trust model

The module does no token work. `actor_role` is an already-verified fact: the
caller got it from agent-auth's `verify` op against the ledger. The module
never accepts a role claim that has not been verified upstream — the runtime
and the write modules keep that rule, and this module is the second gate,
not the first.

## Output

- allowed → `{"allowed": true}`, exit 0.
- refused → error envelope, code `FORBIDDEN`, exit 1. The denial reason is in
  the message; the ids are in `details`, never a token.
- bad input (unknown role, read/write without a scope) → `BAD_INPUT`, exit 2.

## Run

```sh
python3 tests/test_smoke.py         # behaviour: every matrix cell
python3 ../../tools/lego_conform.py . # conformance
```
