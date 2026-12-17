"""Phase 4-D tests: usage_profiler, custom move_id mapping DB/API, db+2,4 flag fix, and UI filters."""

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

from analyzer.report_generator import generate_match_report  # noqa: E402
from analyzer.usage_profiler import analyze_move_usage  # noqa: E402
from db.database import (  # noqa: E402
    delete_custom_move_mapping,
    get_custom_move_mappings,
    init_db,
    insert_match,
    insert_raw_frame,
    insert_turn_event,
    upsert_custom_move_mapping,
)
from parser.move_classifier import build_moves_map, load_moves  # noqa: E402
from parser.turn_extractor import (  # noqa: E402
    FLAG_ATTACK,
    FLAG_GUARD,
    FLAG_HITSTUN,
    FLAG_NONE,
)
from scripts.sync_frame_data import parse_wavu_cargo_json  # noqa: E402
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
# 1. db+2,4 is_evasive_or_parry Audit & Fix Verification
# ---------------------------------------------------------------------------


def test_db24_is_evasive_or_parry_false_and_string_crush_handling() -> None:
    moves = load_moves()
    by_cmd = {m["command"]: m for m in moves}

    assert by_cmd["db+2,4"]["is_evasive"] is False
    assert by_cmd["db+2,4"]["is_evasive_or_parry"] is False
    assert by_cmd["uf+4"]["is_evasive_or_parry"] is True
    assert by_cmd["b+1+3"]["is_evasive_or_parry"] is True

    # 2nd-hit jump status ("js12~") on string extension must not flag 1st-hit startup as evasive/parry
    cargo = {
        "cargoquery": [
            {
                "title": {
                    "id": "Leo-db+2",
                    "input": "db+2",
                    "parent": None,
                    "target": "m",
                    "startup": "i16~17",
                    "block": "-9~-8",
                    "hit": "+5",
                    "ch": None,
                    "crush": None,
                    "notes": "",
                    "damage": "16",
                }
            },
            {
                "title": {
                    "id": "Leo-db+2,4",
                    "input": ",4",
                    "parent": "Leo-db+2",
                    "target": ",h",
                    "startup": "i24~26",
                    "block": "-9~-7",
                    "hit": "+12a (+3)",
                    "ch": None,
                    "crush": "js12~",
                    "notes": "Heat Engager",
                    "damage": ",24",
                }
            },
            {
                "title": {
                    "id": "Leo-uf+4",
                    "input": "uf+4",
                    "parent": None,
                    "target": "m",
                    "startup": "i15~16",
                    "block": "-13~-12",
                    "hit": "+33a (+23)",
                    "ch": None,
                    "crush": "js9~",
                    "notes": "",
                    "damage": "13",
                }
            },
        ]
    }
    parsed = parse_wavu_cargo_json(cargo)
    assert parsed["db+2,4"]["is_evasive_or_parry"] is False
    assert parsed["uf+4"]["is_evasive_or_parry"] is True


# ---------------------------------------------------------------------------
# 2. analyze_move_usage Engine Tests
# ---------------------------------------------------------------------------


def test_analyze_move_usage_dedup_hitstop_turns_unknown_and_opponent_filter() -> None:
    leo_moves = load_moves()
    matches_meta = {"m_jin": "Jin", "m_hei": "Heihachi"}

    raw_frames = [
        # m_jin round 1: db+2,4 (125) x2 (with duplicate frame + hitstop), unknown 901 x1, guard residual ignored
        {"match_id": "m_jin", "round_number": 1, "frame_number": 10, "p1_move_id": 125, "p1_state_flags": FLAG_ATTACK, "p1_rem_recovery": 12, "p2_rem_recovery": 15, "p1_hp": 180, "p2_hp": 140},
        {"match_id": "m_jin", "round_number": 1, "frame_number": 10, "p1_move_id": 125, "p1_state_flags": FLAG_ATTACK, "p1_rem_recovery": 12, "p2_rem_recovery": 15, "p1_hp": 180, "p2_hp": 140},  # dup frame
        {"match_id": "m_jin", "round_number": 1, "frame_number": 11, "p1_move_id": 125, "p1_state_flags": FLAG_ATTACK, "p1_rem_recovery": 12, "p2_rem_recovery": 15, "p1_hp": 180, "p2_hp": 140},  # hitstop freeze
        {"match_id": "m_jin", "round_number": 1, "frame_number": 12, "p1_move_id": 125, "p1_state_flags": FLAG_ATTACK, "p1_rem_recovery": 11, "p2_rem_recovery": 14, "p1_hp": 180, "p2_hp": 140},  # continuation
        {"match_id": "m_jin", "round_number": 1, "frame_number": 15, "p1_move_id": 0, "p1_state_flags": FLAG_NONE},
        # Guard frame still carrying old move_id without FLAG_ATTACK -> excluded & resets active move
        {"match_id": "m_jin", "round_number": 1, "frame_number": 20, "p1_move_id": 125, "p1_state_flags": FLAG_GUARD},
        {"match_id": "m_jin", "round_number": 1, "frame_number": 30, "p1_move_id": 125, "p1_state_flags": FLAG_ATTACK},  # 2nd activation
        {"match_id": "m_jin", "round_number": 1, "frame_number": 50, "p1_move_id": 0, "p1_state_flags": FLAG_NONE},
        {"match_id": "m_jin", "round_number": 1, "frame_number": 55, "p1_move_id": 901, "p1_state_flags": FLAG_ATTACK},  # unknown 901 #1
        # m_jin round 2: ws+1+2 (124) x1 + unknown 901 #2 (residual hitstun after should not double count)
        {"match_id": "m_jin", "round_number": 2, "frame_number": 10, "p1_move_id": 124, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m_jin", "round_number": 2, "frame_number": 25, "p1_move_id": 901, "p1_state_flags": FLAG_HITSTUN},  # non-attack state excluded
        {"match_id": "m_jin", "round_number": 2, "frame_number": 40, "p1_move_id": 901, "p1_state_flags": FLAG_ATTACK},  # unknown 901 #2
        # m_hei round 1: ws+1+2 (124) x1, unknown 902 x1
        {"match_id": "m_hei", "round_number": 1, "frame_number": 12, "p1_move_id": 124, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m_hei", "round_number": 1, "frame_number": 30, "p1_move_id": 0, "p1_state_flags": FLAG_NONE},
        {"match_id": "m_hei", "round_number": 1, "frame_number": 45, "p1_move_id": 902, "p1_state_flags": FLAG_ATTACK},
    ]

    turns = [
        {"match_id": "m_jin", "my_move_id": 125, "outcome": "hit", "net_damage": 40, "frame_adv": 5},
        {"match_id": "m_jin", "my_move_id": 125, "outcome": "blocked_safe", "net_damage": 0, "frame_adv": -9},
        {"match_id": "m_jin", "my_move_id": 901, "outcome": "whiffed", "net_damage": 0, "frame_adv": 0},
        {"match_id": "m_jin", "my_move_id": 901, "outcome": "punished", "net_damage": -30, "frame_adv": -3},
        {"match_id": "m_jin", "my_move_id": 124, "outcome": "hit", "net_damage": 25, "frame_adv": 4},
        {"match_id": "m_hei", "my_move_id": 124, "outcome": "counter", "net_damage": 35, "frame_adv": 2},
        {"match_id": "m_hei", "my_move_id": 902, "outcome": "blocked_plus", "net_damage": 4, "frame_adv": 3},
    ]

    usage = analyze_move_usage(
        raw_frames,
        turns,
        leo_moves,
        matches_meta=matches_meta,
    )
    assert usage["total_activations"] == 7
    assert usage["known_activation_count"] == 4
    assert usage["unknown_activation_count"] == 3
    assert usage["available_opponents"] == ["Heihachi", "Jin"]

    known_by_id = {m["move_id"]: m for m in usage["known_moves"]}
    assert known_by_id[125]["command"] == "db+2,4"
    assert known_by_id[125]["count"] == 2
    assert known_by_id[125]["share_pct"] == pytest.approx(28.57)
    assert known_by_id[125]["hit_count"] == 1
    assert known_by_id[125]["block_count"] == 1
    assert known_by_id[125]["avg_net_damage"] == pytest.approx(20.0)
    assert known_by_id[125]["in_advantage_count"] == 1
    assert known_by_id[125]["in_disadvantage_count"] == 1

    assert known_by_id[124]["command"] == "ws+1+2"
    assert known_by_id[124]["count"] == 2
    assert known_by_id[124]["hit_count"] == 2
    assert known_by_id[124]["avg_net_damage"] == pytest.approx(30.0)
    assert known_by_id[124]["in_advantage_count"] == 2

    unk_by_id = {u["move_id"]: u for u in usage["unknown_moves"]}
    assert [u["move_id"] for u in usage["unknown_moves"]] == [901, 902]
    assert unk_by_id[901]["count"] == 2
    assert unk_by_id[901]["match_ids"] == ["m_jin"]
    assert [s["frame"] for s in unk_by_id[901]["sample_frames"]] == [55, 40]
    assert unk_by_id[901]["whiff_count"] == 1
    assert unk_by_id[901]["punished_count"] == 1
    assert unk_by_id[902]["count"] == 1
    assert unk_by_id[902]["match_ids"] == ["m_hei"]

    by_opp = {entry["opponent"]: entry for entry in usage["by_opponent"]}
    assert set(by_opp.keys()) == {"Jin", "Heihachi"}
    assert by_opp["Jin"]["total_activations"] == 5

    # Opponent filter limits both known and unknown counts to Heihachi only
    hei_usage = analyze_move_usage(
        raw_frames,
        turns,
        leo_moves,
        opponent_filter="Heihachi",
        matches_meta=matches_meta,
    )
    assert hei_usage["total_activations"] == 2
    assert [m["move_id"] for m in hei_usage["known_moves"]] == [124]
    assert [u["move_id"] for u in hei_usage["unknown_moves"]] == [902]

    # Custom mapping promotes 901 into known_moves
    mapped_usage = analyze_move_usage(
        raw_frames,
        turns,
        leo_moves,
        custom_mappings={901: {"move_id": 901, "command": "b+4,1+2", "name": "가칭"}},
        matches_meta=matches_meta,
    )
    mapped_known = {m["move_id"]: m for m in mapped_usage["known_moves"]}
    assert 901 in mapped_known
    assert mapped_known[901]["mapping_source"] == "custom"
    assert mapped_known[901]["command"] == "b+4,1+2"
    assert [u["move_id"] for u in mapped_usage["unknown_moves"]] == [902]


# ---------------------------------------------------------------------------
# 3. SQLite custom_move_mappings CRUD & Report Section 6
# ---------------------------------------------------------------------------


def test_custom_move_mappings_sqlite_crud(tmp_path: Path) -> None:
    db_file = tmp_path / "custom_mappings.db"
    with closing(init_db(str(db_file))) as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "custom_move_mappings" in tables

        assert get_custom_move_mappings(conn) == {}

        saved = upsert_custom_move_mapping(
            conn, 901, "b+4,1+2", name="가칭", note="연습모드 확인"
        )
        assert saved["move_id"] == 901
        assert saved["command"] == "b+4,1+2"
        assert saved["name"] == "가칭"
        assert saved["note"] == "연습모드 확인"

        fetched = get_custom_move_mappings(conn)
        assert fetched[901]["command"] == "b+4,1+2"

        updated = upsert_custom_move_mapping(conn, 901, "b+4,1+2!", name="수정가칭")
        assert updated["command"] == "b+4,1+2!"
        assert get_custom_move_mappings(conn)[901]["name"] == "수정가칭"

        with pytest.raises(ValueError):
            upsert_custom_move_mapping(conn, 0, "1,2")
        with pytest.raises(ValueError):
            upsert_custom_move_mapping(conn, True, "1,2")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            upsert_custom_move_mapping(conn, 902, "   ")

        assert delete_custom_move_mapping(conn, 901) is True
        assert delete_custom_move_mapping(conn, 901) is False
        assert get_custom_move_mappings(conn) == {}


def test_generate_match_report_includes_usage_and_unknown_section() -> None:
    moves_map = build_moves_map(load_moves())
    raw_frames = [
        {"match_id": "m1", "game_frame_count": 10, "p1_move_id": 125, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "game_frame_count": 30, "p1_move_id": 901, "p1_state_flags": FLAG_ATTACK},
    ]
    events = [
        {
            "match_id": "m1",
            "start_frame": 10,
            "frame_adv": 3,
            "distance": 1.6,
            "p1_move_id": 125,
            "p1_action_type": "attack",
            "p1_step_dir": "none",
            "opp_step_dir": "none",
            "outcome": "hit",
            "net_damage": 40,
            "opp_last_block_adv": None,
        },
        {
            "match_id": "m1",
            "start_frame": 30,
            "frame_adv": 0,
            "distance": 1.6,
            "p1_move_id": 901,
            "p1_action_type": "attack",
            "p1_step_dir": "none",
            "opp_step_dir": "none",
            "outcome": "whiffed",
            "net_damage": 0,
            "opp_last_block_adv": None,
        },
    ]
    report = generate_match_report(
        events,
        moves_map,
        raw_frames=raw_frames,
        matches_meta={"m1": "Jin"},
    )
    assert "## 6. 기술 사용 빈도 TOP & 미등록 move_id" in report
    assert "`db+2,4`" in report
    assert "미등록 move_id 감지 목록" in report
    assert "`move_id=901`" in report


# ---------------------------------------------------------------------------
# 4. UI API Endpoints & Static Filter/Chart/Mapping Markup Tests
# ---------------------------------------------------------------------------


def test_ui_api_replay_move_usage_and_move_mapping_lifecycle(tmp_path: Path) -> None:
    db_path = tmp_path / "ui_usage.db"

    with running_ui_server(db_path=str(db_path)) as (host, port, _):
        # 1) HTML serves new filter pills, replay usage bar card, and mapping controls
        st_html, _, raw_html = _raw_get(host, port, "/")
        assert st_html == 200
        html_text = raw_html.decode("utf-8")
        for token in (
            "prepQuickFilterChips",
            "내 실측만",
            "확정 딜캐(-10↓)",
            "선자세",
            "기상(ws)",
            "확정 딜캐만",
            "replayMoveUsageCard",
            "replayOpponentFilter",
            "replayUnknownMovesCard",
            "replayCustomMappingsSection",
        ):
            assert token in html_text

        # 2) GET /api/replay, /api/replay-demo, /api/move-usage?demo=1 include usage & unknown move_ids without creating db_path
        st_rep, rep = _get_json(host, port, "/api/replay")
        assert st_rep == 200
        assert rep["is_demo"] is True
        assert rep["custom_mappings"] == []
        usage = rep["move_usage"]
        known_ids = {m["move_id"] for m in usage["known_moves"]}
        unknown_ids = {u["move_id"] for u in usage["unknown_moves"]}
        assert {124, 125}.issubset(known_ids)
        assert {901, 902}.issubset(unknown_ids)
        assert set(usage["available_opponents"]) == {"Heihachi", "Jin"}
        assert not db_path.exists()

        st_demo, rep_demo = _get_json(host, port, "/api/replay-demo")
        assert st_demo == 200
        assert rep_demo["move_usage"]["total_activations"] == usage["total_activations"]

        # Opponent filter works on /api/move-usage?demo=1
        st_jin, mu_jin = _get_json(host, port, "/api/move-usage?demo=1&opponent=Jin")
        assert st_jin == 200
        assert mu_jin["opponent_filter"] == "Jin"
        assert {u["move_id"] for u in mu_jin["move_usage"]["unknown_moves"]} == {901}

        st_hei, mu_hei = _get_json(host, port, "/api/move-usage?demo=1&opponent=Heihachi")
        assert st_hei == 200
        assert {u["move_id"] for u in mu_hei["move_usage"]["unknown_moves"]} == {901, 902}

        # 3) Invalid POST /api/move-mapping returns 400
        st_bad, err_bad = _post_json(
            host,
            port,
            "/api/move-mapping",
            {"move_id": 0, "command": "b+4,1+2"},
        )
        assert st_bad == 400
        assert err_bad["ok"] is False

        # 4) Valid POST /api/move-mapping persists to SQLite and promotes 901 to known_moves
        st_save, save_resp = _post_json(
            host,
            port,
            "/api/move-mapping",
            {"move_id": 901, "command": "b+4,1+2", "name": "가칭", "note": "실전 테스트"},
        )
        assert st_save == 200
        assert save_resp["ok"] is True
        assert save_resp["deleted"] is False
        assert db_path.exists()
        assert save_resp["mapping"]["command"] == "b+4,1+2"

        st_after, after_usage = _get_json(host, port, "/api/move-usage?demo=1")
        assert st_after == 200
        known_after = {m["move_id"]: m for m in after_usage["move_usage"]["known_moves"]}
        unknown_after = {u["move_id"] for u in after_usage["move_usage"]["unknown_moves"]}
        assert 901 in known_after
        assert known_after[901]["mapping_source"] == "custom"
        assert known_after[901]["command"] == "b+4,1+2"
        assert 901 not in unknown_after
        assert [c["move_id"] for c in after_usage["custom_mappings"]] == [901]

        # 5) Empty command deletes custom mapping and reverts 901 back to unknown_moves
        st_del, del_resp = _post_json(
            host,
            port,
            "/api/move-mapping",
            {"move_id": 901, "command": ""},
        )
        assert st_del == 200
        assert del_resp["ok"] is True
        assert del_resp["deleted"] is True

        st_rev, rev_resp = _get_json(host, port, "/api/replay")
        assert st_rev == 200
        assert 901 in {u["move_id"] for u in rev_resp["move_usage"]["unknown_moves"]}
        assert rev_resp["custom_mappings"] == []

        # 6) When real matches/raw_frames/turn_events exist in DB, GET /api/replay switches to is_demo=False
        with closing(init_db(str(db_path))) as conn:
            insert_match(
                conn,
                {
                    "match_id": "real_1",
                    "played_at": "2026-12-16T10:00:00Z",
                    "p1_char": "Leo",
                    "p2_char": "Bryan",
                    "match_type": "ranked",
                    "version_tag": "3.03.01",
                },
            )
            insert_raw_frame(
                conn,
                {
                    "match_id": "real_1",
                    "game_frame_count": 100,
                    "p1_move_id": 125,
                    "p2_move_id": None,
                    "p1_rem_recovery": 12,
                    "p2_rem_recovery": 0,
                    "p1_state_flags": FLAG_ATTACK,
                    "p2_state_flags": FLAG_NONE,
                    "p1_hp": 180,
                    "p2_hp": 140,
                    "distance": 1.8,
                },
            )
            insert_turn_event(
                conn,
                {
                    "match_id": "real_1",
                    "start_frame": 100,
                    "frame_adv": 0,
                    "distance": 1.8,
                    "p1_move_id": 125,
                    "p1_action_type": "attack",
                    "p1_step_dir": "none",
                    "opp_step_dir": "none",
                    "outcome": "hit",
                    "net_damage": 40,
                    "opp_last_block_adv": None,
                },
            )

        st_real, real_rep = _get_json(host, port, "/api/replay")
        assert st_real == 200
        assert real_rep["is_demo"] is False
        assert real_rep["move_usage"]["available_opponents"] == ["Bryan"]
        assert real_rep["move_usage"]["known_moves"][0]["move_id"] == 125
