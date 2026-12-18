"""Command-line interface for tekken8_analyzer cheatsheet and deathmatch demo."""

from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path
import sys
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from analyzer.core_engine import audit_reasoning
from analyzer.matchup_analyzer import (
    analyze_matchups,
    generate_matchup_report,
)
from analyzer.matchup_prep import (
    build_matchup_prep,
    fetch_opponent_moves,
    parse_okizeme_moves,
    parse_wavu_opponent_cargo,
    render_matchup_prep_markdown,
    resolve_character_names,
)
from analyzer.report_generator import (
    generate_match_report,
    generate_static_leo_cheatsheet,
)
from db.database import (
    get_online_matches,
    init_db,
    insert_match,
    insert_raw_frame,
    insert_turn_event,
    upsert_online_match,
)
from parser.move_classifier import (
    DEFAULT_MOVES_PATH,
    build_moves_map,
    load_moves,
)
from parser.turn_extractor import (
    FLAG_ATTACK,
    FLAG_BLOCKSTUN,
    FLAG_COUNTER,
    FLAG_CROUCH,
    FLAG_GUARD,
    FLAG_HITSTUN,
    FLAG_NONE,
    FLAG_STEP_CCW,
    FLAG_STEP_CW,
    deduplicate_and_sort_frames,
    extract_turns,
)
from tracker.wavu_wank_client import (
    fetch_player_history,
    normalize_fight_id,
)

DEFAULT_DB_PATH = str(PROJECT_ROOT / "data" / "tekken8.db")


def _make_frame(
    match_id: str,
    frame_num: int,
    p1_move_id: int | None = None,
    p2_move_id: int | None = None,
    p1_rem: int = 0,
    p2_rem: int = 0,
    p1_flags: int = FLAG_NONE,
    p2_flags: int = FLAG_NONE,
    p1_hp: int = 180,
    p2_hp: int = 180,
    distance: float = 1.6,
) -> dict[str, Any]:
    return {
        "match_id": match_id,
        "game_frame_count": frame_num,
        "p1_move_id": p1_move_id,
        "p2_move_id": p2_move_id,
        "p1_rem_recovery": p1_rem,
        "p2_rem_recovery": p2_rem,
        "p1_state_flags": p1_flags,
        "p2_state_flags": p2_flags,
        "p1_hp": p1_hp,
        "p2_hp": p2_hp,
        "distance": distance,
    }


def _emit_neutral_gap(
    frames: list[dict[str, Any]],
    match_id: str,
    cursor: int,
    count: int,
    p1_hp: int,
    p2_hp: int,
    distance: float = 1.6,
) -> int:
    for offset in range(count):
        frames.append(
            _make_frame(
                match_id,
                cursor + offset,
                p1_hp=p1_hp,
                p2_hp=p2_hp,
                distance=distance,
            )
        )
    return cursor + count


def _emit_p1_attack(
    frames: list[dict[str, Any]],
    match_id: str,
    cursor: int,
    p1_hp: int,
    p2_hp: int,
    move_id: int,
    startup: int,
    outcome: str,
    dmg: int,
    adv_on_end: int,
    opp_step_flag: int = FLAG_NONE,
    distance: float = 1.6,
    add_dup_and_hitstop: bool = False,
    leave_recovery_open: bool = False,
    emit_trailing_idle: bool = True,
) -> tuple[int, int, int]:
    """Append a realistic 60fps P1 attack sequence and return (next_cursor, p1_hp, p2_hp)."""
    # Startup phase (keep compact 2 frames for readability while preserving exact frame_num order)
    frames.append(
        _make_frame(
            match_id,
            cursor,
            p1_move_id=move_id,
            p1_rem=startup,
            p2_rem=0,
            p1_flags=FLAG_ATTACK,
            p2_flags=opp_step_flag,
            p1_hp=p1_hp,
            p2_hp=p2_hp,
            distance=distance,
        )
    )
    if add_dup_and_hitstop:
        # Intentional duplicate game_frame_count (should be dropped by dedup)
        frames.append(
            _make_frame(
                match_id,
                cursor,
                p1_move_id=move_id,
                p1_rem=99,
                p2_rem=99,
                p1_flags=FLAG_ATTACK,
                p2_flags=FLAG_NONE,
                p1_hp=p1_hp,
                p2_hp=p2_hp,
                distance=distance,
            )
        )

    cursor += max(1, startup - 1)

    new_p1_hp, new_p2_hp = p1_hp, p2_hp
    p1_contact_flags = FLAG_ATTACK
    p2_contact_flags = opp_step_flag

    if outcome == "hit":
        new_p2_hp -= dmg
        p2_contact_flags |= FLAG_HITSTUN
        p1_rem_contact = 12
        p2_rem_contact = 12 + adv_on_end
    elif outcome == "counter":
        new_p2_hp -= dmg
        p2_contact_flags |= FLAG_COUNTER
        p1_rem_contact = 12
        p2_rem_contact = 12 + adv_on_end
    elif outcome in ("blocked_plus", "blocked_safe"):
        p2_contact_flags |= FLAG_BLOCKSTUN | FLAG_GUARD
        if adv_on_end >= 0:
            p1_rem_contact = 10
            p2_rem_contact = 10 + adv_on_end
        else:
            p2_rem_contact = 10
            p1_rem_contact = 10 + abs(adv_on_end)
    elif outcome == "punished":
        new_p1_hp -= dmg
        p1_contact_flags |= FLAG_HITSTUN
        p1_rem_contact = 18
        p2_rem_contact = 10
    else:  # whiffed
        p1_rem_contact = 12
        p2_rem_contact = 0

    frames.append(
        _make_frame(
            match_id,
            cursor,
            p1_move_id=move_id,
            p1_rem=p1_rem_contact,
            p2_rem=p2_rem_contact,
            p1_flags=p1_contact_flags,
            p2_flags=p2_contact_flags,
            p1_hp=new_p1_hp,
            p2_hp=new_p2_hp,
            distance=distance,
        )
    )
    if add_dup_and_hitstop and p1_rem_contact > 0 and p2_rem_contact > 0:
        # 2 frames of hitstop freeze (same rem_recovery and HP)
        for hs in (1, 2):
            frames.append(
                _make_frame(
                    match_id,
                    cursor + hs,
                    p1_move_id=move_id,
                    p1_rem=p1_rem_contact,
                    p2_rem=p2_rem_contact,
                    p1_flags=p1_contact_flags,
                    p2_flags=p2_contact_flags,
                    p1_hp=new_p1_hp,
                    p2_hp=new_p2_hp,
                    distance=distance,
                )
            )
        cursor += 3
    else:
        cursor += 1

    # Recovery tail
    if leave_recovery_open and adv_on_end > 0:
        frames.append(
            _make_frame(
                match_id,
                cursor,
                p1_move_id=None,
                p1_rem=0,
                p2_rem=adv_on_end,
                p1_flags=FLAG_NONE,
                p2_flags=p2_contact_flags,
                p1_hp=new_p1_hp,
                p2_hp=new_p2_hp,
                distance=distance,
            )
        )
        cursor += 1
    elif emit_trailing_idle:
        frames.append(
            _make_frame(
                match_id,
                cursor,
                p1_move_id=None,
                p1_rem=0,
                p2_rem=0,
                p1_flags=FLAG_NONE,
                p2_flags=FLAG_NONE,
                p1_hp=new_p1_hp,
                p2_hp=new_p2_hp,
                distance=distance,
            )
        )
        cursor += 1

    return cursor, new_p1_hp, new_p2_hp


def _emit_p1_guard_blockstun(
    frames: list[dict[str, Any]],
    match_id: str,
    cursor: int,
    p1_hp: int,
    p2_hp: int,
    opp_move_id: int,
    opp_on_block: int,
    follow_up_punish_move_id: int | None = None,
    follow_up_startup: int = 0,
    follow_up_dmg: int = 0,
    block_distance: float = 1.6,
    exit_distance: float | None = None,
    opp_recover_crouching: bool = False,
) -> tuple[int, int, int]:
    """Emit P1 guarding an opponent move at opp_on_block (e.g. -13), optionally punishing."""
    opp_minus = abs(opp_on_block)
    p1_rem = 12
    p2_rem = 12 + opp_minus
    resolved_exit_dist = exit_distance if exit_distance is not None else block_distance

    frames.append(
        _make_frame(
            match_id,
            cursor,
            p1_move_id=None,
            p2_move_id=opp_move_id,
            p1_rem=0,
            p2_rem=0,
            p1_flags=FLAG_GUARD,
            p2_flags=FLAG_ATTACK,
            p1_hp=p1_hp,
            p2_hp=p2_hp,
            distance=block_distance,
        )
    )
    cursor += 1
    frames.append(
        _make_frame(
            match_id,
            cursor,
            p1_move_id=None,
            p2_move_id=opp_move_id,
            p1_rem=p1_rem,
            p2_rem=p2_rem,
            p1_flags=FLAG_GUARD | FLAG_BLOCKSTUN,
            p2_flags=FLAG_ATTACK,
            p1_hp=p1_hp,
            p2_hp=p2_hp,
            distance=block_distance,
        )
    )
    cursor += 1

    if follow_up_punish_move_id is None:
        frames.append(
            _make_frame(
                match_id,
                cursor,
                p1_move_id=None,
                p2_move_id=None,
                p1_rem=0,
                p2_rem=opp_minus,
                p1_flags=FLAG_NONE,
                p2_flags=FLAG_CROUCH if opp_recover_crouching else FLAG_NONE,
                p1_hp=p1_hp,
                p2_hp=p2_hp,
                distance=resolved_exit_dist,
            )
        )
        cursor += 1
        # P1 fails to punish; opponent recovers to 0
        cursor = _emit_neutral_gap(
            frames, match_id, cursor, 16, p1_hp, p2_hp, distance=resolved_exit_dist
        )
        return cursor, p1_hp, p2_hp

    # P1 exits blockstun with p2 still recovering for opp_minus frames and attempts punish
    outcome = "hit" if follow_up_startup <= opp_minus else "blocked_safe"
    adv_end = 5 if outcome == "hit" else -3
    return _emit_p1_attack(
        frames,
        match_id,
        cursor,
        p1_hp,
        p2_hp,
        move_id=follow_up_punish_move_id,
        startup=follow_up_startup,
        outcome=outcome,
        dmg=follow_up_dmg,
        adv_on_end=adv_end,
        distance=resolved_exit_dist,
    )


def build_demo_deathmatch_frames() -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Build a deterministic 6-match Leo vs Jin deathmatch raw_frames simulation."""
    sim_data: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []

    for idx in range(1, 7):
        match_id = f"demo_m{idx}"
        match_meta = {
            "match_id": match_id,
            "played_at": f"2026-12-15T14:{idx:02d}:00Z",
            "p1_char": "Leo",
            "p2_char": "Jin" if idx <= 3 else "Heihachi",
            "match_type": "deathmatch",
            "version_tag": "3.03.01",
        }
        frames: list[dict[str, Any]] = []
        cursor = 100
        p1_hp = 180
        p2_hp = 180

        if idx <= 3:
            # Early matches: df+1 (+7) -> b+1+4 / qcf+1 low_pokes succeed strongly
            for rep in range(2):
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=102,  # df+1
                    startup=13,
                    outcome="hit",
                    dmg=13,
                    adv_on_end=7,
                    add_dup_and_hitstop=(idx == 1 and rep == 0),
                    leave_recovery_open=True,
                )
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=103 if rep == 0 else 111,  # b+1+4 or qcf+1
                    startup=19 if rep == 0 else 18,
                    outcome="counter" if rep == 0 else "hit",
                    dmg=34 if rep == 0 else 18,
                    adv_on_end=4,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

            if idx == 1:
                # Demo showcase: db+2,4 (125) and unmapped move_id 901 in neutral
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=125,  # db+2,4
                    startup=16,
                    outcome="hit",
                    dmg=40,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=901,  # unknown move_id demo sample
                    startup=14,
                    outcome="hit",
                    dmg=22,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)
            elif idx == 2:
                # 1) Guarded -13 move in close range (1.60) without punishing -> confirmed missed punish
                cursor, p1_hp, p2_hp = _emit_p1_guard_blockstun(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    opp_move_id=901,
                    opp_on_block=-13,
                    follow_up_punish_move_id=None,
                    block_distance=1.55,
                    exit_distance=1.60,
                )
                # 2) Guarded -13 move with heavy pushback (exit distance=2.85) -> pushback_safe (excluded from false-positive warnings)
                cursor, p1_hp, p2_hp = _emit_p1_guard_blockstun(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    opp_move_id=903,
                    opp_on_block=-13,
                    follow_up_punish_move_id=None,
                    block_distance=1.50,
                    exit_distance=2.85,
                )
                # Demo showcase: ws+1+2 (124) and unknown move_id 901
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=124,  # ws+1+2
                    startup=13,
                    outcome="hit",
                    dmg=25,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=901,  # unknown move_id demo sample
                    startup=14,
                    outcome="blocked_safe",
                    dmg=0,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)
            elif idx == 3:
                # 1) Blocked -5 move followed by reckless df+1 mash -> unjustified_risk
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=102,
                    startup=13,
                    outcome="blocked_safe",
                    dmg=0,
                    adv_on_end=-5,
                )
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=102,
                    startup=13,
                    outcome="punished",
                    dmg=24,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

                # 2) Blocked -5 move (ff+2) followed by Power Crush 1+2 (115) -> calculated_gamble (not unjustified_risk)
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=110,  # ff+2
                    startup=14,
                    outcome="blocked_safe",
                    dmg=0,
                    adv_on_end=-5,
                )
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=115,  # 1+2 Power Crush
                    startup=22,
                    outcome="hit",
                    dmg=25,
                    adv_on_end=11,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

                # 3) Direct string extension without idle frames: 1,2 (-3) -> b+1,4 -> action_context='string_extension' -> valid_read
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=101,
                    startup=10,
                    outcome="blocked_safe",
                    dmg=0,
                    adv_on_end=-3,
                    emit_trailing_idle=False,
                )
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=109,
                    startup=18,
                    outcome="blocked_plus",
                    dmg=0,
                    adv_on_end=9,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

                # 4) Demo showcase: db+2,4 (125) guarded safe
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=125,  # db+2,4
                    startup=16,
                    outcome="blocked_safe",
                    dmg=0,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

        elif idx in (4, 5):
            # Late matches 4~5: opponent adapts to low_pokes (blocked/punished), mid_pokes stay solid
            for rep in range(2):
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=102,  # df+1
                    startup=13,
                    outcome="hit",
                    dmg=13,
                    adv_on_end=7,
                    leave_recovery_open=True,
                )
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=103 if rep == 0 else 111,  # b+1+4 / qcf+1 adapted!
                    startup=19 if rep == 0 else 18,
                    outcome="blocked_safe" if rep == 0 else "punished",
                    dmg=0 if rep == 0 else 28,
                    adv_on_end=-12,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

            if idx == 4:
                # Guarded -13 move and used slow 15F df+2 -> startup_too_slow missed punish
                cursor, p1_hp, p2_hp = _emit_p1_guard_blockstun(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    opp_move_id=902,
                    opp_on_block=-13,
                    follow_up_punish_move_id=106,  # df+2 (15F)
                    follow_up_startup=15,
                    follow_up_dmg=0,
                )
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=124,  # ws+1+2
                    startup=13,
                    outcome="hit",
                    dmg=25,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=902,  # unknown move_id demo sample
                    startup=15,
                    outcome="hit",
                    dmg=18,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)
            elif idx == 5:
                # Repeat df+1 (102) 3 times consecutively -> autopilot_repeat (while mid_poke stays solid)
                for rep_idx in range(3):
                    cursor, p1_hp, p2_hp = _emit_p1_attack(
                        frames,
                        match_id,
                        cursor,
                        p1_hp,
                        p2_hp,
                        move_id=102,
                        startup=13,
                        outcome="hit" if rep_idx < 2 else "blocked_safe",
                        dmg=13 if rep_idx < 2 else 0,
                        adv_on_end=7 if rep_idx < 2 else -1,
                    )
                    cursor = _emit_neutral_gap(
                        frames, match_id, cursor, 16, p1_hp, p2_hp
                    )
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=125,  # db+2,4
                    startup=16,
                    outcome="hit",
                    dmg=40,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=901,  # unknown move_id demo sample
                    startup=14,
                    outcome="whiffed",
                    dmg=0,
                    adv_on_end=0,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

        else:
            # Match 6: low_poke remains shut down, and in the last 5 advantage exchanges
            # opponent sidesteps CW 4 out of 5 times (80%) -> recommend_counter_adjustment('cw')
            cursor, p1_hp, p2_hp = _emit_p1_attack(
                frames,
                match_id,
                cursor,
                p1_hp,
                p2_hp,
                move_id=102,
                startup=13,
                outcome="hit",
                dmg=13,
                adv_on_end=7,
                leave_recovery_open=True,
            )
            cursor, p1_hp, p2_hp = _emit_p1_attack(
                frames,
                match_id,
                cursor,
                p1_hp,
                p2_hp,
                move_id=103,
                startup=19,
                outcome="blocked_safe",
                dmg=0,
                adv_on_end=-12,
            )
            cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

            # Demo showcase: unknown move_id 902 before final 5-turn CW loop
            cursor, p1_hp, p2_hp = _emit_p1_attack(
                frames,
                match_id,
                cursor,
                p1_hp,
                p2_hp,
                move_id=902,
                startup=15,
                outcome="blocked_safe",
                dmg=0,
                adv_on_end=0,
            )
            cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

            for step_turn in range(5):
                # Setup +5 advantage via df+1 hit, then follow-up advantage exchange
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=102,
                    startup=13,
                    outcome="hit",
                    dmg=13,
                    adv_on_end=5,
                    leave_recovery_open=True,
                )
                opp_flag = FLAG_STEP_CW if step_turn < 4 else FLAG_NONE
                follow_move = 112 if step_turn < 4 else 110  # f+1+2 linear vs CW, ff+2 guarded
                follow_startup = 17 if step_turn < 4 else 14
                follow_outcome = "whiffed" if step_turn < 4 else "blocked_safe"
                cursor, p1_hp, p2_hp = _emit_p1_attack(
                    frames,
                    match_id,
                    cursor,
                    p1_hp,
                    p2_hp,
                    move_id=follow_move,
                    startup=follow_startup,
                    outcome=follow_outcome,
                    dmg=0,
                    adv_on_end=0,
                    opp_step_flag=opp_flag,
                    distance=1.7,
                )
                cursor = _emit_neutral_gap(frames, match_id, cursor, 16, p1_hp, p2_hp)

        sim_data.append((match_meta, frames))

    return sim_data


def run_cheatsheet(
    moves_path: str | Path = DEFAULT_MOVES_PATH,
    max_difficulty: int = 3,
) -> str:
    moves = load_moves(moves_path)
    return generate_static_leo_cheatsheet(moves, max_difficulty=max_difficulty)


def run_demo(
    db_path: str = ":memory:",
    moves_path: str | Path = DEFAULT_MOVES_PATH,
) -> str:
    moves = load_moves(moves_path)
    moves_map = build_moves_map(moves)
    sim_matches = build_demo_deathmatch_frames()
    all_raw_frames: list[dict[str, Any]] = []
    matches_meta: dict[str, str] = {}

    with closing(init_db(db_path)) as conn:
        for match_meta, raw_frames in sim_matches:
            matches_meta[str(match_meta["match_id"])] = str(match_meta.get("p2_char") or "")
            all_raw_frames.extend(raw_frames)
            insert_match(conn, match_meta)
            # Persist deduplicated raw_frames into SQLite raw_frames table
            for frame in deduplicate_and_sort_frames(raw_frames):
                insert_raw_frame(conn, frame)

            # Exercise full raw_frames (including duplicates & hitstop) in extract_turns
            extracted = extract_turns(raw_frames, moves_map)
            audited = audit_reasoning(extracted, moves_map)
            for turn in audited:
                turn["match_id"] = match_meta["match_id"]
                insert_turn_event(conn, turn)

        persisted_events = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM turn_events ORDER BY match_id, start_frame, turn_id"
            ).fetchall()
        ]

    grouped_matches: list[list[dict[str, Any]]] = []
    by_match: dict[str, list[dict[str, Any]]] = {}
    for event in persisted_events:
        mid = str(event["match_id"])
        if mid not in by_match:
            by_match[mid] = []
            grouped_matches.append(by_match[mid])
        by_match[mid].append(event)

    return generate_match_report(
        persisted_events,
        moves_map,
        match_turns_list=grouped_matches,
        raw_frames=all_raw_frames,
        matches_meta=matches_meta,
    )


def build_demo_online_matches(fight_id: str = "DEMO12345678") -> list[dict[str, Any]]:
    """Build a deterministic 21-game Leo online ranked dataset for matchups --demo."""
    specs = [
        # (offset_min, p2_char, p2_id, p2_name, p1_r, p2_r, delta)
        # Set 1 vs Jin (3 games within 10m: L, W, W)
        (0, "Jin", "OPP_JIN1", "MishimaLab", 1, 3, -12.0),
        (4, "Jin", "OPP_JIN1", "MishimaLab", 3, 2, +14.0),
        (8, "Jin", "OPP_JIN1", "MishimaLab", 3, 1, +13.0),
        # Set 2 vs Xiaoyu (3 games: L, L, L - weakest #1: 0/4 overall)
        (40, "Xiaoyu", "OPP_XIAO1", "AOP_Master", 1, 3, -15.0),
        (44, "Xiaoyu", "OPP_XIAO1", "AOP_Master", 0, 3, -14.0),
        (48, "Xiaoyu", "OPP_XIAO1", "AOP_Master", 2, 3, -12.0),
        # Set 3 vs Lili (3 games: L, L, W - weakest #2: 1/4 overall)
        (90, "Lili", "OPP_LILI1", "Matterhorn", 0, 3, -14.0),
        (94, "Lili", "OPP_LILI1", "Matterhorn", 1, 3, -13.0),
        (98, "Lili", "OPP_LILI1", "Matterhorn", 3, 2, +15.0),
        # Set 4 vs King (3 games: L, W, L)
        (150, "King", "OPP_KING1", "GiantSwing", 2, 3, -11.0),
        (154, "King", "OPP_KING1", "GiantSwing", 3, 1, +13.0),
        (158, "King", "OPP_KING1", "GiantSwing", 1, 3, -12.0),
        # Set 5 vs Dragunov (3 games: L, W, W)
        (210, "Dragunov", "OPP_DRAG1", "WR2_Enjoyer", 2, 3, -11.0),
        (214, "Dragunov", "OPP_DRAG1", "WR2_Enjoyer", 3, 1, +13.0),
        (218, "Dragunov", "OPP_DRAG1", "WR2_Enjoyer", 3, 0, +12.0),
        # Set 6 vs Bryan (2 games: W, W - excluded from Top 3 weakest since < 3 games)
        (270, "Bryan", "OPP_BRY1", "TauntJet", 3, 1, +11.0),
        (274, "Bryan", "OPP_BRY1", "TauntJet", 3, 2, +10.0),
        # Additional single/2-game sets for Xiaoyu (L), Lili (L), King (W, L)
        (330, "Xiaoyu", "OPP_XIAO2", "PhoenixStance", 1, 3, -13.0),
        (360, "Lili", "OPP_LILI2", "SidestepQueen", 2, 3, -12.0),
        (390, "King", "OPP_KING2", "ChainThrow", 3, 2, +13.0),
        (394, "King", "OPP_KING2", "ChainThrow", 1, 3, -12.0),
    ]

    matches: list[dict[str, Any]] = []
    base_ts = 1797300000
    rating_cursor = 1850.0
    from datetime import datetime, timezone

    for idx, (offset_min, p2_char, p2_id, p2_name, p1_r, p2_r, delta) in enumerate(
        specs, start=1
    ):
        ts = base_ts + offset_min * 60
        played_at = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(
            timespec="seconds"
        )
        result = "win" if p1_r > p2_r else ("loss" if p1_r < p2_r else "draw")
        matches.append(
            {
                "battle_id": f"{ts}:{fight_id}:{p2_id}",
                "fight_id": fight_id,
                "played_at": played_at,
                "p1_char": "Leo",
                "p2_char": p2_char,
                "p2_fight_id": p2_id,
                "p2_name": p2_name,
                "p1_rounds": p1_r,
                "p2_rounds": p2_r,
                "result": result,
                "p1_rating_before": round(rating_cursor, 1),
                "p1_rating_delta": delta,
                "p2_rating_before": 1840.0 + idx * 3.0,
                "source": "wavu_wank",
            }
        )
        rating_cursor += delta

    return matches


def run_sync_wank(
    fight_id: str,
    db_path: str = DEFAULT_DB_PATH,
) -> str:
    """Fetch player history from Wavu Wank and persist matches into SQLite."""
    history = fetch_player_history(fight_id)
    matches = history["matches"]
    with closing(init_db(db_path)) as conn:
        for match in matches:
            upsert_online_match(conn, match)
        total_stored = len(get_online_matches(conn, fight_id=history["fight_id"]))

    lines = [
        f"Synced Wavu Wank player: {history['player_name']} ({history['fight_id']}, platform={history['platform']})",
        f"Source URL   : {history.get('source_url')}",
        f"Fetched Games: {len(matches)} (Total stored in {db_path}: {total_stored})",
    ]
    if history.get("ratings"):
        lines.append("Character Ratings:")
        for r in history["ratings"]:
            lines.append(
                f"  - {r['char']}: μ {r['mu']} (σ² {r.get('sigma_sq')}, {r.get('games')} games)"
            )
    return "\n".join(lines)


def run_matchups(
    fight_id: str | None = None,
    char_filter: str | None = None,
    min_games: int = 3,
    top_n: int = 3,
    recent_n: int = 50,
    db_path: str = DEFAULT_DB_PATH,
    demo: bool = False,
) -> str:
    """Analyze stored (or simulated demo) online matches and return Markdown report."""
    norm_id = normalize_fight_id(fight_id) if fight_id else None

    if demo:
        demo_id = norm_id or "DEMO12345678"
        with closing(init_db(":memory:")) as conn:
            for match in build_demo_online_matches(fight_id=demo_id):
                upsert_online_match(conn, match)
            matches = get_online_matches(conn, fight_id=demo_id, p1_char=char_filter)
    else:
        with closing(init_db(db_path)) as conn:
            matches = get_online_matches(conn, fight_id=norm_id, p1_char=char_filter)

    summary = analyze_matchups(
        matches,
        char_filter=char_filter,
        min_games=min_games,
        top_n=top_n,
        recent_n=recent_n,
    )
    return generate_matchup_report(summary)


def _parse_opponent_list(raw_opp: str | list[str] | None) -> list[str]:
    if not raw_opp:
        return []
    tokens = raw_opp if isinstance(raw_opp, list) else raw_opp.split(",")
    parsed: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        cleaned = str(tok).strip().strip("\"'").strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            parsed.append(cleaned)
    return parsed


def _build_demo_prep_moves(character: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    names = resolve_character_names(character)
    prefix = names["wavu_prefix"]
    slug = names["okizeme_slug"]

    cargo_payload = {
        "cargoquery": [
            {
                "title": {
                    "id": f"{prefix}-uf+1",
                    "input": "uf+1",
                    "parent": "None",
                    "name": "Demon's Wings",
                    "target": "m",
                    "startup": "i24~25",
                    "block": "-13",
                    "hit": "+20a",
                    "ch": "",
                    "crush": "pc7~23",
                    "notes": "Balcony Break",
                }
            },
            {
                "title": {
                    "id": f"{prefix}-b+1+2",
                    "input": "b+1+2",
                    "parent": "None",
                    "name": "Iron Mountain",
                    "target": "m",
                    "startup": "i42",
                    "block": "-11",
                    "hit": "+20a",
                    "ch": "",
                    "crush": "ps5~25",
                    "notes": "* Heat Engager\n* Balcony Break",
                }
            },
            {
                "title": {
                    "id": f"{prefix}-f,F+1+2",
                    "input": "f,F+1+2",
                    "parent": "None",
                    "name": "Raoh Thrust",
                    "target": "m",
                    "startup": "i13",
                    "block": "-8",
                    "hit": "+20a",
                    "ch": "",
                    "crush": "",
                    "notes": "* Heat Engager\n* 4 chip damage on block",
                }
            },
            {
                "title": {
                    "id": f"{prefix}-db+2",
                    "input": "db+2",
                    "parent": "None",
                    "name": "Hell Sweep Palm",
                    "target": "L",
                    "startup": "i23",
                    "block": "-18",
                    "hit": "+5",
                    "ch": "+26a",
                    "crush": "cs8~",
                    "notes": "Spike",
                }
            },
            {
                "title": {
                    "id": f"{prefix}-f,F+2",
                    "input": "f,F+2",
                    "parent": "None",
                    "name": "Demon God Fist",
                    "target": "M",
                    "startup": "i19~21",
                    "block": "-16",
                    "hit": "+35a",
                    "ch": "",
                    "crush": "",
                    "notes": "Tornado",
                }
            },
            {
                "title": {
                    "id": f"{prefix}-f,n,d,df${{justFrame}}2",
                    "input": "f,n,d,df:2",
                    "parent": "None",
                    "name": "Electric Wind God Fist",
                    "target": "h",
                    "startup": "i11~12",
                    "block": "+5",
                    "hit": "+32a",
                    "ch": "",
                    "crush": "",
                    "notes": "Chip damage on block",
                }
            },
            {
                "title": {
                    "id": f"{prefix}-qcf+2",
                    "input": "qcf+2",
                    "parent": "None",
                    "name": "Iron Hand",
                    "target": "m",
                    "startup": "i14~15",
                    "block": "-17",
                    "hit": "+25a",
                    "ch": "",
                    "crush": "",
                    "notes": "* Heat Engager",
                }
            },
        ]
    }
    oki_payload = [
        {"command": "uf+1", "wavu_id": f"{prefix}-uf+1", "tags": "pc7~23 bbr"},
        {"command": "b+1+2", "wavu_id": f"{prefix}-b+1+2", "tags": "he ps5~25"},
        {"command": "f,F+1+2", "wavu_id": f"{prefix}-f,F+1+2", "tags": "he chp"},
        {"command": "db+2", "wavu_id": f"{prefix}-db+2", "tags": "cs8~"},
        {"command": "f,F+2", "wavu_id": f"{prefix}-f,F+2", "tags": "trn"},
        {"command": "f,n,d,df:2", "wavu_id": f"{prefix}-f,n,d,df${{justFrame}}2", "tags": "chp"},
    ]
    oki_index = parse_okizeme_moves(oki_payload, slug)
    return parse_wavu_opponent_cargo(cargo_payload, names, okizeme_index=oki_index)


def run_prep(
    opponents: str | list[str] | None = None,
    limit: int = 8,
    out_path: str | None = None,
    from_weakest: bool = False,
    fight_id: str | None = None,
    char_filter: str | None = None,
    min_games: int = 3,
    top_n: int = 3,
    db_path: str = DEFAULT_DB_PATH,
    moves_path: str = str(DEFAULT_MOVES_PATH),
    demo: bool = False,
) -> str:
    """Generate Okizeme.gg-linked visual-cue counter prep tables for one or more opponents."""
    opp_list = _parse_opponent_list(opponents)

    if not opp_list and from_weakest:
        norm_id = normalize_fight_id(fight_id) if fight_id else None
        if demo:
            demo_id = norm_id or "DEMO12345678"
            with closing(init_db(":memory:")) as conn:
                for match in build_demo_online_matches(fight_id=demo_id):
                    upsert_online_match(conn, match)
                matches = get_online_matches(conn, fight_id=demo_id, p1_char=char_filter)
        else:
            with closing(init_db(db_path)) as conn:
                matches = get_online_matches(conn, fight_id=norm_id, p1_char=char_filter)
        summary = analyze_matchups(
            matches,
            char_filter=char_filter,
            min_games=min_games,
            top_n=top_n,
        )
        opp_list = [row["p2_char"] for row in summary.get("weakest_matchups", [])]

    if not opp_list:
        if demo:
            opp_list = ["Heihachi"]
        else:
            raise ValueError(
                "Specify --opp <CHAR[,CHAR...]> or --from-weakest with stored matchup records."
            )

    leo_moves = load_moves(moves_path)
    rendered_sections: list[str] = []
    for opp_name in opp_list:
        if demo:
            opp_moves, meta = _build_demo_prep_moves(opp_name)
        else:
            opp_moves, meta = fetch_opponent_moves(opp_name)
        prep = build_matchup_prep(
            opp_name,
            opp_moves,
            leo_moves,
            limit=limit,
            meta=meta,
        )
        rendered_sections.append(render_matchup_prep_markdown(prep))

    report = "\n\n---\n\n".join(rendered_sections)
    if out_path:
        target = Path(out_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(report + "\n", encoding="utf-8")
        return f"Saved matchup prep ({len(opp_list)} opponent(s): {', '.join(opp_list)}) to {target}"
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tekken8_analyzer",
        description="Tekken 8 Leo tactical cheatsheet, replay demo & Wavu Wank matchup CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    cs_parser = subparsers.add_parser(
        "cheatsheet",
        help="Print static Leo tactical cheatsheet from data/leo_moves.json",
    )
    cs_parser.add_argument(
        "--max-difficulty",
        type=int,
        default=3,
        help="Maximum execution_difficulty to include (default: 3)",
    )
    cs_parser.add_argument(
        "--moves-path",
        default=str(DEFAULT_MOVES_PATH),
        help="Path to leo_moves.json",
    )

    demo_parser = subparsers.add_parser(
        "demo",
        help="Run 6-match deathmatch raw_frames -> SQLite -> report simulation",
    )
    demo_parser.add_argument(
        "--db-path",
        default=":memory:",
        help="SQLite database path (default: :memory:)",
    )
    demo_parser.add_argument(
        "--moves-path",
        default=str(DEFAULT_MOVES_PATH),
        help="Path to leo_moves.json",
    )

    sync_parser = subparsers.add_parser(
        "sync-wank",
        help="Sync online ranked history from wank.wavu.wiki into SQLite",
    )
    sync_parser.add_argument(
        "--fight-id",
        required=True,
        help="Tekken 8 Fight ID (e.g. XXXX-XXXX-XXXX or Polaris ID)",
    )
    sync_parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite database path (default: {DEFAULT_DB_PATH})",
    )

    mu_parser = subparsers.add_parser(
        "matchups",
        help="Analyze character matchup win rates, tie-inclusive weakest Top N, rating bracket PnL, and trends",
    )
    mu_parser.add_argument(
        "--fight-id",
        default=None,
        help="Filter by Tekken 8 Fight ID",
    )
    mu_parser.add_argument(
        "--char",
        default=None,
        help="Filter by player character (e.g. Leo)",
    )
    mu_parser.add_argument(
        "--min-games",
        type=int,
        default=3,
        help="Minimum games for weakest Top N recommendation (default: 3)",
    )
    mu_parser.add_argument(
        "--top",
        type=int,
        default=3,
        help="Target count for weakest matchups Top N including ties (default: 3)",
    )
    mu_parser.add_argument(
        "--recent",
        type=int,
        default=50,
        help="Number of recent matches to compare against overall trend (default: 50)",
    )
    mu_parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite database path (default: {DEFAULT_DB_PATH})",
    )
    mu_parser.add_argument(
        "--demo",
        action="store_true",
        help="Run with simulated Leo PS5 ranked dataset in memory",
    )

    prep_parser = subparsers.add_parser(
        "prep",
        help="Generate Okizeme.gg-linked visual-cue counter cheatsheet for opponent characters",
    )
    prep_parser.add_argument(
        "--opp",
        default=None,
        help="Opponent character name(s), comma-separated (e.g. Heihachi or Heihachi,Leroy,'Armor King',Jun)",
    )
    prep_parser.add_argument(
        "--limit",
        type=int,
        default=8,
        help="Max moves per category table (default: 8)",
    )
    prep_parser.add_argument(
        "--out",
        default=None,
        help="Optional output Markdown file path",
    )
    prep_parser.add_argument(
        "--from-weakest",
        action="store_true",
        help="Automatically pull weakest matchups from online_matches DB",
    )
    prep_parser.add_argument(
        "--fight-id",
        default=None,
        help="Filter by Tekken 8 Fight ID when using --from-weakest",
    )
    prep_parser.add_argument(
        "--char",
        default="Leo",
        help="Filter by player character when using --from-weakest (default: Leo)",
    )
    prep_parser.add_argument(
        "--min-games",
        type=int,
        default=3,
        help="Minimum games for --from-weakest (default: 3)",
    )
    prep_parser.add_argument(
        "--top",
        type=int,
        default=3,
        help="Target Top N weakest matchups for --from-weakest (default: 3)",
    )
    prep_parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite database path for --from-weakest (default: {DEFAULT_DB_PATH})",
    )
    prep_parser.add_argument(
        "--moves-path",
        default=str(DEFAULT_MOVES_PATH),
        help="Path to leo_moves.json",
    )
    prep_parser.add_argument(
        "--demo",
        action="store_true",
        help="Use offline simulated opponent fixture without network requests",
    )

    from ui.server import DEFAULT_HOST, DEFAULT_PORT, serve_ui

    ui_parser = subparsers.add_parser(
        "ui",
        help="Start local web GUI server for matchup prep video player and stats dashboard",
    )
    ui_parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Bind address (default: {DEFAULT_HOST})",
    )
    ui_parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"TCP port (default: {DEFAULT_PORT})",
    )
    ui_parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite database path (default: {DEFAULT_DB_PATH})",
    )
    ui_parser.add_argument(
        "--fight-id",
        default=None,
        help="Default Tekken 8 Fight ID for matchups/sync dashboard",
    )
    ui_parser.add_argument(
        "--moves-path",
        default=str(DEFAULT_MOVES_PATH),
        help="Path to leo_moves.json",
    )
    ui_parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not automatically open the browser on server start",
    )

    from collector.offsets import DEFAULT_OFFSETS_PATH

    probe_parser = subparsers.add_parser(
        "probe",
        help="Attach read-only to Tekken 8 (Polaris-Win64-Shipping.exe) and print live move_id transitions",
    )
    probe_parser.add_argument(
        "--offsets",
        default=str(DEFAULT_OFFSETS_PATH),
        help=f"Path to memory_offsets.ini (default: {DEFAULT_OFFSETS_PATH})",
    )
    probe_parser.add_argument(
        "--sync-offsets",
        action="store_true",
        help="Download latest config/memory_address.ini from T8-FrameOfDestruction before probing",
    )
    probe_parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite DB path for custom_move_mappings lookup (default: {DEFAULT_DB_PATH})",
    )
    probe_parser.add_argument(
        "--interval",
        type=float,
        default=0.016,
        help="Polling interval in seconds (default: 0.016 ~= 60Hz)",
    )
    probe_parser.add_argument(
        "--max-seconds",
        type=float,
        default=None,
        help="Optional auto-stop duration in seconds",
    )
    probe_parser.add_argument(
        "--moves-path",
        default=str(DEFAULT_MOVES_PATH),
        help="Path to leo_moves.json",
    )
    probe_parser.add_argument(
        "--p2-char",
        default=None,
        help="Opponent character name for P2 move_id lookup (auto-detected from memory p2_char_id if omitted)",
    )
    probe_parser.add_argument(
        "--debug",
        action="store_true",
        help="Print a 1-time pointer-chain dereference trace and include startup/atk_type/state fields",
    )
    probe_parser.add_argument(
        "--raw",
        action="store_true",
        help="Disable non-attack motion and <=2F input-buffer filtering to inspect all raw move_id transitions",
    )

    from parser.move_classifier import DEFAULT_GAME_MOVE_IDS_PATH

    calibrate_parser = subparsers.add_parser(
        "calibrate-leo",
        help="Interactively capture Tekken 8 internal move_ids for Leo's 25 core moves in Practice Mode",
    )
    calibrate_parser.add_argument(
        "--offsets",
        default=str(DEFAULT_OFFSETS_PATH),
        help=f"Path to memory_offsets.ini (default: {DEFAULT_OFFSETS_PATH})",
    )
    calibrate_parser.add_argument(
        "--output",
        default=str(DEFAULT_GAME_MOVE_IDS_PATH),
        help=f"Path to leo_game_move_ids.json output file (default: {DEFAULT_GAME_MOVE_IDS_PATH})",
    )
    calibrate_parser.add_argument(
        "--only",
        default=None,
        help="Calibrate a single specific Leo command only (e.g. --only df+1)",
    )
    calibrate_parser.add_argument(
        "--missing-only",
        action="store_true",
        help="Only prompt for Leo moves that are not yet mapped in the output JSON",
    )
    calibrate_parser.add_argument(
        "--moves-path",
        default=str(DEFAULT_MOVES_PATH),
        help="Path to leo_moves.json",
    )
    calibrate_parser.add_argument(
        "--patch",
        default=None,
        help="Optional patch tag to store in leo_game_move_ids.json (default: existing patch or 3.03.06)",
    )
    calibrate_parser.add_argument(
        "--raw",
        action="store_true",
        help="Disable non-attack and <=2F input-buffer filtering during calibration capture",
    )

    cal_opp_parser = subparsers.add_parser(
        "calibrate-opponent",
        help="Interactively capture Tekken 8 internal move_ids for an opponent character (e.g. Jin)",
    )
    cal_opp_parser.add_argument(
        "--char",
        default="Jin",
        help="Opponent character name (default: Jin -> data/jin_moves.json)",
    )
    cal_opp_parser.add_argument(
        "--offsets",
        default=str(DEFAULT_OFFSETS_PATH),
        help=f"Path to memory_offsets.ini (default: {DEFAULT_OFFSETS_PATH})",
    )
    cal_opp_parser.add_argument(
        "--moves-path",
        default=None,
        help="Path to opponent moves JSON (default: data/<char>_moves.json)",
    )
    cal_opp_parser.add_argument(
        "--output",
        default=None,
        help="Path to output game move_ids JSON (default: data/<char>_game_move_ids.json)",
    )
    cal_opp_parser.add_argument(
        "--only",
        default=None,
        help="Calibrate a single specific opponent command only (e.g. --only d+2 or --only f,n,d,df+4)",
    )
    cal_opp_parser.add_argument(
        "--missing-only",
        action="store_true",
        help="Only prompt for opponent moves not yet mapped in the output JSON",
    )
    cal_opp_parser.add_argument(
        "--punishable-only",
        action="store_true",
        help="Filter calibration targets to punishable moves (-10F or worse on block) only",
    )
    cal_opp_parser.add_argument(
        "--side",
        choices=("p1", "p2"),
        default="p2",
        help="Which player slot is executing the opponent's moves in Practice Mode (default: p2)",
    )
    cal_opp_parser.add_argument(
        "--patch",
        default=None,
        help="Optional patch tag to store in output JSON (default: existing patch or 3.03.06)",
    )
    cal_opp_parser.add_argument(
        "--raw",
        action="store_true",
        help="Disable non-attack and <=2F input-buffer filtering during calibration capture",
    )

    find_offsets_parser = subparsers.add_parser(
        "find-offsets",
        help="Scan Tekken 8 (Polaris-Win64-Shipping.exe) read-only in Practice Mode to locate updated patch offsets",
    )
    find_offsets_parser.add_argument(
        "--offsets",
        default=str(DEFAULT_OFFSETS_PATH),
        help=f"Path to memory_offsets.ini (default: {DEFAULT_OFFSETS_PATH})",
    )
    find_offsets_parser.add_argument(
        "--write",
        action="store_true",
        help="Backup existing INI to .bak and write discovered RVA + PE timestamp/image_size into memory_offsets.ini",
    )
    find_offsets_parser.add_argument(
        "--radius-mb",
        type=int,
        default=16,
        help="Search radius around previous RVA in MB before falling back to full PE data sections (default: 16)",
    )
    find_offsets_parser.add_argument(
        "--wait-ms",
        type=int,
        default=80,
        help="Delay in milliseconds between 1st and 2nd frame_count verification reads (default: 80)",
    )

    record_parser = subparsers.add_parser(
        "record",
        help="Record ~60Hz read-only raw_frames from Tekken 8 into SQLite and print move usage summary",
    )
    record_parser.add_argument(
        "--db",
        default=DEFAULT_DB_PATH,
        help=f"SQLite database path (default: {DEFAULT_DB_PATH})",
    )
    record_parser.add_argument(
        "--p2-char",
        default=None,
        help="Opponent character name (auto-detected from memory if omitted)",
    )
    record_parser.add_argument(
        "--match-id",
        default=None,
        help="Optional match_id (auto-generated UTC timestamp ID if omitted)",
    )
    record_parser.add_argument(
        "--offsets",
        default=str(DEFAULT_OFFSETS_PATH),
        help=f"Path to memory_offsets.ini (default: {DEFAULT_OFFSETS_PATH})",
    )
    record_parser.add_argument(
        "--sync-offsets",
        action="store_true",
        help="Download latest config/memory_address.ini from T8-FrameOfDestruction before recording",
    )
    record_parser.add_argument(
        "--max-seconds",
        type=float,
        default=None,
        help="Optional maximum recording duration in seconds",
    )
    record_parser.add_argument(
        "--interval",
        type=float,
        default=0.016,
        help="Polling interval in seconds (default: 0.016 ~= 60Hz)",
    )
    record_parser.add_argument(
        "--moves-path",
        default=str(DEFAULT_MOVES_PATH),
        help="Path to leo_moves.json",
    )

    args = parser.parse_args(argv)
    if args.command == "cheatsheet":
        print(
            run_cheatsheet(
                moves_path=args.moves_path,
                max_difficulty=args.max_difficulty,
            )
        )
    elif args.command == "demo":
        print(
            run_demo(
                db_path=args.db_path,
                moves_path=args.moves_path,
            )
        )
    elif args.command == "sync-wank":
        print(run_sync_wank(fight_id=args.fight_id, db_path=args.db))
    elif args.command == "matchups":
        print(
            run_matchups(
                fight_id=args.fight_id,
                char_filter=args.char,
                min_games=args.min_games,
                top_n=args.top,
                recent_n=args.recent,
                db_path=args.db,
                demo=args.demo,
            )
        )
    elif args.command == "prep":
        print(
            run_prep(
                opponents=args.opp,
                limit=args.limit,
                out_path=args.out,
                from_weakest=args.from_weakest,
                fight_id=args.fight_id,
                char_filter=args.char,
                min_games=args.min_games,
                top_n=args.top,
                db_path=args.db,
                moves_path=args.moves_path,
                demo=args.demo,
            )
        )
    elif args.command == "ui":
        return serve_ui(
            host=args.host,
            port=args.port,
            db_path=args.db,
            fight_id=args.fight_id,
            moves_path=args.moves_path,
            no_open=args.no_open,
        )
    elif args.command == "probe":
        return run_probe(
            offsets_path=args.offsets,
            sync_offsets=args.sync_offsets,
            db_path=args.db,
            interval=args.interval,
            max_seconds=args.max_seconds,
            moves_path=args.moves_path,
            p2_char=args.p2_char,
            debug=args.debug,
            raw=args.raw,
        )
    elif args.command == "calibrate-leo":
        return run_calibrate_leo(
            offsets_path=args.offsets,
            output_path=args.output,
            only_command=args.only,
            missing_only=args.missing_only,
            moves_path=args.moves_path,
            patch_tag=args.patch,
            raw=args.raw,
        )
    elif args.command == "calibrate-opponent":
        return run_calibrate_opponent(
            character=args.char,
            offsets_path=args.offsets,
            moves_path=args.moves_path,
            output_path=args.output,
            only_command=args.only,
            missing_only=args.missing_only,
            punishable_only=args.punishable_only,
            side=args.side,
            patch_tag=args.patch,
            raw=args.raw,
        )
    elif args.command == "find-offsets":
        return run_find_offsets(
            offsets_path=args.offsets,
            write=args.write,
            radius_mb=args.radius_mb,
            wait_ms=args.wait_ms,
        )
    elif args.command == "record":
        return run_record(
            db_path=args.db,
            p2_char=args.p2_char,
            match_id=args.match_id,
            offsets_path=args.offsets,
            sync_offsets=args.sync_offsets,
            max_seconds=args.max_seconds,
            interval=args.interval,
            moves_path=args.moves_path,
        )
    return 0


def run_probe(
    *,
    offsets_path: str | Path,
    sync_offsets: bool = False,
    db_path: str | Path = DEFAULT_DB_PATH,
    interval: float = 0.016,
    max_seconds: float | None = None,
    moves_path: str | Path = DEFAULT_MOVES_PATH,
    p2_char: str | None = None,
    debug: bool = False,
    raw: bool = False,
) -> int:
    """Attach read-only to Tekken 8 and stream move_id transitions until Ctrl+C."""
    from collector.memory_reader import Tekken8MemoryReader
    from collector.offsets import load_memory_offsets, sync_offsets_from_github
    from collector.recorder import format_pointer_chain_diagnostics, run_probe_loop
    from db.database import get_custom_move_mappings

    if sync_offsets:
        offsets = sync_offsets_from_github(offsets_path)
        print(f"오프셋 동기화 완료: {offsets_path} (패치 힌트: {offsets.patch_hint})")
    else:
        offsets = load_memory_offsets(offsets_path)

    leo_moves = load_moves(moves_path)
    custom_mappings: dict[int, dict[str, Any]] = {}
    if str(db_path) != ":memory:" and Path(db_path).exists():
        with closing(init_db(db_path)) as conn:
            custom_mappings = get_custom_move_mappings(conn, character="Leo")

    reader = Tekken8MemoryReader(offsets, warn_fn=print)
    mode_label = "RAW 원시 모드" if raw else "공격 필터링 모드 (비공격/<=2F 선입력 제외)"
    p2_label = p2_char if p2_char else "메모리 자동 감지"
    print(
        f"[probe] '{offsets.process_name}' 읽기 전용 연결 시도 중... "
        f"(오프셋: {offsets_path}, 패치: {offsets.patch_hint}, P2: {p2_label}, 주기: {interval:.3f}s, {mode_label})"
    )
    with reader:
        print(
            f"[probe] 연결 성공! 모듈 베이스=0x{reader.backend.get_module_base():X}. "
            "기술을 입력하면 실시간 출력됩니다 (종료: Ctrl+C)."
        )
        pe_meta, pe_warning = reader.check_binary_version()
        if pe_warning:
            print(pe_warning)
        if debug:
            if pe_meta is not None:
                print(
                    f"[debug] 실행 중 PE 헤더: timestamp=0x{pe_meta.timestamp:x}, "
                    f"image_size=0x{pe_meta.image_size:x}, sections={len(pe_meta.sections)}"
                )
            else:
                print("[debug] 실행 중 PE 헤더를 읽지 못했습니다.")
            print(
                format_pointer_chain_diagnostics(
                    "player_data_pointer_offset",
                    reader.diagnose_pointer_chain(),
                )
            )
            if offsets.opponent_side_chain:
                opp_ptr_chain = (
                    offsets.opponent_side_chain[:-1]
                    if len(offsets.opponent_side_chain) > 1
                    else offsets.opponent_side_chain
                )
                print(
                    format_pointer_chain_diagnostics(
                        "opponent_side",
                        reader.diagnose_pointer_chain(opp_ptr_chain),
                    )
                )
        run_probe_loop(
            reader,
            leo_moves=leo_moves,
            custom_mappings=custom_mappings,
            p2_char=p2_char,
            db_path=db_path,
            interval=interval,
            max_seconds=max_seconds,
            raw=raw,
            debug=debug,
        )
    return 0


def run_calibrate_leo(
    *,
    offsets_path: str | Path,
    output_path: str | Path,
    only_command: str | None = None,
    missing_only: bool = False,
    moves_path: str | Path = DEFAULT_MOVES_PATH,
    patch_tag: str | None = None,
    raw: bool = False,
    backend: Any = None,
) -> int:
    """Attach read-only to Tekken 8 Practice Mode and calibrate Leo's 25 core move_ids."""
    from collector.calibrator import run_calibration_session
    from collector.memory_reader import Tekken8MemoryReader
    from collector.offsets import load_memory_offsets

    offsets = load_memory_offsets(offsets_path)
    leo_moves = load_moves(moves_path)
    reader = Tekken8MemoryReader(offsets, backend=backend, warn_fn=print)

    print(
        f"[calibrate-leo] '{offsets.process_name}' 읽기 전용 연결 시도 중... "
        f"(오프셋: {offsets_path}, 출력: {output_path})"
    )
    with reader:
        print(
            f"[calibrate-leo] 연결 성공! 모듈 베이스=0x{reader.backend.get_module_base():X}. "
            "연습 모드(1P 레오)에서 안내되는 기술을 1회씩 입력하세요."
        )
        _pe_meta, pe_warning = reader.check_binary_version()
        if pe_warning:
            print(pe_warning)
        run_calibration_session(
            reader,
            leo_moves=leo_moves,
            output_path=output_path,
            only_command=only_command,
            missing_only=missing_only,
            patch_tag=patch_tag,
            raw=raw,
        )
    return 0


def run_calibrate_opponent(
    *,
    character: str = "Jin",
    offsets_path: str | Path,
    moves_path: str | Path | None = None,
    output_path: str | Path | None = None,
    only_command: str | None = None,
    missing_only: bool = False,
    punishable_only: bool = False,
    side: str = "p2",
    patch_tag: str | None = None,
    raw: bool = False,
    backend: Any = None,
) -> int:
    """Attach read-only to Tekken 8 Practice Mode and calibrate opponent move_ids (supports --punishable-only)."""
    import re
    from collector.calibrator import run_calibration_session
    from collector.memory_reader import Tekken8MemoryReader
    from collector.offsets import load_memory_offsets

    slug = re.sub(r"[^a-z0-9]+", "_", character.strip().lower()).strip("_")
    data_dir = Path(__file__).resolve().parent / "data"
    resolved_moves_path = Path(moves_path) if moves_path else (data_dir / f"{slug}_moves.json")
    resolved_output_path = (
        Path(output_path) if output_path else (data_dir / f"{slug}_game_move_ids.json")
    )

    if not resolved_moves_path.is_file():
        raise FileNotFoundError(
            f"Opponent moves DB not found: {resolved_moves_path}. "
            f"Run 'python3 scripts/sync_frame_data.py --char {character}' first."
        )

    offsets = load_memory_offsets(offsets_path)
    opp_moves = load_moves(resolved_moves_path)
    reader = Tekken8MemoryReader(offsets, backend=backend, warn_fn=print)

    filter_note = "딜캐 가능(-10F↓) 전용" if punishable_only else "전체 수록 기술"
    print(
        f"[calibrate-opponent:{character}] '{offsets.process_name}' 읽기 전용 연결 시도 중... "
        f"(DB: {resolved_moves_path}, 출력: {resolved_output_path}, 대상: {filter_note}, 슬롯: {side.upper()})"
    )
    with reader:
        print(
            f"[calibrate-opponent:{character}] 연결 성공! 모듈 베이스=0x{reader.backend.get_module_base():X}."
        )
        _pe_meta, pe_warning = reader.check_binary_version()
        if pe_warning:
            print(pe_warning)
        run_calibration_session(
            reader,
            leo_moves=opp_moves,
            output_path=resolved_output_path,
            character=character,
            player=side,
            only_command=only_command,
            missing_only=missing_only,
            punishable_only=punishable_only,
            patch_tag=patch_tag,
            raw=raw,
        )
    return 0


def run_find_offsets(
    *,
    offsets_path: str | Path,
    write: bool = False,
    radius_mb: int = 16,
    wait_ms: int = 80,
    backend: Any = None,
) -> int:
    """Scan Tekken 8 process read-only to locate updated patch offsets and optionally update INI."""
    from collector.memory_reader import (
        CHARACTER_ID_MAP,
        WindowsProcessMemoryBackend,
        check_pe_version_mismatch,
    )
    from collector.offset_finder import find_offsets
    from collector.offsets import load_memory_offsets, update_memory_offsets_file

    offsets = load_memory_offsets(offsets_path)
    mem_backend = (
        backend
        if backend is not None
        else WindowsProcessMemoryBackend(offsets.process_name)
    )
    print(
        f"[find-offsets] '{offsets.process_name}' 읽기 전용 오프셋 탐색 시작 "
        f"(기준 INI: {offsets_path}, 패치: {offsets.patch_hint}, 탐색 반경: ±{radius_mb}MB)"
    )

    with mem_backend:
        pe_meta = mem_backend.read_pe_metadata()
        warn = check_pe_version_mismatch(offsets, pe_meta)
        if warn:
            print(warn)

        result = find_offsets(
            mem_backend,
            offsets,
            radius_mb=radius_mb,
            verify_wait_sec=max(0.0, wait_ms / 1000.0),
        )

    for line in result.logs:
        print(line)

    if not result.found or result.player_data_rva is None:
        print(
            f"[find-offsets] 탐색 실패 (스캔량: {result.bytes_scanned / (1024 * 1024):.2f}MB, "
            f"검증 후보: {result.candidates_checked}건)"
        )
        return 1

    chain_str = " ".join(f"0x{x:x}" for x in result.player_data_chain)
    p1_name = (
        CHARACTER_ID_MAP.get(result.p1_char_id, f"ID:{result.p1_char_id}")
        if result.p1_char_id is not None
        else "Unknown"
    )
    p2_name = (
        CHARACTER_ID_MAP.get(result.p2_char_id, f"ID:{result.p2_char_id}")
        if result.p2_char_id is not None
        else "Unknown"
    )
    print("")
    print("=== 새 오프셋 탐색 결과 ===")
    print(f"- 탐색 방식               : {result.method}")
    print(f"- player_data_pointer_offset : {chain_str}")
    if result.opponent_side_chain:
        opp_str = " ".join(f"0x{x:x}" for x in result.opponent_side_chain)
        print(f"- opponent_side           : {opp_str}")
    print(
        f"- 링버퍼 프레임 검증      : {result.verified_frame_1} -> {result.verified_frame_2} (증가 확인)"
    )
    print(
        f"- 캐릭터 ID 검증          : P1={p1_name}({result.p1_char_id}), "
        f"P2={p2_name}({result.p2_char_id})"
    )
    print(
        f"- 스캔 통계               : {result.bytes_scanned / (1024 * 1024):.2f}MB 스캔 / "
        f"후보 {result.candidates_checked}건 검증"
    )

    if write:
        backup_path, updated = update_memory_offsets_file(
            offsets_path,
            new_player_rva=result.player_data_rva,
            new_opponent_side_rva=result.opponent_side_rva,
            pe_timestamp=result.pe_metadata.timestamp if result.pe_metadata else None,
            image_size=result.pe_metadata.image_size if result.pe_metadata else None,
            create_backup=True,
        )
        print(f"- 백업 파일 생성          : {backup_path}")
        print(
            f"- INI 갱신 완료           : {offsets_path} "
            f"(timestamp=0x{updated.pe_timestamp or 0:x}, image_size=0x{updated.image_size or 0:x})"
        )
    else:
        print(
            "  -> 위 결과를 파일에 반영하려면 '--write' 옵션을 붙여 다시 실행하세요."
        )
    return 0


def run_record(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    p2_char: str | None = None,
    match_id: str | None = None,
    offsets_path: str | Path | None = None,
    sync_offsets: bool = False,
    max_seconds: float | None = None,
    interval: float = 0.016,
    moves_path: str | Path = DEFAULT_MOVES_PATH,
) -> int:
    """Record ~60Hz read-only raw_frames from Tekken 8 into SQLite and print usage summary."""
    from collector.memory_reader import Tekken8MemoryReader
    from collector.offsets import (
        DEFAULT_OFFSETS_PATH,
        load_memory_offsets,
        sync_offsets_from_github,
    )
    from collector.recorder import run_record_loop

    target_offsets = offsets_path or DEFAULT_OFFSETS_PATH
    if sync_offsets:
        offsets = sync_offsets_from_github(target_offsets)
        print(f"오프셋 동기화 완료: {target_offsets} (패치 힌트: {offsets.patch_hint})")
    else:
        offsets = load_memory_offsets(target_offsets)

    leo_moves = load_moves(moves_path)
    reader = Tekken8MemoryReader(offsets, warn_fn=print)
    print(
        f"[record] '{offsets.process_name}' 읽기 전용 녹화 시작 "
        f"(DB: {db_path}, 오프셋: {target_offsets}, 종료: Ctrl+C)"
    )
    with reader:
        print(
            f"[record] 연결 성공! 모듈 베이스=0x{reader.backend.get_module_base():X}. "
            "리플레이 또는 연습 모드를 재생하세요..."
        )
        _pe_meta, pe_warning = reader.check_binary_version()
        if pe_warning:
            print(pe_warning)
        run_record_loop(
            reader,
            db_path=db_path,
            leo_moves=leo_moves,
            p2_char=p2_char,
            match_id=match_id,
            version_tag=offsets.patch_hint,
            interval=interval,
            max_seconds=max_seconds,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
