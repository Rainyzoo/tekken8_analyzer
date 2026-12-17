"""Move classification, practical filtering, and sidestep counter/defense logic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_MOVES_PATH = Path(__file__).resolve().parent.parent / "data" / "leo_moves.json"
DEFAULT_GAME_MOVE_IDS_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "leo_game_move_ids.json"
)
EVASIVE_KEYWORDS = ("parry", "evasi", "반격", "회피")


def _normalize_command_key(command: str) -> str:
    return "".join(str(command or "").strip().lower().split())


def load_moves(json_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load character move frame data from a JSON file."""
    path = Path(json_path) if json_path is not None else DEFAULT_MOVES_PATH
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list of moves in {path}")
    return data


def load_game_move_ids(
    json_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load calibrated in-game move_id mappings (data/leo_game_move_ids.json)."""
    path = Path(json_path) if json_path is not None else DEFAULT_GAME_MOVE_IDS_PATH
    if not path.is_file():
        return {"patch": "", "updated_at": "", "mappings": {}}
    with path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, dict):
        raise ValueError(f"Expected a JSON object in {path}")

    raw_mappings = raw.get("mappings", {})
    normalized_mappings: dict[str, dict[str, Any]] = {}
    if isinstance(raw_mappings, dict):
        for cmd, entry in raw_mappings.items():
            cmd_str = str(cmd).strip()
            if not cmd_str:
                continue
            raw_ids: list[Any] = []
            primary: int | None = None
            if isinstance(entry, dict):
                raw_ids = list(entry.get("move_ids") or [])
                if entry.get("primary_move_id") is not None:
                    primary = int(entry["primary_move_id"])
            elif isinstance(entry, list):
                raw_ids = list(entry)
            elif isinstance(entry, int):
                raw_ids = [entry]

            clean_ids: list[int] = []
            for item in raw_ids:
                val = int(item)
                if val > 0 and val not in clean_ids:
                    clean_ids.append(val)
            if primary is not None and primary > 0 and primary not in clean_ids:
                clean_ids.append(primary)
            if not clean_ids:
                continue
            if primary is None or primary <= 0:
                primary = clean_ids[-1]
            normalized_mappings[cmd_str] = {
                "move_ids": clean_ids,
                "primary_move_id": primary,
            }

    return {
        "patch": str(raw.get("patch") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "mappings": normalized_mappings,
    }


def save_game_move_ids(
    payload: dict[str, Any],
    json_path: str | Path | None = None,
) -> Path:
    """Persist calibrated in-game move_id mappings to JSON."""
    path = Path(json_path) if json_path is not None else DEFAULT_GAME_MOVE_IDS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return path


def build_moves_map(
    moves: list[dict[str, Any]],
    game_move_ids_path: str | Path | None = DEFAULT_GAME_MOVE_IDS_PATH,
    *,
    include_game_move_ids: bool = True,
) -> dict[int, dict[str, Any]]:
    """Index moves by canonical move_id (101~125) and calibrated Tekken 8 game move_ids."""
    moves_map: dict[int, dict[str, Any]] = {}
    by_cmd: dict[str, dict[str, Any]] = {}
    for move in moves:
        mid = int(move["move_id"])
        moves_map[mid] = move
        cmd_key = _normalize_command_key(str(move.get("command") or ""))
        if cmd_key and cmd_key not in by_cmd:
            by_cmd[cmd_key] = move

    if include_game_move_ids:
        target_path = (
            Path(game_move_ids_path)
            if game_move_ids_path is not None
            else DEFAULT_GAME_MOVE_IDS_PATH
        )
        if target_path.is_file():
            loaded = load_game_move_ids(target_path)
            for cmd, entry in loaded.get("mappings", {}).items():
                matched_move = by_cmd.get(_normalize_command_key(cmd))
                if matched_move is None:
                    continue
                for gid in entry.get("move_ids", []):
                    gid_int = int(gid)
                    if gid_int > 0 and gid_int not in moves_map:
                        moves_map[gid_int] = matched_move

    return moves_map


def classify_move(move: dict[str, Any]) -> str:
    """Classify a move into one of seven tactical buckets."""
    if move.get("is_homing"):
        return "homing"

    name_lower = str(move.get("name", "")).lower()
    if (
        move.get("is_power_crush")
        or move.get("is_evasive")
        or move.get("is_parry")
        or any(keyword in name_lower for keyword in EVASIVE_KEYWORDS)
    ):
        return "evasive_armor"

    hit_level = str(move.get("hit_level", "")).lower()
    startup = int(move.get("startup", 0))

    if hit_level == "low":
        return "low_poke"

    if hit_level in ("high", "mid") and 10 <= startup <= 12:
        return "fast_poke"

    if hit_level == "mid" and 13 <= startup <= 15:
        return "mid_poke"

    if hit_level == "mid" and startup >= 16:
        return "heavy_mixup"

    return "other"


def filter_practical_moves(
    moves: list[dict[str, Any]], max_difficulty: int = 3
) -> list[dict[str, Any]]:
    """Filter moves whose execution_difficulty does not exceed max_difficulty."""
    return [
        move
        for move in moves
        if int(move.get("execution_difficulty", 5)) <= max_difficulty
    ]


def recommend_step_counter(
    moves: list[dict[str, Any]],
    target_step_dir: str,
    max_startup: int = 18,
) -> list[dict[str, Any]]:
    """Return moves that track target_step_dir ('cw' or 'ccw') within max_startup."""
    direction = target_step_dir.lower()
    if direction not in ("cw", "ccw"):
        raise ValueError(
            f"Invalid target_step_dir {target_step_dir!r}; expected 'cw' or 'ccw'."
        )

    track_key = f"tracks_{direction}"
    candidates = [
        move
        for move in moves
        if (move.get("is_homing", False) or move.get(track_key, False))
        and int(move.get("startup", 999)) <= max_startup
    ]
    return sorted(
        candidates,
        key=lambda m: (
            int(m.get("startup", 999)),
            int(m.get("execution_difficulty", 3)),
            int(m.get("move_id", 0)),
        ),
    )


def recommend_defensive_step(frame_adv: int, opp_move: dict[str, Any]) -> str:
    """Recommend defensive sidestep or guard option under frame disadvantage."""
    if opp_move.get("is_homing", False) or frame_adv <= -6:
        return "guard_only"

    weak_cw = bool(opp_move.get("weak_to_cw", False))
    weak_ccw = bool(opp_move.get("weak_to_ccw", False))

    if not weak_cw and not weak_ccw:
        return "guard_only"

    if -5 <= frame_adv <= -4:
        return "step_guard"

    if weak_cw and not weak_ccw:
        return "sidestep_cw"

    if weak_ccw and not weak_cw:
        return "sidestep_ccw"

    return "sidestep_cw"
