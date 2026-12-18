"""Core turn-level analytical engine for tekken8_analyzer Phase 1."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from parser.move_classifier import classify_move

SUCCESS_OUTCOMES = {"hit", "counter", "blocked_plus"}


def calculate_advantage_ev(
    events: list[dict[str, Any]], moves_map: dict[int, dict[str, Any]]
) -> dict[str, dict[str, float | int]]:
    """Compute pick_rate, success_rate, and eDMG per tactical bucket for +1~+9 advantage turns."""
    adv_events = [
        event
        for event in events
        if event.get("frame_adv") is not None and 1 <= int(event["frame_adv"]) <= 9
    ]
    total_adv = len(adv_events)
    if total_adv == 0:
        return {}

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in adv_events:
        move_id = event.get("p1_move_id")
        if move_id is not None and move_id in moves_map:
            bucket = classify_move(moves_map[move_id])
        else:
            bucket = "other"
        grouped[bucket].append(event)

    results: dict[str, dict[str, float | int]] = {}
    for bucket, bucket_events in grouped.items():
        count = len(bucket_events)
        success_count = sum(
            1 for event in bucket_events if event.get("outcome") in SUCCESS_OUTCOMES
        )
        total_damage = sum(float(event.get("net_damage") or 0) for event in bucket_events)

        results[bucket] = {
            "count": count,
            "pick_rate": round((count / total_adv) * 100.0, 2),
            "success_rate": round((success_count / count) * 100.0, 2),
            "edmg": round(total_damage / count, 2),
        }

    return results


STRING_LOSS_OUTCOMES = {
    "opp_counter",
    "whiff_punished",
    "interrupted",
    "punished",
    "hit_by_opp",
    "countered",
}
BLOCKED_SURVIVED_OUTCOMES = {"blocked", "blocked_minus", "blocked_plus", "blocked_safe"}


def evaluate_punish_opportunities(
    events: list[dict[str, Any]],
    moves_map: dict[int, dict[str, Any]],
    reach_margin: float = 0.15,
    *,
    opponent_moves_map: dict[int, dict[str, Any]] | None = None,
    opponent_char: str | None = None,
) -> dict[str, Any]:
    """Classify missed punishes into confirmed_misses, borderline_misses, and pushback_safe."""
    confirmed_misses: list[dict[str, Any]] = []
    borderline_misses: list[dict[str, Any]] = []
    pushback_safe: list[dict[str, Any]] = []

    unique_moves = list(
        {
            int(m.get("move_id", idx)): m
            for idx, m in enumerate(moves_map.values())
            if not m.get("is_shared_starter")
        }.values()
    )
    sorted_moves = sorted(
        unique_moves,
        key=lambda m: (int(m.get("startup", 999)), int(m.get("move_id", 0))),
    )

    for event in events:
        opp_adv = event.get("opp_last_block_adv")
        if opp_adv is None or int(opp_adv) > -10:
            continue

        opp_adv_int = int(opp_adv)
        punish_window = abs(opp_adv_int)

        move_id = event.get("p1_move_id")
        if move_id is None:
            reason = "no_punish_attempted"
            used_startup: int | None = None
        else:
            move = moves_map.get(move_id)
            if move is None or int(move["startup"]) <= punish_window:
                continue
            reason = "startup_too_slow"
            used_startup = int(move["startup"])

        guard_stance = str(event.get("guard_stance") or "standing").lower()
        allowed_stances = ("ws", "crouching") if guard_stance == "crouching" else ("standing",)
        opp_crouching = bool(event.get("opp_recover_crouching", False))

        eligible_moves = [
            m
            for m in sorted_moves
            if int(m.get("startup", 999)) <= punish_window
            and m.get("can_punish", True) is True
            and str(m.get("stance", "standing")).lower() in allowed_stances
            and (
                not opp_crouching
                or str(m.get("first_hit_level") or m.get("hit_level") or "mid").lower() != "high"
            )
        ]
        if not eligible_moves:
            continue

        event_dist_raw = event.get("distance")
        event_dist = float(event_dist_raw) if event_dist_raw is not None else None

        confirmed_moves: list[dict[str, Any]] = []
        borderline_moves: list[dict[str, Any]] = []
        for m in eligible_moves:
            reach_raw = m.get("max_reach")
            if event_dist is None or reach_raw is None:
                confirmed_moves.append(m)
            else:
                reach = float(reach_raw)
                if event_dist <= reach - reach_margin + 1e-9:
                    confirmed_moves.append(m)
                elif event_dist <= reach + reach_margin + 1e-9:
                    borderline_moves.append(m)

        if confirmed_moves:
            range_status = "confirmed_miss"
            recommended_moves = [str(m["command"]) for m in confirmed_moves]
            target_bucket = confirmed_misses
        elif borderline_moves:
            range_status = "borderline_range"
            recommended_moves = [str(m["command"]) for m in borderline_moves]
            target_bucket = borderline_misses
        else:
            range_status = "pushback_safe"
            recommended_moves = []
            target_bucket = pushback_safe

        opp_mid_raw = (
            event.get("p2_move_id")
            if event.get("p2_move_id") is not None
            else event.get("opp_move_id")
        )
        opp_mid = (
            int(opp_mid_raw)
            if opp_mid_raw is not None and int(opp_mid_raw) > 0
            else None
        )
        opp_move = (
            opponent_moves_map.get(opp_mid)
            if (opponent_moves_map and opp_mid is not None)
            else None
        )
        resolved_opp_char = (
            str(
                opponent_char
                or (opp_move.get("character") if isinstance(opp_move, dict) else "")
                or event.get("p2_char")
                or event.get("opponent")
                or ""
            ).strip()
            or None
        )
        opp_cmd = (
            str(opp_move.get("command") or "").strip() or None
            if isinstance(opp_move, dict)
            else None
        )
        opp_name = (
            str(opp_move.get("name") or "").strip() or None
            if isinstance(opp_move, dict)
            else None
        )
        opp_leo_punish = (
            [str(p) for p in (opp_move.get("leo_punish") or []) if str(p).strip()]
            if isinstance(opp_move, dict)
            else []
        )
        if range_status == "pushback_safe":
            recommended_leo_punish: list[str] = []
        elif opp_leo_punish:
            recommended_leo_punish = opp_leo_punish
        else:
            recommended_leo_punish = list(recommended_moves)

        char_prefix = f"{resolved_opp_char} " if resolved_opp_char else ""
        opp_move_label = f"{char_prefix}{opp_cmd} ({opp_adv_int}F)" if opp_cmd else None

        if opp_cmd:
            if reason == "no_punish_attempted":
                detail = (
                    f"{char_prefix}{opp_cmd} ({opp_adv_int}F) 가드 후 딜캐 누락"
                    f" — {guard_stance} 가드 후 반격 기술을 입력하지 않았습니다."
                )
            else:
                used_cmd = moves_map[move_id].get("command") if move_id is not None else "?"
                detail = (
                    f"{char_prefix}{opp_cmd} ({opp_adv_int}F) 가드 후 딜캐 누락"
                    f" — 발동 {used_startup}F 기술({used_cmd})을 사용해 확정 딜캐({punish_window}F)를 놓쳤습니다."
                )
        elif reason == "no_punish_attempted":
            detail = (
                f"{guard_stance} 가드 후 상대 불리 {opp_adv_int}F"
                f"(딜캐 가능 {punish_window}F) 상황에서 반격 기술을 입력하지 않았습니다."
            )
        else:
            used_cmd = moves_map[move_id].get("command") if move_id is not None else "?"
            detail = (
                f"{guard_stance} 가드 후 상대 불리 {opp_adv_int}F 상황에서 발동 {used_startup}F 기술"
                f"({used_cmd})을 사용해 확정 딜캐({punish_window}F)를 놓쳤습니다."
            )

        target_bucket.append(
            {
                "turn_id": event.get("turn_id"),
                "match_id": event.get("match_id"),
                "start_frame": event.get("start_frame"),
                "guard_stance": guard_stance,
                "opp_recover_crouching": opp_crouching,
                "distance": event_dist,
                "range_status": range_status,
                "opp_last_block_adv": opp_adv_int,
                "punish_window": punish_window,
                "p1_move_id": move_id,
                "p2_move_id": opp_mid,
                "opponent_char": resolved_opp_char,
                "opponent_move_command": opp_cmd,
                "opponent_move_name": opp_name,
                "opponent_move_label": opp_move_label,
                "used_startup": used_startup,
                "reason": reason,
                "detail": detail,
                "recommended_moves": recommended_moves,
                "recommended_leo_punish": recommended_leo_punish,
            }
        )

    return {
        "confirmed_misses": confirmed_misses,
        "borderline_misses": borderline_misses,
        "pushback_safe": pushback_safe,
    }


def detect_missed_punishes(
    events: list[dict[str, Any]],
    moves_map: dict[int, dict[str, Any]],
    reach_margin: float = 0.15,
    *,
    opponent_moves_map: dict[int, dict[str, Any]] | None = None,
    opponent_char: str | None = None,
) -> list[dict[str, Any]]:
    """Detect missed or too-slow punishes within punish reach (excluding pushback_safe)."""
    evaluated = evaluate_punish_opportunities(
        events,
        moves_map,
        reach_margin=reach_margin,
        opponent_moves_map=opponent_moves_map,
        opponent_char=opponent_char,
    )
    return evaluated["confirmed_misses"] + evaluated["borderline_misses"]


def audit_reasoning(
    events: list[dict[str, Any]], moves_map: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Audit each turn's tactical intent and decision quality using context and outcome."""
    audited: list[dict[str, Any]] = []
    streaks: dict[Any, tuple[int | None, int]] = {}
    string_loss_streaks: dict[Any, int] = defaultdict(int)

    for event in events:
        entry = dict(event)
        match_id = entry.get("match_id")
        action_type = entry.get("p1_action_type")
        action_context = str(entry.get("action_context") or "neutral")
        move_id = entry.get("p1_move_id")
        frame_adv = entry.get("frame_adv")
        distance = entry.get("distance")
        outcome = str(entry.get("outcome") or "none")
        net_damage = int(entry.get("net_damage") or 0)
        opp_step_dir = entry.get("opp_step_dir")
        opp_last_block_adv = entry.get("opp_last_block_adv")

        is_attack = (action_type == "attack") or (
            action_type is None and move_id is not None
        )
        move = moves_map.get(move_id) if move_id is not None else None
        bucket = classify_move(move) if move is not None else "other"

        prev_move_id, prev_streak = streaks.get(match_id, (None, 0))
        if is_attack and move_id is not None:
            streak = (prev_streak + 1) if prev_move_id == move_id else 1
            streaks[match_id] = (move_id, streak)
        else:
            streak = 0
            streaks[match_id] = (None, 0)

        is_reversal = bool(
            move is not None
            and (
                move.get("is_power_crush")
                or move.get("is_evasive_or_parry")
                or move.get("is_evasive")
            )
        )

        if streak >= 3:
            verdict = "autopilot_repeat"
            intent = "autopilot_habit"
        elif is_attack and action_context in ("string_extension", "stance_followup"):
            is_string_loss = (outcome in STRING_LOSS_OUTCOMES) or (net_damage < 0)
            if is_string_loss:
                string_loss_streaks[match_id] += 1
                if string_loss_streaks[match_id] >= 2:
                    verdict = "string_risk"
                    intent = "repeated_string_loss"
                else:
                    verdict = "valid_read"
                    intent = f"{action_context}_pressure"
            else:
                string_loss_streaks[match_id] = 0
                verdict = "valid_read"
                intent = f"{action_context}_pressure"
        elif (
            is_attack
            and action_context == "neutral"
            and frame_adv is not None
            and int(frame_adv) <= -3
        ):
            if is_reversal:
                verdict = "calculated_gamble"
                intent = "armor_or_evasive_read"
            elif outcome in ("hit", "counter"):
                verdict = "interrupt_success"
                intent = "disadvantage_interrupt"
            elif outcome in BLOCKED_SURVIVED_OUTCOMES and net_damage >= 0:
                verdict = "risky_unpunished"
                intent = "disadvantage_mash_blocked"
            else:
                verdict = "unjustified_risk"
                intent = "disadvantage_mash"
        elif (
            is_attack
            and distance is not None
            and float(distance) > 2.5
            and outcome == "whiffed"
        ):
            verdict = "unjustified_risk"
            intent = "out_of_range_whiff"
        else:
            verdict = "valid_read"
            if action_type == "guard":
                intent = "defensive_guard"
            elif action_type == "sidestep":
                if frame_adv is not None and int(frame_adv) < 0:
                    intent = "defensive_sidestep"
                else:
                    intent = "offensive_sidestep"
            elif is_attack:
                if (
                    opp_last_block_adv is not None
                    and int(opp_last_block_adv) <= -10
                    and move is not None
                    and int(move["startup"]) <= abs(int(opp_last_block_adv))
                ):
                    intent = "block_punish"
                elif is_reversal and frame_adv is not None and int(frame_adv) <= -3:
                    intent = "armor_or_evasive_read"
                elif (
                    opp_step_dir in ("cw", "ccw")
                    and move is not None
                    and (move.get("is_homing") or move.get(f"tracks_{opp_step_dir}"))
                ):
                    intent = "step_catch"
                elif frame_adv is not None and int(frame_adv) > 0:
                    intent = f"advantage_{bucket}"
                else:
                    intent = f"neutral_{bucket}"
            else:
                intent = "neutral_action"

        entry["inferred_intent"] = intent
        entry["reasoning_verdict"] = verdict
        audited.append(entry)

    return audited
