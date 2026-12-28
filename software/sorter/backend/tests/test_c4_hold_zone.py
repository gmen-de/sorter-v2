"""A named HOLD zone on C4 lets the platter queue a third piece: one being
staged out of DROP parks in HOLD instead of jumping straight to PRECISE, so
PRECISE/EXIT can still hold an earlier piece. These tests pin the pieces of
``two_piece/flow.py`` that had to change (or had to be confirmed unchanged)
for that: ``_stageGap`` targeting HOLD when configured, the queue logic
already treating HOLD as "forward" with no code change, and the new zone's
label.
"""

from __future__ import annotations

import time
from collections import deque
from types import SimpleNamespace

from defs.known_object import ClassificationStatus, KnownObject
from piece_cycles import CycleRecorder
from piece_transport import ClassificationChannelTransport
from runtime_stats import RuntimeStatsCollector
from subsystems.classification_channel.two_piece import flow as two_piece
from subsystems.classification_channel.two_piece.flow import (
    TwoPieceClassificationChannel,
    _Phase,
    _TrackedPiece,
)
from subsystems.shared_variables import SharedVariables

import logging

_LOGGER = logging.getLogger("test_c4_hold_zone")


class _Worker:
    def __init__(self, obj: KnownObject | None) -> None:
        self.ctx = SimpleNamespace(known_object=obj, classify_started_at=0.0)
        self.emits = 0

    def emitKnownObject(self) -> None:
        self.emits += 1

    def abandonInFlightObject(self, reason: str) -> None:
        pass


def _channel() -> tuple[TwoPieceClassificationChannel, list[float]]:
    transport = ClassificationChannelTransport()
    shared = SharedVariables()
    shared.transport = transport
    ch = TwoPieceClassificationChannel.__new__(TwoPieceClassificationChannel)
    ch.transport = transport
    ch.shared = shared
    ch.logger = _LOGGER
    ch.gc = SimpleNamespace(logger=_LOGGER, runtime_stats=RuntimeStatsCollector())
    ch.ctx = SimpleNamespace(
        config=SimpleNamespace(
            discharge_center_tolerance_deg=2.0,
            discharge_max_move_output_deg=150.0,
            discharge_speed_usteps_per_s=1000,
            precise_center_tolerance_deg=2.0,
            precise_converge_speed_usteps_per_s=1000,
            multi_feed_confirm_reads=3,
        ),
        reset=lambda: None,
        known_object=None,
    )
    ch._pieces = {}
    ch._lost, ch._last_step_at, ch._turned_at = [], None, 0.0
    ch._rotation_started_at = 0.0
    ch._pair_until, ch._pair_group = 0.0, None
    ch._phase = _Phase.WAITING
    ch._eject_target = None
    ch._stage_target = None
    ch._phase_started_at = time.monotonic()
    ch.last_progress_at = time.monotonic()
    ch._multi_drop_streak = 0
    ch._multi_drop_last_ts = -1.0
    ch._multi_drop_seq = 0
    ch._recent_ejects = deque(maxlen=16)
    ch._bucket_hold_cycles = 0
    ch._cycles = CycleRecorder()
    ch._was_ready = False
    ch._ready_since = None
    moves: list[float] = []
    ch.startOutputMove = lambda deg, speed: moves.append(deg) or True
    return ch, moves


def _classified(part: str = "3001") -> KnownObject:
    obj = KnownObject(part_id=part, color_id="1")
    obj.classification_status = ClassificationStatus.classified
    return obj


def _piece(
    ch,
    track_id: int,
    now: float,
    *,
    gap: float,
    zone: int = two_piece._ZONE_PRECISE,
    obj: KnownObject | None = None,
    seen_ago: float = 0.0,
    age: float = 5.0,
) -> _TrackedPiece:
    tp = _TrackedPiece(track_id, _Worker(obj), now - age)
    tp.zone, tp.gap_to_exit, tp.last_seen = zone, gap, now - seen_ago
    tp.history.append((now - seen_ago, gap))
    tp.first_gap = gap
    if obj is not None:
        tp.capture_done = tp.result_applied = True
    ch._pieces[track_id] = tp
    return tp


def test_the_hold_zone_has_its_own_label() -> None:
    tp = _TrackedPiece(1, _Worker(None), 0.0)
    tp.zone = two_piece._ZONE_HOLD
    assert tp.where() == "in the holding buffer"


def test_a_piece_in_hold_is_forward_of_the_drop_zone() -> None:
    """The queue is zone-agnostic: ``_headPiece``/``_dropPiece`` already treat
    a HOLD piece as having left the drop zone, with no code change needed."""
    ch, _ = _channel()
    now = time.monotonic()
    in_hold = _piece(ch, 1, now, gap=200.0, zone=two_piece._ZONE_HOLD, obj=_classified())
    in_drop = _piece(ch, 2, now, gap=230.0, zone=two_piece._ZONE_DROP)
    assert ch._headPiece() is in_hold
    assert ch._dropPiece() is in_drop


def test_keep_on_limit_still_guards_a_piece_resting_in_hold() -> None:
    """``_keepOnLimit`` excludes only the drop zone, so a piece parked in HOLD
    already limits how far the platter may turn, same as one in PRECISE."""
    ch, _ = _channel()
    now = time.monotonic()
    _piece(ch, 1, now, gap=40.0, zone=two_piece._ZONE_HOLD, obj=_classified())
    limit = ch._keepOnLimit()
    assert limit == 40.0 - two_piece._KEEP_ON_MIN_GAP_DEG


def test_stage_gap_targets_the_hold_bands_actual_entry_when_the_channel_has_one() -> None:
    """HOLD is not adjacent to the exit (PRECISE and a free gap still sit
    between HOLD's end and the exit), so this can't be sized off
    ``gap_to_exit`` minus HOLD's own width — that would land the staged piece
    on HOLD's far edge instead of its entry. It must read the leading piece's
    own distance to HOLD's entry and carry that offset over."""
    ch, _ = _channel()
    now = time.monotonic()
    staged = _piece(ch, 1, now, gap=250.0, zone=two_piece._ZONE_DROP)
    ch._stage_target = staged
    ch.gc.perception_service = SimpleNamespace(
        channels=lambda: {4: SimpleNamespace(precise_sections=range(45), hold_sections=range(10))}
    )
    state = SimpleNamespace(
        exit_com_forward_to_hold_deg=20.0,
        exit_com_forward_to_precise_deg=120.0,  # must NOT be used: a hold band is configured
        pieces=(SimpleNamespace(com_forward_to_exit_deg=220.0),),
    )

    assert ch._stageGap(state) == 50.0


def test_stage_gap_falls_back_to_precise_without_a_hold_band() -> None:
    """Today's 2-piece machines (no ``hold_sections`` configured) keep aiming
    staging at PRECISE, unchanged."""
    ch, _ = _channel()
    now = time.monotonic()
    staged = _piece(ch, 1, now, gap=250.0, zone=two_piece._ZONE_DROP)
    ch._stage_target = staged
    ch.gc.perception_service = SimpleNamespace(
        channels=lambda: {4: SimpleNamespace(precise_sections=range(45), hold_sections=frozenset())}
    )
    state = SimpleNamespace(
        exit_com_forward_to_hold_deg=None,
        exit_com_forward_to_precise_deg=20.0,
        pieces=(SimpleNamespace(com_forward_to_exit_deg=220.0),),
    )

    assert ch._stageGap(state) == 50.0


def test_stage_gap_is_zero_without_any_band_configured() -> None:
    ch, _ = _channel()
    now = time.monotonic()
    staged = _piece(ch, 1, now, gap=200.0, zone=two_piece._ZONE_DROP)
    ch._stage_target = staged
    ch.gc.perception_service = SimpleNamespace(
        channels=lambda: {4: SimpleNamespace(precise_sections=frozenset(), hold_sections=frozenset())}
    )
    state = SimpleNamespace(
        exit_com_forward_to_hold_deg=None,
        exit_com_forward_to_precise_deg=None,
        pieces=(SimpleNamespace(com_forward_to_exit_deg=220.0),),
    )

    assert ch._stageGap(state) == 0.0


# --- ejecting must not skip precise ------------------------------------------
#
# Classify + chute-aim can finish well before a head staged into HOLD has
# physically travelled on to PRECISE (the band, and the gaps either side of
# it, add real distance a two-piece machine never had). Before this fix,
# _ejecting() aimed every eject move at the exit's centre regardless of where
# the target actually was, so a head still sitting in HOLD (or the gap before
# or after it) got carried straight to the exit in one move, never stopping
# in PRECISE at all.


def test_ejecting_converges_on_precise_first_when_the_target_is_still_in_hold() -> None:
    ch, moves = _channel()
    now = time.monotonic()
    speeds: list[int] = []
    ch.startOutputMove = lambda deg, speed: (moves.append(deg), speeds.append(speed), True)[-1]
    target = _piece(ch, 1, now, gap=160.0, zone=two_piece._ZONE_HOLD, obj=_classified())
    ch._eject_target = target
    ch._phase, ch._phase_started_at = _Phase.EJECTING, now
    state = SimpleNamespace(
        exit_com_forward_to_precise_deg=60.0,
        # Must NOT be used while the target is still short of precise: a much
        # bigger value than the precise gap would expose a fall-through to the
        # old exit-centring branch immediately.
        exit_com_forward_to_center_deg=220.0,
        pieces=(SimpleNamespace(com_forward_to_exit_deg=220.0),),
    )

    ch._ejecting(state, True, now)

    assert moves == [two_piece.C4_TRAVEL_SIGN * 60.0]
    assert speeds == [ch.ctx.config.precise_converge_speed_usteps_per_s]


def test_ejecting_stops_converging_once_precise_is_reached() -> None:
    """Within tolerance of precise's entry: no move yet (next tick's zone read
    will have caught up to PRECISE), but no jump to the exit either."""
    ch, moves = _channel()
    now = time.monotonic()
    target = _piece(ch, 1, now, gap=160.0, zone=two_piece._ZONE_NONE, obj=_classified())
    ch._eject_target = target
    ch._phase, ch._phase_started_at = _Phase.EJECTING, now
    state = SimpleNamespace(
        exit_com_forward_to_precise_deg=1.0,  # within precise_center_tolerance_deg (2.0)
        exit_com_forward_to_center_deg=180.0,
        pieces=(SimpleNamespace(com_forward_to_exit_deg=180.0),),
    )

    ch._ejecting(state, True, now)

    assert moves == []


def test_ejecting_centres_on_the_exit_once_the_target_reads_precise_or_exit() -> None:
    """Unchanged behaviour once the target has actually reached PRECISE or
    EXIT: the existing centring move fires, same as before this fix."""
    for zone in (two_piece._ZONE_PRECISE, two_piece._ZONE_EXIT):
        ch, moves = _channel()
        now = time.monotonic()
        target = _piece(ch, 1, now, gap=12.0, zone=zone, obj=_classified())
        ch._eject_target = target
        ch._phase, ch._phase_started_at = _Phase.EJECTING, now
        state = SimpleNamespace(
            exit_com_forward_to_precise_deg=0.0,
            exit_com_forward_to_center_deg=9.0,
            pieces=(SimpleNamespace(com_forward_to_exit_deg=9.0),),
        )

        ch._ejecting(state, True, now)

        assert moves == [two_piece.C4_TRAVEL_SIGN * 12.0], f"zone={zone}"


# --- staging alone must also target hold, not precise --------------------
#
# Before this fix, staging a piece out of drop with no head to eject aimed
# its own convergence move at PRECISE (state.exit_com_forward_to_precise_deg)
# and stopped on a 0.12s "drop clear" timer regardless of where that left the
# piece — HOLD was never a deliberate target there, only an accidental
# byproduct. A piece staged alone now converges on HOLD's entry the same way
# the combined eject+stage move does (_stageGap), so "park in hold" is a
# real goal in both paths, not only when a head happens to be ready too.


def test_staging_alone_targets_the_hold_bands_entry_when_the_channel_has_one() -> None:
    ch, moves = _channel()
    now = time.monotonic()
    speeds: list[int] = []
    ch.startOutputMove = lambda deg, speed: (moves.append(deg), speeds.append(speed), True)[-1]
    staged = _piece(ch, 1, now, gap=250.0, zone=two_piece._ZONE_NONE, obj=_classified())
    ch._stage_target = staged
    ch._phase, ch._phase_started_at = _Phase.STAGING, now
    ch.gc.perception_service = SimpleNamespace(
        channels=lambda: {4: SimpleNamespace(precise_sections=range(45), hold_sections=range(10))}
    )
    state = SimpleNamespace(
        in_drop=True,  # drop not clear yet: keep converging instead of stopping
        exit_com_forward_to_hold_deg=20.0,
        exit_com_forward_to_precise_deg=120.0,  # must NOT be used: a hold band is configured
        exit_com_forward_deg=220.0,
        pieces=(SimpleNamespace(com_forward_to_exit_deg=220.0),),
    )

    ch._staging(state, True, now)

    assert moves == [two_piece.C4_TRAVEL_SIGN * 50.0]
    assert speeds == [ch.ctx.config.precise_converge_speed_usteps_per_s]
