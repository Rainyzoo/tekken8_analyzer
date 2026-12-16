"""Phase 3 tests for Leo domain hotfixes and Wavu Wank matchup tracker."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import subprocess
import sys

import pytest

import cli
from analyzer.core_engine import detect_missed_punishes
from analyzer.matchup_analyzer import analyze_matchups, generate_matchup_report
from analyzer.report_generator import _extract_special_remarks, generate_match_report
from db.database import get_online_matches, init_db, upsert_online_match
from parser.move_classifier import build_moves_map, load_moves
from parser.turn_extractor import (
    FLAG_ATTACK,
    FLAG_BLOCKSTUN,
    FLAG_CROUCH,
    FLAG_GUARD,
    FLAG_NONE,
    extract_turns,
)
from tracker.wavu_wank_client import normalize_fight_id, parse_wank_payload

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LEO_MOVES_PATH = PROJECT_ROOT / "data" / "leo_moves.json"


@pytest.fixture(scope="module")
def leo_moves() -> list[dict]:
    return load_moves(LEO_MOVES_PATH)


@pytest.fixture(scope="module")
def leo_moves_map(leo_moves: list[dict]) -> dict[int, dict]:
    return build_moves_map(leo_moves)


# ---------------------------------------------------------------------------
# 1. Part 1 Domain Hotfix Tests (Standing/Crouching Punish & Hit/CH Remarks)
# ---------------------------------------------------------------------------


def test_standing_vs_crouching_guard_punish_recommendations(
    leo_moves_map: dict[int, dict],
) -> None:
    events = [
        # Standing -13F guard missed punish
        {
            "turn_id": 1,
            "match_id": "m_stand",
            "start_frame": 100,
            "guard_stance": "standing",
            "p1_move_id": None,
            "opp_last_block_adv": -13,
        },
        # Crouching -13F guard missed punish
        {
            "turn_id": 2,
            "match_id": "m_crouch",
            "start_frame": 200,
            "guard_stance": "crouching",
            "p1_move_id": None,
            "opp_last_block_adv": -13,
        },
        # Crouching -15F guard missed punish (should include ws+2 as well as ws+4,1+2)
        {
            "turn_id": 3,
            "match_id": "m_crouch15",
            "start_frame": 300,
            "guard_stance": "crouching",
            "p1_move_id": None,
            "opp_last_block_adv": -15,
        },
    ]

    missed = detect_missed_punishes(events, leo_moves_map)
    assert len(missed) == 3

    standing_recs = missed[0]["recommended_moves"]
    for expected in ("1,2", "1,4", "2,2", "df+1", "uf+1,2"):
        assert expected in standing_recs
    assert "ws+4,1+2" not in standing_recs
    assert "ff+2" not in standing_recs
    assert "b+1+3" not in standing_recs

    crouch_13_recs = missed[1]["recommended_moves"]
    assert crouch_13_recs == ["ws+4,1+2", "ws+1+2"]
    assert "1,2" not in crouch_13_recs
    assert "uf+1,2" not in crouch_13_recs

    crouch_15_recs = missed[2]["recommended_moves"]
    assert "ws+4,1+2" in crouch_15_recs
    assert "ws+1+2" in crouch_15_recs
    assert "ws+2" in crouch_15_recs
    assert "iws+2" not in crouch_15_recs  # can_punish=False

    report = generate_match_report([events[0]], leo_moves_map)
    section2 = report.split("## 2. 확정 딜레이 캐치 누락 탐지")[1].split("## 3. 리즈닝 감사")[0]
    for expected in ("`uf+1,2`", "`2,2`", "`1,4`"):
        assert expected in section2
    assert "`ws+4,1+2`" not in section2
    assert "`ff+2`" not in section2


def test_turn_extractor_crouching_blockstun_to_detect_missed_punishes(
    leo_moves_map: dict[int, dict],
) -> None:
    raw_frames = [
        {
            "match_id": "m_lowblk",
            "game_frame_count": 100,
            "p1_move_id": None,
            "p2_move_id": 910,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_GUARD | FLAG_CROUCH,
            "p2_state_flags": FLAG_ATTACK,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.4,
        },
        {
            "match_id": "m_lowblk",
            "game_frame_count": 101,
            "p1_move_id": None,
            "p2_move_id": 910,
            "p1_rem_recovery": 12,
            "p2_rem_recovery": 25,  # -13 low blocked crouching
            "p1_state_flags": FLAG_GUARD | FLAG_BLOCKSTUN | FLAG_CROUCH,
            "p2_state_flags": FLAG_ATTACK,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.4,
        },
        {
            "match_id": "m_lowblk",
            "game_frame_count": 115,
            "p1_move_id": None,
            "p2_move_id": None,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_NONE,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.4,
        },
    ]

    turns = extract_turns(raw_frames, leo_moves_map)
    assert len(turns) == 1
    assert turns[0]["guard_stance"] == "crouching"
    assert turns[0]["opp_last_block_adv"] == -13

    missed = detect_missed_punishes(turns, leo_moves_map)
    assert len(missed) == 1
    assert missed[0]["guard_stance"] == "crouching"
    assert missed[0]["recommended_moves"] == ["ws+4,1+2", "ws+1+2"]


def test_df3_hit_vs_ch_remark_separation(leo_moves: list[dict]) -> None:
    by_cmd = {m["command"]: m for m in leo_moves}
    df3_remarks = _extract_special_remarks(by_cmd["df+3"])

    assert "CH 시 다운/추가타(+27a)" in df3_remarks
    assert "히트 시 다운" not in df3_remarks

    # Also test plain '+6' on_hit_raw vs '+27a' on_ch_raw
    synthetic_df3 = dict(by_cmd["df+3"], on_hit_raw="+6", on_ch_raw="+27a")
    syn_remarks = _extract_special_remarks(synthetic_df3)
    assert "CH 시 다운/추가타(+27a)" in syn_remarks
    assert "히트 시 다운" not in syn_remarks

    # True hit knockdown moves still preserve normal-hit knockdown tags
    assert "히트 시 다운/추가타(+37d)" in _extract_special_remarks(by_cmd["uf+1,2"])
    assert "히트 시 다운(+4d)" in _extract_special_remarks(by_cmd["ws+4,1+2"])
    assert "CH 시 다운/추가타(+25d)" in _extract_special_remarks(by_cmd["f+2,2"])


# ---------------------------------------------------------------------------
# 2. Part 2 Wavu Wank Parser, DB, Matchup Analyzer & CLI Tests
# ---------------------------------------------------------------------------


WANK_HTML_FIXTURE = """
<!DOCTYPE html>
<html>
<body>
<div class="player-meta">
  <div class="name">LeoMainPS5</div>
  <div class="other">
    <span class="platform">
      <svg class="platform-icon"><title>playstation</title></svg>
    </span>
  </div>
</div>
<div class="player-ratings">
  <div class="rating">
    <div class="char">Leo</div>
    <div class="mu">μ 1945</div>
    <div class="sigma"><sup>σ² 58</sup></div>
    <div class="games">128 games</div>
    <div class="last-seen"><sup><time><noscript>15 Dec 26</noscript><script>printDate(1797360689)</script></time></sup></div>
  </div>
</div>
<div class="profile-filters-target">
  <table>
    <tr>
      <td class="battle-at"><time><noscript>15 Dec 26 18:51</noscript><script>printDateTime(1797360689)</script></time></td>
      <td class="left">
        <span class="player"><a href="/player/2nejJmmRjqe4">LeoMainPS5</a></span>
        <span class="char">Leo</span>
        <span class="rating"> 1930 <span class="win"> +15 </span></span>
      </td>
      <td class="result"> 3-1 </td>
      <td class="right">
        <span class="rating"> 1910 <span class="lose"> -14 </span></span>
        <span class="char">Jin</span>
        <span class="player"><a href="/player/5AitAggM9EaM">MishimaOpp</a></span>
      </td>
    </tr>
    <tr>
      <td class="battle-at"><time><noscript>15 Dec 26 18:45</noscript><script>printDateTime(1797360300)</script></time></td>
      <td class="left">
        <span class="player"><a href="/player/9XyzAbcD1234">XiaoyuOpp</a></span>
        <span class="char">Xiaoyu</span>
        <span class="rating"> 1980 <span class="win"> +12 </span></span>
      </td>
      <td class="result"> 3-2 </td>
      <td class="right">
        <span class="rating"> 1942 <span class="lose"> -12 </span></span>
        <span class="char">Leo</span>
        <span class="player"><a href="/player/2nejJmmRjqe4">LeoMainPS5</a></span>
      </td>
    </tr>
  </table>
</div>
</body>
</html>
"""


def test_normalize_fight_id_and_wank_parsers(tmp_path: Path) -> None:
    assert normalize_fight_id("2nej-JmmR-jqe4") == "2nejJmmRjqe4"
    assert normalize_fight_id(" ab12 CD34 ef56 ") == "ab12CD34ef56"
    with pytest.raises(ValueError):
        normalize_fight_id("invalid-id-$$$")

    parsed_html = parse_wank_payload(WANK_HTML_FIXTURE, "2nej-JmmR-jqe4")
    assert parsed_html["fight_id"] == "2nejJmmRjqe4"
    assert parsed_html["player_name"] == "LeoMainPS5"
    assert parsed_html["platform"] == "playstation"
    assert parsed_html["ratings"][0]["char"] == "Leo"
    assert parsed_html["ratings"][0]["mu"] == 1945.0
    assert parsed_html["ratings"][0]["sigma_sq"] == 58.0

    matches = parsed_html["matches"]
    assert len(matches) == 2
    # First row: left is target
    assert matches[0]["p1_char"] == "Leo"
    assert matches[0]["p2_char"] == "Jin"
    assert matches[0]["result"] == "win"
    assert matches[0]["p1_rounds"] == 3
    assert matches[0]["p2_rounds"] == 1
    assert matches[0]["p1_rating_before"] == 1930.0
    assert matches[0]["p1_rating_delta"] == 15.0

    # Second row: right is target (oriented properly to p1)
    assert matches[1]["p1_char"] == "Leo"
    assert matches[1]["p2_char"] == "Xiaoyu"
    assert matches[1]["p2_fight_id"] == "9XyzAbcD1234"
    assert matches[1]["result"] == "loss"
    assert matches[1]["p1_rounds"] == 2
    assert matches[1]["p2_rounds"] == 3
    assert matches[1]["p1_rating_before"] == 1942.0
    assert matches[1]["p1_rating_delta"] == -12.0

    # JSON list payload (/api/replays shape)
    json_payload = [
        {
            "battle_at": 1797361000,
            "p1_polaris_id": "OPP123",
            "p2_polaris_id": "2nejJmmRjqe4",
            "p1_name": "KingUser",
            "p2_name": "LeoMainPS5",
            "p1_chara_id": 2,
            "p2_chara_id": 16,
            "p1_rounds": 1,
            "p2_rounds": 3,
            "p2_rating_before": 1950.0,
            "p2_rating_change": 11.0,
        }
    ]
    parsed_json = parse_wank_payload(json_payload, "2nej-JmmR-jqe4")
    assert len(parsed_json["matches"]) == 1
    assert parsed_json["matches"][0]["p1_char"] == "Leo"
    assert parsed_json["matches"][0]["p2_char"] == "King"
    assert parsed_json["matches"][0]["result"] == "win"

    # Verify upsert_online_match deduplicates by battle_id
    db_file = tmp_path / "wank_test.db"
    with closing(init_db(str(db_file))) as conn:
        for m in matches + matches:  # duplicate insert
            upsert_online_match(conn, m)
        stored = get_online_matches(conn, fight_id="2nejJmmRjqe4", p1_char="Leo")
        assert len(stored) == 2


def test_analyze_matchups_weakest_top3_and_set_progression() -> None:
    demo_matches = cli.build_demo_online_matches("2nejJmmRjqe4")
    summary = analyze_matchups(demo_matches, char_filter="Leo", min_games=3)

    assert summary["overall"]["total_games"] == 21
    assert summary["overall"]["wins"] == 9
    assert summary["overall"]["losses"] == 12
    assert summary["overall"]["round_diff"] == -7

    weakest_chars = [item["p2_char"] for item in summary["weakest_matchups"]]
    assert weakest_chars == ["Xiaoyu", "Lili", "King"]
    assert "Bryan" not in weakest_chars  # only 2 games (< min_games=3)

    prog = summary["set_progression"]
    assert prog["total_sets"] == 9
    assert prog["rematch_sets"] == 7
    assert prog["game_1"]["win_rate"] == 22.22
    assert prog["game_2"]["win_rate"] == 57.14
    assert prog["game_3_plus"]["win_rate"] == 60.0
    assert prog["adaptation_delta_pp"] == 37.78

    assert summary["rating_summary"]["current_mu"] == 1813.0
    assert summary["rating_summary"]["net_delta"] == -37.0

    report = generate_matchup_report(summary)
    assert "취약 매치업 Top 3" in report
    assert "Xiaoyu" in report
    assert "동일 상대 연전 적응력" in report


def test_cli_matchups_demo_and_sync_wank_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    res = subprocess.run(
        [sys.executable, "cli.py", "matchups", "--demo", "--char", "Leo"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "철권 8 온라인 매치업 및 연전 적응 리포트 (Leo)" in res.stdout
    assert "취약 매치업 Top 3" in res.stdout
    assert "Xiaoyu" in res.stdout
    assert "1판차 (초견 대응)" in res.stdout

    # Offline sync-wank -> SQLite -> matchups round-trip
    db_file = tmp_path / "sync_wank.db"
    parsed_fixture = parse_wank_payload(WANK_HTML_FIXTURE, "2nej-JmmR-jqe4")
    parsed_fixture["source_url"] = "https://wank.wavu.wiki/player/2nejJmmRjqe4"
    monkeypatch.setattr(cli, "fetch_player_history", lambda _fid: parsed_fixture)

    sync_out = cli.run_sync_wank("2nej-JmmR-jqe4", db_path=str(db_file))
    assert "LeoMainPS5" in sync_out
    assert "Fetched Games: 2" in sync_out

    mu_out = cli.run_matchups(
        fight_id="2nej-JmmR-jqe4",
        char_filter="Leo",
        min_games=1,
        db_path=str(db_file),
    )
    assert "2전 1승 1패 (50.00%)" in mu_out
    assert "Xiaoyu" in mu_out


def _make_match(
    idx: int,
    p2_char: str,
    p1_rounds: int,
    p2_rounds: int,
    *,
    p1_rating_before: float | None = 1500.0,
    p1_rating_delta: float | None = 10.0,
    p2_rating_before: float | None = 1500.0,
    day: int = 1,
) -> dict:
    if p1_rounds > p2_rounds:
        result = "win"
    elif p1_rounds < p2_rounds:
        result = "loss"
    else:
        result = "draw"
    month = 1 + (idx // 28)
    day_num = 1 + (idx % 28) if day == 1 else day
    hour = idx % 24
    minute = (idx * 7) % 60
    return {
        "battle_id": f"b_{idx:04d}",
        "fight_id": "TEST1234",
        "played_at": f"2026-{month:02d}-{day_num:02d}T{hour:02d}:{minute:02d}:00+00:00",
        "p1_char": "Leo",
        "p2_char": p2_char,
        "p2_fight_id": f"OPP_{p2_char}",
        "p2_name": f"Player_{p2_char}",
        "p1_rounds": p1_rounds,
        "p2_rounds": p2_rounds,
        "result": result,
        "p1_rating_before": p1_rating_before,
        "p1_rating_delta": p1_rating_delta,
        "p2_rating_before": p2_rating_before,
        "source": "wavu_wank",
    }


def test_weakest_matchups_tie_inclusive_top_n() -> None:
    matches: list[dict] = []
    idx = 0
    # Heihachi: 1W 3L -> 25.00% (rank 1)
    for w in (True, False, False, False):
        idx += 1
        matches.append(_make_match(idx, "Heihachi", 3 if w else 1, 1 if w else 3))
    # Leroy: 1W 2L -> 33.33% (rank 2)
    for w in (True, False, False):
        idx += 1
        matches.append(_make_match(idx, "Leroy", 3 if w else 1, 1 if w else 3))
    # Armor King: 2W 2L -> 50.00%, round_diff=-2 (rank 3 tied)
    for p1r, p2r in ((3, 2), (3, 2), (0, 3), (1, 3)):
        idx += 1
        matches.append(_make_match(idx, "Armor King", p1r, p2r))
    # Jun: 2W 2L -> 50.00%, round_diff=0 (rank 3 tied -> must not be truncated at top_n=3)
    for p1r, p2r in ((3, 1), (3, 1), (1, 3), (1, 3)):
        idx += 1
        matches.append(_make_match(idx, "Jun", p1r, p2r))
    # Bryan: 3W 1L -> 75.00% (excluded)
    for w in (True, True, True, False):
        idx += 1
        matches.append(_make_match(idx, "Bryan", 3 if w else 1, 1 if w else 3))

    summary_top3 = analyze_matchups(matches, char_filter="Leo", min_games=3, top_n=3)
    weak3 = summary_top3["weakest_matchups"]
    assert [m["p2_char"] for m in weak3] == ["Heihachi", "Leroy", "Armor King", "Jun"]
    assert [m["rank"] for m in weak3] == [1, 2, 3, 3]
    assert [m["is_tied"] for m in weak3] == [False, False, True, True]

    report = generate_matchup_report(summary_top3)
    assert "취약 매치업 Top 3 (최소 3판 기준, 공동 순위 포함)" in report
    assert "| 3 (공동) | Armor King |" in report
    assert "| 3 (공동) | Jun |" in report

    summary_top2 = analyze_matchups(matches, char_filter="Leo", min_games=3, top_n=2)
    weak2 = summary_top2["weakest_matchups"]
    assert [m["p2_char"] for m in weak2] == ["Heihachi", "Leroy"]
    assert [m["is_tied"] for m in weak2] == [False, False]


def test_rating_brackets_classification_and_pnl() -> None:
    specs = [
        # much_higher: diff >= +100
        (3, 1, 1500.0, 1600.0, +18.0),   # diff=+100
        (1, 3, 1500.0, 1650.0, -6.0),    # diff=+150
        # higher: 30 <= diff < 100
        (3, 0, 1500.0, 1530.0, +12.0),   # diff=+30 boundary
        (3, 1, 1500.0, 1580.0, +14.0),   # diff=+80
        # even: -30 < diff < 30
        (3, 2, 1500.0, 1529.0, +9.0),    # diff=+29
        (2, 3, 1500.0, 1471.0, -10.0),   # diff=-29
        (2, 2, 1500.0, 1500.0, 0.0),     # draw
        # lower: -100 < diff <= -30
        (1, 3, 1500.0, 1470.0, -12.0),   # diff=-30 boundary
        (3, 0, 1500.0, 1401.0, +5.0),    # diff=-99
        # much_lower: diff <= -100
        (0, 3, 1500.0, 1400.0, -18.0),   # diff=-100 boundary
        (1, 3, 1500.0, 1350.0, -20.0),   # diff=-150
        # missing ratings (excluded from brackets, counted separately)
        (3, 1, 1500.0, None, +10.0),
        (1, 3, None, 1500.0, -10.0),
    ]
    matches = [
        _make_match(
            idx,
            "Jin",
            p1r,
            p2r,
            p1_rating_before=p1_b,
            p2_rating_before=p2_b,
            p1_rating_delta=delta,
        )
        for idx, (p1r, p2r, p1_b, p2_b, delta) in enumerate(specs, start=1)
    ]

    summary = analyze_matchups(matches, char_filter="Leo")
    rb = summary["rating_brackets"]
    assert rb["rated_games"] == 11
    assert rb["missing_rating_games"] == 2
    assert rb["total_net_rating_delta"] == -8.0

    by_key = rb["by_key"]
    assert by_key["much_higher"]["games"] == 2
    assert by_key["much_higher"]["win_rate"] == 50.0
    assert by_key["much_higher"]["avg_win_delta"] == 18.0
    assert by_key["much_higher"]["avg_loss_delta"] == -6.0
    assert by_key["much_higher"]["net_rating_delta"] == 12.0

    assert by_key["higher"]["games"] == 2
    assert by_key["higher"]["win_rate"] == 100.0
    assert by_key["higher"]["avg_win_delta"] == 13.0
    assert by_key["higher"]["avg_loss_delta"] is None
    assert by_key["higher"]["net_rating_delta"] == 26.0

    assert by_key["even"]["games"] == 3
    assert by_key["even"]["draws"] == 1
    assert by_key["even"]["avg_win_delta"] == 9.0
    assert by_key["even"]["avg_loss_delta"] == -10.0
    assert by_key["even"]["net_rating_delta"] == -1.0

    assert by_key["lower"]["games"] == 2
    assert by_key["lower"]["avg_win_delta"] == 5.0
    assert by_key["lower"]["avg_loss_delta"] == -12.0
    assert by_key["lower"]["net_rating_delta"] == -7.0

    assert by_key["much_lower"]["games"] == 2
    assert by_key["much_lower"]["win_rate"] == 0.0
    assert by_key["much_lower"]["avg_win_delta"] is None
    assert by_key["much_lower"]["avg_loss_delta"] == -19.0
    assert by_key["much_lower"]["net_rating_delta"] == -38.0

    report = generate_matchup_report(summary)
    assert "상대 레이팅 구간별 승률 및 레이팅 손익 (Δμ)" in report
    assert "레이팅 정보가 누락된 2전" in report


def test_trend_analysis_recent_chunks_and_streaks() -> None:
    # 25 matches chronologically: 4W, 3L, 8 alternating wins/losses, then recent 10 (5W, 2L, 3W)
    outcomes = (
        [True] * 4
        + [False] * 3
        + [True, False, True, False, True, False, True, False]
        + [True] * 5
        + [False] * 2
        + [True] * 3
    )
    assert len(outcomes) == 25

    rating = 1400.0
    chronological: list[dict] = []
    for idx, is_win in enumerate(outcomes, start=1):
        delta = 10.0 if is_win else -8.0
        chronological.append(
            _make_match(
                idx,
                "Jin",
                3 if is_win else 1,
                1 if is_win else 3,
                p1_rating_before=rating,
                p1_rating_delta=delta,
            )
        )
        rating += delta

    # Pass in reverse order to verify internal chronological sorting
    summary = analyze_matchups(list(reversed(chronological)), char_filter="Leo", recent_n=10)
    trend = summary["trend_analysis"]

    assert trend["overall"]["games"] == 25
    assert trend["overall"]["wins"] == 16
    assert trend["overall"]["losses"] == 9
    assert trend["overall"]["max_win_streak"] == 5
    assert trend["overall"]["max_loss_streak"] == 3
    assert trend["overall"]["start_rating"] == 1400.0
    assert trend["overall"]["end_rating"] == 1488.0
    assert trend["overall"]["actual_rating_change"] == 88.0
    assert trend["overall"]["reported_delta_sum"] == 88.0
    assert trend["overall"]["start_mu"] == 1400.0
    assert trend["overall"]["end_mu"] == 1488.0
    assert trend["overall"]["net_rating_delta"] == 88.0

    assert trend["recent"]["games"] == 10
    assert trend["recent"]["wins"] == 8
    assert trend["recent"]["losses"] == 2
    assert trend["recent"]["win_rate"] == 80.0
    assert trend["recent"]["max_win_streak"] == 5
    assert trend["recent"]["max_loss_streak"] == 2
    assert trend["recent"]["actual_rating_change"] == 64.0
    assert trend["recent"]["reported_delta_sum"] == 64.0
    assert trend["recent"]["net_rating_delta"] == 64.0
    assert trend["win_rate_delta_pp"] == 16.0  # 80.0 - 64.0

    chunks = trend["period_chunks"]
    assert len(chunks) == 2  # min(5, max(1, 25 // 10)) == 2
    assert chunks[0]["range_label"] == "1~13전"
    assert chunks[0]["games"] == 13
    assert chunks[0]["actual_rating_change"] == round(
        chunks[0]["end_rating"] - chunks[0]["start_rating"], 1
    )
    assert chunks[1]["range_label"] == "14~25전"
    assert chunks[1]["games"] == 12
    assert chunks[1]["actual_rating_change"] == round(
        chunks[1]["end_rating"] - chunks[1]["start_rating"], 1
    )

    # 500 games -> 5 chunks of 100 games each
    large_matches = [
        _make_match(i, "King", 3, 1, p1_rating_before=1500.0 + i, p1_rating_delta=1.0)
        for i in range(1, 501)
    ]
    large_summary = analyze_matchups(large_matches, char_filter="Leo", recent_n=50)
    large_chunks = large_summary["trend_analysis"]["period_chunks"]
    assert [c["games"] for c in large_chunks] == [100, 100, 100, 100, 100]
    assert [c["range_label"] for c in large_chunks] == [
        "1~100전",
        "101~200전",
        "201~300전",
        "301~400전",
        "401~500전",
    ]


def test_clutch_stats_five_round_games() -> None:
    round_pairs = [
        (3, 2),  # clutch win
        (3, 2),  # clutch win
        (2, 3),  # clutch loss
        (2, 3),  # clutch loss
        (2, 3),  # clutch loss
        (3, 0),
        (3, 1),
        (1, 3),
        (0, 3),
        (2, 2),  # draw, not full-set decisive
    ]
    matches = [_make_match(i, "Paul", r1, r2) for i, (r1, r2) in enumerate(round_pairs, start=1)]
    summary = analyze_matchups(matches, char_filter="Leo")
    clutch = summary["clutch_stats"]

    assert clutch["games"] == 5
    assert clutch["wins"] == 2
    assert clutch["losses"] == 3
    assert clutch["win_rate"] == 40.0
    assert clutch["share_of_total_pct"] == 50.0


def test_cli_matchups_demo_with_top_and_recent_options() -> None:
    res = subprocess.run(
        [sys.executable, "cli.py", "matchups", "--demo", "--top", "3", "--recent", "10"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert "풀세트(3:2 / 2:3) 클러치 승률" in res.stdout
    assert "취약 매치업 Top 3 (최소 3판 기준, 공동 순위 포함)" in res.stdout
    assert "상대 레이팅 구간별 승률 및 레이팅 손익 (Δμ)" in res.stdout
    assert "표시 Δμ 합계" in res.stdout
    assert "최근 10전 vs 전체 추세 및 시간순 구간 흐름" in res.stdout
    assert "실제 μ 변동" in res.stdout
    assert "동일 상대 연전 적응력" in res.stdout
    assert "캐릭터별 매치업 전적" in res.stdout


def test_actual_rating_change_vs_reported_delta_sum_rounding_drift() -> None:
    # Simulate Wavu Wank +1.0 integer rounding/floor drift between consecutive matches
    # 10 alternating games: +6 win, -7 loss => reported_delta_sum = -5.0, actual change = +4.0
    matches: list[dict] = []
    rating_before = 1400.0
    for idx in range(1, 11):
        is_win = idx % 2 == 1
        delta = 6.0 if is_win else -7.0
        matches.append(
            _make_match(
                idx,
                "Jin",
                3 if is_win else 1,
                1 if is_win else 3,
                p1_rating_before=rating_before,
                p1_rating_delta=delta,
                p2_rating_before=rating_before,
            )
        )
        rating_before = rating_before + delta + 1.0  # +1.0 drift after every game

    summary = analyze_matchups(matches, char_filter="Leo", recent_n=4)

    rs = summary["rating_summary"]
    assert rs["start_rating"] == 1400.0
    assert rs["end_rating"] == 1404.0
    assert rs["actual_rating_change"] == 4.0
    assert rs["reported_delta_sum"] == -5.0

    overall_tr = summary["trend_analysis"]["overall"]
    assert overall_tr["start_rating"] == 1400.0
    assert overall_tr["end_rating"] == 1404.0
    assert overall_tr["actual_rating_change"] == 4.0
    assert overall_tr["reported_delta_sum"] == -5.0

    recent_tr = summary["trend_analysis"]["recent"]
    assert recent_tr["start_rating"] == 1403.0
    assert recent_tr["end_rating"] == 1404.0
    assert recent_tr["actual_rating_change"] == 1.0
    assert recent_tr["reported_delta_sum"] == -2.0

    chunks = summary["trend_analysis"]["period_chunks"]
    assert len(chunks) == 1
    assert chunks[0]["start_rating"] == 1400.0
    assert chunks[0]["end_rating"] == 1404.0
    assert chunks[0]["actual_rating_change"] == 4.0
    assert chunks[0]["reported_delta_sum"] == -5.0

    report = generate_matchup_report(summary)
    top_line = [ln for ln in report.splitlines() if "Glicko-2 레이팅 추이" in ln][0]
    assert "현재 `μ 1404.0`" in top_line
    assert "실제 변동 +4.0" in top_line
    assert "시작 `μ 1400.0`" in top_line
    assert "-5.0" not in top_line

    section2 = report.split("## 2. 상대 레이팅 구간별 승률 및 레이팅 손익 (Δμ)")[1].split("## 3.")[0]
    assert "표시 Δμ 합계" in section2
    assert "-5.0" in section2

    section3 = report.split("## 3. 최근 4전 vs 전체 추세 및 시간순 구간 흐름")[1].split("## 4.")[0]
    assert "실제 μ 변동" in section3
    assert "시작 μ → 종료 μ" in section3
    assert "+4.0" in section3
    assert "+1.0" in section3
    assert "-5.0" not in section3
    assert "-2.0" not in section3
    assert "Wavu Wank의 개별 경기 정수 `Δμ`는 반올림/내림 오차" in section3


