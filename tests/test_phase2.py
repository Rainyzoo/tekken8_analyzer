"""Phase 2 unit tests for turn_extractor, deathmatch_analyzer, report_generator, and cli."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

from analyzer.core_engine import detect_missed_punishes
from analyzer.deathmatch_analyzer import (
    analyze_adaptation,
    recommend_counter_adjustment,
)
from analyzer.report_generator import (
    generate_match_report,
    generate_static_leo_cheatsheet,
)
from parser.move_classifier import build_moves_map, load_moves
from parser.turn_extractor import (
    FLAG_ATTACK,
    FLAG_BLOCKSTUN,
    FLAG_COUNTER,
    FLAG_GUARD,
    FLAG_HITSTUN,
    FLAG_NONE,
    FLAG_STEP_CCW,
    FLAG_STEP_CW,
    deduplicate_and_sort_frames,
    extract_turns,
    strip_hitstop_frames,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LEO_MOVES_PATH = PROJECT_ROOT / "data" / "leo_moves.json"


@pytest.fixture(scope="module")
def leo_moves() -> list[dict]:
    return load_moves(LEO_MOVES_PATH)


@pytest.fixture(scope="module")
def leo_moves_map(leo_moves: list[dict]) -> dict[int, dict]:
    return build_moves_map(leo_moves)


def _frame(
    frame_num: int,
    p1_move_id: int | None = None,
    p2_move_id: int | None = None,
    p1_rem: int = 0,
    p2_rem: int = 0,
    p1_flags: int = FLAG_NONE,
    p2_flags: int = FLAG_NONE,
    p1_hp: int = 180,
    p2_hp: int = 180,
    distance: float = 1.5,
    match_id: str = "m_test",
) -> dict:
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


# ---------------------------------------------------------------------------
# 1. Turn Extractor Tests
# ---------------------------------------------------------------------------


def test_extract_turns_dedup_sort_and_hitstop_exclusion(
    leo_moves_map: dict[int, dict],
) -> None:
    # Unsorted raw frames with duplicate game_frame_count=112 and 2 hitstop frames (113, 114)
    raw_frames = [
        _frame(125, p1_move_id=103, p1_rem=19, p2_rem=7, p1_flags=FLAG_ATTACK, p2_hp=167),
        _frame(112, p1_move_id=102, p1_rem=12, p2_rem=19, p1_flags=FLAG_ATTACK, p2_flags=FLAG_HITSTUN, p2_hp=167),
        # Duplicate frame 112 with corrupt recovery/damage: must be ignored
        _frame(112, p1_move_id=102, p1_rem=99, p2_rem=0, p1_flags=FLAG_ATTACK, p2_hp=100),
        # Hitstop freeze frames (both p1_rem & p2_rem > 0 and unchanged HP/recovery)
        _frame(113, p1_move_id=102, p1_rem=12, p2_rem=19, p1_flags=FLAG_ATTACK, p2_flags=FLAG_HITSTUN, p2_hp=167),
        _frame(114, p1_move_id=102, p1_rem=12, p2_rem=19, p1_flags=FLAG_ATTACK, p2_flags=FLAG_HITSTUN, p2_hp=167),
        _frame(100, p1_move_id=102, p1_rem=13, p2_rem=0, p1_flags=FLAG_ATTACK, p2_hp=180),
        _frame(124, p1_move_id=None, p1_rem=0, p2_rem=7, p1_flags=FLAG_NONE, p2_flags=FLAG_HITSTUN, p2_hp=167),
        _frame(144, p1_move_id=103, p1_rem=10, p2_rem=13, p1_flags=FLAG_ATTACK, p2_flags=FLAG_COUNTER, p2_hp=147),
        _frame(145, p1_move_id=None, p1_rem=0, p2_rem=0, p1_flags=FLAG_NONE, p2_hp=147),
    ]

    deduped = deduplicate_and_sort_frames(raw_frames)
    assert [f["game_frame_count"] for f in deduped] == [100, 112, 113, 114, 124, 125, 144, 145]
    # First duplicate kept (p2_hp=167), second ignored
    frame_112 = next(f for f in deduped if f["game_frame_count"] == 112)
    assert frame_112["p2_hp"] == 167
    assert frame_112["p1_rem_recovery"] == 12

    stripped = strip_hitstop_frames(deduped)
    assert [f["game_frame_count"] for f in stripped] == [100, 112, 124, 125, 144, 145]

    turns = extract_turns(raw_frames, leo_moves_map)
    assert len(turns) == 2

    assert turns[0]["start_frame"] == 100
    assert turns[0]["p1_move_id"] == 102
    assert turns[0]["frame_adv"] == 0
    assert turns[0]["outcome"] == "hit"
    assert turns[0]["net_damage"] == 13

    assert turns[1]["start_frame"] == 125
    assert turns[1]["p1_move_id"] == 103
    assert turns[1]["frame_adv"] == 7  # Back-calculated p2_rem - p1_rem = 19 - 12
    assert turns[1]["outcome"] == "counter"
    assert turns[1]["net_damage"] == 20


def test_extract_turns_frame_adv_backcalc_and_missed_punish_integration(
    leo_moves_map: dict[int, dict],
) -> None:
    raw_frames = [
        # 1) P1 blocks opponent's -13 move (p1_rem=12, p2_rem=25 -> +13 for P1) and fails to punish
        _frame(100, p2_move_id=900, p1_flags=FLAG_GUARD, p2_flags=FLAG_ATTACK),
        _frame(101, p2_move_id=900, p1_rem=12, p2_rem=25, p1_flags=FLAG_GUARD | FLAG_BLOCKSTUN, p2_flags=FLAG_ATTACK),
        _frame(113, p1_rem=0, p2_rem=13, p1_flags=FLAG_NONE),
        _frame(126, p1_rem=0, p2_rem=0, p1_flags=FLAG_NONE),
        # 2) P1 blocks another -13 move and tries 15F df+2 (106) -> blocked_safe, startup_too_slow
        _frame(200, p2_move_id=901, p1_flags=FLAG_GUARD, p2_flags=FLAG_ATTACK),
        _frame(201, p2_move_id=901, p1_rem=12, p2_rem=25, p1_flags=FLAG_GUARD | FLAG_BLOCKSTUN, p2_flags=FLAG_ATTACK),
        _frame(213, p1_move_id=106, p1_rem=15, p2_rem=13, p1_flags=FLAG_ATTACK),
        _frame(228, p1_move_id=106, p1_rem=18, p2_rem=5, p1_flags=FLAG_ATTACK, p2_flags=FLAG_GUARD | FLAG_BLOCKSTUN),
        _frame(246, p1_move_id=None, p1_rem=0, p2_rem=0),
        # 3) P1 blocks -13 move and punishes cleanly with 10F 1,2 (101) -> hit, valid punish
        _frame(300, p2_move_id=902, p1_flags=FLAG_GUARD, p2_flags=FLAG_ATTACK),
        _frame(301, p2_move_id=902, p1_rem=12, p2_rem=25, p1_flags=FLAG_GUARD | FLAG_BLOCKSTUN, p2_flags=FLAG_ATTACK),
        _frame(313, p1_move_id=101, p1_rem=10, p2_rem=13, p1_flags=FLAG_ATTACK),
        _frame(323, p1_move_id=101, p1_rem=10, p2_rem=18, p1_flags=FLAG_ATTACK, p2_flags=FLAG_HITSTUN, p2_hp=165),
        _frame(333, p1_move_id=None, p1_rem=0, p2_rem=0, p2_hp=165),
    ]

    turns = extract_turns(raw_frames, leo_moves_map)
    missed = detect_missed_punishes(turns, leo_moves_map)

    assert len(missed) == 2
    assert missed[0]["reason"] == "no_punish_attempted"
    assert missed[0]["opp_last_block_adv"] == -13
    assert missed[1]["reason"] == "startup_too_slow"
    assert missed[1]["p1_move_id"] == 106
    assert missed[1]["used_startup"] == 15

    # Verify the 10F punish turn has frame_adv == +13 and opp_last_block_adv == -13
    punish_turn = [t for t in turns if t["p1_move_id"] == 101][0]
    assert punish_turn["frame_adv"] == 13
    assert punish_turn["opp_last_block_adv"] == -13
    assert punish_turn["outcome"] == "hit"
    assert punish_turn["net_damage"] == 15


def test_extract_turns_outcomes_and_step_directions(
    leo_moves_map: dict[int, dict],
) -> None:
    raw_frames = [
        # 1) blocked_plus (+9 on block from f+4)
        _frame(10, p1_move_id=108, p1_rem=17, p1_flags=FLAG_ATTACK),
        _frame(27, p1_move_id=108, p1_rem=10, p2_rem=19, p1_flags=FLAG_ATTACK, p2_flags=FLAG_BLOCKSTUN | FLAG_GUARD),
        _frame(37, p1_move_id=None, p1_rem=0, p2_rem=9, p2_flags=FLAG_BLOCKSTUN),
        # 2) whiffed at +9 while opponent steps CW
        _frame(38, p1_move_id=106, p1_rem=15, p2_rem=9, p1_flags=FLAG_ATTACK, p2_flags=FLAG_STEP_CW),
        _frame(53, p1_move_id=106, p1_rem=18, p2_rem=0, p1_flags=FLAG_ATTACK, p2_flags=FLAG_STEP_CW),
        _frame(71, p1_move_id=None, p1_rem=0, p2_rem=0),
        # 3) P1 sidesteps CCW safely
        _frame(80, p1_move_id=None, p1_flags=FLAG_STEP_CCW),
        _frame(88, p1_move_id=None, p1_flags=FLAG_NONE),
        # 4) P1 attacks and gets whiff-punished (net_damage < 0, outcome='punished')
        _frame(100, p1_move_id=112, p1_rem=17, p1_flags=FLAG_ATTACK, p1_hp=180),
        _frame(117, p1_move_id=112, p1_rem=20, p1_flags=FLAG_ATTACK | FLAG_HITSTUN, p1_hp=152),
        _frame(137, p1_move_id=None, p1_rem=0, p1_hp=152),
    ]

    turns = extract_turns(raw_frames, leo_moves_map)
    assert len(turns) == 4

    assert turns[0]["outcome"] == "blocked_plus"
    assert turns[0]["p1_action_type"] == "attack"

    assert turns[1]["frame_adv"] == 9
    assert turns[1]["outcome"] == "whiffed"
    assert turns[1]["opp_step_dir"] == "cw"

    assert turns[2]["p1_action_type"] == "sidestep"
    assert turns[2]["p1_step_dir"] == "ccw"
    assert turns[2]["outcome"] == "none"

    assert turns[3]["outcome"] == "punished"
    assert turns[3]["net_damage"] == -28


# ---------------------------------------------------------------------------
# 2. Deathmatch Adaptation & Counter Adjustment Tests
# ---------------------------------------------------------------------------


def test_analyze_adaptation_detects_stagnated_buckets(
    leo_moves_map: dict[int, dict],
) -> None:
    # 6-match deathmatch: low_poke (103) drops 100% -> 25% (-75%p), mid_poke (102) stays 75% -> 75%
    early_match = [
        {"p1_move_id": 103, "outcome": "hit"},
        {"p1_move_id": 103, "outcome": "counter"},
        {"p1_move_id": 102, "outcome": "hit"},
        {"p1_move_id": 102, "outcome": "hit"},
        {"p1_move_id": 102, "outcome": "hit"},
        {"p1_move_id": 102, "outcome": "blocked_safe"},
    ]
    late_match_adapted = [
        {"p1_move_id": 103, "outcome": "blocked_safe"},
        {"p1_move_id": 103, "outcome": "punished"},
        {"p1_move_id": 102, "outcome": "hit"},
        {"p1_move_id": 102, "outcome": "hit"},
        {"p1_move_id": 102, "outcome": "hit"},
        {"p1_move_id": 102, "outcome": "blocked_safe"},
    ]

    matches = [early_match, early_match, early_match, late_match_adapted, late_match_adapted, late_match_adapted]
    result = analyze_adaptation(matches, leo_moves_map)

    assert result["total_matches"] == 6
    assert result["early_match_count"] == 3
    assert result["late_match_count"] == 3
    assert result["stagnated_buckets"] == ["low_poke"]
    assert result["bucket_trends"]["low_poke"]["early_success_rate"] == 100.0
    assert result["bucket_trends"]["low_poke"]["late_success_rate"] == 0.0
    assert result["bucket_trends"]["low_poke"]["delta_pp"] == -100.0
    assert result["bucket_trends"]["mid_poke"]["stagnated"] is False

    single_match = analyze_adaptation([early_match], leo_moves_map)
    assert single_match["stagnated_buckets"] == []


def test_recommend_counter_adjustment_cw_ccw_mash_guard_and_balanced(
    leo_moves_map: dict[int, dict],
) -> None:
    # 1) CW >= 50% (4/5 = 80%)
    cw_events = [
        {"frame_adv": 5, "opp_step_dir": "cw", "outcome": "whiffed"}
        for _ in range(4)
    ] + [{"frame_adv": 3, "opp_step_dir": "none", "outcome": "blocked_safe"}]
    cw_rec = recommend_counter_adjustment(cw_events, leo_moves_map, window=5)
    assert cw_rec["dominant_reaction"] == "step_cw"
    assert cw_rec["dominant_rate"] == 80.0
    assert cw_rec["strategy"] == "anti_step_cw"
    cw_cmds = [m["command"] for m in cw_rec["recommended_moves"]]
    assert cw_cmds == ["1,2", "df+3", "b+1,4", "qcf+1"]

    # 2) CCW >= 50% (3/5 = 60%)
    ccw_events = [
        {"frame_adv": 4, "opp_step_dir": "ccw", "outcome": "whiffed"}
        for _ in range(3)
    ] + [{"frame_adv": 4, "opp_step_dir": "none", "outcome": "hit"} for _ in range(2)]
    ccw_rec = recommend_counter_adjustment(ccw_events, leo_moves_map, window=5)
    assert ccw_rec["dominant_reaction"] == "step_ccw"
    assert ccw_rec["strategy"] == "anti_step_ccw"
    ccw_cmds = [m["command"] for m in ccw_rec["recommended_moves"]]
    assert "df+3" in ccw_cmds and "ff+2" in ccw_cmds and "f+4" in ccw_cmds

    # 3) Mash >= 50% (3/5 = 60%)
    mash_events = [
        {"frame_adv": 4, "opp_step_dir": "none", "outcome": "counter"}
        for _ in range(3)
    ] + [{"frame_adv": 4, "opp_step_dir": "none", "outcome": "blocked_safe"} for _ in range(2)]
    mash_rec = recommend_counter_adjustment(mash_events, leo_moves_map, window=5)
    assert mash_rec["dominant_reaction"] == "mash"
    assert mash_rec["strategy"] == "frame_trap_ch"
    assert len(mash_rec["recommended_moves"]) >= 1

    # 4) Stand guard >= 50% (4/5 = 80%)
    guard_events = [
        {"frame_adv": 3, "opp_step_dir": "none", "outcome": "blocked_safe"}
        for _ in range(4)
    ] + [{"frame_adv": 2, "opp_step_dir": "cw", "outcome": "whiffed"}]
    guard_rec = recommend_counter_adjustment(guard_events, leo_moves_map, window=5)
    assert guard_rec["dominant_reaction"] == "stand_guard"
    assert guard_rec["strategy"] == "guard_break_low_mixup"
    guard_cmds = [m["command"] for m in guard_rec["recommended_moves"]]
    assert "b+1+4" in guard_cmds or "qcf+1" in guard_cmds

    # 5) Balanced (< 50% each)
    balanced_events = [
        {"frame_adv": 3, "opp_step_dir": "cw", "outcome": "whiffed"},
        {"frame_adv": 3, "opp_step_dir": "cw", "outcome": "whiffed"},
        {"frame_adv": 3, "opp_step_dir": "ccw", "outcome": "whiffed"},
        {"frame_adv": 3, "opp_step_dir": "none", "outcome": "blocked_safe"},
        {"frame_adv": 3, "opp_step_dir": "none", "outcome": "counter"},
    ]
    bal_rec = recommend_counter_adjustment(balanced_events, leo_moves_map, window=5)
    assert bal_rec["dominant_reaction"] is None
    assert bal_rec["strategy"] == "balanced_mixup"
    assert bal_rec["recommended_moves"] == []


# ---------------------------------------------------------------------------
# 3. Report Generator & CLI Tests
# ---------------------------------------------------------------------------


def test_generate_static_leo_cheatsheet_content_and_remarks(
    leo_moves: list[dict],
) -> None:
    sheet = generate_static_leo_cheatsheet(leo_moves, max_difficulty=3)

    assert "1. 유리 프레임 구간별 추천 기능군 및 대표 기술" in sheet
    assert "+1 ~ +3" in sheet
    assert "+4 ~ +6" in sheet
    assert "+7 ~ +9" in sheet
    assert "2. 시계(CW) / 반시계(CCW) / 양방향(호밍) 추적기 요약" in sheet
    assert "3. 주요 딜캐 및 특수 확정타 요약" in sheet

    # Practical difficulty filter excludes difficulty 4~5 moves
    assert "`db+3`" not in sheet
    assert "`b+1+3`" not in sheet
    assert "`iws+2`" not in sheet

    # Special stance / Heat Engager / Power Crush remarks are explicitly noted
    assert "KNK 자세 이행" in sheet
    assert "Heat Engager" in sheet
    assert "파워 크러시" in sheet

    # Newly added punishers and b+1+4 CH(+14F) confirms appear; ff+2 is excluded from Section 3
    for cmd in ("1,4", "2,2", "uf+1,2", "f+2,2", "b+2,1+2"):
        assert f"`{cmd}`" in sheet
    section3 = sheet.split("## 3. 주요 딜캐 및 특수 확정타 요약")[1]
    assert "`ff+2`" not in section3
    assert "CH 시 다운/추가타(+27a)" in section3
    assert "히트 시 다운/추가타(+6a)" not in sheet

    # Custom notes with BOK / Tornado / Knockdown should also surface in remarks
    custom_move = dict(
        leo_moves[1],
        command="b+3,1",
        name="테스트연계",
        notes="Enter BOK; Tornado; Knockdown",
    )
    custom_sheet = generate_static_leo_cheatsheet([custom_move], max_difficulty=3)
    assert "BOK 자세 이행" in custom_sheet
    assert "Tornado" in custom_sheet
    assert "다운/띄우기 시동" in custom_sheet


def test_generate_match_report_structure(leo_moves_map: dict[int, dict]) -> None:
    events = [
        {"match_id": "m1", "start_frame": 100, "frame_adv": 4, "distance": 1.5, "p1_move_id": 103, "p1_action_type": "attack", "p1_step_dir": "none", "opp_step_dir": "none", "outcome": "hit", "net_damage": 18, "opp_last_block_adv": None},
        {"match_id": "m2", "start_frame": 100, "frame_adv": 4, "distance": 1.5, "p1_move_id": 103, "p1_action_type": "attack", "p1_step_dir": "none", "opp_step_dir": "cw", "outcome": "whiffed", "net_damage": 0, "opp_last_block_adv": None},
    ]
    report = generate_match_report(events, leo_moves_map)
    assert "## 1. 유리 프레임(+1~+9) 기능군별 기대값 (eDMG)" in report
    assert "## 2. 확정 딜레이 캐치 누락 탐지" in report
    assert "## 3. 리즈닝 감사 (Reasoning Audit)" in report
    assert "## 4. 데스 매치 패턴 적응 분석" in report
    assert "## 5. 최근 반응 기반 역파훼 추천" in report


def test_cli_cheatsheet_and_demo_execution() -> None:
    cs_res = subprocess.run(
        [sys.executable, "cli.py", "cheatsheet"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cs_res.returncode == 0, cs_res.stderr
    assert "철권 8 레오(Leo) 실전 전술 치트시트" in cs_res.stdout
    assert "KNK 자세 이행" in cs_res.stdout
    assert "Heat Engager" in cs_res.stdout

    demo_res = subprocess.run(
        [sys.executable, "cli.py", "demo"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert demo_res.returncode == 0, demo_res.stderr
    assert "분석 매치 수:** 6판" in demo_res.stdout
    assert "유리 프레임(+1~+9) 기능군별 기대값 (eDMG)" in demo_res.stdout
    assert "확정 딜레이 캐치 누락 탐지" in demo_res.stdout
    assert "리즈닝 감사 (Reasoning Audit)" in demo_res.stdout
    assert "데스 매치 패턴 적응 분석" in demo_res.stdout
    assert "`low_poke`" in demo_res.stdout
    assert "anti_step_cw" in demo_res.stdout
