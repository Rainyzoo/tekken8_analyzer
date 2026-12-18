"""Phase 5-E unit tests: P2 opponent analysis, character-scoped mappings, and string dedup."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import urllib.request

from analyzer.core_engine import detect_missed_punishes
from analyzer.report_generator import generate_match_report
from analyzer.usage_profiler import analyze_move_usage
from collector.memory_reader import FrameSnapshot
from collector.recorder import (
    ReplayRecorder,
    format_record_usage_summary,
    run_probe_loop,
)
from db.database import (
    delete_custom_move_mapping,
    get_custom_move_mappings,
    init_db,
    insert_match,
    insert_raw_frame,
    insert_turn_event,
    list_custom_move_mappings,
    upsert_custom_move_mapping,
)
from parser.move_classifier import (
    DEFAULT_MOVES_PATH,
    build_character_moves_map,
    build_moves_map,
    load_character_game_move_ids,
    load_character_moves,
    load_moves,
)
from parser.turn_extractor import (
    FLAG_ATTACK,
    FLAG_BLOCKSTUN,
    FLAG_CROUCH,
    FLAG_GUARD,
    FLAG_NONE,
    extract_turns,
)
from ui.server import create_server

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. Character Loaders, Shared 1st-Hit Priority, and String Deduplication
# ---------------------------------------------------------------------------


def test_character_loaders_and_jin_game_move_ids_template() -> None:
    leo_moves = load_character_moves("Leo")
    jin_moves = load_character_moves("Jin")
    assert len(leo_moves) == 25
    assert len(jin_moves) >= 100

    jin_gids_path = PROJECT_ROOT / "data" / "jin_game_move_ids.json"
    assert jin_gids_path.is_file()
    jin_payload = load_character_game_move_ids("Jin")
    assert jin_payload["character"] == "Jin"
    assert isinstance(jin_payload["mappings"], dict)


def test_shared_starter_mapping_and_string_dedup_in_usage_profiler() -> None:
    leo_moves = load_moves(DEFAULT_MOVES_PATH)
    leo_gids_payload = {
        "character": "Leo",
        "patch": "3.03.06",
        "mappings": {
            "1,2": {"move_ids": [1570, 1577], "primary_move_id": 1577},
            "1,4": {"move_ids": [1570, 1587], "primary_move_id": 1587},
        },
    }
    leo_map = build_moves_map(
        leo_moves,
        game_move_ids_path=None,
        game_move_ids_payload=leo_gids_payload,
    )

    # Primary final-hit IDs map cleanly to each string
    assert leo_map[1577]["command"] == "1,2"
    assert leo_map[1587]["command"] == "1,4"
    # Shared 1st-hit ID 1570 has no standalone "1" in leo_moves.json -> composite starter label
    assert leo_map[1570]["command"] == "1,2 / 1,4 (1타)"
    assert leo_map[1570]["is_shared_starter"] is True

    # For Jin (who HAS standalone "1" in jin_moves.json), shared 1st-hit maps to standalone "1"
    jin_moves = load_character_moves("Jin")
    jin_gids_payload = {
        "character": "Jin",
        "patch": "3.03.06",
        "mappings": {
            "1,2": {"move_ids": [3100, 3102], "primary_move_id": 3102},
            "1,3": {"move_ids": [3100, 3103], "primary_move_id": 3103},
        },
    }
    jin_map = build_moves_map(
        jin_moves,
        game_move_ids_path=None,
        game_move_ids_payload=jin_gids_payload,
    )
    assert jin_map[3100]["command"] == "1"
    assert not jin_map[3100].get("is_shared_starter", False)

    # String deduplication in analyze_move_usage:
    # 1) 1570 -> 1577 merges into 1x "1,2" (1577), NOT 1570 + 1577
    # 2) 1570 -> 1587 merges into 1x "1,4" (1587), NOT 1570 + 1587
    # 3) Standalone 1570 followed by idle counts as 1x "1,2 / 1,4 (1타)"
    raw_frames = [
        # Sequence 1: 1,2 (1570 -> 1577)
        {"match_id": "m1", "round_number": 1, "frame_number": 10, "p1_move_id": 1570, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 20, "p1_move_id": 1577, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 35, "p1_move_id": 32769, "p1_state_flags": FLAG_NONE},
        # Sequence 2: 1,4 (1570 -> 1587)
        {"match_id": "m1", "round_number": 1, "frame_number": 50, "p1_move_id": 1570, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 60, "p1_move_id": 1587, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 75, "p1_move_id": 32769, "p1_state_flags": FLAG_NONE},
        # Sequence 3: Standalone jab (1570 only)
        {"match_id": "m1", "round_number": 1, "frame_number": 90, "p1_move_id": 1570, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 105, "p1_move_id": 32769, "p1_state_flags": FLAG_NONE},
    ]

    usage = analyze_move_usage(
        raw_frames,
        [],
        leo_moves,
        matches_meta={"m1": "Jin"},
        game_move_ids_path=None,
        game_move_ids_payload=leo_gids_payload,
    )
    assert usage["total_activations"] == 3
    assert usage["unknown_moves"] == []
    by_id = {m["move_id"]: m for m in usage["known_moves"]}
    assert by_id[1577]["command"] == "1,2"
    assert by_id[1577]["count"] == 1
    assert by_id[1587]["command"] == "1,4"
    assert by_id[1587]["count"] == 1
    assert by_id[1570]["command"] == "1,2 / 1,4 (1타)"
    assert by_id[1570]["count"] == 1


# ---------------------------------------------------------------------------
# 2. Character-Scoped custom_move_mappings & Legacy SQLite Auto-Migration
# ---------------------------------------------------------------------------


def test_custom_move_mappings_character_isolation_and_legacy_db_migration(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "legacy_tekken8.db"

    # Build a legacy SQLite DB (pre-Phase 5-E schema: no character column, no p2_move_id on turn_events)
    legacy_conn = sqlite3.connect(str(db_file))
    legacy_conn.executescript(
        """
        CREATE TABLE custom_move_mappings (
            move_id INTEGER PRIMARY KEY,
            command TEXT NOT NULL,
            name TEXT DEFAULT '',
            note TEXT DEFAULT '',
            updated_at TEXT NOT NULL
        );
        INSERT INTO custom_move_mappings (move_id, command, name, note, updated_at)
        VALUES (901, 'b+4,1+2', '레오 커스텀', 'legacy row', '2026-12-01T00:00:00Z');

        CREATE TABLE turn_events (
            turn_id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id TEXT NOT NULL,
            start_frame INTEGER NOT NULL,
            frame_adv INTEGER,
            distance REAL,
            p1_move_id INTEGER,
            p1_action_type TEXT,
            guard_stance TEXT DEFAULT 'standing',
            p1_step_dir TEXT DEFAULT 'none',
            opp_step_dir TEXT DEFAULT 'none',
            outcome TEXT DEFAULT 'none',
            net_damage INTEGER DEFAULT 0,
            opp_last_block_adv INTEGER,
            action_context TEXT DEFAULT 'neutral',
            opp_recover_crouching INTEGER DEFAULT 0,
            inferred_intent TEXT,
            reasoning_verdict TEXT
        );
        """
    )
    legacy_conn.commit()
    legacy_conn.close()

    # Running init_db must seamlessly migrate both tables without errors or data loss
    with closing(init_db(str(db_file))) as conn:
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(custom_move_mappings)").fetchall()
        }
        assert {"id", "character", "move_id", "command", "name", "note", "updated_at"}.issubset(cols)

        turn_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(turn_events)").fetchall()
        }
        assert "p2_move_id" in turn_cols

        # Legacy row preserved under character='Leo'
        leo_maps = get_custom_move_mappings(conn, character="Leo")
        assert 901 in leo_maps
        assert leo_maps[901]["command"] == "b+4,1+2"
        assert leo_maps[901]["character"] == "Leo"

        # Save same move_id=901 for Jin without overwriting Leo's 901
        jin_saved = upsert_custom_move_mapping(
            conn, 901, "d+2", name="Scourge", note="Jin low", character="Jin"
        )
        assert jin_saved["character"] == "Jin"
        assert jin_saved["command"] == "d+2"

        leo_after = get_custom_move_mappings(conn, character="Leo")
        jin_after = get_custom_move_mappings(conn, character="Jin")
        assert leo_after[901]["command"] == "b+4,1+2"
        assert jin_after[901]["command"] == "d+2"

        all_rows = list_custom_move_mappings(conn)
        assert len(all_rows) == 2

        # Deleting Jin's 901 keeps Leo's 901 intact
        assert delete_custom_move_mapping(conn, 901, character="Jin") is True
        assert get_custom_move_mappings(conn, character="Jin") == {}
        assert get_custom_move_mappings(conn, character="Leo")[901]["command"] == "b+4,1+2"


# ---------------------------------------------------------------------------
# 3. P2 (Jin) Usage Analysis, Missed Punish Naming, and Markdown Report
# ---------------------------------------------------------------------------


def test_p2_jin_usage_and_missed_punishes_opponent_move_naming() -> None:
    leo_moves = load_moves(DEFAULT_MOVES_PATH)
    leo_map = build_moves_map(leo_moves)
    jin_moves = load_character_moves("Jin")
    jin_d2 = next(m for m in jin_moves if m["command"] == "d+2")
    jin_d2_id = int(jin_d2["move_id"])
    jin_map = build_character_moves_map("Jin")

    # Raw frames: Jin uses d+2 (-14F low -> crouching guard) and unmapped 8888; Leo fails to punish
    raw_frames = [
        {
            "match_id": "m_jin",
            "game_frame_count": 99,
            "p1_move_id": 0,
            "p2_move_id": jin_d2_id,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_GUARD | FLAG_CROUCH,
            "p2_state_flags": FLAG_ATTACK,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.65,
        },
        {
            "match_id": "m_jin",
            "game_frame_count": 100,
            "p1_move_id": 0,
            "p2_move_id": jin_d2_id,
            "p1_rem_recovery": 10,
            "p2_rem_recovery": 24,  # p1_adv = +14 -> opp_last_block_adv = -14
            "p1_state_flags": FLAG_GUARD | FLAG_BLOCKSTUN | FLAG_CROUCH,
            "p2_state_flags": FLAG_ATTACK,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.65,
        },
        {
            "match_id": "m_jin",
            "game_frame_count": 110,
            "p1_move_id": 0,
            "p2_move_id": 0,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 14,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_NONE,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.70,
        },
        {
            "match_id": "m_jin",
            "game_frame_count": 130,
            "p1_move_id": 0,
            "p2_move_id": 0,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_NONE,
            "p1_hp": 180,
            "p2_hp": 180,
            "distance": 1.75,
        },
        # Jin also uses an unknown move_id 8888 later
        {
            "match_id": "m_jin",
            "game_frame_count": 150,
            "p1_move_id": 102,
            "p2_move_id": 8888,
            "p1_rem_recovery": 12,
            "p2_rem_recovery": 14,
            "p1_state_flags": FLAG_ATTACK,
            "p2_state_flags": FLAG_ATTACK,
            "p1_hp": 180,
            "p2_hp": 167,
            "distance": 1.60,
        },
        {
            "match_id": "m_jin",
            "game_frame_count": 170,
            "p1_move_id": 0,
            "p2_move_id": 0,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 0,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_NONE,
            "p1_hp": 180,
            "p2_hp": 167,
            "distance": 1.80,
        },
    ]

    turns = extract_turns(raw_frames, leo_map)
    assert any(t.get("p2_move_id") == jin_d2_id and t.get("opp_last_block_adv") == -14 for t in turns)

    # 1) Opponent usage profiling
    usage = analyze_move_usage(
        raw_frames,
        turns,
        leo_map,
        matches_meta={"m_jin": "Jin"},
        opponent_char="Jin",
    )
    opp_usage = usage["opponent_usage"]
    assert opp_usage["character"] == "Jin"
    assert opp_usage["total_activations"] == 2
    opp_known_cmds = {m["command"] for m in opp_usage["known_moves"]}
    assert "d+2" in opp_known_cmds
    assert [u["move_id"] for u in opp_usage["unknown_moves"]] == [8888]

    # 2) Missed punishes attach Jin move name & Leo ws+1+2 punish recommendation
    misses = detect_missed_punishes(
        turns,
        leo_map,
        opponent_moves_map=jin_map,
        opponent_char="Jin",
    )
    assert len(misses) == 1
    miss = misses[0]
    assert miss["opponent_move_command"] == "d+2"
    assert miss["opponent_move_label"] == "Jin d+2 (-14F)"
    assert any("ws+1+2" in rec for rec in miss["recommended_leo_punish"])
    assert "Jin d+2 (-14F) 가드 후 딜캐 누락" in miss["detail"]

    # 3) Markdown report renders Jin move name & P2 usage summary
    report = generate_match_report(
        turns,
        leo_map,
        raw_frames=raw_frames,
        matches_meta={"m_jin": "Jin"},
        opponent_moves_map=jin_map,
        opponent_char="Jin",
    )
    assert "Jin d+2 (-14F) 가드 후 딜캐 누락" in report
    assert "P2(상대: Jin)" in report
    assert "p2_move_id=8888" in report


# ---------------------------------------------------------------------------
# 4. Probe --p2-char CLI, Live P2 Lookup, and Record P2 Summary
# ---------------------------------------------------------------------------


def test_probe_p2_char_cli_help_and_p2_lookup(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "cli.py"), "probe", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--p2-char" in proc.stdout

    leo_moves = load_moves(DEFAULT_MOVES_PATH)
    jin_moves = load_character_moves("Jin")
    jin_d2 = next(m for m in jin_moves if m["command"] == "d+2")
    jin_d2_id = int(jin_d2["move_id"])

    # Mock reader returning frames where P2 (Jin) performs d+2
    frames: list[FrameSnapshot] = [
        {
            "frame_count": 200,
            "slot_index": 0,
            "is_p1_local": True,
            "p1_move_id": 32769,
            "p2_move_id": jin_d2_id,
            "p1_recovery": 0,
            "p2_recovery": 36,
            "p1_move_timer": 0,
            "p2_move_timer": 1,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 35,
            "p1_attack_startup": 0,
            "p2_attack_startup": 22,
            "p1_attack_type": 0,
            "p2_attack_type": 8388612,
            "p1_simple_move_state": 2,
            "p2_simple_move_state": 3,
            "p1_stun_state": 0,
            "p2_stun_state": 0,
            "p1_hit_outcome": 0,
            "p2_hit_outcome": 0,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_ATTACK,
            "p1_hp": 180,
            "p2_hp": 180,
            "p1_char_id": 16,
            "p2_char_id": 6,
            "p1_char_name": "Leo",
            "p2_char_name": "Jin",
            "p1_x": 0.0,
            "p1_y": 0.0,
            "p1_z": 0.0,
            "p2_x": 0.0,
            "p2_y": 0.0,
            "p2_z": 0.0,
            "has_coordinates": False,
            "distance": None,
        },
        {
            "frame_count": 205,
            "slot_index": 1,
            "is_p1_local": True,
            "p1_move_id": 32769,
            "p2_move_id": jin_d2_id,
            "p1_recovery": 0,
            "p2_recovery": 36,
            "p1_move_timer": 0,
            "p2_move_timer": 6,
            "p1_rem_recovery": 0,
            "p2_rem_recovery": 30,
            "p1_attack_startup": 0,
            "p2_attack_startup": 22,
            "p1_attack_type": 0,
            "p2_attack_type": 8388612,
            "p1_simple_move_state": 2,
            "p2_simple_move_state": 3,
            "p1_stun_state": 0,
            "p2_stun_state": 0,
            "p1_hit_outcome": 0,
            "p2_hit_outcome": 0,
            "p1_state_flags": FLAG_NONE,
            "p2_state_flags": FLAG_ATTACK,
            "p1_hp": 180,
            "p2_hp": 180,
            "p1_char_id": 16,
            "p2_char_id": 6,
            "p1_char_name": "Leo",
            "p2_char_name": "Jin",
            "p1_x": 0.0,
            "p1_y": 0.0,
            "p1_z": 0.0,
            "p2_x": 0.0,
            "p2_y": 0.0,
            "p2_z": 0.0,
            "has_coordinates": False,
            "distance": None,
        },
    ]

    class _StubReader:
        def __init__(self, seq: list[FrameSnapshot]) -> None:
            self._seq = list(seq)
            self._idx = 0

        def read_frame(self) -> FrameSnapshot | None:
            if self._idx >= len(self._seq):
                return None
            item = self._seq[self._idx]
            self._idx += 1
            return item

    lines: list[str] = []
    probe_res = run_probe_loop(
        _StubReader(frames),  # type: ignore[arg-type]
        leo_moves=leo_moves,
        p2_char="Jin",
        max_iterations=len(frames),
        interval=0.0,
        output_fn=lines.append,
        sleep_fn=lambda _: None,
    )
    assert probe_res["p2_char"] == "Jin"
    assert probe_res["p2_move_counts"][jin_d2_id] == 1
    assert any(f"P2(Jin)={jin_d2_id} d+2" in ln for ln in lines)

    # Record save + summary shows P2 Jin section
    rec = ReplayRecorder(match_id="rec_jin_test")
    for snap in frames:
        rec.record_snapshot(snap)
    db_file = tmp_path / "rec.db"
    saved = rec.save_to_db(db_file, leo_moves=leo_moves, p2_char="Jin")
    summary = format_record_usage_summary(
        match_id=saved["match_id"],
        p1_char=saved["p1_char"],
        p2_char=saved["p2_char"],
        saved_frames=saved["saved_frames"],
        turn_count=saved["turn_count"],
        usage=saved["move_usage"],
    )
    assert "P2(상대: Jin)" in summary
    assert "d+2" in summary


# ---------------------------------------------------------------------------
# 5. Web GUI API: /api/replay/analyze & /api/move-mapping (character="Jin")
# ---------------------------------------------------------------------------


def test_ui_api_replay_analyze_and_jin_move_mapping(tmp_path: Path) -> None:
    db_file = tmp_path / "ui_phase5e.db"
    jin_moves = load_character_moves("Jin")
    jin_d2 = next(m for m in jin_moves if m["command"] == "d+2")
    jin_d2_id = int(jin_d2["move_id"])

    # Seed a real replay match in SQLite against Jin with missed punish on d+2 + unknown p2_move_id 2999
    with closing(init_db(str(db_file))) as conn:
        insert_match(
            conn,
            {
                "match_id": "live_jin_1",
                "played_at": "2026-12-17T23:55:00Z",
                "p1_char": "Leo",
                "p2_char": "Jin",
                "match_type": "ranked",
                "version_tag": "3.03.06",
            },
        )
        for rf in (
            {
                "match_id": "live_jin_1",
                "game_frame_count": 100,
                "p1_move_id": 0,
                "p2_move_id": jin_d2_id,
                "p1_rem_recovery": 10,
                "p2_rem_recovery": 24,
                "p1_state_flags": FLAG_GUARD | FLAG_BLOCKSTUN | FLAG_CROUCH,
                "p2_state_flags": FLAG_ATTACK,
                "p1_hp": 180,
                "p2_hp": 180,
                "distance": 1.65,
            },
            {
                "match_id": "live_jin_1",
                "game_frame_count": 120,
                "p1_move_id": 102,
                "p2_move_id": 2999,
                "p1_rem_recovery": 12,
                "p2_rem_recovery": 12,
                "p1_state_flags": FLAG_ATTACK,
                "p2_state_flags": FLAG_ATTACK,
                "p1_hp": 180,
                "p2_hp": 167,
                "distance": 1.60,
            },
        ):
            insert_raw_frame(conn, rf)
        insert_turn_event(
            conn,
            {
                "match_id": "live_jin_1",
                "start_frame": 100,
                "frame_adv": 14,
                "distance": 1.65,
                "p1_move_id": None,
                "p2_move_id": jin_d2_id,
                "p1_action_type": "guard",
                "guard_stance": "crouching",
                "p1_step_dir": "none",
                "opp_step_dir": "none",
                "outcome": "none",
                "net_damage": 0,
                "opp_last_block_adv": -14,
                "action_context": "neutral",
                "opp_recover_crouching": 0,
                "inferred_intent": "defensive_block",
                "reasoning_verdict": "valid_read",
            },
        )

    server = create_server(host="127.0.0.1", port=0, db_path=str(db_file))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"

        # 1) GET /api/replay/analyze includes opponent_usage and Jin d+2 missed punish
        status, data = _http_json(f"{base_url}/api/replay/analyze")
        assert status == 200
        assert data["ok"] is True
        assert data["is_demo"] is False
        assert data["opponent_usage"]["character"] == "Jin"
        assert any(m["command"] == "d+2" for m in data["opponent_usage"]["known_moves"])
        assert any(u["move_id"] == 2999 for u in data["opponent_usage"]["unknown_moves"])

        misses = data["punish_analysis"]["confirmed_misses"]
        assert len(misses) == 1
        assert misses[0]["opponent_move_command"] == "d+2"
        assert misses[0]["opponent_move_label"] == "Jin d+2 (-14F)"

        # 2) POST /api/move-mapping with character="Jin" maps 2999 without touching Leo
        st_post, res_post = _http_json(
            f"{base_url}/api/move-mapping",
            method="POST",
            payload={
                "character": "Jin",
                "move_id": 2999,
                "command": "f,n,d,df+4",
                "name": "나락(Hell Sweep)",
            },
        )
        assert st_post == 200
        assert res_post["ok"] is True
        assert res_post["character"] == "Jin"
        assert res_post["mapping"]["command"] == "f,n,d,df+4"

        # 3) Re-query /api/replay/analyze -> 2999 moves from Jin unknown_moves into Jin known_moves
        _, data2 = _http_json(f"{base_url}/api/replay/analyze")
        assert data2["custom_mappings"] == []  # Leo mappings untouched
        assert len(data2["opponent_custom_mappings"]) == 1
        assert data2["opponent_custom_mappings"][0]["character"] == "Jin"
        assert all(u["move_id"] != 2999 for u in data2["opponent_usage"]["unknown_moves"])
        assert any(
            m["move_id"] == 2999 and m["command"] == "f,n,d,df+4" and m["mapping_source"] == "custom"
            for m in data2["opponent_usage"]["known_moves"]
        )

        # 4) Delete Jin mapping via empty command
        _, res_del = _http_json(
            f"{base_url}/api/move-mapping",
            method="POST",
            payload={"character": "Jin", "move_id": 2999, "command": ""},
        )
        assert res_del["ok"] is True
        assert res_del["deleted"] is True
        assert res_del["character"] == "Jin"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
