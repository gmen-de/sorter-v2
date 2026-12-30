"""A hopper that brings nothing: C1 was allowed to feed C2 for a long time and
no new piece came. First C1 turns back and shakes hard; the second time the
operator is told."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import incidents
import recovery
from recovery.motors import ChannelMotor
from recovery.procedures import hopperProcedure
from recovery.runner import FREED, GAVE_UP, Recovery
from subsystems.feeder.pulse_perception import flow as flow_module
from subsystems.feeder.pulse_perception.config import PulsePerceptionConfig
from subsystems.feeder.pulse_perception.flow import PulsePerceptionFeeding
from subsystems.feeder.pulse_perception.hopper import FREE, REPORT, HopperWatch


def _watch(seconds, landings=lambda t: 0, may_feed=lambda t: True, limit=120.0, step=0.1):
    """The verdicts HopperWatch gives, with the time they came at."""
    watch = HopperWatch()
    out = []
    t = 0.0
    while t < seconds:
        verdict = watch.update(may_feed(t), landings(t), t, limit)
        if verdict:
            out.append((round(t), verdict))
        t += step
    return out


def test_nothing_comes_so_it_is_shaken_and_then_reported() -> None:
    assert _watch(300) == [(120, FREE), (240, REPORT)]


def test_a_piece_arriving_starts_the_wait_again() -> None:
    assert _watch(300, landings=lambda t: 1 if t >= 100 else 0) == [(220, FREE)]


def test_time_when_c1_may_not_feed_does_not_count() -> None:
    # C2 was busy for the first 100 s.
    assert _watch(300, may_feed=lambda t: t >= 100) == [(220, FREE)]


def test_a_pause_is_not_waiting() -> None:
    watch = HopperWatch()
    watch.update(True, 0, 0.0, 120.0)
    # The machine stood still for ten minutes (an incident, a pause).
    assert watch.update(True, 0, 600.0, 120.0) is None
    assert watch.update(True, 0, 601.0, 120.0) is None


def test_zero_switches_it_off() -> None:
    assert _watch(600, limit=0.0) == []


def test_the_procedure_turns_back_then_shakes_for_the_time_given() -> None:
    procedure = hopperProcedure(270.0, 20.0)
    names = {"this": "C1"}
    assert procedure.steps(names) == ["Turn C1 back 270°", "Shake C1: Max shake for 20 s"]


class _Motor:
    label = "C1"

    def __init__(self, log):
        self.log = log

    def turn(self, deg):
        self.log.append(("turn", deg))
        return 0.1

    def shakeFor(self, profile, seconds):
        self.log.append(("shake", profile.key, seconds))
        return 0.1

    def shake(self, profile):  # pragma: no cover - must not be used for a timed shake
        self.log.append(("plain shake", profile.key))
        return 0.1

    def idle(self):
        return True


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _run(judge):
    log, clock = [], _Clock()
    rec = Recovery(hopperProcedure(270.0, 20.0), {"this": _Motor(log)}, judge, clock=clock, wall=clock)
    for _ in range(2000):
        if rec.done:
            break
        rec.step()
        clock.t += 0.05
    return rec, log


def test_it_turns_back_270_and_shakes_hard_for_20_seconds() -> None:
    rec, log = _run(lambda since: False)
    assert rec.state == GAVE_UP
    assert log == [("turn", -270.0), ("shake", "max", 20.0)]


def test_a_new_piece_after_the_turn_ends_it_early() -> None:
    rec, log = _run(lambda since: True)
    assert rec.state == FREED
    assert log == [("turn", -270.0)]


def test_a_timed_shake_works_out_its_strokes_from_the_time() -> None:
    shakes = []
    stepper = SimpleNamespace(
        microsteps_for_degrees=lambda deg: int(deg * 10),
        jitter_degrees=lambda amplitude, cycles, speed, accel: shakes.append(cycles) or True,
    )
    motor = ChannelMotor("C1", stepper, lambda deg: int(deg))
    seconds = motor.shakeFor(recovery.shakeProfile("max"), 20.0)
    assert shakes and shakes[0] > 12
    assert 18.0 <= seconds <= 22.0


def _feeder(mode: str, log: list):
    feeder = PulsePerceptionFeeding.__new__(PulsePerceptionFeeding)
    feeder.gc = SimpleNamespace(
        perception_service=SimpleNamespace(read_states=lambda: {}),
        logger=SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None),
    )
    feeder._feed_trace = SimpleNamespace(landings=0)
    feeder._recoveryMotor = lambda channel, cfg: "motor"
    return feeder


def _drive(mode: str):
    """Two dry stretches: what the feeder opened and started."""
    feeder = _feeder(mode, [])
    cfg = PulsePerceptionConfig(c1_dry_after_s=120.0)
    opened, started = [], []
    with (
        patch.object(incidents, "handling", return_value=mode),
        patch.object(incidents, "report", side_effect=lambda gc, kind, **kw: opened.append((kind, kw["stage"])) or True),
        patch.object(recovery, "start", side_effect=lambda *a, **kw: started.append(kw["kind"]) or True),
    ):
        t = 0.0
        while t < 260.0:
            feeder._watchHopper(True, t, cfg)
            t += 0.5
    return opened, started


def test_first_it_shakes_c1_then_it_tells_the_operator() -> None:
    opened, started = _drive(incidents.AUTOMATIC)
    assert opened == [("hopper_dry", "shaking"), ("hopper_dry", "empty_or_blocked")]
    assert started == ["hopper_dry"]


def test_set_to_manual_it_calls_the_operator_without_shaking() -> None:
    opened, started = _drive(incidents.MANUAL)
    assert [stage for _, stage in opened] == ["empty_or_blocked", "empty_or_blocked"]
    assert started == []


def test_set_off_it_does_nothing() -> None:
    assert _drive(incidents.OFF) == ([], [])


def test_the_incident_is_a_kind_with_a_procedure_the_settings_page_can_list() -> None:
    from toml_config import incidentDefinitions

    definitions = {d["kind"]: d for d in incidentDefinitions()}
    assert "hopper_dry" in definitions
    assert incidents.KINDS["hopper_dry"].procedure in recovery.PROCEDURES
