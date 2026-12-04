from __future__ import annotations

from types import SimpleNamespace

from subsystems.feeder.pulse_perception import handoff_trace
from subsystems.feeder.pulse_perception.handoff_trace import ExitTrace, FeedTrace


def piece(track_id, deg, zone=0):
    return SimpleNamespace(sv_bt_track_id=track_id, com_forward_to_exit_deg=deg, zone_code=zone)


def state(*pieces, in_exit=False, ts=0.0):
    return SimpleNamespace(pieces=pieces, in_exit=in_exit, ts=ts)


def test_exit_handoff_is_timed_from_request_to_landing():
    handoff_trace.clear()
    trace = ExitTrace(3)
    empty = state()
    trace.observe(state(piece(7, -1.0), in_exit=True), empty, False, True, 10.0)
    trace.observe(state(piece(7, -1.0), in_exit=True), empty, True, True, 12.0)
    trace.noteMove("push", 10.0, "", piece(7, -1.0), None, 12.1)
    trace.observe(state(piece(7, -9.0), in_exit=True), empty, True, True, 12.4)
    trace.noteFall(7, 12.8)
    trace.observe(state(), state(piece(50, 100.0, zone=1), ts=13.3), False, True, 13.4)
    [done] = handoff_trace.recent(3)
    assert done["at_exit_to_ready_ms"] == 2000
    assert done["allowed_to_fell_ms"] == 800
    assert done["fell_to_landed_ms"] == 500
    assert done["ready_to_landed_ms"] == 1300
    assert done["move_count"] == 1
    assert done["last_lead_deg"] == -9.0
    summary = handoff_trace.summary(3, [done])
    assert summary["allowed_to_fell_ms"]["p50"] == 800
    assert summary["move_kinds"] == {"push": 1}


def test_a_piece_already_on_the_next_channel_is_not_a_landing():
    handoff_trace.clear()
    trace = ExitTrace(2)
    there = state(piece(50, 100.0, zone=1))
    trace.observe(state(piece(7, -1.0), in_exit=True), there, True, True, 1.0)
    trace.noteFall(7, 1.5)
    trace.observe(state(), there, True, True, 2.0)
    assert handoff_trace.recent(2) == []
    trace.observe(state(), there, True, True, 6.0)
    [done] = handoff_trace.recent(2)
    assert "landed_at" not in done


def test_c1_feed_counts_pulses_until_a_new_piece_lands_on_c2():
    handoff_trace.clear()
    trace = FeedTrace()
    trace.observe(state(), True, 1.0)
    trace.notePulse(1.0, False)
    trace.notePulse(1.0, True)
    trace.observe(state(piece(3, 200.0, zone=1), ts=2.5), True, 2.6)
    [done] = handoff_trace.recent(1)
    assert done["allowed_to_landed_ms"] == 1500
    assert done["pulses"] == 2
    assert done["worst_case_pulses"] == 1
