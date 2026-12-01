"""A long piece (e.g. a 1x8 plate) can still be mostly on the channel above
while its far end already reads in this channel's drop zone, deadlocking the
normal "wait for the drop zone to clear" gate forever. _dropZoneCount is how
the push-through fallback (flow.py's DROP_ZONE_DEADLOCK_S/
DROP_ZONE_PUSH_THROUGH_S) tells "the long piece is still the only thing
there" from "a second piece arrived behind it, so the first one passed"."""

from __future__ import annotations

from types import SimpleNamespace

from subsystems.feeder.pulse_perception.flow import PulsePerceptionFeeding

_DROP, _EXIT = 1, 2


def _feeder() -> PulsePerceptionFeeding:
    return PulsePerceptionFeeding.__new__(PulsePerceptionFeeding)


def _state(*zone_codes: int) -> SimpleNamespace:
    return SimpleNamespace(pieces=[SimpleNamespace(zone_code=z) for z in zone_codes])


def test_empty_drop_zone_counts_zero() -> None:
    assert _feeder()._dropZoneCount(_state()) == 0


def test_one_piece_in_the_drop_zone_counts_one() -> None:
    assert _feeder()._dropZoneCount(_state(_DROP)) == 1


def test_a_piece_elsewhere_on_the_channel_does_not_count() -> None:
    assert _feeder()._dropZoneCount(_state(_EXIT)) == 0


def test_two_pieces_in_the_drop_zone_count_two() -> None:
    # The signal that the first (long) piece has fully passed through: the
    # one following it is now visible in the same zone too.
    assert _feeder()._dropZoneCount(_state(_DROP, _DROP, _EXIT)) == 2
