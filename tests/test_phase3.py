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
    assert crouch_13_recs == ["ws+4,1+2"]
    assert "1,2" not in crouch_13_recs
    assert "uf+1,2" not in crouch_13_recs

    crouch_15_recs = missed[2]["recommended_moves"]
    assert "ws+4,1+2" in crouch_15_recs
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
    assert missed[0]["recommended_moves"] == ["ws+4,1+2"]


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
