"""Concrete implementations of the ports.

Spec: spec/CONVENTIONS.md section 7. This is the only layer allowed to touch the
network, the disk, or the clock -- and therefore the only layer whose behaviour has
to match `effects` in lego.json. Keep it thin: parse and translate, do not decide.

orgmap.org-project is pure, so this file is nearly empty by design. The module
declares no reads and no writes: its facts arrive in the request and its answer
leaves on stdout. The single adapter here turns a team id into a stable color
without randomness, so the same ledger always paints the same map.
"""
from __future__ import annotations

import hashlib


class HashPalette:
    """Picks from a small fixed palette by hashing the team id.

    hashlib is stable across runs and Python versions, so the same team id always
    yields the same color. Two team ids may collide on one color; that is
    acceptable for a map and much cheaper than tracking assignments.
    """

    PALETTE = (
        "#6366f1",  # indigo
        "#22d3ee",  # cyan
        "#34d399",  # emerald
        "#f59e0b",  # amber
        "#f472b6",  # pink
        "#a78bfa",  # violet
        "#fb7185",  # rose
        "#4ade80",  # green
    )

    def color_for(self, team_id: str) -> str:
        digest = hashlib.sha256(team_id.encode("utf-8")).digest()
        return self.PALETTE[digest[0] % len(self.PALETTE)]
