"""A piece hanging off C2's exit over C3's drop zone: after C2 has waited this
long for C3's drop zone while C3 kept advancing and let nothing fall, C2 turns
forward to drop it."""

from __future__ import annotations

from types import SimpleNamespace

from perception.cascade import Action
from subsystems.feeder.pulse_perception.config import PulsePerceptionConfig
from subsystems.feeder.pulse_perception.dispense_gate import DispenseGate
from subsystems.feeder.pulse_perception.flow import PulsePerceptionFeeding


def _feeder() -> tuple[PulsePerceptionFeeding, list[float]]:
    feeder = PulsePerceptionFeeding.__new__(PulsePerceptionFeeding)
    turns: list[float] = []
    feeder.irl = SimpleNamespace(c_channel_2_rotor_stepper=SimpleNamespace(_name="c2"))
    feeder.gc = SimpleNamespace(logger=SimpleNamespace(warning=lambda *a, **k: None))
    feeder._busy = lambda stepper: False
    feeder._move = lambda label, channel, stepper, deg, pause, cfg, enforce_min=True, backwards=False: turns.append(deg) or True
    feeder._gates = {2: DispenseGate(), 3: DispenseGate()}
    return feeder, turns


def _c2(n: int = 3):
    return SimpleNamespace(n_pieces=n, pieces=(SimpleNamespace(sv_bt_track_id=5),) if n else ())


def _wait(feeder, now, *, clear=False, action=Action.ADVANCE, fell=False, c2=None, cfg=None):
    feeder._unhangFromC3(c2 or _c2(), clear, action, fell, now, cfg or PulsePerceptionConfig())


def test_it_turns_after_waiting_the_set_time() -> None:
    feeder, turns = _feeder()
    _wait(feeder, 100.0)
    _wait(feeder, 114.0)
    assert turns == []
    _wait(feeder, 115.5)
    assert turns == [20.0]


def test_it_waits_between_turns_and_stops_after_its_tries() -> None:
    feeder, turns = _feeder()
    _wait(feeder, 0.0)
    for now in (15.0, 20.0, 24.0, 40.0, 60.0, 90.0):
        _wait(feeder, now)
    assert turns == [20.0, 20.0, 20.0]


def test_a_cleared_drop_zone_starts_it_over() -> None:
    feeder, turns = _feeder()
    _wait(feeder, 0.0)
    _wait(feeder, 10.0, clear=True)
    _wait(feeder, 12.0)
    _wait(feeder, 20.0)
    assert turns == []


def test_a_c3_that_is_waiting_on_c4_is_not_a_hang() -> None:
    feeder, turns = _feeder()
    _wait(feeder, 0.0, action=Action.FREEZE)
    _wait(feeder, 60.0, action=Action.FREEZE)
    assert turns == []


def test_a_fall_from_c3_starts_it_over() -> None:
    feeder, turns = _feeder()
    _wait(feeder, 0.0)
    _wait(feeder, 14.0, fell=True)
    _wait(feeder, 20.0)
    assert turns == []


def test_off_it_never_turns() -> None:
    feeder, turns = _feeder()
    cfg = PulsePerceptionConfig(c2_unhang_after_s=0.0)
    _wait(feeder, 0.0, cfg=cfg)
    _wait(feeder, 100.0, cfg=cfg)
    assert turns == []
