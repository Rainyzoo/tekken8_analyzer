"""Convert 60fps raw frame logs into structured turn_events dictionaries."""

from __future__ import annotations

from typing import Any, Iterable

FLAG_NONE = 0
FLAG_GUARD = 1 << 0        # 1
FLAG_ATTACK = 1 << 1       # 2
FLAG_STEP_CW = 1 << 2      # 4
FLAG_STEP_CCW = 1 << 3     # 8
FLAG_HITSTUN = 1 << 4      # 16
FLAG_COUNTER = 1 << 5      # 32
FLAG_BLOCKSTUN = 1 << 6    # 64
FLAG_CROUCH = 1 << 7       # 128

IDLE_RESET_FRAMES = 15


def deduplicate_and_sort_frames(
    raw_frames: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Sort raw frames ascending by game_frame_count and keep first record per frame."""
    sorted_frames = sorted(
        raw_frames,
        key=lambda frame: int(frame["game_frame_count"]),
    )
    deduped: list[dict[str, Any]] = []
    seen_counts: set[int] = set()
    for frame in sorted_frames:
        frame_count = int(frame["game_frame_count"])
        if frame_count in seen_counts:
            continue
        seen_counts.add(frame_count)
        deduped.append(frame)
    return deduped


def is_hitstop_frame(prev: dict[str, Any], curr: dict[str, Any]) -> bool:
    """Return True when both players are stunned/recovering and frame values are frozen."""
    prev_p1_rem = int(prev.get("p1_rem_recovery") or 0)
    prev_p2_rem = int(prev.get("p2_rem_recovery") or 0)
    curr_p1_rem = int(curr.get("p1_rem_recovery") or 0)
    curr_p2_rem = int(curr.get("p2_rem_recovery") or 0)

    if curr_p1_rem <= 0 or curr_p2_rem <= 0:
        return False

    return (
        curr_p1_rem == prev_p1_rem
        and curr_p2_rem == prev_p2_rem
        and curr.get("p1_hp") == prev.get("p1_hp")
        and curr.get("p2_hp") == prev.get("p2_hp")
    )


def strip_hitstop_frames(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove hitstop freeze frames while preserving frame transitions."""
    if not frames:
        return []
    stripped = [frames[0]]
    for frame in frames[1:]:
        if not is_hitstop_frame(stripped[-1], frame):
            stripped.append(frame)
    return stripped


def _extract_step_dir(flags_iter: Iterable[int]) -> str:
    has_cw = False
    has_ccw = False
    for flags in flags_iter:
        if flags & FLAG_STEP_CW:
            has_cw = True
        if flags & FLAG_STEP_CCW:
            has_ccw = True
    if has_cw:
        return "cw"
    if has_ccw:
        return "ccw"
    return "none"


def _normalize_move_id(value: Any) -> int | None:
    if value is None:
        return None
    int_val = int(value)
    return None if int_val == 0 else int_val


def _norm_cmd(cmd: str | None) -> str:
    if not cmd:
        return ""
    text = cmd.strip().lower()
    if text.startswith("leo-"):
        text = text[4:]
    text = text.replace(" ", "").replace("ws+", "ws").replace("cd.", "qcf+")
    return text


def _parent_matches(
    prev_move_id: int | None,
    curr_move: dict[str, Any] | None,
    moves_map: dict[int, dict[str, Any]],
) -> bool:
    if prev_move_id is None or curr_move is None:
        return False
    parent_cmd = curr_move.get("parent_command")
    if not parent_cmd:
        return False
    prev_move = moves_map.get(prev_move_id)
    if prev_move is None:
        return True
    return _norm_cmd(prev_move.get("command")) == _norm_cmd(str(parent_cmd))


def _extract_exchange_advantage(
    seg: list[dict[str, Any]],
) -> tuple[int | None, int | None, str, float | None, bool, int | None]:
    """Extract (frame_adv, opp_last_block_adv, guard_stance, exit_distance, opp_recover_crouching, opp_move_id)."""
    contact_adv: int | None = None
    opp_block_adv: int | None = None
    guard_stance = "standing"
    exit_distance: float | None = None
    opp_recover_crouching = False
    seen_p1_blockstun = False
    opp_move_id: int | None = None

    for frame in seg:
        p1_rem = int(frame.get("p1_rem_recovery") or 0)
        p2_rem = int(frame.get("p2_rem_recovery") or 0)
        p1_flags = int(frame.get("p1_state_flags") or 0)
        p2_flags = int(frame.get("p2_state_flags") or 0)
        p2_mid = _normalize_move_id(frame.get("p2_move_id"))

        if seen_p1_blockstun and exit_distance is None:
            if p1_rem == 0 and not (p1_flags & FLAG_BLOCKSTUN):
                if frame.get("distance") is not None:
                    exit_distance = float(frame["distance"])
                opp_recover_crouching = bool(p2_flags & FLAG_CROUCH)

        if p1_rem > 0 and p2_rem > 0:
            contact_adv = p2_rem - p1_rem
            if p1_flags & FLAG_BLOCKSTUN:
                seen_p1_blockstun = True
                opp_block_adv = -(p2_rem - p1_rem)
                if p2_mid is not None:
                    opp_move_id = p2_mid
                if p1_flags & FLAG_CROUCH:
                    guard_stance = "crouching"
            elif p2_flags & (FLAG_BLOCKSTUN | FLAG_HITSTUN | FLAG_COUNTER):
                opp_block_adv = None
                guard_stance = "standing"
                seen_p1_blockstun = False
                opp_move_id = None
        elif contact_adv is None and ((p1_rem > 0) != (p2_rem > 0)):
            if (p1_flags & FLAG_BLOCKSTUN) or (
                p2_flags & (FLAG_BLOCKSTUN | FLAG_HITSTUN | FLAG_COUNTER)
            ):
                contact_adv = p2_rem - p1_rem
                if p1_flags & FLAG_BLOCKSTUN:
                    seen_p1_blockstun = True
                    opp_block_adv = -(p2_rem - p1_rem)
                    if p2_mid is not None:
                        opp_move_id = p2_mid
                    if p1_flags & FLAG_CROUCH:
                        guard_stance = "crouching"

    return (
        contact_adv,
        opp_block_adv,
        guard_stance,
        exit_distance,
        opp_recover_crouching,
        opp_move_id,
    )


def _finalize_turn(
    turn: dict[str, Any],
    moves_map: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    seg: list[dict[str, Any]] = turn["frames"]
    first = seg[0]
    last = seg[-1]

    action_type: str = turn["action_type"]
    move_id: int | None = turn["move_id"]

    start_p1_hp = int(turn["start_p1_hp"])
    start_p2_hp = int(turn["start_p2_hp"])
    end_p1_hp = int(last.get("p1_hp") if last.get("p1_hp") is not None else start_p1_hp)
    end_p2_hp = int(last.get("p2_hp") if last.get("p2_hp") is not None else start_p2_hp)

    p1_dmg = max(0, start_p1_hp - end_p1_hp)
    p2_dmg = max(0, start_p2_hp - end_p2_hp)
    net_damage = int(p2_dmg - p1_dmg)

    p1_flags_list = [int(f.get("p1_state_flags") or 0) for f in seg]
    p2_flags_list = [int(f.get("p2_state_flags") or 0) for f in seg]
    p1_step_dir = _extract_step_dir(p1_flags_list)
    opp_step_dir = _extract_step_dir(p2_flags_list)

    if action_type != "attack":
        outcome = "punished" if p1_dmg > 0 else "none"
    else:
        if any(f & FLAG_COUNTER for f in p2_flags_list):
            outcome = "counter"
        elif p2_dmg > 0 or any(f & FLAG_HITSTUN for f in p2_flags_list):
            outcome = "hit"
        elif p1_dmg > 0 or any(f & (FLAG_HITSTUN | FLAG_COUNTER) for f in p1_flags_list):
            outcome = "punished"
        elif any(f & FLAG_BLOCKSTUN for f in p2_flags_list):
            blk_adv: int | None = None
            for frame in seg:
                p2_flags = int(frame.get("p2_state_flags") or 0)
                if p2_flags & FLAG_BLOCKSTUN:
                    p1_rem = int(frame.get("p1_rem_recovery") or 0)
                    p2_rem = int(frame.get("p2_rem_recovery") or 0)
                    if p1_rem > 0 or p2_rem > 0:
                        blk_adv = p2_rem - p1_rem
                        break
            if blk_adv is None and move_id is not None and move_id in moves_map:
                blk_adv = int(moves_map[move_id].get("on_block", 0))
            outcome = "blocked_plus" if (blk_adv is not None and blk_adv > 0) else "blocked_safe"
        else:
            outcome = "whiffed"

    guard_stance = str(turn.get("guard_stance") or "standing")
    if action_type == "guard" and any(
        (f & FLAG_CROUCH) and (f & FLAG_BLOCKSTUN) for f in p1_flags_list
    ):
        guard_stance = "crouching"

    turn_dist = turn.get("distance")
    if turn_dist is None:
        turn_dist = float(first.get("distance") if first.get("distance") is not None else 0.0)

    event: dict[str, Any] = {
        "start_frame": int(first["game_frame_count"]),
        "frame_adv": int(turn["frame_adv"]),
        "distance": float(turn_dist),
        "p1_move_id": move_id,
        "p2_move_id": turn.get("p2_move_id"),
        "p1_action_type": action_type,
        "guard_stance": guard_stance,
        "action_context": str(turn.get("action_context") or "neutral"),
        "opp_recover_crouching": bool(turn.get("opp_recover_crouching", False)),
        "p1_step_dir": p1_step_dir,
        "opp_step_dir": opp_step_dir,
        "outcome": outcome,
        "net_damage": net_damage,
        "opp_last_block_adv": turn["opp_last_block_adv"],
    }
    if "match_id" in first and first["match_id"] is not None:
        event["match_id"] = first["match_id"]
    return event


def extract_turns(
    raw_frames: list[dict[str, Any]], moves_map: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Extract turn_events from 60fps raw_frames, stripping duplicates and hitstop."""
    if not raw_frames:
        return []

    deduped = deduplicate_and_sort_frames(raw_frames)
    active_frames = strip_hitstop_frames(deduped)

    turns: list[dict[str, Any]] = []
    current_turn: dict[str, Any] | None = None
    prev_frame: dict[str, Any] | None = None

    pending_frame_adv: int = 0
    pending_opp_last_block_adv: int | None = None
    pending_opp_move_id: int | None = None
    pending_guard_stance: str = "standing"
    pending_guard_turn_idx: int | None = None
    pending_punish_distance: float | None = None
    pending_opp_recover_crouching: bool = False
    pending_punish_window_captured: bool = False
    exchange_adv_locked: bool = False
    idle_ticks: int = 0

    last_p1_attack_move_id: int | None = None
    seen_p1_idle_since_attack: bool = False

    def _close_current_turn(direct_attack_chain: bool = False) -> None:
        nonlocal current_turn
        nonlocal pending_frame_adv
        nonlocal pending_opp_last_block_adv
        nonlocal pending_opp_move_id
        nonlocal pending_guard_stance
        nonlocal pending_guard_turn_idx
        nonlocal pending_punish_distance
        nonlocal pending_opp_recover_crouching
        nonlocal pending_punish_window_captured
        nonlocal exchange_adv_locked
        nonlocal last_p1_attack_move_id
        nonlocal seen_p1_idle_since_attack

        if current_turn is None:
            return

        seg = current_turn["frames"]
        closed_type = current_turn["action_type"]
        closed_move_id = current_turn["move_id"]
        event = _finalize_turn(current_turn, moves_map)
        turns.append(event)
        turn_idx = len(turns) - 1

        if closed_type == "attack":
            last_p1_attack_move_id = closed_move_id
            seen_p1_idle_since_attack = not direct_attack_chain
        else:
            last_p1_attack_move_id = None
            seen_p1_idle_since_attack = False

        contact_adv, opp_blk_adv, g_stance, exit_dist, exit_opp_crouch, opp_mid = (
            _extract_exchange_advantage(seg)
        )
        if contact_adv is not None:
            pending_frame_adv = contact_adv
            exchange_adv_locked = True
            if opp_blk_adv is not None:
                pending_opp_last_block_adv = opp_blk_adv
                pending_opp_move_id = opp_mid
                pending_guard_stance = g_stance
                pending_guard_turn_idx = turn_idx if closed_type == "guard" else None
                pending_punish_distance = exit_dist
                pending_opp_recover_crouching = exit_opp_crouch
                pending_punish_window_captured = exit_dist is not None
                if opp_mid is not None and closed_type == "guard":
                    turns[turn_idx]["p2_move_id"] = opp_mid
                if exit_dist is not None:
                    turns[turn_idx]["distance"] = exit_dist
                    turns[turn_idx]["opp_recover_crouching"] = exit_opp_crouch
            else:
                pending_opp_last_block_adv = None
                pending_opp_move_id = None
                pending_guard_stance = "standing"
                pending_guard_turn_idx = None
                pending_punish_distance = None
                pending_opp_recover_crouching = False
                pending_punish_window_captured = False

        current_turn = None

    def _flush_unpunished_guard() -> None:
        nonlocal pending_opp_last_block_adv
        nonlocal pending_opp_move_id
        nonlocal pending_guard_stance
        nonlocal pending_guard_turn_idx
        nonlocal pending_punish_distance
        nonlocal pending_opp_recover_crouching
        nonlocal pending_punish_window_captured

        if (
            pending_opp_last_block_adv is not None
            and pending_guard_turn_idx is not None
        ):
            guard_turn = turns[pending_guard_turn_idx]
            guard_turn["opp_last_block_adv"] = pending_opp_last_block_adv
            guard_turn["guard_stance"] = pending_guard_stance
            guard_turn["opp_recover_crouching"] = pending_opp_recover_crouching
            if pending_opp_move_id is not None:
                guard_turn["p2_move_id"] = pending_opp_move_id
            if pending_punish_distance is not None:
                guard_turn["distance"] = pending_punish_distance

        pending_opp_last_block_adv = None
        pending_opp_move_id = None
        pending_guard_stance = "standing"
        pending_guard_turn_idx = None
        pending_punish_distance = None
        pending_opp_recover_crouching = False
        pending_punish_window_captured = False

    for frame in active_frames:
        p1_move_id = _normalize_move_id(frame.get("p1_move_id"))
        p2_move_id = _normalize_move_id(frame.get("p2_move_id"))
        p1_flags = int(frame.get("p1_state_flags") or 0)
        p2_flags = int(frame.get("p2_state_flags") or 0)
        p1_rem = int(frame.get("p1_rem_recovery") or 0)
        p2_rem = int(frame.get("p2_rem_recovery") or 0)

        is_p1_blockstun = bool(p1_flags & FLAG_BLOCKSTUN)
        is_p1_hitstun = bool(p1_flags & (FLAG_HITSTUN | FLAG_COUNTER))
        is_p1_stepping = bool(p1_flags & (FLAG_STEP_CW | FLAG_STEP_CCW))
        is_p1_guarding = bool(p1_flags & FLAG_GUARD)

        closed_by_direct_attack_chain = False

        # Check if an open turn needs to be closed on this frame
        if current_turn is not None:
            ctype = current_turn["action_type"]
            cmove = current_turn["move_id"]

            if ctype == "attack":
                new_attack_started = (
                    p1_move_id is not None and p1_move_id != cmove
                ) or (
                    p1_move_id is not None
                    and p1_move_id == cmove
                    and current_turn["seen_null_move"]
                )
                attack_finished = (
                    p1_move_id is None
                    and p1_rem == 0
                    and not (p1_flags & FLAG_ATTACK)
                )
                if new_attack_started:
                    closed_by_direct_attack_chain = True
                    _close_current_turn(direct_attack_chain=True)
                elif attack_finished:
                    _close_current_turn(direct_attack_chain=False)
            elif ctype == "sidestep":
                if p1_move_id is not None or not is_p1_stepping:
                    _close_current_turn(direct_attack_chain=False)
            elif ctype == "guard":
                if p1_move_id is not None or (
                    not is_p1_guarding and not is_p1_blockstun
                ):
                    _close_current_turn(direct_attack_chain=False)

        # Append to open turn if still open
        if current_turn is not None:
            if p1_move_id is None:
                current_turn["seen_null_move"] = True
            current_turn["frames"].append(frame)
            prev_frame = frame
            continue

        # Not inside an open turn: track recovery / frame advantage state
        # Only capture recovery frames when P1 is NOT initiating a move and advantage is not yet locked.
        if p1_move_id is None and not exchange_adv_locked:
            in_stun = is_p1_blockstun or is_p1_hitstun or bool(
                p2_flags & (FLAG_BLOCKSTUN | FLAG_HITSTUN | FLAG_COUNTER)
            )
            if p1_rem > 0 and p2_rem > 0:
                pending_frame_adv = p2_rem - p1_rem
                exchange_adv_locked = True
                if is_p1_blockstun:
                    pending_opp_last_block_adv = -(p2_rem - p1_rem)
                    if p2_move_id is not None:
                        pending_opp_move_id = p2_move_id
                    pending_guard_stance = (
                        "crouching" if (p1_flags & FLAG_CROUCH) else "standing"
                    )
                    pending_punish_distance = None
                    pending_opp_recover_crouching = False
                    pending_punish_window_captured = False
                elif p2_flags & (FLAG_BLOCKSTUN | FLAG_HITSTUN | FLAG_COUNTER):
                    pending_opp_last_block_adv = None
                    pending_opp_move_id = None
                    pending_guard_stance = "standing"
                    pending_guard_turn_idx = None
                    pending_punish_distance = None
                    pending_opp_recover_crouching = False
                    pending_punish_window_captured = False
                idle_ticks = 0
            elif ((p1_rem > 0) != (p2_rem > 0)) and in_stun:
                pending_frame_adv = p2_rem - p1_rem
                exchange_adv_locked = True
                if is_p1_blockstun:
                    pending_opp_last_block_adv = -(p2_rem - p1_rem)
                    if p2_move_id is not None:
                        pending_opp_move_id = p2_move_id
                    pending_guard_stance = (
                        "crouching" if (p1_flags & FLAG_CROUCH) else "standing"
                    )
                    pending_punish_distance = None
                    pending_opp_recover_crouching = False
                    pending_punish_window_captured = False
                idle_ticks = 0

        # Capture exact distance & opponent stance when P1 exits blockstun (punish window opens)
        if (
            pending_opp_last_block_adv is not None
            and not pending_punish_window_captured
            and p1_rem == 0
            and not is_p1_blockstun
        ):
            if frame.get("distance") is not None:
                pending_punish_distance = float(frame["distance"])
            pending_opp_recover_crouching = bool(p2_flags & FLAG_CROUCH)
            pending_punish_window_captured = True

        # If opponent finished recovery after blockstun without P1 attacking, flush missed punish onto guard turn
        if p2_rem == 0 and p1_rem == 0 and p1_move_id is None:
            _flush_unpunished_guard()

        # Determine if P1 initiates a new turn on this frame
        new_action_type: str | None = None
        new_move_id: int | None = None
        if not is_p1_blockstun and not is_p1_hitstun:
            if p1_move_id is not None:
                new_action_type = "attack"
                new_move_id = p1_move_id
            elif is_p1_stepping:
                new_action_type = "sidestep"
                new_move_id = None
            elif is_p1_guarding and (
                pending_frame_adv < 0
                or pending_opp_last_block_adv is not None
                or p2_move_id is not None
            ):
                new_action_type = "guard"
                new_move_id = None

        if new_action_type is not None:
            if exchange_adv_locked:
                turn_frame_adv = pending_frame_adv
            elif p1_move_id is None and p2_rem > 0:
                turn_frame_adv = p2_rem - p1_rem
            elif new_action_type == "attack" and p2_rem > 0:
                turn_frame_adv = p2_rem
            else:
                turn_frame_adv = 0

            if new_action_type == "attack":
                turn_opp_block_adv = pending_opp_last_block_adv
                turn_p2_move_id = (
                    pending_opp_move_id
                    if pending_opp_last_block_adv is not None
                    else None
                )
                turn_guard_stance = pending_guard_stance
                turn_opp_recover_crouching = (
                    pending_opp_recover_crouching
                    if pending_opp_last_block_adv is not None
                    else False
                )
                turn_distance: float | None = (
                    pending_punish_distance
                    if (pending_opp_last_block_adv is not None and pending_punish_distance is not None)
                    else None
                )
                pending_guard_turn_idx = None
                pending_opp_last_block_adv = None
                pending_opp_move_id = None
                pending_guard_stance = "standing"
                pending_punish_distance = None
                pending_opp_recover_crouching = False
                pending_punish_window_captured = False

                curr_move = moves_map.get(new_move_id) if new_move_id is not None else None
                if (
                    curr_move is not None
                    and str(curr_move.get("stance", "")).lower() == "stance"
                ):
                    turn_action_context = "stance_followup"
                elif last_p1_attack_move_id is not None and (
                    closed_by_direct_attack_chain
                    or not seen_p1_idle_since_attack
                    or (
                        curr_move is not None
                        and bool(curr_move.get("parent_command"))
                        and idle_ticks < IDLE_RESET_FRAMES
                        and _parent_matches(last_p1_attack_move_id, curr_move, moves_map)
                    )
                ):
                    turn_action_context = "string_extension"
                else:
                    turn_action_context = "neutral"
            else:
                # Guard or sidestep does not immediately consume pending_opp_last_block_adv
                turn_opp_block_adv = None
                turn_p2_move_id = (
                    p2_move_id
                    if (new_action_type == "guard" and p2_move_id is not None)
                    else None
                )
                turn_guard_stance = (
                    "crouching"
                    if (new_action_type == "guard" and (p1_flags & FLAG_CROUCH))
                    else "standing"
                )
                turn_opp_recover_crouching = False
                turn_distance = None
                turn_action_context = "neutral"

            pending_frame_adv = 0
            exchange_adv_locked = False
            idle_ticks = 0

            hp_ref = prev_frame if prev_frame is not None else frame
            start_p1_hp = int(
                hp_ref.get("p1_hp") if hp_ref.get("p1_hp") is not None else 180
            )
            start_p2_hp = int(
                hp_ref.get("p2_hp") if hp_ref.get("p2_hp") is not None else 180
            )

            current_turn = {
                "action_type": new_action_type,
                "move_id": new_move_id,
                "p2_move_id": turn_p2_move_id,
                "frame_adv": turn_frame_adv,
                "distance": turn_distance,
                "opp_last_block_adv": turn_opp_block_adv,
                "guard_stance": turn_guard_stance,
                "action_context": turn_action_context,
                "opp_recover_crouching": turn_opp_recover_crouching,
                "start_p1_hp": start_p1_hp,
                "start_p2_hp": start_p2_hp,
                "seen_null_move": False,
                "frames": [frame],
            }
        else:
            if (
                p1_rem == 0
                and p2_rem == 0
                and p1_move_id is None
                and not is_p1_guarding
                and not is_p1_stepping
            ):
                idle_ticks += 1
                seen_p1_idle_since_attack = True
                if idle_ticks >= IDLE_RESET_FRAMES:
                    pending_frame_adv = 0
                    exchange_adv_locked = False
                    last_p1_attack_move_id = None
                    _flush_unpunished_guard()
            else:
                idle_ticks = 0

        prev_frame = frame

    if current_turn is not None:
        _close_current_turn(direct_attack_chain=False)
    _flush_unpunished_guard()

    return turns
