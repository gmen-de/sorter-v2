"""The run is over when C1 keeps turning and nothing arrives on C2: the bulk
hopper is empty. The machine then pauses, tells the subscribed devices and
restarts its backend.

Only time C1 spends feeding counts. While it holds still (C2 has enough, an
incident holds the machine) the clock hardly moves, so a jam further down is
not taken for an empty hopper.
"""

from __future__ import annotations

import os
import signal
import threading
import time
from typing import Any

# The most one wait between two C1 pulses adds.
_MAX_STEP_S = 10.0
_DROP_ZONE = 1
# Time for the main loop to take the pause before the backend goes.
_PAUSE_SETTLE_S = 2.0


class RunEnd:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.dry_s = 0.0
        self._fed_at: float | None = None
        self._ids: set[int] = set()
        self._untracked_in_drop = False

    def sawC2(self, state: Any) -> None:
        """A piece newly in C2's drop zone is one that arrived."""
        landed = [p for p in getattr(state, "pieces", ()) if p.zone_code == _DROP_ZONE]
        ids = {p.sv_bt_track_id for p in landed if p.sv_bt_track_id is not None}
        # Without a track id, the drop zone turning occupied is the arrival.
        untracked = bool(state.in_drop) and not ids
        if ids - self._ids or (untracked and not self._untracked_in_drop and not self._ids):
            self.dry_s = 0.0
        self._ids |= ids
        self._untracked_in_drop = untracked

    def fed(self, now: float) -> None:
        """C1 made a pulse."""
        if self._fed_at is not None:
            self.dry_s += min(now - self._fed_at, _MAX_STEP_S)
        self._fed_at = now

    def over(self, after_min: int) -> bool:
        return after_min > 0 and self.dry_s >= after_min * 60.0


def finishRun(gc: Any, after_min: int) -> None:
    """Pause, tell, restart. Returns at once: sending takes a while, and the
    control loop has to take the pause meanwhile."""
    gc.logger.info(f"No piece reached C2 in {after_min} min of feeding: the run is over, restarting the backend.")
    threading.Thread(target=_finish, args=(gc, after_min), name="run-end", daemon=True).start()


def _finish(gc: Any, after_min: int) -> None:
    from defs.events import PauseCommandData, PauseCommandEvent
    from push_notifications import store
    from push_notifications.watcher import getPushWatcher
    from server import shared_state
    from toml_config import getMachineNickname

    try:
        # This message says it; the watcher is not to report the stop again.
        getPushWatcher().noteOperatorStop()
        if shared_state.command_queue is not None:
            shared_state.command_queue.put(PauseCommandEvent(tag="pause", data=PauseCommandData()))
        time.sleep(_PAUSE_SETTLE_S)
        store.notify(
            "stopped",
            {
                "title": f"{getMachineNickname() or 'Sorter'}: Run finished",
                "body": f"No new pieces for {after_min} minutes. The backend is restarting.",
                "tag": "stopped",
            },
        )
    except Exception as exc:
        gc.logger.warning(f"Ending the run: {exc}")
    finally:
        # The supervisor starts the backend again.
        os.kill(os.getpid(), signal.SIGTERM)
