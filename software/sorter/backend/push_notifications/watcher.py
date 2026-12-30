"""Looks at the machine every couple of seconds and says when someone should
come: an incident that waits for the operator, a bin that filled up, or a run
that stopped without anyone stopping it.

It only reads. A machine that lost power or a backend that crashed cannot
report that here.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

from . import store

_POLL_S = 2.0
# An incident the machine clears by itself within this is not worth a message.
_INCIDENT_AFTER_S = 8.0
# A stop is announced after this, so its cause has had time to show up.
_STOP_AFTER_S = 5.0
# A stop this soon after the operator pressed Pause or Reset is theirs.
_OPERATOR_WINDOW_S = 15.0
# C1 has no camera of its own, so an empty hopper shows up as C2 sitting
# empty (nothing arrives from C1 to refill it) for this long.
_FEEDER_EMPTY_AFTER_S = 300.0


@dataclass
class Snapshot:
    running: bool
    # The dashboard's incident card (incidents.describe), if one is open.
    incident: dict[str, Any] | None
    hardware_error: dict[str, str] | None
    # (layer, section, bin) of every full bin; None while the layout is unknown.
    full_bins: set[tuple[int, int, int]] | None
    # feeder_ch2's current state and the monotonic time it entered it; None if
    # unknown.
    feeder_ch2_state: tuple[str, float] | None
    # Restart the backend once an empty or blocked hopper has been told (see
    # Notice.restart_after): the lights and motors go off and it draws less.
    restart_on_dry_hopper: bool = False


@dataclass
class Notice:
    event: str
    title: str
    body: str
    tag: str
    unless: str | None = None
    # Restart the backend once this has been sent.
    restart_after: bool = False


class Detector:
    """Turns successive snapshots into notices. No threads, no clock of its own."""

    def __init__(self) -> None:
        self._incident_key: tuple | None = None
        self._incident_waiting_since: float | None = None
        self._incident_told = False
        self._running = False
        self._stopped_at: float | None = None
        self._operator_at: float | None = None
        self._error_told: str | None = None
        self._full: set[tuple[int, int, int]] | None = None
        self._feeder_empty_since: float | None = None
        self._feeder_empty_told = False

    def operatorStopped(self, now: float) -> None:
        self._operator_at = now

    def observe(self, now: float, snap: Snapshot) -> list[Notice]:
        return [
            *self._incidents(now, snap),
            *self._stops(now, snap),
            *self._bins(snap),
            *self._feederEmpty(now, snap),
        ]

    def _incidents(self, now: float, snap: Snapshot) -> list[Notice]:
        card = snap.incident
        key = (card["kind"], card["subject"], card["since"]) if card else None
        if key != self._incident_key:
            self._incident_key, self._incident_waiting_since, self._incident_told = key, None, False
        if card is None:
            return []
        if (card.get("recovery") or {}).get("state") == "running":
            # The machine is still trying by itself.
            self._incident_waiting_since = None
            return []
        if self._incident_waiting_since is None:
            self._incident_waiting_since = now
        if self._incident_told or now - self._incident_waiting_since < _INCIDENT_AFTER_S:
            return []
        self._incident_told = True
        if card["kind"] == "hopper_dry" and snap.restart_on_dry_hopper:
            return [
                Notice(
                    "incident",
                    card["title"],
                    f"{card['todo']} The backend restarts now to switch the lights and motors off: start the machine again once the hopper is right.",
                    "incident",
                    restart_after=True,
                )
            ]
        return [Notice("incident", card["title"], card["todo"], "incident")]

    def _stops(self, now: float, snap: Snapshot) -> list[Notice]:
        if self._running and not snap.running:
            by_operator = self._operator_at is not None and now - self._operator_at <= _OPERATOR_WINDOW_S
            self._stopped_at = None if by_operator else now
        elif snap.running:
            self._stopped_at = None
        self._running = snap.running

        notices: list[Notice] = []
        error = snap.hardware_error
        if error is None:
            self._error_told = None
        else:
            title = error.get("title") or "Hardware error"
            if title != self._error_told:
                self._error_told = title
                notices.append(Notice("stopped", title, error.get("message") or "The machine stopped.", "stopped"))
            # The error's own message says why it stopped.
            self._stopped_at = None

        if self._stopped_at is not None and now - self._stopped_at >= _STOP_AFTER_S:
            self._stopped_at = None
            card = snap.incident
            notices.append(
                Notice(
                    "stopped",
                    "Sorting stopped",
                    card["title"] if card else "The run stopped without anyone pausing it.",
                    "stopped",
                    unless="incident" if card else None,
                )
            )
        return notices

    def _bins(self, snap: Snapshot) -> list[Notice]:
        if snap.full_bins is None:
            return []
        # The first look only notes what is already full.
        new = set() if self._full is None else snap.full_bins - self._full
        self._full = set(snap.full_bins)
        if not new:
            return []
        names = [f"layer {layer + 1}, section {section + 1}, bin {b + 1}" for layer, section, b in sorted(new)]
        title = "Bin full" if len(names) == 1 else f"{len(names)} bins full"
        body = "; ".join(names)
        return [Notice("bin_full", title, body[0].upper() + body[1:], f"bin_full:{sorted(new)}")]

    def _feederEmpty(self, now: float, snap: Snapshot) -> list[Notice]:
        state = snap.feeder_ch2_state
        if snap.incident is not None:
            # An open incident says what is wrong (a hopper that brings nothing
            # is one): no second message for the same thing.
            return []
        since = state[1] if state is not None and state[0] == "empty" else None
        if since != self._feeder_empty_since:
            self._feeder_empty_since, self._feeder_empty_told = since, False
        if since is None or self._feeder_empty_told or now - since < _FEEDER_EMPTY_AFTER_S:
            return []
        self._feeder_empty_told = True
        return [
            Notice(
                "feeder_empty",
                "Hopper empty",
                "No piece has come from C1 in 5 minutes.",
                "feeder_empty",
            )
        ]


def _fullBins() -> set[tuple[int, int, int]] | None:
    from bin_contents import get_current_bin_piece_counts
    from server import shared_state

    irl = getattr(shared_state.controller_ref, "irl", None)
    layout = getattr(irl, "distribution_layout", None)
    if layout is None:
        return None
    full = set()
    for (layer_index, section_index, bin_index), count in get_current_bin_piece_counts().items():
        if not 0 <= layer_index < len(layout.layers):
            continue
        layer = layout.layers[layer_index]
        if not layer.enabled:
            continue
        sections = getattr(layer, "sections", None) or []
        b = (
            sections[section_index].bins[bin_index]
            if 0 <= section_index < len(sections) and 0 <= bin_index < len(sections[section_index].bins)
            else None
        )
        bin_max = getattr(b, "max_pieces", None) if b is not None else None
        limit = bin_max if bin_max is not None else layer.max_pieces_per_bin
        if limit is not None and count >= limit:
            full.add((layer_index, section_index, bin_index))
    return full


def _machineState(machine: str) -> tuple[str, float] | None:
    from server import shared_state

    runtime_stats = getattr(shared_state.gc_ref, "runtime_stats", None)
    return runtime_stats.machineState(machine) if runtime_stats is not None else None


def readSnapshot() -> Snapshot:
    import incidents
    from server import shared_state

    controller = shared_state.controller_ref
    gc = shared_state.gc_ref
    error = shared_state.hardware_error
    return Snapshot(
        running=getattr(getattr(controller, "state", None), "value", None) == "running",
        incident=incidents.describe(incidents.openIncident(gc)) if gc is not None else None,
        hardware_error=dict(error) if error else None,
        full_bins=_fullBins(),
        feeder_ch2_state=_machineState("feeder_ch2"),
        restart_on_dry_hopper=_restartOnDryHopper(),
    )


def _restartOnDryHopper() -> bool:
    try:
        from toml_config import getPulsePerceptionConfig

        return bool(getPulsePerceptionConfig().get("c1_dry_restart_backend", True))
    except Exception:
        return False


def _machineName() -> str:
    from toml_config import getMachineNickname

    return getMachineNickname() or "Sorter"


class PushWatcher:
    def __init__(self) -> None:
        self._detector = Detector()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="push-watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def noteOperatorStop(self) -> None:
        self._detector.operatorStopped(time.monotonic())

    def _run(self) -> None:
        while not self._stop.wait(_POLL_S):
            try:
                self._tick()
            except Exception as exc:
                from server import shared_state

                if shared_state.gc_ref is not None:
                    shared_state.gc_ref.logger.warning(f"push watcher: {exc}")

    def _tick(self) -> None:
        for notice in self._detector.observe(time.monotonic(), readSnapshot()):
            message = {"title": f"{_machineName()}: {notice.title}", "body": notice.body, "tag": notice.tag}
            store.notify(notice.event, message, unless=notice.unless)
            if notice.restart_after:
                _restartBackend()


def _restartBackend() -> None:
    from server import shared_state
    from server.routers.system import restart_system

    if shared_state.gc_ref is not None:
        shared_state.gc_ref.logger.warning("push watcher: the hopper is empty or blocked and the operator is told: restarting the backend")
    restart_system()


_watcher = PushWatcher()


def getPushWatcher() -> PushWatcher:
    return _watcher
