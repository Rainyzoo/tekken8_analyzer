"""Non-invasive read-only memory reader for Tekken 8 (Polaris-Win64-Shipping.exe).

Strictly read-only: on Windows uses only OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION),
module enumeration, and ReadProcessMemory. Never calls WriteProcessMemory or performs DLL injection.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import ctypes
from dataclasses import dataclass
import logging
import math
import struct
import sys
from typing import Any, Callable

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

logger = logging.getLogger(__name__)

# Standardized dictionary payload returned by Tekken8MemoryReader.read_frame()
FrameSnapshot = dict[str, Any]

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_READ_ACCESS = PROCESS_VM_READ | PROCESS_QUERY_INFORMATION

TH32CS_SNAPPROCESS = 0x00000002
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010

MIN_VALID_USER_POINTER = 0x10000
MAX_VALID_POINTER = 0x00007FFFFFFFFFFF
DEFAULT_MAX_HP = 180


def is_valid_user_pointer(addr: int | None, *, require_aligned: bool = True) -> bool:
    """Return True if addr is a plausible canonical 64-bit Windows user-space pointer."""
    if addr is None:
        return False
    val = int(addr)
    if val < MIN_VALID_USER_POINTER or val > MAX_VALID_POINTER:
        return False
    if require_aligned and (val & 0x7) != 0:
        return False
    return True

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


IMAGE_SCN_MEM_EXECUTE = 0x20000000
IMAGE_SCN_MEM_READ = 0x40000000
IMAGE_SCN_MEM_WRITE = 0x80000000


@dataclass(frozen=True)
class PESection:
    """Parsed PE section header entry (e.g. .text, .data, .bss)."""

    name: str
    virtual_address: int
    virtual_size: int
    raw_size: int
    characteristics: int

    @property
    def size(self) -> int:
        return max(self.virtual_size, self.raw_size)

    @property
    def is_executable(self) -> bool:
        return bool(self.characteristics & IMAGE_SCN_MEM_EXECUTE)

    @property
    def is_readable(self) -> bool:
        return bool(self.characteristics & IMAGE_SCN_MEM_READ)

    @property
    def is_writable(self) -> bool:
        return bool(self.characteristics & IMAGE_SCN_MEM_WRITE)


@dataclass(frozen=True)
class PEMetadata:
    """Read-only PE header metadata extracted from the target executable."""

    timestamp: int
    image_size: int
    sections: tuple[PESection, ...] = ()
    machine: int = 0


def parse_pe_headers(header_bytes: bytes) -> PEMetadata | None:
    """Parse DOS/NT/Optional/Section headers from a PE module header byte slice."""
    if len(header_bytes) < 0x40:
        return None
    if header_bytes[:2] != b"MZ":
        return None

    e_lfanew = struct.unpack_from("<I", header_bytes, 0x3C)[0]
    if e_lfanew < 0x40 or e_lfanew + 24 > len(header_bytes):
        return None
    if header_bytes[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        return None

    # COFF FileHeader (20 bytes starting at e_lfanew + 4)
    machine, num_sections, timestamp, _ptr_sym, _num_sym, opt_size, _chars = (
        struct.unpack_from("<HHIIIHH", header_bytes, e_lfanew + 4)
    )

    opt_offset = e_lfanew + 24
    if opt_size < 60 or opt_offset + opt_size > len(header_bytes):
        return None

    opt_magic = struct.unpack_from("<H", header_bytes, opt_offset)[0]
    if opt_magic not in (0x10B, 0x20B):  # PE32 or PE32+
        return None

    # SizeOfImage is at +56 (0x38) from start of OptionalHeader for both PE32 and PE32+
    image_size = struct.unpack_from("<I", header_bytes, opt_offset + 56)[0]

    sections: list[PESection] = []
    sec_table_offset = opt_offset + opt_size
    for idx in range(num_sections):
        sec_off = sec_table_offset + idx * 40
        if sec_off + 40 > len(header_bytes):
            break
        raw_name = header_bytes[sec_off : sec_off + 8]
        sec_name = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        virtual_size, virtual_addr, raw_size = struct.unpack_from(
            "<III", header_bytes, sec_off + 8
        )
        characteristics = struct.unpack_from("<I", header_bytes, sec_off + 36)[0]
        sections.append(
            PESection(
                name=sec_name,
                virtual_address=virtual_addr,
                virtual_size=virtual_size,
                raw_size=raw_size,
                characteristics=characteristics,
            )
        )

    return PEMetadata(
        timestamp=int(timestamp),
        image_size=int(image_size),
        sections=tuple(sections),
        machine=int(machine),
    )


def build_synthetic_pe_header(
    *,
    timestamp: int,
    image_size: int,
    sections: list[tuple[str, int, int, int]] | None = None,
) -> bytes:
    """Build a valid minimal PE32+ header buffer (for unit tests and mock backends)."""
    e_lfanew = 0x80
    opt_size = 0xF0  # standard PE32+ OptionalHeader size
    sec_list = sections if sections is not None else [
        (".text", 0x1000, 0x2000, IMAGE_SCN_MEM_READ | IMAGE_SCN_MEM_EXECUTE),
        (".data", 0x9500000, 0x200000, IMAGE_SCN_MEM_READ | IMAGE_SCN_MEM_WRITE),
    ]
    total_size = max(0x1000, e_lfanew + 24 + opt_size + len(sec_list) * 40)
    buf = bytearray(total_size)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, e_lfanew)
    buf[e_lfanew : e_lfanew + 4] = b"PE\x00\x00"
    # COFF FileHeader: machine=AMD64(0x8664)
    struct.pack_into(
        "<HHIIIHH",
        buf,
        e_lfanew + 4,
        0x8664,
        len(sec_list),
        int(timestamp) & 0xFFFFFFFF,
        0,
        0,
        opt_size,
        0x0022,
    )
    opt_off = e_lfanew + 24
    struct.pack_into("<H", buf, opt_off, 0x20B)  # PE32+
    struct.pack_into("<I", buf, opt_off + 56, int(image_size) & 0xFFFFFFFF)

    sec_table_off = opt_off + opt_size
    for idx, (name, vaddr, vsize, chars) in enumerate(sec_list):
        off = sec_table_off + idx * 40
        name_bytes = name.encode("ascii", errors="ignore")[:8].ljust(8, b"\x00")
        buf[off : off + 8] = name_bytes
        struct.pack_into("<III", buf, off + 8, int(vsize), int(vaddr), int(vsize))
        struct.pack_into("<I", buf, off + 36, int(chars) & 0xFFFFFFFF)
    return bytes(buf)


def check_pe_version_mismatch(
    offsets: MemoryOffsets, pe_meta: PEMetadata | None
) -> str | None:
    """Compare live PE TimeDateStamp/SizeOfImage against INI metadata and return warning if mismatched."""
    if pe_meta is None:
        return None
    ini_ts = offsets.pe_timestamp
    ini_size = offsets.image_size
    if ini_ts is None and ini_size is None:
        return None

    ts_mismatch = ini_ts is not None and pe_meta.timestamp != ini_ts
    size_mismatch = ini_size is not None and pe_meta.image_size != ini_size
    if not (ts_mismatch or size_mismatch):
        return None

    ini_ts_str = f"0x{ini_ts:x}" if ini_ts is not None else "unknown"
    ini_size_str = f"0x{ini_size:x}" if ini_size is not None else "unknown"
    return (
        f"[경고] 실행 중인 게임 바이너리(timestamp=0x{pe_meta.timestamp:x}, "
        f"image_size=0x{pe_meta.image_size:x})가 memory_offsets.ini"
        f"(패치 {offsets.patch_hint}, timestamp={ini_ts_str}, image_size={ini_size_str})와 다릅니다. "
        "게임 패치로 오프셋이 변경되었을 수 있습니다. "
        "'py cli.py find-offsets --write' 또는 '--sync-offsets'를 실행하세요."
    )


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

    def read_pe_metadata(self) -> PEMetadata | None:
        """Read DOS/NT/Section headers from the attached module base in read-only mode."""
        if not self.is_attached():
            return None
        base = self.get_module_base()
        if base <= 0:
            return None
        header = self.read_bytes(base, 0x1000)
        if header is None:
            return None
        parsed = parse_pe_headers(header)
        if parsed is not None:
            return parsed
        # Retry with a larger header slice if e_lfanew + optional/section headers exceed 4KB
        larger = self.read_bytes(base, 0x4000)
        return parse_pe_headers(larger) if larger is not None else None

    def iter_readable_chunks(
        self,
        start_addr: int,
        size: int,
        chunk_size: int = 1024 * 1024,
        page_size: int = 4096,
    ) -> list[tuple[int, bytes]]:
        """Read [start_addr, start_addr + size) in chunk_size blocks with page_size fallback on partial faults."""
        if not self.is_attached() or start_addr <= 0 or size <= 0:
            return []
        end_addr = int(start_addr) + int(size)
        cursor = int(start_addr)
        step = max(int(chunk_size), int(page_size))
        results: list[tuple[int, bytes]] = []

        while cursor < end_addr:
            length = min(step, end_addr - cursor)
            data = self.read_bytes(cursor, length)
            if data is not None:
                results.append((cursor, data))
            elif length > page_size:
                page_cursor = cursor
                block_end = cursor + length
                while page_cursor < block_end:
                    p_len = min(page_size, block_end - page_cursor)
                    p_data = self.read_bytes(page_cursor, p_len)
                    if p_data is not None:
                        results.append((page_cursor, p_data))
                    page_cursor += p_len
            cursor += length

        return results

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

    def write_pe_header(
        self,
        *,
        timestamp: int,
        image_size: int,
        sections: list[tuple[str, int, int, int]] | None = None,
    ) -> None:
        """Write a synthetic PE32+ header at module_base for PE mismatch/section scan tests."""
        raw_pe = build_synthetic_pe_header(
            timestamp=timestamp,
            image_size=image_size,
            sections=sections,
        )
        self.write_region(self._module_base, raw_pe)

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

    def iter_readable_chunks(
        self,
        start_addr: int,
        size: int,
        chunk_size: int = 1024 * 1024,
        page_size: int = 4096,
    ) -> list[tuple[int, bytes]]:
        """Intersect [start_addr, start_addr + size) with registered synthetic memory regions."""
        if not self._attached or start_addr <= 0 or size <= 0:
            return []
        req_start = int(start_addr)
        req_end = req_start + int(size)
        step = max(1, int(chunk_size))
        results: list[tuple[int, bytes]] = []
        for base in sorted(self._regions):
            buf = self._regions[base]
            reg_end = base + len(buf)
            ov_start = max(req_start, base)
            ov_end = min(req_end, reg_end)
            if ov_start >= ov_end:
                continue
            cursor = ov_start
            while cursor < ov_end:
                seg_end = min(cursor + step, ov_end)
                off = cursor - base
                results.append((cursor, bytes(buf[off : off + (seg_end - cursor)])))
                cursor = seg_end
        return results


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


def is_attack_frame(snapshot: FrameSnapshot, *, player: str = "p1") -> bool:
    """Return True when the snapshot represents a real attack frame (filtering idle/non-attack transitions)."""
    move_id = int(snapshot.get(f"{player}_move_id") or 0)
    if move_id <= 0 or move_id in UNIVERSAL_IDLE_MOVE_IDS:
        return False

    flags = int(snapshot.get(f"{player}_state_flags") or 0)
    non_attack_mask = (
        FLAG_GUARD | FLAG_BLOCKSTUN | FLAG_HITSTUN | FLAG_STEP_CW | FLAG_STEP_CCW
    )
    if flags != 0 and (flags & FLAG_ATTACK) == 0 and (flags & non_attack_mask) != 0:
        return False

    startup_key = f"{player}_attack_startup"
    type_key = f"{player}_attack_type"
    if startup_key in snapshot or type_key in snapshot:
        startup = int(snapshot.get(startup_key) or 0)
        atk_type = int(snapshot.get(type_key) or 0)
        if startup <= 0 and atk_type in _ATTACK_TYPE_NON_ATTACK:
            return False
        return True

    if flags != 0:
        return bool(flags & FLAG_ATTACK)
    return True


class Tekken8MemoryReader:
    """High-level read-only reader handling pointer chains, 32-slot rollback ring buffer, and decoding."""

    def __init__(
        self,
        offsets: MemoryOffsets,
        backend: MemoryBackend | None = None,
        warn_fn: Callable[[str], None] | None = None,
    ) -> None:
        self.offsets = offsets
        self.backend: MemoryBackend = (
            backend
            if backend is not None
            else WindowsProcessMemoryBackend(offsets.process_name)
        )
        self._warn_fn = warn_fn
        self._opponent_side_warned = False
        self.last_opponent_side_warning: str | None = None

    def _warn_opponent_side_once(self, message: str) -> None:
        if self._opponent_side_warned:
            return
        self._opponent_side_warned = True
        self.last_opponent_side_warning = message
        logger.warning(message)
        if self._warn_fn is not None:
            self._warn_fn(message)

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

    def check_binary_version(self) -> tuple[PEMetadata | None, str | None]:
        """Read live PE metadata from the attached executable and check for INI version mismatch."""
        pe_meta = self.backend.read_pe_metadata()
        warning = check_pe_version_mismatch(self.offsets, pe_meta)
        return pe_meta, warning

    def diagnose_pointer_chain(
        self, chain: tuple[int, ...] | list[int] | None = None
    ) -> list[dict[str, Any]]:
        """Trace each hop of a pointer chain, recording addresses, read values, and exact failure step."""
        target_chain = (
            tuple(chain) if chain is not None else tuple(self.offsets.player_data_pointer_chain)
        )
        steps: list[dict[str, Any]] = []
        if not target_chain:
            steps.append(
                {
                    "step": 0,
                    "base_addr": 0,
                    "offset": 0,
                    "read_addr": 0,
                    "value": None,
                    "ok": False,
                    "error": "empty_pointer_chain",
                }
            )
            return steps

        if not self.backend.is_attached():
            steps.append(
                {
                    "step": 0,
                    "base_addr": 0,
                    "offset": int(target_chain[0]),
                    "read_addr": 0,
                    "value": None,
                    "ok": False,
                    "error": "backend_not_attached",
                }
            )
            return steps

        addr = self.backend.get_module_base()
        if addr <= 0:
            steps.append(
                {
                    "step": 0,
                    "base_addr": addr,
                    "offset": int(target_chain[0]),
                    "read_addr": 0,
                    "value": None,
                    "ok": False,
                    "error": "invalid_module_base",
                }
            )
            return steps

        for idx, offset in enumerate(target_chain):
            off_int = int(offset)
            read_addr = addr + off_int
            if read_addr <= 0 or read_addr > MAX_VALID_POINTER:
                steps.append(
                    {
                        "step": idx,
                        "base_addr": addr,
                        "offset": off_int,
                        "read_addr": read_addr,
                        "value": None,
                        "ok": False,
                        "error": "address_out_of_range",
                    }
                )
                return steps

            val = self.backend.read_u64(read_addr)
            if val is None:
                steps.append(
                    {
                        "step": idx,
                        "base_addr": addr,
                        "offset": off_int,
                        "read_addr": read_addr,
                        "value": None,
                        "ok": False,
                        "error": "read_failed",
                    }
                )
                return steps

            if val == 0:
                steps.append(
                    {
                        "step": idx,
                        "base_addr": addr,
                        "offset": off_int,
                        "read_addr": read_addr,
                        "value": 0,
                        "ok": False,
                        "error": "null_pointer",
                    }
                )
                return steps

            if val > MAX_VALID_POINTER:
                steps.append(
                    {
                        "step": idx,
                        "base_addr": addr,
                        "offset": off_int,
                        "read_addr": read_addr,
                        "value": val,
                        "ok": False,
                        "error": "non_canonical_pointer",
                    }
                )
                return steps

            if not is_valid_user_pointer(val, require_aligned=True):
                steps.append(
                    {
                        "step": idx,
                        "base_addr": addr,
                        "offset": off_int,
                        "read_addr": read_addr,
                        "value": val,
                        "ok": False,
                        "error": "invalid_user_pointer",
                    }
                )
                return steps

            steps.append(
                {
                    "step": idx,
                    "base_addr": addr,
                    "offset": off_int,
                    "read_addr": read_addr,
                    "value": val,
                    "ok": True,
                    "error": None,
                }
            )
            addr = val

        return steps

    def _read_is_player_one(self) -> bool:
        """Check NonPlayerDataAddresses.opponent_side with strict pointer validation; defaults safely to True (P1=left)."""
        chain = self.offsets.opponent_side_chain
        if not chain:
            return True
        base = self.backend.get_module_base()
        if base <= 0:
            return True

        if len(chain) == 1:
            val = self.backend.read_i32(base + chain[0])
        else:
            addr = base
            for step_idx, offset in enumerate(chain[:-1]):
                target = addr + int(offset)
                if target <= 0 or target > MAX_VALID_POINTER:
                    self._warn_opponent_side_once(
                        f"[경고] opponent_side 포인터 체인 step {step_idx} 주소(0x{target:X})가 비정상입니다. "
                        "P1/P2 스왑 없이 기본값(opponent_side=1, P1=왼쪽)을 사용합니다."
                    )
                    return True
                next_ptr = self.backend.read_u64(target)
                if not is_valid_user_pointer(next_ptr, require_aligned=True):
                    ptr_repr = f"0x{next_ptr:X}" if next_ptr is not None else "READ_FAIL"
                    self._warn_opponent_side_once(
                        f"[경고] opponent_side 1단계 포인터 값({ptr_repr})이 유효한 64비트 사용자 공간 주소가 아닙니다. "
                        "P1/P2 스왑 없이 기본값(opponent_side=1, P1=왼쪽)을 사용합니다."
                    )
                    return True
                addr = int(next_ptr)  # type: ignore[arg-type]

            val = self.backend.read_i32(addr + int(chain[-1]))

        if val is None or val not in (0, 1):
            self._warn_opponent_side_once(
                f"[경고] opponent_side 최종 값({val})이 0/1이 아닙니다. "
                "P1/P2 스왑 없이 기본값(opponent_side=1, P1=왼쪽)을 사용합니다."
            )
            return True
        return val == 1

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
