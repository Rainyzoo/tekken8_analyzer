"""Deathmatch adaptation tracking and opponent-reaction counter adjustment."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from analyzer.core_engine import SUCCESS_OUTCOMES
from parser.move_classifier import (
    classify_move,
    filter_practical_moves,
    recommend_step_counter,
)

REACTION_KEYS = ("step_cw", "step_ccw", "mash", "stand_guard", "other")


def _bucket_stats(
    matches: list[list[dict[str, Any]]], moves_map: dict[int, dict[str, Any]]
) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = defaultdict(lambda: {"count": 0, "success": 0})
    for match_turns in matches:
        for event in match_turns:
            move_id = event.get("p1_move_id")
            if move_id is None:
                continue
            bucket = (
                classify_move(moves_map[move_id])
                if move_id in moves_map
                else "other"
            )
            stats[bucket]["count"] += 1
            if event.get("outcome") in SUCCESS_OUTCOMES:
                stats[bucket]["success"] += 1
    return stats


def analyze_adaptation(
    match_turns_list: list[list[dict[str, Any]]],
    moves_map: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """Compare early vs late deathmatch bucket success rates and flag >=15%p drops."""
    total_matches = len(match_turns_list)
    if total_matches < 2:
        return {
            "total_matches": total_matches,
            "early_match_count": total_matches,
            "late_match_count": 0,
            "bucket_trends": {},
            "stagnated_buckets": [],
        }

    mid = total_matches // 2
    early_matches = match_turns_list[:mid]
    late_matches = match_turns_list[mid:]

    early_stats = _bucket_stats(early_matches, moves_map)
    late_stats = _bucket_stats(late_matches, moves_map)

    all_buckets = sorted(set(early_stats.keys()) | set(late_stats.keys()))
    bucket_trends: dict[str, dict[str, Any]] = {}
    stagnated_pairs: list[tuple[float, str]] = []

    for bucket in all_buckets:
        early_count = early_stats[bucket]["count"]
        late_count = late_stats[bucket]["count"]
        early_rate = (
            round((early_stats[bucket]["success"] / early_count) * 100.0, 2)
            if early_count > 0
            else 0.0
        )
        late_rate = (
            round((late_stats[bucket]["success"] / late_count) * 100.0, 2)
            if late_count > 0
            else 0.0
        )
        delta_pp: float | None = (
            round(late_rate - early_rate, 2)
            if (early_count > 0 and late_count > 0)
            else None
        )
        stagnated = delta_pp is not None and delta_pp <= -15.0
        if stagnated and delta_pp is not None:
            stagnated_pairs.append((delta_pp, bucket))

        bucket_trends[bucket] = {
            "early_count": early_count,
            "early_success_rate": early_rate,
            "late_count": late_count,
            "late_success_rate": late_rate,
            "delta_pp": delta_pp,
            "stagnated": stagnated,
        }

    stagnated_pairs.sort(key=lambda pair: (pair[0], pair[1]))
    stagnated_buckets = [bucket for _, bucket in stagnated_pairs]

    return {
        "total_matches": total_matches,
        "early_match_count": len(early_matches),
        "late_match_count": len(late_matches),
        "bucket_trends": bucket_trends,
        "stagnated_buckets": stagnated_buckets,
    }


def _classify_opponent_reaction(event: dict[str, Any]) -> str:
    opp_step = str(event.get("opp_step_dir") or "none").lower()
    if opp_step == "cw":
        return "step_cw"
    if opp_step == "ccw":
        return "step_ccw"

    outcome = str(event.get("outcome") or "none")
    if event.get("opp_action_type") == "attack" or outcome in ("counter", "punished"):
        return "mash"
    if outcome in ("blocked_safe", "blocked_plus"):
        return "stand_guard"
    return "other"


def recommend_counter_adjustment(
    recent_events: list[dict[str, Any]],
    moves_map: dict[int, dict[str, Any]],
    window: int = 5,
) -> dict[str, Any]:
    """Inspect recent advantage exchanges and recommend counter moves when a reaction >= 50%."""
    if window <= 0:
        raise ValueError(f"window must be positive, got {window}")

    adv_events = [
        event
        for event in recent_events
        if event.get("frame_adv") is not None and 1 <= int(event["frame_adv"]) <= 9
    ]
    sample = adv_events[-window:]
    sample_size = len(sample)

    if sample_size == 0:
        return {
            "sample_size": 0,
            "window": window,
            "dominant_reaction": None,
            "dominant_rate": 0.0,
            "reaction_rates": {},
            "strategy": "insufficient_data",
            "recommended_moves": [],
            "reason": "유리 프레임(+1~+9) 교전 데이터가 부족해 역파훼 추천을 산출할 수 없습니다.",
        }

    counts = Counter(_classify_opponent_reaction(event) for event in sample)
    reaction_rates = {
        key: round((counts.get(key, 0) / sample_size) * 100.0, 2)
        for key in REACTION_KEYS
    }

    actionable_keys = ("step_cw", "step_ccw", "mash", "stand_guard")
    dominant_key = max(actionable_keys, key=lambda key: reaction_rates[key])
    max_rate = reaction_rates[dominant_key]

    if max_rate < 50.0:
        return {
            "sample_size": sample_size,
            "window": window,
            "dominant_reaction": None,
            "dominant_rate": max_rate,
            "reaction_rates": reaction_rates,
            "strategy": "balanced_mixup",
            "recommended_moves": [],
            "reason": (
                f"최근 {sample_size}회 유리 프레임 교전에서 단일 방어 패턴 비중이 50% 미만"
                f"(최대 {dominant_key}: {max_rate:.1f}%)이므로 기존 이지선다 운영을 유지하세요."
            ),
        }

    unique_moves = list(
        {
            int(m.get("move_id", idx)): m
            for idx, m in enumerate(moves_map.values())
            if not m.get("is_shared_starter")
        }.values()
    )
    practical = filter_practical_moves(unique_moves, max_difficulty=3)
    if not practical:
        practical = unique_moves

    if dominant_key == "step_cw":
        strategy = "anti_step_cw"
        recommended_moves = recommend_step_counter(practical, "cw", max_startup=18)
        reason = (
            f"최근 {sample_size}회 유리 프레임 교전 중 시계 횡신(CW) 비중이 "
            f"{max_rate:.1f}%에 달하므로 시계 방향 추적기 및 호밍기 비중을 높이세요."
        )
    elif dominant_key == "step_ccw":
        strategy = "anti_step_ccw"
        recommended_moves = recommend_step_counter(practical, "ccw", max_startup=18)
        reason = (
            f"최근 {sample_size}회 유리 프레임 교전 중 반시계 횡신(CCW) 비중이 "
            f"{max_rate:.1f}%에 달하므로 반시계 방향 추적기 및 호밍기 비중을 높이세요."
        )
    elif dominant_key == "mash":
        strategy = "frame_trap_ch"
        candidates = [
            move
            for move in practical
            if str(move.get("hit_level", "")).lower() != "low"
            and (
                int(move.get("startup", 999)) <= 15
                or (
                    int(move.get("startup", 999)) <= 18
                    and int(move.get("on_ch", 0)) >= 14
                )
            )
        ]
        candidates.sort(
            key=lambda m: (
                int(m.get("startup", 999)),
                -int(m.get("on_ch", 0)),
                int(m.get("move_id", 0)),
            )
        )
        recommended_moves = candidates[:5]
        reason = (
            f"최근 {sample_size}회 유리 프레임 교전에서 상대 개기기(카운터/맞대응) 비중이 "
            f"{max_rate:.1f}%이므로 발동 빠른 중단 프레임 트랩 및 카운터 시동기를 우선 사용하세요."
        )
    else:  # stand_guard
        strategy = "guard_break_low_mixup"
        candidates = [
            move
            for move in practical
            if classify_move(move) == "low_poke" or int(move.get("on_block", -99)) > 0
        ]
        candidates.sort(
            key=lambda m: (
                0 if str(m.get("hit_level", "")).lower() == "low" else 1,
                int(m.get("startup", 999)),
                int(m.get("move_id", 0)),
            )
        )
        recommended_moves = candidates[:5]
        reason = (
            f"최근 {sample_size}회 유리 프레임 교전에서 서서 가드 비중이 "
            f"{max_rate:.1f}%이므로 하단 압박과 가드 시 이득기(자세 이행) 비중을 높이세요."
        )

    return {
        "sample_size": sample_size,
        "window": window,
        "dominant_reaction": dominant_key,
        "dominant_rate": max_rate,
        "reaction_rates": reaction_rates,
        "strategy": strategy,
        "recommended_moves": recommended_moves,
        "reason": reason,
    }
