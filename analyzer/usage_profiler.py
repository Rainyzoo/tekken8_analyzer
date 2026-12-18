"""Move usage frequency profiler, string deduplication, and unknown move_id detector."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from parser.move_classifier import (
    DATA_DIR,
    DEFAULT_GAME_MOVE_IDS_PATH,
    build_moves_map,
    character_slug,
    extract_string_sequences,
    load_character_moves,
    load_game_move_ids,
)
from parser.turn_extractor import (
    FLAG_ATTACK,
    FLAG_BLOCKSTUN,
    FLAG_GUARD,
    FLAG_HITSTUN,
    FLAG_STEP_CCW,
    FLAG_STEP_CW,
    is_hitstop_frame,
)

UNIVERSAL_IDLE_MOVE_IDS = frozenset({0, 32769, 32770})
NON_ATTACK_TYPES = frozenset({0, 12582912})

NON_ATTACK_STATES = {
    "idle",
    "walk",
    "dash",
    "guard",
    "block",
    "blockstun",
    "hitstun",
    "sidestep",
    "knockdown",
}
NON_ATTACK_MASK = (
    FLAG_GUARD | FLAG_BLOCKSTUN | FLAG_HITSTUN | FLAG_STEP_CW | FLAG_STEP_CCW
)

HIT_OUTCOMES = {"hit", "counter", "ch"}
BLOCK_OUTCOMES = {"blocked", "blocked_plus", "blocked_safe", "blocked_minus"}
WHIFF_OUTCOMES = {"whiffed", "whiff", "whiff_punished"}
PUNISHED_OUTCOMES = {
    "punished",
    "opp_counter",
    "interrupted",
    "countered",
    "hit_by_opp",
    "whiff_punished",
}

_UNSET: Any = object()


def _normalize_moves_source(
    moves_source: list[dict[str, Any]] | dict[int, dict[str, Any]] | None,
    game_move_ids_path: str | Path | None = DEFAULT_GAME_MOVE_IDS_PATH,
    game_move_ids_payload: dict[str, Any] | None = None,
) -> dict[int, dict[str, Any]]:
    if not moves_source:
        return {}
    if isinstance(moves_source, dict):
        result: dict[int, dict[str, Any]] = {}
        for k, v in moves_source.items():
            if isinstance(v, dict):
                key_id = int(k)
                result[key_id] = v
                if v.get("move_id") is not None and not v.get("is_shared_starter"):
                    canon_id = int(v["move_id"])
                    if canon_id not in result:
                        result[canon_id] = v
        return result
    valid_list = [
        m for m in moves_source if isinstance(m, dict) and m.get("move_id") is not None
    ]
    return build_moves_map(
        valid_list,
        game_move_ids_path=game_move_ids_path,
        game_move_ids_payload=game_move_ids_payload,
    )


def _normalize_custom_mappings(
    custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None,
) -> dict[int, dict[str, Any]]:
    if not custom_mappings:
        return {}
    result: dict[int, dict[str, Any]] = {}
    items = (
        custom_mappings.values()
        if isinstance(custom_mappings, dict)
        else custom_mappings
    )
    for item in items:
        if not isinstance(item, dict) or item.get("move_id") is None:
            continue
        mid = int(item["move_id"])
        cmd = str(item.get("command") or "").strip()
        if mid > 0 and cmd:
            result[mid] = {
                "move_id": mid,
                "command": cmd,
                "name": str(item.get("name") or "").strip(),
                "note": str(item.get("note") or "").strip(),
            }
    return result


def _normalize_matches_meta(
    matches_meta: dict[str, str] | list[dict[str, Any]] | None,
    raw_frames: list[dict[str, Any]] | None,
    turns: list[dict[str, Any]] | None,
) -> dict[str, str]:
    match_opps: dict[str, str] = {}
    if isinstance(matches_meta, dict):
        for mid, val in matches_meta.items():
            opp = (
                str(val.get("p2_char") or val.get("opponent") or val.get("opp_char") or "").strip()
                if isinstance(val, dict)
                else str(val or "").strip()
            )
            if mid is not None and opp:
                match_opps[str(mid)] = opp
    elif isinstance(matches_meta, list):
        for item in matches_meta:
            if isinstance(item, dict) and item.get("match_id") is not None:
                opp = str(
                    item.get("p2_char")
                    or item.get("opponent")
                    or item.get("opp_char")
                    or ""
                ).strip()
                if opp:
                    match_opps[str(item["match_id"])] = opp

    for seq in (raw_frames or (), turns or ()):
        for row in seq:
            if not isinstance(row, dict) or row.get("match_id") is None:
                continue
            mid = str(row["match_id"])
            if mid in match_opps:
                continue
            opp = str(
                row.get("p2_char") or row.get("opponent") or row.get("opp_char") or ""
            ).strip()
            if opp:
                match_opps[mid] = opp

    return match_opps


def _resolve_row_opponent(
    row: dict[str, Any], match_opps: dict[str, str]
) -> str:
    direct = str(
        row.get("p2_char") or row.get("opponent") or row.get("opp_char") or ""
    ).strip()
    if direct:
        return direct
    mid = row.get("match_id")
    if mid is not None:
        return match_opps.get(str(mid), "")
    return ""


def _frame_sort_key(frame: dict[str, Any]) -> tuple[str, int, int]:
    match_id = str(frame.get("match_id") or "")
    round_raw = frame.get("round_number")
    round_num = int(round_raw) if round_raw is not None else 1
    frame_raw = frame.get("frame_number")
    if frame_raw is None:
        frame_raw = frame.get("game_frame_count")
    frame_num = int(frame_raw) if frame_raw is not None else 0
    return (match_id, round_num, frame_num)


def _is_valid_attack_frame(frame: dict[str, Any], side: str = "p1") -> int | None:
    prefix = "p2" if str(side).lower() == "p2" else "p1"
    mid_raw = frame.get(f"{prefix}_move_id")
    if mid_raw is None:
        return None
    mid = int(mid_raw)
    if mid <= 0 or mid in UNIVERSAL_IDLE_MOVE_IDS:
        return None

    action_state = str(
        frame.get(f"{prefix}_action_state")
        or (frame.get("state") if prefix == "p1" else "")
        or frame.get(f"{prefix}_action_type")
        or ""
    ).strip().lower()
    if action_state in NON_ATTACK_STATES:
        return None

    flags = int(frame.get(f"{prefix}_state_flags") or 0)
    if flags != 0 and (flags & FLAG_ATTACK) == 0 and (flags & NON_ATTACK_MASK) != 0:
        return None

    startup_key = f"{prefix}_attack_startup"
    type_key = f"{prefix}_attack_type"
    if startup_key in frame or type_key in frame:
        startup = int(frame.get(startup_key) or 0)
        atk_type = int(frame.get(type_key) or 0)
        if startup <= 0 and atk_type in NON_ATTACK_TYPES:
            return None

    return mid


def _resolve_string_sequences(
    string_sequences: dict[tuple[int, ...], int] | None,
    game_move_ids_path: str | Path | None,
    game_move_ids_payload: dict[str, Any] | None,
) -> dict[tuple[int, ...], int]:
    if string_sequences is not None:
        return {tuple(int(x) for x in k): int(v) for k, v in string_sequences.items() if len(k) >= 2}
    if game_move_ids_payload is not None:
        return extract_string_sequences(game_move_ids_payload)
    if game_move_ids_path is not None:
        payload = load_game_move_ids(game_move_ids_path)
        return extract_string_sequences(payload)
    return {}


def _detect_primary_opponent(
    raw_frames: list[dict[str, Any]] | None,
    turns: list[dict[str, Any]] | None,
    match_opps: dict[str, str],
) -> str | None:
    counts: Counter[str] = Counter()
    for opp in match_opps.values():
        if opp:
            counts[opp] += 1
    if not counts:
        for seq in (raw_frames or (), turns or ()):
            for row in seq:
                opp = _resolve_row_opponent(row, match_opps)
                if opp:
                    counts[opp] += 1
    if not counts:
        return None
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def analyze_move_usage(
    raw_frames: list[dict[str, Any]] | None,
    turns: list[dict[str, Any]] | None,
    leo_moves: list[dict[str, Any]] | dict[int, dict[str, Any]] | None,
    custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None = None,
    opponent_filter: str | None = None,
    matches_meta: dict[str, str] | list[dict[str, Any]] | None = None,
    *,
    min_hold_frames: int = 3,
    game_move_ids_path: str | Path | None = DEFAULT_GAME_MOVE_IDS_PATH,
    game_move_ids_payload: dict[str, Any] | None = None,
    string_sequences: dict[tuple[int, ...], int] | None = None,
    side: str = "p1",
    include_opponent_usage: bool = True,
    opponent_char: str | None = None,
    opponent_moves: list[dict[str, Any]] | dict[int, dict[str, Any]] | None = None,
    opponent_custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None = None,
    opponent_game_move_ids_path: str | Path | None = _UNSET,
    opponent_game_move_ids_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate move activations, string dedup, turn efficiency, and P2 opponent usage."""
    norm_side = "p2" if str(side).lower() == "p2" else "p1"
    db_source_tag = "leo_db" if norm_side == "p1" else "char_db"

    moves_map = _normalize_moves_source(
        leo_moves,
        game_move_ids_path=game_move_ids_path,
        game_move_ids_payload=game_move_ids_payload,
    )
    custom_map = _normalize_custom_mappings(custom_mappings)
    match_opps = _normalize_matches_meta(matches_meta, raw_frames, turns)
    active_sequences = _resolve_string_sequences(
        string_sequences, game_move_ids_path, game_move_ids_payload
    )
    max_seq_len = max((len(seq) for seq in active_sequences), default=0)
    string_prefixes: set[tuple[int, int]] = {
        (seq[i], seq[i + 1])
        for seq in active_sequences
        for i in range(len(seq) - 1)
    }

    all_opps: set[str] = {opp for opp in match_opps.values() if opp}
    for seq in (raw_frames or (), turns or ()):
        for row in seq:
            opp = _resolve_row_opponent(row, match_opps)
            if opp:
                all_opps.add(opp)
    available_opponents = sorted(all_opps)

    raw_filter = str(opponent_filter or "").strip()
    opp_filter_clean = (
        raw_filter if raw_filter and raw_filter.lower() != "all" else None
    )

    def _matches_opp(row: dict[str, Any]) -> bool:
        if opp_filter_clean is None:
            return True
        return _resolve_row_opponent(row, match_opps).lower() == opp_filter_clean.lower()

    activation_counts: dict[int, int] = defaultdict(int)
    move_match_ids: dict[int, set[str]] = defaultdict(set)
    move_sample_frames: dict[int, list[dict[str, Any]]] = defaultdict(list)
    opp_move_counts: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))

    def _commit_activation(
        mid: int, match_id: str, round_num: int, frame_num: int, opp_label: str
    ) -> None:
        activation_counts[mid] += 1
        if match_id:
            move_match_ids[mid].add(match_id)
        if len(move_sample_frames[mid]) < 5:
            move_sample_frames[mid].append(
                {
                    "match_id": match_id,
                    "round_number": round_num,
                    "frame": frame_num,
                }
            )
        opp_move_counts[opp_label][mid] += 1

    def _commit_chain(
        chain: list[tuple[int, int, str]], match_id: str, round_num: int
    ) -> None:
        if not chain:
            return
        if not active_sequences or len(chain) < 2:
            for mid, start_frame, opp_label in chain:
                _commit_activation(mid, match_id, round_num, start_frame, opp_label)
            return

        idx = 0
        total = len(chain)
        while idx < total:
            matched_len = 0
            matched_primary: int | None = None
            upper = min(max_seq_len, total - idx)
            for length in range(upper, 1, -1):
                seq_key = tuple(chain[idx + offset][0] for offset in range(length))
                if seq_key in active_sequences:
                    matched_len = length
                    matched_primary = active_sequences[seq_key]
                    break
            if matched_len >= 2 and matched_primary is not None:
                _, start_frame, opp_label = chain[idx]
                _commit_activation(
                    matched_primary, match_id, round_num, start_frame, opp_label
                )
                idx += matched_len
            else:
                mid, start_frame, opp_label = chain[idx]
                _commit_activation(mid, match_id, round_num, start_frame, opp_label)
                idx += 1

    if raw_frames is not None:
        filtered_frames = [f for f in raw_frames if _matches_opp(f)]
        sorted_frames = sorted(filtered_frames, key=_frame_sort_key)

        deduped_frames: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, int, int]] = set()
        for frame in sorted_frames:
            key = _frame_sort_key(frame)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            deduped_frames.append(frame)

        prev_kept_by_stream: dict[tuple[str, int], dict[str, Any]] = {}
        # Active segment per (match_id, round_num): (move_id, start_frame, opp_label)
        active_seg_by_stream: dict[tuple[str, int], tuple[int, int, str] | None] = {}
        # Contiguous attack chain (since last idle/non-attack) per stream for string deduplication
        chain_by_stream: dict[tuple[str, int], list[tuple[int, int, str]]] = defaultdict(list)
        hold_threshold = max(1, int(min_hold_frames))

        for frame in deduped_frames:
            match_id, round_num, frame_num = _frame_sort_key(frame)
            stream_key = (match_id, round_num)
            prev_kept = prev_kept_by_stream.get(stream_key)

            if bool(frame.get("is_hitstop")) or (
                prev_kept is not None and is_hitstop_frame(prev_kept, frame)
            ):
                continue

            prev_kept_by_stream[stream_key] = frame
            mid = _is_valid_attack_frame(frame, side=norm_side)
            active_seg = active_seg_by_stream.get(stream_key)

            if mid is not None:
                opp_label = _resolve_row_opponent(frame, match_opps) or "Unknown"
                if active_seg is None:
                    active_seg_by_stream[stream_key] = (mid, frame_num, opp_label)
                elif active_seg[0] != mid:
                    prev_mid, prev_start, prev_opp = active_seg
                    span = frame_num - prev_start
                    is_known_transition = (prev_mid, mid) in string_prefixes
                    # Discard <= (min_hold_frames - 1)F direct attack->attack input buffer (e.g. 1F 1796 -> 1843)
                    # unless it is a calibrated multi-hit string transition
                    if is_known_transition or span <= 0 or span >= hold_threshold:
                        chain_by_stream[stream_key].append(
                            (prev_mid, prev_start, prev_opp)
                        )
                    active_seg_by_stream[stream_key] = (mid, frame_num, opp_label)
            else:
                if active_seg is not None:
                    chain_by_stream[stream_key].append(active_seg)
                    active_seg_by_stream[stream_key] = None
                if chain_by_stream[stream_key]:
                    _commit_chain(chain_by_stream[stream_key], match_id, round_num)
                    chain_by_stream[stream_key] = []

        # Flush any trailing active segment and chain in deterministic (match_id, round_num) order
        all_streams = sorted(
            set(active_seg_by_stream.keys()) | set(chain_by_stream.keys())
        )
        for stream_key in all_streams:
            match_id, round_num = stream_key
            active_seg = active_seg_by_stream.get(stream_key)
            if active_seg is not None:
                chain_by_stream[stream_key].append(active_seg)
            if chain_by_stream[stream_key]:
                _commit_chain(chain_by_stream[stream_key], match_id, round_num)
    else:
        for turn in turns or ():
            if not _matches_opp(turn):
                continue
            if norm_side == "p2":
                mid_raw = (
                    turn.get("p2_move_id")
                    if turn.get("p2_move_id") is not None
                    else turn.get("opp_move_id")
                )
            else:
                mid_raw = (
                    turn.get("my_move_id")
                    if turn.get("my_move_id") is not None
                    else turn.get("p1_move_id")
                )
            if mid_raw is None or int(mid_raw) <= 0:
                continue
            mid = int(mid_raw)
            activation_counts[mid] += 1
            match_id = str(turn.get("match_id") or "")
            if match_id:
                move_match_ids[mid].add(match_id)
            if len(move_sample_frames[mid]) < 5 and turn.get("start_frame") is not None:
                move_sample_frames[mid].append(
                    {
                        "match_id": match_id,
                        "round_number": int(turn.get("round_number") or 1),
                        "frame": int(turn["start_frame"]),
                    }
                )
            opp_label = _resolve_row_opponent(turn, match_opps) or "Unknown"
            opp_move_counts[opp_label][mid] += 1

    turn_stats: dict[int, dict[str, int]] = defaultdict(
        lambda: {
            "turn_count": 0,
            "hit_count": 0,
            "block_count": 0,
            "whiff_count": 0,
            "punished_count": 0,
            "total_net_damage": 0,
            "in_advantage_count": 0,
            "in_disadvantage_count": 0,
        }
    )

    for turn in turns or ():
        if not _matches_opp(turn):
            continue
        if norm_side == "p2":
            mid_raw = (
                turn.get("p2_move_id")
                if turn.get("p2_move_id") is not None
                else turn.get("opp_move_id")
            )
        else:
            mid_raw = (
                turn.get("my_move_id")
                if turn.get("my_move_id") is not None
                else turn.get("p1_move_id")
            )
        if mid_raw is None or int(mid_raw) <= 0:
            continue
        mid = int(mid_raw)
        st = turn_stats[mid]
        st["turn_count"] += 1
        st["total_net_damage"] += int(turn.get("net_damage") or 0)

        outcome = str(turn.get("outcome") or "").strip().lower()
        if outcome in HIT_OUTCOMES:
            st["hit_count"] += 1
        elif outcome in BLOCK_OUTCOMES:
            st["block_count"] += 1
        if outcome in WHIFF_OUTCOMES:
            st["whiff_count"] += 1
        if outcome in PUNISHED_OUTCOMES:
            st["punished_count"] += 1

        frame_adv = turn.get("frame_adv")
        if frame_adv is not None:
            adv_int = int(frame_adv)
            if adv_int > 0:
                st["in_advantage_count"] += 1
            elif adv_int < 0:
                st["in_disadvantage_count"] += 1

    total_activations = sum(activation_counts.values())
    known_moves: list[dict[str, Any]] = []
    unknown_moves: list[dict[str, Any]] = []

    for mid, count in activation_counts.items():
        st = turn_stats[mid]
        turn_cnt = st["turn_count"]
        avg_dmg = round(st["total_net_damage"] / turn_cnt, 2) if turn_cnt > 0 else 0.0
        share_pct = (
            round((count / total_activations) * 100.0, 2)
            if total_activations > 0
            else 0.0
        )

        if mid in moves_map:
            mv = moves_map[mid]
            known_moves.append(
                {
                    "move_id": mid,
                    "command": str(mv.get("command") or f"id:{mid}"),
                    "name": str(mv.get("name") or ""),
                    "note": "",
                    "mapping_source": db_source_tag,
                    "is_shared_starter": bool(mv.get("is_shared_starter", False)),
                    "count": count,
                    "share_pct": share_pct,
                    "turn_count": turn_cnt,
                    "hit_count": st["hit_count"],
                    "block_count": st["block_count"],
                    "whiff_count": st["whiff_count"],
                    "punished_count": st["punished_count"],
                    "avg_net_damage": avg_dmg,
                    "in_advantage_count": st["in_advantage_count"],
                    "in_disadvantage_count": st["in_disadvantage_count"],
                }
            )
        elif mid in custom_map:
            cm = custom_map[mid]
            known_moves.append(
                {
                    "move_id": mid,
                    "command": cm["command"],
                    "name": cm["name"] or "(사용자 매핑)",
                    "note": cm["note"],
                    "mapping_source": "custom",
                    "is_shared_starter": False,
                    "count": count,
                    "share_pct": share_pct,
                    "turn_count": turn_cnt,
                    "hit_count": st["hit_count"],
                    "block_count": st["block_count"],
                    "whiff_count": st["whiff_count"],
                    "punished_count": st["punished_count"],
                    "avg_net_damage": avg_dmg,
                    "in_advantage_count": st["in_advantage_count"],
                    "in_disadvantage_count": st["in_disadvantage_count"],
                }
            )
        else:
            unknown_moves.append(
                {
                    "move_id": mid,
                    "count": count,
                    "share_pct": share_pct,
                    "match_ids": sorted(move_match_ids[mid]),
                    "sample_frames": list(move_sample_frames[mid]),
                    "turn_count": turn_cnt,
                    "hit_count": st["hit_count"],
                    "block_count": st["block_count"],
                    "whiff_count": st["whiff_count"],
                    "punished_count": st["punished_count"],
                    "avg_net_damage": avg_dmg,
                    "in_advantage_count": st["in_advantage_count"],
                    "in_disadvantage_count": st["in_disadvantage_count"],
                }
            )

    known_moves.sort(key=lambda item: (-int(item["count"]), int(item["move_id"])))
    unknown_moves.sort(key=lambda item: (-int(item["count"]), int(item["move_id"])))

    by_opponent: list[dict[str, Any]] = []
    for opp_name in sorted(opp_move_counts.keys()):
        counts_map = opp_move_counts[opp_name]
        opp_total = sum(counts_map.values())
        sorted_opp = sorted(counts_map.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        top_moves: list[dict[str, Any]] = []
        for mid, cnt in sorted_opp:
            if mid in moves_map:
                cmd = str(moves_map[mid].get("command") or f"id:{mid}")
                name = str(moves_map[mid].get("name") or "")
                is_known = True
                source = db_source_tag
            elif mid in custom_map:
                cmd = custom_map[mid]["command"]
                name = custom_map[mid]["name"] or "(사용자 매핑)"
                is_known = True
                source = "custom"
            else:
                cmd = f"ID #{mid}"
                name = "미등록 기술"
                is_known = False
                source = "unknown"
            top_moves.append(
                {
                    "move_id": mid,
                    "command": cmd,
                    "name": name,
                    "is_known": is_known,
                    "mapping_source": source,
                    "count": cnt,
                    "share_pct": (
                        round((cnt / opp_total) * 100.0, 2) if opp_total > 0 else 0.0
                    ),
                }
            )
        by_opponent.append(
            {
                "opponent": opp_name,
                "total_activations": opp_total,
                "top_moves": top_moves,
            }
        )

    known_activation_count = sum(int(m["count"]) for m in known_moves)
    unknown_activation_count = sum(int(m["count"]) for m in unknown_moves)

    result: dict[str, Any] = {
        "side": norm_side,
        "total_activations": total_activations,
        "known_activation_count": known_activation_count,
        "unknown_activation_count": unknown_activation_count,
        "unique_known_moves": len(known_moves),
        "unique_unknown_moves": len(unknown_moves),
        "opponent_filter": opp_filter_clean,
        "available_opponents": available_opponents,
        "known_moves": known_moves,
        "unknown_moves": unknown_moves,
        "by_opponent": by_opponent,
    }

    if norm_side == "p1" and include_opponent_usage:
        resolved_opp = (
            str(opponent_char or "").strip()
            or opp_filter_clean
            or _detect_primary_opponent(raw_frames, turns, match_opps)
        )
        if opponent_moves is not None:
            opp_moves_source = opponent_moves
        elif resolved_opp:
            opp_moves_source = load_character_moves(resolved_opp)
        else:
            opp_moves_source = []

        if opponent_game_move_ids_path is _UNSET:
            opp_gids_path: str | Path | None = (
                DATA_DIR / f"{character_slug(resolved_opp)}_game_move_ids.json"
                if resolved_opp
                else None
            )
        else:
            opp_gids_path = opponent_game_move_ids_path

        p2_res = analyze_move_usage(
            raw_frames,
            turns,
            opp_moves_source,
            custom_mappings=opponent_custom_mappings,
            opponent_filter=opp_filter_clean,
            matches_meta=matches_meta,
            min_hold_frames=min_hold_frames,
            game_move_ids_path=opp_gids_path,
            game_move_ids_payload=opponent_game_move_ids_payload,
            side="p2",
            include_opponent_usage=False,
        )
        result["opponent_usage"] = {
            "character": resolved_opp or "Unknown",
            "has_move_db": bool(opp_moves_source),
            "total_activations": p2_res["total_activations"],
            "known_activation_count": p2_res["known_activation_count"],
            "unknown_activation_count": p2_res["unknown_activation_count"],
            "unique_known_moves": p2_res["unique_known_moves"],
            "unique_unknown_moves": p2_res["unique_unknown_moves"],
            "known_moves": p2_res["known_moves"],
            "unknown_moves": p2_res["unknown_moves"],
        }

    return result
