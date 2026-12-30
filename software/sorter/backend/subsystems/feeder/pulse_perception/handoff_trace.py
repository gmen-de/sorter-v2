"""How long each hand-off down the feeder takes, piece by piece: C1 to C2, C2
to C3 and C3 to the classification channel (C4).

For C2 and C3, a trace starts when a piece reaches the channel's exit zone and
records when the next channel was ready for it, when the exit was allowed to
push (the hold after the last fall is over), each exit move with where the
piece stood, when the piece fell and where it was last seen before it did, and
when a new piece showed up in the next channel's drop zone. C1 has no camera:
its trace runs from when it may feed (C2's drop zone clear) to the next new
piece in C2's drop zone, counting the pulses in between.

Only watches; it changes nothing the feeder does. The flow notes the moments
(flow.py); /api/feeder/handoff-trace reads them. Times are wall-clock seconds,
angles the piece centre's gap to the exit opening in channel degrees (negative:
inside the opening).
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Optional

_KEPT = 300
# A piece lands on the next channel within this long of falling, or not at all.
LANDING_WINDOW_S = 4.0
# A trace open this long belongs to a stop or a stuck piece, not a hand-off.
STALE_S = 120.0
# Ids seen on a channel this recently are not new pieces.
_ID_MEMORY_S = 10.0
_ZONE_DROP = 1

_lock = threading.Lock()
_done: dict[int, deque[dict[str, Any]]] = {ch: deque(maxlen=_KEPT) for ch in (1, 2, 3)}

# (label, from, to) per kind of channel: where a hand-off's time goes.
EXIT_STRETCHES = (
    # Waiting for the next channel: not the feeder's own time.
    ("at_exit_to_ready", "at_exit_at", "ready_at"),
    # The hold after the last fall.
    ("ready_to_allowed", "ready_at", "allowed_at"),
    ("allowed_to_first_move", "allowed_at", "first_move_at"),
    # Pushing the piece off: the part the exit settings change.
    ("allowed_to_fell", "allowed_at", "fell_at"),
    ("fell_to_landed", "fell_at", "landed_at"),
    # What the next channel waits for once it asked.
    ("ready_to_landed", "ready_at", "landed_at"),
    ("allowed_to_landed", "allowed_at", "landed_at"),
)
FEED_STRETCHES = (("allowed_to_landed", "allowed_at", "landed_at"),)


def _pieces(state) -> tuple:
    return tuple(getattr(state, "pieces", ()) or ())


def _deg(piece) -> Optional[float]:
    value = getattr(piece, "com_forward_to_exit_deg", None) if piece is not None else None
    return round(float(value), 1) if value is not None else None


def _id(piece) -> Optional[int]:
    value = getattr(piece, "sv_bt_track_id", None) if piece is not None else None
    return int(value) if value is not None else None


class _NewPieces:
    """New track ids appearing in a channel's drop zone."""

    def __init__(self) -> None:
        self._seen: dict[int, float] = {}

    def update(self, state, now: float) -> list[int]:
        new: list[int] = []
        for piece in _pieces(state):
            track_id = _id(piece)
            if track_id is None:
                continue
            if track_id not in self._seen and getattr(piece, "zone_code", None) == _ZONE_DROP:
                new.append(track_id)
            if track_id in self._seen or getattr(piece, "zone_code", None) == _ZONE_DROP:
                self._seen[track_id] = now
        for track_id in [t for t, at in self._seen.items() if now - at > _ID_MEMORY_S]:
            del self._seen[track_id]
        return new


def _finish(channel: int, trace: dict[str, Any], stretches) -> None:
    out = {k: v for k, v in trace.items() if not k.startswith("_")}
    for label, a, b in stretches:
        if out.get(a) is not None and out.get(b) is not None:
            out[f"{label}_ms"] = round((out[b] - out[a]) * 1000.0)
    with _lock:
        _done[channel].append(out)


class ExitTrace:
    """C2 or C3: a piece at the exit, pushed off, landing on the next channel."""

    def __init__(self, channel: int) -> None:
        self.channel = channel
        self._open: Optional[dict[str, Any]] = None
        self._landing: Optional[dict[str, Any]] = None
        self._downstream = _NewPieces()

    def observe(self, state, downstream, ready: bool, allowed: bool, now: float) -> None:
        new = self._downstream.update(downstream, now) if downstream is not None else []
        self._checkLanding(new, downstream, now)
        lead = _pieces(state)[0] if _pieces(state) else None
        in_exit = bool(getattr(state, "in_exit", False))
        trace = self._open
        if trace is not None and now - trace["at_exit_at"] > STALE_S:
            trace = self._open = None
        if trace is None:
            if not in_exit:
                return
            trace = self._open = {
                "channel": self.channel,
                "at_exit_at": now,
                "lead_track": _id(lead),
                "lead_deg_at_exit": _deg(lead),
                "moves": [],
            }
        elif not in_exit and trace.get("allowed_at") is None:
            # Left the exit zone without being pushed: not a hand-off.
            self._open = None
            return
        if trace["lead_track"] is None:
            trace["lead_track"] = _id(lead)
        if lead is not None and _id(lead) == trace["lead_track"]:
            trace["last_lead_deg"] = _deg(lead)
        if ready and trace.get("ready_at") is None:
            trace["ready_at"] = now
        if allowed and ready and trace.get("allowed_at") is None:
            pieces = _pieces(state)
            trace["allowed_at"] = now
            trace["lead_deg_at_allowed"] = _deg(lead)
            trace["next_deg_at_allowed"] = _deg(pieces[1]) if len(pieces) > 1 else None

    def noteMove(self, kind: str, deg: float, why: str, lead, behind, now: float) -> None:
        trace = self._open
        if trace is None:
            return
        if trace.get("first_move_at") is None:
            trace["first_move_at"] = now
        trace["moves"].append(
            {
                "after_ms": round((now - (trace.get("allowed_at") or now)) * 1000.0),
                "kind": kind,
                "deg": round(float(deg), 2),
                "why": why or None,
                "lead_deg": _deg(lead),
                "next_deg": _deg(behind),
            }
        )

    def noteFall(self, track_id: Optional[int], now: float) -> None:
        if self._landing is not None:
            self._finishLanding(None)
        trace = self._open or {"channel": self.channel, "moves": [], "at_exit_at": now}
        self._open = None
        trace["fell_at"] = now
        trace["fell_track"] = track_id
        trace["move_count"] = len(trace["moves"])
        trace["moved_deg"] = round(sum(m["deg"] for m in trace["moves"] if m["kind"] == "push"), 2)
        self._landing = trace

    def _checkLanding(self, new: list[int], downstream, now: float) -> None:
        trace = self._landing
        if trace is None:
            return
        if new:
            trace["landed_at"] = float(getattr(downstream, "ts", now) or now)
            trace["landed_count"] = len(new)
            self._finishLanding(trace)
        elif now - trace["fell_at"] > LANDING_WINDOW_S:
            self._finishLanding(None)

    def _finishLanding(self, landed: Optional[dict[str, Any]]) -> None:
        trace = self._landing
        self._landing = None
        if trace is not None:
            _finish(self.channel, trace, EXIT_STRETCHES)


class FeedTrace:
    """C1: from when it may feed C2 to the next new piece in C2's drop zone."""

    def __init__(self) -> None:
        self._open: Optional[dict[str, Any]] = None
        self._c2 = _NewPieces()
        # New pieces seen on C2 since the start, for whoever wants to know
        # whether one came.
        self.landings = 0

    def observe(self, c2, allowed: bool, now: float) -> None:
        new = self._c2.update(c2, now)
        self.landings += len(new)
        trace = self._open
        if trace is not None and new:
            trace["landed_at"] = float(getattr(c2, "ts", now) or now)
            trace["landed_count"] = len(new)
            _finish(1, trace, FEED_STRETCHES)
            trace = self._open = None
        if trace is not None and now - trace["allowed_at"] > STALE_S:
            trace = self._open = None
        if trace is None and allowed:
            self._open = {"channel": 1, "allowed_at": now, "pulses": 0, "pulsed_deg": 0.0, "worst_case_pulses": 0}

    def pulsesSinceLanding(self) -> int:
        return int(self._open["pulses"]) if self._open is not None else 0

    def notePulse(self, deg: float, worst_case: bool) -> None:
        trace = self._open
        if trace is None:
            return
        trace["pulses"] += 1
        trace["pulsed_deg"] = round(trace["pulsed_deg"] + float(deg), 2)
        if worst_case:
            trace["worst_case_pulses"] += 1


def recent(channel: int, limit: int = 50) -> list[dict[str, Any]]:
    with _lock:
        items = list(_done.get(channel, ()))
    return items[-max(1, int(limit)):]


def _stats(values: list[float]) -> dict[str, Any]:
    values = sorted(values)
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "p10": values[int(len(values) * 0.1)],
        "p50": values[len(values) // 2],
        "p90": values[min(len(values) - 1, int(len(values) * 0.9))],
        "max": values[-1],
    }


def summary(channel: int, traces: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"handoffs": len(traces)}
    stretches = FEED_STRETCHES if channel == 1 else EXIT_STRETCHES
    for label, _a, _b in stretches:
        out[f"{label}_ms"] = _stats([t[f"{label}_ms"] for t in traces if f"{label}_ms" in t])
    if channel == 1:
        out["pulses"] = _stats([t["pulses"] for t in traces if "landed_at" in t])
        out["pulsed_deg"] = _stats([t["pulsed_deg"] for t in traces if "landed_at" in t])
        out["more_than_one_landed"] = sum(1 for t in traces if t.get("landed_count", 0) > 1)
        return out
    out["landed"] = sum(1 for t in traces if "landed_at" in t)
    out["more_than_one_landed"] = sum(1 for t in traces if t.get("landed_count", 0) > 1)
    out["move_count"] = _stats([t["move_count"] for t in traces if "move_count" in t])
    out["moved_deg"] = _stats([t["moved_deg"] for t in traces if "moved_deg" in t])
    kinds: dict[str, int] = {}
    for t in traces:
        for m in t.get("moves", ()):
            kinds[m["kind"]] = kinds.get(m["kind"], 0) + 1
    out["move_kinds"] = kinds
    # Where the piece waits, and where it actually falls: how much of the
    # opening it is pushed through after the next channel asked.
    out["lead_deg_at_allowed"] = _stats([t["lead_deg_at_allowed"] for t in traces if t.get("lead_deg_at_allowed") is not None])
    out["lead_deg_last_seen_before_fall"] = _stats([t["last_lead_deg"] for t in traces if t.get("last_lead_deg") is not None and "fell_at" in t])
    return out


def clear() -> None:
    with _lock:
        for items in _done.values():
            items.clear()
