"""Phase 5-B unit tests: PE version mismatch detection, pointer chain diagnostics, and read-only offset finder."""

from __future__ import annotations

from pathlib import Path
import shutil
import struct
import subprocess
import sys

from cli import run_find_offsets
from collector.memory_reader import (
    IMAGE_SCN_MEM_EXECUTE,
    IMAGE_SCN_MEM_READ,
    IMAGE_SCN_MEM_WRITE,
    MockMemoryBackend,
    Tekken8MemoryReader,
    build_synthetic_pe_header,
    check_pe_version_mismatch,
    parse_pe_headers,
)
from collector.offset_finder import (
    decode_rip_relative_rva,
    find_offsets,
    parse_aob_pattern,
    scan_aob_in_text_sections,
)
from collector.offsets import (
    DEFAULT_OFFSETS_PATH,
    MemoryOffsets,
    load_memory_offsets,
    update_memory_offsets_file,
)
from collector.recorder import format_pointer_chain_diagnostics

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _setup_chain_and_ring_buffer(
    backend: MockMemoryBackend,
    offsets: MemoryOffsets,
    *,
    root_rva: int,
    heap_base: int,
    frame_count: int,
    slot_index: int = 3,
    p1_char_id: int = 16,
    p2_char_id: int = 35,
    p1_move_id: int = 102,
    p2_move_id: int = 200,
    p1_recovery: int = 15,
    p2_recovery: int = 12,
) -> int:
    """Populate a valid player_data_pointer_offset chain and 32-slot ring buffer, returning best slot addr."""
    base = backend.get_module_base()
    inner = offsets.player_data_pointer_chain[1:]

    # Write pointer chain hops on synthetic heap addresses
    cur_ptr = heap_base
    backend.write_u64(base + root_rva, cur_ptr)
    for idx, hop in enumerate(inner):
        next_ptr = heap_base + (idx + 1) * 0x1000
        backend.write_u64(cur_ptr + hop, next_ptr)
        cur_ptr = next_ptr

    player_data_base = cur_ptr
    stride = offsets.rollback_frame_offset
    slot_count = offsets.rollback_slot_count

    # Populate all 32 slots with older frame counts so ring-buffer verification passes cleanly
    for idx in range(slot_count):
        s_addr = player_data_base + idx * stride
        fc_val = frame_count if idx == slot_index else max(1, frame_count - (slot_count - idx))
        backend.write_i32(s_addr + offsets.frame_count, fc_val)

    best_slot = player_data_base + slot_index * stride
    p2_off = offsets.p2_data_offset
    char_id_off = int(offsets.get_player_field("char_id", 0x168) or 0x168)
    move_id_off = int(offsets.get_player_field("move_id", 0x550) or 0x550)
    recovery_off = int(offsets.get_player_field("recovery", 0x5E4) or 0x5E4)
    move_timer_off = int(offsets.get_player_field("move_timer", 0x390) or 0x390)

    backend.write_i32(best_slot + char_id_off, p1_char_id)
    backend.write_i32(best_slot + p2_off + char_id_off, p2_char_id)
    backend.write_i32(best_slot + move_id_off, p1_move_id)
    backend.write_i32(best_slot + p2_off + move_id_off, p2_move_id)
    backend.write_i32(best_slot + recovery_off, p1_recovery)
    backend.write_i32(best_slot + p2_off + recovery_off, p2_recovery)
    backend.write_i32(best_slot + move_timer_off, 5)
    backend.write_i32(best_slot + p2_off + move_timer_off, 3)
    return best_slot


def test_pe_header_parsing_and_version_mismatch_warning() -> None:
    """Verify DOS/NT PE32+ header parsing and mismatch warning against memory_offsets.ini."""
    offsets = load_memory_offsets(DEFAULT_OFFSETS_PATH)
    assert offsets.pe_timestamp is not None
    assert offsets.image_size is not None

    # 1. Exact matching PE header -> no warning
    raw_match = build_synthetic_pe_header(
        timestamp=offsets.pe_timestamp,
        image_size=offsets.image_size,
    )
    parsed = parse_pe_headers(raw_match)
    assert parsed is not None
    assert parsed.timestamp == offsets.pe_timestamp
    assert parsed.image_size == offsets.image_size
    assert any(s.name == ".text" and s.is_executable for s in parsed.sections)
    assert any(s.name == ".data" and s.is_readable and s.is_writable for s in parsed.sections)
    assert check_pe_version_mismatch(offsets, parsed) is None

    # 2. Mismatched PE header (e.g. Ver. 3.03.06 patch) -> actionable warning returned
    new_ts = offsets.pe_timestamp + 0x12345
    new_size = offsets.image_size + 0x20000
    backend = MockMemoryBackend()
    backend.write_pe_header(timestamp=new_ts, image_size=new_size)
    reader = Tekken8MemoryReader(offsets, backend=backend)

    with reader:
        pe_meta, warning = reader.check_binary_version()

    assert pe_meta is not None
    assert pe_meta.timestamp == new_ts
    assert pe_meta.image_size == new_size
    assert warning is not None
    assert "[경고]" in warning
    assert f"timestamp=0x{new_ts:x}" in warning
    assert f"image_size=0x{new_size:x}" in warning
    assert "py cli.py find-offsets --write" in warning
    assert "--sync-offsets" in warning


def test_diagnose_pointer_chain_reports_failure_step() -> None:
    """Verify diagnose_pointer_chain traces each hop and pinpoints the failing step."""
    offsets = load_memory_offsets(DEFAULT_OFFSETS_PATH)
    backend = MockMemoryBackend()
    base = backend.get_module_base()

    # Step 0 succeeds, step 1 succeeds, step 2 points to NULL (0)
    chain = offsets.player_data_pointer_chain
    backend.write_u64(base + chain[0], 0x20000000)
    backend.write_u64(0x20000000 + chain[1], 0x20005000)
    backend.write_u64(0x20005000 + chain[2], 0)

    reader = Tekken8MemoryReader(offsets, backend=backend)
    with reader:
        steps = reader.diagnose_pointer_chain()

    assert len(steps) == 3
    assert steps[0]["ok"] is True
    assert steps[1]["ok"] is True
    assert steps[2]["ok"] is False
    assert steps[2]["error"] == "null_pointer"

    diag_text = format_pointer_chain_diagnostics("player_data_pointer_offset", steps)
    assert "step 2" in diag_text
    assert "null_pointer" in diag_text
    assert "py cli.py find-offsets --write" in diag_text


def test_find_offsets_discovers_shifted_rva_verifies_ticking_frame_and_updates_ini_with_backup(
    tmp_path: Path,
) -> None:
    """Verify nearby pointer-chain scan locates shifted RVA, rejects static decoys, and updates INI with .bak."""
    ini_copy = tmp_path / "memory_offsets.ini"
    shutil.copy2(DEFAULT_OFFSETS_PATH, ini_copy)
    offsets = load_memory_offsets(ini_copy)
    old_rva = offsets.player_data_pointer_chain[0]
    new_rva = 0x95B2400
    decoy_rva = 0x95A4000
    delta = new_rva - old_rva

    new_ts = 0x6B123456
    new_size = 0xA800000
    backend = MockMemoryBackend()
    backend.write_pe_header(
        timestamp=new_ts,
        image_size=new_size,
        sections=[
            (".text", 0x1000, 0x4000, IMAGE_SCN_MEM_READ | IMAGE_SCN_MEM_EXECUTE),
            (".data", 0x9500000, 0x200000, IMAGE_SCN_MEM_READ | IMAGE_SCN_MEM_WRITE),
        ],
    )
    base = backend.get_module_base()

    # Old RVA is empty (0) after patch
    backend.write_u64(base + old_rva, 0)

    # Decoy RVA has a valid ring buffer structure, but its frame_count NEVER advances
    _setup_chain_and_ring_buffer(
        backend,
        offsets,
        root_rva=decoy_rva,
        heap_base=0x30000000,
        frame_count=500,
    )

    # Real shifted RVA has a live Practice Mode ring buffer whose frame_count ticks 1200 -> 1205
    live_slot_addr = _setup_chain_and_ring_buffer(
        backend,
        offsets,
        root_rva=new_rva,
        heap_base=0x40000000,
        frame_count=1200,
        p1_char_id=16,  # Leo
        p2_char_id=35,  # Heihachi
    )

    # Shifted opponent_side pointer chain (+delta) -> 1 (P1 side)
    old_opp_rva = offsets.opponent_side_chain[0]
    shifted_opp_rva = old_opp_rva + delta
    opp_heap = 0x50000000
    backend.write_u64(base + shifted_opp_rva, opp_heap)
    backend.write_i32(opp_heap + offsets.opponent_side_chain[1], 1)

    def _tick_frame_during_wait(_sec: float) -> None:
        # Advance ONLY the real live buffer's frame_count (leave decoy static at 500)
        cur = backend.read_i32(live_slot_addr + offsets.frame_count)
        if cur is not None:
            backend.write_i32(live_slot_addr + offsets.frame_count, cur + 5)

    with backend:
        result = find_offsets(
            backend,
            offsets,
            radius_mb=16,
            verify_wait_sec=0.08,
            sleep_fn=_tick_frame_during_wait,
        )

    assert result.found is True
    assert result.method == "nearby_scan"
    assert result.player_data_rva == new_rva
    assert result.player_data_chain == (new_rva,) + offsets.player_data_pointer_chain[1:]
    assert result.opponent_side_rva == shifted_opp_rva
    assert result.verified_frame_1 == 1205
    assert result.verified_frame_2 == 1210
    assert result.p1_char_id == 16
    assert result.p2_char_id == 35
    assert result.pe_metadata is not None
    assert result.pe_metadata.timestamp == new_ts
    assert result.pe_metadata.image_size == new_size

    # Update INI with .bak backup and verify Tekken8MemoryReader reads live frame with updated offsets
    original_content = ini_copy.read_text(encoding="utf-8")
    backup_path, updated_offsets = update_memory_offsets_file(
        ini_copy,
        new_player_rva=result.player_data_rva,
        new_opponent_side_rva=result.opponent_side_rva,
        pe_timestamp=result.pe_metadata.timestamp,
        image_size=result.pe_metadata.image_size,
        create_backup=True,
    )

    assert backup_path is not None and backup_path.is_file()
    assert backup_path.name == "memory_offsets.ini.bak"
    assert backup_path.read_text(encoding="utf-8") == original_content

    reloaded = load_memory_offsets(ini_copy)
    assert reloaded.player_data_pointer_chain == (new_rva,) + offsets.player_data_pointer_chain[1:]
    assert reloaded.opponent_side_chain == (shifted_opp_rva,) + offsets.opponent_side_chain[1:]
    assert reloaded.pe_timestamp == new_ts
    assert reloaded.image_size == new_size
    assert updated_offsets.player_data_pointer_chain == reloaded.player_data_pointer_chain

    reader = Tekken8MemoryReader(reloaded, backend=backend)
    with reader:
        _pe, warn = reader.check_binary_version()
        assert warn is None
        snap = reader.read_frame()
        assert snap is not None
        assert snap["frame_count"] == 1210
        assert snap["p1_char_name"] == "Leo"
        assert snap["p2_char_name"] == "Heihachi"


def test_aob_signature_scan_with_wildcards_and_rip_relative_resolution() -> None:
    """Verify Priority 1 .text AoB pattern scan with wildcards and RIP-relative RVA decoding."""
    offsets = load_memory_offsets(DEFAULT_OFFSETS_PATH)
    target_rva = 0x95C8800
    instr_rva = 0x2040
    instr_len = 7
    disp32 = target_rva - (instr_rva + instr_len)

    # x64: mov rax, [rip + disp32] ; test rax, rax ; jz +0x12
    code_bytes = b"\x48\x8B\x05" + struct.pack("<i", disp32) + b"\x48\x85\xC0\x74\x12"
    pattern = "48 8B 05 ?? ?? ?? ?? 48 85 C0 74 ??"
    assert len(parse_aob_pattern(pattern)) == len(code_bytes)
    assert decode_rip_relative_rva(instr_rva, code_bytes, rip_disp_offset=3, instr_len=7) == target_rva

    backend = MockMemoryBackend()
    backend.write_pe_header(
        timestamp=0x6B999999,
        image_size=0xA900000,
        sections=[
            (".text", 0x1000, 0x4000, IMAGE_SCN_MEM_READ | IMAGE_SCN_MEM_EXECUTE),
            (".data", 0x9500000, 0x200000, IMAGE_SCN_MEM_READ | IMAGE_SCN_MEM_WRITE),
        ],
    )
    base = backend.get_module_base()
    backend.write_u64(base + offsets.player_data_pointer_chain[0], 0)

    text_buf = bytearray(0x4000)
    text_offset = instr_rva - 0x1000
    text_buf[text_offset : text_offset + len(code_bytes)] = code_bytes
    backend.write_region(base + 0x1000, text_buf)

    live_slot_addr = _setup_chain_and_ring_buffer(
        backend,
        offsets,
        root_rva=target_rva,
        heap_base=0x60000000,
        frame_count=2000,
    )

    def _tick(_sec: float) -> None:
        backend.write_i32(live_slot_addr + offsets.frame_count, 2004)

    with backend:
        pe_meta = backend.read_pe_metadata()
        hits, scanned = scan_aob_in_text_sections(backend, pe_meta, pattern)
        assert scanned == 0x4000
        assert (instr_rva, target_rva) in hits

        result = find_offsets(
            backend,
            offsets,
            aob_pattern=pattern,
            verify_wait_sec=0.08,
            sleep_fn=_tick,
        )

    assert result.found is True
    assert result.method == "aob_signature"
    assert result.player_data_rva == target_rva
    assert result.verified_frame_1 == 2000
    assert result.verified_frame_2 == 2004


def test_cli_run_find_offsets_and_help_commands(tmp_path: Path, capsys) -> None:
    """Verify CLI --help for find-offsets / probe --debug and end-to-end run_find_offsets --write."""
    help_find = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "cli.py"), "find-offsets", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--offsets" in help_find.stdout
    assert "--write" in help_find.stdout
    assert "--radius-mb" in help_find.stdout

    help_probe = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "cli.py"), "probe", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--debug" in help_probe.stdout

    # End-to-end run_find_offsets(--write) using an auto-ticking MockMemoryBackend
    ini_copy = tmp_path / "memory_offsets.ini"
    shutil.copy2(DEFAULT_OFFSETS_PATH, ini_copy)
    offsets = load_memory_offsets(ini_copy)
    new_rva = 0x95B4800

    class _AutoTickingMockBackend(MockMemoryBackend):
        def __init__(self) -> None:
            super().__init__()
            self.tick_addr: int | None = None
            self._fc_reads = 0

        def read_i32(self, address: int) -> int | None:
            val = super().read_i32(address)
            if self.tick_addr is not None and address == self.tick_addr and val is not None:
                self._fc_reads += 1
                if self._fc_reads >= 2:
                    return val + 4
            return val

    mock = _AutoTickingMockBackend()
    mock.write_pe_header(timestamp=0x6B777777, image_size=0xA810000)
    mock.write_u64(mock.get_module_base() + offsets.player_data_pointer_chain[0], 0)
    slot_addr = _setup_chain_and_ring_buffer(
        mock,
        offsets,
        root_rva=new_rva,
        heap_base=0x70000000,
        frame_count=300,
    )
    mock.tick_addr = slot_addr + offsets.frame_count

    exit_code = run_find_offsets(
        offsets_path=ini_copy,
        write=True,
        radius_mb=16,
        wait_ms=1,
        backend=mock,
    )
    captured = capsys.readouterr().out
    assert exit_code == 0
    assert f"0x{new_rva:x}" in captured
    assert "백업 파일 생성" in captured
    assert (tmp_path / "memory_offsets.ini.bak").is_file()
    assert load_memory_offsets(ini_copy).player_data_pointer_chain[0] == new_rva
