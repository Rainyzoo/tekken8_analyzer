"""Phase 5-D unit tests: 100% Jin punishable coverage, Leo punish matching, matchup_prep buckets, and calibrate-opponent."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from analyzer.matchup_prep import (  # noqa: E402
    build_matchup_prep,
    render_matchup_prep_markdown,
)
from collector.calibrator import (  # noqa: E402
    extract_attack_sequence_from_snapshots,
    select_calibration_targets,
)
from parser.move_classifier import load_moves  # noqa: E402
from parser.turn_extractor import FLAG_ATTACK, FLAG_NONE  # noqa: E402
from scripts.sync_frame_data import (  # noqa: E402
    PUNISH_BUCKET_ORDER,
    build_character_moves_from_cargo,
    parse_block_punish_info,
    summarize_punish_buckets,
)

JIN_MOVES_PATH = PROJECT_ROOT / "data" / "jin_moves.json"
JIN_META_PATH = PROJECT_ROOT / "data" / "jin_moves_meta.json"


def test_jin_moves_json_has_all_punishable_moves_and_accurate_metadata() -> None:
    """Verify Wavu-synced data/jin_moves.json includes 100% of punishable moves and required fields."""
    assert JIN_MOVES_PATH.is_file()
    assert JIN_META_PATH.is_file()

    jin_moves = json.loads(JIN_MOVES_PATH.read_text(encoding="utf-8"))
    jin_meta = json.loads(JIN_META_PATH.read_text(encoding="utf-8"))

    assert len(jin_moves) == jin_meta["move_count"]
    assert len(jin_moves) >= 100

    punishable = [m for m in jin_moves if m.get("is_punishable")]
    assert len(punishable) == jin_meta["punishable_count"]
    assert len(punishable) >= 50  # All 53 Wavu Jin punishable moves

    # Every move with on_block <= -10 must be flagged is_punishable=True with valid punish_window
    for mv in jin_moves:
        for required_key in (
            "is_punishable",
            "punish_window",
            "punish_note",
            "punish_stance",
            "leo_punish",
        ):
            assert required_key in mv
        assert mv["punish_stance"] in ("standing", "crouching")
        if mv["on_block"] is not None and mv["on_block"] <= -10:
            assert mv["is_punishable"] is True
            assert mv["punish_window"] is not None and mv["punish_window"] >= 10
        else:
            assert mv["is_punishable"] is False
            assert mv["punish_window"] is None
            assert mv["leo_punish"] == []

    # Bucket totals match punishable count exactly
    bucket_counts = summarize_punish_buckets(jin_moves)
    assert bucket_counts == jin_meta["punish_window_counts"]
    assert sum(bucket_counts.values()) == len(punishable)

    # Range-block notation parsing checks (-12~-10 safe min=10 / max=12, -11~-9 tip-safe)
    r_all_pun = parse_block_punish_info("-12~-10")
    assert r_all_pun["is_punishable"] is True
    assert r_all_pun["punish_window"] == 10
    assert r_all_pun["punish_window_min"] == 10
    assert r_all_pun["punish_window_max"] == 12
    assert "끝거리 변동" in r_all_pun["punish_note"]

    r_tip_safe = parse_block_punish_info("-11~-9")
    assert r_tip_safe["is_punishable"] is True
    assert r_tip_safe["punish_window"] == 11
    assert r_tip_safe["punish_window_min"] == 0
    assert r_tip_safe["punish_window_max"] == 11
    assert "끝거리 변동" in r_tip_safe["punish_note"]

    r_fc = parse_block_punish_info("-14c")
    assert r_fc["is_punishable"] is True
    assert r_fc["punish_window"] == 14
    assert r_fc["forces_defender_crouch"] is True


def test_jin_lows_forced_crouch_and_standing_moves_match_accurate_leo_punishes() -> None:
    """Verify Jin lows (d+2, db+4, f,n,d,df+4, ZEN.1+2) get crouching stance + Leo ws punishes."""
    jin_moves = json.loads(JIN_MOVES_PATH.read_text(encoding="utf-8"))
    by_cmd = {m["command"]: m for m in jin_moves}

    # Lows -> crouching stance + Leo ws punishes
    for low_cmd, expected_ws in (
        ("d+2", "ws+1+2 (13F)"),
        ("db+4", "ws+1+2 (13F)"),
        ("f,n,d,df+4", "ws+2 (15F)"),
        ("ZEN.1+2", "ws+1+2 (13F)"),
        ("FC.df+4", "ws+2 (15F)"),
        ("db+1+2", "ws+4,1+2 (11F)"),  # forced crouch on block ("Opponent recovers crouching")
    ):
        mv = by_cmd[low_cmd]
        assert mv["is_punishable"] is True
        assert mv["punish_stance"] == "crouching", f"{low_cmd} should require crouching/ws punish"
        assert mv["leo_punish"], f"{low_cmd} should have Leo ws punish"
        assert all(p.startswith("ws+") for p in mv["leo_punish"]), mv["leo_punish"]
        assert expected_ws in mv["leo_punish"]

    # Standing punishables -> standing stance + Leo standing punishes (never ws+)
    for stand_cmd, expected_stand in (
        ("f,n,d,df+2", "1,4 (10F)"),
        ("ws2", "2,2 (11F)"),
        ("uf+4", "uf+1,2 (13F)"),
        ("1+2", "b+2,1+2 (14F)"),
        ("R.df+1+2", "df+2 (15F)"),
        ("ZEN.u+1", "df+2 (15F)"),
    ):
        mv = by_cmd[stand_cmd]
        assert mv["is_punishable"] is True
        assert mv["punish_stance"] == "standing"
        assert all(not p.startswith("ws+") for p in mv["leo_punish"])
        assert expected_stand in mv["leo_punish"]

    # Range-block moves in live Jin DB carry end-range punish_note
    for range_cmd in ("uf+2", "db+3", "4~3", "db+1+2"):
        assert "끝거리 변동" in by_cmd[range_cmd]["punish_note"]


def test_offline_cargo_builder_excludes_high_starters_on_crouch_recovery_and_10hit() -> None:
    """Verify offline Cargo sync includes all real punishables, skips 10-hit, and filters high punishes vs crouch recovery."""
    leo_moves = load_moves()
    cargo = {
        "cargoquery": [
            {
                "title": {
                    "id": "Jin-test_crouch_rec",
                    "input": "test_crouch_rec",
                    "name": "Crouch Recovering Mid",
                    "parent": None,
                    "target": "m",
                    "startup": "i16",
                    "block": "-14",
                    "hit": "+5",
                    "ch": None,
                    "damage": "20",
                    "reach": "2.1",
                    "crush": None,
                    "tracksLeft": None,
                    "tracksRight": None,
                    "notes": "Recovers crouching",
                }
            },
            {
                "title": {
                    "id": "Jin-test_forced_crouch",
                    "input": "test_forced_crouch",
                    "name": "Forced Crouch Mid",
                    "parent": None,
                    "target": "m",
                    "startup": "i18",
                    "block": "-14c",
                    "hit": "+8",
                    "ch": None,
                    "damage": "22",
                    "reach": "2.0",
                    "crush": None,
                    "tracksLeft": None,
                    "tracksRight": None,
                    "notes": "",
                }
            },
            {
                "title": {
                    "id": "Jin-10hit",
                    "input": "b+2,4,4,4,4,2,1+4",
                    "name": "10-Hit Combo",
                    "parent": None,
                    "target": "m,h,l,m",
                    "startup": "i15",
                    "block": "-20",
                    "hit": "+0",
                    "ch": None,
                    "damage": "60",
                    "reach": None,
                    "crush": None,
                    "tracksLeft": None,
                    "tracksRight": None,
                    "notes": "10-hit combo",
                }
            },
        ]
    }
    built = build_character_moves_from_cargo("Jin", cargo, leo_moves)
    cmds = [m["command"] for m in built]
    assert "10hit" not in cmds
    by_cmd = {m["command"]: m for m in built}

    # Attacker recovers crouching at -14 -> excludes high-starting f+2,2 (14F), keeps mid-starting b+2,1+2 (14F) / uf+1,2 (13F)
    cr = by_cmd["test_crouch_rec"]
    assert cr["opp_recovers_crouching"] is True
    assert cr["punish_stance"] == "standing"
    assert "b+2,1+2 (14F)" in cr["leo_punish"]
    assert "f+2,2 (14F)" not in cr["leo_punish"]
    assert "1,4 (10F)" not in cr["leo_punish"]

    # Defender forced crouching (-14c) -> crouching stance + Leo ws punishes
    fc = by_cmd["test_forced_crouch"]
    assert fc["punish_stance"] == "crouching"
    assert "ws+1+2 (13F)" in fc["leo_punish"]


def test_matchup_prep_jin_guarantees_all_punishable_moves_by_frame_window() -> None:
    """Verify matchup_prep for Jin exposes 100% of data/jin_moves.json punishable moves across all 5 frame buckets."""
    leo_moves = load_moves()
    jin_moves = json.loads(JIN_MOVES_PATH.read_text(encoding="utf-8"))
    expected_punishable_ids = {m["wavu_id"] for m in jin_moves if m["is_punishable"]}

    # Even when limit=5 and caller passes empty live list, Jin's full local punishable DB is merged without truncation
    prep = build_matchup_prep("Jin", [], leo_moves, limit=5)
    by_win = prep["punish_by_window"]

    assert tuple(by_win.keys()) == PUNISH_BUCKET_ORDER
    actual_ids = {
        m["wavu_id"]
        for bucket in PUNISH_BUCKET_ORDER
        for m in by_win[bucket]
    }
    assert actual_ids == expected_punishable_ids
    for bucket in PUNISH_BUCKET_ORDER:
        assert len(by_win[bucket]) > 0

    md = render_matchup_prep_markdown(prep)
    assert "## 6. 프레임 구간별 전체 확정 딜캐 표" in md
    assert "### 10F 구간" in md
    assert "### 11~12F 구간" in md
    assert "### 13F 구간" in md
    assert "### 14F 구간" in md
    assert "### 15F+ 구간" in md
    assert "`f,n,d,df+4`" in md
    assert "`d+2`" in md


def test_calibrate_opponent_punishable_only_p2_capture_and_cli_help() -> None:
    """Verify --punishable-only filtering, P2 capture sequence, and calibrate-opponent --help."""
    jin_moves = json.loads(JIN_MOVES_PATH.read_text(encoding="utf-8"))
    punishable_targets = select_calibration_targets(
        jin_moves, {}, punishable_only=True
    )
    assert len(punishable_targets) == sum(1 for m in jin_moves if m["is_punishable"])
    assert all(m["is_punishable"] for m in punishable_targets)

    # Alias lookup works for both Wavu CD.DF+4 and f,n,d,df+4
    by_alias = select_calibration_targets(jin_moves, {}, only_command="CD.DF+4")
    assert len(by_alias) == 1
    assert by_alias[0]["command"] == "f,n,d,df+4"

    # P2 opponent sequence capture filters non-attack and 1F buffer cleanly
    p2_stream = [
        {"frame_count": 100, "p1_move_id": 32769, "p2_move_id": 1477, "p2_attack_startup": 0, "p2_attack_type": 0, "p2_state_flags": FLAG_NONE},
        {"frame_count": 105, "p1_move_id": 32769, "p2_move_id": 2101, "p2_attack_startup": 22, "p2_attack_type": 8388612, "p2_recovery": 35, "p2_state_flags": FLAG_ATTACK},  # 1F buffer
        {"frame_count": 106, "p1_move_id": 32769, "p2_move_id": 2150, "p2_attack_startup": 22, "p2_attack_type": 8388612, "p2_recovery": 42, "p2_state_flags": FLAG_ATTACK},  # Jin d+2
        {"frame_count": 120, "p1_move_id": 32769, "p2_move_id": 2150, "p2_attack_startup": 22, "p2_attack_type": 8388612, "p2_recovery": 42, "p2_state_flags": FLAG_ATTACK},
        {"frame_count": 130, "p1_move_id": 32769, "p2_move_id": 32769, "p2_attack_startup": 0, "p2_attack_type": 0, "p2_state_flags": FLAG_NONE},
        {"frame_count": 138, "p1_move_id": 32769, "p2_move_id": 32769, "p2_attack_startup": 0, "p2_attack_type": 0, "p2_state_flags": FLAG_NONE},
    ]
    hits = extract_attack_sequence_from_snapshots(p2_stream, player="p2")
    assert [h.move_id for h in hits] == [2150]
    assert hits[0].attack_startup == 22

    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "cli.py"), "calibrate-opponent", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    for flag in ("--char", "--punishable-only", "--only", "--missing-only", "--side"):
        assert flag in proc.stdout
