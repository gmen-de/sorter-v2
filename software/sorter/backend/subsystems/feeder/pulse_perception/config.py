from dataclasses import dataclass


@dataclass
class PulsePerceptionConfig:
    # +1 carries pieces toward the exit (camera-clockwise = forward motor
    # direction). Flip to -1 if a channel's stepper is wired the other way.
    forward_direction_sign: int = 1
    # Move speed per channel. Each channel drives a different mass — C1 pushes a
    # whole bulk hopper, C3 meters single pieces into classification — so they
    # want different speeds. These are independent: nothing phase-locks the
    # channels to each other (each channel's pulse cooldown is keyed on its own
    # stepper and derived from its own move time), so changing one never desyncs
    # another.
    ch1_move_speed_usteps_per_s: int = 2000
    ch2_move_speed_usteps_per_s: int = 2000
    ch3_move_speed_usteps_per_s: int = 2000
    # Ignore moves smaller than this (noise).
    min_move_output_deg: float = 0.1
    # Clamp on any single move, per channel, so a bad config value can never
    # spin a channel wildly. Per channel because the clamp has to sit just above
    # the largest legitimate pulse for THAT channel, and those differ by an order
    # of magnitude: C2/C3 meter pieces in small nudges, while C1 shifts the bulk
    # pile and may be driving something with completely different gearing (a belt
    # rather than a c-channel rotor), where a useful pulse is far longer.
    ch1_max_move_output_deg: float = 120.0
    ch2_max_move_output_deg: float = 120.0
    ch3_max_move_output_deg: float = 120.0
    # Drop-zone region: a piece is on the channel but not yet at the exit.
    # Pulse it forward this far, then pause this long, to carry the train
    # toward the exit. The advance is capped so it can never shove the leading
    # piece off the edge into the exit zone in one move (downstream-gated exit
    # handling owns that).
    drop_pulse_output_deg: float = 30.0
    drop_pulse_pause_ms: int = 100
    # Exit region: a piece is at the exit edge and the downstream channel can
    # accept it. Nudge it off the edge one small pulse at a time, pausing
    # between pulses so the downstream channel registers the piece before we
    # push again. When downstream is NOT ready the channel holds still.
    exit_pulse_output_deg: float = 2.0
    exit_pulse_pause_ms: int = 100
    # With room behind the lead piece, one exit move goes further, up to this
    # much, so the piece drops in one go instead of pulse by pulse; it stops
    # exit_move_margin_deg short of letting the next piece reach the exit.
    # Equal to exit_pulse_output_deg: always the small pulse.
    exit_move_max_deg: float = 10.0
    exit_move_margin_deg: float = 4.0
    # While the lead piece is in a channel's exit opening, the exit never turns
    # so far that the next piece's center comes within this many degrees of the
    # opening: it shakes the lead loose instead (exit_step.py). 0 = off.
    ch2_exit_next_clear_deg: float = 2.0
    ch3_exit_next_clear_deg: float = 0.0
    # An exit push carries the lead piece only this far past the point where it
    # drops (it falls with its center about 5 deg beyond the opening's near
    # edge), not the whole exit_move_max_deg: what the push still has left once
    # the lead has fallen carries the piece behind it toward the opening, and
    # that is how a second piece follows the first onto the next channel.
    # 0 = off (push as far as exit_move_max_deg allows).
    ch2_exit_overshoot_deg: float = 0.0
    ch3_exit_overshoot_deg: float = 8.0
    # Stop C2's / C3's exit move the moment the piece it pushes is confirmed
    # fallen, instead of letting it run to its end.
    exit_stop_on_fall: bool = True
    # Stop C3's exit move when C4 stops being ready (it has seen the previous piece
    # land and turns) before the piece C3 pushes has fallen: otherwise that piece
    # lands on C4 beside the one it is turning off the drop zone.
    ch3_stop_push_when_busy: bool = True
    # The arc of each channel's ring that its camera cannot see (sections,
    # start -> end in the travel direction; equal = none). A piece that
    # vanishes where it starts is expected where it ends, and the channel keeps
    # advancing meanwhile (blind_arc.py).
    ch2_blind_arc_start_deg: float = 0.0
    ch2_blind_arc_end_deg: float = 0.0
    ch3_blind_arc_start_deg: float = 0.0
    ch3_blind_arc_end_deg: float = 0.0
    # C1 (bulk feeder) has no vision zones: pulse it forward a fixed amount
    # whenever C2's drop zone is clear.
    ch1_pulse_output_deg: float = 1.0
    ch1_pulse_pause_ms: int = 300
    # When C1 has pulsed this many times without a new piece landing on C2, each
    # further such run of pulses makes the pulse one base step longer, up to
    # c1_escalate_max_factor times the base. 0 = off. Resets when a piece lands.
    c1_escalate_after_pulses: int = 0
    c1_escalate_max_factor: float = 4.0
    # A hopper that brings nothing: C1 was allowed to feed C2 (its drop zone
    # clear, room on it) for this long and no new piece showed up. The first
    # time, C1 turns back c1_dry_back_deg and shakes as hard as it can for
    # c1_dry_shake_s; the second time (another c1_dry_after_s without a piece)
    # the hopper-empty-or-blocked incident is raised and the operator told.
    # 0 = off.
    c1_dry_after_s: float = 120.0
    c1_dry_back_deg: float = 270.0
    c1_dry_shake_s: float = 20.0
    # Once the operator has been told, restart the backend: the lights and
    # motors go off and the machine draws less. It comes back up idle.
    c1_dry_restart_backend: bool = True
    # Worst-case escape hatch. C1 has no camera, so a long piece can rest on it
    # while still overhanging into C2's drop zone: C2 reads that spot as
    # occupied forever (the piece never actually lands there) and C1 freezes
    # waiting for a drop zone that will never clear on its own. On its own,
    # "C2's drop zone has been occupied a while" is normal — pieces flow
    # through it constantly. It only means a genuine jam once C3 and C4 have
    # ALSO run empty: nothing has gotten past C2 in a while either way. Once
    # both hold for c1_worst_case_stuck_s, C1 pulses regardless of C2's drop
    # zone until C2 holds more than c1_worst_case_resume_pieces pieces.
    c1_worst_case_enabled: bool = False
    c1_worst_case_stuck_s: float = 60.0
    c1_worst_case_resume_pieces: int = 5
    # Gate C3 forward motion on the downstream classification channel being
    # ready to accept a piece (avoids double-drops into the same sector).
    gate_ch3_on_classification_ready: bool = True
    # While the classification channel is busy (turning, or a piece in its drop
    # zone), C3's advance stops this far short of its exit instead of at the
    # exit edge. A piece carried right up to the lip falls onto C4 mid-turn and
    # lands beside the piece already there: a double feed. 0 = no stand-off.
    ch3_busy_standoff_deg: float = 0.0
    ch2_max_pieces: int = 0
    ch3_max_pieces: int = 0
    # A piece that hangs off C2's exit over C3's drop zone keeps that zone
    # occupied: C2 waits for it to clear and C3 keeps turning under a piece that
    # is not on it. When C2 has waited this long for C3's drop zone while C3 kept
    # advancing and let nothing fall, C2 turns c2_unhang_deg forward to drop the
    # piece, up to c2_unhang_tries times, c2_unhang_retry_s apart. 0 = off.
    c2_unhang_after_s: float = 15.0
    c2_unhang_deg: float = 20.0
    c2_unhang_retry_s: float = 8.0
    c2_unhang_tries: int = 3
    # Hand-off: once the piece a channel is pushing off has fallen (its track id
    # stays gone this long), the exit pushes nothing for the hold. Stops a second
    # exit pulse from pushing the piece behind it off before the next channel's
    # camera has seen the first one.
    dispense_vanish_confirm_ms: int = 150
    dispense_hold_ms: int = 1500
    # The hold follows how long pieces have taken to land on the next channel,
    # once enough falls have been seen to land (landing_hold.py); until then, the hold
    # above.
    hold_follows_landings: bool = True
    enable_ch1: bool = True
    enable_ch2: bool = True
    enable_ch3: bool = True
    # Latch C2/C3 drop-zone occupancy: once a piece is seen in the drop zone,
    # keep reporting that zone occupied until this many ms have passed with NO
    # drop-zone detection. Smooths over one/two-frame detector dropouts so the
    # upstream channel doesn't read the zone as empty and pulse another piece in
    # on top of one that's still there. Only ``in_drop`` is latched (not exit),
    # and only for C2 and C3. 0 disables (raw per-frame state).
    drop_zone_persistence_ms: int = 500
    # Greedy mode (per channel). In the default flow a channel only pulses a
    # piece forward while it sits in the drop zone, then idles until the piece
    # has reached the exit zone. In greedy mode the channel keeps pulsing a piece
    # toward the exit as soon as it is seen ANYWHERE on the channel, so the piece
    # is staged at the exit edge immediately and the drop zone clears sooner
    # (letting the upstream channel feed again). The advance is still capped at
    # the exit edge (advance_clearance_deg) and the exit hand-off stays
    # downstream-gated, so all the usual protections hold. C1 has no zones and is
    # unaffected. Settable independently per channel.
    ch2_greedy_enabled: bool = True
    ch3_greedy_enabled: bool = True
    # Pulse params used while greedily advancing a piece that has ALREADY left
    # the drop zone (the part of greedy mode the default flow doesn't do). A
    # piece still in the drop zone uses drop_pulse_* above; once it's past the
    # drop zone these take over until it reaches the exit edge. Defaulted to the
    # drop-zone values so greedy mode behaves identically until tuned apart.
    greedy_pulse_output_deg: float = 30.0
    greedy_pulse_pause_ms: int = 250

_DEFAULTS = PulsePerceptionConfig()

# ``section`` groups fields under a denoted subheader in the tuning UI. Order
# within a section is preserved; sections appear in first-seen order.
FIELD_META: list[dict] = [
    {"section": "Motion", "key": "forward_direction_sign", "label": "Forward direction sign (+1/-1)", "type": "int", "default": _DEFAULTS.forward_direction_sign, "description": "Which way the motor turns to carry pieces toward the exit. Leave at +1; use -1 only if this channel's stepper is wired backwards and pieces move the wrong way."},
    {"section": "Speeds", "key": "ch1_move_speed_usteps_per_s", "label": "C1 move speed (µsteps/s)", "type": "int", "default": _DEFAULTS.ch1_move_speed_usteps_per_s, "description": "Motor speed used for every C1 (bulk) pulse, in microsteps per second. Higher = snappier moves. C1 shifts the whole bulk pile, so it usually wants a different speed than the metering channels."},
    {"section": "Speeds", "key": "ch2_move_speed_usteps_per_s", "label": "C2 move speed (µsteps/s)", "type": "int", "default": _DEFAULTS.ch2_move_speed_usteps_per_s, "description": "Motor speed used for every C2 pulse, in microsteps per second. Higher = snappier moves."},
    {"section": "Speeds", "key": "ch3_move_speed_usteps_per_s", "label": "C3 move speed (µsteps/s)", "type": "int", "default": _DEFAULTS.ch3_move_speed_usteps_per_s, "description": "Motor speed used for every C3 pulse, in microsteps per second. C3 meters single pieces into the classification channel, so a slower speed here trades throughput for fewer double-drops."},
    {"section": "Max move", "key": "ch1_max_move_output_deg", "label": "C1 max move clamp (output deg)", "type": "float", "default": _DEFAULTS.ch1_max_move_output_deg, "description": "Hard cap on any single C1 (bulk) pulse, so a bad value can never spin the channel wildly. Raise this if C1 drives something that wants long moves — a conveyor belt rather than a c-channel rotor — and the bulk pulse distance is being clamped."},
    {"section": "Max move", "key": "ch2_max_move_output_deg", "label": "C2 max move clamp (output deg)", "type": "float", "default": _DEFAULTS.ch2_max_move_output_deg, "description": "Hard cap on any single C2 pulse, so a bad value can never spin the channel wildly."},
    {"section": "Max move", "key": "ch3_max_move_output_deg", "label": "C3 max move clamp (output deg)", "type": "float", "default": _DEFAULTS.ch3_max_move_output_deg, "description": "Hard cap on any single C3 pulse, so a bad value can never spin the channel wildly."},
    {"section": "Motion", "key": "min_move_output_deg", "label": "Min move (output deg)", "type": "float", "default": _DEFAULTS.min_move_output_deg, "description": "Moves smaller than this are treated as noise and skipped."},
    {"section": "Drop-zone pulse", "key": "drop_pulse_output_deg", "label": "Drop-zone pulse distance (output deg)", "type": "float", "default": _DEFAULTS.drop_pulse_output_deg, "description": "How far a piece is nudged per pulse while it is still back in the drop zone (not yet at the exit edge)."},
    {"section": "Drop-zone pulse", "key": "drop_pulse_pause_ms", "label": "Drop-zone pause between pulses (ms)", "type": "int", "default": _DEFAULTS.drop_pulse_pause_ms, "description": "Pause after each drop-zone pulse so vision can re-read the piece before the next nudge."},
    {"section": "Exit pulse", "key": "exit_pulse_output_deg", "label": "Exit pulse distance (output deg)", "type": "float", "default": _DEFAULTS.exit_pulse_output_deg, "description": "How far a piece is nudged per pulse once it reaches the exit edge and is being metered into the next channel. Smaller is gentler and less likely to push two pieces through at once. Use the speed presets above to set this."},
    {"section": "Exit pulse", "key": "exit_move_max_deg", "label": "Longest exit move (output deg)", "type": "float", "default": _DEFAULTS.exit_move_max_deg, "description": "When nothing is close behind the piece at the exit, one move pushes it this far so it drops in one go. The move always stops short of letting the next piece reach the exit. Set it equal to the exit pulse distance to always pulse."},
    {"section": "Exit pulse", "key": "exit_move_margin_deg", "label": "Room kept for the next piece (output deg)", "type": "float", "default": _DEFAULTS.exit_move_margin_deg, "description": "A longer exit move stops this far before the next piece's front edge would reach the exit."},
    {"section": "Exit pulse", "key": "ch2_exit_next_clear_deg", "label": "C2: keep the next piece back (deg)", "type": "float", "default": _DEFAULTS.ch2_exit_next_clear_deg, "description": "While the piece at C2's exit is in the opening, C2 never turns so far that the next piece's center comes within this many degrees of the opening: it shakes the piece at the exit loose instead (back a little, then forward as far), so the two do not fall together. 0 = off: the next piece is pushed in after it."},
    {"section": "Exit pulse", "key": "ch3_exit_next_clear_deg", "label": "C3: keep the next piece back (deg)", "type": "float", "default": _DEFAULTS.ch3_exit_next_clear_deg, "description": "The same for C3's exit onto the classification channel. 0 = off."},
    {"section": "Exit pulse", "key": "ch2_exit_overshoot_deg", "label": "C2: push the lead this far past its drop (deg)", "type": "float", "default": _DEFAULTS.ch2_exit_overshoot_deg, "description": "An exit push moves the lead piece only this far past where it drops, instead of the whole longest exit move, so nothing is left of the push to carry the next piece after it. 0 = off."},
    {"section": "Exit pulse", "key": "ch3_exit_overshoot_deg", "label": "C3: push the lead this far past its drop (deg)", "type": "float", "default": _DEFAULTS.ch3_exit_overshoot_deg, "description": "The same for C3's exit onto the classification channel: a push carries the lead only this far past where it drops. 0 = off."},
    {"section": "Exit pulse", "key": "exit_stop_on_fall", "label": "Stop the exit move when the piece has fallen", "type": "bool", "default": _DEFAULTS.exit_stop_on_fall, "description": "When the piece C2 or C3 is pushing off is confirmed fallen, the exit move in progress is stopped at once instead of running to its end, so it does not carry the next piece along."},
    {"section": "Exit pulse", "key": "ch3_stop_push_when_busy", "label": "Stop C3's exit move when C4 turns busy", "type": "bool", "default": _DEFAULTS.ch3_stop_push_when_busy, "description": "C3 starts pushing a piece off while C4 reports ready. If C4 then sees the previous piece land and turns (ready goes false) before this piece has fallen, the push in progress is stopped at once instead of running to its end, so the piece does not land on C4 beside the one being turned off the drop zone. The rest of the push is done when C4 is ready again."},
    {"section": "Out of view", "key": "ch2_blind_arc_start_deg", "label": "C2 unseen arc start (deg)", "type": "float", "default": _DEFAULTS.ch2_blind_arc_start_deg, "description": "Where pieces on C2 go out of the camera's picture, in the channel's zone angles. Equal start and end: C2's camera sees its whole ring."},
    {"section": "Out of view", "key": "ch2_blind_arc_end_deg", "label": "C2 unseen arc end (deg)", "type": "float", "default": _DEFAULTS.ch2_blind_arc_end_deg, "description": "Where pieces on C2 come back into the picture. While a piece is out of view between the two, C2 keeps advancing, never so far it could pass the staging zone unseen."},
    {"section": "Out of view", "key": "ch3_blind_arc_start_deg", "label": "C3 unseen arc start (deg)", "type": "float", "default": _DEFAULTS.ch3_blind_arc_start_deg, "description": "Where pieces on C3 go out of the camera's picture, in the channel's zone angles. Equal start and end: C3's camera sees its whole ring."},
    {"section": "Out of view", "key": "ch3_blind_arc_end_deg", "label": "C3 unseen arc end (deg)", "type": "float", "default": _DEFAULTS.ch3_blind_arc_end_deg, "description": "Where pieces on C3 come back into the picture. While a piece is out of view between the two, C3 keeps advancing, never so far it could pass the staging zone unseen."},
    {"section": "Exit pulse", "key": "exit_pulse_pause_ms", "label": "Exit pause between pulses (ms)", "type": "int", "default": _DEFAULTS.exit_pulse_pause_ms, "description": "Pause after each exit pulse so the downstream channel registers the piece before another nudge."},
    {"section": "C1 (bulk)", "key": "ch1_pulse_output_deg", "label": "C1 bulk pulse distance (output deg)", "type": "float", "default": _DEFAULTS.ch1_pulse_output_deg, "description": "C1 (bulk) has no camera — it just pulses forward this far whenever C2's drop zone is clear."},
    {"section": "C1 (bulk)", "key": "ch1_pulse_pause_ms", "label": "C1 pause between pulses (ms)", "type": "int", "default": _DEFAULTS.ch1_pulse_pause_ms, "description": "Pause between C1 bulk pulses."},
    {"section": "C1 (bulk)", "key": "c1_escalate_after_pulses", "label": "C1 escalate after (pulses without a landing)", "type": "int", "default": _DEFAULTS.c1_escalate_after_pulses, "description": "After this many C1 pulses with no new piece landing on C2, each further run of this many pulses makes the pulse one base step longer (up to the max factor). Resets when a piece lands. 0 = off (the default)."},
    {"section": "C1 (bulk)", "key": "c1_escalate_max_factor", "label": "C1 escalate max factor", "type": "float", "default": _DEFAULTS.c1_escalate_max_factor, "description": "Longest C1 pulse while escalating, as a multiple of the C1 bulk pulse distance."},
    {"section": "C1 (bulk)", "key": "c1_dry_after_s", "label": "Hopper brings nothing for (s)", "type": "float", "default": _DEFAULTS.c1_dry_after_s, "description": "C1 may feed C2 (its drop zone is clear, there is room) but no new piece has shown up on C2 for this long. The first time C1 turns back and shakes hard; the second time the hopper is reported empty or blocked and the operator is told. 0 = off."},
    {"section": "C1 (bulk)", "key": "c1_dry_back_deg", "label": "Hopper: turn C1 back (output deg)", "type": "float", "default": _DEFAULTS.c1_dry_back_deg, "description": "How far C1 turns backwards before it shakes, when the hopper has brought nothing."},
    {"section": "C1 (bulk)", "key": "c1_dry_shake_s", "label": "Hopper: shake C1 for (s)", "type": "float", "default": _DEFAULTS.c1_dry_shake_s, "description": "How long C1 shakes, at the strongest shake, when the hopper has brought nothing."},
    {"section": "C1 (bulk)", "key": "c1_dry_restart_backend", "label": "Hopper: restart the backend once told", "type": "bool", "default": _DEFAULTS.c1_dry_restart_backend, "description": "After the operator has been told the hopper is empty or blocked, restart the backend so the lights and motors go off and the machine draws less. It comes back up idle: start it again once the hopper is right."},
    {"section": "C1 (bulk)", "key": "c1_worst_case_enabled", "label": "C1 worst-case override", "type": "bool", "default": _DEFAULTS.c1_worst_case_enabled, "description": "C1 has no camera: a long piece can rest on it while still overhanging into C2's drop zone, which then reads as occupied forever and freezes C1. When C2's drop zone has stayed occupied this long AND C3 and C4 have both run empty the whole time (so the whole line below has genuinely dried up, not just one slow piece passing through), pulse C1 anyway until C2 holds enough pieces again. Off by default."},
    {"section": "C1 (bulk)", "key": "c1_worst_case_stuck_s", "label": "C1 worst-case: C2 stuck for (s)", "type": "float", "default": _DEFAULTS.c1_worst_case_stuck_s, "description": "How long C2's drop zone must have stayed continuously occupied, with C3 and C4 both empty the whole time, before the worst-case override starts pulsing C1 regardless."},
    {"section": "C1 (bulk)", "key": "c1_worst_case_resume_pieces", "label": "C1 worst-case: resume once C2 holds more than (pieces)", "type": "int", "default": _DEFAULTS.c1_worst_case_resume_pieces, "description": "Once the worst-case override is pulsing C1, it stops and C1 returns to its normal drop-zone gate once C2 holds more pieces than this."},
    {"section": "Channels", "key": "gate_ch3_on_classification_ready", "label": "Gate C3 on classification ready", "type": "bool", "default": _DEFAULTS.gate_ch3_on_classification_ready, "description": "Hold C3 from pushing a piece into the classification channel (C4) until C4 reports it is ready to accept one. Prevents two pieces landing in the same spot."},
    {"section": "Hand-off", "key": "ch3_max_pieces", "label": "Most pieces on C3", "type": "int", "default": _DEFAULTS.ch3_max_pieces, "description": "C2 hands C3 no new piece while C3 holds this many. Crowded pieces on C3 sit touching, and C3's exit then drops two at once onto the classification channel. 0 = no limit."},
    {"section": "Hand-off", "key": "ch2_max_pieces", "label": "Most pieces on C2", "type": "int", "default": _DEFAULTS.ch2_max_pieces, "description": "C1 adds nothing to C2 while C2 holds this many, so a heavy pour from the hopper does not flood C2 and pack C3 behind it. 0 = no limit."},
    {"section": "Hand-off", "key": "c2_unhang_after_s", "label": "C2: drop a hanging piece after waiting (s)", "type": "float", "default": _DEFAULTS.c2_unhang_after_s, "description": "A piece hanging off C2's exit over C3's drop zone keeps that zone occupied, so C2 waits and C3 turns under a piece that is not on it. After C2 has waited this long for C3's drop zone while C3 kept advancing and let nothing fall, C2 turns forward to drop it. 0 = off."},
    {"section": "Hand-off", "key": "c2_unhang_deg", "label": "C2: turn to drop a hanging piece (output deg)", "type": "float", "default": _DEFAULTS.c2_unhang_deg, "description": "How far C2 turns forward to drop a piece hanging over C3's drop zone."},
    {"section": "Hand-off", "key": "c2_unhang_retry_s", "label": "C2: wait between those turns (s)", "type": "float", "default": _DEFAULTS.c2_unhang_retry_s, "description": "How long C2 waits after such a turn before trying again, if the piece still hangs."},
    {"section": "Hand-off", "key": "c2_unhang_tries", "label": "C2: most of those turns per hang", "type": "int", "default": _DEFAULTS.c2_unhang_tries, "description": "How many times C2 turns forward to drop one hanging piece before it leaves it alone."},
    {"section": "Hand-off", "key": "ch3_busy_standoff_deg", "label": "C3 stand-off while C4 is busy (output deg)", "type": "float", "default": _DEFAULTS.ch3_busy_standoff_deg, "description": "While the classification channel is turning or has a piece in its drop zone, C3 advances its lead piece only to this far short of the exit, so nothing waits at the lip to fall onto C4 mid-turn. 0 = advance right up to the exit edge."},
    {"section": "Hand-off", "key": "dispense_vanish_confirm_ms", "label": "Fallen after gone for (ms)", "type": "int", "default": _DEFAULTS.dispense_vanish_confirm_ms, "description": "The piece being pushed off the exit counts as fallen once the camera has not seen it for this long. Longer ignores detector blinks; shorter reacts sooner."},
    {"section": "Hand-off", "key": "dispense_hold_ms", "label": "Hold after a piece falls (ms)", "type": "int", "default": _DEFAULTS.dispense_hold_ms, "description": "After the piece being pushed off falls, the exit pushes nothing for this long, so the next channel sees it before another piece can follow."},
    {"section": "Hand-off", "key": "hold_follows_landings", "label": "Hold follows how long pieces take to land", "type": "bool", "default": _DEFAULTS.hold_follows_landings, "description": "Once 20 pieces have been seen to fall and land, each exit holds for the time 9 in 10 of them took to land on the next channel, plus 0.3 s (0.5 to 2.5 s): a long drop or a ramp holds longer, a short one no longer than it needs. Until then, and when off, the hold above."},
    {"section": "Channels", "key": "enable_ch1", "label": "Enable C1 (bulk)", "type": "bool", "default": _DEFAULTS.enable_ch1, "description": "Run the C1 (bulk) channel. Off = this channel never moves."},
    {"section": "Channels", "key": "enable_ch2", "label": "Enable C2", "type": "bool", "default": _DEFAULTS.enable_ch2, "description": "Run the C2 channel. Off = this channel never moves."},
    {"section": "Channels", "key": "enable_ch3", "label": "Enable C3", "type": "bool", "default": _DEFAULTS.enable_ch3, "description": "Run the C3 channel. Off = this channel never moves."},
    {"section": "Detection persistence", "key": "drop_zone_persistence_ms", "label": "C2/C3 drop-zone occupancy hold (ms)", "type": "int", "default": _DEFAULTS.drop_zone_persistence_ms, "description": "After a piece is seen in C2 or C3's drop zone, keep treating that zone as occupied for this long even if the detector misses the piece for a frame or two. Stops the upstream channel from dropping another piece on top during a brief detection flicker. 0 = trust raw per-frame detection."},
    {"section": "Greedy mode", "key": "ch2_greedy_enabled", "label": "C2 greedy (advance piece anywhere on channel)", "type": "bool", "default": _DEFAULTS.ch2_greedy_enabled, "description": "Greedy: start pushing a piece toward the exit as soon as it is seen anywhere on C2, instead of waiting for it to settle in the drop zone — clears the channel for the next piece sooner."},
    {"section": "Greedy mode", "key": "ch3_greedy_enabled", "label": "C3 greedy (advance piece anywhere on channel)", "type": "bool", "default": _DEFAULTS.ch3_greedy_enabled, "description": "Greedy: start pushing a piece toward the exit as soon as it is seen anywhere on C3, instead of waiting for it to settle in the drop zone — clears the channel for the next piece sooner."},
    {"section": "Greedy mode", "key": "greedy_pulse_output_deg", "label": "Greedy advance pulse distance (output deg)", "type": "float", "default": _DEFAULTS.greedy_pulse_output_deg, "description": "Pulse distance used while greedily advancing a piece that has left the drop zone but not yet reached the exit edge."},
    {"section": "Greedy mode", "key": "greedy_pulse_pause_ms", "label": "Greedy advance pause between pulses (ms)", "type": "int", "default": _DEFAULTS.greedy_pulse_pause_ms, "description": "Pause between greedy advance pulses."},
]


# Move speed and the max-move clamp each used to be a single machine-wide
# value; both are now per channel. Machines that were tuned before the splits
# still have the old keys in their machine.toml, so they are migrated (see
# migrateLegacyKeys) rather than dropped — silently reverting a tuned machine to
# the stock default would change its behaviour on upgrade with nothing in the UI
# to explain it.
LEGACY_MOVE_SPEED_KEY = "move_speed_usteps_per_s"
LEGACY_MAX_MOVE_KEY = "max_move_output_deg"

CHANNEL_MOVE_SPEED_KEYS: dict[int, str] = {
    1: "ch1_move_speed_usteps_per_s",
    2: "ch2_move_speed_usteps_per_s",
    3: "ch3_move_speed_usteps_per_s",
}

CHANNEL_MAX_MOVE_KEYS: dict[int, str] = {
    1: "ch1_max_move_output_deg",
    2: "ch2_max_move_output_deg",
    3: "ch3_max_move_output_deg",
}


def channelMoveSpeed(cfg: PulsePerceptionConfig, channel: int) -> int:
    """Move speed for one feeder channel (1-3). Unknown channels fall back to
    C2's speed — the middle of the chain — so a caller that grows a new channel
    still gets a sane pulse rather than a zero-speed move (which wedges the
    firmware, see MIN_MOVE_SPEED_USTEPS_PER_S in flow.py)."""
    key = CHANNEL_MOVE_SPEED_KEYS.get(channel, CHANNEL_MOVE_SPEED_KEYS[2])
    return int(getattr(cfg, key))


def channelMaxMoveOutputDeg(cfg: PulsePerceptionConfig, channel: int) -> float:
    """Max single-move clamp for one feeder channel (1-3). Unknown channels fall
    back to C2's clamp, matching channelMoveSpeed — a missing-attribute zero here
    would clamp every move to nothing and freeze the channel."""
    key = CHANNEL_MAX_MOVE_KEYS.get(channel, CHANNEL_MAX_MOVE_KEYS[2])
    return float(getattr(cfg, key))


def migrateLegacyKeys(section: dict) -> dict:
    """Upgrade a stored config section in place-safe fashion (returns a copy).

    Seeds all three per-channel speeds from the retired single ``move_speed_usteps_per_s``,
    and all three per-channel clamps from the retired single ``max_move_output_deg``,
    when that is what the machine has. Per-channel values already present always
    win, so this is a no-op once a machine has been tuned since the splits."""
    migrated = dict(section)
    legacy_speed = migrated.pop(LEGACY_MOVE_SPEED_KEY, None)
    if isinstance(legacy_speed, (int, float)) and not isinstance(legacy_speed, bool):
        for key in CHANNEL_MOVE_SPEED_KEYS.values():
            migrated.setdefault(key, int(legacy_speed))
    legacy_max_move = migrated.pop(LEGACY_MAX_MOVE_KEY, None)
    if isinstance(legacy_max_move, (int, float)) and not isinstance(legacy_max_move, bool):
        for key in CHANNEL_MAX_MOVE_KEYS.values():
            migrated.setdefault(key, float(legacy_max_move))
    return migrated


def configFromDict(d: dict) -> PulsePerceptionConfig:
    cfg = PulsePerceptionConfig()
    d = migrateLegacyKeys(d)
    for meta in FIELD_META:
        k = meta["key"]
        if k not in d:
            continue
        raw = d[k]
        try:
            if meta["type"] == "int":
                setattr(cfg, k, int(raw))
            elif meta["type"] == "bool":
                setattr(cfg, k, bool(raw))
            else:
                setattr(cfg, k, float(raw))
        except (TypeError, ValueError):
            pass
    return cfg


def configToDict(cfg: PulsePerceptionConfig) -> dict[str, object]:
    return {meta["key"]: getattr(cfg, meta["key"]) for meta in FIELD_META}
