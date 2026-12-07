"""How long each hand-off down the feeder took, piece by piece: C1 to C2, C2
to C3 and C3 to the classification channel."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter

from subsystems.feeder.pulse_perception import handoff_trace

router = APIRouter()


@router.get("/api/feeder/handoff-trace")
def get_handoff_trace(channel: Optional[int] = None, limit: int = 300, traces: bool = False) -> Dict[str, Any]:
    """Per channel the feeder hands off from (1, 2, 3): a summary of the last
    hand-offs (median, percentiles and maximum of each stretch, in ms), and with
    ``traces=true`` the hand-offs themselves, oldest first. A channel's
    hand-off is its piece reaching the next channel: for 3 that is the
    classification channel."""
    out: Dict[str, Any] = {}
    for ch in (channel,) if channel in (1, 2, 3) else (1, 2, 3):
        items = handoff_trace.recent(ch, limit)
        entry: Dict[str, Any] = {"summary": handoff_trace.summary(ch, items)}
        if traces:
            entry["traces"] = items
        out[str(ch)] = entry
    return {"channels": out}


@router.delete("/api/feeder/handoff-trace")
def clear_handoff_trace() -> Dict[str, Any]:
    handoff_trace.clear()
    return {"ok": True}
