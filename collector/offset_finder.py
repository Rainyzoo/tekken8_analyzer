"""Read-only offset auto-finder for Tekken 8 patch updates (AoB + live pointer-chain scan).

Strictly read-only: uses only MemoryBackend read operations (ReadProcessMemory on Windows).
Priority 1: AoB / code signature scan in executable PE sections (.text) with RIP-relative decoding.
Priority 2: Progressive 8-byte aligned pointer-chain scan around the previous RVA and PE data sections,
            verified by 32-slot rollback ring buffer frame_count progression and valid P1/P2 character IDs.
"""

from __future__ import annotations

from dataclasses import dataclass
import struct
import time
from typing import Any, Callable

from collector.memory_reader import (
    MAX_VALID_POINTER,
    MemoryBackend,
    PEMetadata,
    PESection,
)
from collector.offsets import MemoryOffsets

MIN_VALID_HEAP_POINTER = 0x10000
DEFAULT_SCAN_CHUNK_BYTES = 1024 * 1024  # 1MB chunk reads
MIN_FRAME_COUNT = 1
MAX_FRAME_COUNT = 10_000_000
MAX_FRAME_ADVANCE_PER_CHECK = 240
VALID_CHAR_ID_MAX = 80
DUMMY_CHAR_ID = 116


@dataclass(frozen=True)
class OffsetScanResult:
    """Result returned by find_offsets()."""

    found: bool
    method: str
    player_data_rva: int | None = None
    player_data_chain: tuple[int, ...] = ()
    opponent_side_rva: int | None = None
    opponent_side_chain: tuple[int, ...] = ()
    pe_metadata: PEMetadata | None = None
    verified_frame_1: int | None = None
    verified_frame_2: int | None = None
    p1_char_id: int | None = None
    p2_char_id: int | None = None
    candidates_checked: int = 0
    bytes_scanned: int = 0
    logs: tuple[str, ...] = ()


def parse_aob_pattern(pattern: str) -> list[int | None]:
    """Parse an AoB hex byte pattern string (supporting '?' / '??' wildcards)."""
    tokens = [tok.strip() for tok in pattern.strip().split() if tok.strip()]
    if not tokens:
        raise ValueError("Empty AoB pattern.")
    parsed: list[int | None] = []
    for tok in tokens:
        if tok in ("?", "??"):
            parsed.append(None)
        else:
            val = int(tok, 16)
            if not (0 <= val <= 0xFF):
                raise ValueError(f"Byte out of range in AoB pattern: {tok!r}")
            parsed.append(val)
    return parsed


def _find_pattern_offsets(data: bytes, pattern: list[int | None]) -> list[int]:
    """Return all byte offsets in `data` matching wildcard `pattern`."""
    pat_len = len(pattern)
    if pat_len == 0 or len(data) < pat_len:
        return []

    # Pick the longest contiguous non-wildcard anchor to accelerate bytes.find()
    best_start = -1
    best_len = 0
    cur_start = -1
    cur_len = 0
    for idx, b in enumerate(pattern):
        if b is not None:
            if cur_start < 0:
                cur_start = idx
                cur_len = 1
            else:
                cur_len += 1
            if cur_len > best_len:
                best_start = cur_start
                best_len = cur_len
        else:
            cur_start = -1
            cur_len = 0

    if best_len == 0:
        return list(range(0, len(data) - pat_len + 1))

    anchor = bytes(pattern[best_start : best_start + best_len])  # type: ignore[arg-type]
    non_wildcards = [(i, b) for i, b in enumerate(pattern) if b is not None]

    matches: list[int] = []
    search_from = best_start
    limit = len(data) - pat_len + best_start
    while search_from <= limit:
        pos = data.find(anchor, search_from)
        if pos < 0:
            break
        base_off = pos - best_start
        if base_off + pat_len <= len(data):
            matched = True
            for rel_i, expected in non_wildcards:
                if data[base_off + rel_i] != expected:
                    matched = False
                    break
            if matched:
                matches.append(base_off)
        search_from = pos + 1
    return matches


def decode_rip_relative_rva(
    instr_rva: int,
    instr_bytes: bytes,
    rip_disp_offset: int = 3,
    instr_len: int = 7,
) -> int | None:
    """Decode x64 RIP-relative target RVA from instruction bytes."""
    if rip_disp_offset < 0 or rip_disp_offset + 4 > len(instr_bytes):
        return None
    disp32 = struct.unpack_from("<i", instr_bytes, rip_disp_offset)[0]
    target_rva = int(instr_rva) + int(instr_len) + int(disp32)
    return target_rva if target_rva > 0 else None


def scan_aob_in_text_sections(
    backend: MemoryBackend,
    pe_meta: PEMetadata | None,
    pattern: str,
    *,
    rip_disp_offset: int = 3,
    instr_len: int = 7,
    chunk_size: int = DEFAULT_SCAN_CHUNK_BYTES,
) -> tuple[list[tuple[int, int]], int]:
    """Scan executable PE sections (.text) for an AoB signature and decode RIP-relative RVAs.

    Returns ([(instr_rva, target_rva), ...], bytes_scanned).
    """
    parsed_pat = parse_aob_pattern(pattern)
    base = backend.get_module_base()
    if base <= 0 or not backend.is_attached():
        return [], 0

    exec_sections: list[PESection] = []
    if pe_meta is not None:
        exec_sections = [
            sec for sec in pe_meta.sections if sec.is_executable or sec.name.lower() == ".text"
        ]
    if not exec_sections:
        return [], 0

    pat_len = len(parsed_pat)
    overlap = max(pat_len, instr_len) - 1
    hits: list[tuple[int, int]] = []
    seen_targets: set[tuple[int, int]] = set()
    bytes_scanned = 0

    for sec in exec_sections:
        sec_rva = sec.virtual_address
        sec_size = sec.size
        if sec_size < pat_len:
            continue

        chunks = backend.iter_readable_chunks(
            base + sec_rva, sec_size, chunk_size=chunk_size
        )
        prev_tail_addr: int | None = None
        prev_tail = b""

        for chunk_addr, chunk_data in chunks:
            bytes_scanned += len(chunk_data)
            if (
                overlap > 0
                and prev_tail
                and prev_tail_addr is not None
                and prev_tail_addr + len(prev_tail) == chunk_addr
            ):
                buf = prev_tail + chunk_data
                buf_start_addr = prev_tail_addr
            else:
                buf = chunk_data
                buf_start_addr = chunk_addr

            for rel_off in _find_pattern_offsets(buf, parsed_pat):
                instr_addr = buf_start_addr + rel_off
                instr_rva = instr_addr - base
                if rel_off + max(instr_len, rip_disp_offset + 4) <= len(buf):
                    slice_bytes = buf[rel_off : rel_off + max(instr_len, rip_disp_offset + 4)]
                else:
                    raw = backend.read_bytes(instr_addr, max(instr_len, rip_disp_offset + 4))
                    if raw is None:
                        continue
                    slice_bytes = raw
                target_rva = decode_rip_relative_rva(
                    instr_rva,
                    slice_bytes,
                    rip_disp_offset=rip_disp_offset,
                    instr_len=instr_len,
                )
                if target_rva is not None:
                    pair = (instr_rva, target_rva)
                    if pair not in seen_targets:
                        seen_targets.add(pair)
                        hits.append(pair)

            if overlap > 0 and len(chunk_data) >= overlap:
                prev_tail = chunk_data[-overlap:]
                prev_tail_addr = chunk_addr + len(chunk_data) - overlap
            else:
                prev_tail = chunk_data
                prev_tail_addr = chunk_addr

    return hits, bytes_scanned


def _is_valid_char_id(cid: int | None) -> bool:
    if cid is None:
        return False
    return (0 <= cid <= VALID_CHAR_ID_MAX) or cid == DUMMY_CHAR_ID


def _read_ring_buffer_max_frame(
    backend: MemoryBackend, player_data_base: int, offsets: MemoryOffsets
) -> tuple[int, int] | None:
    """Read all rollback ring-buffer slots and return (best_slot_addr, max_frame_count)."""
    slot_count = max(1, int(offsets.rollback_slot_count))
    stride = int(offsets.rollback_frame_offset)
    fc_off = int(offsets.frame_count)
    if stride <= 0 or player_data_base < MIN_VALID_HEAP_POINTER:
        return None

    best_slot_addr = 0
    best_fc = -1
    for idx in range(slot_count):
        slot_addr = player_data_base + idx * stride
        if slot_addr <= 0 or slot_addr > MAX_VALID_POINTER:
            return None
        fc = backend.read_i32(slot_addr + fc_off)
        if fc is None or fc < 0 or fc > MAX_FRAME_COUNT:
            # In a valid rollback ring buffer, slots should be readable non-negative ints
            if idx == 0:
                return None
            continue
        if fc > best_fc:
            best_fc = fc
            best_slot_addr = slot_addr

    if best_fc < MIN_FRAME_COUNT or best_slot_addr <= 0:
        return None
    return best_slot_addr, best_fc


def _follow_inner_chain(
    backend: MemoryBackend,
    first_ptr: int,
    inner_chain: tuple[int, ...],
) -> int | None:
    """Follow remaining pointer offsets starting from an already-dereferenced root pointer."""
    addr = int(first_ptr)
    if addr < MIN_VALID_HEAP_POINTER or addr > MAX_VALID_POINTER:
        return None
    for off in inner_chain:
        target = addr + int(off)
        if target <= 0 or target > MAX_VALID_POINTER:
            return None
        nxt = backend.read_u64(target)
        if nxt is None or nxt < MIN_VALID_HEAP_POINTER or nxt > MAX_VALID_POINTER:
            return None
        addr = nxt
    return addr


def verify_player_data_candidate(
    backend: MemoryBackend,
    offsets: MemoryOffsets,
    candidate_rva: int,
    *,
    first_ptr: int | None = None,
    verify_wait_sec: float = 0.08,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any] | None:
    """Verify a candidate player_data_pointer_offset RVA against live ring-buffer invariants."""
    chain = offsets.player_data_pointer_chain
    if not chain:
        return None
    base = backend.get_module_base()
    if base <= 0:
        return None

    root_ptr = first_ptr
    if root_ptr is None:
        root_ptr = backend.read_u64(base + int(candidate_rva))
        if root_ptr is None or root_ptr < MIN_VALID_HEAP_POINTER or root_ptr > MAX_VALID_POINTER:
            return None

    player_data_base = _follow_inner_chain(backend, root_ptr, chain[1:])
    if player_data_base is None:
        return None

    # 1st read: check ring buffer frame_count, P1/P2 char_id, move_id, recovery
    first_slot = _read_ring_buffer_max_frame(backend, player_data_base, offsets)
    if first_slot is None:
        return None
    slot_addr_1, fc_1 = first_slot

    p2_off = int(offsets.p2_data_offset)
    char_id_off = offsets.get_player_field("char_id", 0x168)
    move_id_off = offsets.get_player_field("move_id", 0x550)
    recovery_off = offsets.get_player_field("recovery", 0x5E4)
    if char_id_off is None or move_id_off is None or recovery_off is None:
        return None

    p1_cid = backend.read_i32(slot_addr_1 + int(char_id_off))
    p2_cid = backend.read_i32(slot_addr_1 + p2_off + int(char_id_off))
    if not (_is_valid_char_id(p1_cid) and _is_valid_char_id(p2_cid)):
        return None

    p1_mid = backend.read_i32(slot_addr_1 + int(move_id_off))
    p2_mid = backend.read_i32(slot_addr_1 + p2_off + int(move_id_off))
    p1_rec = backend.read_i32(slot_addr_1 + int(recovery_off))
    p2_rec = backend.read_i32(slot_addr_1 + p2_off + int(recovery_off))
    if None in (p1_mid, p2_mid, p1_rec, p2_rec):
        return None
    if not (0 <= int(p1_mid) <= 100_000 and 0 <= int(p2_mid) <= 100_000):
        return None
    if not (-1 <= int(p1_rec) <= 2_000 and -1 <= int(p2_rec) <= 2_000):
        return None

    # 2nd read after brief wait (~80ms): verify live Practice/Replay frame_count is advancing
    if verify_wait_sec > 0:
        sleep_fn(verify_wait_sec)

    # Re-resolve chain in case pointer was transient, then verify frame progression
    refreshed_root = backend.read_u64(base + int(candidate_rva))
    if refreshed_root is None or refreshed_root < MIN_VALID_HEAP_POINTER:
        return None
    refreshed_base = _follow_inner_chain(backend, refreshed_root, chain[1:])
    if refreshed_base is None:
        return None

    second_slot = _read_ring_buffer_max_frame(backend, refreshed_base, offsets)
    if second_slot is None:
        return None
    _slot_addr_2, fc_2 = second_slot
    if not (fc_2 > fc_1 and (fc_2 - fc_1) <= MAX_FRAME_ADVANCE_PER_CHECK):
        return None

    return {
        "rva": int(candidate_rva),
        "chain": (int(candidate_rva),) + tuple(chain[1:]),
        "player_data_base": refreshed_base,
        "frame_1": int(fc_1),
        "frame_2": int(fc_2),
        "p1_char_id": int(p1_cid),
        "p2_char_id": int(p2_cid),
    }


def _check_opponent_side_rva(
    backend: MemoryBackend,
    candidate_rva: int,
    inner_chain: tuple[int, ...],
) -> bool:
    """Return True if candidate_rva + inner_chain dereferences through valid aligned 64-bit pointers to 0 or 1."""
    base = backend.get_module_base()
    if base <= 0 or candidate_rva <= 0:
        return False
    if not inner_chain:
        val = backend.read_i32(base + int(candidate_rva))
        return val in (0, 1)
    first_ptr = backend.read_u64(base + int(candidate_rva))
    if (
        first_ptr is None
        or first_ptr < MIN_VALID_HEAP_POINTER
        or first_ptr > MAX_VALID_POINTER
        or (first_ptr & 0x7) != 0
    ):
        return False
    parent = _follow_inner_chain(backend, first_ptr, inner_chain[:-1])
    if parent is None or (parent & 0x7) != 0:
        return False
    val = backend.read_i32(parent + int(inner_chain[-1]))
    return val in (0, 1)


def _subtract_intervals(
    target: tuple[int, int], covered: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    """Return sub-intervals of `target` not already covered by `covered`."""
    pending = [target]
    for cov_start, cov_end in covered:
        next_pending: list[tuple[int, int]] = []
        for s, e in pending:
            if cov_end <= s or cov_start >= e:
                next_pending.append((s, e))
            else:
                if s < cov_start:
                    next_pending.append((s, cov_start))
                if cov_end < e:
                    next_pending.append((cov_end, e))
        pending = next_pending
    return [(s, e) for s, e in pending if e > s]


def _build_scan_stages(
    old_rva: int,
    radius_mb: int,
    pe_meta: PEMetadata | None,
) -> list[tuple[str, list[tuple[int, int]]]]:
    """Build progressive deduplicated RVA scan stages: +-4MB -> +-radius_mb -> PE data sections."""
    max_rva = (
        pe_meta.image_size
        if pe_meta is not None and pe_meta.image_size > 0
        else old_rva + max(radius_mb, 16) * 1024 * 1024
    )
    min_rva = 0x1000
    covered: list[tuple[int, int]] = []
    stages: list[tuple[str, list[tuple[int, int]]]] = []

    def _add_stage(label: str, raw_ranges: list[tuple[int, int]]) -> None:
        stage_ranges: list[tuple[int, int]] = []
        for start, end in raw_ranges:
            cs = max(min_rva, int(start)) & ~0x7
            ce = min(max_rva, int(end))
            if ce <= cs:
                continue
            for seg in _subtract_intervals((cs, ce), covered):
                stage_ranges.append(seg)
                covered.append(seg)
        if stage_ranges:
            stages.append((label, stage_ranges))

    near_mb = min(4, max(1, int(radius_mb)))
    near_bytes = near_mb * 1024 * 1024
    _add_stage(
        f"nearby_±{near_mb}MB",
        [(old_rva - near_bytes, old_rva + near_bytes)],
    )

    if int(radius_mb) > near_mb:
        rad_bytes = int(radius_mb) * 1024 * 1024
        _add_stage(
            f"nearby_±{int(radius_mb)}MB",
            [(old_rva - rad_bytes, old_rva + rad_bytes)],
        )

    if pe_meta is not None:
        data_ranges: list[tuple[int, int]] = []
        for sec in pe_meta.sections:
            if sec.is_executable:
                continue
            if (sec.is_readable and sec.is_writable) or sec.name.lower() in (
                ".data",
                ".bss",
                ".rdata",
            ):
                if sec.size >= 8:
                    data_ranges.append((sec.virtual_address, sec.virtual_address + sec.size))
        _add_stage("pe_data_sections", data_ranges)

    return stages


def _resolve_opponent_side_after_hit(
    backend: MemoryBackend,
    offsets: MemoryOffsets,
    old_player_rva: int,
    new_player_rva: int,
    logs: list[str],
) -> tuple[int | None, tuple[int, ...]]:
    """Check shifted opponent_side RVA (+delta and nearby +-64KB) for valid 64-bit pointer + 0/1 value."""
    opp_chain = offsets.opponent_side_chain
    if not opp_chain:
        return None, ()
    old_opp_rva = int(opp_chain[0])
    inner = tuple(opp_chain[1:])
    base = backend.get_module_base()

    delta = int(new_player_rva) - int(old_player_rva)
    if delta != 0:
        shifted_rva = old_opp_rva + delta
        delta_str = f"{'+' if delta >= 0 else '-'}0x{abs(delta):x}"
        if shifted_rva > 0 and _check_opponent_side_rva(backend, shifted_rva, inner):
            logs.append(
                f"[opponent_side] 동일 델타({delta_str}) 적용 RVA 0x{shifted_rva:x} 검증 통과 "
                "(유효 64비트 포인터 및 +0x4=0/1 확인)"
            )
            return shifted_rva, (shifted_rva,) + inner

        # Nearby +-64KB scan around shifted_rva if exact delta missed by a few bytes/pages
        near_radius = 64 * 1024
        scan_start = max(0x1000, shifted_rva - near_radius) & ~0x7
        scan_end = shifted_rva + near_radius
        nearby_hits: list[int] = []
        for chunk_addr, chunk_data in backend.iter_readable_chunks(
            base + scan_start, scan_end - scan_start, chunk_size=near_radius * 2
        ):
            chunk_rva = chunk_addr - base
            align_pad = (-chunk_rva) & 0x7
            usable = ((len(chunk_data) - align_pad) // 8) * 8
            if usable < 8:
                continue
            mv = memoryview(chunk_data)[align_pad : align_pad + usable]
            for idx, (ptr_val,) in enumerate(struct.iter_unpack("<Q", mv)):
                if (
                    ptr_val < MIN_VALID_HEAP_POINTER
                    or ptr_val > MAX_VALID_POINTER
                    or (ptr_val & 0x7) != 0
                ):
                    continue
                cand_rva = chunk_rva + align_pad + idx * 8
                if cand_rva == shifted_rva:
                    continue
                if _check_opponent_side_rva(backend, cand_rva, inner):
                    nearby_hits.append(cand_rva)
                    if len(nearby_hits) > 3:
                        break
            if len(nearby_hits) > 3:
                break

        if len(nearby_hits) == 1:
            best_rva = nearby_hits[0]
            logs.append(
                f"[opponent_side] 델타 근방(±64KB) 유일 후보 RVA 0x{best_rva:x} 검증 통과 "
                "(유효 64비트 포인터 및 +0x4=0/1 확인)"
            )
            return best_rva, (best_rva,) + inner

    if _check_opponent_side_rva(backend, old_opp_rva, inner):
        logs.append(f"[opponent_side] 기존 RVA 0x{old_opp_rva:x} 유지 (유효 포인터 및 0/1 값 확인)")
        return old_opp_rva, tuple(opp_chain)

    logs.append(
        "[opponent_side] 자동 확정 불가 (기존 값 유지 — reader가 1P 기본값으로 안전 동작, 필요 시 수동 확인)"
    )
    return None, ()


def find_offsets(
    backend: MemoryBackend,
    offsets: MemoryOffsets,
    *,
    radius_mb: int = 16,
    verify_wait_sec: float = 0.08,
    aob_pattern: str | None = None,
    aob_rip_offset: int = 3,
    aob_instr_len: int = 7,
    chunk_size: int = DEFAULT_SCAN_CHUNK_BYTES,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> OffsetScanResult:
    """Locate updated Tekken 8 player_data_pointer_offset RVA in strictly read-only mode."""
    logs: list[str] = []
    if not backend.is_attached():
        raise RuntimeError("MemoryBackend must be attached before calling find_offsets().")

    base = backend.get_module_base()
    pe_meta = backend.read_pe_metadata()
    if pe_meta is not None:
        sec_summary = ", ".join(
            f"{s.name}@0x{s.virtual_address:x}({s.size // 1024}KB)"
            for s in pe_meta.sections[:8]
        )
        logs.append(
            f"[PE] base=0x{base:X}, timestamp=0x{pe_meta.timestamp:x}, "
            f"image_size=0x{pe_meta.image_size:x}, sections=[{sec_summary}]"
        )
    else:
        logs.append(f"[PE] base=0x{base:X}, PE 헤더 파싱 불가 (범위 스캔으로 진행)")

    if not offsets.player_data_pointer_chain:
        logs.append("[오류] memory_offsets.ini에 player_data_pointer_offset 체인이 없습니다.")
        return OffsetScanResult(
            found=False,
            method="not_found",
            pe_metadata=pe_meta,
            logs=tuple(logs),
        )

    old_rva = int(offsets.player_data_pointer_chain[0])
    inner_chain = tuple(offsets.player_data_pointer_chain[1:])
    candidates_checked = 0
    bytes_scanned = 0

    # Quick check: does the existing RVA already point to a live ticking Practice/Replay session?
    candidates_checked += 1
    existing_hit = verify_player_data_candidate(
        backend,
        offsets,
        old_rva,
        verify_wait_sec=verify_wait_sec,
        sleep_fn=sleep_fn,
    )
    if existing_hit is not None:
        logs.append(
            f"[기존 오프셋] RVA 0x{old_rva:x}가 이미 정상 동작 중 "
            f"(frame {existing_hit['frame_1']} -> {existing_hit['frame_2']}, "
            f"P1 char={existing_hit['p1_char_id']}, P2 char={existing_hit['p2_char_id']})"
        )
        opp_rva, opp_chain = _resolve_opponent_side_after_hit(
            backend, offsets, old_rva, old_rva, logs
        )
        return OffsetScanResult(
            found=True,
            method="existing_rva",
            player_data_rva=existing_hit["rva"],
            player_data_chain=existing_hit["chain"],
            opponent_side_rva=opp_rva,
            opponent_side_chain=opp_chain,
            pe_metadata=pe_meta,
            verified_frame_1=existing_hit["frame_1"],
            verified_frame_2=existing_hit["frame_2"],
            p1_char_id=existing_hit["p1_char_id"],
            p2_char_id=existing_hit["p2_char_id"],
            candidates_checked=candidates_checked,
            bytes_scanned=bytes_scanned,
            logs=tuple(logs),
        )

    # Priority 1: AoB / code signature scan in executable .text sections (if provided)
    sig_section = offsets.raw_sections.get("Signatures", {})
    configured_aob = aob_pattern
    if configured_aob:
        rip_off_raw = sig_section.get("player_data_rip_offset")
        inst_len_raw = sig_section.get("player_data_instr_len")
        rip_off = int(rip_off_raw[0]) if rip_off_raw else int(aob_rip_offset)
        inst_len = int(inst_len_raw[0]) if inst_len_raw else int(aob_instr_len)
        logs.append(f"[1순위 AoB] .text 코드 시그니처 스캔 시작: {configured_aob}")
        aob_hits, scanned = scan_aob_in_text_sections(
            backend,
            pe_meta,
            configured_aob,
            rip_disp_offset=rip_off,
            instr_len=inst_len,
            chunk_size=chunk_size,
        )
        bytes_scanned += scanned
        logs.append(f"[1순위 AoB] .text {scanned / (1024 * 1024):.2f}MB 스캔 -> 후보 {len(aob_hits)}건")
        for instr_rva, target_rva in aob_hits:
            candidates_checked += 1
            hit = verify_player_data_candidate(
                backend,
                offsets,
                target_rva,
                verify_wait_sec=verify_wait_sec,
                sleep_fn=sleep_fn,
            )
            if hit is not None:
                logs.append(
                    f"[1순위 AoB] 성공! instr=0x{instr_rva:x} -> RVA 0x{target_rva:x} "
                    f"(frame {hit['frame_1']} -> {hit['frame_2']}, "
                    f"P1 char={hit['p1_char_id']}, P2 char={hit['p2_char_id']})"
                )
                opp_rva, opp_chain = _resolve_opponent_side_after_hit(
                    backend, offsets, old_rva, target_rva, logs
                )
                return OffsetScanResult(
                    found=True,
                    method="aob_signature",
                    player_data_rva=hit["rva"],
                    player_data_chain=hit["chain"],
                    opponent_side_rva=opp_rva,
                    opponent_side_chain=opp_chain,
                    pe_metadata=pe_meta,
                    verified_frame_1=hit["frame_1"],
                    verified_frame_2=hit["frame_2"],
                    p1_char_id=hit["p1_char_id"],
                    p2_char_id=hit["p2_char_id"],
                    candidates_checked=candidates_checked,
                    bytes_scanned=bytes_scanned,
                    logs=tuple(logs),
                )
        logs.append("[1순위 AoB] 시그니처 후보 검증 실패 -> 2순위 라이브 포인터 체인 스캔으로 전환")
    else:
        logs.append(
            "[1순위 AoB] 고정 player_data 코드 시그니처 미설정 "
            "(T8-FrameOfDestruction 동일 방식: 2순위 라이브 포인터 체인 스캔으로 진행)"
        )

    # Priority 2: Progressive nearby + PE data section live pointer-chain scan
    stages = _build_scan_stages(old_rva, radius_mb, pe_meta)
    failed_root_ptrs: set[int] = set()

    for stage_label, ranges in stages:
        stage_bytes = 0
        stage_candidates = 0
        for rva_start, rva_end in ranges:
            chunks = backend.iter_readable_chunks(
                base + rva_start,
                rva_end - rva_start,
                chunk_size=chunk_size,
            )
            for chunk_addr, chunk_data in chunks:
                stage_bytes += len(chunk_data)
                bytes_scanned += len(chunk_data)

                chunk_rva = chunk_addr - base
                align_pad = (-chunk_rva) & 0x7
                usable_len = ((len(chunk_data) - align_pad) // 8) * 8
                if usable_len < 8:
                    continue

                mv = memoryview(chunk_data)[align_pad : align_pad + usable_len]
                for idx, (val,) in enumerate(struct.iter_unpack("<Q", mv)):
                    if (
                        val < MIN_VALID_HEAP_POINTER
                        or val > MAX_VALID_POINTER
                        or (val & 0x7) != 0
                    ):
                        continue
                    if val in failed_root_ptrs:
                        continue
                    # Quick reject pointers pointing inside module PE header itself
                    if base <= val < base + 0x1000:
                        continue

                    cand_rva = chunk_rva + align_pad + idx * 8
                    if cand_rva == old_rva:
                        continue

                    # Fast pre-check: follow inner chain before running sleep-based verification
                    player_base = _follow_inner_chain(backend, val, inner_chain)
                    if player_base is None:
                        failed_root_ptrs.add(val)
                        continue

                    candidates_checked += 1
                    stage_candidates += 1
                    hit = verify_player_data_candidate(
                        backend,
                        offsets,
                        cand_rva,
                        first_ptr=val,
                        verify_wait_sec=verify_wait_sec,
                        sleep_fn=sleep_fn,
                    )
                    if hit is not None:
                        method = (
                            "data_section_scan"
                            if stage_label == "pe_data_sections"
                            else "nearby_scan"
                        )
                        delta = cand_rva - old_rva
                        delta_str = f"{'+' if delta >= 0 else '-'}0x{abs(delta):x}"
                        logs.append(
                            f"[2순위 {stage_label}] 성공! RVA 0x{cand_rva:x} "
                            f"(기존 대비 Δ={delta_str}, "
                            f"frame {hit['frame_1']} -> {hit['frame_2']}, "
                            f"P1 char={hit['p1_char_id']}, P2 char={hit['p2_char_id']})"
                        )
                        opp_rva, opp_chain = _resolve_opponent_side_after_hit(
                            backend, offsets, old_rva, cand_rva, logs
                        )
                        return OffsetScanResult(
                            found=True,
                            method=method,
                            player_data_rva=hit["rva"],
                            player_data_chain=hit["chain"],
                            opponent_side_rva=opp_rva,
                            opponent_side_chain=opp_chain,
                            pe_metadata=pe_meta,
                            verified_frame_1=hit["frame_1"],
                            verified_frame_2=hit["frame_2"],
                            p1_char_id=hit["p1_char_id"],
                            p2_char_id=hit["p2_char_id"],
                            candidates_checked=candidates_checked,
                            bytes_scanned=bytes_scanned,
                            logs=tuple(logs),
                        )
                    failed_root_ptrs.add(val)

        logs.append(
            f"[2순위 {stage_label}] {stage_bytes / (1024 * 1024):.2f}MB 스캔 완료 "
            f"(체인 통과 후보 {stage_candidates}건 검증 — 일치 없음)"
        )

    logs.append(
        "[실패] 유효한 player_data_pointer_offset을 찾지 못했습니다. "
        "연습 모드에 진입해 캐릭터가 움직이는 상태인지 확인하거나 --radius-mb 값을 늘려 재시도하세요."
    )
    return OffsetScanResult(
        found=False,
        method="not_found",
        pe_metadata=pe_meta,
        candidates_checked=candidates_checked,
        bytes_scanned=bytes_scanned,
        logs=tuple(logs),
    )
