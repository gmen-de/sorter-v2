"""C1 is a blind bulk feeder: a long piece can rest on it while overhanging
into C2's drop zone, which then reads as occupied forever and freezes C1.
The worst-case override only pulses C1 through that freeze once C3 and C4
have ALSO run dry for a while -- not on C2's drop occupancy alone, which is
normal during ordinary operation."""

from __future__ import annotations

from types import SimpleNamespace

from subsystems.feeder.pulse_perception.config import PulsePerceptionConfig
from subsystems.feeder.pulse_perception.flow import PulsePerceptionFeeding


def _feeder(enabled: bool = True, stuck_s: float = 60.0, resume_pieces: int = 5) -> tuple[PulsePerceptionFeeding, PulsePerceptionConfig]:
    feeder = PulsePerceptionFeeding.__new__(PulsePerceptionFeeding)
    feeder.gc = SimpleNamespace(logger=SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None))
    feeder._c1_worst_case_stuck_since = None
    feeder._c1_worst_case_active = False
    cfg = PulsePerceptionConfig(
        c1_worst_case_enabled=enabled,
        c1_worst_case_stuck_s=stuck_s,
        c1_worst_case_resume_pieces=resume_pieces,
    )
    return feeder, cfg


def _state(in_drop: bool = False, n_pieces: int = 0):
    return SimpleNamespace(in_drop=in_drop, n_pieces=n_pieces)


def test_off_by_default_and_a_switch_away_from_it() -> None:
    assert PulsePerceptionConfig().c1_worst_case_enabled is False
    feeder, cfg = _feeder(enabled=False)
    c2 = _state(in_drop=True)
    c3 = c4 = _state()
    assert not feeder._c1WorstCaseActive(c2, c3, c4, 0.0, cfg)
    assert not feeder._c1WorstCaseActive(c2, c3, c4, 1000.0, cfg)


def test_c2_stuck_alone_never_trips_it() -> None:
    """C2's drop zone being occupied a while is normal on its own -- pieces
    flow through it constantly. Without C3/C4 also empty, nothing trips."""
    feeder, cfg = _feeder()
    c2 = _state(in_drop=True)
    c3 = _state(n_pieces=1)
    c4 = _state()
    for t in (0.0, 30.0, 60.0, 120.0):
        assert not feeder._c1WorstCaseActive(c2, c3, c4, t, cfg)


def test_trips_once_c2_stuck_and_c3_c4_both_empty_for_long_enough() -> None:
    feeder, cfg = _feeder(stuck_s=60.0)
    c2 = _state(in_drop=True)
    c3 = c4 = _state(n_pieces=0)
    assert not feeder._c1WorstCaseActive(c2, c3, c4, 0.0, cfg)
    assert not feeder._c1WorstCaseActive(c2, c3, c4, 59.0, cfg)
    assert feeder._c1WorstCaseActive(c2, c3, c4, 60.5, cfg)


def test_a_moment_of_drop_clear_resets_the_stuck_timer() -> None:
    feeder, cfg = _feeder(stuck_s=60.0)
    c2_stuck = _state(in_drop=True)
    c2_clear = _state(in_drop=False)
    c3 = c4 = _state(n_pieces=0)
    assert not feeder._c1WorstCaseActive(c2_stuck, c3, c4, 0.0, cfg)
    assert not feeder._c1WorstCaseActive(c2_clear, c3, c4, 50.0, cfg)
    # The stuck streak restarts at t=100 (not t=0), so it trips 60s after
    # THAT, not 60s after the original t=0 streak.
    assert not feeder._c1WorstCaseActive(c2_stuck, c3, c4, 100.0, cfg)
    assert not feeder._c1WorstCaseActive(c2_stuck, c3, c4, 150.0, cfg)
    assert feeder._c1WorstCaseActive(c2_stuck, c3, c4, 160.5, cfg)


def test_clears_once_c2_holds_enough_pieces_again() -> None:
    feeder, cfg = _feeder(stuck_s=60.0, resume_pieces=5)
    c2 = _state(in_drop=True)
    c3 = c4 = _state(n_pieces=0)
    feeder._c1WorstCaseActive(c2, c3, c4, 0.0, cfg)
    assert feeder._c1WorstCaseActive(c2, c3, c4, 60.5, cfg)

    c2_five = _state(in_drop=True, n_pieces=5)
    assert feeder._c1WorstCaseActive(c2_five, c3, c4, 61.0, cfg)  # not yet: must be MORE than 5

    c2_six = _state(in_drop=True, n_pieces=6)
    assert not feeder._c1WorstCaseActive(c2_six, c3, c4, 62.0, cfg)
