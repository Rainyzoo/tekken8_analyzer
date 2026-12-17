"""Memory offset INI parser and GitHub sync helper (T8-FrameOfDestruction format)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Callable
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OFFSETS_PATH = PROJECT_ROOT / "data" / "memory_offsets.ini"
DEFAULT_OFFSETS_URL = (
    "https://raw.githubusercontent.com/nullentrypoint/T8-FrameOfDestruction/"
    "main/config/memory_address.ini"
)
DEFAULT_PROCESS_NAME = "Polaris-Win64-Shipping.exe"
DEFAULT_ROLLBACK_SLOTS = 32
USER_AGENT = "tekken8-analyzer/1.0 (+https://github.com/Rainyzoo/tekken8_analyzer)"


@dataclass(frozen=True)
class MemoryOffsets:
    """Structured memory pointer chains and field offsets for Tekken 8."""

    player_data_pointer_chain: tuple[int, ...]
    p2_data_offset: int
    rollback_frame_offset: int
    frame_count: int
    facing: int | None
    opponent_side_chain: tuple[int, ...]
    expected_module_address: int
    player_fields: dict[str, int]
    spatial_fields: dict[str, int]
    raw_sections: dict[str, dict[str, tuple[int, ...]]] = field(default_factory=dict)
    rollback_slot_count: int = DEFAULT_ROLLBACK_SLOTS
    process_name: str = DEFAULT_PROCESS_NAME
    pe_timestamp: int | None = None
    image_size: int | None = None
    patch_hint: str = "unknown"
    source_path: str = ""

    def get_player_field(self, key: str, default: int | None = None) -> int | None:
        return self.player_fields.get(key, default)

    def get_spatial_field(self, key: str, default: int | None = None) -> int | None:
        return self.spatial_fields.get(key, default)


def _parse_hex_or_int(token: str) -> int:
    cleaned = token.strip()
    if not cleaned:
        raise ValueError("Empty numeric offset token.")
    return int(cleaned, 16) if cleaned.lower().startswith("0x") else int(cleaned, 0)


def _parse_offset_list(raw_value: str) -> tuple[int, ...]:
    # Strip inline ; or # comments if present
    value_part = re.split(r"[;#]", raw_value, maxsplit=1)[0].strip()
    if not value_part:
        return ()
    tokens = [tok for tok in re.split(r"[\s,]+", value_part) if tok]
    return tuple(_parse_hex_or_int(tok) for tok in tokens)


def _extract_patch_hint(text: str) -> str:
    match = re.search(r"Tekken\s*8\s+([0-9]+(?:\.[0-9]+)+)", text, flags=re.IGNORECASE)
    if match:
        return match.group(1)
    fallback = re.search(r"\b(\d+\.\d+\.\d+)\b", text)
    return fallback.group(1) if fallback else "unknown"


def parse_memory_offsets_text(
    text: str, *, source_path: str = "<memory>"
) -> MemoryOffsets:
    """Parse T8-FrameOfDestruction style memory_address.ini text into MemoryOffsets."""
    sections: dict[str, dict[str, tuple[int, ...]]] = {}
    current_section: str | None = None

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith(";") or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current_section = line[1:-1].strip()
            sections.setdefault(current_section, {})
            continue
        if "=" not in line:
            continue
        if current_section is None:
            raise ValueError(
                f"Offset key-value outside [Section] at line {line_no}: {raw_line!r}"
            )
        key, val = line.split("=", 1)
        clean_key = key.strip()
        if not clean_key:
            continue
        sections[current_section][clean_key] = _parse_offset_list(val)

    mem_sec = sections.get("MemoryAddressOffsets", {})
    game_sec = sections.get("GameDataAddress", {})
    non_player_sec = sections.get("NonPlayerDataAddresses", {})
    player_sec = sections.get("PlayerDataAddress", {})
    spatial_sec = sections.get("SpatialPlayerData", {})

    def _req_chain(sec: dict[str, tuple[int, ...]], sec_name: str, key: str) -> tuple[int, ...]:
        vals = sec.get(key)
        if not vals:
            raise ValueError(f"Missing required offset [{sec_name}] {key}")
        return vals

    def _req_first(sec: dict[str, tuple[int, ...]], sec_name: str, key: str) -> int:
        return _req_chain(sec, sec_name, key)[0]

    player_chain = _req_chain(mem_sec, "MemoryAddressOffsets", "player_data_pointer_offset")
    p2_data_offset = _req_first(mem_sec, "MemoryAddressOffsets", "p2_data_offset")
    rollback_frame_offset = _req_first(
        mem_sec, "MemoryAddressOffsets", "rollback_frame_offset"
    )
    expected_module_address = (
        mem_sec["expected_module_address"][0]
        if mem_sec.get("expected_module_address")
        else 0
    )
    rollback_slot_count = (
        mem_sec["rollback_slot_count"][0]
        if mem_sec.get("rollback_slot_count")
        else DEFAULT_ROLLBACK_SLOTS
    )

    frame_count = _req_first(game_sec, "GameDataAddress", "frame_count")
    facing = game_sec["facing"][0] if game_sec.get("facing") else None
    opponent_side_chain = non_player_sec.get("opponent_side", ())

    player_fields: dict[str, int] = {
        k: v[0] for k, v in player_sec.items() if v
    }
    for required_player_key in ("move_id", "recovery"):
        if required_player_key not in player_fields:
            raise ValueError(
                f"Missing required offset [PlayerDataAddress] {required_player_key}"
            )

    spatial_fields: dict[str, int] = {
        k: v[0] for k, v in spatial_sec.items() if v
    }

    pe_timestamp: int | None = None
    image_size: int | None = None
    for candidate_sec in ("MemoryAddressOffsets", "VoiceLounge", "VoiceCustomLobby"):
        sec_map = sections.get(candidate_sec, {})
        if pe_timestamp is None and sec_map.get("pe_timestamp"):
            pe_timestamp = sec_map["pe_timestamp"][0]
        if image_size is None and sec_map.get("image_size"):
            image_size = sec_map["image_size"][0]

    return MemoryOffsets(
        player_data_pointer_chain=player_chain,
        p2_data_offset=p2_data_offset,
        rollback_frame_offset=rollback_frame_offset,
        frame_count=frame_count,
        facing=facing,
        opponent_side_chain=opponent_side_chain,
        expected_module_address=expected_module_address,
        player_fields=player_fields,
        spatial_fields=spatial_fields,
        raw_sections=sections,
        rollback_slot_count=rollback_slot_count,
        pe_timestamp=pe_timestamp,
        image_size=image_size,
        patch_hint=_extract_patch_hint(text),
        source_path=str(source_path),
    )


def load_memory_offsets(
    ini_path: str | Path = DEFAULT_OFFSETS_PATH,
) -> MemoryOffsets:
    """Load and parse a local Tekken 8 memory_offsets.ini file."""
    path = Path(ini_path)
    if not path.is_file():
        raise FileNotFoundError(f"Memory offsets INI file not found: {path}")
    text = path.read_text(encoding="utf-8")
    return parse_memory_offsets_text(text, source_path=str(path))


def _default_fetch_text(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def sync_offsets_from_github(
    ini_path: str | Path = DEFAULT_OFFSETS_PATH,
    *,
    url: str = DEFAULT_OFFSETS_URL,
    timeout: int = 15,
    fetch_fn: Callable[[str, int], str] | None = None,
) -> MemoryOffsets:
    """Download latest config/memory_address.ini from T8-FrameOfDestruction and save locally."""
    fetcher = fetch_fn or _default_fetch_text
    raw_text = fetcher(url, timeout)
    # Validate parsed structure before writing to disk
    parsed = parse_memory_offsets_text(raw_text, source_path=str(ini_path))
    target = Path(ini_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(raw_text, encoding="utf-8")
    return parsed
