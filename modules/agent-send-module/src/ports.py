"""Interfaces the domain needs from the outside world.

Spec: spec/CONVENTIONS.md section 7. Protocols only -- no implementations, no imports
of concrete libraries. The service depends on these names and nothing else, which is
what makes it testable without spawning a process and liftable into a server later.

Add a port here when a module needs something new; implement it in adapters.py.
"""
from __future__ import annotations

from typing import Any, Protocol


class ClockPort(Protocol):
    """Time is a dependency. Asking for it directly makes a service untestable."""

    def now_iso(self) -> str:
        """Current UTC time, RFC 3339 with a Z suffix."""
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


class BusPort(Protocol):
    """The agentintercom bus. This module is the only door to it.

    The adapter raises a typed LegoError, never a transport exception: the
    service must see every bus failure as data (BUS_UNAVAILABLE or
    BUS_REJECTED), because the boundary turns data into an error envelope and
    a raw exception into a crash.
    """

    def post(self, path: str, body: Any, timeout: float = 10.0) -> Any:
        """POST one JSON body to a bus route and return the envelope's result.

        Returns the result value of {ok: true, result}, whatever shape the
        route documents: a delivery receipt object for /v1/messages, an
        inboxReservation object or None for /v1/inbox/reserve, an array of
        messages for the commit route. Raises BUS_UNAVAILABLE when the bus
        cannot be reached and BUS_REJECTED when the bus answers {ok: false}.
        """
        ...
