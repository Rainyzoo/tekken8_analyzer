"""Phase 5-C unit tests: Leo game_move_ids mapping, calibrator, noise/buffer filter, and opponent_side safety."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from analyzer.usage_profiler import analyze_move_usage  # noqa: E402
from collector.calibrator import (  # noqa: E402
    extract_attack_sequence_from_snapshots,
    run_calibration_session,
)
from collector.memory_reader import (  # noqa: E402
    MockMemoryBackend,
    Tekken8MemoryReader,
    is_attack_frame,
    is_valid_user_pointer,
)
from collector.offsets import DEFAULT_OFFSETS_PATH, load_memory_offsets  # noqa: E402
from collector.recorder import format_probe_line, run_probe_loop  # noqa: E402
from parser.move_classifier import (  # noqa: E402
    DEFAULT_GAME_MOVE_IDS_PATH,
    build_moves_map,
    load_game_move_ids,
    load_moves,
)
from parser.turn_extractor import FLAG_ATTACK, FLAG_NONE  # noqa: E402


def _frame(
    fc: int,
    p1_id: int,
    *,
    startup: int = 0,
    atk_type: int = 0,
    simple_state: int = 0,
    recovery: int = 10,
    p1_flags: int = FLAG_NONE,
    p2_id: int = 32769,
) -> dict:
    return {
        "frame_count": fc,
        "p1_move_id": p1_id,
        "p2_move_id": p2_id,
        "p1_recovery": recovery,
        "p2_recovery": 10,
        "p1_rem_recovery": max(0, recovery - 2),
        "p2_rem_recovery": 0,
        "p1_attack_startup": startup,
        "p2_attack_startup": 0,
        "p1_attack_type": atk_type,
        "p2_attack_type": 0,
        "p1_simple_move_state": simple_state,
        "p2_simple_move_state": 0,
        "p1_state_flags": p1_flags,
        "p2_state_flags": FLAG_NONE,
        "p1_hp": 180,
        "p2_hp": 180,
        "p1_char_name": "Leo",
        "p2_char_name": "Heihachi",
        "distance": None,
    }


def test_leo_game_move_ids_load_build_moves_map_and_usage_profiler() -> None:
    """Verify real 3.03.06 game move_ids and canonical 101~125 both resolve cleanly."""
    store = load_game_move_ids(DEFAULT_GAME_MOVE_IDS_PATH)
    assert store["patch"] == "3.03.06"
    assert store["mappings"]["df+2"]["move_ids"] == [1779]
    assert store["mappings"]["db+2,4"]["move_ids"] == [1658, 1661]
    assert store["mappings"]["db+2,4"]["primary_move_id"] == 1661
    assert store["mappings"]["ws+1+2"]["move_ids"] == [1843]

    leo_moves = load_moves()
    moves_map = build_moves_map(leo_moves, game_move_ids_path=DEFAULT_GAME_MOVE_IDS_PATH)

    # Canonical 101~125 remain intact
    assert moves_map[106]["command"] == "df+2"
    assert moves_map[124]["command"] == "ws+1+2"
    assert moves_map[125]["command"] == "db+2,4"

    # Calibrated Tekken 8 internal move_ids resolve to the exact same Leo moves
    assert moves_map[1779]["command"] == "df+2"
    assert moves_map[1658]["command"] == "db+2,4"
    assert moves_map[1661]["command"] == "db+2,4"
    assert moves_map[1843]["command"] == "ws+1+2"

    # analyze_move_usage recognizes real game move_ids, canonical IDs, and drops <=2F input buffer + non-attack noise
    raw_frames = [
        # Non-attack crouch/stand transitions ignored
        {"match_id": "m1", "round_number": 1, "frame_number": 10, "p1_move_id": 1477, "p1_attack_startup": 0, "p1_attack_type": 0},
        {"match_id": "m1", "round_number": 1, "frame_number": 12, "p1_move_id": 32770, "p1_attack_startup": 0, "p1_attack_type": 0},
        {"match_id": "m1", "round_number": 1, "frame_number": 14, "p1_move_id": 1494, "p1_attack_startup": 0, "p1_attack_type": 0},
        # 1F input buffer 1796 -> ws+1+2 (1843): 1796 must be filtered out
        {"match_id": "m1", "round_number": 1, "frame_number": 20, "p1_move_id": 1796, "p1_attack_startup": 13, "p1_attack_type": 8388610, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 21, "p1_move_id": 1843, "p1_attack_startup": 13, "p1_attack_type": 8388610, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 30, "p1_move_id": 32770, "p1_attack_startup": 0, "p1_attack_type": 0},
        # db+2,4 (1658 -> 1661) multi-hit string (16F hold on 1st hit)
        {"match_id": "m1", "round_number": 1, "frame_number": 40, "p1_move_id": 1658, "p1_attack_startup": 16, "p1_attack_type": 8388610, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 56, "p1_move_id": 1661, "p1_attack_startup": 24, "p1_attack_type": 8388609, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 75, "p1_move_id": 32770, "p1_attack_startup": 0, "p1_attack_type": 0},
        # df+2 real game ID (1779) + canonical demo ID (102 df+1)
        {"match_id": "m1", "round_number": 1, "frame_number": 90, "p1_move_id": 1779, "p1_attack_startup": 15, "p1_attack_type": 8388610, "p1_state_flags": FLAG_ATTACK},
        {"match_id": "m1", "round_number": 1, "frame_number": 110, "p1_move_id": 32770, "p1_attack_startup": 0, "p1_attack_type": 0},
        {"match_id": "m1", "round_number": 1, "frame_number": 120, "p1_move_id": 102, "p1_state_flags": FLAG_ATTACK},
    ]
    usage = analyze_move_usage(raw_frames, [], leo_moves, matches_meta={"m1": "Heihachi"})

    assert usage["unknown_moves"] == []
    # 1658 -> 1661 (db+2,4) is deduplicated into 1 activation (1661), so 4 total activations
    assert usage["total_activations"] == 4
    known_by_id = {m["move_id"]: m for m in usage["known_moves"]}
    assert 1796 not in known_by_id
    assert 1658 not in known_by_id
    assert known_by_id[1843]["command"] == "ws+1+2"
    assert known_by_id[1661]["command"] == "db+2,4"
    assert known_by_id[1661]["count"] == 1
    assert known_by_id[1779]["command"] == "df+2"
    assert known_by_id[102]["command"] == "df+1"


def test_calibrator_filters_crouch_stand_and_1f_buffer_to_capture_pure_attack(
    tmp_path: Path,
) -> None:
    """Verify crouch(1477) -> neutral(32770) -> stand(1494) -> 1F buffer(1796) -> ws+1+2(1843) captures [1843] only."""
    # Exact sequence reported in live 3.03.06 Practice Mode testing
    ws12_stream = [
        _frame(100, 1477, startup=0, atk_type=0, simple_state=6, recovery=10),  # crouch transition (non-attack)
        _frame(105, 32770, startup=0, atk_type=0, simple_state=5, recovery=0),  # crouching neutral
        _frame(110, 1494, startup=0, atk_type=0, simple_state=2, recovery=10),  # rising transition (non-attack)
        _frame(115, 1796, startup=13, atk_type=8388610, simple_state=3, recovery=28, p1_flags=FLAG_ATTACK),  # 1F 1+2 buffer
        _frame(116, 1843, startup=13, atk_type=8388610, simple_state=3, recovery=33, p1_flags=FLAG_ATTACK),  # ws+1+2
        _frame(120, 1843, startup=13, atk_type=8388610, simple_state=3, recovery=33, p1_flags=FLAG_ATTACK),
        _frame(130, 1843, startup=13, atk_type=8388610, simple_state=3, recovery=33, p1_flags=FLAG_ATTACK),
        _frame(140, 32769, startup=0, atk_type=0, simple_state=1, recovery=0),  # returned to standing idle
        _frame(148, 32769, startup=0, atk_type=0, simple_state=1, recovery=0),  # settled >= 8F
    ]

    assert is_attack_frame(ws12_stream[0]) is False
    assert is_attack_frame(ws12_stream[2]) is False
    assert is_attack_frame(ws12_stream[4]) is True

    hits = extract_attack_sequence_from_snapshots(ws12_stream)
    assert [h.move_id for h in hits] == [1843]
    assert hits[0].attack_startup == 13
    assert hits[0].recovery == 33

    # Also test end-to-end run_calibration_session saving immediately after confirmation
    class _StreamReader(Tekken8MemoryReader):
        def __init__(self, frames: list[dict]) -> None:
            self._frames = list(frames)
            self._idx = 0

        def read_frame(self):
            if self._idx >= len(self._frames):
                raise KeyboardInterrupt
            val = self._frames[self._idx]
            self._idx += 1
            return val

    # Include multi-hit string db+2,4 (1658 -> 1661) followed by heat dash (365, non-attack)
    db24_stream = [
        _frame(200, 32769, startup=0, atk_type=0),
        _frame(205, 1658, startup=16, atk_type=8388610, recovery=30, p1_flags=FLAG_ATTACK),
        _frame(220, 1661, startup=24, atk_type=8388609, recovery=38, p1_flags=FLAG_ATTACK),
        _frame(235, 365, startup=0, atk_type=0, recovery=15),  # heat dash non-attack ignored
        _frame(245, 32769, startup=0, atk_type=0),
    ]
    out_file = tmp_path / "leo_game_move_ids.json"
    logs: list[str] = []
    res = run_calibration_session(
        _StreamReader(db24_stream),
        leo_moves=load_moves(),
        output_path=out_file,
        only_command="db+2,4",
        patch_tag="3.03.06",
        interval=0,
        input_fn=lambda _: "",  # confirm save with Enter
        output_fn=logs.append,
        sleep_fn=lambda _: None,
    )
    assert res["saved_count"] == 1
    assert out_file.is_file()
    saved = load_game_move_ids(out_file)
    assert saved["patch"] == "3.03.06"
    assert saved["mappings"]["db+2,4"]["move_ids"] == [1658, 1661]
    assert saved["mappings"]["db+2,4"]["primary_move_id"] == 1661


def test_probe_loop_filters_noise_by_default_and_shows_all_with_raw_and_debug() -> None:
    """Verify run_probe_loop filters non-attack/1F buffer by default, exposes them with raw=True, and prints debug fields."""
    stream = [
        _frame(100, 1477, startup=0, atk_type=0, simple_state=6),  # non-attack crouch
        _frame(101, 1796, startup=13, atk_type=8388610, simple_state=3, p1_flags=FLAG_ATTACK),  # 1F buffer
        _frame(102, 1843, startup=13, atk_type=8388610, simple_state=3, p1_flags=FLAG_ATTACK),  # ws+1+2
        _frame(106, 1843, startup=13, atk_type=8388610, simple_state=3, p1_flags=FLAG_ATTACK),
        _frame(112, 32769, startup=0, atk_type=0, simple_state=1),
    ]

    class _StreamReader(Tekken8MemoryReader):
        def __init__(self, frames: list[dict]) -> None:
            self._frames = list(frames)
            self._idx = 0

        def read_frame(self):
            if self._idx >= len(self._frames):
                raise KeyboardInterrupt
            val = self._frames[self._idx]
            self._idx += 1
            return val

    leo_moves = load_moves()
    filtered_lines: list[str] = []
    res_filtered = run_probe_loop(
        _StreamReader(stream),
        leo_moves=leo_moves,
        interval=0,
        raw=False,
        debug=True,
        output_fn=filtered_lines.append,
        sleep_fn=lambda _: None,
    )
    assert res_filtered["move_counts"] == {1843: 1}
    assert res_filtered["unknown_move_ids"] == []
    joined_filtered = "\n".join(filtered_lines)
    assert "ws+1+2 (늑고고)" in joined_filtered
    assert "startup=13 atk_type=8388610 state=3" in joined_filtered
    assert "1477" not in joined_filtered
    assert "1796" not in joined_filtered

    raw_lines: list[str] = []
    res_raw = run_probe_loop(
        _StreamReader(stream),
        leo_moves=leo_moves,
        interval=0,
        raw=True,
        output_fn=raw_lines.append,
        sleep_fn=lambda _: None,
    )
    assert res_raw["move_counts"] == {1477: 1, 1796: 1, 1843: 1}

    debug_line = format_probe_line(stream[2], build_moves_map(leo_moves), debug=True)
    assert "startup=13 atk_type=8388610 state=3" in debug_line


def test_opponent_side_invalid_pointer_0xbf0d011e_falls_back_safely_without_swap() -> None:
    """Verify garbage opponent_side pointer 0xBF0D011E logs warning once and never swaps P1/P2."""
    assert is_valid_user_pointer(0xBF0D011E) is False
    assert is_valid_user_pointer(0x0) is False
    assert is_valid_user_pointer(0xFFFF800000000000) is False
    assert is_valid_user_pointer(0x150001000) is True

    offsets = load_memory_offsets(DEFAULT_OFFSETS_PATH)
    backend = MockMemoryBackend()
    backend.attach()
    base = backend.get_module_base()

    # Build valid player_data_pointer_chain -> 32-slot ring buffer
    cur = base
    player_base = 0x200000000
    for idx, hop in enumerate(offsets.player_data_pointer_chain):
        nxt = player_base if idx == len(offsets.player_data_pointer_chain) - 1 else (0x100000000 + idx * 0x1000)
        backend.write_u64(cur + hop, nxt)
        cur = nxt

    # Write stale garbage pointer 0xBF0D011E at opponent_side RVA, and even put 0 at 0xBF0D011E+4 to try to trigger a bogus swap
    backend.write_u64(base + offsets.opponent_side_chain[0], 0xBF0D011E)
    backend.write_i32(0xBF0D011E + offsets.opponent_side_chain[1], 0)

    # Populate slot 0 with Leo as P1 (char_id=16) and Heihachi as P2 (char_id=35)
    slot0 = player_base
    backend.write_i32(slot0 + offsets.frame_count, 500)
    pf = offsets.player_fields
    backend.write_i32(slot0 + pf["char_id"], 16)
    backend.write_i32(slot0 + pf["move_id"], 1843)
    backend.write_i32(slot0 + pf["recovery"], 30)
    backend.write_i32(slot0 + offsets.p2_data_offset + pf["char_id"], 35)
    backend.write_i32(slot0 + offsets.p2_data_offset + pf["move_id"], 32769)
    backend.write_i32(slot0 + offsets.p2_data_offset + pf["recovery"], 0)

    warnings: list[str] = []
    reader = Tekken8MemoryReader(offsets, backend=backend, warn_fn=warnings.append)

    snap1 = reader.read_frame()
    snap2 = reader.read_frame()

    assert snap1 is not None and snap2 is not None
    # Must NOT swap P1/P2 despite 0 at 0xBF0D011E+4
    assert snap1["is_p1_local"] is True
    assert snap1["p1_char_name"] == "Leo"
    assert snap1["p1_move_id"] == 1843
    assert snap1["p2_char_name"] == "Heihachi"
    # Warning logged exactly once across repeated read_frame() calls
    assert len(warnings) == 1
    assert "0xBF0D011E" in warnings[0]
    assert reader.last_opponent_side_warning == warnings[0]


def test_cli_calibrate_leo_and_probe_raw_help() -> None:
    """Verify CLI --help for calibrate-leo and probe (--raw, --debug)."""
    cal_help = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "cli.py"), "calibrate-leo", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    for flag in ("--offsets", "--output", "--only", "--missing-only"):
        assert flag in cal_help.stdout

    probe_help = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "cli.py"), "probe", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--raw" in probe_help.stdout
    assert "--debug" in probe_help.stdout
