"""Phase 4-A tests: Leo data corrections, Okizeme-linked matchup prep, and CLI prep."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import urllib.error

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import cli  # noqa: E402
from analyzer import matchup_prep as mp  # noqa: E402
from db.database import init_db, upsert_online_match  # noqa: E402
from parser.move_classifier import load_moves  # noqa: E402
from scripts import sync_frame_data as sync  # noqa: E402

LEO_MOVES_PATH = PROJECT_ROOT / "data" / "leo_moves.json"


@pytest.fixture(scope="module")
def leo_moves() -> list[dict]:
    return load_moves(LEO_MOVES_PATH)


# ---------------------------------------------------------------------------
# 1. Task 1: Leo 4 Data Corrections & Wavu Tracking Direction Mapping
# ---------------------------------------------------------------------------


def test_parse_wavu_tracking_direction_mapping() -> None:
    # tracksLeft tracks defender's SSR (CCW); tracksRight tracks defender's SSL (CW)
    cw, ccw = sync.parse_wavu_tracking("14", "0")
    assert (cw, ccw) == (False, True)

    cw2, ccw2 = sync.parse_wavu_tracking("0", "14")
    assert (cw2, ccw2) == (True, False)

    cw_hom, ccw_hom = sync.parse_wavu_tracking("homing", None)
    assert (cw_hom, ccw_hom) == (None, True)


def test_leo_moves_four_corrections_applied(leo_moves: list[dict]) -> None:
    by_cmd = {m["command"]: m for m in leo_moves}

    # 1 & 2) df+2 max_reach corrected to Wavu Wiki standard 2.50
    assert by_cmd["df+2"]["max_reach"] == pytest.approx(2.50)

    # 3) ws+2 and iws+2 share identical non-tracking flags
    assert by_cmd["ws+2"]["tracks_cw"] is False
    assert by_cmd["ws+2"]["tracks_ccw"] is False
    assert by_cmd["iws+2"]["tracks_cw"] == by_cmd["ws+2"]["tracks_cw"]
    assert by_cmd["iws+2"]["tracks_ccw"] == by_cmd["ws+2"]["tracks_ccw"]
    assert by_cmd["iws+2"]["weak_to_cw"] == by_cmd["ws+2"]["weak_to_cw"]
    assert by_cmd["iws+2"]["weak_to_ccw"] == by_cmd["ws+2"]["weak_to_ccw"]

    # 4) Overstated tracking removed from f+4, 1,2, and 1,4
    for cmd in ("f+4", "1,2", "1,4"):
        assert by_cmd[cmd]["tracks_cw"] is False
        assert by_cmd[cmd]["tracks_ccw"] is False
        assert by_cmd[cmd]["weak_to_cw"] is True
        assert by_cmd[cmd]["weak_to_ccw"] is True


# ---------------------------------------------------------------------------
# 2. Task 2: Visual Cues, Okizeme.gg Matching, Fallback & 5 Categories
# ---------------------------------------------------------------------------


def test_character_resolution_command_norm_and_ko_hit_levels() -> None:
    ak = mp.resolve_character_names("Armor King")
    assert ak["wavu_prefix"] == "Armor King"
    assert ak["wavu_page"] == "Armor_King"
    assert ak["okizeme_slug"] == "armor-king"

    assert mp.normalize_prep_command("Heihachi-f,n,d,df${justFrame}2") == "f,n,d,df:2"
    assert mp.normalize_prep_command("f,F+2") == "ff+2"
    assert mp.normalize_prep_command("ws+4") == "ws4"

    encoded = mp.encode_okizeme_command("(back to wall).b,b,UB")
    assert "(" not in encoded and ")" not in encoded and " " not in encoded

    assert mp.format_hit_levels_ko("h,m,m") == "상-중-중 (3타)"
    assert mp.format_hit_levels_ko("l") == "하단 (1타)"
    assert mp.format_hit_levels_ko("m,h") == "중-상 (2타)"
    assert mp.format_hit_levels_ko("sm") == "특중 (1타)"


def test_visual_cues_extraction_and_false_positive_prevention() -> None:
    real_cues_move = {
        "command": "H.db+1+2",
        "crush": "pc7~29",
        "notes": "Heat Engager; Homing; Tornado; Guard Break; Enter FUJ with D",
        "okizeme_tags": ["he", "hom", "trn", "gb"],
        "forces_defender_crouch": False,
        "opp_recovers_crouching": False,
    }
    cues = mp.extract_visual_cues(real_cues_move)
    assert "히트 발동(붉은 돌진)" in cues
    assert "아머기(하얀 갑옷)" in cues
    assert "호밍(파란 궤적)" in cues
    assert "토네이도" in cues
    assert "가드 브레이크(가불 압박)" in cues
    assert "자세 이행" in cues

    false_positive_move = {
        "command": "1,b+2",
        "crush": "",
        "notes": "Interrupt with i6 from 1st block; Can be powercrushed by i22; Pseudo-homing to SSR",
        "okizeme_tags": [],
        "forces_defender_crouch": False,
        "opp_recovers_crouching": False,
    }
    fp_cues = mp.extract_visual_cues(false_positive_move)
    assert "아머기(하얀 갑옷)" not in fp_cues
    assert "호밍(파란 궤적)" not in fp_cues


def test_okizeme_matching_parent_chain_and_fallback_behavior(
    leo_moves: list[dict],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = mp.resolve_character_names("Heihachi")
    cargo_fixture = {
        "cargoquery": [
            # Parent + child string (h,m,m, startup 10F, block -17)
            {
                "title": {
                    "id": "Heihachi-1",
                    "input": "1",
                    "parent": "None",
                    "name": "Left Jab",
                    "target": "h",
                    "startup": "i10",
                    "block": "+1",
                    "hit": "+8",
                    "ch": "",
                    "crush": "",
                    "notes": "",
                }
            },
            {
                "title": {
                    "id": "Heihachi-1,1",
                    "input": ",1",
                    "parent": "Heihachi-1",
                    "name": "",
                    "target": ",h",
                    "startup": ",i12",
                    "block": "-5",
                    "hit": "+6",
                    "ch": "",
                    "crush": "",
                    "notes": "",
                }
            },
            {
                "title": {
                    "id": "Heihachi-1,1,2",
                    "input": ",2",
                    "parent": "Heihachi-1,1",
                    "name": "Shining Fists",
                    "target": ",m",
                    "startup": ",i15",
                    "block": "-17",
                    "hit": "+35a",
                    "ch": "",
                    "crush": "",
                    "notes": "Balcony Break",
                }
            },
            # High Power Crush -> duck & ws+2
            {
                "title": {
                    "id": "Heihachi-test+pc_high",
                    "input": "b+4",
                    "parent": "None",
                    "name": "High Armor Kick",
                    "target": "h",
                    "startup": "i18",
                    "block": "-9",
                    "hit": "+22a",
                    "ch": "",
                    "crush": "pc7~17",
                    "notes": "Power Crush",
                }
            },
            # Mid -13 Power Crush
            {
                "title": {
                    "id": "Heihachi-uf+1",
                    "input": "uf+1",
                    "parent": "None",
                    "name": "Demon's Wings",
                    "target": "m",
                    "startup": "i24~25",
                    "block": "-13",
                    "hit": "+20a",
                    "ch": "",
                    "crush": "pc7~23",
                    "notes": "",
                }
            },
            # Safe Heat Engager (-8) and Punishable Heat Engager (-11)
            {
                "title": {
                    "id": "Heihachi-f,F+1+2",
                    "input": "f,F+1+2",
                    "parent": "None",
                    "name": "Raoh Thrust",
                    "target": "m",
                    "startup": "i13",
                    "block": "-8",
                    "hit": "+20a",
                    "ch": "",
                    "crush": "",
                    "notes": "Heat Engager",
                }
            },
            {
                "title": {
                    "id": "Heihachi-b+1+2",
                    "input": "b+1+2",
                    "parent": "None",
                    "name": "Iron Mountain",
                    "target": "m",
                    "startup": "i42",
                    "block": "-11",
                    "hit": "+20a",
                    "ch": "",
                    "crush": "",
                    "notes": "Heat Engager",
                }
            },
            # Punishable Low (-18)
            {
                "title": {
                    "id": "Heihachi-db+2",
                    "input": "db+2",
                    "parent": "None",
                    "name": "Hell Sweep Palm",
                    "target": "L",
                    "startup": "i23",
                    "block": "-18",
                    "hit": "+5",
                    "ch": "+26a",
                    "crush": "cs8~",
                    "notes": "",
                }
            },
            # Standing -15 move where opponent recovers crouching (must exclude high starters)
            {
                "title": {
                    "id": "Heihachi-FUJ.2",
                    "input": "FUJ.2",
                    "parent": "None",
                    "name": "Crouch Recover Mid",
                    "target": "m",
                    "startup": "i15",
                    "block": "-15",
                    "hit": "+20a",
                    "ch": "",
                    "crush": "cs6~",
                    "notes": "",
                }
            },
            # Forced defender crouch on block (-12c -> Leo WS punish)
            {
                "title": {
                    "id": "Heihachi-b+3,3",
                    "input": "b+3,3",
                    "parent": "None",
                    "name": "Shadow Double",
                    "target": "h,M",
                    "startup": "i14",
                    "block": "-12c",
                    "hit": "+25a",
                    "ch": "",
                    "crush": "",
                    "notes": "",
                }
            },
            # Unmatched in Okizeme + EWGF +5 on block
            {
                "title": {
                    "id": "Heihachi-f,n,d,df${justFrame}2",
                    "input": "f,n,d,df:2",
                    "parent": "None",
                    "name": "EWGF",
                    "target": "h",
                    "startup": "i11",
                    "block": "+5",
                    "hit": "+32a",
                    "ch": "",
                    "crush": "",
                    "notes": "",
                }
            },
            {
                "title": {
                    "id": "Heihachi-qcf+2",
                    "input": "qcf+2",
                    "parent": "None",
                    "name": "Iron Hand",
                    "target": "m",
                    "startup": "i14~15",
                    "block": "-17",
                    "hit": "+25a",
                    "ch": "",
                    "crush": "",
                    "notes": "Heat Engager",
                }
            },
        ]
    }
    oki_fixture = [
        {"command": "1,1,2", "wavu_id": "Heihachi-1,1,2", "tags": "bbr"},
        {"command": "uf+1", "wavu_id": "Heihachi-uf+1", "tags": "pc7~23"},
        {"command": "f,F+1+2", "wavu_id": "Heihachi-f,F+1+2", "tags": "he"},
        {"command": "b+1+2", "wavu_id": "Heihachi-b+1+2", "tags": "he"},
        {"command": "db+2", "wavu_id": "Heihachi-db+2", "tags": "cs8~"},
        # Match via normalized command when wavu_id has ${justFrame}
        {"command": "f,n,d,df:2", "wavu_id": "", "tags": "chp"},
    ]

    oki_index = mp.parse_okizeme_moves(oki_fixture, names["okizeme_slug"])
    moves, meta = mp.parse_wavu_opponent_cargo(cargo_fixture, names, okizeme_index=oki_index)

    assert meta["okizeme_available"] is True
    assert meta["total_moves"] == 12
    assert meta["matched_count"] == 6

    by_id = {m["wavu_id"]: m for m in moves}
    # Parent chain reconstruction
    assert by_id["Heihachi-1,1,2"]["hit_levels_ko"] == "상-상-중 (3타)"
    assert by_id["Heihachi-1,1,2"]["startup"] == 10
    assert by_id["Heihachi-1,1,2"]["video_url"] == "https://okizeme.gg/database/heihachi/1,1,2"
    assert by_id["Heihachi-f,n,d,df${justFrame}2"]["video_source"] == "okizeme"
    assert (
        by_id["Heihachi-f,n,d,df${justFrame}2"]["video_url"]
        == "https://okizeme.gg/database/heihachi/f,n,d,df:2"
    )
    # Unmatched fallback
    assert by_id["Heihachi-qcf+2"]["video_source"] == "fallback"
    assert by_id["Heihachi-qcf+2"]["fallback_wavu_url"].startswith(
        "https://wavu.wiki/t/Heihachi_movelist#Heihachi-qcf+2"
    )
    assert (
        by_id["Heihachi-qcf+2"]["fallback_okizeme_char_url"]
        == "https://okizeme.gg/database/heihachi"
    )

    prep = mp.build_matchup_prep("Heihachi", moves, leo_moves, limit=8, meta=meta)
    cats = prep["categories"]

    pc_by_id = {r["wavu_id"]: r for r in cats["power_crush"]}
    assert "앉아 피하고 `ws+2`" in pc_by_id["Heihachi-test+pc_high"]["counter_action"]
    assert "`uf+1,2`(13F)" in pc_by_id["Heihachi-uf+1"]["counter_action"]

    he_by_id = {r["wavu_id"]: r for r in cats["heat_engager"]}
    assert "확정 딜캐" in he_by_id["Heihachi-b+1+2"]["counter_action"]
    assert "`2,2`(11F)" in he_by_id["Heihachi-b+1+2"]["counter_action"]
    assert "안전" in he_by_id["Heihachi-f,F+1+2"]["counter_action"]

    low_by_id = {r["wavu_id"]: r for r in cats["lows"]}
    assert "`ws+2`(15F)" in low_by_id["Heihachi-db+2"]["counter_action"]

    stand_by_id = {r["wavu_id"]: r for r in cats["standing_punishable"]}
    # Opponent recovers crouching -> high-starter punishes like f+2,2/uf+1,2 excluded
    fuj2_advice = stand_by_id["Heihachi-FUJ.2"]["counter_action"]
    assert "상대 앉아 회복" in fuj2_advice
    assert "`df+2`(15F)" in fuj2_advice
    assert "`f+2,2`" not in fuj2_advice
    # Forced defender crouch (-12c) -> maps WS punish
    assert "기상 딜캐" in stand_by_id["Heihachi-b+3,3"]["counter_action"]
    assert "`ws+4,1+2`(11F)" in stand_by_id["Heihachi-b+3,3"]["counter_action"]

    plus_by_id = {r["wavu_id"]: r for r in cats["plus_on_block"]}
    assert "상단" in plus_by_id["Heihachi-f,n,d,df${justFrame}2"]["counter_action"]

    md = mp.render_matchup_prep_markdown(prep)
    assert "[영상 보기](https://okizeme.gg/database/heihachi/1,1,2)" in md
    assert "[Wavu](https://wavu.wiki/t/Heihachi_movelist#Heihachi-qcf+2) / [Okizeme](https://okizeme.gg/database/heihachi)" in md

    # Network failure on fetch_okizeme_videos should return safe fallback structure
    def fail_fetch(_url: str, timeout: int = 15) -> str:
        raise urllib.error.HTTPError(_url, 403, "Forbidden", hdrs=None, fp=None)

    monkeypatch.setattr(mp, "_fetch_text", fail_fetch)
    failed_oki = mp.fetch_okizeme_videos("Armor King")
    assert failed_oki["available"] is False
    assert failed_oki["character_url"] == "https://okizeme.gg/database/armor-king"
    assert "HTTP 403" in str(failed_oki["error"]) or "HTTPError" in str(failed_oki["error"])


def test_okizeme_case_sensitive_df_vs_DF_disambiguation() -> None:
    names = mp.resolve_character_names("Heihachi")
    oki_payload = [
        {"command": "f,n,d,DF+3", "wavu_id": "Heihachi-f,n,d,DF+3", "tags": "js5~28"},
        {"command": "f,n,d,df+3", "wavu_id": "Heihachi-f,n,d,df+3", "tags": "trn"},
    ]
    cargo_payload = {
        "cargoquery": [
            {
                "title": {
                    "id": "Heihachi-f,n,d,df+3",
                    "input": "f,n,d,df+3",
                    "parent": "None",
                    "name": "Bone Splinter Kick",
                    "target": "m",
                    "startup": "i27~28",
                    "block": "+11g",
                    "hit": "+31a",
                    "ch": "",
                    "crush": "js5~28",
                    "notes": "Tornado",
                }
            },
            {
                "title": {
                    "id": "Heihachi-f,n,d,DF+3",
                    "input": "f,n,d,DF+3",
                    "parent": "None",
                    "name": "Earth Scraper Kick",
                    "target": "L",
                    "startup": "i33~34",
                    "block": "-23",
                    "hit": "+28a",
                    "ch": "",
                    "crush": "js5~28",
                    "notes": "",
                }
            },
        ]
    }
    oki_index = mp.parse_okizeme_moves(oki_payload, names["okizeme_slug"])
    moves, _ = mp.parse_wavu_opponent_cargo(cargo_payload, names, okizeme_index=oki_index)
    by_id = {m["wavu_id"]: m for m in moves}
    assert by_id["Heihachi-f,n,d,df+3"]["video_url"] == "https://okizeme.gg/database/heihachi/f,n,d,df+3"
    assert by_id["Heihachi-f,n,d,DF+3"]["video_url"] == "https://okizeme.gg/database/heihachi/f,n,d,DF+3"


# ---------------------------------------------------------------------------
# 3. CLI prep Offline & --from-weakest + --out Verification
# ---------------------------------------------------------------------------


def test_cli_prep_demo_and_from_weakest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc = subprocess.run(
        [sys.executable, "cli.py", "prep", "--demo", "--limit", "5"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for heading in (
        "## 1. 아머기 (파워 크러시",
        "## 2. 히트 발동기",
        "## 3. 하단 기술",
        "## 4. 선자세 확정 딜캐 핵심 기술",
        "## 5. 상대 가드 이득 (+)",
    ):
        assert heading in proc.stdout
    assert "[영상 보기](https://okizeme.gg/database/heihachi/" in proc.stdout
    assert "[Wavu](https://wavu.wiki/t/Heihachi_movelist#Heihachi-qcf+2)" in proc.stdout

    # Populate a temporary DB with a clear weakest matchup (Leroy 0/3, Jun 1/3)
    db_file = tmp_path / "online.db"
    with closing(init_db(str(db_file))) as conn:
        for i in range(3):
            upsert_online_match(
                conn,
                {
                    "battle_id": f"leroy_{i}",
                    "fight_id": "3NJAAGe2fn68",
                    "played_at": f"2026-12-01T10:0{i}:00Z",
                    "p1_char": "Leo",
                    "p2_char": "Leroy",
                    "p2_fight_id": "OPP1",
                    "p2_name": "OppLeroy",
                    "p1_rounds": 1,
                    "p2_rounds": 3,
                    "result": "loss",
                    "p1_rating_before": 1500.0,
                    "p1_rating_delta": -10.0,
                    "p2_rating_before": 1500.0,
                },
            )
            upsert_online_match(
                conn,
                {
                    "battle_id": f"jun_{i}",
                    "fight_id": "3NJAAGe2fn68",
                    "played_at": f"2026-12-01T11:0{i}:00Z",
                    "p1_char": "Leo",
                    "p2_char": "Jun",
                    "p2_fight_id": "OPP2",
                    "p2_name": "OppJun",
                    "p1_rounds": 3 if i == 0 else 1,
                    "p2_rounds": 2 if i == 0 else 3,
                    "result": "win" if i == 0 else "loss",
                    "p1_rating_before": 1500.0,
                    "p1_rating_delta": 10.0 if i == 0 else -10.0,
                    "p2_rating_before": 1500.0,
                },
            )

    called_opps: list[str] = []

    def fake_fetch_opp(character: str, timeout: int = 15):
        called_opps.append(character)
        return cli._build_demo_prep_moves(character)

    monkeypatch.setattr(cli, "fetch_opponent_moves", fake_fetch_opp)
    out_md = tmp_path / "prep_report.md"
    msg = cli.run_prep(
        from_weakest=True,
        fight_id="3NJA-AGe2-fn68",
        char_filter="Leo",
        min_games=3,
        top_n=2,
        db_path=str(db_file),
        limit=4,
        out_path=str(out_md),
    )
    assert called_opps == ["Leroy", "Jun"]
    assert "Leroy, Jun" in msg
    saved_text = out_md.read_text(encoding="utf-8")
    assert "레오(Leo) vs Leroy 실전 파훼표" in saved_text
    assert "레오(Leo) vs Jun 실전 파훼표" in saved_text
    assert "---" in saved_text
