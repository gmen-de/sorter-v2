"""A configured exit bin is the discard: nothing falls past it. A classified
piece routed there is booked like any other bin's — it shows in the bin's
contents and syncs to Hive the same as a real category match — but it is kept
out of StudSphere, which never hears of this bin (see bin_contents.py). An
unrecognized piece or a multi-drop failure never had a real identity to
book anywhere, so it is still booked to no bin, same as before."""

from types import SimpleNamespace
from unittest.mock import patch

import subsystems.classification_channel.two_piece.channel_clear as channel_clear
import subsystems.distribution.exit_bin as exit_bin

RAW = {"layer_index": 1, "section_index": 0, "bin_index": 0}


class _Servo:
    def __init__(self, log, index):
        self.log, self.index, self.available, self.stopped = log, index, True, True

    def open(self):
        self.log.append(("open", self.index))
        return True

    def close(self):
        self.log.append(("close", self.index))
        return True


def _machine(*, enabled=True, homed=True):
    log: list = []
    section = SimpleNamespace(enabled=True, bins=[object()])
    layers = [SimpleNamespace(enabled=True, sections=[section]), SimpleNamespace(enabled=enabled, sections=[section])]
    chute = SimpleNamespace(
        homed=homed,
        stepper=None,
        isBinReachable=lambda address: True,
        moveToBinBlocking=lambda address, timeout_buffer_ms=0: log.append(("chute", address.layer_index)) or 10,
    )
    irl = SimpleNamespace(
        chute=chute,
        distribution_layout=SimpleNamespace(layers=layers),
        servos=[_Servo(log, 0), _Servo(log, 1)],
    )
    gc = SimpleNamespace(
        disable_servos=False,
        disable_chute=False,
        logger=SimpleNamespace(info=lambda *a: None, warning=lambda *a: None),
        runtime_stats=None,
    )
    return gc, irl, log


def test_a_sweep_aims_at_the_exit_bin_and_closes_only_its_door() -> None:
    gc, irl, log = _machine()
    with patch.object(channel_clear, "configuredExitBin", return_value=RAW):
        caught, problem = channel_clear._exitBinCatch(gc, irl, "[TEST]")
    assert (caught, problem) == ((1, 0, 0), None)
    assert log == [("chute", 1), ("open", 0), ("close", 1)]


def test_without_an_exit_bin_every_door_opens() -> None:
    gc, irl, log = _machine()
    with patch.object(channel_clear, "configuredExitBin", return_value=None):
        assert channel_clear._exitBinCatch(gc, irl, "[TEST]") == (None, None)
    assert log == [("open", 0), ("open", 1)]


def test_an_exit_bin_that_cannot_catch_moves_nothing() -> None:
    for machine, said in ((_machine(enabled=False), "switched off"), (_machine(homed=False), "not homed")):
        gc, irl, log = machine
        address, problem = exit_bin.aimAtExitBin(gc, irl, RAW)
        assert address is None and said in problem
        assert log == []


def test_what_goes_into_the_exit_bin_is_booked_to_no_bin() -> None:
    from subsystems.distribution import positioning as pos
    from subsystems.distribution.chute import BinAddress

    p = pos.Positioning.__new__(pos.Positioning)
    with patch.object(pos, "_configuredExitBin", return_value=RAW):
        assert p._isExitBin(BinAddress(1, 0, 0))
        assert not p._isExitBin(BinAddress(0, 0, 0))
    with patch.object(pos, "_configuredExitBin", return_value=None):
        assert not p._isExitBin(BinAddress(1, 0, 0))


def test_a_classified_piece_in_the_exit_bin_is_booked_like_any_other_bin() -> None:
    """A CLASSIFIED piece routed to the exit bin gets a real destination_bin,
    the same as any other bin — it is what makes the piece show up in the
    bin's contents and sync to Hive. An unrecognized piece or a multi-drop
    failure never had a real identity to book anywhere, so it keeps the old
    no-bin behaviour even when it lands in the exit bin."""
    from subsystems.distribution import positioning as pos
    from subsystems.distribution.chute import BinAddress
    from defs.known_object import ClassificationStatus, KnownObject

    p = pos.Positioning.__new__(pos.Positioning)
    p.logger = SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)
    p.gc = SimpleNamespace(disable_servos=True)
    p.event_queue = SimpleNamespace(put=lambda *a: None)
    p._door_select_started_at = 0.0
    p._pending_door_layer_index = 1

    def commit(status, address) -> KnownObject:
        piece = KnownObject(classification_status=status)
        p._pending_piece = piece
        p._pending_category_id = "misc"
        p._target_address = address
        with patch.object(pos, "_configuredExitBin", return_value=RAW):
            p._commitDoorSelectSuccess()
        return piece

    classified = commit(ClassificationStatus.classified, BinAddress(1, 0, 0))
    assert classified.destination_bin == (1, 0, 0)

    for status in (ClassificationStatus.multi_drop_fail, ClassificationStatus.not_found, ClassificationStatus.unknown):
        unbooked = commit(status, BinAddress(1, 0, 0))
        assert unbooked.destination_bin is None

    other = commit(ClassificationStatus.classified, BinAddress(0, 0, 0))
    assert other.destination_bin == (0, 0, 0)


def test_positioning_holds_the_piece_while_the_exit_bin_cannot_catch() -> None:
    from subsystems.distribution import positioning as pos
    from subsystems.distribution.states import DistributionState

    p = pos.Positioning.__new__(pos.Positioning)
    p.gc = SimpleNamespace(runtime_stats=None)
    p.logger = SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)
    p._setOccupancyState = lambda state: None
    p._exitBin = lambda: (None, "layer 3 is switched off")
    p._openAllDoorsForPassthrough = lambda: (_ for _ in ()).throw(AssertionError("opened"))

    state = p._passthrough(object(), "misc", reason="test", occupancy_state="x")

    assert state == DistributionState.IDLE
