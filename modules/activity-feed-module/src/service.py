"""The domain. One class, one public method per op.

Spec: spec/CONVENTIONS.md section 7.

This is the only file you should need to change to make the module do its job. It
receives its collaborators already constructed, depends only on the Protocols in
ports.py, and raises typed errors. It never touches stdin, stdout, or the exit code.

The render, in one paragraph: the request carries the ledger's events, oldest
first, already read by the caller. Two passes. The first collects each task's
title from its task.assigned event -- the only place a title exists, and the
reason status and progress events can speak of 'task 4' by name. The second
turns every event of a known kind into one feed item with a plain-language
message; unknown kinds are skipped, never errors, mirroring org-project's
tolerance. Names resolve from actor_names where present and fall back to the
id, because a monitor reading a feed should see 'Ravi', but a missing mapping
must not hide the event. Items sort newest first by ts; ties keep the ledger's
append order, later append first. Nothing here reads a clock: ts arrives on the
events, which is what keeps the render deterministic (spec/CONTRACT.md section 5).
"""
from __future__ import annotations

from errors import LegoError
from wire import RunInput, RunOutput

DEFAULT_LIMIT = 20
MAX_LIMIT = 200


class ActivityFeedService:
    def __init__(self, log) -> None:
        self._log = log

    # -- ops ---------------------------------------------------------------

    def run(self, payload: RunInput) -> RunOutput:
        """The 'run' op: render recent events as an activity stream. Pure."""
        self._log.info("run started")
        facts = self._facts(payload)
        limit = self._limit(payload)
        actor_names = self._actor_names(payload)

        titles = self._titles(facts)
        items = []
        for index, fact in enumerate(facts):
            item = self._render(fact, index, titles, actor_names)
            if item is not None:
                items.append(item)
        items.sort(key=lambda entry: (entry["item"]["ts"], entry["index"]),
                   reverse=True)

        feed = [entry["item"] for entry in items[:limit]]
        self._log.info("feed rendered", events=len(facts), items=len(feed),
                       skipped=len(facts) - len(items))
        return {"items": feed}

    # -- input checks ------------------------------------------------------
    # These live in the service, not in the JSON Schema, so malformed input is
    # reported as BAD_INPUT with exit 1 -- a handled error, not a usage refusal.

    def _facts(self, payload: RunInput) -> list:
        facts = payload.get("facts")
        if not isinstance(facts, list):
            raise LegoError(
                "BAD_INPUT",
                f"facts must be an array of ledger events, got {type(facts).__name__}",
                retryable=False)
        for index, fact in enumerate(facts):
            if not isinstance(fact, dict):
                raise LegoError(
                    "BAD_INPUT",
                    f"facts[{index}] must be an object, got {type(fact).__name__}",
                    retryable=False,
                    details={"index": index})
        return facts

    @staticmethod
    def _limit(payload: RunInput) -> int:
        """Default 20, capped at 200: a feed is a glance, not a ledger dump.
        Out-of-range values clamp; a non-integer is BAD_INPUT."""
        limit = payload.get("limit", DEFAULT_LIMIT)
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise LegoError(
                "BAD_INPUT",
                f"limit must be an integer, got {type(limit).__name__}",
                retryable=False)
        return max(0, min(MAX_LIMIT, limit))

    @staticmethod
    def _actor_names(payload: RunInput) -> dict:
        actor_names = payload.get("actor_names", {})
        if not isinstance(actor_names, dict):
            raise LegoError(
                "BAD_INPUT",
                "actor_names must be an object mapping member_id to display name, "
                f"got {type(actor_names).__name__}",
                retryable=False)
        return actor_names

    # -- the render --------------------------------------------------------

    def _titles(self, facts: list) -> dict:
        """task_id -> title, from task.assigned events. First wins, exactly
        like org-project's fold: a re-assignment of the same id is ignored."""
        titles = {}
        for fact in facts:
            if fact.get("type") != "task.assigned":
                continue
            task_id = fact.get("task_id")
            title = fact.get("title")
            if self._is_id(task_id) and isinstance(title, str) and title \
                    and task_id not in titles:
                titles[task_id] = title
        return titles

    def _render(self, fact: dict, index: int, titles: dict,
                actor_names: dict):
        """One event to one feed item, or None when the event is not feed
        material: unknown kinds, and known kinds missing the id their message
        needs. Skipping is the rule; an error is not."""
        kind = fact.get("type")
        ts = fact.get("ts") if isinstance(fact.get("ts"), str) else ""
        base = {"ts": ts, "kind": kind}

        if kind == "team.registered":
            team_id = fact.get("team_id")
            if not self._is_id(team_id):
                return self._skip(kind, "missing team_id")
            # The registration carries the team's name; an id is the fallback.
            name = fact.get("name")
            label = name if isinstance(name, str) and name else team_id
            return self._item(index, base, f"team {label} registered",
                              team_id=team_id)

        if kind == "team.renamed":
            team_id = fact.get("team_id")
            if not self._is_id(team_id):
                return self._skip(kind, "missing team_id")
            name = fact.get("name")
            label = name if isinstance(name, str) and name else team_id
            return self._item(index, base, f"team {team_id} renamed to {label}",
                              team_id=team_id)

        if kind == "member.added":
            member_id = fact.get("member_id")
            team_id = fact.get("team_id")
            if not self._is_id(member_id) or not self._is_id(team_id):
                return self._skip(kind, "missing member_id or team_id")
            who = self._actor(member_id, actor_names)
            return self._item(index, base, f"{who} joined team {team_id}",
                              member_id=member_id, team_id=team_id)

        if kind == "member.removed":
            member_id = fact.get("member_id")
            if not self._is_id(member_id):
                return self._skip(kind, "missing member_id")
            team_id = fact.get("team_id")
            name = fact.get("name")
            label = name if isinstance(name, str) and name else member_id
            ids = {"member_id": member_id}
            if self._is_id(team_id):
                ids["team_id"] = team_id
                message = f"{label} left team {team_id}"
            else:
                message = f"{label} removed"
            return self._item(index, base, message, **ids)

        if kind == "task.assigned":
            task_id = fact.get("task_id")
            member_id = fact.get("member_id")
            if not self._is_id(task_id) or not self._is_id(member_id):
                return self._skip(kind, "missing task_id or member_id")
            title = titles.get(task_id, task_id)
            who = self._actor(member_id, actor_names)
            return self._item(index, base,
                              f"task '{title}' assigned to {who}",
                              member_id=member_id, task_id=task_id)

        if kind == "task.status_changed":
            task_id = fact.get("task_id")
            status = fact.get("status")
            if not self._is_id(task_id):
                return self._skip(kind, "missing task_id")
            if not isinstance(status, str) or not status:
                return self._skip(kind, "missing status")
            title = titles.get(task_id, task_id)
            return self._item(index, base,
                              f"task '{title}' moved to {status}",
                              task_id=task_id)

        if kind == "task.progress_changed":
            task_id = fact.get("task_id")
            progress = fact.get("progress")
            if not self._is_id(task_id):
                return self._skip(kind, "missing task_id")
            if isinstance(progress, bool) or not isinstance(progress, (int, float)):
                return self._skip(kind, "progress must be a number")
            # Same clamp as org-project's fold, so the feed never says
            # 'task at 250 percent' because one event said so.
            shown = max(0, min(100, int(round(progress))))
            title = titles.get(task_id, task_id)
            return self._item(index, base,
                              f"task '{title}' at {shown} percent",
                              task_id=task_id)

        if kind == "credential.issued":
            member_id = fact.get("member_id")
            if not self._is_id(member_id):
                return self._skip(kind, "missing member_id")
            who = self._actor(member_id, actor_names)
            return self._item(index, base, f"credentials issued for {who}",
                              member_id=member_id)

        return self._skip(kind, "unknown event kind")

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _item(index: int, base: dict, message: str, **ids) -> dict:
        # Field order matches schemas/run.output.json and the README table.
        item = {"ts": base["ts"], "kind": base["kind"], "message": message, **ids}
        return {"index": index, "item": item}

    @staticmethod
    def _actor(member_id: str, actor_names: dict) -> str:
        """The display name when mapped, else the id. A non-string or empty
        mapping is no mapping at all."""
        name = actor_names.get(member_id)
        if isinstance(name, str) and name:
            return name
        return member_id

    def _skip(self, kind, reason: str) -> None:
        self._log.debug("event skipped", kind=kind, reason=reason)
        return None

    @staticmethod
    def _is_id(value) -> bool:
        return isinstance(value, str) and value != ""
