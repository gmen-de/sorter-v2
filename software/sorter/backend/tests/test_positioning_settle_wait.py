from __future__ import annotations

import time
from types import SimpleNamespace

from subsystems.distribution.chute import BinAddress
from subsystems.distribution.positioning import Positioning


class _Chute:
    def __init__(self, angle: float, homed: bool = True, check_due: bool = False) -> None:
        self.current_angle = angle
        self.homed = homed
        self._check_due = check_due

    def positionCheckDue(self) -> bool:
        return self._check_due

    def getAngleForBin(self, address: BinAddress) -> float:
        return {(2, 3, 0): 100.0, (2, 3, 1): 112.0, (0, 0, 0): 40.0}[
            (address.layer_index, address.section_index, address.bin_index)
        ]


def _positioning(last_drop, chute) -> Positioning:
    p = Positioning.__new__(Positioning)  # only the settle decision is under test
    p.shared = SimpleNamespace(chute_last_drop=last_drop)
    p.chute = chute
    return p


def _drop(address, ago_s=0.5, settle_ms=2000):
    return {"at": time.time() - ago_s, "settle_ms": settle_ms, "address": address}


EXIT = BinAddress(2, 3, 0)
OTHER = BinAddress(2, 3, 1)
TOP = BinAddress(0, 0, 0)


def test_nothing_waits_without_a_drop_before_it():
    assert _positioning(None, _Chute(100.0))._settleRemainingS(EXIT) == 0.0


def test_the_next_piece_to_the_same_bin_does_not_wait():
    p = _positioning(_drop((2, 3, 0)), _Chute(100.4))
    assert p._settleRemainingS(EXIT) == 0.0


def test_a_different_bin_waits_for_the_rest_of_the_time():
    p = _positioning(_drop((2, 3, 0), ago_s=0.5), _Chute(100.0))
    assert 1.4 < p._settleRemainingS(OTHER) <= 1.5
    assert 1.4 < p._settleRemainingS(TOP) <= 1.5


def test_the_same_bin_still_waits_when_the_chute_is_not_there_or_not_trusted():
    drop = _drop((2, 3, 0))
    assert _positioning(drop, _Chute(160.0))._settleRemainingS(EXIT) > 1.0  # moved away since
    assert _positioning(drop, _Chute(100.0, homed=False))._settleRemainingS(EXIT) > 1.0
    assert _positioning(drop, _Chute(100.0, check_due=True))._settleRemainingS(EXIT) > 1.0  # the check drives the chute


def test_the_open_bottom_after_the_open_bottom_does_not_wait_but_a_change_does():
    assert _positioning(_drop(None), _Chute(100.0))._settleRemainingS(None) == 0.0
    assert _positioning(_drop((2, 3, 0)), _Chute(100.0))._settleRemainingS(None) > 1.0  # doors open for the bottom
    assert _positioning(_drop(None), _Chute(100.0))._settleRemainingS(EXIT) > 1.0  # a door closes again


def test_nothing_waits_once_the_piece_has_fallen():
    p = _positioning(_drop((2, 3, 0), ago_s=2.5), _Chute(100.0))
    assert p._settleRemainingS(OTHER) == 0.0
