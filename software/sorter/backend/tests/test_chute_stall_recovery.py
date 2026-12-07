"""Unit tests for the chute's automatic stall recovery (chute_stall_recovery.py):
back off, jitter, try to re-home, repeat up to MAX_ATTEMPTS, give up onto the
normal manual hold if none of that worked. Fakes stand in for the chute/stepper
and runtime_stats - no real hardware or control loop involved."""

from __future__ import annotations

import time
from types import SimpleNamespace

from subsystems.distribution import chute_stall_recovery


class _NullLogger:
    def info(self, *a, **k):
        pass

    def warning(self, *a, **k):
        pass

    def error(self, *a, **k):
        pass


class _FakeStepper:
    def __init__(self):
        self.stopped = True
        self.stalled = True
        self.enabled = False
        self.stallguard_enabled = True
        self.move_calls: list[int] = []
        self.jitter_calls: list[tuple] = []

    def clear_stall(self) -> None:
        pass

    def enable_stall_detection(self, enable: bool) -> None:
        pass

    def move_steps(self, steps: int, **kwargs) -> bool:
        self.move_calls.append(steps)
        return True

    def jitter_degrees(self, amplitude_deg: float, cycles: int, speed: int, accel: int, **kwargs) -> bool:
        self.jitter_calls.append((amplitude_deg, cycles, speed, accel))
        return True

    def is_jittering(self) -> bool:
        return False


class _FakeChute:
    def __init__(self, home_results: list[bool], on_home=None):
        self.stepper = _FakeStepper()
        self.logger = _NullLogger()
        self.last_move_direction = 1
        self._home_results = list(home_results)
        self.home_calls = 0
        self._on_home = on_home

    def home(self) -> bool:
        self.home_calls += 1
        if self._on_home is not None:
            self._on_home()
        return self._home_results.pop(0) if self._home_results else False


class _FakeRuntimeStats:
    def __init__(self, incident: dict | None):
        self._incident = incident
        self.cleared: list[tuple] = []

    def activeIncident(self):
        return self._incident

    def setActiveIncident(self, incident: dict) -> None:
        self._incident = incident

    def clearActiveIncident(self, kind=None, resolved_by=None) -> None:
        self.cleared.append((kind, resolved_by))
        self._incident = None


def _fake_gc(incident: dict | None) -> SimpleNamespace:
    return SimpleNamespace(runtime_stats=_FakeRuntimeStats(incident))


def _wait_until_idle(timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while chute_stall_recovery.isActive():
        if time.monotonic() > deadline:
            raise AssertionError("recovery did not finish in time")
        time.sleep(0.01)


def test_succeeds_on_second_attempt_clears_incident_and_stops_there():
    chute = _FakeChute(home_results=[False, True])
    gc = _fake_gc({"kind": "stepper_stall", "steppers": ["chute_stepper"]})

    assert chute_stall_recovery.start(gc, chute)
    _wait_until_idle()

    assert chute.home_calls == 2
    assert len(chute.stepper.jitter_calls) == 2
    # One backoff up front, one more after the first failed attempt - none
    # after the attempt that actually succeeded.
    assert len(chute.stepper.move_calls) == 2
    assert gc.runtime_stats.cleared == [("stepper_stall", "recovery")]
    assert gc.runtime_stats.activeIncident() is None


def test_gives_up_after_max_attempts_without_clearing():
    chute = _FakeChute(home_results=[False] * 10)  # never succeeds
    gc = _fake_gc({"kind": "chute_needs_homing"})

    assert chute_stall_recovery.start(gc, chute)
    _wait_until_idle()

    assert chute.home_calls == chute_stall_recovery.MAX_ATTEMPTS
    assert len(chute.stepper.jitter_calls) == chute_stall_recovery.MAX_ATTEMPTS
    assert gc.runtime_stats.cleared == []  # never resolved - still waiting on the operator
    final = gc.runtime_stats.activeIncident()
    assert final is not None
    assert final["recovery"]["state"] == "gave up"
    assert final["recovery"]["step"] == chute_stall_recovery.MAX_ATTEMPTS


def test_stop_mid_run_halts_before_the_next_step():
    # The fake home() asks the recovery to stop the instant its first attempt
    # fails, simulating the operator pressing Stop while attempt 1 is in flight.
    chute = _FakeChute(home_results=[False], on_home=lambda: chute_stall_recovery.stop())
    gc = _fake_gc({"kind": "stepper_stall"})

    assert chute_stall_recovery.start(gc, chute)
    _wait_until_idle()

    assert chute.home_calls == 1
    assert len(chute.stepper.jitter_calls) == 1
    # Only the upfront backoff ran; the stop was honored before the
    # post-failure backoff that would otherwise follow attempt 1.
    assert len(chute.stepper.move_calls) == 1
    assert gc.runtime_stats.cleared == []
    final = gc.runtime_stats.activeIncident()
    # Still open for the operator, mid-step - no "gave up" overwrite, and no
    # post-failure backoff or next attempt was ever started.
    assert final is not None
    assert final["kind"] == "stepper_stall"
    assert final["recovery"]["state"] == "running"
    assert final["recovery"]["step"] == 1


def test_second_start_while_active_is_a_no_op():
    # home() blocks briefly so the first run is still in flight when the
    # second start() below is attempted - with the fakes' usual zero-delay
    # calls the whole run can finish before the main thread gets to check.
    chute = _FakeChute(home_results=[False] * 10, on_home=lambda: time.sleep(0.2))
    gc = _fake_gc({"kind": "stepper_stall"})

    assert chute_stall_recovery.start(gc, chute)
    assert chute_stall_recovery.isActive()
    assert not chute_stall_recovery.start(gc, chute)
    chute_stall_recovery.stop()
    _wait_until_idle()


def _fake_machine(monkeypatch, state: str = "paused"):
    """The controller and command queue the resume goes through."""
    import queue

    import server.shared_state as shared_state

    commands: queue.Queue = queue.Queue()
    controller = SimpleNamespace(state=SimpleNamespace(value=state))
    monkeypatch.setattr(shared_state, "controller_ref", controller, raising=False)
    monkeypatch.setattr(shared_state, "command_queue", commands, raising=False)
    monkeypatch.setattr(shared_state, "hardware_state", "ready", raising=False)
    return commands


def _tags(commands) -> list[str]:
    out = []
    while not commands.empty():
        out.append(commands.get_nowait().tag)
    return out


def test_a_stall_that_paused_a_running_machine_sets_it_sorting_again(monkeypatch):
    commands = _fake_machine(monkeypatch)
    chute = _FakeChute(home_results=[True])
    gc = _fake_gc({"kind": "stepper_stall"})

    assert chute_stall_recovery.start(gc, chute, resume_after=True)
    _wait_until_idle()

    assert _tags(commands) == ["resume"]


def test_a_machine_that_was_not_sorting_stays_paused(monkeypatch):
    commands = _fake_machine(monkeypatch)
    chute = _FakeChute(home_results=[True])
    gc = _fake_gc({"kind": "stepper_stall"})

    assert chute_stall_recovery.start(gc, chute)
    _wait_until_idle()

    assert _tags(commands) == []


def test_no_resume_while_another_incident_holds_the_machine(monkeypatch):
    commands = _fake_machine(monkeypatch)
    chute = _FakeChute(home_results=[True])
    gc = _fake_gc({"kind": "stepper_stall"})
    # Clearing ours leaves another motor's stall in the slot.
    gc.runtime_stats.clearActiveIncident = lambda kind=None, resolved_by=None: gc.runtime_stats.setActiveIncident(
        {"kind": "stepper_stall", "steppers": ["c3"]}
    )

    assert chute_stall_recovery.start(gc, chute, resume_after=True)
    _wait_until_idle()

    assert _tags(commands) == []


def test_no_resume_when_the_recovery_gives_up(monkeypatch):
    commands = _fake_machine(monkeypatch)
    chute = _FakeChute(home_results=[False] * 10)
    gc = _fake_gc({"kind": "stepper_stall"})

    assert chute_stall_recovery.start(gc, chute, resume_after=True)
    _wait_until_idle()

    assert _tags(commands) == []
