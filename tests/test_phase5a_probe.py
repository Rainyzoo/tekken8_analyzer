"""Phase 5-A cross-platform tests: memory offsets INI, 32-slot ring buffer reader, probe & SQLite recorder."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import struct
import subprocess
import sys

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from collector.memory_reader import (  # noqa: E402
    MockMemoryBackend,
    Tekken8MemoryReader,
    WindowsProcessMemoryBackend,
)
from collector.offsets import (  # noqa: E402
    DEFAULT_OFFSETS_PATH,
    MemoryOffsets,
    load_memory_offsets,
    parse_memory_offsets_text,
    sync_offsets_from_github,
)
from collector.recorder import (  # noqa: E402
    ReplayRecorder,
    run_probe_loop,
    run_record_loop,
)
from db.database import init_db, upsert_custom_move_mapping  # noqa: E402
from parser.move_classifier import load_moves  # noqa: E402
from parser.turn_extractor import (  # noqa: E402
    FLAG_ATTACK,
    FLAG_BLOCKSTUN,
    FLAG_CROUCH,
    FLAG_GUARD,
)


def _setup_mock_match_memory(
    offsets: MemoryOffsets,
    *,
    module_base: int = 0x7FF725390000,
    player_data_base: int = 0x200000000,
    opponent_side_val: int | None = 1,
) -> tuple[MockMemoryBackend, int]:
    """Create a MockMemoryBackend with valid pointer chains and a zeroed 32-slot ring buffer."""
    backend = MockMemoryBackend(module_base=module_base)
    backend.attach()

    # Build player_data_pointer_chain: module_base + c0 -> ptr1 + c1 -> ... -> player_data_base
    chain = offsets.player_data_pointer_chain
    curr_base = module_base
    for idx, off in enumerate(chain):
        next_ptr = (
            player_data_base
            if idx == len(chain) - 1
            else (0x100000000 + (idx + 1) * 0x10000)
        )
        backend.write_u64(curr_base + off, next_ptr)
        curr_base = next_ptr

    # Build opponent_side_chain if configured
    if opponent_side_val is not None and offsets.opponent_side_chain:
        opp_chain = offsets.opponent_side_chain
        if len(opp_chain) == 1:
            backend.write_i32(module_base + opp_chain[0], opponent_side_val)
        else:
            opp_curr = module_base
            for idx, off in enumerate(opp_chain[:-1]):
                nxt = 0x150000000 + (idx + 1) * 0x1000
                backend.write_u64(opp_curr + off, nxt)
                opp_curr = nxt
            backend.write_i32(opp_curr + opp_chain[-1], opponent_side_val)

    # Allocate 32 rollback slots initialized with -1 frame_count so unwritten slots are ignored
    stride = offsets.rollback_frame_offset
    ring_buf = bytearray(stride * offsets.rollback_slot_count)
    for slot_idx in range(offsets.rollback_slot_count):
        struct.pack_into("<i", ring_buf, slot_idx * stride + offsets.frame_count, -1)
    backend.write_region(player_data_base, ring_buf)
    return backend, player_data_base


def _write_slot(
    backend: MockMemoryBackend,
    offsets: MemoryOffsets,
    player_data_base: int,
    slot_idx: int,
    *,
    frame_count: int,
    p1: dict[str, int],
    p2: dict[str, int],
    facing: int = 0,
    p1_pos: tuple[float, float, float] | None = None,
    p2_pos: tuple[float, float, float] | None = None,
) -> None:
    stride = offsets.rollback_frame_offset
    slot_addr = player_data_base + slot_idx * stride
    backend.write_i32(slot_addr + offsets.frame_count, frame_count)
    if offsets.facing is not None:
        backend.write_i32(slot_addr + offsets.facing, facing)

    pf = offsets.player_fields
    for key, val in p1.items():
        if key in pf:
            backend.write_i32(slot_addr + pf[key], val)
    for key, val in p2.items():
        if key in pf:
            backend.write_i32(slot_addr + offsets.p2_data_offset + pf[key], val)

    pos_off = offsets.spatial_fields.get("position")
    if pos_off is not None:
        if p1_pos is not None:
            backend.write_f32_vec3(slot_addr + pos_off, *p1_pos)
        if p2_pos is not None:
            backend.write_f32_vec3(slot_addr + offsets.p2_data_offset + pos_off, *p2_pos)


# ---------------------------------------------------------------------------
# 1. Offsets INI Loading & GitHub Sync Tests
# ---------------------------------------------------------------------------


def test_load_memory_offsets_ini_and_hex_parsing() -> None:
    offsets = load_memory_offsets(DEFAULT_OFFSETS_PATH)

    assert offsets.process_name == "Polaris-Win64-Shipping.exe"
    assert offsets.patch_hint == "3.03.02"
    assert offsets.player_data_pointer_chain == (0x959A320, 0x10, 0x68, 0x8, 0x88)
    assert offsets.p2_data_offset == 0xE220
    assert offsets.rollback_frame_offset == 0x1C440
    assert offsets.rollback_slot_count == 32
    assert offsets.frame_count == 0x1824
    assert offsets.facing == 0x3AB4
    assert offsets.opponent_side_chain == (0x9BDC7D8, 0x4)
    assert offsets.player_fields["move_id"] == 0x550
    assert offsets.player_fields["recovery"] == 0x5E4
    assert offsets.player_fields["move_timer"] == 0x390
    assert offsets.player_fields["simple_move_state"] == 0x688
    assert offsets.player_fields["complex_move_state"] == 0x6D4
    assert offsets.player_fields["hit_outcome"] == 0x634
    assert offsets.player_fields["stun_type"] == 0x68C
    assert offsets.player_fields["damage_taken"] == 0x1608
    assert offsets.player_fields["char_id"] == 0x168
    assert offsets.player_fields["attack_type"] == 0x511
    assert offsets.player_fields["attack_startup"] == 0xDAE0
    assert offsets.pe_timestamp == 0x6AF749A0
    assert offsets.image_size == 0xA79B000


def test_sync_offsets_from_github_offline_mock(tmp_path: Path) -> None:
    sample_ini = DEFAULT_OFFSETS_PATH.read_text(encoding="utf-8")
    target = tmp_path / "synced_offsets.ini"

    called = {"url": ""}

    def fake_fetch(url: str, timeout: int) -> str:
        called["url"] = url
        return sample_ini

    synced = sync_offsets_from_github(target, fetch_fn=fake_fetch)
    assert target.is_file()
    assert "T8-FrameOfDestruction" in called["url"]
    assert synced.player_fields["move_id"] == 0x550


# ---------------------------------------------------------------------------
# 2. Ring Buffer Selection, Field Decoding, Swap & Null-Pointer Safety
# ---------------------------------------------------------------------------


def test_ring_buffer_selects_latest_slot_and_decodes_p1_p2_fields() -> None:
    offsets = load_memory_offsets(DEFAULT_OFFSETS_PATH)
    backend, base = _setup_mock_match_memory(offsets, opponent_side_val=1)
    reader = Tekken8MemoryReader(offsets, backend=backend)

    # Populate 3 slots with out-of-order frame_counts; slot 17 (frame=512) must win
    _write_slot(
        backend,
        offsets,
        base,
        slot_idx=0,
        frame_count=100,
        p1={"move_id": 101, "recovery": 20, "move_timer": 5},
        p2={"move_id": 200, "recovery": 10, "move_timer": 2},
    )
    _write_slot(
        backend,
        offsets,
        base,
        slot_idx=17,
        frame_count=512,
        p1={
            "move_id": 125,
            "recovery": 34,
            "move_timer": 16,
            "attack_startup": 16,
            "attack_type": 8388610,  # MID
            "simple_move_state": 3,
            "complex_move_state": 2,
            "hit_outcome": 0,
            "stun_type": 0,
            "damage_taken": 22,
            "char_id": 16,  # Leo
        },
        p2={
            "move_id": 777,
            "recovery": 28,
            "move_timer": 10,
            "attack_startup": 0,
            "simple_move_state": 7,  # CROUCH
            "complex_move_state": 11,  # BLOCK
            "hit_outcome": 2,  # BLOCKED_CROUCHING
            "stun_type": 0x100,
            "damage_taken": 40,
            "char_id": 35,  # Heihachi
        },
    )
    _write_slot(
        backend,
        offsets,
        base,
        slot_idx=31,
        frame_count=499,
        p1={"move_id": 102, "recovery": 15, "move_timer": 1},
        p2={"move_id": 300, "recovery": 12, "move_timer": 1},
    )

    snap = reader.read_frame()
    assert snap is not None
    assert snap["frame_count"] == 512
    assert snap["slot_index"] == 17
    assert snap["is_p1_local"] is True
    assert snap["p1_move_id"] == 125
    assert snap["p2_move_id"] == 777
    assert snap["p1_recovery"] == 34
    assert snap["p1_move_timer"] == 16
    assert snap["p1_rem_recovery"] == 18
    assert snap["p2_recovery"] == 28
    assert snap["p2_move_timer"] == 10
    assert snap["p2_rem_recovery"] == 18
    assert snap["p1_hp"] == 158
    assert snap["p2_hp"] == 140
    assert snap["p1_char_name"] == "Leo"
    assert snap["p2_char_name"] == "Heihachi"
    assert snap["p2_hit_outcome"] == 2
    assert snap["p2_stun_state"] == 0x100
    assert snap["p1_state_flags"] & FLAG_ATTACK
    assert snap["p2_state_flags"] & (FLAG_CROUCH | FLAG_GUARD | FLAG_BLOCKSTUN)

    # INI has no player root coordinate offset -> safe 0.0 fallback and distance=None
    assert snap["has_coordinates"] is False
    assert snap["distance"] is None
    assert (snap["p1_x"], snap["p1_y"], snap["p1_z"]) == (0.0, 0.0, 0.0)
    assert (snap["p2_x"], snap["p2_y"], snap["p2_z"]) == (0.0, 0.0, 0.0)


def test_opponent_side_zero_swaps_p1_and_p2_and_optional_coords_compute_distance() -> None:
    custom_ini = (
        DEFAULT_OFFSETS_PATH.read_text(encoding="utf-8")
        + "\n[SpatialPlayerData]\nposition = 0x3700\n"
    )
    offsets = parse_memory_offsets_text(custom_ini)
    backend, base = _setup_mock_match_memory(offsets, opponent_side_val=0)
    reader = Tekken8MemoryReader(offsets, backend=backend)

    _write_slot(
        backend,
        offsets,
        base,
        slot_idx=4,
        frame_count=220,
        p1={"move_id": 888, "recovery": 12, "move_timer": 2, "char_id": 6},
        p2={"move_id": 124, "recovery": 24, "move_timer": 10, "char_id": 16},
        p1_pos=(0.0, 0.0, 0.0),
        p2_pos=(1850.0, 0.0, 0.0),
    )

    snap = reader.read_frame()
    assert snap is not None
    assert snap["is_p1_local"] is False
    assert snap["p1_move_id"] == 124
    assert snap["p1_char_name"] == "Leo"
    assert snap["p2_move_id"] == 888
    assert snap["p2_char_name"] == "Jin"
    assert snap["has_coordinates"] is True
    assert snap["distance"] == pytest.approx(1.85)


def test_null_pointer_menu_and_unattached_return_none_safely() -> None:
    offsets = load_memory_offsets(DEFAULT_OFFSETS_PATH)

    # 1) Unattached backend -> None
    backend = MockMemoryBackend()
    reader = Tekken8MemoryReader(offsets, backend=backend)
    assert reader.read_frame() is None

    # 2) Null pointer at start of chain (menu / loading screen) -> None
    backend.attach()
    backend.write_u64(
        backend.get_module_base() + offsets.player_data_pointer_chain[0], 0
    )
    assert reader.read_frame() is None

    # 3) Mid-chain null pointer -> None
    mid_ptr = 0x100010000
    backend.write_u64(
        backend.get_module_base() + offsets.player_data_pointer_chain[0], mid_ptr
    )
    backend.write_u64(mid_ptr + offsets.player_data_pointer_chain[1], 0)
    assert reader.read_frame() is None

    # 4) Windows backend is cleanly importable on Linux and raises RuntimeError on attach
    if sys.platform != "win32":
        win_backend = WindowsProcessMemoryBackend()
        with pytest.raises(RuntimeError):
            win_backend.attach()


# ---------------------------------------------------------------------------
# 3. Probe Loop, Recorder Dedup & SQLite -> analyze_move_usage Integration
# ---------------------------------------------------------------------------


class _ScriptedReader(Tekken8MemoryReader):
    """Test double yielding a fixed sequence of FrameSnapshots (including None and duplicates)."""

    def __init__(self, frames: list[dict | None]) -> None:
        self._frames = list(frames)
        self._idx = 0

    def read_frame(self):
        if self._idx >= len(self._frames):
            raise KeyboardInterrupt
        item = self._frames[self._idx]
        self._idx += 1
        return item


def _snap(
    fc: int,
    p1_id: int,
    p2_id: int = 32769,
    *,
    p1_rem: int = 10,
    p2_rem: int = 0,
    p1_flags: int = FLAG_ATTACK,
    p2_flags: int = 0,
    p1_hp: int = 180,
    p2_hp: int = 180,
    distance: float | None = 1.6,
) -> dict:
    return {
        "frame_count": fc,
        "p1_move_id": p1_id,
        "p2_move_id": p2_id,
        "p1_recovery": p1_rem + 5,
        "p2_recovery": p2_rem + 5,
        "p1_rem_recovery": p1_rem,
        "p2_rem_recovery": p2_rem,
        "p1_state_flags": p1_flags,
        "p2_state_flags": p2_flags,
        "p1_hp": p1_hp,
        "p2_hp": p2_hp,
        "p1_char_name": "Leo",
        "p2_char_name": "Heihachi",
        "distance": distance,
    }


def test_probe_loop_prints_transitions_and_summary() -> None:
    leo_moves = load_moves()
    scripted = _ScriptedReader(
        [
            None,  # loading screen ignored safely
            _snap(100, 102, 32769),
            _snap(100, 102, 32769),  # duplicate poll same frame
            _snap(101, 102, 32769),  # continuation same move
            _snap(110, 32769, 32769, p1_flags=0),  # back to idle
            _snap(120, 9999, 32769),  # unmapped move #1
            _snap(130, 32769, 32769, p1_flags=0),
            _snap(140, 9999, 32769),  # unmapped move #2
            _snap(150, 901, 32769),  # custom mapped move
        ]
    )
    lines: list[str] = []
    res = run_probe_loop(
        scripted,
        leo_moves=leo_moves,
        custom_mappings={901: {"move_id": 901, "command": "b+4,1+2", "name": "가칭"}},
        interval=0,
        output_fn=lines.append,
        sleep_fn=lambda _: None,
    )

    assert res["valid_frames"] == 8
    assert res["move_counts"] == {102: 1, 9999: 2, 901: 1}
    assert res["unknown_move_ids"] == [9999]
    joined = "\n".join(lines)
    assert "df+1 (왼어퍼)" in joined
    assert "[미등록]" in joined
    assert "b+4,1+2 (가칭) [커스텀]" in joined
    assert "미등록 move_id 목록 (1종): 9999(2회)" in joined


def test_recorder_deduplicates_saves_to_sqlite_and_feeds_usage_profiler(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "recorded.db"
    leo_moves = load_moves()

    # Pre-seed a custom mapping for move_id 901 in SQLite
    with closing(init_db(db_file)) as conn:
        upsert_custom_move_mapping(conn, 901, "b+4,1+2", name="커스텀기")

    scripted = _ScriptedReader(
        [
            None,
            _snap(200, 125, p1_rem=12, p2_hp=180),
            _snap(200, 125, p1_rem=12, p2_hp=180),  # duplicate frame_count dropped
            _snap(215, 125, p1_rem=8, p2_hp=140),
            _snap(220, 0, p1_rem=0, p1_flags=0, p2_hp=140),
            _snap(240, 901, p1_rem=10, p2_hp=140),  # custom mapped in DB
            _snap(255, 0, p1_rem=0, p1_flags=0, p2_hp=140),
            _snap(270, 9988, p1_rem=14, p2_hp=140),  # unknown move_id
            _snap(270, 9988, p1_rem=14, p2_hp=140),  # duplicate dropped
            _snap(290, 0, p1_rem=0, p1_flags=0, p2_hp=140),
        ]
    )
    out_lines: list[str] = []
    res = run_record_loop(
        scripted,
        db_path=db_file,
        leo_moves=leo_moves,
        p2_char="Heihachi",
        match_id="rec_test_001",
        version_tag="3.03.02",
        interval=0,
        output_fn=out_lines.append,
        sleep_fn=lambda _: None,
    )

    assert res["match_id"] == "rec_test_001"
    assert res["p1_char"] == "Leo"
    assert res["p2_char"] == "Heihachi"
    assert res["saved_frames"] == 7

    with closing(init_db(db_file)) as conn:
        match_row = conn.execute(
            "SELECT * FROM matches WHERE match_id = 'rec_test_001'"
        ).fetchone()
        assert match_row is not None
        assert match_row["p2_char"] == "Heihachi"
        assert match_row["version_tag"] == "3.03.02"

        rf_rows = conn.execute(
            "SELECT game_frame_count FROM raw_frames WHERE match_id = 'rec_test_001' ORDER BY game_frame_count"
        ).fetchall()
        assert [r["game_frame_count"] for r in rf_rows] == [200, 215, 220, 240, 255, 270, 290]

    usage = res["move_usage"]
    assert usage["total_activations"] == 3
    known_by_id = {m["move_id"]: m for m in usage["known_moves"]}
    assert known_by_id[125]["command"] == "db+2,4"
    assert known_by_id[901]["command"] == "b+4,1+2"
    assert known_by_id[901]["mapping_source"] == "custom"
    assert [u["move_id"] for u in usage["unknown_moves"]] == [9988]

    # Verify ReplayRecorder also handles idempotent repeated save_to_db cleanly
    rec = ReplayRecorder(match_id="rec_test_001")
    assert rec.record_snapshot(_snap(200, 125)) is True
    assert rec.record_snapshot(_snap(200, 125)) is False


# ---------------------------------------------------------------------------
# 4. CLI probe --help and record --help Smoke Checks
# ---------------------------------------------------------------------------


def test_cli_probe_and_record_help() -> None:
    probe_proc = subprocess.run(
        [sys.executable, "cli.py", "probe", "--help"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_proc.returncode == 0, probe_proc.stderr
    for flag in ("--offsets", "--sync-offsets", "--db", "--interval"):
        assert flag in probe_proc.stdout

    record_proc = subprocess.run(
        [sys.executable, "cli.py", "record", "--help"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert record_proc.returncode == 0, record_proc.stderr
    for flag in ("--db", "--p2-char", "--match-id", "--offsets", "--max-seconds"):
        assert flag in record_proc.stdout
