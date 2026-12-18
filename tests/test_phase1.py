"""Phase 1 unit tests for tekken8_analyzer (stdlib + pytest only)."""

from __future__ import annotations

import copy
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from analyzer.core_engine import (
    audit_reasoning,
    calculate_advantage_ev,
    detect_missed_punishes,
)
from db.database import (
    init_db,
    insert_match,
    insert_raw_frame,
    insert_turn_event,
)
from parser.move_classifier import (
    build_moves_map,
    classify_move,
    filter_practical_moves,
    load_moves,
    recommend_defensive_step,
    recommend_step_counter,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LEO_MOVES_PATH = PROJECT_ROOT / "data" / "leo_moves.json"
LEO_MOVES_META_PATH = PROJECT_ROOT / "data" / "leo_moves_meta.json"


@pytest.fixture(scope="module")
def leo_moves() -> list[dict]:
    return load_moves(LEO_MOVES_PATH)


@pytest.fixture(scope="module")
def leo_moves_map(leo_moves: list[dict]) -> dict[int, dict]:
    return build_moves_map(leo_moves)


# ---------------------------------------------------------------------------
# 1. Database Schema & Constraint Tests
# ---------------------------------------------------------------------------


def test_init_db_creates_tables_and_columns(tmp_path: Path) -> None:
    db_file = tmp_path / "nested" / "tekken8_test.db"
    with closing(init_db(str(db_file))) as conn:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {"matches", "raw_frames", "turn_events", "online_matches", "move_evasion_notes"}.issubset(tables)

        match_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(matches)").fetchall()
        }
        assert match_cols == {
            "match_id",
            "played_at",
            "p1_char",
            "p2_char",
            "match_type",
            "version_tag",
        }

        raw_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(raw_frames)").fetchall()
        }
        assert raw_cols == {
            "id",
            "match_id",
            "game_frame_count",
            "p1_move_id",
            "p2_move_id",
            "p1_rem_recovery",
            "p2_rem_recovery",
            "p1_state_flags",
            "p2_state_flags",
            "p1_hp",
            "p2_hp",
            "distance",
        }

        turn_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(turn_events)").fetchall()
        }
        assert turn_cols == {
            "turn_id",
            "match_id",
            "start_frame",
            "frame_adv",
            "distance",
            "p1_move_id",
            "p2_move_id",
            "p1_action_type",
            "guard_stance",
            "p1_step_dir",
            "opp_step_dir",
            "outcome",
            "net_damage",
            "opp_last_block_adv",
            "action_context",
            "opp_recover_crouching",
            "inferred_intent",
            "reasoning_verdict",
        }

    # Verify idempotency when calling init_db again on existing DB
    with closing(init_db(str(db_file))) as conn_reopen:
        row = conn_reopen.execute(
            "SELECT count(*) AS cnt FROM sqlite_master WHERE type='table' AND name='turn_events'"
        ).fetchone()
        assert row["cnt"] == 1


def test_raw_frames_unique_match_and_frame_constraint(tmp_path: Path) -> None:
    db_file = tmp_path / "unique_test.db"
    with closing(init_db(str(db_file))) as conn:
        insert_match(
            conn,
            {
                "match_id": "m_001",
                "played_at": "2026-12-15T10:00:00Z",
                "p1_char": "Leo",
                "p2_char": "Jin",
                "match_type": "ranked",
                "version_tag": "1.08",
            },
        )
        insert_match(
            conn,
            {
                "match_id": "m_002",
                "played_at": "2026-12-15T10:15:00Z",
                "p1_char": "Leo",
                "p2_char": "Kazuya",
                "match_type": "quick",
                "version_tag": "1.08",
            },
        )

        frame_payload = {
            "match_id": "m_001",
            "game_frame_count": 1200,
            "p1_move_id": 102,
            "p2_move_id": 0,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 12,
            "p1_state_flags": 1,
            "p2_state_flags": 2,
            "p1_hp": 180,
            "p2_hp": 166,
            "distance": 1.85,
        }
        row_id = insert_raw_frame(conn, frame_payload)
        assert row_id >= 1

        # Duplicate game_frame_count within the SAME match_id must fail
        with pytest.raises(sqlite3.IntegrityError):
            insert_raw_frame(conn, frame_payload)

        # Same game_frame_count in a DIFFERENT match_id is allowed
        other_match_frame = dict(frame_payload, match_id="m_002")
        other_row_id = insert_raw_frame(conn, other_match_frame)
        assert other_row_id != row_id


def test_foreign_key_and_check_constraints(tmp_path: Path) -> None:
    db_file = tmp_path / "constraints.db"
    with closing(init_db(str(db_file))) as conn:
        # Invalid match_type CHECK
        with pytest.raises(sqlite3.IntegrityError):
            insert_match(
                conn,
                {
                    "match_id": "bad_match",
                    "played_at": "2026-12-15T10:00:00Z",
                    "p1_char": "Leo",
                    "p2_char": "Dragunov",
                    "match_type": "custom_invalid",
                    "version_tag": "1.08",
                },
            )

        # Foreign key violation on raw_frames
        with pytest.raises(sqlite3.IntegrityError):
            insert_raw_frame(
                conn,
                {
                    "match_id": "non_existent_match",
                    "game_frame_count": 10,
                },
            )

        insert_match(
            conn,
            {
                "match_id": "m_valid",
                "played_at": "2026-12-15T10:00:00Z",
                "p1_char": "Leo",
                "p2_char": "Bryan",
                "match_type": "deathmatch",
                "version_tag": "1.08",
            },
        )

        # Invalid p1_action_type CHECK
        with pytest.raises(sqlite3.IntegrityError):
            insert_turn_event(
                conn,
                {
                    "match_id": "m_valid",
                    "start_frame": 100,
                    "p1_action_type": "rage_art_invalid",
                    "outcome": "hit",
                },
            )

        # Invalid outcome CHECK
        with pytest.raises(sqlite3.IntegrityError):
            insert_turn_event(
                conn,
                {
                    "match_id": "m_valid",
                    "start_frame": 100,
                    "p1_action_type": "attack",
                    "outcome": "unknown_outcome",
                },
            )


# ---------------------------------------------------------------------------
# 2. Leo Frame Data & Move Classifier Tests
# ---------------------------------------------------------------------------


def test_leo_moves_json_completeness_and_schema() -> None:
    raw_text = LEO_MOVES_PATH.read_text(encoding="utf-8")
    moves = json.loads(raw_text)

    assert isinstance(moves, list)
    assert len(moves) >= 25

    required_fields = {
        "move_id": int,
        "name": str,
        "command": str,
        "stance": str,
        "can_punish": bool,
        "startup": int,
        "hit_level": str,
        "first_hit_level": str,
        "on_block": int,
        "on_hit": int,
        "on_hit_raw": str,
        "on_ch": int,
        "on_ch_raw": str,
        "is_homing": bool,
        "is_power_crush": bool,
        "is_evasive_or_parry": bool,
        "tracks_cw": bool,
        "tracks_ccw": bool,
        "tracking_source": str,
        "weak_to_cw": bool,
        "weak_to_ccw": bool,
        "execution_difficulty": int,
        "reach_source": str,
        "notes": str,
    }

    seen_ids: set[int] = set()
    commands: set[str] = set()
    for move in moves:
        for field, expected_type in required_fields.items():
            assert field in move, f"Missing field {field} in {move}"
            if expected_type is int:
                assert type(move[field]) is int
            else:
                assert isinstance(move[field], expected_type)
        assert "parent_command" in move
        assert move["parent_command"] is None or isinstance(move["parent_command"], str)
        assert "max_reach" in move
        assert move["max_reach"] is None or (
            isinstance(move["max_reach"], (int, float)) and not isinstance(move["max_reach"], bool)
        )
        assert move["hit_level"] in {"high", "mid", "low"}
        assert move["first_hit_level"] in {"high", "mid", "low"}
        assert move["reach_source"] in {
            "wavu_wiki_parent",
            "wavu_wiki",
            "manual_override",
            "unknown",
        }
        assert 1 <= move["execution_difficulty"] <= 5
        assert move["move_id"] not in seen_ids
        seen_ids.add(move["move_id"])
        commands.add(move["command"])

    expected_commands = {
        "1,2",
        "df+1",
        "b+1+4",
        "df+3",
        "db+4",
        "df+2",
        "uf+4",
        "f+4",
        "b+1,4",
        "ff+2",
        "qcf+1",
        "f+1+2",
        "ws+4,1+2",
        "ws+1+2",
        "ws+2",
        "1+2",
        "1,4",
        "2,2",
        "uf+1,2",
        "f+2,2",
        "b+2,1+2",
        "db+2,4",
    }
    assert expected_commands.issubset(commands)

    by_command = {m["command"]: m for m in moves}
    assert by_command["b+1+4"]["on_block"] == -12
    assert by_command["b+1+4"]["on_hit"] == 3
    assert by_command["b+1+4"]["on_ch"] == 14

    assert LEO_MOVES_META_PATH.exists()
    meta = json.loads(LEO_MOVES_META_PATH.read_text(encoding="utf-8"))
    assert meta["source_url"]
    assert meta["patch_version"]
    assert meta["fetched_at"]


def test_classify_move_all_seven_buckets(leo_moves: list[dict]) -> None:
    by_command = {m["command"]: m for m in leo_moves}

    assert classify_move(by_command["1,2"]) == "fast_poke"
    assert classify_move(by_command["ws+4,1+2"]) == "fast_poke"
    assert classify_move(by_command["df+3"]) == "homing"
    assert classify_move(by_command["1+2"]) == "evasive_armor"
    assert classify_move(by_command["b+1+3"]) == "evasive_armor"
    assert classify_move(by_command["b+1+4"]) == "low_poke"
    assert classify_move(by_command["db+4"]) == "low_poke"
    assert classify_move(by_command["qcf+1"]) == "low_poke"
    assert classify_move(by_command["df+1"]) == "mid_poke"
    assert classify_move(by_command["df+2"]) == "mid_poke"
    assert classify_move(by_command["uf+4"]) == "mid_poke"
    assert classify_move(by_command["ff+2"]) == "mid_poke"
    assert classify_move(by_command["ws+2"]) == "mid_poke"
    assert classify_move(by_command["f+4"]) == "heavy_mixup"
    assert classify_move(by_command["b+1,4"]) == "heavy_mixup"
    assert classify_move(by_command["f+1+2"]) == "heavy_mixup"
    assert classify_move(by_command["db+3"]) == "other"

    # Precedence check: homing + low should classify as 'homing'
    homing_low = {
        "move_id": 999,
        "name": "호밍 하단",
        "startup": 20,
        "hit_level": "low",
        "is_homing": True,
        "is_power_crush": False,
    }
    assert classify_move(homing_low) == "homing"


def test_filter_practical_moves(leo_moves: list[dict]) -> None:
    practical_default = filter_practical_moves(leo_moves)
    assert len(practical_default) == 22
    assert all(m["execution_difficulty"] <= 3 for m in practical_default)
    assert all(m["command"] not in {"b+1+3", "db+3", "iws+2"} for m in practical_default)

    very_easy = filter_practical_moves(leo_moves, max_difficulty=1)
    assert all(m["execution_difficulty"] == 1 for m in very_easy)
    assert len(very_easy) >= 8

    all_moves = filter_practical_moves(leo_moves, max_difficulty=5)
    assert len(all_moves) == len(leo_moves)


def test_recommend_step_counter_cw_and_ccw(leo_moves: list[dict]) -> None:
    cw_counters = recommend_step_counter(leo_moves, "cw", max_startup=18)
    cw_commands = [m["command"] for m in cw_counters]
    assert cw_commands == ["ws+4,1+2", "ff+2", "df+3"]
    assert "b+1+4" not in cw_commands
    assert "1+2" not in cw_commands
    assert [m["startup"] for m in cw_counters] == sorted(
        m["startup"] for m in cw_counters
    )

    ccw_counters = recommend_step_counter(leo_moves, "CCW", max_startup=18)
    ccw_commands = [m["command"] for m in ccw_counters]
    assert ccw_commands == ["df+3", "b+1,4", "qcf+1"]
    assert "b+1+4" not in ccw_commands  # 19F > 18F
    assert "db+4" not in ccw_commands  # 20F > 18F
    assert "1+2" not in ccw_commands  # 22F > 18F

    with pytest.raises(ValueError):
        recommend_step_counter(leo_moves, "left")


def test_recommend_defensive_step(leo_moves: list[dict]) -> None:
    by_command = {m["command"]: m for m in leo_moves}

    # Slight disadvantage (-2): step toward weak side
    assert recommend_defensive_step(-2, by_command["ff+2"]) == "sidestep_ccw"
    assert recommend_defensive_step(-2, by_command["b+1,4"]) == "sidestep_cw"
    assert recommend_defensive_step(-3, by_command["df+1"]) == "sidestep_cw"

    # Moderate disadvantage (-4 to -5): step_guard when opponent move has weak side
    assert recommend_defensive_step(-4, by_command["ff+2"]) == "step_guard"
    assert recommend_defensive_step(-5, by_command["b+1,4"]) == "step_guard"

    # Heavy disadvantage (-6 or worse): guard_only
    assert recommend_defensive_step(-6, by_command["ff+2"]) == "guard_only"
    assert recommend_defensive_step(-9, by_command["df+1"]) == "guard_only"

    # Homing move: always guard_only even at -1
    assert recommend_defensive_step(-1, by_command["df+3"]) == "guard_only"

    # Move tracking both sides (not homing): guard_only
    both_tracking = {
        "is_homing": False,
        "weak_to_cw": False,
        "weak_to_ccw": False,
    }
    assert recommend_defensive_step(-2, both_tracking) == "guard_only"


# ---------------------------------------------------------------------------
# 3. Core Engine Tests (Advantage EV, Missed Punishes, Reasoning Audit)
# ---------------------------------------------------------------------------


def test_calculate_advantage_ev(leo_moves_map: dict[int, dict]) -> None:
    events = [
        # +1~+9 advantage turns (4 events total)
        {"frame_adv": 3, "p1_move_id": 102, "outcome": "hit", "net_damage": 20},  # mid_poke
        {"frame_adv": 5, "p1_move_id": 102, "outcome": "blocked_safe", "net_damage": 0},  # mid_poke
        {"frame_adv": 2, "p1_move_id": 103, "outcome": "counter", "net_damage": 38},  # low_poke
        {"frame_adv": 9, "p1_move_id": 108, "outcome": "blocked_plus", "net_damage": 4},  # heavy_mixup
        # Outside +1~+9 window (must be excluded)
        {"frame_adv": 0, "p1_move_id": 101, "outcome": "hit", "net_damage": 25},
        {"frame_adv": -3, "p1_move_id": 101, "outcome": "hit", "net_damage": 25},
        {"frame_adv": 10, "p1_move_id": 106, "outcome": "hit", "net_damage": 65},
    ]

    stats = calculate_advantage_ev(events, leo_moves_map)
    assert set(stats.keys()) == {"mid_poke", "low_poke", "heavy_mixup"}

    assert stats["mid_poke"] == {
        "count": 2,
        "pick_rate": 50.0,
        "success_rate": 50.0,
        "edmg": 10.0,
    }
    assert stats["low_poke"] == {
        "count": 1,
        "pick_rate": 25.0,
        "success_rate": 100.0,
        "edmg": 38.0,
    }
    assert stats["heavy_mixup"] == {
        "count": 1,
        "pick_rate": 25.0,
        "success_rate": 100.0,
        "edmg": 4.0,
    }

    assert calculate_advantage_ev(
        [{"frame_adv": 0, "p1_move_id": 101, "outcome": "hit", "net_damage": 15}],
        leo_moves_map,
    ) == {}


def test_detect_missed_punishes(leo_moves_map: dict[int, dict]) -> None:
    events = [
        # 1) Guarded -13 move and did nothing -> missed punish
        {
            "turn_id": 1,
            "match_id": "m1",
            "start_frame": 100,
            "p1_move_id": None,
            "opp_last_block_adv": -13,
        },
        # 2) Guarded -13 move and pressed 15F df+2 (106) -> startup too slow
        {
            "turn_id": 2,
            "match_id": "m1",
            "start_frame": 200,
            "p1_move_id": 106,
            "opp_last_block_adv": -13,
        },
        # 3) Guarded -13 move and punished with 10F 1,2 (101) -> valid
        {
            "turn_id": 3,
            "match_id": "m1",
            "start_frame": 300,
            "p1_move_id": 101,
            "opp_last_block_adv": -13,
        },
        # 4) Guarded -13 move and punished with exact 13F df+1 (102) -> valid
        {
            "turn_id": 4,
            "match_id": "m1",
            "start_frame": 400,
            "p1_move_id": 102,
            "opp_last_block_adv": -13,
        },
        # 5) Guarded -9 safe move and did nothing -> not punishable
        {
            "turn_id": 5,
            "match_id": "m1",
            "start_frame": 500,
            "p1_move_id": None,
            "opp_last_block_adv": -9,
        },
    ]

    missed = detect_missed_punishes(events, leo_moves_map)
    assert len(missed) == 2

    assert missed[0]["turn_id"] == 1
    assert missed[0]["reason"] == "no_punish_attempted"
    assert missed[0]["punish_window"] == 13
    assert "1,2" in missed[0]["recommended_moves"]
    assert "df+1" in missed[0]["recommended_moves"]
    assert "1,4" in missed[0]["recommended_moves"]
    assert "2,2" in missed[0]["recommended_moves"]
    assert "uf+1,2" in missed[0]["recommended_moves"]
    assert "ws+4,1+2" not in missed[0]["recommended_moves"]
    assert "ff+2" not in missed[0]["recommended_moves"]
    assert "b+1+3" not in missed[0]["recommended_moves"]

    assert missed[1]["turn_id"] == 2
    assert missed[1]["reason"] == "startup_too_slow"
    assert missed[1]["used_startup"] == 15
    assert missed[1]["punish_window"] == 13


def test_audit_reasoning_unjustified_risk_autopilot_and_valid_read(
    leo_moves_map: dict[int, dict],
) -> None:
    events = [
        # 0: -5 disadvantage mash with non-evasive df+1 (102) -> unjustified_risk
        {
            "turn_id": 1,
            "match_id": "m_audit",
            "frame_adv": -5,
            "distance": 1.5,
            "p1_move_id": 102,
            "p1_action_type": "attack",
            "opp_step_dir": "none",
            "outcome": "punished",
            "opp_last_block_adv": None,
        },
        # 1: -5 disadvantage using Power Crush 1+2 (115) -> valid_read (evasive_armor)
        {
            "turn_id": 2,
            "match_id": "m_audit",
            "frame_adv": -5,
            "distance": 1.6,
            "p1_move_id": 115,
            "p1_action_type": "attack",
            "opp_step_dir": "none",
            "outcome": "hit",
            "opp_last_block_adv": None,
        },
        # 2: Out-of-range whiff (distance > 2.5 & whiffed) -> unjustified_risk
        {
            "turn_id": 3,
            "match_id": "m_audit",
            "frame_adv": 0,
            "distance": 3.1,
            "p1_move_id": 106,
            "p1_action_type": "attack",
            "opp_step_dir": "none",
            "outcome": "whiffed",
            "opp_last_block_adv": None,
        },
        # 3: Out-of-range attack that actually hit (e.g. ff+2 advancing, tracks CW/SSL) -> valid_read
        {
            "turn_id": 4,
            "match_id": "m_audit",
            "frame_adv": 0,
            "distance": 2.9,
            "p1_move_id": 110,
            "p1_action_type": "attack",
            "opp_step_dir": "cw",
            "outcome": "hit",
            "opp_last_block_adv": None,
        },
        # 4~6: Repeating b+1,4 (109) 3 consecutive times regardless of + / - frame_adv -> 3rd is autopilot_repeat
        {
            "turn_id": 5,
            "match_id": "m_audit",
            "frame_adv": 3,
            "distance": 1.4,
            "p1_move_id": 109,
            "p1_action_type": "attack",
            "opp_step_dir": "none",
            "outcome": "blocked_plus",
            "opp_last_block_adv": None,
        },
        {
            "turn_id": 6,
            "match_id": "m_audit",
            "frame_adv": 8,
            "distance": 1.4,
            "p1_move_id": 109,
            "p1_action_type": "attack",
            "opp_step_dir": "none",
            "outcome": "blocked_plus",
            "opp_last_block_adv": None,
        },
        {
            "turn_id": 7,
            "match_id": "m_audit",
            "frame_adv": -2,
            "distance": 1.4,
            "p1_move_id": 109,
            "p1_action_type": "attack",
            "opp_step_dir": "none",
            "outcome": "blocked_plus",
            "opp_last_block_adv": None,
        },
        # 7: Same move b+1,4 (109, tracks CCW/SSR) in a NEW match_id resets streak -> valid_read
        {
            "turn_id": 8,
            "match_id": "m_other",
            "frame_adv": 4,
            "distance": 1.5,
            "p1_move_id": 109,
            "p1_action_type": "attack",
            "opp_step_dir": "ccw",
            "outcome": "hit",
            "opp_last_block_adv": None,
        },
        # 8: Guard under disadvantage -> valid_read
        {
            "turn_id": 9,
            "match_id": "m_other",
            "frame_adv": -6,
            "distance": 1.5,
            "p1_move_id": None,
            "p1_action_type": "guard",
            "opp_step_dir": "none",
            "outcome": "none",
            "opp_last_block_adv": None,
        },
        # 9: Block punish -12 with 10F 1,2 (101) -> valid_read (block_punish)
        {
            "turn_id": 10,
            "match_id": "m_other",
            "frame_adv": 0,
            "distance": 1.3,
            "p1_move_id": 101,
            "p1_action_type": "attack",
            "opp_step_dir": "none",
            "outcome": "hit",
            "opp_last_block_adv": -12,
        },
    ]

    snapshot = copy.deepcopy(events)
    audited = audit_reasoning(events, leo_moves_map)

    # Original events list and dicts must remain unmodified
    assert events == snapshot
    assert len(audited) == len(events)

    assert audited[0]["reasoning_verdict"] == "unjustified_risk"
    assert audited[0]["inferred_intent"] == "disadvantage_mash"

    assert audited[1]["reasoning_verdict"] == "calculated_gamble"
    assert audited[1]["inferred_intent"] == "armor_or_evasive_read"

    assert audited[2]["reasoning_verdict"] == "unjustified_risk"
    assert audited[2]["inferred_intent"] == "out_of_range_whiff"

    assert audited[3]["reasoning_verdict"] == "valid_read"
    assert audited[3]["inferred_intent"] == "step_catch"

    assert audited[4]["reasoning_verdict"] == "valid_read"
    assert audited[5]["reasoning_verdict"] == "valid_read"
    assert audited[6]["reasoning_verdict"] == "autopilot_repeat"
    assert audited[6]["inferred_intent"] == "autopilot_habit"

    assert audited[7]["reasoning_verdict"] == "valid_read"
    assert audited[7]["inferred_intent"] == "step_catch"

    assert audited[8]["reasoning_verdict"] == "valid_read"
    assert audited[8]["inferred_intent"] == "defensive_guard"

    assert audited[9]["reasoning_verdict"] == "valid_read"
    assert audited[9]["inferred_intent"] == "block_punish"


def test_end_to_end_db_to_analyzer_pipeline(
    tmp_path: Path, leo_moves_map: dict[int, dict]
) -> None:
    db_file = tmp_path / "e2e.db"
    with closing(init_db(str(db_file))) as conn:
        insert_match(
            conn,
            {
                "match_id": "m_e2e",
                "played_at": "2026-12-15T12:00:00Z",
                "p1_char": "Leo",
                "p2_char": "Paul",
                "match_type": "ranked",
                "version_tag": "1.08",
            },
        )
        insert_turn_event(
            conn,
            {
                "match_id": "m_e2e",
                "start_frame": 100,
                "frame_adv": 4,
                "distance": 1.6,
                "p1_move_id": 102,
                "p1_action_type": "attack",
                "p1_step_dir": "none",
                "opp_step_dir": "none",
                "outcome": "hit",
                "net_damage": 20,
                "opp_last_block_adv": None,
            },
        )
        insert_turn_event(
            conn,
            {
                "match_id": "m_e2e",
                "start_frame": 250,
                "frame_adv": 0,
                "distance": 1.4,
                "p1_move_id": None,
                "p1_action_type": "guard",
                "p1_step_dir": "none",
                "opp_step_dir": "none",
                "outcome": "none",
                "net_damage": 0,
                "opp_last_block_adv": -13,
            },
        )

        rows = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM turn_events WHERE match_id = ? ORDER BY start_frame",
                ("m_e2e",),
            ).fetchall()
        ]

    ev = calculate_advantage_ev(rows, leo_moves_map)
    assert ev["mid_poke"]["edmg"] == 20.0

    missed = detect_missed_punishes(rows, leo_moves_map)
    assert len(missed) == 1
    assert missed[0]["reason"] == "no_punish_attempted"

    audited = audit_reasoning(rows, leo_moves_map)
    assert [a["reasoning_verdict"] for a in audited] == ["valid_read", "valid_read"]
