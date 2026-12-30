"""Tells when C1's hopper has stopped bringing pieces.

C1 has no camera. What it brings shows up as a new piece on C2, so a hopper is
dry (empty, or something blocks it) when C1 was allowed to feed C2 for a long
time and nothing new came. The first time that happens C1 is shaken free; the
second time, after as long again, the operator is told.
"""

from __future__ import annotations

from typing import Optional

FREE = "free"
REPORT = "report"

# A gap between two looks longer than this is a pause or a stop, not waiting.
_MAX_STEP_S = 2.0


class HopperWatch:
    def __init__(self) -> None:
        self._waited = 0.0
        self._last: Optional[float] = None
        self._landings: Optional[int] = None
        self._shaken = False

    def reset(self) -> None:
        self._waited = 0.0
        self._last = None
        self._landings = None
        self._shaken = False

    def update(self, may_feed: bool, landings: int, now: float, limit_s: float) -> Optional[str]:
        """One look. ``may_feed``: C1 may feed C2 now; ``landings``: new
        pieces seen on C2 so far. Returns FREE when it is time to shake C1,
        REPORT when it is time to tell the operator, else None."""
        if limit_s <= 0:
            self.reset()
            return None
        step = 0.0 if self._last is None else min(max(now - self._last, 0.0), _MAX_STEP_S)
        self._last = now
        if self._landings is None or landings != self._landings:
            # A piece came: the hopper works.
            self._landings = landings
            self._waited = 0.0
            self._shaken = False
            return None
        if not may_feed:
            return None
        self._waited += step
        if self._waited < limit_s:
            return None
        self._waited = 0.0
        if not self._shaken:
            self._shaken = True
            return FREE
        self._shaken = False
        return REPORT
