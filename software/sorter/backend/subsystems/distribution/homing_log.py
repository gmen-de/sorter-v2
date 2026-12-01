"""Every encoder homing of the chute, and how far its new zero lay from the one
before: the chute's homing repeatability plus any steps lost in between.

The firmware measures both (see GET_HOMING_RESULT); there is no shift for the
first homing after a boot, or the first after the step counter or the 0°
correction was changed, because there is nothing to compare with.
"""

from __future__ import annotations

import sqlite3
import statistics
import time
from typing import Any

import db

# The same limit the position check calls lost steps (0.75° of chute).
SHIFT_LIMIT_USTEPS = 16
# How many earlier homings say what the usual gap difference is, and how few
# are too few to say.
USUAL_GAP_FROM = 50
USUAL_GAP_NEEDS = 5


def _createTables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chute_homings ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "homed_at REAL NOT NULL, "
        "ok INTEGER NOT NULL, "
        "shift_usteps INTEGER, "
        "gap_diff_usteps INTEGER, "
        "attempts INTEGER, "
        "duration_s REAL, "
        "pieces INTEGER"
        ")"
    )


def recordHoming(
    ok: bool,
    shift_usteps: int | None,
    gap_diff_usteps: int | None,
    attempts: int | None,
    duration_s: float,
    pieces: int,
) -> None:
    with db.connect(_createTables) as conn:
        conn.execute(
            "INSERT INTO chute_homings "
            "(homed_at, ok, shift_usteps, gap_diff_usteps, attempts, duration_s, pieces) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (time.time(), int(ok), shift_usteps, gap_diff_usteps, attempts, round(duration_s, 2), pieces),
        )
        conn.commit()


def usualGapDiff() -> int | None:
    """The usual difference between the two sides' sightings of the index gap:
    the median of the latest homings, rejected ones included, so that a lasting
    change of the ring or the sensors becomes the usual one in time. None while
    there are too few to tell."""
    with db.connect(_createTables) as conn:
        rows = conn.execute(
            # The firmware reports INT32_MAX when it did not see the gap again.
            "SELECT gap_diff_usteps FROM chute_homings "
            "WHERE gap_diff_usteps IS NOT NULL AND ABS(gap_diff_usteps) < 10000 "
            "ORDER BY id DESC LIMIT ?",
            (USUAL_GAP_FROM,),
        ).fetchall()
    if len(rows) < USUAL_GAP_NEEDS:
        return None
    return int(statistics.median_low([r["gap_diff_usteps"] for r in rows]))


def summary(limit: int = 20) -> dict[str, Any]:
    """All homings so far, evaluated, and the latest ones, newest first."""
    with db.connect(_createTables) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM chute_homings ORDER BY id DESC").fetchall()]
    shifts = [r["shift_usteps"] for r in rows if r["ok"] and r["shift_usteps"] is not None]
    # A failed or rejected homing's difference is not the ring's own.
    gaps = [r["gap_diff_usteps"] for r in rows if r["ok"] and r["gap_diff_usteps"] is not None]
    return {
        "homings": len(rows),
        "failed": sum(1 for r in rows if not r["ok"]),
        "retried": sum(1 for r in rows if (r["attempts"] or 0) > 1),
        "measured": len(shifts),
        "mean_shift_usteps": round(statistics.fmean(shifts), 1) if shifts else None,
        "spread_usteps": round(statistics.pstdev(shifts), 1) if shifts else None,
        "largest_shift_usteps": max(shifts, key=abs) if shifts else None,
        "beyond_limit": sum(1 for s in shifts if abs(s) > SHIFT_LIMIT_USTEPS),
        "limit_usteps": SHIFT_LIMIT_USTEPS,
        "gap_diff_min_usteps": min(gaps) if gaps else None,
        "gap_diff_max_usteps": max(gaps) if gaps else None,
        "recent": [{**r, "ok": bool(r["ok"])} for r in rows[:limit]],
    }


def clear() -> None:
    with db.connect(_createTables) as conn:
        conn.execute("DELETE FROM chute_homings")
        conn.commit()
