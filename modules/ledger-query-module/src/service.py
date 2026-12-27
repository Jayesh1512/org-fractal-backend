"""The domain. One class, one public method per op.

Spec: spec/CONVENTIONS.md section 7.

This is the only file you should need to change to make the module do its job. It
receives its collaborators already constructed, depends only on the Protocols in
ports.py, and raises typed errors. It never touches stdin, stdout, or the exit code.

Read path (docs/ARCHITECTURE.md, "Data in the ledger"): the ledger is the source
of truth and this module turns its raw events into a facts array for the
projection modules. It filters, it never interprets: what an event means is the
caller's job. The sequence number of an event is its position in the file,
counted from 1, so `since_seq` is a cursor into append order.
"""
from __future__ import annotations

from ports import LedgerPort
from wire import RunInput, RunOutput

DEFAULT_LIMIT = 5000
MAX_LIMIT = 20000


class LedgerQueryService:
    def __init__(self, ledger: LedgerPort, log) -> None:
        self._ledger = ledger
        self._log = log

    def run(self, payload: RunInput) -> RunOutput:
        """The 'run' op: read the ledger, filter, return facts in append order."""
        team_id = payload.get("team_id")
        since_seq = payload.get("since_seq", 0)
        kinds = payload.get("kinds") or []
        limit = payload.get("limit", DEFAULT_LIMIT)

        events = self._ledger.events()
        last_seq = len(events)

        facts = []
        for seq, event in enumerate(events, start=1):
            if seq <= since_seq:
                continue
            if kinds and not any(self._kind_matches(event, kind) for kind in kinds):
                continue
            if team_id and not self._in_team(event, team_id):
                continue
            facts.append(event)
            if len(facts) >= limit:
                break

        self._log.info("ledger read", events=last_seq, returned=len(facts),
                       last_seq=last_seq)
        return {"facts": facts, "last_seq": last_seq}

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _kind_matches(event: dict, kind: str) -> bool:
        """A kind matches an event type exactly or as a dot-boundary prefix.

        'task.' matches task.assigned and task.status_changed; 'team.registered'
        matches only that exact type.
        """
        event_type = event.get("type", "")
        if event_type == kind:
            return True
        prefix = kind if kind.endswith(".") else kind + "."
        return event_type.startswith(prefix)

    @staticmethod
    def _in_team(event: dict, team_id: str) -> bool:
        """An event carries a team_id at the top level or inside its payload."""
        if event.get("team_id") == team_id:
            return True
        nested = event.get("payload")
        return isinstance(nested, dict) and nested.get("team_id") == team_id
