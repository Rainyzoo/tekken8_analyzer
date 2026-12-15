"""Move classification, practical filtering, and sidestep counter/defense logic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_MOVES_PATH = Path(__file__).resolve().parent.parent / "data" / "leo_moves.json"
EVASIVE_KEYWORDS = ("parry", "evasi", "반격", "회피")


def load_moves(json_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load character move frame data from a JSON file."""
    path = Path(json_path) if json_path is not None else DEFAULT_MOVES_PATH
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list of moves in {path}")
    return data


def build_moves_map(moves: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Index moves by integer move_id for O(1) lookup."""
    return {int(move["move_id"]): move for move in moves}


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
