from __future__ import annotations

from perception.state import ChannelState, PieceObservation
from subsystems.feeder.pulse_perception.config import configFromDict, configToDict
from subsystems.feeder.pulse_perception.run_end import RunEnd


def _c2(*ids: int | None, zone: int = 1) -> ChannelState:
    pieces = tuple(
        PieceObservation(com_forward_to_exit_deg=90.0, com_section=0, zone_code=zone, sv_bt_track_id=i) for i in ids
    )
    return ChannelState(ts=1.0, in_drop=zone == 1 and bool(ids), in_exit=False, n_pieces=len(ids), pieces=pieces)


def _feed(end: RunEnd, start: float, seconds: int) -> float:
    for second in range(seconds + 1):
        end.fed(start + second)
    return start + seconds


def test_feeding_for_ten_minutes_with_nothing_arriving_ends_the_run() -> None:
    end = RunEnd()
    _feed(end, 0, 599)
    assert not end.over(10)
    _feed(end, 600, 1)
    assert end.over(10)


def test_a_new_piece_in_the_drop_zone_starts_the_clock_again() -> None:
    end = RunEnd()
    now = _feed(end, 0, 500)
    end.sawC2(_c2(7))
    assert end.dry_s == 0
    now = _feed(end, now + 1, 500)
    # The same piece still lying there is not a new one.
    end.sawC2(_c2(7))
    assert end.dry_s > 400


def test_a_piece_elsewhere_on_c2_is_not_an_arrival() -> None:
    end = RunEnd()
    _feed(end, 0, 100)
    end.sawC2(_c2(3, zone=0))
    assert end.dry_s == 100


def test_untracked_pieces_count_when_the_drop_zone_becomes_occupied() -> None:
    end = RunEnd()
    _feed(end, 0, 100)
    end.sawC2(_c2(None))
    assert end.dry_s == 0


def test_time_c1_holds_still_hardly_counts() -> None:
    end = RunEnd()
    end.fed(0)
    end.fed(3600)
    assert end.dry_s == 10


def test_zero_minutes_switches_it_off() -> None:
    end = RunEnd()
    _feed(end, 0, 5000)
    assert not end.over(0)


def test_the_setting_defaults_to_ten_minutes() -> None:
    assert configToDict(configFromDict({}))["run_end_after_dry_min"] == 10
    assert configFromDict({"run_end_after_dry_min": 0}).run_end_after_dry_min == 0
