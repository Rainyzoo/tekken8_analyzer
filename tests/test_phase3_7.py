"""Phase 3.7 tests: reach-aware punish filter, Wavu reach/1st-hit sync, and context-aware reasoning audit."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

from analyzer.core_engine import (
    audit_reasoning,
    detect_missed_punishes,
    evaluate_punish_opportunities,
)
from analyzer.report_generator import generate_match_report
from parser.move_classifier import build_moves_map, load_moves
from parser.turn_extractor import (
    FLAG_ATTACK,
    FLAG_BLOCKSTUN,
    FLAG_COUNTER,
    FLAG_CROUCH,
    FLAG_GUARD,
    FLAG_HITSTUN,
    FLAG_NONE,
    extract_turns,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.sync_frame_data import (  # noqa: E402
    merge_moves,
    parse_first_hit_level,
    parse_reach,
    parse_wavu_cargo_json,
)

LEO_MOVES_PATH = PROJECT_ROOT / "data" / "leo_moves.json"


@pytest.fixture(scope="module")
def leo_moves() -> list[dict]:
    return load_moves(LEO_MOVES_PATH)


@pytest.fixture(scope="module")
def leo_moves_map(leo_moves: list[dict]) -> dict[int, dict]:
    return build_moves_map(leo_moves)


def _cmd_id_map(leo_moves: list[dict]) -> dict[str, int]:
    return {m["command"]: m["move_id"] for m in leo_moves}


# ---------------------------------------------------------------------------
# 1. Wavu Wiki Reach Sync & First-Hit Level Tests
# ---------------------------------------------------------------------------


def test_parse_reach_and_first_hit_level_helpers() -> None:
    assert parse_reach("2.17") == 2.17
    assert parse_reach("2.0") == 2.0
    assert parse_reach("∞") is None
    assert parse_reach("inf") is None
    assert parse_reach("") is None
    assert parse_reach(None) is None

    assert parse_first_hit_level("h,m") == "high"
    assert parse_first_hit_level("h,,m") == "high"
    assert parse_first_hit_level("m,h") == "mid"
    assert parse_first_hit_level("sm,m") == "mid"
    assert parse_first_hit_level("l,h") == "low"
    assert parse_first_hit_level("") == "high"


def test_wavu_cargo_parent_reach_inheritance_and_override_fallback() -> None:
    payload = {
        "cargoquery": [
            {
                "title": {
                    "id": "Leo-2",
                    "parent": "",
                    "startup": "i11",
                    "target": "h",
                    "reach": "1.95",
                    "tracksLeft": "",
                    "tracksRight": "",
                    "crush": "",
                    "block": "-1",
                    "hit": "+8",
                    "ch": "",
                    "notes": "",
                }
            },
            {
                "title": {
                    "id": "Leo-2,2",
                    "parent": "Leo-2",
                    "startup": "",
                    "target": "m",
                    "reach": "2.40",  # should lose to parent Leo-2 reach (1.95)
                    "tracksLeft": "",
                    "tracksRight": "",
                    "crush": "",
                    "block": "-12",
                    "hit": "+6",
                    "ch": "",
                    "notes": "",
                }
            },
            {
                "title": {
                    "id": "Leo-df+1",
                    "parent": "",
                    "startup": "i13",
                    "target": "m",
                    "reach": "2.08",
                    "tracksLeft": "0",
                    "tracksRight": "0",
                    "crush": "",
                    "block": "-1",
                    "hit": "+7",
                    "ch": "",
                    "notes": "",
                }
            },
            {
                "title": {
                    "id": "Leo-uf+4",
                    "parent": "",
                    "startup": "i15",
                    "target": "m",
                    "reach": "∞",  # empty/infinite -> override fallback
                    "tracksLeft": "",
                    "tracksRight": "",
                    "crush": "js9~",
                    "block": "-13",
                    "hit": "+30a",
                    "ch": "",
                    "notes": "",
                }
            },
            {
                "title": {
                    "id": "Leo-db+4",
                    "parent": "",
                    "startup": "i20",
                    "target": "l",
                    "reach": "",  # empty & no override -> unknown
                    "tracksLeft": "",
                    "tracksRight": "",
                    "crush": "",
                    "block": "-18",
                    "hit": "+4",
                    "ch": "+26a",
                    "notes": "",
                }
            },
        ]
    }

    parsed = parse_wavu_cargo_json(payload)
    assert parsed["2,2"]["parent_command"] == "2"
    assert parsed["2,2"]["first_hit_level"] == "high"
    assert parsed["2,2"]["max_reach_wavu"] == 1.95
    assert parsed["2,2"]["reach_source_wavu"] == "wavu_wiki_parent"
    assert parsed["df+1"]["max_reach_wavu"] == 2.08
    assert parsed["df+1"]["reach_source_wavu"] == "wavu_wiki"
    assert parsed["uf+4"]["max_reach_wavu"] is None
    assert parsed["uf+4"]["is_evasive_or_parry"] is True

    overrides = [
        {
            "move_id": 117,
            "name": "투투",
            "command": "2,2",
            "stance": "standing",
            "can_punish": True,
            "max_reach": 1.80,
            "tracks_cw": False,
            "tracks_ccw": False,
            "weak_to_cw": True,
            "weak_to_ccw": True,
            "execution_difficulty": 1,
        },
        {
            "move_id": 102,
            "name": "왼어퍼",
            "command": "df+1",
            "stance": "standing",
            "can_punish": True,
            "max_reach": 2.00,
            "tracks_cw": False,
            "tracks_ccw": False,
            "weak_to_cw": True,
            "weak_to_ccw": True,
            "execution_difficulty": 1,
        },
        {
            "move_id": 107,
            "name": "컷킥",
            "command": "uf+4",
            "stance": "standing",
            "can_punish": True,
            "max_reach": 2.05,
            "tracks_cw": False,
            "tracks_ccw": False,
            "weak_to_cw": True,
            "weak_to_ccw": True,
            "execution_difficulty": 1,
        },
        {
            "move_id": 105,
            "name": "하단 견제",
            "command": "db+4",
            "stance": "standing",
            "can_punish": False,
            "tracks_cw": False,
            "tracks_ccw": True,
            "weak_to_cw": True,
            "weak_to_ccw": False,
            "execution_difficulty": 1,
        },
    ]

    merged = {m["command"]: m for m in merge_moves(parsed, overrides)}
    assert merged["2,2"]["max_reach"] == 1.95
    assert merged["2,2"]["reach_source"] == "wavu_wiki_parent"
    assert merged["2,2"]["first_hit_level"] == "high"
    assert merged["df+1"]["max_reach"] == 2.08
    assert merged["df+1"]["reach_source"] == "wavu_wiki"
    assert merged["uf+4"]["max_reach"] == 2.05
    assert merged["uf+4"]["reach_source"] == "manual_override"
    assert merged["uf+4"]["is_evasive_or_parry"] is True
    assert merged["db+4"]["max_reach"] is None
    assert merged["db+4"]["reach_source"] == "unknown"


def test_leo_moves_json_first_hit_level_and_evasive_flags(
    leo_moves: list[dict],
) -> None:
    by_cmd = {m["command"]: m for m in leo_moves}

    for high_starter in ("1,2", "1,4", "2,2", "uf+1,2", "f+2,2"):
        assert by_cmd[high_starter]["first_hit_level"] == "high"
    for mid_starter in ("df+1", "b+2,1+2", "ws+4,1+2", "ws+2"):
        assert by_cmd[mid_starter]["first_hit_level"] == "mid"

    assert by_cmd["b+1+3"]["is_evasive_or_parry"] is True
    assert by_cmd["uf+4"]["is_evasive_or_parry"] is True
    assert by_cmd["1+2"]["is_power_crush"] is True

    # All can_punish moves should have numeric max_reach configured
    for move in leo_moves:
        if move["can_punish"]:
            assert isinstance(move["max_reach"], (int, float))
            assert move["max_reach"] > 0


# ---------------------------------------------------------------------------
# 2. Reach-Aware Punish Filtering & Crouch-Recovery Exclusion Tests
# ---------------------------------------------------------------------------


def test_detect_missed_punishes_three_tier_reach_classification(
    leo_moves_map: dict[int, dict],
) -> None:
    # Standing -13F punishes:
    # - 1,2 / 1,4: max_reach 1.90
    # - 2,2: max_reach 1.95
    # - df+1: max_reach 2.05
    # - uf+1,2: max_reach 2.15
    # With reach_margin=0.15:
    # - distance=1.80 -> 1.80 <= 1.95-0.15=1.80 (2,2, df+1, uf+1,2 confirmed)
    # - distance=2.10 -> all <= 13F fail (max_reach - 0.15 <= 2.00 < 2.10),
    #   but df+1 (2.20 >= 2.10) & uf+1,2 (2.30 >= 2.10) fit borderline!
    # - distance=2.55 -> all <= 13F have max_reach + 0.15 <= 2.30 < 2.55 -> pushback_safe!
    events = [
        {
            "turn_id": 1,
            "match_id": "m_reach",
            "start_frame": 100,
            "guard_stance": "standing",
            "distance": 1.80,
            "p1_move_id": None,
            "opp_last_block_adv": -13,
            "opp_recover_crouching": False,
        },
        {
            "turn_id": 2,
            "match_id": "m_reach",
            "start_frame": 200,
            "guard_stance": "standing",
            "distance": 2.10,
            "p1_move_id": None,
            "opp_last_block_adv": -13,
            "opp_recover_crouching": False,
        },
        {
            "turn_id": 3,
            "match_id": "m_reach",
            "start_frame": 300,
            "guard_stance": "standing",
            "distance": 2.55,
            "p1_move_id": None,
            "opp_last_block_adv": -13,
            "opp_recover_crouching": False,
        },
    ]

    evaluation = evaluate_punish_opportunities(events, leo_moves_map, reach_margin=0.15)
    assert [m["turn_id"] for m in evaluation["confirmed_misses"]] == [1]
    assert [m["turn_id"] for m in evaluation["borderline_misses"]] == [2]
    assert [m["turn_id"] for m in evaluation["pushback_safe"]] == [3]

    confirmed = evaluation["confirmed_misses"][0]
    assert confirmed["range_status"] == "confirmed_miss"
    assert "df+1" in confirmed["recommended_moves"]
    assert "uf+1,2" in confirmed["recommended_moves"]
    assert "1,2" not in confirmed["recommended_moves"]  # 1.90 - 0.15 = 1.75 < 1.80

    borderline = evaluation["borderline_misses"][0]
    assert borderline["range_status"] == "borderline_range"
    assert "uf+1,2" in borderline["recommended_moves"]

    safe = evaluation["pushback_safe"][0]
    assert safe["range_status"] == "pushback_safe"

    missed = detect_missed_punishes(events, leo_moves_map, reach_margin=0.15)
    assert [m["turn_id"] for m in missed] == [1, 2]
    assert [m["range_status"] for m in missed] == ["confirmed_miss", "borderline_range"]


def test_detect_missed_punishes_excludes_high_starters_on_crouch_recovery(
    leo_moves_map: dict[int, dict],
) -> None:
    events = [
        {
            "turn_id": 10,
            "match_id": "m_oppcrouch",
            "start_frame": 120,
            "guard_stance": "standing",
            "distance": 1.65,
            "p1_move_id": None,
            "opp_last_block_adv": -14,
            "opp_recover_crouching": True,
        }
    ]

    missed = detect_missed_punishes(events, leo_moves_map, reach_margin=0.15)
    assert len(missed) == 1
    recs = missed[0]["recommended_moves"]

    for high_move in ("1,2", "1,4", "2,2", "uf+1,2", "f+2,2"):
        assert high_move not in recs
    for mid_move in ("df+1", "b+2,1+2"):
        assert mid_move in recs


# ---------------------------------------------------------------------------
# 3. Turn Extractor Tests (Blockstun Exit Distance, Crouch Recovery, Action Context)
# ---------------------------------------------------------------------------


def test_turn_extractor_records_blockstun_exit_distance_and_crouch_recovery(
    leo_moves_map: dict[int, dict],
) -> None:
    # Guard turn opens on contact (1.50), pushback reaches 2.65 by blockstun exit.
    raw_frames = [
        {
            "match_id": "m_pushback",
            "game_frame_count": 99,
            "p1_move_id": None,
            "p2_move_id": 915,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_GUARD,
            "p2_state_flags": FLAG_ATTACK | FLAG_CROUCH,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.50,
        },
        {
            "match_id": "m_pushback",
            "game_frame_count": 100,
            "p1_move_id": None,
            "p2_move_id": 915,
            "p1_rem_recovery": 13,
            "p2_rem_recovery": 27,  # -14 blockstun
            "p1_state_flags": FLAG_GUARD | FLAG_BLOCKSTUN,
            "p2_state_flags": FLAG_ATTACK | FLAG_CROUCH,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.50,
        },
        {
            "match_id": "m_pushback",
            "game_frame_count": 107,
            "p1_move_id": None,
            "p2_move_id": 915,
            "p1_rem_recovery": 6,
            "p2_rem_recovery": 20,
            "p1_state_flags": FLAG_GUARD | FLAG_BLOCKSTUN,
            "p2_state_flags": FLAG_ATTACK | FLAG_CROUCH,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 2.20,
        },
        {
            "match_id": "m_pushback",
            "game_frame_count": 113,
            "p1_move_id": None,
            "p2_move_id": None,
            "p1_rem_recovery": 0,  # blockstun exits here
            "p2_rem_recovery": 14,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_CROUCH,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 2.65,
        },
    ]

    turns = extract_turns(raw_frames, leo_moves_map)
    assert len(turns) == 1
    assert turns[0]["opp_last_block_adv"] == -14
    assert turns[0]["distance"] == pytest.approx(2.65)
    assert bool(turns[0]["opp_recover_crouching"]) is True

    # Because exit distance 2.65 > f+2,2 reach (2.50 + 0.15) and crouch recovery
    # also rules out high starters, this is not falsely flagged as missed punish.
    assert detect_missed_punishes(turns, leo_moves_map, reach_margin=0.15) == []


def test_turn_extractor_tags_string_extension_and_stance_followup(
    leo_moves: list[dict],
) -> None:
    cmd_to_id = _cmd_id_map(leo_moves)
    # Build custom moves map including a parent move ("b+1"), child ("b+1,4"),
    # and a stance move ("knk+2" with stance="stance").
    moves_map = build_moves_map(leo_moves)
    moves_map[9001] = {
        "move_id": 9001,
        "name": "보법",
        "command": "b+1",
        "parent_command": None,
        "stance": "standing",
        "can_punish": False,
        "startup": 18,
        "hit_level": "mid",
        "first_hit_level": "mid",
        "on_block": -12,
        "on_hit": 0,
        "on_ch": 0,
        "is_homing": False,
        "is_power_crush": False,
        "is_evasive": False,
        "is_evasive_or_parry": False,
        "tracks_cw": False,
        "tracks_ccw": False,
        "weak_to_cw": True,
        "weak_to_ccw": True,
        "execution_difficulty": 1,
        "notes": "",
    }
    moves_map[9002] = {
        "move_id": 9002,
        "name": "금계 2",
        "command": "knk+2",
        "parent_command": "b+1,4",
        "stance": "stance",
        "can_punish": False,
        "startup": 13,
        "hit_level": "high",
        "first_hit_level": "high",
        "on_block": -5,
        "on_hit": 15,
        "on_ch": 25,
        "is_homing": False,
        "is_power_crush": False,
        "is_evasive": False,
        "is_evasive_or_parry": False,
        "tracks_cw": False,
        "tracks_ccw": False,
        "weak_to_cw": True,
        "weak_to_ccw": True,
        "execution_difficulty": 1,
        "notes": "",
    }

    b14_id = cmd_to_id["b+1,4"]
    raw_frames = [
        # 1) Neutral starter b+1 (blocked, then brief 1-frame neutral gap before b+1,4)
        {
            "match_id": "m_ctx",
            "game_frame_count": 100,
            "p1_move_id": 9001,
            "p2_move_id": None,
            "p1_rem_recovery": 12,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_ATTACK,
            "p2_state_flags": FLAG_GUARD | FLAG_BLOCKSTUN,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.6,
        },
        {
            "match_id": "m_ctx",
            "game_frame_count": 105,
            "p1_move_id": None,
            "p2_move_id": None,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_NONE,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.6,
        },
        # 2) b+1,4 whose parent_command is "b+1" -> string_extension
        {
            "match_id": "m_ctx",
            "game_frame_count": 106,
            "p1_move_id": b14_id,
            "p2_move_id": None,
            "p1_rem_recovery": 10,
            "p2_rem_recovery": 4,
            "p1_state_flags": FLAG_ATTACK,
            "p2_state_flags": FLAG_GUARD | FLAG_BLOCKSTUN,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.55,
        },
        # 3) Immediate chain into stance followup knk+2 (stance="stance")
        {
            "match_id": "m_ctx",
            "game_frame_count": 110,
            "p1_move_id": 9002,
            "p2_move_id": None,
            "p1_rem_recovery": 8,
            "p2_rem_recovery": 2,
            "p1_state_flags": FLAG_ATTACK,
            "p2_state_flags": FLAG_HITSTUN | FLAG_COUNTER,
            "p1_hp": 180,
            "p2_hp": 155,
            "distance": 1.50,
        },
        {
            "match_id": "m_ctx",
            "game_frame_count": 115,
            "p1_move_id": None,
            "p2_move_id": None,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_NONE,
            "p1_hp": 180,
            "p2_hp": 155,
            "distance": 1.50,
        },
    ]

    turns = extract_turns(raw_frames, moves_map)
    assert [t["p1_move_id"] for t in turns] == [9001, b14_id, 9002]
    assert turns[0]["action_context"] == "neutral"
    assert turns[1]["action_context"] == "string_extension"
    assert turns[2]["action_context"] == "stance_followup"


# ---------------------------------------------------------------------------
# 4. Context-Aware Reasoning Audit & Report Noise Filtering Tests
# ---------------------------------------------------------------------------


def test_audit_reasoning_contexts_and_disadvantage_verdicts(
    leo_moves: list[dict],
    leo_moves_map: dict[int, dict],
) -> None:
    cmd = _cmd_id_map(leo_moves)
    events = [
        # 1) String extension at -5 blocked safely -> valid_read (never disadvantage_mash)
        {
            "turn_id": 1,
            "match_id": "m_ctx",
            "start_frame": 100,
            "frame_adv": -5,
            "distance": 1.6,
            "p1_move_id": cmd["b+1,4"],
            "p1_action_type": "attack",
            "action_context": "string_extension",
            "outcome": "blocked_safe",
            "net_damage": 0,
        },
        # 2) Stance followup loss #1 -> valid_read until repeated >= 2 losses
        {
            "turn_id": 2,
            "match_id": "m_ctx",
            "start_frame": 160,
            "frame_adv": -4,
            "distance": 1.6,
            "p1_move_id": cmd["df+2"],
            "p1_action_type": "attack",
            "action_context": "stance_followup",
            "outcome": "opp_counter",
            "net_damage": -25,
        },
        # 3) String extension loss #2 in same match -> string_risk
        {
            "turn_id": 3,
            "match_id": "m_ctx",
            "start_frame": 220,
            "frame_adv": -5,
            "distance": 1.6,
            "p1_move_id": cmd["b+1,4"],
            "p1_action_type": "attack",
            "action_context": "string_extension",
            "outcome": "punished",
            "net_damage": -32,
        },
        # 4) Neutral -4 Power Crush -> calculated_gamble
        {
            "turn_id": 4,
            "match_id": "m_ctx",
            "start_frame": 300,
            "frame_adv": -4,
            "distance": 1.8,
            "p1_move_id": cmd["1+2"],
            "p1_action_type": "attack",
            "action_context": "neutral",
            "outcome": "counter",
            "net_damage": 40,
        },
        # 5) Neutral -4 Evasive/Parry (b+1+3 or uf+4) -> calculated_gamble
        {
            "turn_id": 5,
            "match_id": "m_ctx",
            "start_frame": 360,
            "frame_adv": -4,
            "distance": 1.7,
            "p1_move_id": cmd["uf+4"],
            "p1_action_type": "attack",
            "action_context": "neutral",
            "outcome": "hit",
            "net_damage": 35,
        },
        # 6) Neutral -3 normal attack hitting opponent -> interrupt_success
        {
            "turn_id": 6,
            "match_id": "m_ctx",
            "start_frame": 420,
            "frame_adv": -3,
            "distance": 1.5,
            "p1_move_id": cmd["1,2"],
            "p1_action_type": "attack",
            "action_context": "neutral",
            "outcome": "hit",
            "net_damage": 24,
        },
        # 7) Neutral -4 normal attack blocked without loss -> risky_unpunished
        {
            "turn_id": 7,
            "match_id": "m_ctx",
            "start_frame": 480,
            "frame_adv": -4,
            "distance": 1.5,
            "p1_move_id": cmd["df+1"],
            "p1_action_type": "attack",
            "action_context": "neutral",
            "outcome": "blocked_safe",
            "net_damage": 0,
        },
        # 8) Neutral -5 normal attack punished/lost -> unjustified_risk
        {
            "turn_id": 8,
            "match_id": "m_ctx",
            "start_frame": 540,
            "frame_adv": -5,
            "distance": 1.5,
            "p1_move_id": cmd["df+2"],
            "p1_action_type": "attack",
            "action_context": "neutral",
            "outcome": "opp_counter",
            "net_damage": -45,
        },
    ]

    audited = audit_reasoning(events, leo_moves_map)
    verdicts = [row["reasoning_verdict"] for row in audited]
    assert verdicts == [
        "valid_read",
        "valid_read",
        "string_risk",
        "calculated_gamble",
        "calculated_gamble",
        "interrupt_success",
        "risky_unpunished",
        "unjustified_risk",
    ]


def test_generate_match_report_filters_noise_in_sections_2_and_3(
    leo_moves: list[dict],
    leo_moves_map: dict[int, dict],
) -> None:
    cmd = _cmd_id_map(leo_moves)
    events = [
        # Confirmed miss punish
        {
            "turn_id": 1,
            "match_id": "m_rep",
            "start_frame": 100,
            "frame_adv": -13,
            "guard_stance": "standing",
            "distance": 1.70,
            "p1_move_id": None,
            "p1_action_type": "guard",
            "p1_step_dir": "none",
            "opp_step_dir": "none",
            "outcome": "none",
            "net_damage": 0,
            "opp_last_block_adv": -13,
            "opp_recover_crouching": False,
            "action_context": "neutral",
        },
        # Pushback safe guard (should NOT appear as a confirmed miss row)
        {
            "turn_id": 2,
            "match_id": "m_rep",
            "start_frame": 160,
            "frame_adv": -13,
            "guard_stance": "standing",
            "distance": 2.75,
            "p1_move_id": None,
            "p1_action_type": "guard",
            "p1_step_dir": "none",
            "opp_step_dir": "none",
            "outcome": "none",
            "net_damage": 0,
            "opp_last_block_adv": -13,
            "opp_recover_crouching": False,
            "action_context": "neutral",
        },
        # Power crush calculated_gamble (filtered out of Section 3 warning table)
        {
            "turn_id": 3,
            "match_id": "m_rep",
            "start_frame": 220,
            "frame_adv": -4,
            "guard_stance": "standing",
            "distance": 1.7,
            "p1_move_id": cmd["1+2"],
            "p1_action_type": "attack",
            "p1_step_dir": "none",
            "opp_step_dir": "none",
            "outcome": "counter",
            "net_damage": 40,
            "opp_last_block_adv": 0,
            "action_context": "neutral",
        },
        # Real unjustified_risk (must appear in Section 3 warning table)
        {
            "turn_id": 4,
            "match_id": "m_rep",
            "start_frame": 300,
            "frame_adv": -5,
            "guard_stance": "standing",
            "distance": 1.6,
            "p1_move_id": cmd["1,2"],
            "p1_action_type": "attack",
            "p1_step_dir": "none",
            "opp_step_dir": "none",
            "outcome": "opp_counter",
            "net_damage": -28,
            "opp_last_block_adv": 0,
            "action_context": "neutral",
        },
    ]

    report = generate_match_report(events, leo_moves_map)
    section2 = report.split("## 2. 확정 딜레이 캐치 누락 탐지")[1].split("## 3. 리즈닝 감사")[0]
    section3 = report.split("## 3. 리즈닝 감사")[1].split("## 4. 데스 매치")[0]

    assert "| m_rep | 100 |" in section2
    assert "| m_rep | 160 |" not in section2
    assert "`pushback_safe`) 1건" in section2

    assert "`calculated_gamble` 1회" in report
    assert "unjustified_risk" in section3
    assert "1+2" not in section3
    assert "| m_rep | 300 |" in section3
