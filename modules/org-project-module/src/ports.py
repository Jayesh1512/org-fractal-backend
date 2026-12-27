"""Interfaces the domain needs from the outside world.

Spec: spec/CONVENTIONS.md section 7. Protocols only -- no implementations, no imports
of concrete libraries. The service depends on these names and nothing else, which is
what makes it testable without spawning a process and liftable into a server later.

This module is pure: it reads no store, no clock, no network. Its facts come in the
request payload and its only output is the response envelope, so there is no
LedgerPort and no ClockPort here. The one thing the domain still wants from the
outside is the team-color palette; it is a port so a different palette (or the
frontend's own color map) can be swapped in without touching the service.
"""
from __future__ import annotations

from typing import Protocol


class PalettePort(Protocol):
    """Deterministic team colors. Never random, never clock-dependent."""

    def color_for(self, team_id: str) -> str:
        """A hex color such as '#6366f1', stable for a given team id."""
        ...
