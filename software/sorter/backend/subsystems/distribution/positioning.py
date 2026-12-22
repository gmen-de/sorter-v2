import time
import queue
import random
import threading
from typing import Optional
import server.shared_state as shared_state
from states.base_state import BaseState
from subsystems.shared_variables import SharedVariables
from .states import DistributionState
from .chute import Chute, BinAddress
from .exit_bin import (
    EXIT_BIN_UNAVAILABLE_INCIDENT_KIND,
    raiseExitBinIncident,
    resolveExitBin,
)
from irl.bin_layout import DistributionLayout, Bin, extractCategories
from irl.config import IRLInterface
from global_config import GlobalConfig
from sorting_profile import SortingProfile, MISC_CATEGORY
from bin_layout_store import set_bin_categories
import db
from defs.events import PauseCommandData, PauseCommandEvent
from defs.known_object import ClassificationStatus, PieceStage, notePieceProblem
from hardware.fault import HardwareFault
from utils.event import knownObjectToEvent


SERVO_BUS_OFFLINE_TITLE = "Servo bus offline"
DISTRIBUTION_SERVO_BUS_OFFLINE_INCIDENT_KIND = "distribution_servo_bus_offline"
DISTRIBUTION_NO_BIN_AVAILABLE_INCIDENT_KIND = "distribution_no_bin_available"
# A door still moving refuses a new command, so the doors for the next piece
# are set only once every flap has stopped; after this long, set them anyway.
DOORS_STOP_WAIT_S = 2.0
# The chute counts as already standing on a bin when it is this close to it.
SAME_BIN_TOLERANCE_DEG = 1.5


# A part is large when its material is at least this big (Hive's volume_mm3): a
# 2 x 2 plate is 640, a 1 x 4 plate with a tow ball 680, a 1 x 1 x 3 brick 1250.
LARGE_MATERIAL_MM3 = 1000.0
# The same for a part Hive has only a box for; a box is mostly air.
LARGE_BOX_AIR_MM3 = 4000.0


def _incidentHandlingOff(kind: str) -> bool:
    try:
        from toml_config import incidentHandlingOff

        return bool(incidentHandlingOff(kind))
    except Exception:
        return False


def _allowMultiCategoryBins() -> bool:
    try:
        from toml_config import getBinAssignmentConfig

        return bool(
            getBinAssignmentConfig().get("allow_multiple_categories_per_bin", False)
        )
    except Exception:
        return False


def _configuredExitBin() -> Optional[dict]:
    try:
        from bin_layout_store import get_exit_bin

        return get_exit_bin()
    except Exception:
        return None


def _persistBinCategories(layout: DistributionLayout) -> None:
    # Runs on the control loop, so the write runs on the database writer
    # thread. The in-memory layout already carries the assignment, and every
    # call writes the full layout, so a failed write is repaired by the next.
    categories = extractCategories(layout)
    db.defer("set_bin_categories", lambda: set_bin_categories(categories))


class Positioning(BaseState):
    def __init__(
        self,
        irl: IRLInterface,
        gc: GlobalConfig,
        shared: SharedVariables,
        chute: Chute,
        layout: DistributionLayout,
        sorting_profile: SortingProfile,
        event_queue: queue.Queue,
    ):
        super().__init__(irl, gc)
        self.shared = shared
        self.chute = chute
        self.layout = layout
        self.sorting_profile = sorting_profile
        self.event_queue = event_queue
        self._phase: str = "init"
        self._target_address: BinAddress | None = None
        self._door_servo_index: int | None = None
        self._doors_wait_since: float | None = None
        self._state_entered_at: float = 0.0
        self._moving_started_at: float = 0.0
        self._piece = None
        self._occupancy_state: str | None = None
        self._blocked_layers: set[int] = set()
        self._servo_offline_layers: set[int] = set()
        self._servo_bus_pause_enqueued: bool = False
        # A position check runs on a thread before the move that falls due.
        self._check_done = threading.Event()
        # Door selection runs on a thread too, so a backend whose gate
        # commands block until physically confirmed (e.g. the Waveshare BLE
        # servos) doesn't serialize with the chute move the way it would if
        # called inline — see _startDoorSelectAsync(). The piece's physical
        # release still waits on both _isDoorServoStopped() and
        # chute.stepper.stopped in the "moving" phase regardless of how/when
        # either command was issued, so this is purely a speed change.
        self._door_select_done = threading.Event()
        self._door_select_result: bool | None = None
        self._pending_door_layer_index: int | None = None
        self._door_select_started_at: float = 0.0
        self._phase_after_door_select: str = "moving"
        self._pending_piece = None
        self._pending_category_id: str | None = None
        # A move held back until the piece before has fallen clear.
        self._settle_pending: tuple | None = None

    def _setOccupancyState(self, state_name: str) -> None:
        if self._occupancy_state == state_name:
            return
        prev_state = self._occupancy_state
        self._occupancy_state = state_name
        self.gc.runtime_stats.observeStateTransition(
            "distribution.occupancy",
            prev_state,
            state_name,
        )

    def step(self) -> Optional[DistributionState]:
        now = time.monotonic()

        if self._phase == "init":
            if self.chute.checking:
                # One left running when this state was last cleaned up.
                self._setOccupancyState("positioning.check_chute_position")
                return None
            if not self._doorsStopped(now):
                self._setOccupancyState("positioning.wait_doors_stopped")
                return None
            # Fresh evaluation per piece — an earlier transient servo
            # glitch must not permanently disable a layer.
            self._blocked_layers.clear()
            self._servo_offline_layers.clear()
            self._setOccupancyState("positioning.select_target_bin")
            self._state_entered_at = now
            transport = self.shared.transport
            piece = (
                transport.getPieceForDistributionPositioning()
                if transport is not None
                else None
            )
            if piece is None:
                self.logger.warn("Positioning: no piece ready for distribution")
                self._setOccupancyState("positioning.wait_piece_for_distribution")
                return DistributionState.IDLE
            self.shared.distribution_positioned_uuid = piece.uuid

            if piece.too_big:
                # Oversize for any real bin — send it down the center of the
                # chute to the misc bottom bin, or the configured exit bin if
                # one is set. Never claims a real category bin, never raises
                # a no-bin incident.
                return self._passthrough(
                    piece,
                    MISC_CATEGORY,
                    reason=f"piece {piece.uuid} is too big ({piece.max_dimension_mm}mm)",
                    occupancy_state="positioning.passthrough_too_big",
                )

            if piece.part_id is not None:
                category_id = self.sorting_profile.getCategoryIdForPart(piece.part_id, piece.color_id)
            else:
                category_id = MISC_CATEGORY
            # High-value override: a piece whose Hive moving-average price
            # clears the profile's high_value_routing threshold is rerouted into
            # the configured category (e.g. Yellow/Orange Tiles), so it lands in
            # that category's bin regardless of its normal classification.
            high_value_category = self.sorting_profile.highValueCategoryId(piece.moving_avg_price)
            if high_value_category is not None:
                self.logger.info(
                    f"Positioning: piece {piece.uuid} ({piece.part_id}) moving-avg "
                    f"${piece.moving_avg_price} clears high-value threshold — routing to "
                    f"category {high_value_category} (was {category_id})"
                )
                category_id = high_value_category
                piece.high_value_routed = True
            # Inventory routing: a piece absent from the active .bsx (resolved at
            # classification time via a live BrickLink-id lookup) routes within the
            # parallel not-in-inventory bin pool, sub-sorted by its normal category.
            # Everyone else routes among the normal bins; the pools never mix.
            route_not_in_inventory = piece.not_in_inventory is True
            if route_not_in_inventory:
                self.logger.info(
                    f"Positioning: piece {piece.uuid} ({piece.part_id}) not in active "
                    f"inventory — routing within not-in-inventory bins as {category_id}"
                )
            if getattr(self.shared, "bucket_passthrough_hold", False):
                # The classification channel lost an unrouted multi-drop piece
                # and it may still be riding the platter, about to fall the next
                # time the channel turns. Closing a layer door now would catch
                # that piece in this bin. Everything goes to the bucket until the
                # channel says it is clean again.
                self.logger.warning(
                    f"Positioning: unrouted piece loose on the classification channel — "
                    f"piece {piece.uuid} passes through to the bucket instead of claiming a bin"
                )
                if piece.part_id is not None:
                    notePieceProblem(
                        piece,
                        "bucket_hold",
                        "Went to misc instead of its bin: a double-feed piece the camera lost was "
                        "still loose on the channel, so this piece was diverted (not sorted) until "
                        "it had had a couple of turns to fall clear.",
                    )
                return self._passthrough(
                    piece,
                    category_id,
                    reason=f"piece {piece.uuid} unrouted and loose on the classification channel",
                    occupancy_state="positioning.passthrough_loose_piece",
                )

            by_shape = getattr(self.sorting_profile, "sortsByShape", False) is True
            address = self._trainingBinAddress()
            if address is None:
                address, _ = self._findOrAssignBinForCategory(
                    category_id,
                    not_in_inventory=route_not_in_inventory,
                    piece_max_mm=piece.max_dimension_mm,
                    one_category_per_bin=by_shape,
                    size_class=self._pieceSizeClass(piece) if by_shape else None,
                )
            if address is None and self._servo_bus_pause_enqueued:
                # Fatal: the servo bus is offline, so every layer is
                # unusable. ``_findOrAssignBinForCategory`` already set
                # the red banner and enqueued a pause — do NOT fall
                # through to the passthrough path, which would silently
                # send this piece to the discard bucket.
                return DistributionState.IDLE
            if address is None:
                # MISC is the intentional reject/default category. It should
                # pass through to the bottom tray without claiming a real bin
                # and without raising the operator no-bin incident.
                # An auto profile runs out of bins on purpose: what has none
                # goes to the exit bin without stopping the machine.
                if (
                    not by_shape
                    and category_id != MISC_CATEGORY
                    and not self._consumeNoBinPassthroughApproval(piece)
                    and self._raiseNoBinAvailableIncident(piece, category_id)
                ):
                    self._setOccupancyState("positioning.no_bin_incident")
                    return DistributionState.IDLE
                # Pass-through: no bin available for this category. Falls
                # through to the bottom tray (or the configured exit bin).
                self._raiseBinsFullAlert(category_id)
                return self._passthrough(
                    piece,
                    category_id,
                    reason=f"no bin for category {category_id}",
                    occupancy_state="positioning.passthrough_no_bin",
                )

            if self._exceedsLayerMaxDimension(piece, address.layer_index):
                # The piece fits a real bin by category, but is physically too
                # large for that bin's layer. Reroute it to the misc bottom bin
                # (or the configured exit bin) and mark why.
                layer_max = self._layerMaxDimensionMm(address.layer_index)
                piece.too_big_for_layer = True
                piece.intended_layer_index = address.layer_index
                return self._passthrough(
                    piece,
                    MISC_CATEGORY,
                    reason=(
                        f"piece {piece.uuid} ({piece.max_dimension_mm}mm) exceeds "
                        f"layer {address.layer_index} limit ({layer_max}mm)"
                    ),
                    occupancy_state="positioning.passthrough_too_big_for_layer",
                )

            self._beginBinMove(piece, category_id, address)
            return None

        if self._phase == "settle_wait":
            self._setOccupancyState("positioning.wait_settle")
            pending = self._settle_pending
            if pending is None:
                self._phase = "init"
                return None
            if pending[0] == "bin":
                _kind, piece, category_id, address = pending
                if self._settleRemainingS(address) > 0.0:
                    return None
                self._settle_pending = None
                self._beginBinMove(piece, category_id, address, settled=True)
                return None
            _kind, piece, category_id, reason, occupancy_state = pending
            if self._settleRemainingS(None) > 0.0:
                return None
            self._settle_pending = None
            return self._passthrough(
                piece, category_id, reason=reason, occupancy_state=occupancy_state, settled=True
            )

        if self._phase == "selecting_door":
            self._setOccupancyState("positioning.selecting_door")
            if not self._door_select_done.is_set():
                return None
            if not self._door_select_result:
                return self._handleDoorSelectFailure()
            self._commitDoorSelectSuccess()
            # The chute move was already started in "init"; only now (door
            # confirmed) do we let the state machine actually land on
            # "moving" (or "start_chute" if the chute had refused and needs
            # the existing retry-once-stopped dance) — never skipping ahead
            # of a confirmed door, same safety property as before, just with
            # the chute's own travel time already partly spent waiting.
            self._phase = self._phase_after_door_select
            return None

        if self._phase == "selecting_door_before_check":
            self._setOccupancyState("positioning.selecting_door")
            if not self._door_select_done.is_set():
                return None
            if not self._door_select_result:
                return self._handleDoorSelectFailure()
            self._commitDoorSelectSuccess()
            if self.chute.positionCheckDue():
                self._startPositionCheck()
            else:
                self._startChuteMove()
                self._moving_started_at = time.monotonic()
            return None

        if self._phase == "start_chute":
            if self.chute.stepper.stopped:
                self._startChuteMove()
                self._moving_started_at = time.monotonic()
            return None

        if self._phase == "checking":
            self._setOccupancyState("positioning.check_chute_position")
            if not self._check_done.is_set():
                return None
            # A failed check leaves the chute unhomed, and the stall monitor
            # holds the machine until it is homed; the piece then goes on.
            self._phase = "wait_homed"

        if self._phase == "wait_homed":
            if not self.chute.homed:
                return None
            self._startChuteMove()
            self._moving_started_at = time.monotonic()
            return None

        if self._phase == "moving":
            self._setOccupancyState("positioning.wait_servo_and_chute_motion")
            chute_stopped = self.chute.stepper.stopped
            servo_stopped = self._isDoorServoStopped()
            if not chute_stopped or not servo_stopped:
                return None
            verify = getattr(self.chute, "verifyArrival", None)
            if verify is not None:
                verify()
            self.shared.set_chute_motion(False, target_bin=self._target_address)
            if self._piece is not None and self._piece.distribution_positioned_at is None:
                self._piece.distribution_positioned_at = time.time()
            move_ms = (now - self._moving_started_at) * 1000
            total_ms = (now - self._state_entered_at) * 1000
            if self.gc.disable_servos:
                self.logger.info(f"Positioning: complete (chute={move_ms:.0f}ms, total={total_ms:.0f}ms)")
            else:
                self.logger.info(f"Positioning: complete (servo+chute={move_ms:.0f}ms, total={total_ms:.0f}ms)")
            return DistributionState.READY

        return None

    def _startPositionCheck(self) -> None:
        self.logger.info("Positioning: checking the chute's position first")
        self._phase = "checking"
        self._check_done.clear()

        def run() -> None:
            try:
                self.chute.checkPosition()
            except Exception as e:
                self.chute.markUnhomed(f"position check: {e}")
                self.logger.error(f"Positioning: the chute's position check failed: {e}")
            finally:
                self._check_done.set()

        threading.Thread(target=run, daemon=True, name="chute-position-check").start()

    def _startDoorSelectAsync(self, target_layer_index: int) -> None:
        """Run _selectDoor() on a background thread instead of blocking the
        main loop on it. For the PCA9685 backend _selectDoor() already
        returns almost instantly (its open()/close() are fire-and-forget), so
        this costs nothing there. For the Waveshare BLE servo backend,
        open()/close() block until the firmware's position/load-verified
        response comes back over BLE — without this, _selectDoor()'s own
        loop over every usable layer's servo would serialize with (and
        precede) the chute move instead of overlapping it. _selectDoor()
        itself is unchanged: same _markLayerUnavailable() calls, same
        meaning of its return value — only where it runs changes.
        """
        self._pending_door_layer_index = target_layer_index
        self._door_select_done = threading.Event()
        self._door_select_result = None
        self._door_select_started_at = time.monotonic()

        def run() -> None:
            try:
                self._door_select_result = self._selectDoor(target_layer_index)
            except Exception as exc:
                self.logger.error(f"Positioning: door selection failed: {exc}")
                self._door_select_result = False
            finally:
                self._door_select_done.set()

        threading.Thread(target=run, daemon=True, name="door-select").start()

    def _handleDoorSelectFailure(self) -> DistributionState:
        # Same handling _selectDoor()'s caller always had, just reached from
        # the async phases below instead of inline. The chute may already be
        # moving toward this now-abandoned target (started in parallel with
        # the door-select thread) — leave it be rather than interrupting a
        # stepper move mid-flight: harmless, since the piece's physical
        # release in the "moving" phase can never happen without a confirmed
        # door, and the next attempt's moveToBin() corrects the position
        # regardless (retrying via "start_chute" if the stepper is still busy).
        layer_index = self._pending_door_layer_index
        self.logger.warning(
            f"Positioning: layer {layer_index} is unavailable for distribution, retrying with remaining layers"
        )
        usable_count = sum(
            1
            for li, layer in enumerate(self.layout.layers)
            if getattr(layer, "enabled", True) and li not in self._blocked_layers
        )
        if usable_count == 0 and self._allEnabledLayersServoOffline():
            self._raiseServoBusOfflineAlert("no layer servo responded during door selection")
        return DistributionState.IDLE

    def _commitDoorSelectSuccess(self) -> None:
        door_select_ms = (time.monotonic() - self._door_select_started_at) * 1000
        self.logger.info(f"Positioning: door selected in {door_select_ms:.0f}ms")
        piece = self._pending_piece
        category_id = self._pending_category_id
        address = self._target_address
        assert piece is not None and address is not None
        piece.stage = PieceStage.distributing
        piece.distributing_at = time.time()
        piece.distribution_target_selected_at = piece.distributing_at
        piece.category_id = category_id
        piece.drop_layer_index = address.layer_index
        piece.drop_address = (address.layer_index, address.section_index, address.bin_index)
        # The exit bin is the discard, but a CLASSIFIED piece routed there is
        # booked like any other bin — it shows in the bin's contents and syncs
        # to Hive the same as a real category match; only StudSphere is kept
        # from hearing of this bin (see bin_contents.py). An unrecognized
        # piece or a multi-drop failure never had a real identity to book
        # anywhere, so it still gets no bin, same as before.
        is_exit_bin = self._isExitBin(address)
        unbookable = is_exit_bin and piece.classification_status != ClassificationStatus.classified
        piece.destination_bin = (
            None if unbookable else (address.layer_index, address.section_index, address.bin_index)
        )
        piece.updated_at = time.time()
        self._piece = piece
        self.event_queue.put(knownObjectToEvent(piece))
        if not self.gc.disable_servos:
            self._door_servo_index = self._pending_door_layer_index

    def _isExitBin(self, address: BinAddress) -> bool:
        raw = _configuredExitBin()
        return raw is not None and (raw["layer_index"], raw["section_index"], raw["bin_index"]) == (
            address.layer_index,
            address.section_index,
            address.bin_index,
        )

    def _startChuteMove(self) -> None:
        assert self._target_address is not None
        self.shared.set_chute_motion(True, target_bin=self._target_address)
        if self._piece is not None and self._piece.distribution_motion_started_at is None:
            self._piece.distribution_motion_started_at = time.time()
        estimated_ms = self.chute.moveToBin(self._target_address)
        if estimated_ms is None:
            # The board refused the move because the chute was still moving.
            # Sending it again once the chute stops keeps the piece from
            # dropping wherever the chute happens to be.
            self.logger.warning("Positioning: chute refused the move; resending once it stops")
            self._phase = "start_chute"
            return
        self.logger.info(
            f"Positioning: chute move started (est_ms={estimated_ms})"
        )
        self._phase = "moving"

    def cleanup(self) -> None:
        super().cleanup()
        target_address = self._target_address
        self._phase = "init"
        self._target_address = None
        self._door_servo_index = None
        self._state_entered_at = 0.0
        self._moving_started_at = 0.0
        self._piece = None
        self._pending_piece = None
        self._pending_category_id = None
        self._pending_door_layer_index = None
        self._settle_pending = None
        self.shared.set_chute_motion(False, target_bin=target_address)

    def _layerMaxDimensionMm(self, layer_index: int) -> Optional[float]:
        layers = getattr(self.layout, "layers", [])
        if 0 <= layer_index < len(layers):
            value = getattr(layers[layer_index], "max_dimension_mm", None)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                return float(value)
        return None

    @staticmethod
    def _pieceSizeClass(piece) -> str:
        """"large" or "small". A part is large when the material in it is:
        Hive's own volume (mm3) at or above ``LARGE_MATERIAL_MM3``. A thin
        part with a big box around it (a door, a plate with a clip) is small.
        With no volume known the box around it stands in, at a bigger
        threshold since a box is mostly air, and with no measurements at all
        a guess from the stud count in the name. Unknown counts as small."""
        from resort_profile import boxVolumeMm3, estimateBoxMm3

        metadata = getattr(piece, "piece_metadata", None)
        dims = metadata.get("dimensions") if isinstance(metadata, dict) else None
        volume = dims.get("volume_mm3") if isinstance(dims, dict) else None
        if isinstance(volume, (int, float)) and not isinstance(volume, bool) and volume > 0:
            return "large" if volume >= LARGE_MATERIAL_MM3 else "small"
        box = boxVolumeMm3(metadata)
        if box is None:
            box = estimateBoxMm3(getattr(piece, "part_name", None))
        return "large" if box is not None and box >= LARGE_BOX_AIR_MM3 else "small"

    def _fitsLayerLimit(self, piece_max_mm: Optional[float], layer_index: int) -> bool:
        """False when the piece is measured and wider than the layer takes.
        Unmeasured pieces fit everywhere."""
        layer_max = self._layerMaxDimensionMm(layer_index)
        if layer_max is None or not isinstance(piece_max_mm, (int, float)) or isinstance(piece_max_mm, bool):
            return True
        return float(piece_max_mm) <= layer_max

    def _exceedsLayerMaxDimension(self, piece, layer_index: int) -> bool:
        layer_max = self._layerMaxDimensionMm(layer_index)
        if layer_max is None:
            return False
        piece_max = piece.max_dimension_mm
        if not isinstance(piece_max, (int, float)):
            return False
        return float(piece_max) > layer_max

    def _isLayerUsable(self, layer_index: int) -> bool:
        """Check whether this layer is currently usable for a sort move.

        Historical behavior added a layer to ``_blocked_layers`` on the
        first transient servo hiccup and *never* removed it, which in
        practice meant one flaky heartbeat permanently disabled the
        layer until a restart. Now we always check the servo's live
        ``available`` state; ``_blocked_layers`` still acts as a fast
        no-op gate but gets cleared automatically once the servo reports
        healthy again.
        """
        if self.gc.disable_servos:
            return True
        if layer_index >= len(self.irl.servos):
            self._markLayerUnavailable(layer_index, "no servo configured for this layer")
            return False
        servo_available = bool(getattr(self.irl.servos[layer_index], "available", True))
        if not servo_available:
            self._servo_offline_layers.add(layer_index)
            self._markLayerUnavailable(layer_index, "its servo backend is offline")
            return False
        if not bool(getattr(self.irl.servos[layer_index], "is_calibrated", True)):
            # Uncalibrated PWM servos are skipped so pieces are never routed to a
            # door that cannot safely move. Logged at debug (not warning) because
            # this state persists until the operator calibrates the layer, and
            # _blocked_layers may reset per-step — a warning would spam the log.
            self.logger.debug(
                f"Positioning: skipping layer {layer_index} — servo not calibrated"
            )
            return False
        if layer_index in self._blocked_layers:
            # Servo has recovered — clear the cached block so positioning
            # starts considering this layer again.
            self._blocked_layers.discard(layer_index)
            self._servo_offline_layers.discard(layer_index)
            self.logger.info(
                f"Positioning: layer {layer_index} servo is back online, re-enabling"
            )
        # A healthy servo read means the Waveshare bus is talking again, so
        # clear any stale servo-bus banner regardless of whether the layer
        # was previously in the local block list. (The block list is
        # per-step and may have just been reset at the top of ``step``.)
        self._clearServoBusOfflineAlertIfOwned()
        return True

    def _markLayerUnavailable(self, layer_index: int, reason: str) -> None:
        if layer_index in self._blocked_layers:
            return
        self._blocked_layers.add(layer_index)
        self.logger.warning(
            f"Positioning: disabling layer {layer_index} temporarily because {reason}"
        )

    def _doorsStopped(self, now: float) -> bool:
        if self.gc.disable_servos:
            return True
        for index, servo in enumerate(self.irl.servos):
            try:
                moving = bool(getattr(servo, "available", True)) and not servo.stopped
            except Exception:
                moving = False  # an unreachable servo is _isLayerUsable's to judge
            if not moving:
                continue
            if self._doors_wait_since is None:
                self._doors_wait_since = now
            if now - self._doors_wait_since < DOORS_STOP_WAIT_S:
                return False
            self.logger.warning(
                f"Positioning: layer {index} door still reports moving after "
                f"{DOORS_STOP_WAIT_S:.0f} s; setting the doors anyway"
            )
            break
        self._doors_wait_since = None
        return True

    def _isDoorServoStopped(self) -> bool:
        if self._door_servo_index is None:
            return True
        try:
            return self.irl.servos[self._door_servo_index].stopped
        except Exception as exc:
            # Unknown is not stopped: keep waiting instead of dropping the piece
            # behind a flap in an unknown place.
            self._markLayerUnavailable(
                self._door_servo_index,
                f"servo stop check failed: {exc}",
            )
            return False

    def _raiseBinsFullAlert(self, category_id: str) -> None:
        return

    def _consumeNoBinPassthroughApproval(self, piece) -> bool:
        consumer = getattr(shared_state, "consumeDistributionNoBinPassthrough", None)
        if not callable(consumer):
            return False
        try:
            return bool(consumer(getattr(piece, "uuid", None)))
        except Exception:
            return False

    def _raiseNoBinAvailableIncident(self, piece, category_id: str) -> bool:
        """Publish no-bin as an explicit operator incident.

        When this incident kind is disabled, the legacy passthrough path below
        remains available as an intentional operating choice.
        """
        piece_uuid = str(getattr(piece, "uuid", "") or "")
        return self._publishDistributionIncident(
            DISTRIBUTION_NO_BIN_AVAILABLE_INCIDENT_KIND,
            detail=f"No bin is available for category {category_id}.",
            severity="warning",
            role="distribution_no_bin",
            channel_label="Distribution",
            category_id=str(category_id),
            piece_uuid=piece_uuid,
            piece_short=piece_uuid[:8],
            part_id=getattr(piece, "part_id", None),
            color_id=getattr(piece, "color_id", None),
            resolution="operator_assign_bin_or_clear_to_approve_one_shot_passthrough",
            operator_message=(
                "No matching bin is available. Assign a bin, free capacity, or clear the incident to pass this piece through once."
            ),
        )

    def _allEnabledLayersServoOffline(self) -> bool:
        """True iff every enabled layer's servo is currently flagged as
        offline. Used to separate the fatal servo-bus case from a soft
        one-layer failure.
        """
        if self.gc.disable_servos:
            return False
        enabled_indices = [
            li
            for li, layer in enumerate(self.layout.layers)
            if getattr(layer, "enabled", True)
        ]
        if not enabled_indices:
            return False
        for li in enabled_indices:
            if li >= len(self.irl.servos):
                # Treat missing entries as offline so a half-configured
                # machine trips the alert too.
                continue
            if bool(getattr(self.irl.servos[li], "available", True)):
                return False
        return True

    def _raiseServoBusOfflineAlert(self, detail: str) -> None:
        """Fatal: the Waveshare bus is unreachable so no piece can be
        routed. Sets the red banner once, records the fault timestamp in
        runtime_stats, and pauses the controller. Cleared only when a
        servo comes back online via ``_isLayerUsable``.
        """
        self._publishDistributionIncident(
            DISTRIBUTION_SERVO_BUS_OFFLINE_INCIDENT_KIND,
            detail=detail,
            severity="critical",
            role="distribution_servo_bus",
            channel_label="Servo Bus",
            offline_layers=sorted(self._servo_offline_layers),
        )
        if self._servo_bus_pause_enqueued:
            return
        self._servo_bus_pause_enqueued = True
        message = (
            f"{detail[:1].upper()}{detail[1:]}. "
            "Check the servo bus's USB cable and power, then press Resume."
        )
        self.logger.error(f"{SERVO_BUS_OFFLINE_TITLE}: {message}")
        try:
            self.gc.runtime_stats.observeBlockedReason(
                "distribution", "servo_bus_offline"
            )
            self.gc.runtime_stats.setServoBusOffline()
        except Exception:
            pass
        try:
            with shared_state.hardware_lifecycle_lock:
                shared_state.setHardwareStatus(
                    error=HardwareFault(SERVO_BUS_OFFLINE_TITLE, message)
                )
        except Exception:
            pass
        try:
            if shared_state.command_queue is not None:
                shared_state.command_queue.put(
                    PauseCommandEvent(tag="pause", data=PauseCommandData())
                )
        except Exception:
            pass

    def _targetAddressPayload(self) -> dict | None:
        if self._target_address is None:
            return None
        return {
            "layer_index": int(self._target_address.layer_index),
            "section_index": int(self._target_address.section_index),
            "bin_index": int(self._target_address.bin_index),
        }

    def _publishDistributionIncident(
        self,
        kind: str,
        *,
        detail: str,
        severity: str,
        role: str,
        channel_label: str,
        **extra,
    ) -> bool:
        if _incidentHandlingOff(kind):
            return False
        runtime_stats = getattr(self.gc, "runtime_stats", None)
        if runtime_stats is None or not hasattr(runtime_stats, "setActiveIncident"):
            return False
        active = None
        if hasattr(runtime_stats, "activeIncident"):
            try:
                active = runtime_stats.activeIncident()
            except Exception:
                active = None
        if isinstance(active, dict):
            if active.get("kind") == kind:
                return True
            return True
        incident = {
            "kind": kind,
            "severity": severity,
            "status": "waiting_for_operator",
            "awaiting_operator": True,
            "scope": "distribution",
            "channel": "distribution",
            "role": role,
            "channel_label": channel_label,
            "triggered_at": time.time(),
            "detail": detail,
        }
        incident.update(extra)
        runtime_stats.setActiveIncident(incident)
        return True

    def _clearDistributionIncident(self, kind: str) -> None:
        runtime_stats = getattr(self.gc, "runtime_stats", None)
        if runtime_stats is None or not hasattr(runtime_stats, "activeIncident"):
            return
        try:
            active = runtime_stats.activeIncident()
        except Exception:
            active = None
        if (
            isinstance(active, dict)
            and active.get("kind") == kind
            and hasattr(runtime_stats, "clearActiveIncident")
        ):
            runtime_stats.clearActiveIncident(kind=kind)

    def _clearServoBusOfflineAlertIfOwned(self) -> None:
        try:
            with shared_state.hardware_lifecycle_lock:
                err = shared_state.hardware_error
                if err is not None and err["title"] == SERVO_BUS_OFFLINE_TITLE:
                    shared_state.setHardwareStatus(clear_error=True)
        except Exception:
            pass
        self._servo_bus_pause_enqueued = False
        self._clearDistributionIncident(DISTRIBUTION_SERVO_BUS_OFFLINE_INCIDENT_KIND)
        try:
            self.gc.runtime_stats.clearServoBusOffline()
        except Exception:
            pass

    def _exitBin(self) -> tuple[Optional[BinAddress], Optional[str]]:
        """The operator-configured EXIT bin and, when it cannot be used, why.
        (None, None) when none is configured: the discard is then the chute's
        open bottom."""
        raw = _configuredExitBin()
        if raw is None:
            return None, None
        return resolveExitBin(raw, self.layout, self.chute, self._isLayerUsable)

    def _chuteIsAt(self, address: BinAddress) -> bool:
        """The chute already stands on this bin (so aiming at it moves nothing)."""
        try:
            if not self.chute.homed or self.chute.positionCheckDue():
                return False
            target = self.chute.getAngleForBin(address)
            if target is None:
                return False
            gap = abs(float(self.chute.current_angle) - float(target)) % 360.0
            return min(gap, 360.0 - gap) <= SAME_BIN_TOLERANCE_DEG
        except Exception:
            return False

    def _settleRemainingS(self, address: Optional[BinAddress]) -> float:
        """How much longer the chute and the doors must stay still for the
        piece dropped before to fall clear: 0 when nothing has to move for the
        next one. It goes to the same bin as the last drop and the chute still
        stands there, or it falls to the open bottom as the last one did."""
        last = getattr(self.shared, "chute_last_drop", None)
        if not last:
            return 0.0
        remaining = float(last["at"]) + float(last["settle_ms"]) / 1000.0 - time.time()
        if remaining <= 0.0:
            return 0.0
        if address is None:
            return 0.0 if last.get("address") is None else remaining
        target = (address.layer_index, address.section_index, address.bin_index)
        if last.get("address") == target and self._chuteIsAt(address):
            return 0.0
        return remaining

    def _beginBinMove(self, piece, category_id: str, address: BinAddress, settled: bool = False) -> None:
        """Start routing ``piece`` toward ``address`` -- the shared tail end
        of both normal category routing and ``_passthrough``'s exit-bin
        branch. Piece-stamping (stage, category, destination_bin) stays
        deferred until door selection actually succeeds
        (``_commitDoorSelectSuccess``).

        Door selection runs on a background thread (_startDoorSelectAsync)
        instead of blocking here, so a backend whose gate commands block
        until physically confirmed (the Waveshare BLE servos) doesn't
        serialize with the chute move the way it would if called inline —
        see the "selecting_door" phase for the safety argument.
        """
        if not settled and self._settleRemainingS(address) > 0.0:
            self.logger.info(
                f"Positioning: bin layer={address.layer_index}, section={address.section_index}, "
                f"bin={address.bin_index} needs the chute to move; waiting for the last piece to fall clear"
            )
            self._settle_pending = ("bin", piece, category_id, address)
            self._phase = "settle_wait"
            self._setOccupancyState("positioning.wait_settle")
            return
        self.logger.info(
            f"Positioning: moving to bin at layer={address.layer_index}, section={address.section_index}, bin={address.bin_index}"
        )
        self._pending_piece = piece
        self._pending_category_id = category_id
        self._target_address = address
        self._startDoorSelectAsync(address.layer_index)
        if self.chute.positionCheckDue():
            # Rare path (~1/position_check_every pieces): the check itself
            # drives the chute, so there is nothing useful to overlap the
            # door-select with here. Wait for the door first, same order as
            # before, just off the main thread.
            self._phase = "selecting_door_before_check"
            return
        # Start the chute move right now, in parallel with the door-select
        # thread already running — this is the actual speed win. Stamp the
        # motion-started telemetry directly on the pending piece: at this
        # point self._piece is still the previous piece's (or None), so
        # _startChuteMove()'s own internal stamp (gated on self._piece) would
        # otherwise silently miss it.
        if piece.distribution_motion_started_at is None:
            piece.distribution_motion_started_at = time.time()
        self._startChuteMove()  # sets self._phase to "moving" or "start_chute"
        self._phase_after_door_select = self._phase
        self._phase = "selecting_door"
        self._moving_started_at = time.monotonic()

    def _passthrough(
        self,
        piece,
        category_id: str,
        *,
        reason: str,
        occupancy_state: str,
        settled: bool = False,
    ) -> Optional[DistributionState]:
        """Send a piece that has no real destination (no bin for its
        category, oversize, a double-feed bucket-hold, ...) to the discard. A
        configured EXIT bin is the discard: the piece is routed there like to
        any other bin, and while that bin cannot be used the piece waits —
        some machines have no open bottom left to fall through. Without one,
        open every usable door so the piece falls to the bottom tray.
        """
        exit_address, problem = self._exitBin()
        if problem is not None:
            self.logger.warning(f"Positioning: {reason} — the exit bin cannot be used: {problem}")
            raiseExitBinIncident(self.gc, problem)
            self._setOccupancyState("positioning.exit_bin_unavailable")
            return DistributionState.IDLE
        self._clearDistributionIncident(EXIT_BIN_UNAVAILABLE_INCIDENT_KIND)
        if exit_address is not None:
            self.logger.info(f"Positioning: {reason} — routing to the configured exit bin")
            self._beginBinMove(piece, category_id, exit_address)
            return None
        if not settled and self._settleRemainingS(None) > 0.0:
            self.logger.info(
                f"Positioning: {reason} — the doors move for the open bottom; "
                "waiting for the last piece to fall clear"
            )
            self._settle_pending = ("bottom", piece, category_id, reason, occupancy_state)
            self._phase = "settle_wait"
            self._setOccupancyState("positioning.wait_settle")
            return None
        self.logger.info(f"Positioning: {reason} — passthrough to misc bottom bin")
        self._openAllDoorsForPassthrough()
        piece.stage = PieceStage.distributing
        piece.distributing_at = time.time()
        piece.distribution_target_selected_at = piece.distributing_at
        piece.category_id = category_id
        piece.destination_bin = None
        # Falls past every layer, open or not, to the bottom.
        piece.drop_layer_index = len(getattr(self.layout, "layers", []))
        piece.drop_address = None
        piece.updated_at = time.time()
        self._piece = piece
        self.event_queue.put(knownObjectToEvent(piece))
        self._setOccupancyState(occupancy_state)
        return DistributionState.READY

    def _openAllDoorsForPassthrough(self) -> None:
        """Open every usable layer door so a piece with no assigned bin
        falls straight through to the bottom tray. A follow-up
        ``_selectDoor`` on the next piece will re-close the appropriate
        layer.

        Like ``_selectDoor``, this re-issues the open on every door rather than
        consulting the servo's shadow angle. The shadow is set even when the
        firmware rejects a move (``ServoMotor.move_to_and_release``), so a door
        the software believes is open can physically be closed — and the
        shadow-gated version would then never correct it, quietly dropping the
        bucket's pieces into that layer's bin.
        """
        if self.gc.disable_servos:
            return
        for i, servo in enumerate(self.irl.servos):
            if not self._isLayerUsable(i):
                continue
            try:
                if hasattr(servo, "apply_open_speed"):
                    servo.apply_open_speed()
                if not servo.open():
                    self._markLayerUnavailable(i, "its servo refused to open for passthrough")
            except Exception as exc:
                self._markLayerUnavailable(
                    i,
                    f"opening for passthrough failed: {exc}",
                )

    def _selectDoor(self, target_layer_index: int) -> bool:
        if self.gc.disable_servos:
            return True
        if not self._isLayerUsable(target_layer_index):
            self._markLayerUnavailable(target_layer_index, "the target servo is unavailable")
            return False

        target_servo = self.irl.servos[target_layer_index]

        # The BLE servo board does the whole door setting itself: one command
        # closes the target and opens every other gate, the servos moving
        # together, and it answers once all of them are in place. Gates it
        # cannot reach that way (another backend, an inverted servo) go through
        # the per-servo path below.
        on_board = self._selectDoorOnBoard(target_layer_index, target_servo)
        if on_board is False:
            return False
        handled = on_board if on_board is not None else set()

        # Never trust shadow state: re-issue the full door configuration
        # before every dispense. Open every other usable layer (park), then
        # command the target closed — even if we stayed on the same layer
        # or the shadow flags claim the door is already in the right spot.
        # A dropped serial write, a partial move, or a mid-flight power
        # glitch can leave the physical flap out of sync without us
        # noticing until a piece lands in the wrong bin.
        opened_layers: list[int] = []
        for i, servo in enumerate(self.irl.servos):
            if i == target_layer_index or i in handled or not self._isLayerUsable(i):
                continue
            try:
                if hasattr(servo, "apply_open_speed"):
                    servo.apply_open_speed()
                if servo.open():
                    opened_layers.append(i)
                else:
                    self._markLayerUnavailable(i, "its parked servo refused to open")
            except Exception as exc:
                self._markLayerUnavailable(
                    i,
                    f"opening parked servo failed: {exc}",
                )

        if target_layer_index not in handled:
            try:
                if hasattr(target_servo, "apply_close_speed"):
                    target_servo.apply_close_speed()
                if not target_servo.close():
                    self._markLayerUnavailable(target_layer_index, "its servo refused to close")
                    return False
            except Exception as exc:
                self._markLayerUnavailable(
                    target_layer_index,
                    f"closing target servo failed: {exc}",
                )
                return False

        # Single line capturing the full intended door state for this dispense,
        # so a wrong-layer piece can be traced to exactly what the controller
        # commanded (vs. what the flaps physically did, which is open-loop).
        self.logger.info(
            f"Door config: closed layer-{target_layer_index} (target), "
            f"opened parked layers {opened_layers}"
        )
        return True

    def _selectDoorOnBoard(self, target_layer_index: int, target_servo) -> Optional[set[int]]:
        """Set the doors with one SELECT to the servo board. The layers it set
        (every layer whose servo is on that board), or None when it could not be
        used (an older firmware, another backend, an inverted servo, a failed
        link): the caller then sets every door one by one. False when the target
        door did not close."""
        select = getattr(target_servo, "select_exclusive", None)
        if select is None:
            return None
        try:
            result = select()
        except Exception as exc:
            self.logger.warning(f"Positioning: door select on the servo board failed ({exc}); one door at a time")
            return None
        if result is None:
            return None
        board = getattr(target_servo, "bridge", None)
        on_board = {
            i
            for i, servo in enumerate(self.irl.servos)
            if getattr(servo, "bridge", None) is board and not getattr(servo, "_invert", False)
        }
        if result.error:
            self._markLayerUnavailable(target_layer_index, f"its servo board answered {result.error}")
            return False
        for i in on_board:
            if getattr(self.irl.servos[i], "channel", None) not in result.blocked:
                continue
            if i == target_layer_index:
                self._markLayerUnavailable(i, "its servo did not reach closed")
                return False
            self._markLayerUnavailable(i, "its parked servo did not reach open")
        self.logger.info(
            f"Door config: closed layer-{target_layer_index} (target), all others opened "
            f"(one command to the servo board)"
        )
        return on_board

    def _trainingBinAddress(self) -> Optional[BinAddress]:
        # Training mode can hold every piece to one bin (training_runs), the
        # chute staying where it is. A bin this layout cannot use routes by the
        # sorting profile instead, said once per bin.
        import training_runs

        fixed = training_runs.fixedBin()
        if fixed is None:
            return None
        layer_idx, section_idx, bin_idx = fixed
        address = BinAddress(layer_idx, section_idx, bin_idx)
        usable = False
        if layer_idx < len(self.layout.layers):
            layer = self.layout.layers[layer_idx]
            if section_idx < len(layer.sections) and bin_idx < len(layer.sections[section_idx].bins):
                usable = (
                    getattr(layer, "enabled", True)
                    and getattr(layer.sections[section_idx], "enabled", True)
                    and self._isLayerUsable(layer_idx)
                    and self.chute.isBinReachable(address)
                )
        if not usable:
            if getattr(self, "_training_bin_warned", None) != fixed:
                self._training_bin_warned = fixed
                self.logger.warning(
                    f"Positioning: training mode's bin {fixed} cannot be used here — routing by the profile"
                )
            return None
        return address

    def _findOrAssignBinForCategory(
        self,
        category_id: str,
        not_in_inventory: bool = False,
        piece_max_mm: Optional[float] = None,
        one_category_per_bin: bool = False,
        size_class: Optional[str] = None,
    ) -> tuple[Optional[BinAddress], bool]:
        # ``not_in_inventory`` selects which bin pool to search. Pieces absent
        # from the active .bsx route only among bins flagged not-in-inventory;
        # everyone else routes only among the normal bins. The two pools never
        # mix. Within the not-in-inventory pool, overlap (multi-category) is
        # always allowed as the last resort ("if we run out, overlap them").
        from bin_contents import get_current_bin_piece_counts

        piece_counts = get_current_bin_piece_counts()
        # A category may be assigned to more than one bin (the same category_id
        # appears in several bins' category_ids). When that happens we spread the
        # load by picking uniformly at random among every reachable, non-full bin
        # holding it — so N bins each take ~1/N of the pieces. Collected across
        # the whole scan; the pick happens after the loop.
        matching_candidates: list[BinAddress] = []
        first_unassigned: Optional[tuple[BinAddress, "Bin"]] = None
        # Least-loaded shared-bin candidate, used only when every bin is
        # already assigned and multi-category bins are enabled: (num_categories,
        # piece_count, address, bin). Picking the bin with the fewest categories
        # (tie-break: fewest pieces) spreads new categories evenly.
        best_combine: Optional[tuple[int, int, BinAddress, "Bin"]] = None
        has_usable_layers = False
        # The exit bin is kept free: a new category is never assigned to it, so
        # what lands there is only what has no bin of its own.
        exit_cfg = _configuredExitBin()
        exit_key = (
            (exit_cfg["layer_index"], exit_cfg["section_index"], exit_cfg["bin_index"])
            if exit_cfg
            else None
        )

        # Debug trace — categorizes every bin we looked at and why it was
        # skipped. Dumped below when the whole search comes back empty.
        skipped: list[str] = []
        enabled_layers = 0
        blocked_layer_idxs: list[int] = []
        unreachable_bins = 0
        full_bins = 0
        bins_with_cats = 0

        # The large bins are the ones of the sections that hold the fewest
        # bins, as the resort plan counts them.
        section_sizes = [
            len(section.bins)
            for layer in self.layout.layers
            if getattr(layer, "enabled", True)
            for section in layer.sections
            if getattr(section, "enabled", True) and section.bins
        ]
        large_section_size = min(section_sizes) if section_sizes else None
        # The rank of first_unassigned: (0 = the size class's own bins, 1 = a
        # large bin left over for a small shape, then the layer limit).
        first_unassigned_rank: Optional[tuple[int, float]] = None

        for layer_idx, layer in enumerate(self.layout.layers):
            if not getattr(layer, "enabled", True):
                skipped.append(f"layer{layer_idx}=disabled")
                continue
            enabled_layers += 1
            if not self._isLayerUsable(layer_idx):
                blocked_layer_idxs.append(layer_idx)
                continue

            has_usable_layers = True
            max_per_bin = getattr(layer, "max_pieces_per_bin", None)
            for section_idx, section in enumerate(layer.sections):
                if not getattr(section, "enabled", True):
                    skipped.append(f"layer{layer_idx}.section{section_idx}=disabled")
                    continue
                for bin_idx, b in enumerate(section.bins):
                    if bool(b.not_in_inventory) != not_in_inventory:
                        continue
                    address = BinAddress(layer_idx, section_idx, bin_idx)
                    if not self.chute.isBinReachable(address):
                        unreachable_bins += 1
                        continue
                    count = piece_counts.get((layer_idx, section_idx, bin_idx), 0)
                    bin_max = b.max_pieces if getattr(b, "max_pieces", None) is not None else max_per_bin
                    is_full = bin_max is not None and count >= bin_max
                    if (
                        category_id != MISC_CATEGORY
                        and category_id in b.category_ids
                        and not is_full
                    ):
                        matching_candidates.append(address)
                        continue
                    if b.category_ids:
                        bins_with_cats += 1
                    if is_full:
                        full_bins += 1
                    if (layer_idx, section_idx, bin_idx) == exit_key:
                        continue
                    if not b.category_ids and self._fitsLayerLimit(piece_max_mm, layer_idx):
                        is_large_bin = len(section.bins) == large_section_size
                        if size_class == "large" and not is_large_bin:
                            continue
                        # A new category takes its own size class's bins first
                        # (a small shape only falls back to a large bin when
                        # no small one is left), then the tightest layer it
                        # fits, so the wide bins stay free for wide pieces.
                        limit = self._layerMaxDimensionMm(layer_idx)
                        rank = (
                            1 if (size_class == "small" and is_large_bin and len(set(section_sizes)) > 1) else 0,
                            limit if limit is not None else float("inf"),
                        )
                        if first_unassigned_rank is None or rank < first_unassigned_rank:
                            first_unassigned = (address, b)
                            first_unassigned_rank = rank
                    if (
                        category_id != MISC_CATEGORY
                        and b.category_ids
                        and not is_full
                        and MISC_CATEGORY not in b.category_ids
                    ):
                        candidate = (len(b.category_ids), count, address, b)
                        if best_combine is None or candidate[:2] < best_combine[:2]:
                            best_combine = candidate

        if not has_usable_layers:
            self.logger.warning(
                f"Positioning: no usable storage layers (enabled={enabled_layers}, "
                f"blocked={blocked_layer_idxs}, skipped={skipped})"
            )
            # If every enabled layer is blocked because its servo backend is
            # offline (vs. e.g. an occasional close-timeout on a live bus),
            # this is the fatal case — raise the red banner + pause. We
            # raise here rather than inside ``_selectDoor`` because this
            # path catches bin-lookup before we ever commit to a layer.
            if enabled_layers > 0 and self._allEnabledLayersServoOffline():
                self._raiseServoBusOfflineAlert(
                    "every layer servo is unreachable"
                )
            return None, False

        # Category is assigned to one or more bins: route to one of them. With a
        # single bin this is just that bin; with several it is a uniform random
        # choice, so a category spanning N bins fills them at an even ~1/N rate.
        if matching_candidates:
            return random.choice(matching_candidates), False

        # MISC must never claim or use a real bin. The discard bucket below
        # the chute (rendered in the UI as the virtual Discard Bin) is what
        # catches misc passthrough; treating MISC as a physical bin category
        # silently swaps that behavior.
        if first_unassigned is not None and category_id != MISC_CATEGORY:
            address, b = first_unassigned
            b.category_ids = [category_id]
            _persistBinCategories(self.layout)
            self.logger.info(
                f"Positioning: assigned category {category_id} to bin at layer={address.layer_index}, section={address.section_index}, bin={address.bin_index}"
            )
            return address, True

        # Every bin is already assigned and none is empty. If the operator
        # enabled multi-category bins, keep sorting by combining this category
        # into the least-loaded existing bin rather than dumping to the discard
        # passthrough. Checked here (rather than per-piece up top) so it only
        # costs a TOML read once bins are actually exhausted.
        if (
            category_id != MISC_CATEGORY
            and best_combine is not None
            and not one_category_per_bin
            and (not_in_inventory or _allowMultiCategoryBins())
        ):
            _, _, address, b = best_combine
            b.category_ids.append(category_id)
            _persistBinCategories(self.layout)
            self.logger.info(
                f"Positioning: combined category {category_id} into shared bin at "
                f"layer={address.layer_index}, section={address.section_index}, "
                f"bin={address.bin_index} (now holds {b.category_ids})"
            )
            return address, True

        if category_id != MISC_CATEGORY and not not_in_inventory:
            # No bin slot available for this category; fall back to MISC,
            # which will only succeed if the operator pre-assigned a bin
            # to MISC. Otherwise it returns None and the piece passes
            # through to the discard bucket. Not-in-inventory pieces never fall
            # back to a normal MISC bin — they stay in their pool or pass through.
            return self._findOrAssignBinForCategory(MISC_CATEGORY, piece_max_mm=piece_max_mm)

        self.logger.info(
            f"Positioning: MISC has no assigned bin — passthrough to discard bucket "
            f"(enabled_layers={enabled_layers}, blocked={blocked_layer_idxs}, "
            f"unreachable_bins={unreachable_bins}, full_bins={full_bins}, "
            f"bins_with_cats={bins_with_cats}, skipped={skipped})"
        )
        return None, False
