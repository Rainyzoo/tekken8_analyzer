"""Move classification, practical filtering, and sidestep counter/defense logic."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DEFAULT_MOVES_PATH = DATA_DIR / "leo_moves.json"
DEFAULT_GAME_MOVE_IDS_PATH = DATA_DIR / "leo_game_move_ids.json"
EVASIVE_KEYWORDS = ("parry", "evasi", "반격", "회피")


def _normalize_command_key(command: str) -> str:
    return "".join(str(command or "").strip().lower().split())


def character_slug(char_name: str) -> str:
    """Normalize a character display name into a file-safe lowercase slug (e.g. 'Armor King' -> 'armor_king')."""
    return re.sub(r"[^a-z0-9]+", "_", str(char_name or "").strip().lower()).strip("_")


def load_moves(json_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Load character move frame data from a JSON file."""
    path = Path(json_path) if json_path is not None else DEFAULT_MOVES_PATH
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list of moves in {path}")
    return data


def load_character_moves(
    char_name: str,
    *,
    data_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Load character-specific moves DB (e.g. 'Leo' -> data/leo_moves.json, 'Jin' -> data/jin_moves.json)."""
    slug = character_slug(char_name)
    if not slug:
        return []
    base = Path(data_dir) if data_dir is not None else DATA_DIR
    target = base / f"{slug}_moves.json"
    if not target.is_file():
        return []
    return load_moves(target)


def load_game_move_ids(
    json_path: str | Path | None = None,
) -> dict[str, Any]:
    """Load calibrated in-game move_id mappings (data/<char>_game_move_ids.json)."""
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
        "character": str(raw.get("character") or ""),
        "patch": str(raw.get("patch") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "mappings": normalized_mappings,
    }


def load_character_game_move_ids(
    char_name: str,
    *,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Load character-specific calibrated game move_ids (e.g. 'Jin' -> data/jin_game_move_ids.json)."""
    slug = character_slug(char_name)
    if not slug:
        return {"character": "", "patch": "", "updated_at": "", "mappings": {}}
    base = Path(data_dir) if data_dir is not None else DATA_DIR
    return load_game_move_ids(base / f"{slug}_game_move_ids.json")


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


def extract_string_sequences(
    game_move_ids_payload: dict[str, Any] | None,
) -> dict[tuple[int, ...], int]:
    """Extract multi-hit string move_id sequences -> primary_move_id for usage deduplication."""
    if not isinstance(game_move_ids_payload, dict):
        return {}
    seqs: dict[tuple[int, ...], int] = {}
    for entry in (game_move_ids_payload.get("mappings") or {}).values():
        if not isinstance(entry, dict):
            continue
        raw_ids = [int(x) for x in (entry.get("move_ids") or []) if int(x) > 0]
        if len(raw_ids) < 2:
            continue
        primary = int(entry.get("primary_move_id") or raw_ids[-1])
        seqs[tuple(raw_ids)] = primary
    return seqs


def _find_standalone_starter_move(
    owners: list[dict[str, Any]],
    by_cmd: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Return a standalone move in `by_cmd` if all owners share a common standalone parent/prefix."""
    # 1) Common explicit parent_command (e.g. '1' or '2,1')
    parent_keys = {
        _normalize_command_key(str(m.get("parent_command") or ""))
        for m in owners
        if m.get("parent_command")
    }
    if len(parent_keys) == 1:
        pkey = next(iter(parent_keys))
        if pkey in by_cmd:
            return by_cmd[pkey]

    # 2) Common leading comma prefix (e.g. '1,2' & '1,4' -> '1'; '2,1,4' & '2,1,4~4' -> '2,1')
    split_cmds = [
        [seg.strip() for seg in str(m.get("command") or "").split(",") if seg.strip()]
        for m in owners
    ]
    if split_cmds and all(len(parts) >= 2 for parts in split_cmds):
        common: list[str] = []
        min_len = min(len(parts) for parts in split_cmds)
        for idx in range(min_len - 1):
            tok = split_cmds[0][idx]
            if all(parts[idx].lower() == tok.lower() for parts in split_cmds[1:]):
                common.append(tok)
            else:
                break
        while common:
            cand_key = _normalize_command_key(",".join(common))
            if cand_key in by_cmd:
                return by_cmd[cand_key]
            common.pop()
    return None


def build_moves_map(
    moves: list[dict[str, Any]],
    game_move_ids_path: str | Path | None = DEFAULT_GAME_MOVE_IDS_PATH,
    *,
    include_game_move_ids: bool = True,
    game_move_ids_payload: dict[str, Any] | None = None,
) -> dict[int, dict[str, Any]]:
    """Index moves by canonical move_id and calibrated Tekken 8 game move_ids.

    Priority:
      1. Canonical move_id from moves JSON
      2. primary_move_id (final hit) from game_move_ids mappings
      3. Non-primary starter/intermediate move_ids:
         - single owner -> maps to that move
         - multiple owners sharing a 1st hit -> maps to standalone starter move if present in DB,
           otherwise creates a clean composite starter label (e.g. '1,2 / 1,4 (1타)').
    """
    moves_map: dict[int, dict[str, Any]] = {}
    by_cmd: dict[str, dict[str, Any]] = {}
    for move in moves:
        mid = int(move["move_id"])
        moves_map[mid] = move
        cmd_key = _normalize_command_key(str(move.get("command") or ""))
        if cmd_key and cmd_key not in by_cmd:
            by_cmd[cmd_key] = move
        for alias in move.get("aliases") or []:
            akey = _normalize_command_key(str(alias))
            if akey and akey not in by_cmd:
                by_cmd[akey] = move

    loaded: dict[str, Any] | None = None
    if game_move_ids_payload is not None:
        loaded = game_move_ids_payload
    elif include_game_move_ids:
        target_path = (
            Path(game_move_ids_path)
            if game_move_ids_path is not None
            else DEFAULT_GAME_MOVE_IDS_PATH
        )
        if target_path.is_file():
            loaded = load_game_move_ids(target_path)

    if loaded:
        mappings = loaded.get("mappings", {})
        matched_entries: list[tuple[dict[str, Any], list[int], int]] = []
        for cmd, entry in mappings.items():
            matched_move = by_cmd.get(_normalize_command_key(cmd))
            if matched_move is None:
                continue
            raw_ids = [int(x) for x in (entry.get("move_ids") or []) if int(x) > 0]
            if not raw_ids:
                continue
            primary_id = int(entry.get("primary_move_id") or raw_ids[-1])
            matched_entries.append((matched_move, raw_ids, primary_id))

        # Pass A: map primary_move_id first so final hits always win over shared 1st hits
        for matched_move, _raw_ids, primary_id in matched_entries:
            if primary_id > 0 and primary_id not in moves_map:
                moves_map[primary_id] = matched_move

        # Pass B: collect non-primary starter/intermediate IDs across all mappings
        starter_owners: dict[int, list[dict[str, Any]]] = {}
        for matched_move, raw_ids, primary_id in matched_entries:
            for gid in raw_ids:
                if gid == primary_id or gid in moves_map:
                    continue
                owners = starter_owners.setdefault(gid, [])
                if all(o is not matched_move for o in owners):
                    owners.append(matched_move)

        for gid, owners in starter_owners.items():
            if len(owners) == 1:
                moves_map[gid] = owners[0]
            elif len(owners) >= 2:
                standalone = _find_standalone_starter_move(owners, by_cmd)
                if standalone is not None:
                    moves_map[gid] = standalone
                else:
                    cmds_joined = " / ".join(str(o.get("command") or "") for o in owners)
                    composite = dict(owners[0])
                    composite["command"] = f"{cmds_joined} (1타)"
                    composite["name"] = f"{cmds_joined} 1타"
                    composite["is_shared_starter"] = True
                    composite["shared_commands"] = [
                        str(o.get("command") or "") for o in owners
                    ]
                    moves_map[gid] = composite

    return moves_map


def build_character_moves_map(
    char_name: str,
    *,
    moves: list[dict[str, Any]] | None = None,
    game_move_ids_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict[int, dict[str, Any]]:
    """Load and build a combined canonical + game_move_ids map for any character."""
    char_moves = (
        list(moves)
        if moves is not None
        else load_character_moves(char_name, data_dir=data_dir)
    )
    if not char_moves:
        return {}
    if game_move_ids_path is not None:
        return build_moves_map(char_moves, game_move_ids_path=game_move_ids_path)
    slug = character_slug(char_name)
    base = Path(data_dir) if data_dir is not None else DATA_DIR
    return build_moves_map(char_moves, game_move_ids_path=base / f"{slug}_game_move_ids.json")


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
