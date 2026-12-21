"""An exit push carries the lead only a little past where it drops, and is
stopped the moment the lead has fallen, so nothing is left of it to carry the
next piece onto the next channel."""

from __future__ import annotations

import time
from types import SimpleNamespace

from subsystems.feeder.pulse_perception.config import PulsePerceptionConfig
from subsystems.feeder.pulse_perception.flow import PulsePerceptionFeeding


def _piece(deg: float):
    return SimpleNamespace(com_forward_to_exit_deg=deg, sv_bt_track_id=1, bbox=(0, 0, 1, 1))


def _feeder() -> PulsePerceptionFeeding:
    feeder = PulsePerceptionFeeding.__new__(PulsePerceptionFeeding)
    feeder.gc = SimpleNamespace(perception_service=None, logger=SimpleNamespace(debug=lambda *a, **k: None, warning=lambda *a, **k: None))
    feeder.shared = SimpleNamespace(feeder_moving_until={})
    feeder._odometer = {3: 100.0}
    feeder._moved_until = {}
    feeder._busy_until = {}
    return feeder


def _cfg(**kw) -> PulsePerceptionConfig:
    return PulsePerceptionConfig(exit_move_max_deg=20.0, exit_pulse_output_deg=2.0, **kw)


def _state(*degs: float):
    return SimpleNamespace(pieces=tuple(_piece(d) for d in degs))


def test_the_push_stops_a_little_past_the_drop() -> None:
    feeder = _feeder()
    cfg = _cfg(ch3_exit_overshoot_deg=8.0)
    assert feeder._exitMoveDeg(3, _state(12.0), cfg) == 20.0
    assert feeder._exitMoveDeg(3, _state(3.0), cfg) == 11.0
    # A lead already deep in the opening gets the small pulse, never less.
    assert feeder._exitMoveDeg(3, _state(-9.0), cfg) == 2.0


def test_off_it_pushes_as_far_as_before() -> None:
    feeder = _feeder()
    assert feeder._exitMoveDeg(3, _state(3.0), _cfg(ch3_exit_overshoot_deg=0.0)) == 20.0


def test_a_stopped_push_takes_the_unturned_part_off_the_odometer() -> None:
    feeder = _feeder()
    stops = []
    stepper = SimpleNamespace(_name="s", move_at_speed=lambda speed: stops.append(speed) or True)
    now = time.time()
    feeder._exit_push = {3: (now - 0.5, now + 0.5, 20.0)}
    feeder._stopOnFall(3, stepper, _cfg())
    assert stops == [0]
    assert 89.0 < feeder._odometer[3] < 91.0
    assert 3 not in feeder._exit_push


def test_a_finished_push_is_not_stopped() -> None:
    feeder = _feeder()
    stops = []
    stepper = SimpleNamespace(_name="s", move_at_speed=lambda speed: stops.append(speed) or True)
    now = time.time()
    feeder._exit_push = {3: (now - 1.0, now - 0.1, 20.0)}
    feeder._stopOnFall(3, stepper, _cfg())
    assert stops == [] and feeder._odometer[3] == 100.0


def test_off_it_does_not_stop() -> None:
    feeder = _feeder()
    stops = []
    stepper = SimpleNamespace(_name="s", move_at_speed=lambda speed: stops.append(speed) or True)
    now = time.time()
    feeder._exit_push = {3: (now - 0.5, now + 0.5, 20.0)}
    feeder._stopOnFall(3, stepper, _cfg(exit_stop_on_fall=False))
    assert stops == []


def test_a_push_is_stopped_when_the_next_channel_turns_busy() -> None:
    feeder = _feeder()
    stops = []
    stepper = SimpleNamespace(_name="s", move_at_speed=lambda speed: stops.append(speed) or True)
    now = time.time()
    feeder._exit_push = {3: (now - 0.5, now + 0.5, 20.0)}
    feeder._stopOnFall(3, stepper, _cfg(exit_stop_on_fall=False), busy=True)
    assert stops == [0]
    assert 3 not in feeder._exit_push
    assert 89.0 < feeder._odometer[3] < 91.0


def test_busy_with_no_push_in_progress_does_nothing() -> None:
    feeder = _feeder()
    stops = []
    stepper = SimpleNamespace(_name="s", move_at_speed=lambda speed: stops.append(speed) or True)
    feeder._exit_push = {}
    feeder._stopOnFall(3, stepper, _cfg(), busy=True)
    assert stops == [] and feeder._odometer[3] == 100.0
