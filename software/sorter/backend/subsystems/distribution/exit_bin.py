"""The configured exit bin stands in for the discard.

Without one, a piece that has no bin of its own falls through the chute's open
bottom into the discard. With one, that bin is the discard: everything that
would have gone down there goes into it, and nothing goes down there instead.
So an exit bin that cannot be used is a reason to stop and say so, never to
fall back to the open bottom.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional

from subsystems.distribution.chute import BinAddress

EXIT_BIN_UNAVAILABLE_INCIDENT_KIND = "exit_bin_unavailable"


def configuredExitBin() -> Optional[dict]:
    try:
        from bin_layout_store import get_exit_bin

        return get_exit_bin()
    except Exception:
        return None


def resolveExitBin(
    raw: dict,
    layout: Any,
    chute: Any,
    layerUsable: Callable[[int], bool],
) -> tuple[Optional[BinAddress], Optional[str]]:
    """The address of the configured exit bin, or why it cannot be used."""
    layer_index = raw["layer_index"]
    section_index = raw["section_index"]
    bin_index = raw["bin_index"]
    name = f"bin {bin_index + 1} in section {section_index + 1} of layer {layer_index + 1}"
    if layer_index >= len(layout.layers):
        return None, f"{name} is not in this layout"
    layer = layout.layers[layer_index]
    if not getattr(layer, "enabled", True):
        return None, f"layer {layer_index + 1} is switched off"
    if not layerUsable(layer_index):
        return None, f"the door of layer {layer_index + 1} is not answering"
    if section_index >= len(layer.sections):
        return None, f"{name} is not in this layout"
    section = layer.sections[section_index]
    if not getattr(section, "enabled", True):
        return None, f"section {section_index + 1} of layer {layer_index + 1} is switched off"
    if bin_index >= len(section.bins):
        return None, f"{name} is not in this layout"
    address = BinAddress(layer_index, section_index, bin_index)
    if not chute.isBinReachable(address):
        return None, f"the chute cannot reach {name}"
    return address, None


def _servoUsable(gc: Any, irl: Any, layer_index: int) -> bool:
    if getattr(gc, "disable_servos", False):
        return True
    servos = getattr(irl, "servos", []) or []
    return layer_index < len(servos) and bool(getattr(servos[layer_index], "available", True))


def _waitStopped(things: list, timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        if all(bool(getattr(thing, "stopped", True)) for thing in things):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _closeOnly(gc: Any, irl: Any, layer_index: int, timeout_s: float) -> Optional[str]:
    """Close the one door that catches and open every other; why it failed, or None."""
    if getattr(gc, "disable_servos", False):
        return None
    servos = list(getattr(irl, "servos", []) or [])
    _waitStopped(servos, timeout_s)
    for i, servo in enumerate(servos):
        if i == layer_index:
            continue
        try:
            if hasattr(servo, "apply_open_speed"):
                servo.apply_open_speed()
            if servo.open() is False:
                gc.logger.warning(f"Exit bin: layer {i + 1} door refused to open")
                return f"the door of layer {i + 1} did not open"
        except Exception as exc:
            return f"the door of layer {i + 1} did not open ({exc})"
    target = servos[layer_index]
    try:
        if hasattr(target, "apply_close_speed"):
            target.apply_close_speed()
        if target.close() is False:
            return f"the door of layer {layer_index + 1} did not close"
    except Exception as exc:
        return f"the door of layer {layer_index + 1} did not close ({exc})"
    if not _waitStopped(servos, timeout_s):
        return "the layer doors are still moving"
    return None


def aimAtExitBin(
    gc: Any, irl: Any, raw: dict, settle_timeout_s: float = 3.0
) -> tuple[Optional[BinAddress], Optional[str]]:
    """Put the chute over the exit bin with its door ready to catch, and wait
    for both. For moves outside distribution's own cycle (clearing the
    classification channel); the exit bin, or why it cannot catch."""
    chute = getattr(irl, "chute", None)
    layout = getattr(irl, "distribution_layout", None)
    if chute is None or layout is None:
        return None, "the distributor is not set up"
    address, problem = resolveExitBin(raw, layout, chute, lambda i: _servoUsable(gc, irl, i))
    if address is None:
        return None, problem
    try:
        if not getattr(gc, "disable_chute", False) and not chute.homed:
            return None, "the chute is not homed"
        stepper = getattr(chute, "stepper", None)
        if stepper is not None:
            _waitStopped([stepper], settle_timeout_s)
        if chute.moveToBinBlocking(address, timeout_buffer_ms=2000) is None:
            return None, "the chute did not get there"
    except Exception as exc:
        return None, f"the chute did not get there ({exc})"
    problem = _closeOnly(gc, irl, address.layer_index, settle_timeout_s)
    if problem is not None:
        return None, problem
    return address, None


def raiseExitBinIncident(gc: Any, problem: str) -> None:
    """Tell the operator why nothing may fall now. Leaves an incident that is
    already showing alone."""
    runtime_stats = getattr(gc, "runtime_stats", None)
    if runtime_stats is None or not hasattr(runtime_stats, "setActiveIncident"):
        return
    try:
        if isinstance(runtime_stats.activeIncident(), dict):
            return
    except Exception:
        pass
    runtime_stats.setActiveIncident(
        {
            "kind": EXIT_BIN_UNAVAILABLE_INCIDENT_KIND,
            "severity": "warning",
            "status": "waiting_for_operator",
            "awaiting_operator": True,
            "scope": "distribution",
            "channel": "distribution",
            "role": "distribution_exit_bin",
            "channel_label": "Distribution",
            "triggered_at": time.time(),
            "detail": f"The exit bin cannot be used: {problem}.",
            "problem": problem,
        }
    )
