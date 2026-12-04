"""Automatic recovery from a chute motor stall.

A stall on any OTHER stepper still halts the machine and waits for an
operator's hands, by design (see stepper_stall_monitor.py's own docstring).
This is a deliberate, narrow exception for the chute, specified by the
operator: back off, jitter, try to re-home; repeat a bounded number of times;
only fall back to the manual hold if none of that worked.

Runs on its own background thread - "did it work" here means a re-home,
which is itself a blocking hardware operation (chute.home(), up to tens of
seconds on an encoder board), so this can no more run on the main coordinator
tick than chute_stress.py's test loop or position_check.py's own check does.

Publishes its progress onto the incident the stall already opened, in the
shape incidents.describe() already knows how to render (a progress bar and a
"Stop" button) - built for the OTHER recovery system (recovery/), but the
card overlay only cares about the dict shape, so this reuses it directly
without needing any frontend change.
"""

from __future__ import annotations

import threading
import time
from typing import Any

BACKOFF_USTEPS = 100
MAX_ATTEMPTS = 6
JITTER_AMPLITUDE_DEG = 6.0
JITTER_CYCLES = 24
JITTER_SPEED = 5000
JITTER_ACCEL = 100000

_PROCEDURE_TITLE = "Automatically clearing a chute jam"

# The two incident kinds a chute stall ever shows as (stepper_stall_monitor.py
# is the single source of truth for both); only ours to touch.
_OUR_KINDS = ("stepper_stall", "chute_needs_homing")

POLL_INTERVAL_S = 0.05

_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop_event = threading.Event()


def isActive() -> bool:
    with _lock:
        return _thread is not None and _thread.is_alive()


def start(gc: Any, chute: Any, *, resume_after: bool = False) -> bool:
    """Start the recovery for the chute's own stall. False if one is already
    running (never two at once). ``resume_after``: the machine was sorting
    when the stall paused it, so a recovery that works sets it sorting again."""
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        _stop_event.clear()
        _thread = threading.Thread(
            target=_run, args=(gc, chute, resume_after), name="ChuteStallRecovery", daemon=True
        )
        _thread.start()
        return True


def stop() -> bool:
    """Ask the running recovery to stop after its current sub-step. False if
    none is running."""
    if not isActive():
        return False
    _stop_event.set()
    return True


def _publish(gc: Any, *, step: int, doing: str, state: str = "running") -> bool:
    """Merge progress onto the active incident. False (caller should stop at
    once) if the incident is gone or no longer ours - the operator pressed
    Done, or something else took the single incident slot."""
    runtime_stats = getattr(gc, "runtime_stats", None)
    if runtime_stats is None:
        return False
    active = runtime_stats.activeIncident()
    if not isinstance(active, dict) or active.get("kind") not in _OUR_KINDS:
        return False
    runtime_stats.setActiveIncident(
        {
            **active,
            "recovery": {
                "procedure": "chute_stall_recovery",
                "title": _PROCEDURE_TITLE,
                "step": step,
                "steps": MAX_ATTEMPTS,
                "doing": doing,
                "state": state,
            },
        }
    )
    return True


def _clearOurIncident(gc: Any) -> None:
    runtime_stats = getattr(gc, "runtime_stats", None)
    if runtime_stats is None:
        return
    active = runtime_stats.activeIncident()
    kind = active.get("kind") if isinstance(active, dict) else None
    if kind in _OUR_KINDS:
        runtime_stats.clearActiveIncident(kind=kind, resolved_by="recovery")


def _resumeSorting(gc: Any, logger: Any) -> bool:
    """Set the machine sorting again, the way the Resume button does, once
    nothing holds it: no incident left (another motor may still be stalled,
    or something else took the slot), the hardware ready, the machine paused.
    True if the resume was sent."""
    try:
        import server.shared_state as shared_state
        from defs.events import ResumeCommandData, ResumeCommandEvent
    except Exception:
        return False
    runtime_stats = getattr(gc, "runtime_stats", None)
    if runtime_stats is not None and isinstance(runtime_stats.activeIncident(), dict):
        logger.warning("Chute stall recovery: not resuming, another incident is active")
        return False
    if getattr(shared_state, "hardware_state", "ready") != "ready":
        logger.warning("Chute stall recovery: not resuming, the hardware is not ready")
        return False
    controller = shared_state.controller_ref
    state = getattr(getattr(controller, "state", None), "value", None)
    if controller is None or state != "paused":
        logger.info(f"Chute stall recovery: not resuming, the machine is {state}")
        return False
    queue = shared_state.command_queue
    if queue is None:
        return False
    queue.put(ResumeCommandEvent(tag="resume", data=ResumeCommandData()))
    logger.info("Chute stall recovery: resumed sorting")
    return True


def _waitStopped(stepper: Any, stop_event: threading.Event, timeout_s: float = 30.0) -> bool:
    """True once the stepper reports stopped; False if we were asked to stop
    first or it never settles within timeout_s (treated as a failed attempt,
    not a crash)."""
    start_t = time.monotonic()
    while True:
        if stop_event.is_set():
            return False
        try:
            if bool(stepper.stopped):
                return True
        except Exception:
            pass
        if (time.monotonic() - start_t) > timeout_s:
            return False
        time.sleep(POLL_INTERVAL_S)


def _waitJitterDone(stepper: Any, stop_event: threading.Event, timeout_s: float = 30.0) -> bool:
    start_t = time.monotonic()
    while True:
        if stop_event.is_set():
            return False
        try:
            if not bool(stepper.is_jittering()):
                return True
        except Exception:
            return True  # older firmware without is_jittering(): assume done
        if (time.monotonic() - start_t) > timeout_s:
            return False
        time.sleep(POLL_INTERVAL_S)


def _backoff(chute: Any, stop_event: threading.Event) -> None:
    direction = -(chute.last_move_direction or 1)
    stepper = chute.stepper
    try:
        stepper.move_steps(direction * BACKOFF_USTEPS)
    except Exception as exc:
        chute.logger.warning(f"Chute stall recovery: backoff move failed: {exc}")
        return
    _waitStopped(stepper, stop_event, timeout_s=5.0)


def _clearLatch(chute: Any) -> None:
    """Clear the chute stepper's own DIAG latch and re-arm detection - a
    prerequisite for commanding it again, same three calls the manual
    'Clear stall' button makes (_clear_one_stall in stallguard.py), scoped to
    just this stepper. Idempotent, so it's safe to call before every attempt,
    not just once up front: a fresh re-latch during our own jitter/backoff
    (the jam is still being worked on, after all) must not silently block the
    rest of the attempts."""
    stepper = chute.stepper
    try:
        stepper.clear_stall()
        stepper.enable_stall_detection(bool(getattr(stepper, "stallguard_enabled", False)))
        stepper.stalled = False
        stepper.enabled = True
    except Exception as exc:
        chute.logger.warning(f"Chute stall recovery: could not clear the latch: {exc}")


def _run(gc: Any, chute: Any, resume_after: bool = False) -> None:
    logger = chute.logger
    logger.info("Chute stall recovery: starting (stall detected on the chute)")

    _clearLatch(chute)
    _backoff(chute, _stop_event)

    for attempt in range(1, MAX_ATTEMPTS + 1):
        if _stop_event.is_set():
            logger.info("Chute stall recovery: stopped by operator")
            return
        if not _publish(gc, step=attempt, doing="Jittering the chute (heavy stuck)"):
            logger.info("Chute stall recovery: incident closed from under us; stopping")
            return
        _clearLatch(chute)
        stepper = chute.stepper

        try:
            stepper.jitter_degrees(JITTER_AMPLITUDE_DEG, JITTER_CYCLES, JITTER_SPEED, JITTER_ACCEL)
        except Exception as exc:
            logger.warning(f"Chute stall recovery: jitter attempt {attempt} failed: {exc}")
        else:
            _waitJitterDone(stepper, _stop_event)

        if _stop_event.is_set():
            logger.info("Chute stall recovery: stopped by operator")
            return
        if not _publish(gc, step=attempt, doing="Trying to re-home"):
            logger.info("Chute stall recovery: incident closed from under us; stopping")
            return

        try:
            homed = bool(chute.home())
        except Exception as exc:
            logger.warning(f"Chute stall recovery: re-home attempt {attempt} raised: {exc}")
            homed = False

        if homed:
            logger.info(f"Chute stall recovery: re-homed on attempt {attempt}/{MAX_ATTEMPTS}; resuming")
            _clearOurIncident(gc)
            if resume_after:
                _resumeSorting(gc, logger)
            return

        logger.warning(f"Chute stall recovery: attempt {attempt}/{MAX_ATTEMPTS} failed to re-home")
        if attempt >= MAX_ATTEMPTS:
            break
        if _stop_event.is_set():
            logger.info("Chute stall recovery: stopped by operator")
            return
        _publish(gc, step=attempt, doing="Backing off to release the homing clamp force")
        _backoff(chute, _stop_event)

    logger.error(f"Chute stall recovery: gave up after {MAX_ATTEMPTS} attempts; waiting on the operator")
    _publish(gc, step=MAX_ATTEMPTS, doing=f"Gave up after {MAX_ATTEMPTS} attempts", state="gave up")
