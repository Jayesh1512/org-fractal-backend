"""Interfaces the domain needs from the outside world.

Spec: spec/CONVENTIONS.md section 7. Protocols only -- no implementations, no imports
of concrete libraries. The service depends on these names and nothing else, which is
what makes it testable without spawning a process and liftable into a server later.

Add a port here when a module needs something new; implement it in adapters.py.
"""
from __future__ import annotations

from typing import Protocol


class ClockPort(Protocol):
    """Time is a dependency. Asking for it directly makes a service untestable."""

    def now_iso(self) -> str:
        """Current UTC time, RFC 3339 with a Z suffix."""
        ...


class IdPort(Protocol):
    """Fresh task ids. Time-ordered so lexical order matches creation order."""

    def new_task_id(self) -> str:
        """A new task id in UUIDv7 shape. Never reused."""
        ...


class LedgerPort(Protocol):
    """The append-only event store. The ledger is the source of truth.

    Implementations must never edit or remove an existing event: append is the
    only write. The real agent-ledger SDK replaces only this port's adapter.
    """

    def append(self, event: dict) -> None:
        """Add one event at the end of the ledger. Nothing else may write."""
        ...

    def events(self) -> list:
        """All events in append order. Oldest first."""
        ...
