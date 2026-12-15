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


def detect_missed_punishes(
    events: list[dict[str, Any]], moves_map: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Detect missed or too-slow punishes when guarding moves at -10 or worse."""
    missed: list[dict[str, Any]] = []

    sorted_moves = sorted(
        moves_map.values(),
        key=lambda m: (int(m.get("startup", 999)), int(m.get("move_id", 0))),
    )

    for event in events:
        opp_adv = event.get("opp_last_block_adv")
        if opp_adv is None or int(opp_adv) > -10:
            continue

        opp_adv_int = int(opp_adv)
        punish_window = abs(opp_adv_int)
        guard_stance = str(event.get("guard_stance") or "standing").lower()
        required_stance = "ws" if guard_stance == "crouching" else "standing"

        recommended_moves = [
            str(m["command"])
            for m in sorted_moves
            if int(m.get("startup", 999)) <= punish_window
            and m.get("can_punish", True) is True
            and str(m.get("stance", "standing")).lower() == required_stance
        ]

        move_id = event.get("p1_move_id")
        if move_id is None:
            missed.append(
                {
                    "turn_id": event.get("turn_id"),
                    "match_id": event.get("match_id"),
                    "start_frame": event.get("start_frame"),
                    "guard_stance": guard_stance,
                    "opp_last_block_adv": opp_adv_int,
                    "punish_window": punish_window,
                    "p1_move_id": None,
                    "used_startup": None,
                    "reason": "no_punish_attempted",
                    "detail": (
                        f"{guard_stance} 가드 후 상대 불리 {opp_adv_int}F"
                        f"(딜캐 가능 {punish_window}F) 상황에서 반격 기술을 입력하지 않았습니다."
                    ),
                    "recommended_moves": recommended_moves,
                }
            )
            continue

        move = moves_map.get(move_id)
        if move is not None and int(move["startup"]) > punish_window:
            used_startup = int(move["startup"])
            missed.append(
                {
                    "turn_id": event.get("turn_id"),
                    "match_id": event.get("match_id"),
                    "start_frame": event.get("start_frame"),
                    "guard_stance": guard_stance,
                    "opp_last_block_adv": opp_adv_int,
                    "punish_window": punish_window,
                    "p1_move_id": move_id,
                    "used_startup": used_startup,
                    "reason": "startup_too_slow",
                    "detail": (
                        f"{guard_stance} 가드 후 상대 불리 {opp_adv_int}F 상황에서 발동 {used_startup}F 기술"
                        f"({move.get('command')})을 사용해 확정 딜캐({punish_window}F)를 놓쳤습니다."
                    ),
                    "recommended_moves": recommended_moves,
                }
            )

    return missed


def audit_reasoning(
    events: list[dict[str, Any]], moves_map: dict[int, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Audit each turn's tactical intent and decision quality without mutating inputs."""
    audited: list[dict[str, Any]] = []
    streaks: dict[Any, tuple[int | None, int]] = {}

    for event in events:
        entry = dict(event)
        match_id = entry.get("match_id")
        action_type = entry.get("p1_action_type")
        move_id = entry.get("p1_move_id")
        frame_adv = entry.get("frame_adv")
        distance = entry.get("distance")
        outcome = entry.get("outcome")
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

        if streak >= 3:
            verdict = "autopilot_repeat"
            intent = "autopilot_habit"
        elif (
            is_attack
            and frame_adv is not None
            and int(frame_adv) <= -4
            and bucket != "evasive_armor"
        ):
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
                elif (
                    frame_adv is not None
                    and int(frame_adv) <= -4
                    and bucket == "evasive_armor"
                ):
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
