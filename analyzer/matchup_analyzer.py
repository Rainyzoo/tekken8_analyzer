"""Character matchup statistics, consecutive-set adaptation, and Markdown reporting."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any


def _parse_iso_timestamp(played_at: str | None) -> float | None:
    if not played_at:
        return None
    text = str(played_at).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _win_rate(wins: int, games: int) -> float:
    return round((wins / games) * 100.0, 2) if games > 0 else 0.0


def analyze_matchups(
    matches: list[dict[str, Any]],
    char_filter: str | None = None,
    min_games: int = 3,
    set_gap_minutes: int = 15,
) -> dict[str, Any]:
    """Analyze character win rates, weakest Top 3 matchups, set progression, and Glicko-2 trend."""
    filtered = list(matches)
    if char_filter:
        cf_lower = char_filter.strip().lower()
        filtered = [
            m for m in filtered if str(m.get("p1_char") or "").strip().lower() == cf_lower
        ]

    ordered = sorted(
        filtered,
        key=lambda m: (str(m.get("played_at") or ""), str(m.get("battle_id") or "")),
    )

    total_games = len(ordered)
    wins = sum(1 for m in ordered if m.get("result") == "win")
    losses = sum(1 for m in ordered if m.get("result") == "loss")
    draws = total_games - wins - losses
    rounds_won = sum(int(m.get("p1_rounds") or 0) for m in ordered)
    rounds_lost = sum(int(m.get("p2_rounds") or 0) for m in ordered)

    opp_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for m in ordered:
        opp_char = str(m.get("p2_char") or "Unknown")
        opp_groups[opp_char].append(m)

    by_opponent: dict[str, dict[str, Any]] = {}
    for opp_char, opp_matches in sorted(opp_groups.items()):
        g = len(opp_matches)
        w = sum(1 for m in opp_matches if m.get("result") == "win")
        l = sum(1 for m in opp_matches if m.get("result") == "loss")
        d = g - w - l
        rw = sum(int(m.get("p1_rounds") or 0) for m in opp_matches)
        rl = sum(int(m.get("p2_rounds") or 0) for m in opp_matches)
        by_opponent[opp_char] = {
            "p2_char": opp_char,
            "games": g,
            "wins": w,
            "losses": l,
            "draws": d,
            "win_rate": _win_rate(w, g),
            "rounds_won": rw,
            "rounds_lost": rl,
            "round_diff": rw - rl,
        }

    weak_candidates = [
        stats for stats in by_opponent.values() if stats["games"] >= min_games
    ]
    weak_candidates.sort(
        key=lambda s: (s["win_rate"], s["round_diff"], -s["games"], s["p2_char"])
    )
    weakest_matchups = weak_candidates[:3]

    # Group consecutive games vs same opponent within set_gap_minutes into sets
    set_buckets = {
        "game_1": {"games": 0, "wins": 0, "losses": 0, "draws": 0},
        "game_2": {"games": 0, "wins": 0, "losses": 0, "draws": 0},
        "game_3_plus": {"games": 0, "wins": 0, "losses": 0, "draws": 0},
    }
    gap_seconds = set_gap_minutes * 60
    total_sets = 0
    rematch_sets = 0

    prev_opp_key: str | None = None
    prev_ts: float | None = None
    curr_set_game = 0

    for m in ordered:
        opp_key = str(m.get("p2_fight_id") or m.get("p2_name") or m.get("p2_char") or "")
        curr_ts = _parse_iso_timestamp(m.get("played_at"))

        same_set = False
        if prev_opp_key is not None and opp_key and opp_key == prev_opp_key:
            if curr_ts is not None and prev_ts is not None:
                same_set = (curr_ts - prev_ts) <= gap_seconds
            else:
                same_set = True

        if same_set:
            curr_set_game += 1
            if curr_set_game == 2:
                rematch_sets += 1
        else:
            curr_set_game = 1
            total_sets += 1

        bucket_key = (
            "game_1"
            if curr_set_game == 1
            else "game_2"
            if curr_set_game == 2
            else "game_3_plus"
        )
        set_buckets[bucket_key]["games"] += 1
        res = m.get("result")
        if res == "win":
            set_buckets[bucket_key]["wins"] += 1
        elif res == "loss":
            set_buckets[bucket_key]["losses"] += 1
        else:
            set_buckets[bucket_key]["draws"] += 1

        prev_opp_key = opp_key
        prev_ts = curr_ts

    set_progression: dict[str, Any] = {
        "total_sets": total_sets,
        "rematch_sets": rematch_sets,
    }
    for key, counts in set_buckets.items():
        set_progression[key] = {
            **counts,
            "win_rate": _win_rate(counts["wins"], counts["games"]),
        }

    if set_progression["game_1"]["games"] > 0 and set_progression["game_3_plus"]["games"] > 0:
        adaptation_delta = round(
            set_progression["game_3_plus"]["win_rate"]
            - set_progression["game_1"]["win_rate"],
            2,
        )
    elif set_progression["game_1"]["games"] > 0 and set_progression["game_2"]["games"] > 0:
        adaptation_delta = round(
            set_progression["game_2"]["win_rate"]
            - set_progression["game_1"]["win_rate"],
            2,
        )
    else:
        adaptation_delta = None
    set_progression["adaptation_delta_pp"] = adaptation_delta

    # Glicko-2 rating progression summary
    rated = [m for m in ordered if m.get("p1_rating_before") is not None]
    if rated:
        first_before = float(rated[0]["p1_rating_before"])
        net_delta = round(
            sum(float(m.get("p1_rating_delta") or 0.0) for m in rated), 2
        )
        last_before = float(rated[-1]["p1_rating_before"])
        last_delta = float(rated[-1].get("p1_rating_delta") or 0.0)
        current_mu = round(last_before + last_delta, 2)
        post_mus = [
            float(m["p1_rating_before"]) + float(m.get("p1_rating_delta") or 0.0)
            for m in rated
        ]
        peak_mu = round(max([first_before] + post_mus), 2)
    else:
        first_before = None
        net_delta = 0.0
        current_mu = None
        peak_mu = None

    rating_summary = {
        "rated_games": len(rated),
        "first_rating_before": first_before,
        "current_mu": current_mu,
        "net_delta": net_delta,
        "peak_mu": peak_mu,
    }

    return {
        "char_filter": char_filter,
        "min_games": min_games,
        "overall": {
            "total_games": total_games,
            "wins": wins,
            "losses": losses,
            "draws": draws,
            "win_rate": _win_rate(wins, total_games),
            "rounds_won": rounds_won,
            "rounds_lost": rounds_lost,
            "round_diff": rounds_won - rounds_lost,
        },
        "by_opponent": by_opponent,
        "weakest_matchups": weakest_matchups,
        "set_progression": set_progression,
        "rating_summary": rating_summary,
    }


def generate_matchup_report(summary: dict[str, Any]) -> str:
    """Format matchup, weakest Top 3, set progression, and Glicko-2 summary as Markdown."""
    overall = summary["overall"]
    rating = summary["rating_summary"]
    char_label = summary.get("char_filter") or "전체 캐릭터"

    lines: list[str] = [
        f"# 철권 8 온라인 매치업 및 연전 적응 리포트 ({char_label})",
        "",
        (
            f"- **전체 전적:** {overall['total_games']}전 {overall['wins']}승 {overall['losses']}패 "
            f"({overall['win_rate']:.2f}%) | **라운드 득실:** {overall['rounds_won']}-{overall['rounds_lost']} "
            f"({overall['round_diff']:+d})"
        ),
    ]

    if rating["current_mu"] is not None:
        lines.append(
            f"- **Glicko-2 레이팅 추이:** 현재 `μ {rating['current_mu']:.1f}` "
            f"(누적 {rating['net_delta']:+.1f} / 최고 `μ {rating['peak_mu']:.1f}`, {rating['rated_games']}전)"
        )
    else:
        lines.append("- **Glicko-2 레이팅 추이:** 레이팅 기록 없음")

    lines.extend(
        [
            "",
            f"## 1. 집중 연습 추천: 취약 매치업 Top 3 (최소 {summary['min_games']}판 기준)",
            "",
        ]
    )
    weakest = summary["weakest_matchups"]
    if weakest:
        lines.extend(
            [
                "| 순위 | 상대 캐릭터 | 전적 | 승률(%) | 라운드 득실 | 권장 과제 |",
                "|---:|---|---|---:|---:|---|",
            ]
        )
        for rank, item in enumerate(weakest, start=1):
            lines.append(
                f"| {rank} | {item['p2_char']} | {item['wins']}승 {item['losses']}패 ({item['games']}전) | "
                f"{item['win_rate']:.2f}% | {item['round_diff']:+d} | "
                f"프레임 트랩/횡신 약점 집중 리플레이 복기 |"
            )
    else:
        lines.append(f"- `{summary['min_games']}`판 이상 치른 상대 매치업 데이터가 부족합니다.")

    lines.extend(["", "## 2. 캐릭터별 매치업 전적", ""])
    by_opp = summary["by_opponent"]
    if by_opp:
        lines.extend(
            [
                "| 상대 캐릭터 | 경기 수 | 승 | 패 | 승률(%) | 라운드 득실 |",
                "|---|---:|---:|---:|---:|---:|",
            ]
        )
        for item in sorted(
            by_opp.values(), key=lambda s: (-s["games"], s["win_rate"], s["p2_char"])
        ):
            lines.append(
                f"| {item['p2_char']} | {item['games']} | {item['wins']} | {item['losses']} | "
                f"{item['win_rate']:.2f}% | {item['round_diff']:+d} |"
            )
    else:
        lines.append("- 저장된 매치업 데이터가 없습니다.")

    prog = summary["set_progression"]
    lines.extend(
        [
            "",
            "## 3. 동일 상대 연전 적응력 (1판차 vs 2판차 vs 3판차+)",
            "",
            f"- **총 세트 수:** {prog['total_sets']}세트 (재대결 세트 {prog['rematch_sets']}개)",
            "",
            "| 세트 구간 | 경기 수 | 승 | 패 | 승률(%) |",
            "|---|---:|---:|---:|---:|",
            (
                f"| 1판차 (초견 대응) | {prog['game_1']['games']} | {prog['game_1']['wins']} | "
                f"{prog['game_1']['losses']} | {prog['game_1']['win_rate']:.2f}% |"
            ),
            (
                f"| 2판차 (패턴 파악) | {prog['game_2']['games']} | {prog['game_2']['wins']} | "
                f"{prog['game_2']['losses']} | {prog['game_2']['win_rate']:.2f}% |"
            ),
            (
                f"| 3판차+ (장기전 적응) | {prog['game_3_plus']['games']} | {prog['game_3_plus']['wins']} | "
                f"{prog['game_3_plus']['losses']} | {prog['game_3_plus']['win_rate']:.2f}% |"
            ),
        ]
    )
    if prog["adaptation_delta_pp"] is not None:
        lines.append("")
        lines.append(
            f"- **연전 승률 변화:** `{prog['adaptation_delta_pp']:+.2f}%p` "
            "(1판차 대비 후속판 적응 지표)"
        )

    return "\n".join(lines)
