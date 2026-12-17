"""Non-invasive read-only memory reader for Tekken 8 (Polaris-Win64-Shipping.exe).

Strictly read-only: on Windows uses only OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION),
module enumeration, and ReadProcessMemory. Never calls WriteProcessMemory or performs DLL injection.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import ctypes
import math
import struct
import sys
from typing import Any

from collector.offsets import DEFAULT_PROCESS_NAME, MemoryOffsets
from parser.turn_extractor import (
    FLAG_ATTACK,
    FLAG_BLOCKSTUN,
    FLAG_COUNTER,
    FLAG_CROUCH,
    FLAG_GUARD,
    FLAG_HITSTUN,
    FLAG_NONE,
    FLAG_STEP_CCW,
    FLAG_STEP_CW,
)

# Standardized dictionary payload returned by Tekken8MemoryReader.read_frame()
FrameSnapshot = dict[str, Any]

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_READ_ACCESS = PROCESS_VM_READ | PROCESS_QUERY_INFORMATION

TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010

MAX_VALID_POINTER = 0x00007FFFFFFFFFFF
DEFAULT_MAX_HP = 180

# MoveInfoEnums::CharacterCodes from T8-FrameOfDestruction
CHARACTER_ID_MAP: dict[int, str] = {
    0: "Paul",
    1: "Law",
    2: "King",
    3: "Yoshimitsu",
    4: "Hwoarang",
    5: "Xiaoyu",
    6: "Jin",
    7: "Bryan",
    8: "Kazuya",
    9: "Steve",
    10: "Jack-8",
    11: "Asuka",
    12: "Devil Jin",
    13: "Feng",
    14: "Lili",
    15: "Dragunov",
    16: "Leo",
    17: "Lars",
    18: "Alisa",
    19: "Claudio",
    20: "Shaheen",
    21: "Nina",
    22: "Lee",
    23: "Kuma",
    24: "Panda",
    25: "Zafina",
    26: "Leroy",
    27: "Jun",
    28: "Reina",
    29: "Azucena",
    30: "Victor",
    31: "Raven",
    33: "Eddy",
    34: "Lidia",
    35: "Heihachi",
    36: "Clive",
    37: "Anna",
    38: "Fahkumram",
    39: "Armor King",
    40: "Miary Zo",
    41: "Kunimitsu",
    116: "Dummy",
}

UNIVERSAL_IDLE_MOVE_IDS: frozenset[int] = frozenset({0, 32769, 32770})

# MoveInfoEnums state constants
_CROUCH_SIMPLE_STATES = frozenset({5, 6, 7})
_BLOCK_HIT_OUTCOMES = frozenset({1, 2})
_CROUCH_HIT_OUTCOMES = frozenset({2, 11, 13, 15, 17, 19})
_COUNTER_HIT_OUTCOMES = frozenset({10, 11})
_NORMAL_HIT_OUTCOMES = frozenset({12, 13, 14, 15, 16, 17, 18, 19})
_ATTACK_TYPE_NON_ATTACK = frozenset({0, 12582912})  # NA, RECOVERING
_INPUT_UP_CODES = frozenset({0x100, 0x80, 0x200})   # u, ub, uf
_INPUT_DOWN_CODES = frozenset({4, 8, 2})            # d, df, db


class MemoryBackend(ABC):
    """Cross-platform abstract read-only process memory backend."""

    @abstractmethod
    def attach(self) -> None:
        """Attach to target process in read-only mode."""

    @abstractmethod
    def close(self) -> None:
        """Release any open OS handles."""

    @abstractmethod
    def is_attached(self) -> bool:
        """Return True if currently attached to a target process/image."""

    @abstractmethod
    def get_module_base(self) -> int:
        """Return base virtual address of the target main executable module."""

    @abstractmethod
    def read_bytes(self, address: int, size: int) -> bytes | None:
        """Read `size` bytes starting at `address`, returning None on failure."""

    def read_u64(self, address: int) -> int | None:
        raw = self.read_bytes(address, 8)
        if raw is None or len(raw) != 8:
            return None
        return struct.unpack("<Q", raw)[0]

    def read_i32(self, address: int) -> int | None:
        raw = self.read_bytes(address, 4)
        if raw is None or len(raw) != 4:
            return None
        return struct.unpack("<i", raw)[0]

    def read_f32(self, address: int) -> float | None:
        raw = self.read_bytes(address, 4)
        if raw is None or len(raw) != 4:
            return None
        val = struct.unpack("<f", raw)[0]
        return val if math.isfinite(val) else None

    def read_f32_vec3(self, address: int) -> tuple[float, float, float] | None:
        raw = self.read_bytes(address, 12)
        if raw is None or len(raw) != 12:
            return None
        x, y, z = struct.unpack("<fff", raw)
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
            return None
        return (x, y, z)

    def __enter__(self) -> MemoryBackend:
        self.attach()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


class MockMemoryBackend(MemoryBackend):
    """In-memory synthetic backend for cross-platform unit tests and offline replay."""

    def __init__(self, module_base: int = 0x7FF725390000) -> None:
        self._module_base = int(module_base)
        self._attached = False
        self._regions: dict[int, bytearray] = {}

    def write_region(self, address: int, data: bytes | bytearray) -> None:
        """Register or overwrite a synthetic byte buffer at `address` (test helper only)."""
        addr = int(address)
        buf = bytearray(data)
        # If addr falls inside an existing region and fits, patch in place
        for base, existing in self._regions.items():
            end = base + len(existing)
            if base <= addr and addr + len(buf) <= end:
                off = addr - base
                existing[off : off + len(buf)] = buf
                return
        self._regions[addr] = buf

    def write_u64(self, address: int, value: int) -> None:
        self.write_region(address, struct.pack("<Q", int(value) & 0xFFFFFFFFFFFFFFFF))

    def write_i32(self, address: int, value: int) -> None:
        self.write_region(address, struct.pack("<i", int(value)))

    def write_f32(self, address: int, value: float) -> None:
        self.write_region(address, struct.pack("<f", float(value)))

    def write_f32_vec3(self, address: int, x: float, y: float, z: float) -> None:
        self.write_region(address, struct.pack("<fff", float(x), float(y), float(z)))

    def attach(self) -> None:
        self._attached = True

    def close(self) -> None:
        self._attached = False

    def is_attached(self) -> bool:
        return self._attached

    def get_module_base(self) -> int:
        return self._module_base

    def read_bytes(self, address: int, size: int) -> bytes | None:
        if not self._attached:
            return None
        addr = int(address)
        length = int(size)
        if addr <= 0 or length < 0:
            return None
        if length == 0:
            return b""
        for base, buf in self._regions.items():
            end = base + len(buf)
            if base <= addr and addr + length <= end:
                off = addr - base
                return bytes(buf[off : off + length])
        return None


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


class _MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("th32ModuleID", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("GlblcntUsage", ctypes.c_uint32),
        ("ProccntUsage", ctypes.c_uint32),
        ("modBaseAddr", ctypes.c_void_p),
        ("modBaseSize", ctypes.c_uint32),
        ("hModule", ctypes.c_void_p),
        ("szModule", ctypes.c_wchar * 256),
        ("szExePath", ctypes.c_wchar * 260),
    ]


class WindowsProcessMemoryBackend(MemoryBackend):
    """Read-only Windows ctypes backend using OpenProcess(0x0410) + ReadProcessMemory."""

    def __init__(self, process_name: str = DEFAULT_PROCESS_NAME) -> None:
        self.process_name = process_name
        self.pid: int = 0
        self._handle: int | None = None
        self._module_base: int = 0
        self._kernel32: Any = None
        self._psapi: Any = None

    def _init_win32_apis(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError(
                "WindowsProcessMemoryBackend requires Windows (win32). "
                "Use MockMemoryBackend for Linux/macOS testing."
            )
        if self._kernel32 is not None:
            return

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p

        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = ctypes.c_int

        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = ctypes.c_int

        k32.Module32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MODULEENTRY32W)]
        k32.Module32FirstW.restype = ctypes.c_int

        k32.Module32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MODULEENTRY32W)]
        k32.Module32NextW.restype = ctypes.c_int

        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.OpenProcess.restype = ctypes.c_void_p

        k32.ReadProcessMemory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.ReadProcessMemory.restype = ctypes.c_int

        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        self._kernel32 = k32

        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.EnumProcessModules.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        psapi.EnumProcessModules.restype = ctypes.c_int

        psapi.GetModuleBaseNameW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint32,
        ]
        psapi.GetModuleBaseNameW.restype = ctypes.c_uint32
        self._psapi = psapi

    def _find_pid(self) -> int:
        k32 = self._kernel32
        invalid_handle = ctypes.c_void_p(-1).value
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == invalid_handle:
            err = ctypes.get_last_error()
            raise RuntimeError(f"CreateToolhelp32Snapshot(SNAPPROCESS) failed (WinError={err})")

        target_lower = self.process_name.lower()
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            if not k32.Process32FirstW(snap, ctypes.byref(entry)):
                return 0
            while True:
                if entry.szExeFile.lower() == target_lower:
                    return int(entry.th32ProcessID)
                if not k32.Process32NextW(snap, ctypes.byref(entry)):
                    break
        finally:
            k32.CloseHandle(snap)
        return 0

    def _find_module_base_toolhelp(self, pid: int) -> int:
        k32 = self._kernel32
        invalid_handle = ctypes.c_void_p(-1).value
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
        if not snap or snap == invalid_handle:
            return 0
        target_lower = self.process_name.lower()
        try:
            mod = _MODULEENTRY32W()
            mod.dwSize = ctypes.sizeof(_MODULEENTRY32W)
            if not k32.Module32FirstW(snap, ctypes.byref(mod)):
                return 0
            while True:
                if mod.szModule.lower() == target_lower:
                    return int(mod.modBaseAddr or 0)
                if not k32.Module32NextW(snap, ctypes.byref(mod)):
                    break
        finally:
            k32.CloseHandle(snap)
        return 0

    def _find_module_base_psapi(self, handle: int) -> int:
        psapi = self._psapi
        hmods = (ctypes.c_void_p * 1024)()
        needed = ctypes.c_uint32(0)
        if not psapi.EnumProcessModules(
            handle, hmods, ctypes.sizeof(hmods), ctypes.byref(needed)
        ):
            return 0
        count = min(1024, needed.value // ctypes.sizeof(ctypes.c_void_p))
        target_lower = self.process_name.lower()
        name_buf = ctypes.create_unicode_buffer(260)
        for i in range(count):
            hmod = hmods[i]
            if not hmod:
                continue
            length = psapi.GetModuleBaseNameW(handle, hmod, name_buf, 260)
            if length > 0 and name_buf.value.lower() == target_lower:
                return int(hmod)
        return int(hmods[0] or 0) if count > 0 else 0

    def attach(self) -> None:
        self._init_win32_apis()
        self.close()

        pid = self._find_pid()
        if pid <= 0:
            raise RuntimeError(
                f"프로세스 '{self.process_name}'를 찾을 수 없습니다. 철권 8이 실행 중인지 확인하세요."
            )

        handle = self._kernel32.OpenProcess(PROCESS_READ_ACCESS, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            raise PermissionError(
                f"OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION) 실패 "
                f"(PID={pid}, WinError={err}). 관리자 권한 터미널에서 다시 시도하세요."
            )

        module_base = self._find_module_base_toolhelp(pid)
        if not module_base:
            module_base = self._find_module_base_psapi(handle)

        if not module_base:
            self._kernel32.CloseHandle(handle)
            raise RuntimeError(
                f"모듈 '{self.process_name}'의 베이스 주소를 찾지 못했습니다 (PID={pid})."
            )

        self.pid = pid
        self._handle = int(handle)
        self._module_base = int(module_base)

    def close(self) -> None:
        if self._handle and self._kernel32 is not None:
            try:
                self._kernel32.CloseHandle(self._handle)
            except Exception:  # noqa: BLE001
                pass
        self._handle = None
        self._module_base = 0
        self.pid = 0

    def is_attached(self) -> bool:
        return bool(self._handle and self._module_base)

    def get_module_base(self) -> int:
        return self._module_base

    def read_bytes(self, address: int, size: int) -> bytes | None:
        if not self._handle or self._kernel32 is None:
            return None
        addr = int(address)
        length = int(size)
        if addr <= 0 or addr > MAX_VALID_POINTER or length < 0:
            return None
        if length == 0:
            return b""
        buf = ctypes.create_string_buffer(length)
        bytes_read = ctypes.c_size_t(0)
        ok = self._kernel32.ReadProcessMemory(
            self._handle,
            ctypes.c_void_p(addr),
            buf,
            length,
            ctypes.byref(bytes_read),
        )
        if not ok or bytes_read.value != length:
            return None
        return buf.raw


def encode_state_flags(
    *,
    move_id: int,
    simple_move_state: int = 0,
    complex_move_state: int = 0,
    hit_outcome: int = 0,
    stun_state: int = 0,
    attack_startup: int = 0,
    attack_type: int = 0,
    input_direction: int = 0,
    facing_right: bool = True,
) -> int:
    """Translate Tekken 8 player state enums into Phase 1/2 turn_extractor bitmask flags."""
    flags = FLAG_NONE

    if (
        simple_move_state in _CROUCH_SIMPLE_STATES
        or hit_outcome in _CROUCH_HIT_OUTCOMES
    ):
        flags |= FLAG_CROUCH

    if complex_move_state == 11 or hit_outcome in _BLOCK_HIT_OUTCOMES:
        flags |= FLAG_GUARD

    if hit_outcome in _BLOCK_HIT_OUTCOMES or (
        complex_move_state == 11 and (stun_state & 0x100) != 0
    ):
        flags |= FLAG_BLOCKSTUN

    if hit_outcome in _COUNTER_HIT_OUTCOMES:
        flags |= FLAG_COUNTER
    elif hit_outcome in _NORMAL_HIT_OUTCOMES or (
        hit_outcome == 0
        and (stun_state & 0x100) != 0
        and complex_move_state != 11
    ):
        flags |= FLAG_HITSTUN

    is_attacking = (
        attack_startup > 0
        or (
            move_id > 0
            and move_id not in UNIVERSAL_IDLE_MOVE_IDS
            and attack_type not in _ATTACK_TYPE_NON_ATTACK
        )
    )
    if is_attacking and not (flags & (FLAG_BLOCKSTUN | FLAG_HITSTUN | FLAG_COUNTER)):
        flags |= FLAG_ATTACK

    # Tekken standard top-down: 1P (facing_right=True) Up=CW(SSL), Down=CCW(SSR); mirrored on 2P side
    if complex_move_state in (15, 28):
        if input_direction in _INPUT_UP_CODES:
            flags |= FLAG_STEP_CW if facing_right else FLAG_STEP_CCW
        elif input_direction in _INPUT_DOWN_CODES:
            flags |= FLAG_STEP_CCW if facing_right else FLAG_STEP_CW

    return flags


def snapshot_to_raw_frame(
    snapshot: FrameSnapshot, match_id: str
) -> dict[str, Any]:
    """Convert a FrameSnapshot dict into a data/schema.sql `raw_frames` row dictionary."""
    return {
        "match_id": str(match_id),
        "game_frame_count": int(snapshot["frame_count"]),
        "p1_move_id": int(snapshot["p1_move_id"]),
        "p2_move_id": int(snapshot["p2_move_id"]),
        "p1_rem_recovery": int(snapshot["p1_rem_recovery"]),
        "p2_rem_recovery": int(snapshot["p2_rem_recovery"]),
        "p1_state_flags": int(snapshot["p1_state_flags"]),
        "p2_state_flags": int(snapshot["p2_state_flags"]),
        "p1_hp": int(snapshot["p1_hp"]),
        "p2_hp": int(snapshot["p2_hp"]),
        "distance": snapshot.get("distance"),
    }


def _unpack_i32_from_block(block: bytes, offset: int) -> int | None:
    if offset < 0 or offset + 4 > len(block):
        return None
    return struct.unpack_from("<i", block, offset)[0]


def _unpack_f32_vec3_from_block(
    block: bytes, offset: int
) -> tuple[float, float, float] | None:
    if offset < 0 or offset + 12 > len(block):
        return None
    x, y, z = struct.unpack_from("<fff", block, offset)
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        return None
    return (x, y, z)


class Tekken8MemoryReader:
    """High-level read-only reader handling pointer chains, 32-slot rollback ring buffer, and decoding."""

    def __init__(
        self,
        offsets: MemoryOffsets,
        backend: MemoryBackend | None = None,
    ) -> None:
        self.offsets = offsets
        self.backend: MemoryBackend = (
            backend
            if backend is not None
            else WindowsProcessMemoryBackend(offsets.process_name)
        )

    def attach(self) -> None:
        self.backend.attach()

    def close(self) -> None:
        self.backend.close()

    def __enter__(self) -> Tekken8MemoryReader:
        self.attach()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def resolve_pointer_chain(
        self, chain: tuple[int, ...] | list[int]
    ) -> int | None:
        """Follow a chain of 64-bit pointer dereferences starting from module base."""
        if not chain or not self.backend.is_attached():
            return None
        addr = self.backend.get_module_base()
        if addr <= 0:
            return None
        for offset in chain:
            target = addr + int(offset)
            if target <= 0 or target > MAX_VALID_POINTER:
                return None
            next_addr = self.backend.read_u64(target)
            if next_addr is None or next_addr == 0:
                return None
            addr = next_addr
        return addr

    def _read_is_player_one(self) -> bool:
        """Check NonPlayerDataAddresses.opponent_side; defaults to True when unavailable."""
        chain = self.offsets.opponent_side_chain
        if not chain:
            return True
        if len(chain) == 1:
            base = self.backend.get_module_base()
            val = self.backend.read_i32(base + chain[0]) if base > 0 else None
        else:
            parent_ptr = self.resolve_pointer_chain(chain[:-1])
            if parent_ptr is None or parent_ptr == 0:
                return True
            val = self.backend.read_i32(parent_ptr + chain[-1])
        if val is None:
            return True
        if val == 0:
            return False
        if val == 1:
            return True
        return True

    def _select_latest_slot(
        self, player_data_base: int
    ) -> tuple[int, int, int] | None:
        """Scan rollback ring buffer slots and return (slot_index, slot_addr, best_frame_count)."""
        slot_count = max(1, int(self.offsets.rollback_slot_count))
        stride = int(self.offsets.rollback_frame_offset)
        fc_offset = int(self.offsets.frame_count)
        if stride <= 0:
            return None

        best: tuple[int, int, int] | None = None
        for idx in range(slot_count):
            slot_addr = player_data_base + (idx * stride)
            if slot_addr <= 0 or slot_addr > MAX_VALID_POINTER:
                continue
            fc = self.backend.read_i32(slot_addr + fc_offset)
            if fc is None or fc < 0:
                continue
            if best is None or fc > best[2]:
                best = (idx, slot_addr, fc)
        return best

    def _read_slot_i32(
        self, block: bytes | None, slot_addr: int, offset: int
    ) -> int | None:
        if block is not None:
            return _unpack_i32_from_block(block, offset)
        return self.backend.read_i32(slot_addr + offset)

    def _read_player_coords(
        self, block: bytes | None, slot_addr: int, player_offset: int
    ) -> tuple[float, float, float, bool]:
        """Read player root XYZ coordinates if configured in INI; otherwise safe (0.0, 0.0, 0.0, False)."""
        spatial = self.offsets.spatial_fields
        pfields = self.offsets.player_fields

        for vec_key in ("player_position", "root_position", "position"):
            off = spatial.get(vec_key)
            if off is None:
                off = pfields.get(vec_key)
            if off is not None:
                abs_off = player_offset + off
                vec = (
                    _unpack_f32_vec3_from_block(block, abs_off)
                    if block is not None
                    else self.backend.read_f32_vec3(slot_addr + abs_off)
                )
                if vec is not None:
                    return vec[0], vec[1], vec[2], True

        for xk, yk, zk in (("pos_x", "pos_y", "pos_z"), ("x", "y", "z")):
            xo = spatial.get(xk) if xk in spatial else pfields.get(xk)
            yo = spatial.get(yk) if yk in spatial else pfields.get(yk)
            zo = spatial.get(zk) if zk in spatial else pfields.get(zk)
            if xo is not None and yo is not None and zo is not None:
                if block is not None:
                    vals = []
                    for o in (xo, yo, zo):
                        abs_o = player_offset + o
                        if 0 <= abs_o and abs_o + 4 <= len(block):
                            v = struct.unpack_from("<f", block, abs_o)[0]
                            vals.append(v if math.isfinite(v) else None)
                        else:
                            vals.append(None)
                else:
                    vals = [
                        self.backend.read_f32(slot_addr + player_offset + o)
                        for o in (xo, yo, zo)
                    ]
                if all(v is not None for v in vals):
                    vx, vy, vz = float(vals[0]), float(vals[1]), float(vals[2])  # type: ignore[arg-type]
                    return vx, vy, vz, True

        return 0.0, 0.0, 0.0, False

    def _decode_player_block(
        self,
        block: bytes | None,
        slot_addr: int,
        player_offset: int,
        facing_right: bool,
    ) -> dict[str, Any] | None:
        pf = self.offsets.player_fields
        move_id = self._read_slot_i32(block, slot_addr, player_offset + pf["move_id"])
        recovery = self._read_slot_i32(block, slot_addr, player_offset + pf["recovery"])
        if move_id is None or recovery is None:
            return None

        def _opt_i32(key: str, default: int = 0) -> int:
            off = pf.get(key)
            if off is None:
                return default
            val = self._read_slot_i32(block, slot_addr, player_offset + off)
            return default if val is None else val

        move_timer = _opt_i32("move_timer", 0)
        rem_recovery = max(0, recovery - move_timer)
        simple_move_state = _opt_i32("simple_move_state", 0)
        complex_move_state = _opt_i32("complex_move_state", 0)
        hit_outcome = _opt_i32("hit_outcome", 0)
        stun_state = _opt_i32("stun_type", 0)
        attack_startup = _opt_i32("attack_startup", 0)
        attack_type = _opt_i32("attack_type", 0)
        actionable_frame = _opt_i32("actionable_frame", -1)
        published_frame_adv = _opt_i32("published_frame_advantage", 0)
        damage_taken = _opt_i32("damage_taken", 0)
        input_direction = _opt_i32("input_direction", 0)
        input_attack = _opt_i32("input_attack", 0)
        char_id = _opt_i32("char_id", -1)

        if 0 <= damage_taken <= 300:
            hp = max(0, DEFAULT_MAX_HP - damage_taken)
        else:
            hp = DEFAULT_MAX_HP

        x, y, z, has_coords = self._read_player_coords(block, slot_addr, player_offset)
        state_flags = encode_state_flags(
            move_id=move_id,
            simple_move_state=simple_move_state,
            complex_move_state=complex_move_state,
            hit_outcome=hit_outcome,
            stun_state=stun_state,
            attack_startup=attack_startup,
            attack_type=attack_type,
            input_direction=input_direction,
            facing_right=facing_right,
        )

        return {
            "move_id": move_id,
            "recovery": recovery,
            "move_timer": move_timer,
            "rem_recovery": rem_recovery,
            "actionable_frame": actionable_frame,
            "published_frame_advantage": published_frame_adv,
            "attack_startup": attack_startup,
            "attack_type": attack_type,
            "simple_move_state": simple_move_state,
            "complex_move_state": complex_move_state,
            "hit_outcome": hit_outcome,
            "stun_state": stun_state,
            "damage_taken": damage_taken,
            "hp": hp,
            "char_id": char_id,
            "char_name": CHARACTER_ID_MAP.get(char_id, f"Unknown({char_id})" if char_id >= 0 else "Unknown"),
            "input_direction": input_direction,
            "input_attack": input_attack,
            "state_flags": state_flags,
            "x": x,
            "y": y,
            "z": z,
            "has_coords": has_coords,
        }

    def read_frame(self) -> FrameSnapshot | None:
        """Read the latest rollback slot and return a standardized FrameSnapshot, or None if not in match."""
        if not self.backend.is_attached():
            return None

        player_data_base = self.resolve_pointer_chain(
            self.offsets.player_data_pointer_chain
        )
        if player_data_base is None or player_data_base == 0:
            return None

        selected = self._select_latest_slot(player_data_base)
        if selected is None:
            return None
        slot_index, slot_addr, frame_count = selected

        block = self.backend.read_bytes(slot_addr, int(self.offsets.rollback_frame_offset))

        is_p1_local = self._read_is_player_one()
        raw_facing = 0
        if self.offsets.facing is not None:
            f_val = self._read_slot_i32(block, slot_addr, int(self.offsets.facing))
            raw_facing = int(f_val or 0)
        p1_facing_right = bool(raw_facing ^ int(is_p1_local))

        p1_data = self._decode_player_block(block, slot_addr, 0, p1_facing_right)
        p2_data = self._decode_player_block(
            block, slot_addr, int(self.offsets.p2_data_offset), not p1_facing_right
        )
        if p1_data is None or p2_data is None:
            return None

        if not is_p1_local:
            p1_data, p2_data = p2_data, p1_data

        has_coordinates = bool(p1_data["has_coords"] and p2_data["has_coords"])
        distance: float | None = None
        if has_coordinates:
            dx = p1_data["x"] - p2_data["x"]
            dy = p1_data["y"] - p2_data["y"]
            dz = p1_data["z"] - p2_data["z"]
            raw_dist = math.sqrt(dx * dx + dy * dy + dz * dz)
            # Tekken simulation units are millimetres (e.g. 1800mm == 1.8m)
            max_abs = max(
                abs(p1_data["x"]),
                abs(p1_data["y"]),
                abs(p1_data["z"]),
                abs(p2_data["x"]),
                abs(p2_data["y"]),
                abs(p2_data["z"]),
            )
            distance = round(raw_dist / 1000.0 if max_abs > 50.0 else raw_dist, 3)

        return {
            "frame_count": frame_count,
            "slot_index": slot_index,
            "is_p1_local": is_p1_local,
            "facing_right": p1_facing_right,
            "has_coordinates": has_coordinates,
            "distance": distance,
            "p1_move_id": p1_data["move_id"],
            "p2_move_id": p2_data["move_id"],
            "p1_recovery": p1_data["recovery"],
            "p2_recovery": p2_data["recovery"],
            "p1_move_timer": p1_data["move_timer"],
            "p2_move_timer": p2_data["move_timer"],
            "p1_rem_recovery": p1_data["rem_recovery"],
            "p2_rem_recovery": p2_data["rem_recovery"],
            "p1_actionable_frame": p1_data["actionable_frame"],
            "p2_actionable_frame": p2_data["actionable_frame"],
            "p1_published_frame_advantage": p1_data["published_frame_advantage"],
            "p2_published_frame_advantage": p2_data["published_frame_advantage"],
            "p1_attack_startup": p1_data["attack_startup"],
            "p2_attack_startup": p2_data["attack_startup"],
            "p1_attack_type": p1_data["attack_type"],
            "p2_attack_type": p2_data["attack_type"],
            "p1_simple_move_state": p1_data["simple_move_state"],
            "p2_simple_move_state": p2_data["simple_move_state"],
            "p1_complex_move_state": p1_data["complex_move_state"],
            "p2_complex_move_state": p2_data["complex_move_state"],
            "p1_hit_outcome": p1_data["hit_outcome"],
            "p2_hit_outcome": p2_data["hit_outcome"],
            "p1_stun_state": p1_data["stun_state"],
            "p2_stun_state": p2_data["stun_state"],
            "p1_hp": p1_data["hp"],
            "p2_hp": p2_data["hp"],
            "p1_damage_taken": p1_data["damage_taken"],
            "p2_damage_taken": p2_data["damage_taken"],
            "p1_char_id": p1_data["char_id"],
            "p2_char_id": p2_data["char_id"],
            "p1_char_name": p1_data["char_name"],
            "p2_char_name": p2_data["char_name"],
            "p1_state_flags": p1_data["state_flags"],
            "p2_state_flags": p2_data["state_flags"],
            "p1_x": p1_data["x"],
            "p1_y": p1_data["y"],
            "p1_z": p1_data["z"],
            "p2_x": p2_data["x"],
            "p2_y": p2_data["y"],
            "p2_z": p2_data["z"],
        }
