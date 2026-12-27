"""Interfaces the domain needs from the outside world.

Spec: spec/CONVENTIONS.md section 7. Protocols only -- no implementations, no imports
of concrete libraries. The service depends on these names and nothing else, which is
what makes it testable without spawning a process and liftable into a server later.

This module only READS the ledger, so its ledger port has no append method by
design: the type system is the proof that a query can never write.
"""
from __future__ import annotations

from typing import Protocol


class LedgerPort(Protocol):
    """The append-only event store, read side only.

    Implementations return every event in append order, oldest first. The
    real agent-ledger SDK replaces only this port's adapter.
    """

    def events(self) -> list:
        """All events in append order. Oldest first. Empty when no ledger exists."""
        ...
