"""Character matchup statistics, rating bracket PnL, chronological trends, clutch metrics, and reporting."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import re
from typing import Any

RATING_BRACKET_SPECS: tuple[tuple[str, str], ...] = (
    ("much_higher", "상위 (+100 이상)"),
    ("higher", "약상위 (+30 ~ +99)"),
    ("even", "동급 (-29 ~ +29)"),
    ("lower", "약하위 (-99 ~ -30)"),
    ("much_lower", "하위 (-100 이하)"),
)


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


def _extract_date(played_at: str | None) -> str:
    if not played_at:
        return ""
    text = str(played_at).strip()
    if len(text) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", text):
        return text[:10]
    return text


def _win_rate(wins: int, games: int) -> float:
    return round((wins / games) * 100.0, 2) if games > 0 else 0.0


def _classify_rating_bracket(diff: float) -> str:
    """Classify opponent rating diff (p2_rating_before - p1_rating_before) into 5 tiers."""
    if diff >= 100:
        return "much_higher"
    if diff >= 30:
        return "higher"
    if diff > -30:
        return "even"
    if diff > -100:
        return "lower"
    return "much_lower"


def _compute_window_metrics(window_matches: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute win rate, round diff, streaks, rating span, and date span for a chronological slice."""
    games = len(window_matches)
    wins = sum(1 for m in window_matches if m.get("result") == "win")
    losses = sum(1 for m in window_matches if m.get("result") == "loss")
    draws = games - wins - losses
    rounds_won = sum(int(m.get("p1_rounds") or 0) for m in window_matches)
    rounds_lost = sum(int(m.get("p2_rounds") or 0) for m in window_matches)

    cur_win = 0
    cur_loss = 0
    max_win_streak = 0
    max_loss_streak = 0
    for m in window_matches:
        res = m.get("result")
        if res == "win":
            cur_win += 1
            cur_loss = 0
            if cur_win > max_win_streak:
                max_win_streak = cur_win
        elif res == "loss":
            cur_loss += 1
            cur_win = 0
            if cur_loss > max_loss_streak:
                max_loss_streak = cur_loss
        else:
            cur_win = 0
            cur_loss = 0

    rated = [m for m in window_matches if m.get("p1_rating_before") is not None]
    if rated:
        start_rating: float | None = round(float(rated[0]["p1_rating_before"]), 1)
        last_before = float(rated[-1]["p1_rating_before"])
        last_delta = float(rated[-1].get("p1_rating_delta") or 0.0)
        end_rating: float | None = round(last_before + last_delta, 1)
        actual_rating_change: float | None = round(end_rating - start_rating, 1)
    else:
        start_rating = None
        end_rating = None
        actual_rating_change = None

    deltas = [
        float(m["p1_rating_delta"])
        for m in window_matches
        if m.get("p1_rating_delta") is not None
    ]
    reported_delta_sum = round(sum(deltas), 2)

    start_date = _extract_date(window_matches[0].get("played_at")) if window_matches else ""
    end_date = _extract_date(window_matches[-1].get("played_at")) if window_matches else ""

    return {
        "games": games,
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "win_rate": _win_rate(wins, games),
        "rounds_won": rounds_won,
        "rounds_lost": rounds_lost,
        "round_diff": rounds_won - rounds_lost,
        "max_win_streak": max_win_streak,
        "max_loss_streak": max_loss_streak,
        "start_rating": start_rating,
        "end_rating": end_rating,
        "actual_rating_change": actual_rating_change,
        "reported_delta_sum": reported_delta_sum,
        "start_mu": start_rating,
        "end_mu": end_rating,
        "net_rating_delta": reported_delta_sum,
        "start_date": start_date,
        "end_date": end_date,
    }


def analyze_matchups(
    matches: list[dict[str, Any]],
    char_filter: str | None = None,
    min_games: int = 3,
    top_n: int = 3,
    recent_n: int = 50,
    set_gap_minutes: int = 15,
) -> dict[str, Any]:
    """Analyze character win rates, tie-inclusive weakest Top N, rating bracket PnL, trends, clutch, and sets."""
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

    # Tie-inclusive weakest Top-N matchups (standard competition ranking on win_rate)
    weak_candidates = [
        stats for stats in by_opponent.values() if stats["games"] >= min_games
    ]
    weak_candidates.sort(
        key=lambda s: (s["win_rate"], s["round_diff"], -s["games"], s["p2_char"])
    )

    weakest_matchups: list[dict[str, Any]] = []
    if weak_candidates and top_n > 0:
        ranked_items: list[dict[str, Any]] = []
        prev_wr: float | None = None
        curr_rank = 0
        for idx, item in enumerate(weak_candidates):
            if prev_wr is None or item["win_rate"] != prev_wr:
                curr_rank = idx + 1
                prev_wr = item["win_rate"]
            copy_item = dict(item)
            copy_item["rank"] = curr_rank
            ranked_items.append(copy_item)

        cutoff_count = min(top_n, len(ranked_items))
        selected = list(ranked_items[:cutoff_count])
        if len(ranked_items) > cutoff_count:
            cutoff_wr = ranked_items[top_n - 1]["win_rate"]
            for candidate in ranked_items[cutoff_count:]:
                if candidate["win_rate"] == cutoff_wr:
                    selected.append(candidate)
                else:
                    break

        rank_counts = Counter(item["rank"] for item in selected)
        for item in selected:
            item["is_tied"] = rank_counts[item["rank"]] > 1
        weakest_matchups = selected

    # Opponent rating brackets & Glicko-2 PnL breakdown
    bracket_acc: dict[str, dict[str, Any]] = {
        key: {
            "key": key,
            "label": label,
            "games": 0,
            "wins": 0,
            "losses": 0,
            "draws": 0,
            "win_deltas": [],
            "loss_deltas": [],
            "all_deltas": [],
        }
        for key, label in RATING_BRACKET_SPECS
    }
    missing_rating_games = 0
    bracket_rated_games = 0

    for m in ordered:
        p1_before = m.get("p1_rating_before")
        p2_before = m.get("p2_rating_before")
        delta = m.get("p1_rating_delta")
        if p1_before is None or p2_before is None or delta is None:
            missing_rating_games += 1
            continue

        bracket_rated_games += 1
        diff = float(p2_before) - float(p1_before)
        b_key = _classify_rating_bracket(diff)
        acc = bracket_acc[b_key]
        delta_f = float(delta)
        acc["games"] += 1
        acc["all_deltas"].append(delta_f)

        res = m.get("result")
        if res == "win":
            acc["wins"] += 1
            acc["win_deltas"].append(delta_f)
        elif res == "loss":
            acc["losses"] += 1
            acc["loss_deltas"].append(delta_f)
        else:
            acc["draws"] += 1

    brackets_list: list[dict[str, Any]] = []
    brackets_by_key: dict[str, dict[str, Any]] = {}
    for key, _label in RATING_BRACKET_SPECS:
        acc = bracket_acc[key]
        g = acc["games"]
        w = acc["wins"]
        l = acc["losses"]
        win_deltas = acc["win_deltas"]
        loss_deltas = acc["loss_deltas"]
        entry = {
            "key": acc["key"],
            "label": acc["label"],
            "games": g,
            "wins": w,
            "losses": l,
            "draws": acc["draws"],
            "win_rate": _win_rate(w, g),
            "avg_win_delta": (
                round(sum(win_deltas) / len(win_deltas), 2) if win_deltas else None
            ),
            "avg_loss_delta": (
                round(sum(loss_deltas) / len(loss_deltas), 2) if loss_deltas else None
            ),
            "net_rating_delta": round(sum(acc["all_deltas"]), 2),
        }
        brackets_list.append(entry)
        brackets_by_key[key] = entry

    rating_brackets = {
        "brackets": brackets_list,
        "by_key": brackets_by_key,
        "rated_games": bracket_rated_games,
        "missing_rating_games": missing_rating_games,
        "total_net_rating_delta": round(
            sum(b["net_rating_delta"] for b in brackets_list), 2
        ),
    }

    # Chronological overall vs recent_n comparison and period chunks
    overall_trend = _compute_window_metrics(ordered)
    recent_slice = ordered[-recent_n:] if recent_n > 0 else []
    recent_trend = _compute_window_metrics(recent_slice)
    win_rate_delta_pp = (
        round(recent_trend["win_rate"] - overall_trend["win_rate"], 2)
        if overall_trend["games"] > 0 and recent_trend["games"] > 0
        else None
    )

    period_chunks: list[dict[str, Any]] = []
    if total_games > 0:
        num_chunks = min(5, max(1, total_games // 10))
        base_size, rem = divmod(total_games, num_chunks)
        offset = 0
        for idx in range(num_chunks):
            size = base_size + (1 if idx < rem else 0)
            chunk = ordered[offset : offset + size]
            game_start = offset + 1
            game_end = offset + size
            offset += size
            period_chunks.append(
                {
                    "chunk_index": idx + 1,
                    "game_start": game_start,
                    "game_end": game_end,
                    "range_label": f"{game_start}~{game_end}전",
                    **_compute_window_metrics(chunk),
                }
            )

    trend_analysis = {
        "recent_n": recent_n,
        "overall": overall_trend,
        "recent": recent_trend,
        "win_rate_delta_pp": win_rate_delta_pp,
        "period_chunks": period_chunks,
    }

    # Full-set (3:2 / 2:3) clutch metrics
    clutch_wins = sum(
        1
        for m in ordered
        if int(m.get("p1_rounds") or 0) == 3 and int(m.get("p2_rounds") or 0) == 2
    )
    clutch_losses = sum(
        1
        for m in ordered
        if int(m.get("p1_rounds") or 0) == 2 and int(m.get("p2_rounds") or 0) == 3
    )
    clutch_games = clutch_wins + clutch_losses
    clutch_stats = {
        "games": clutch_games,
        "wins": clutch_wins,
        "losses": clutch_losses,
        "win_rate": _win_rate(clutch_wins, clutch_games),
        "share_of_total_pct": _win_rate(clutch_games, total_games),
    }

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
        start_rating = round(float(rated[0]["p1_rating_before"]), 1)
        reported_delta_sum = round(
            sum(float(m.get("p1_rating_delta") or 0.0) for m in rated), 2
        )
        last_before = float(rated[-1]["p1_rating_before"])
        last_delta = float(rated[-1].get("p1_rating_delta") or 0.0)
        end_rating = round(last_before + last_delta, 1)
        actual_rating_change = round(end_rating - start_rating, 1)
        post_mus = [
            float(m["p1_rating_before"]) + float(m.get("p1_rating_delta") or 0.0)
            for m in rated
        ]
        peak_mu = round(max([start_rating] + post_mus), 1)
    else:
        start_rating = None
        end_rating = None
        actual_rating_change = None
        reported_delta_sum = 0.0
        peak_mu = None

    rating_summary = {
        "rated_games": len(rated),
        "start_rating": start_rating,
        "end_rating": end_rating,
        "actual_rating_change": actual_rating_change,
        "reported_delta_sum": reported_delta_sum,
        "first_rating_before": start_rating,
        "current_mu": end_rating,
        "net_delta": reported_delta_sum,
        "peak_mu": peak_mu,
    }

    return {
        "char_filter": char_filter,
        "min_games": min_games,
        "top_n": top_n,
        "recent_n": recent_n,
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
        "rating_brackets": rating_brackets,
        "trend_analysis": trend_analysis,
        "clutch_stats": clutch_stats,
        "set_progression": set_progression,
        "rating_summary": rating_summary,
    }


def _fmt_opt_delta(val: float | None, precision: int = 2) -> str:
    if val is None:
        return "-"
    return f"{val:+.{precision}f}"


def generate_matchup_report(summary: dict[str, Any]) -> str:
    """Format matchup, tie-inclusive Top-N, rating bracket PnL, trends, clutch, and sets as Markdown."""
    overall = summary["overall"]
    rating = summary["rating_summary"]
    clutch = summary.get("clutch_stats") or {"games": 0, "wins": 0, "losses": 0, "win_rate": 0.0}
    char_label = summary.get("char_filter") or "전체 캐릭터"
    top_n = int(summary.get("top_n", 3))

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
        end_r = rating.get("end_rating", rating["current_mu"])
        start_r = rating.get("start_rating", rating.get("first_rating_before"))
        actual_chg = rating.get("actual_rating_change")
        if actual_chg is None and end_r is not None and start_r is not None:
            actual_chg = round(float(end_r) - float(start_r), 1)
        start_str = f"`μ {float(start_r):.1f}`" if start_r is not None else "-"
        lines.append(
            f"- **Glicko-2 레이팅 추이:** 현재 `μ {float(end_r):.1f}` "
            f"(실제 변동 {_fmt_opt_delta(actual_chg, 1)}, 시작 {start_str} / "
            f"최고 `μ {rating['peak_mu']:.1f}`, {rating['rated_games']}전)"
        )
    else:
        lines.append("- **Glicko-2 레이팅 추이:** 레이팅 기록 없음")

    if clutch["games"] > 0:
        lines.append(
            f"- **풀세트(3:2 / 2:3) 클러치 승률:** {clutch['games']}전 {clutch['wins']}승 "
            f"{clutch['losses']}패 ({clutch['win_rate']:.2f}% / 전체의 {clutch.get('share_of_total_pct', 0.0):.2f}%)"
        )
    else:
        lines.append("- **풀세트(3:2 / 2:3) 클러치 승률:** 0전 (기록 없음)")

    lines.extend(
        [
            "",
            f"## 1. 집중 연습 추천: 취약 매치업 Top {top_n} (최소 {summary['min_games']}판 기준, 공동 순위 포함)",
            "",
        ]
    )
    weakest = summary["weakest_matchups"]
    if weakest:
        lines.extend(
            [
                "| 순위 | 상대 캐릭터 | 전적 | 승률(%) | 라운드 득실 | 권장 과제 |",
                "|---|---|---|---:|---:|---|",
            ]
        )
        for fallback_rank, item in enumerate(weakest, start=1):
            rank_num = item.get("rank", fallback_rank)
            rank_label = f"{rank_num} (공동)" if item.get("is_tied") else str(rank_num)
            lines.append(
                f"| {rank_label} | {item['p2_char']} | {item['wins']}승 {item['losses']}패 ({item['games']}전) | "
                f"{item['win_rate']:.2f}% | {item['round_diff']:+d} | "
                f"프레임 트랩/횡신 약점 집중 리플레이 복기 |"
            )
    else:
        lines.append(f"- `{summary['min_games']}`판 이상 치른 상대 매치업 데이터가 부족합니다.")

    # Section 2: Opponent rating brackets
    rb = summary.get("rating_brackets") or {}
    lines.extend(["", "## 2. 상대 레이팅 구간별 승률 및 레이팅 손익 (Δμ)", ""])
    if rb.get("rated_games", 0) > 0:
        lines.extend(
            [
                "| 상대 레이팅 구간 | 경기 수 | 승 | 패 | 승률(%) | 승리 평균 Δμ | 패배 평균 Δμ | 표시 Δμ 합계 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for bracket in rb.get("brackets", []):
            net_str = f"{bracket['net_rating_delta']:+.1f}"
            lines.append(
                f"| {bracket['label']} | {bracket['games']} | {bracket['wins']} | {bracket['losses']} | "
                f"{bracket['win_rate']:.2f}% | {_fmt_opt_delta(bracket['avg_win_delta'], 2)} | "
                f"{_fmt_opt_delta(bracket['avg_loss_delta'], 2)} | {net_str} |"
            )
        if rb.get("missing_rating_games", 0) > 0:
            lines.append("")
            lines.append(
                f"- *참고: 레이팅 정보가 누락된 {rb['missing_rating_games']}전은 구간별 손익 집계에서 제외되었습니다.*"
            )
    else:
        lines.append("- 상대·본인 레이팅 기록이 충분하지 않아 구간별 손익을 집계할 수 없습니다.")

    # Section 3: Recent N vs Overall & Chronological Chunks
    trend = summary.get("trend_analysis") or {}
    recent_n = int(trend.get("recent_n", summary.get("recent_n", 50)))
    lines.extend(["", f"## 3. 최근 {recent_n}전 vs 전체 추세 및 시간순 구간 흐름", ""])
    trend_overall = trend.get("overall")
    trend_recent = trend.get("recent")
    if trend_overall and trend_overall.get("games", 0) > 0 and trend_recent is not None:
        lines.extend(
            [
                "| 구분 | 경기 수 | 전적 | 승률(%) | 라운드 득실 | 시작 μ → 종료 μ | 실제 μ 변동 | 최장 연승/연패 |",
                "|---|---:|---|---:|---:|---|---:|---|",
            ]
        )
        for label, metrics in (
            ("전체", trend_overall),
            (f"최근 {trend_recent['games']}전", trend_recent),
        ):
            s_mu = metrics.get("start_rating", metrics.get("start_mu"))
            e_mu = metrics.get("end_rating", metrics.get("end_mu"))
            mu_span = (
                f"`μ {float(s_mu):.1f}` → `μ {float(e_mu):.1f}`"
                if s_mu is not None and e_mu is not None
                else "-"
            )
            actual_str = _fmt_opt_delta(metrics.get("actual_rating_change"), 1)
            streak_str = f"{metrics['max_win_streak']}연승 / {metrics['max_loss_streak']}연패"
            lines.append(
                f"| {label} | {metrics['games']} | {metrics['wins']}승 {metrics['losses']}패 | "
                f"{metrics['win_rate']:.2f}% | {metrics['round_diff']:+d} | {mu_span} | "
                f"{actual_str} | {streak_str} |"
            )
        if trend.get("win_rate_delta_pp") is not None:
            lines.append("")
            lines.append(
                f"- **최근 {trend_recent['games']}전 추세 변화:** 전체 대비 승률 `{trend['win_rate_delta_pp']:+.2f}%p`"
            )

        chunks = trend.get("period_chunks") or []
        if chunks:
            lines.extend(
                [
                    "",
                    "| 구간 | 경기 범위 | 기간 | 경기 수 | 승 | 패 | 승률(%) | 시작 μ → 종료 μ | 실제 μ 변동 |",
                    "|---|---|---|---|---:|---:|---:|---|---:|",
                ]
            )
            for chunk in chunks:
                s_date = chunk.get("start_date") or "-"
                e_date = chunk.get("end_date") or "-"
                period_str = f"{s_date} ~ {e_date}" if s_date != e_date else s_date
                cs_mu = chunk.get("start_rating", chunk.get("start_mu"))
                ce_mu = chunk.get("end_rating", chunk.get("end_mu"))
                chunk_mu_span = (
                    f"`μ {float(cs_mu):.1f}` → `μ {float(ce_mu):.1f}`"
                    if cs_mu is not None and ce_mu is not None
                    else "-"
                )
                chunk_actual_str = _fmt_opt_delta(chunk.get("actual_rating_change"), 1)
                lines.append(
                    f"| 구간 {chunk['chunk_index']} | {chunk['range_label']} | {period_str} | "
                    f"{chunk['games']} | {chunk['wins']} | {chunk['losses']} | "
                    f"{chunk['win_rate']:.2f}% | {chunk_mu_span} | {chunk_actual_str} |"
                )

        lines.append("")
        lines.append(
            "- *각주: Wavu Wank의 개별 경기 정수 `Δμ`는 반올림/내림 오차가 누적되므로, "
            "연속 구간 추세(상단 요약·표 3)는 `실제 μ 변동(종료 μ - 시작 μ)`을 사용하고 "
            "비연속 경기를 묶는 표 2(상대 레이팅 구간별 손익)는 상대 비교용 `표시 Δμ 합계`를 사용합니다.*"
        )
    else:
        lines.append("- 시간순 추세를 계산할 경기 기록이 없습니다.")

    # Section 4: Consecutive Set Adaptation
    prog = summary["set_progression"]
    lines.extend(
        [
            "",
            "## 4. 동일 상대 연전 적응력 (1판차 vs 2판차 vs 3판차+)",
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

    # Section 5: Per-opponent breakdown
    lines.extend(["", "## 5. 캐릭터별 매치업 전적", ""])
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

    return "\n".join(lines)
