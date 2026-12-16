"""Phase 4-C tests: Leo ws+1+2, frame notation explanations, SS/SW priority inference, evasion DB & UI API."""

from __future__ import annotations

from contextlib import closing, contextmanager
import http.client
import json
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.request

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import cli  # noqa: E402
from analyzer.core_engine import detect_missed_punishes  # noqa: E402
from analyzer.matchup_prep import (  # noqa: E402
    CHAR_DEFAULT_SIDESTEP,
    _recommend_leo_punishes,
    build_matchup_prep,
    explain_frame_notation,
    format_user_evasion_hint,
    infer_sidestep_info,
    parse_okizeme_moves,
    parse_wavu_opponent_cargo,
    resolve_character_names,
)
from db.database import (  # noqa: E402
    ALLOWED_EVASION_TAGS,
    delete_evasion_note,
    get_evasion_notes,
    init_db,
    upsert_evasion_note,
)
from parser.move_classifier import build_moves_map, load_moves  # noqa: E402
from ui.server import create_server  # noqa: E402


@contextmanager
def running_ui_server(**kwargs):
    server = create_server(host="127.0.0.1", port=0, **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield host, port, server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _get_json(host: str, port: int, path: str) -> tuple[int, dict]:
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _post_json(host: str, port: int, path: str, body: dict) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        f"http://{host}:{port}{path}",
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _raw_get(host: str, port: int, raw_path: str) -> tuple[int, str, bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request("GET", raw_path)
        resp = conn.getresponse()
        return resp.status, resp.getheader("Content-Type", ""), resp.read()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. Leo ws+1+2 (13F WS Punisher) & Crouch Punish Separation
# ---------------------------------------------------------------------------


def test_leo_ws12_synced_schema_and_crouch_punish_windows() -> None:
    moves = load_moves()
    assert len(moves) == 25
    by_cmd = {m["command"]: m for m in moves}

    db24 = by_cmd["db+2,4"]
    assert db24["move_id"] == 125
    assert db24["wavu_id"] == "Leo-db+2,4"
    assert db24["name"] == "배참권용각"
    assert db24["startup"] == 16
    assert db24["stance"] == "standing"
    assert db24["can_punish"] is True
    assert db24["first_hit_level"] == "mid"
    assert db24["hit_level"] == "high"
    assert db24["max_reach"] == pytest.approx(2.7)
    assert db24["on_block"] == -9
    assert db24["on_hit"] == 12
    assert db24["damage"] == 40
    assert db24["tracks_cw"] is False
    assert db24["tracks_ccw"] is False

    ws12 = by_cmd["ws+1+2"]
    assert ws12["move_id"] == 124
    assert ws12["wavu_id"] == "Leo-ws1+2"
    assert ws12["name"] == "늑고고"
    assert ws12["startup"] == 13
    assert ws12["stance"] == "ws"
    assert ws12["can_punish"] is True
    assert ws12["first_hit_level"] == "mid"
    assert ws12["hit_level"] == "mid"
    assert ws12["max_reach"] == pytest.approx(2.15)
    assert ws12["on_block"] == -14
    assert ws12["on_hit"] == 22
    assert ws12["on_hit_raw"] == "+22g"
    assert ws12["damage"] == 25
    assert ws12["tracks_cw"] is False
    assert ws12["tracks_ccw"] is False

    moves_map = build_moves_map(moves)
    events = [
        {
            "match_id": "m_ws11",
            "start_frame": 100,
            "guard_stance": "crouching",
            "opp_last_block_adv": -11,
            "p1_move_id": None,
            "distance": 1.5,
        },
        {
            "match_id": "m_ws13",
            "start_frame": 200,
            "guard_stance": "crouching",
            "opp_last_block_adv": -13,
            "p1_move_id": None,
            "distance": 1.5,
        },
        {
            "match_id": "m_ws15",
            "start_frame": 300,
            "guard_stance": "crouching",
            "opp_last_block_adv": -15,
            "p1_move_id": None,
            "distance": 1.5,
        },
    ]

    missed = detect_missed_punishes(events, moves_map)
    assert [m["recommended_moves"] for m in missed] == [
        ["ws+4,1+2"],
        ["ws+4,1+2", "ws+1+2"],
        ["ws+4,1+2", "ws+1+2", "ws+2"],
    ]

    # matchup_prep orders highest reward/startup WS punishers first
    prep_11 = [m["command"] for m in _recommend_leo_punishes(-11, moves, guard_stance="crouching")]
    prep_13 = [m["command"] for m in _recommend_leo_punishes(-13, moves, guard_stance="crouching")]
    prep_15 = [m["command"] for m in _recommend_leo_punishes(-15, moves, guard_stance="crouching")]
    assert prep_11 == ["ws+4,1+2"]
    assert prep_13 == ["ws+1+2", "ws+4,1+2"]
    assert prep_15 == ["ws+2", "ws+1+2", "ws+4,1+2"]


# ---------------------------------------------------------------------------
# 2. Frame Notation Korean Explanation
# ---------------------------------------------------------------------------


def test_explain_frame_notation_variants() -> None:
    assert "g: 가드 가능" in explain_frame_notation("+11g", is_block=True)
    assert "상대 +11F 유리" in explain_frame_notation("+11g", is_block=True)

    a_hint = explain_frame_notation("+31a (+10)", is_block=False)
    assert "공중 띄우기/날림(a)" in a_hint
    assert "괄호 +10" in a_hint
    assert "실질 이득" in a_hint

    d_hint = explain_frame_notation("+0d", is_block=False)
    assert "바닥 다운(d)" in d_hint
    assert "기상 심리" in d_hint

    c_hint = explain_frame_notation("+8c", is_block=False)
    assert "강제 앉힘(c)" in c_hint
    assert "+8F" in c_hint

    blk_punish = explain_frame_notation("-13", is_block=True)
    assert "-13F" in blk_punish
    assert "13F 이하 확정 딜캐" in blk_punish


# ---------------------------------------------------------------------------
# 3. SS / SW Priority Auto-Parsing & Provenance
# ---------------------------------------------------------------------------


def test_infer_sidestep_info_strict_priority_cascade() -> None:
    # Check major roster characters exist in CHAR_DEFAULT_SIDESTEP
    for slug in ("heihachi", "leroy", "armor-king", "jun", "jin", "kazuya", "clive"):
        assert slug in CHAR_DEFAULT_SIDESTEP

    # 1) Homing always wins over notes / tracking
    homing = infer_sidestep_info(
        {"is_homing": True, "notes": "Weak to SWR", "tracks_cw": False},
        "heihachi",
    )
    assert homing["sidestep_source"] == "homing"
    assert homing["sidestep_hint"] == "횡 불가 · Wavu(호밍)"
    assert homing["evasion_tags"] == ["TRACKS_BOTH"]

    # 2) Wavu notes distinguishing SS vs SW beats tracksLeft/Right
    swr = infer_sidestep_info(
        {"is_homing": False, "notes": "Weak to SWR; Interrupt with i7", "tracks_cw": False},
        "heihachi",
    )
    assert swr["sidestep_source"] == "wavu_notes"
    assert swr["sidestep_hint"] == "반시계 횡보(SWR) · Wavu"
    assert swr["evasion_tags"] == ["SWR"]

    ssl = infer_sidestep_info(
        {"is_homing": False, "notes": "Whiffs vs SSL from 1st block"},
        "armor-king",
    )
    assert ssl["sidestep_source"] == "wavu_notes"
    assert ssl["sidestep_hint"] == "시계 횡신(SSL) · Wavu"
    assert ssl["evasion_tags"] == ["SSL"]

    both_ss_note = infer_sidestep_info(
        {"is_homing": False, "notes": "Weak to SSR; Whiffs vs SSL"},
        "heihachi",
    )
    assert both_ss_note["sidestep_source"] == "wavu_notes"
    assert both_ss_note["sidestep_hint"] == "양방향 횡신 · Wavu"

    # 3) Wavu numeric tracksLeft (CCW/SSR) / tracksRight (CW/SSL)
    track_cw_only = infer_sidestep_info(
        {"is_homing": False, "notes": "", "tracks_cw": True, "tracks_ccw": False},
        "heihachi",
    )
    assert track_cw_only["sidestep_source"] == "wavu_tracking"
    assert track_cw_only["sidestep_hint"] == "반시계(SSR) · Wavu"
    assert track_cw_only["evasion_tags"] == ["SSR"]

    track_ccw_only = infer_sidestep_info(
        {"is_homing": False, "notes": "", "tracks_cw": False, "tracks_ccw": True},
        "kazuya",
    )
    assert track_ccw_only["sidestep_source"] == "wavu_tracking"
    assert track_ccw_only["sidestep_hint"] == "시계(SSL) · Wavu"
    assert track_ccw_only["evasion_tags"] == ["SSL"]

    track_both = infer_sidestep_info(
        {"is_homing": False, "notes": "", "tracks_cw": True, "tracks_ccw": True},
        "heihachi",
    )
    assert track_both["sidestep_source"] == "wavu_tracking"
    assert track_both["sidestep_hint"] == "양쪽 추적 · Wavu"
    assert track_both["evasion_tags"] == ["TRACKS_BOTH"]

    track_linear = infer_sidestep_info(
        {"is_homing": False, "notes": "", "tracks_cw": False, "tracks_ccw": False},
        "heihachi",
    )
    assert track_linear["sidestep_source"] == "wavu_tracking"
    assert track_linear["sidestep_hint"] == "양방향 횡신 · Wavu"
    assert track_linear["evasion_tags"] == ["BOTH_SS"]

    # 4) Character default fallback explicitly labeled as unverified
    char_def = infer_sidestep_info(
        {"is_homing": False, "notes": "", "tracks_cw": None, "tracks_ccw": None},
        "heihachi",
    )
    assert char_def["sidestep_source"] == "char_default"
    assert char_def["sidestep_hint"] == "반시계(SSR) · 미확인"
    assert char_def["evasion_tags"] == []

    char_def_cw = infer_sidestep_info(
        {"is_homing": False, "notes": "", "tracks_cw": None, "tracks_ccw": None},
        "kazuya",
    )
    assert char_def_cw["sidestep_source"] == "char_default"
    assert char_def_cw["sidestep_hint"] == "시계(SSL) · 미확인"

    char_def_both = infer_sidestep_info(
        {"is_homing": False, "notes": "", "tracks_cw": None, "tracks_ccw": None},
        "leroy",
    )
    assert char_def_both["sidestep_source"] == "char_default"
    assert char_def_both["sidestep_hint"] == "양쪽(기술별 상이) · 미확인"
    assert len(CHAR_DEFAULT_SIDESTEP) == 40
    assert CHAR_DEFAULT_SIDESTEP["leroy"][0] == "both"
    assert CHAR_DEFAULT_SIDESTEP["armor-king"][0] == "ccw"
    assert CHAR_DEFAULT_SIDESTEP["jun"][0] == "ccw"

    # 5) Unknown character
    unk = infer_sidestep_info(
        {"is_homing": False, "notes": "", "tracks_cw": None, "tracks_ccw": None},
        "unknown-guest",
    )
    assert unk["sidestep_source"] == "unknown"
    assert unk["sidestep_hint"] == "미확인"


def test_parse_wavu_cargo_merges_tracking_notes_and_replaces_vague_advice() -> None:
    names = resolve_character_names("Heihachi")
    cargo = {
        "cargoquery": [
            {
                "title": {
                    "id": "Heihachi-f,n,d,df+3",
                    "input": "f,n,d,df+3",
                    "parent": "None",
                    "name": "Bone Splinter",
                    "target": "m",
                    "startup": "i27",
                    "block": "+11g",
                    "hit": "+31a (+10)",
                    "ch": "",
                    "crush": "",
                    "tracksLeft": "20",
                    "tracksRight": "4",
                    "notes": "Weak to SWR",
                }
            },
            {
                "title": {
                    "id": "Heihachi-df+1+2",
                    "input": "df+1+2",
                    "parent": "None",
                    "name": "Safe Armor",
                    "target": "m",
                    "startup": "i20",
                    "block": "-8",
                    "hit": "+20a",
                    "ch": "",
                    "crush": "pc7~18",
                    "tracksLeft": "22",
                    "tracksRight": "5",
                    "notes": "Power Crush",
                }
            },
        ]
    }
    oki_idx = parse_okizeme_moves([], names["okizeme_slug"])
    opp_moves, meta = parse_wavu_opponent_cargo(cargo, names, okizeme_index=oki_idx)

    assert "반시계 방향 (CCW/SSR" in meta["default_sidestep"]
    by_id = {m["wavu_id"]: m for m in opp_moves}
    assert by_id["Heihachi-f,n,d,df+3"]["sidestep_source"] == "wavu_notes"
    assert by_id["Heihachi-f,n,d,df+3"]["sidestep_hint"] == "반시계 횡보(SWR) · Wavu"
    assert "상대 +11F 유리" in by_id["Heihachi-f,n,d,df+3"]["block_hint"]
    assert "괄호 +10" in by_id["Heihachi-f,n,d,df+3"]["hit_hint"]

    assert by_id["Heihachi-df+1+2"]["tracks_cw"] is False
    assert by_id["Heihachi-df+1+2"]["tracks_ccw"] is True
    assert by_id["Heihachi-df+1+2"]["sidestep_source"] == "wavu_tracking"
    assert by_id["Heihachi-df+1+2"]["sidestep_hint"] == "시계(SSL) · Wavu"

    prep = build_matchup_prep("Heihachi", opp_moves, load_moves(), limit=5, meta=meta)
    plus_advice = prep["categories"]["plus_on_block"][0]["counter_action"]
    pc_advice = prep["categories"]["power_crush"][0]["counter_action"]
    assert "반시계 횡보(SWR) · Wavu" in plus_advice
    assert "횡신 대응" not in plus_advice
    assert "— —" not in plus_advice
    assert "시계(SSL) · Wavu" in pc_advice
    assert "— —" not in pc_advice


# ---------------------------------------------------------------------------
# 4. SQLite move_evasion_notes CRUD & Web API Overlay / Reset
# ---------------------------------------------------------------------------


def test_sqlite_evasion_notes_crud_and_validation(tmp_path: Path) -> None:
    db_file = tmp_path / "evasion.db"
    with closing(init_db(str(db_file))) as conn:
        assert "TRACKS_BOTH" in ALLOWED_EVASION_TAGS
        saved = upsert_evasion_note(
            conn,
            "Heihachi",
            "Heihachi-f,n,d,df+3",
            ["swr"],
            "-2F에서 SWR 회피, SS는 피격",
        )
        assert saved["char_slug"] == "heihachi"
        assert saved["tags"] == ["SWR"]
        assert saved["note"] == "-2F에서 SWR 회피, SS는 피격"

        fetched = get_evasion_notes(conn, "heihachi")
        assert "Heihachi-f,n,d,df+3" in fetched
        assert fetched["Heihachi-f,n,d,df+3"]["tags"] == ["SWR"]

        # Upsert updates existing unique (char_slug, move_key)
        updated = upsert_evasion_note(
            conn,
            "heihachi",
            "Heihachi-f,n,d,df+3",
            ["SSR", "SWR"],
            "수정 메모",
        )
        assert updated["tags"] == ["SSR", "SWR"]
        assert len(get_evasion_notes(conn, "heihachi")) == 1

        with pytest.raises(ValueError):
            upsert_evasion_note(conn, "heihachi", "Heihachi-f+4", ["BAD_TAG"], "")

        assert delete_evasion_note(conn, "heihachi", "Heihachi-f,n,d,df+3") is True
        assert delete_evasion_note(conn, "heihachi", "Heihachi-f,n,d,df+3") is False
        assert get_evasion_notes(conn, "heihachi") == {}


def test_api_evasion_tag_save_prep_overlay_cache_and_reset(tmp_path: Path) -> None:
    db_path = tmp_path / "ui_evasion.db"
    calls = {"opp": 0}

    def fake_fetch_opp(character: str, timeout: int = 15):
        calls["opp"] += 1
        return cli._build_demo_prep_moves(character)

    with running_ui_server(
        db_path=str(db_path),
        fetch_opponent_fn=fake_fetch_opp,
    ) as (host, port, _):
        # 1) HTML serves legend drawer (3 sections) and single-badge sidestep editor controls
        st_html, _, raw_html = _raw_get(host, port, "/")
        assert st_html == 200
        html_text = raw_html.decode("utf-8")
        for token in (
            "legendToggleBtn",
            "표기법 레전드 (?)",
            "notationLegendPanel",
            "1) 방향 · 버튼 · 자세",
            "2) 프레임 기호",
            "3) 횡신(SS) · 횡보(SW) 방향",
            "시계(CW / SSL·SWL)",
            "반시계(CCW / SSR·SWR)",
            "detailSidestepBadge",
            "detailSidestepNote",
            "evasionTagEditor",
            "SSL 시계횡신",
            "SWL 시계횡보",
            "SSR 반시계횡신",
            "SWR 반시계횡보",
            "양쪽 추적(횡 불가)",
            "saveEvasionTagBtn",
            "resetEvasionTagBtn",
        ):
            assert token in html_text

        st_js, _, raw_js = _raw_get(host, port, "/static/app.js")
        assert st_js == 200
        js_text = raw_js.decode("utf-8")
        assert (
            "Wavu에 이 기술의 횡신 데이터가 없어 캐릭터 기본 약점을 표시합니다. 연습 모드에서 확인 후 우측에서 직접 기록할 수 있습니다."
            in js_text
        )
        assert "${ssMeta.label}:" not in js_text

        # 2) Initial GET /api/prep triggers 1 fetch and populates cache
        st1, prep1 = _get_json(host, port, "/api/prep?opp=Heihachi&limit=5")
        assert st1 == 200
        assert calls["opp"] == 1
        plus_row1 = prep1["categories"]["plus_on_block"][0]
        target_key = plus_row1["move_key"]
        orig_source = plus_row1["sidestep_source"]
        assert orig_source != "verified_user"
        assert plus_row1["block_hint"]
        assert "default_sidestep" in prep1["meta"]

        # 3) Invalid tag returns HTTP 400
        st_bad, err_bad = _post_json(
            host,
            port,
            "/api/evasion-tag",
            {
                "char_slug": "heihachi",
                "move_key": target_key,
                "tags": ["NOT_A_TAG"],
                "note": "bad",
            },
        )
        assert st_bad == 400
        assert err_bad["ok"] is False

        # Verify format_user_evasion_hint separates memo cleanly
        assert format_user_evasion_hint(["SSR", "SSL"]) == "반시계(SSR)/시계(SSL) · 내 실측"
        assert format_user_evasion_hint(["TRACKS_BOTH"], "메모") == "양쪽 추적 · 내 실측"

        # 4) Valid save persists to SQLite and overrides cached /api/prep WITHOUT re-fetching upstream
        st_save, save_resp = _post_json(
            host,
            port,
            "/api/evasion-tag",
            {
                "char_slug": "heihachi",
                "move_key": target_key,
                "tags": ["SWR"],
                "note": "SS는 걸림, SWR로 회피",
            },
        )
        assert st_save == 200
        assert save_resp["ok"] is True
        assert save_resp["deleted"] is False
        assert save_resp["sidestep_source"] == "verified_user"
        assert save_resp["sidestep_hint"] == "반시계 횡보(SWR) · 내 실측"
        assert format_user_evasion_hint(["SWR"], "SS는 걸림, SWR로 회피") == save_resp["sidestep_hint"]

        st2, prep2 = _get_json(host, port, "/api/prep?opp=Heihachi&limit=5")
        assert st2 == 200
        assert prep2["cached"] is True
        assert calls["opp"] == 1  # TTL cache intact!
        plus_row2 = [r for r in prep2["categories"]["plus_on_block"] if r["move_key"] == target_key][0]
        assert plus_row2["sidestep_source"] == "verified_user"
        assert plus_row2["evasion_tags"] == ["SWR"]
        assert plus_row2["evasion_note"] == "SS는 걸림, SWR로 회피"
        assert plus_row2["sidestep_hint"] == "반시계 횡보(SWR) · 내 실측"

        # 5) Empty tags + note deletes DB row and reverts /api/prep back to auto-inference
        st_rst, rst_resp = _post_json(
            host,
            port,
            "/api/evasion-tag",
            {
                "char_slug": "heihachi",
                "move_key": target_key,
                "tags": [],
                "note": "",
            },
        )
        assert st_rst == 200
        assert rst_resp["ok"] is True
        assert rst_resp["deleted"] is True
        assert rst_resp["sidestep_source"] == orig_source

        st3, prep3 = _get_json(host, port, "/api/prep?opp=Heihachi&limit=5")
        assert st3 == 200
        assert prep3["cached"] is True
        assert calls["opp"] == 1
        plus_row3 = [r for r in prep3["categories"]["plus_on_block"] if r["move_key"] == target_key][0]
        assert plus_row3["sidestep_source"] == orig_source
        assert plus_row3["evasion_note"] == ""

        # 6) /api/leo-cheatsheet reflects 25 moves including ws+1+2 and db+2,4
        st_cs, cs = _get_json(host, port, "/api/leo-cheatsheet")
        assert st_cs == 200
        assert cs["total_moves"] == 25
        assert "ws+1+2" in [m["command"] for m in cs["ws_punishers"]]
        assert "db+2,4" in [m["command"] for m in cs["standing_punishers"]]
