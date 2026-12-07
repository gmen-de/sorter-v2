"""Every bin move of the chute: where it was sent, where its step counter stood
once it had arrived, and whether the board took the move at all. For finding out
why pieces miss their bin while sorting.

A counter that is off the target means the move was not carried out. A counter
on target says nothing about lost steps; those show as the zero shift of the
next homing (homing_log.py).
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import asdict, dataclass
from typing import Any

import db

# Moves further off their target than this did not get there (µsteps).
OFF_TARGET_USTEPS = 2
# How many moves are kept.
KEPT_MOVES = 5000


@dataclass
class Move:
    moved_at: float
    layer: int
    section: int
    bin: int
    from_usteps: int | None = None
    target_usteps: int | None = None
    # None until the move has been checked, and for a refused one.
    arrived_usteps: int | None = None
    error_usteps: int | None = None
    # The chute had not stopped yet when this move was sent.
    was_moving: bool = False
    refused: bool = False
    # How long the chute had stood at the previous bin when it left it.
    dwell_s: float | None = None


def _createTables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS chute_moves ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "moved_at REAL NOT NULL, "
        "layer INTEGER NOT NULL, "
        "section INTEGER NOT NULL, "
        "bin INTEGER NOT NULL, "
        "from_usteps INTEGER, "
        "target_usteps INTEGER, "
        "arrived_usteps INTEGER, "
        "error_usteps INTEGER, "
        "was_moving INTEGER NOT NULL DEFAULT 0, "
        "refused INTEGER NOT NULL DEFAULT 0, "
        "dwell_s REAL"
        ")"
    )


def recordMove(move: Move) -> None:
    row = asdict(move)
    with db.connect(_createTables) as conn:
        cursor = conn.execute(
            f"INSERT INTO chute_moves ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
            tuple(row.values()),
        )
        conn.execute("DELETE FROM chute_moves WHERE id <= ?", ((cursor.lastrowid or 0) - KEPT_MOVES,))
        conn.commit()


def recordMoveInBackground(move: Move, logger: Any) -> None:
    """For the sorting loop, which must not wait on the disk."""

    def write() -> None:
        try:
            recordMove(move)
        except Exception as exc:
            logger.warning(f"Chute: could not record the move: {exc}")

    threading.Thread(target=write, daemon=True, name="chute-move-log").start()


def summary(limit: int = 15) -> dict[str, Any]:
    problem = f"(refused = 1 OR was_moving = 1 OR ABS(error_usteps) > {OFF_TARGET_USTEPS})"
    with db.connect(_createTables) as conn:
        totals = conn.execute(
            "SELECT COUNT(*) AS moves, "
            "SUM(refused) AS refused, "
            "SUM(was_moving) AS was_moving, "
            f"SUM(CASE WHEN ABS(error_usteps) > {OFF_TARGET_USTEPS} THEN 1 ELSE 0 END) AS off_target, "
            "MAX(ABS(error_usteps)) AS largest_error, "
            "MIN(dwell_s) AS shortest_dwell_s "
            "FROM chute_moves"
        ).fetchone()
        recent = conn.execute("SELECT * FROM chute_moves ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        problems = conn.execute(
            f"SELECT * FROM chute_moves WHERE {problem} ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()

    def rows(found: list) -> list[dict[str, Any]]:
        return [{**dict(r), "refused": bool(r["refused"]), "was_moving": bool(r["was_moving"])} for r in found]

    return {
        "moves": int(totals["moves"] or 0),
        "refused": int(totals["refused"] or 0),
        "was_moving": int(totals["was_moving"] or 0),
        "off_target": int(totals["off_target"] or 0),
        "largest_error_usteps": totals["largest_error"],
        "shortest_dwell_s": totals["shortest_dwell_s"],
        "recent": rows(recent),
        "problems": rows(problems),
    }


def clear() -> None:
    with db.connect(_createTables) as conn:
        conn.execute("DELETE FROM chute_moves")
        conn.commit()
