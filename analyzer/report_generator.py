"""Markdown tactical cheatsheet and replay analysis report generators."""

from __future__ import annotations

from collections import Counter, defaultdict
import re
from typing import Any

from analyzer.core_engine import (
    audit_reasoning,
    calculate_advantage_ev,
    evaluate_punish_opportunities,
)
from analyzer.deathmatch_analyzer import (
    analyze_adaptation,
    recommend_counter_adjustment,
)
from parser.move_classifier import (
    classify_move,
    filter_practical_moves,
    recommend_step_counter,
)

BUCKET_LABELS_KO = {
    "fast_poke": "빠른 견제기 (fast_poke)",
    "mid_poke": "중단 견제기 (mid_poke)",
    "low_poke": "하단 견제기 (low_poke)",
    "heavy_mixup": "강력 이지/압박 (heavy_mixup)",
    "homing": "호밍기 (homing)",
    "evasive_armor": "회피/아머기 (evasive_armor)",
    "other": "기타 (other)",
}

REACTION_LABELS_KO = {
    "step_cw": "시계 횡신 (CW)",
    "step_ccw": "반시계 횡신 (CCW)",
    "mash": "개기기/반격 시도 (Mash)",
    "stand_guard": "서서 가드 (Stand Guard)",
    "other": "기타/방어 유지",
}


def _format_frame(value: int) -> str:
    return f"+{value}" if value > 0 else str(value)


def _base_frame_token(raw: str) -> str:
    match = re.search(r"[+-]?\d+[a-z]*", raw.strip(), flags=re.IGNORECASE)
    return match.group(0) if match else ""


def _is_followup_kd_or_launch(raw: str) -> bool:
    """Return True if raw frame string denotes true knockdown/air-launch (not quick-riseable +6a (-3))."""
    cleaned = raw.strip()
    if not cleaned:
        return False
    token = _base_frame_token(cleaned)
    if not token:
        return False
    val_match = re.search(r"[+-]?\d+", token)
    val = int(val_match.group(0)) if val_match else 0
    suffix = token[val_match.end():].lower() if val_match else ""
    if "d" in suffix:
        return True
    if "a" in suffix:
        if val < 10 and re.search(r"\(-\d+\)", cleaned):
            return False
        return True
    return False


def _extract_special_remarks(move: dict[str, Any]) -> str:
    """Summarize stance transitions, separate hit vs CH knockdown/launch, and special properties."""
    notes = str(move.get("notes") or "")
    notes_lower = notes.lower()
    command = str(move.get("command") or "")
    on_hit = int(move.get("on_hit") or 0)
    on_ch = int(move.get("on_ch") or 0)
    on_hit_raw = str(move.get("on_hit_raw") or "").strip()
    on_ch_raw = str(move.get("on_ch_raw") or "").strip()

    tags: list[str] = []

    if command in ("f+4", "b+1,4"):
        tags.append("KNK 자세 이행(가드 이득은 자세 내 프레임)")
    elif "knk" in notes_lower:
        tags.append("KNK 자세 이행 옵션")

    if "bok" in notes_lower:
        tags.append("BOK 자세 이행")

    if "enter cd" in notes_lower:
        tags.append("df 입력 시 CD 이행")

    if "heat engager" in notes_lower:
        tags.append("Heat Engager")
    if "heat dash" in notes_lower:
        tags.append("Heat Dash 가능")
    if "tornado" in notes_lower:
        tags.append("Tornado")

    if move.get("is_homing") or "homing" in notes_lower:
        tags.append("호밍(양방향 추적)")
    if move.get("is_power_crush") or "power crush" in notes_lower:
        tags.append("파워 크러시")
    if move.get("is_evasive") or "parr" in notes_lower:
        tags.append("반격/회피")

    # Normal hit knockdown / launch detection using on_hit_raw (separated from CH!)
    hit_token = _base_frame_token(on_hit_raw)
    if _is_followup_kd_or_launch(on_hit_raw):
        if on_hit >= 25 and "a" in hit_token.lower():
            tags.append(f"히트 시 띄우기/다운({hit_token})")
        elif "d" in hit_token.lower() and on_hit >= 20:
            tags.append(f"히트 시 다운/추가타({hit_token})")
        else:
            tags.append(f"히트 시 다운({hit_token})")
    elif "knockdown" in notes_lower or (not on_hit_raw and on_hit >= 25):
        tags.append("다운/띄우기 시동")

    if "staggers on block" in notes_lower:
        tags.append("가드 시 비틀거림")
    if "clean hit" in notes_lower:
        tags.append("클린 히트(+2)")
    if "balcony break" in notes_lower:
        tags.append("발코니 브레이크")
    if command == "db+2,4":
        return "히트 발동기 / 벽꽝 / 중-상 1타 확인(히트 컨펌) · 2타 상단 앉기 주의 / 원거리 딜캐"
    if command == "ws+1+2":
        tags.append("13F 기상 딜캐 / 적중 후 1+2 섬전(LTG) 획득 / 벽꽝 가능 / CD.1+2 대체 입력")
    elif "ltg" in notes_lower:
        tags.append("번개(LTG) 연계")
    if "whiffs vs ssl" in notes_lower:
        tags.append("시계 횡신(SSL) 약점")
    if "jail from 1st block" in notes_lower:
        tags.append("1타 가드 시 2타 연속 가드")

    # Counter hit knockdown / confirm detection using on_ch_raw
    ch_token = _base_frame_token(on_ch_raw)
    if on_ch_raw:
        if _is_followup_kd_or_launch(on_ch_raw):
            tags.append(f"CH 시 다운/추가타({ch_token})")
        elif on_ch >= 14 and on_ch > on_hit:
            if command == "b+1+4":
                tags.append("CH 시 +14 확정타(f+2,2 / b+2,1+2)")
            else:
                tags.append(f"CH 시 {_format_frame(on_ch)} 강화")
    elif on_ch >= 14 and on_ch > on_hit:
        if command == "b+1+4":
            tags.append("CH 시 +14 확정타(f+2,2 / b+2,1+2)")
        else:
            tags.append(f"CH 시 {_format_frame(on_ch)} 강화")

    return " / ".join(tags) if tags else "-"


def generate_static_leo_cheatsheet(
    moves: list[dict[str, Any]], max_difficulty: int = 3
) -> str:
    """Generate a Markdown tactical cheatsheet for Leo filtered by max_difficulty."""
    practical = filter_practical_moves(moves, max_difficulty=max_difficulty)
    by_cmd = {m["command"]: m for m in practical}

    lines: list[str] = [
        "# 철권 8 레오(Leo) 실전 전술 치트시트",
        "",
        f"- **실전 난이도 필터:** `execution_difficulty <= {max_difficulty}` (총 {len(practical)}/{len(moves)}개 기술)",
        "- **참고:** 표의 비고란에는 자세 이행(`KNK`/`BOK`/`CD`), `Heat Engager`, `Tornado`, 일반 히트/카운터 다운 여부를 분리해 표시했습니다.",
        "",
        "## 1. 유리 프레임 구간별 추천 기능군 및 대표 기술",
        "",
        "| 유리 구간 | 추천 기능군 | 대표 기술 | 커맨드 | 발동 | 판정 | 가드 | 히트 | 카운터 | 비고 (자세/특수 판정) |",
        "|---|---|---|---|---:|---|---:|---:|---:|---|",
    ]

    def _pick_by_commands(cmds: list[str]) -> list[dict[str, Any]]:
        selected: list[dict[str, Any]] = []
        for cmd in cmds:
            if cmd in by_cmd:
                selected.append(by_cmd[cmd])
        return selected

    bands = [
        (
            "+1 ~ +3 (소이득)",
            [
                ("fast_poke", _pick_by_commands(["1,2"]) or [m for m in practical if classify_move(m) == "fast_poke"][:1]),
                ("mid_poke", _pick_by_commands(["df+1"]) or [m for m in practical if classify_move(m) == "mid_poke"][:1]),
                ("low_poke", _pick_by_commands(["b+1+4", "qcf+1"]) or [m for m in practical if classify_move(m) == "low_poke"][:2]),
            ],
        ),
        (
            "+4 ~ +6 (중이득)",
            [
                ("mid_poke", _pick_by_commands(["ff+2", "df+1"]) or [m for m in practical if classify_move(m) == "mid_poke"][:1]),
                ("homing", _pick_by_commands(["df+3"]) or [m for m in practical if classify_move(m) == "homing"][:1]),
                ("low_poke", _pick_by_commands(["qcf+1", "b+1+4"]) or [m for m in practical if classify_move(m) == "low_poke"][:1]),
            ],
        ),
        (
            "+7 ~ +9 (대이득)",
            [
                ("heavy_mixup", _pick_by_commands(["f+4", "b+1,4", "f+1+2"]) or [m for m in practical if classify_move(m) == "heavy_mixup"][:2]),
                ("mid_poke", _pick_by_commands(["df+2", "uf+4"]) or [m for m in practical if classify_move(m) == "mid_poke"][:1]),
                ("low_poke", _pick_by_commands(["db+4", "b+1+4"]) or [m for m in practical if classify_move(m) == "low_poke"][:1]),
                ("evasive_armor", _pick_by_commands(["1+2"]) or [m for m in practical if classify_move(m) == "evasive_armor"][:1]),
            ],
        ),
    ]

    for band_label, entries in bands:
        for bucket_name, move_list in entries:
            for move in move_list:
                lines.append(
                    f"| {band_label} | {BUCKET_LABELS_KO.get(bucket_name, bucket_name)} | "
                    f"{move['name']} | `{move['command']}` | {move['startup']}F | {move['hit_level']} | "
                    f"{_format_frame(move['on_block'])} | {_format_frame(move['on_hit'])} | "
                    f"{_format_frame(move['on_ch'])} | {_extract_special_remarks(move)} |"
                )

    lines.extend(
        [
            "",
            "## 2. 시계(CW) / 반시계(CCW) / 양방향(호밍) 추적기 요약",
            "",
            "| 추적 방향 | 기술명 | 커맨드 | 발동 | 판정 | 가드 | 히트 | 비고 (자세/특수 판정) |",
            "|---|---|---|---:|---|---:|---:|---|",
        ]
    )

    homing_moves = [m for m in practical if m.get("is_homing")]
    cw_moves = [
        m for m in recommend_step_counter(practical, "cw", max_startup=25) if not m.get("is_homing")
    ]
    ccw_moves = [
        m for m in recommend_step_counter(practical, "ccw", max_startup=25) if not m.get("is_homing")
    ]

    for label, group in (
        ("양방향 (호밍)", homing_moves),
        ("시계 (CW/SSL)", cw_moves),
        ("반시계 (CCW/SSR)", ccw_moves),
    ):
        for move in group:
            lines.append(
                f"| {label} | {move['name']} | `{move['command']}` | {move['startup']}F | "
                f"{move['hit_level']} | {_format_frame(move['on_block'])} | "
                f"{_format_frame(move['on_hit'])} | {_extract_special_remarks(move)} |"
            )

    lines.extend(
        [
            "",
            "## 3. 주요 딜캐 및 특수 확정타 요약",
            "",
            "| 상황 구분 | 기술명 | 커맨드 | 발동 | 판정 | 가드 | 히트/카운터 | 비고 (자세/특수 판정) |",
            "|---|---|---|---:|---|---:|---:|---|",
        ]
    )

    punish_specs = [
        ("선자세 10F 딜캐 (정석)", "1,2"),
        ("선자세 10F 딜캐 (이득 +11)", "1,4"),
        ("선자세 11F 딜캐", "2,2"),
        ("선자세 13F 딜캐 (견제)", "df+1"),
        ("선자세 13F 딜캐 (다운/벽꽝)", "uf+1,2"),
        ("선자세 14F 딜캐 / 좌장 CH", "f+2,2"),
        ("선자세 14F 히트 인게이저 / 좌장 CH", "b+2,1+2"),
        ("선자세 15F 띄우기", "df+2"),
        ("선자세 15F 컷킥", "uf+4"),
        ("선자세 16F 원거리 딜캐 / 히트 인게이저", "db+2,4"),
        ("기상 11F 히트 인게이저", "ws+4,1+2"),
        ("기상 13F 딜캐 (섬전/벽꽝)", "ws+1+2"),
        ("기상 15F 띄우기", "ws+2"),
        ("하단 CH +14 시동", "b+1+4"),
        ("중단 호밍기 CH 추가타", "df+3"),
        ("중단 숄더 CH 콤보", "f+1+2"),
        ("파워 크러시 역전", "1+2"),
    ]
    for role_label, cmd in punish_specs:
        move = by_cmd.get(cmd)
        if move is None:
            continue
        hit_ch = f"{_format_frame(move['on_hit'])} / CH {_format_frame(move['on_ch'])}"
        lines.append(
            f"| {role_label} | {move['name']} | `{move['command']}` | {move['startup']}F | "
            f"{move['hit_level']} | {_format_frame(move['on_block'])} | {hit_ch} | "
            f"{_extract_special_remarks(move)} |"
        )

    return "\n".join(lines)


def generate_match_report(
    events: list[dict[str, Any]],
    moves_map: dict[int, dict[str, Any]],
    match_turns_list: list[list[dict[str, Any]]] | None = None,
    *,
    raw_frames: list[dict[str, Any]] | None = None,
    custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None = None,
    matches_meta: dict[str, str] | list[dict[str, Any]] | None = None,
    opponent_moves_map: dict[int, dict[str, Any]] | None = None,
    opponent_char: str | None = None,
    opponent_custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None = None,
) -> str:
    """Combine core engine, deathmatch, and move usage analytics into a Markdown report."""
    from analyzer.usage_profiler import analyze_move_usage
    from parser.move_classifier import build_character_moves_map

    resolved_opp_char = str(opponent_char or "").strip() or None
    if resolved_opp_char is None and isinstance(matches_meta, dict) and matches_meta:
        first_val = next(iter(matches_meta.values()))
        if isinstance(first_val, dict):
            resolved_opp_char = str(first_val.get("p2_char") or "").strip() or None
        elif first_val:
            resolved_opp_char = str(first_val).strip() or None
    if opponent_moves_map is None and resolved_opp_char:
        auto_opp_map = build_character_moves_map(resolved_opp_char)
        if auto_opp_map:
            opponent_moves_map = auto_opp_map

    adv_ev = calculate_advantage_ev(events, moves_map)
    punish_eval = evaluate_punish_opportunities(
        events,
        moves_map,
        opponent_moves_map=opponent_moves_map,
        opponent_char=resolved_opp_char,
    )
    confirmed_misses = punish_eval["confirmed_misses"]
    borderline_cnt = len(punish_eval["borderline_misses"])
    pushback_cnt = len(punish_eval["pushback_safe"])
    audited = audit_reasoning(events, moves_map)

    if match_turns_list is None:
        grouped_by_match: dict[Any, list[dict[str, Any]]] = defaultdict(list)
        for event in events:
            if event.get("match_id") is not None:
                grouped_by_match[event["match_id"]].append(event)
        match_turns_list = list(grouped_by_match.values()) if grouped_by_match else [events]

    adaptation = analyze_adaptation(match_turns_list, moves_map)
    counter_adj = recommend_counter_adjustment(events, moves_map)

    usage = analyze_move_usage(
        raw_frames,
        events,
        moves_map,
        custom_mappings=custom_mappings,
        matches_meta=matches_meta,
        opponent_char=resolved_opp_char,
        opponent_moves=opponent_moves_map,
        opponent_custom_mappings=opponent_custom_mappings,
    )

    total_turns = len(events)
    total_matches = len(match_turns_list)
    total_net_dmg = sum(int(e.get("net_damage") or 0) for e in events)
    verdict_counts = Counter(e.get("reasoning_verdict") for e in audited)

    verdict_parts = [
        f"`valid_read` {verdict_counts.get('valid_read', 0)}회",
        f"`unjustified_risk` {verdict_counts.get('unjustified_risk', 0)}회",
        f"`autopilot_repeat` {verdict_counts.get('autopilot_repeat', 0)}회",
        f"`string_risk` {verdict_counts.get('string_risk', 0)}회",
    ]
    for extra_verdict in ("calculated_gamble", "interrupt_success", "risky_unpunished"):
        cnt = verdict_counts.get(extra_verdict, 0)
        if cnt > 0:
            verdict_parts.append(f"`{extra_verdict}` {cnt}회")

    lines: list[str] = [
        "# 철권 8 레오(Leo) 리플레이 분석 리포트",
        "",
        f"- **분석 매치 수:** {total_matches}판 | **총 교전 턴 수:** {total_turns}턴 | **누적 순대미지:** {total_net_dmg:+d}",
        f"- **리즈닝 판정 분포:** {' / '.join(verdict_parts)}",
        "",
        "## 1. 유리 프레임(+1~+9) 기능군별 기대값 (eDMG)",
        "",
    ]

    if adv_ev:
        lines.extend(
            [
                "| 전술 기능군 | 사용 횟수 | 선택 비율(%) | 성공률(%) | 평균 순대미지(eDMG) |",
                "|---|---:|---:|---:|---:|",
            ]
        )
        sorted_buckets = sorted(
            adv_ev.items(),
            key=lambda kv: (-float(kv[1]["edmg"]), -int(kv[1]["count"])),
        )
        for bucket, stats in sorted_buckets:
            lines.append(
                f"| {BUCKET_LABELS_KO.get(bucket, bucket)} | {stats['count']} | "
                f"{stats['pick_rate']:.2f}% | {stats['success_rate']:.2f}% | {stats['edmg']:.2f} |"
            )
    else:
        lines.append("- `+1~+9` 유리 프레임 교전 기록이 없습니다.")

    lines.extend(["", "## 2. 확정 딜레이 캐치 누락 탐지", ""])
    if confirmed_misses:
        lines.extend(
            [
                "| 매치 ID | 프레임 | 가드 자세 | 상대 기술 / 불리 | 입력 기술 | 사유 | 추천 딜캐 |",
                "|---|---:|---|---|---|---|---|",
            ]
        )
        for miss in confirmed_misses:
            used_id = miss.get("p1_move_id")
            used_label = (
                f"`{moves_map[used_id]['command']}` ({miss['used_startup']}F)"
                if used_id is not None and used_id in moves_map
                else "미입력 (가드/대기)"
            )
            stance_ko = "앉아(WS)" if miss.get("guard_stance") == "crouching" else "선자세"
            opp_label = miss.get("opponent_move_label")
            if opp_label:
                opp_col = f"{opp_label} 가드 후 딜캐 누락"
            else:
                opp_col = f"{miss['opp_last_block_adv']}F"
            reason_ko = (
                "반격 미입력"
                if miss["reason"] == "no_punish_attempted"
                else f"발동 느림 ({miss['used_startup']}F > {miss['punish_window']}F)"
            )
            leo_recs = miss.get("recommended_leo_punish") or []
            if leo_recs and any("(" in str(r) for r in leo_recs):
                rec_cmds = ", ".join(f"`{c}`" for c in leo_recs[:5])
            else:
                top_recs = list(reversed(miss["recommended_moves"]))[:5]
                rec_cmds = ", ".join(f"`{c}`" for c in top_recs) or "-"
            lines.append(
                f"| {miss.get('match_id') or '-'} | {miss.get('start_frame') or '-'} | "
                f"{stance_ko} | {opp_col} | {used_label} | {reason_ko} | {rec_cmds} |"
            )
    else:
        lines.append("- `-10F` 이하 유효 사거리 내 확정 딜레이 캐치 누락이 발견되지 않았습니다.")

    if borderline_cnt > 0 or pushback_cnt > 0:
        lines.append("")
        lines.append(
            f"- **사거리 필터 제외 요약:** 사거리 경계(`borderline_range`) {borderline_cnt}건 / "
            f"원거리 가드백 반격 불가(`pushback_safe`) {pushback_cnt}건은 확정 딜캐 누락 경고에서 제외되었습니다."
        )

    lines.extend(["", "## 3. 리즈닝 감사 (Reasoning Audit)", ""])
    flagged = [
        entry
        for entry in audited
        if entry.get("reasoning_verdict")
        in ("unjustified_risk", "autopilot_repeat", "string_risk")
    ]
    if flagged:
        lines.extend(
            [
                "| 매치 ID | 시작 프레임 | 상황(유/불리) | 기술 | 판정 | 추론 의도 |",
                "|---|---:|---:|---|---|---|",
            ]
        )
        for entry in flagged:
            mid = entry.get("p1_move_id")
            move_label = (
                f"`{moves_map[mid]['command']}` ({moves_map[mid]['name']})"
                if mid is not None and mid in moves_map
                else "-"
            )
            adv_val = entry.get("frame_adv")
            adv_str = _format_frame(int(adv_val)) if adv_val is not None else "-"
            lines.append(
                f"| {entry.get('match_id') or '-'} | {entry.get('start_frame') or '-'} | "
                f"{adv_str}F | {move_label} | `{entry['reasoning_verdict']}` | "
                f"`{entry['inferred_intent']}` |"
            )
    else:
        lines.append(
            "- 교정이 필요한 비합리적 리스크(`unjustified_risk`), 습관성 연타(`autopilot_repeat`), "
            "또는 연속 연계기 손실(`string_risk`)이 감지되지 않았습니다."
        )

    lines.extend(["", "## 4. 데스 매치 패턴 적응 분석", ""])
    if adaptation["bucket_trends"]:
        lines.append(
            f"- **구간 분할:** 초반 {adaptation['early_match_count']}판 vs 후반 {adaptation['late_match_count']}판"
        )
        if adaptation["stagnated_buckets"]:
            stagnated_str = ", ".join(
                f"`{b}`" for b in adaptation["stagnated_buckets"]
            )
            lines.append(
                f"- **패턴 고착·상대 적응 경보 (`>=15%p` 하락):** {stagnated_str}"
            )
        else:
            lines.append("- **패턴 고착 경보:** 후반 적중률이 15%p 이상 하락한 기능군이 없습니다.")

        lines.extend(
            [
                "",
                "| 전술 기능군 | 초반 사용 | 초반 성공률 | 후반 사용 | 후반 성공률 | 증감(%p) | 상태 |",
                "|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        for bucket, trend in adaptation["bucket_trends"].items():
            delta_str = (
                f"{trend['delta_pp']:+.2f}%p" if trend["delta_pp"] is not None else "N/A"
            )
            status = "고착/파훼 위험" if trend["stagnated"] else "유지/안정"
            lines.append(
                f"| {BUCKET_LABELS_KO.get(bucket, bucket)} | {trend['early_count']} | "
                f"{trend['early_success_rate']:.2f}% | {trend['late_count']} | "
                f"{trend['late_success_rate']:.2f}% | {delta_str} | {status} |"
            )
    else:
        lines.append("- 비교 가능한 다전 매치 데이터가 부족합니다.")

    lines.extend(["", "## 5. 최근 반응 기반 역파훼 추천", ""])
    if counter_adj["sample_size"] == 0:
        lines.append(f"- {counter_adj['reason']}")
    else:
        rates_summary = ", ".join(
            f"{REACTION_LABELS_KO.get(k, k)}: {v:.1f}%"
            for k, v in counter_adj["reaction_rates"].items()
            if v > 0
        )
        lines.append(
            f"- **최근 {counter_adj['sample_size']}회 유리 프레임 교전 반응 분포:** {rates_summary}"
        )
        lines.append(f"- **권장 전략 (`{counter_adj['strategy']}`):** {counter_adj['reason']}")
        if counter_adj["recommended_moves"]:
            lines.extend(
                [
                    "",
                    "| 우선 추천 기술 | 커맨드 | 발동 | 판정 | 가드 | 히트 | 비고 |",
                    "|---|---|---:|---|---:|---:|---|",
                ]
            )
            for move in counter_adj["recommended_moves"]:
                lines.append(
                    f"| {move['name']} | `{move['command']}` | {move['startup']}F | "
                    f"{move['hit_level']} | {_format_frame(move['on_block'])} | "
                    f"{_format_frame(move['on_hit'])} | {_extract_special_remarks(move)} |"
                )

    lines.extend(["", "## 6. 기술 사용 빈도 TOP & 미등록 move_id", ""])
    lines.append(
        f"- **총 유효 기술 발동 (P1 Leo):** {usage['total_activations']}회 "
        f"(등록 {usage['known_activation_count']}회 / 미등록 {usage['unknown_activation_count']}회)"
    )
    if usage["known_moves"]:
        lines.extend(
            [
                "",
                "| 순위 | 커맨드 | 기술명 | 출처 | 사용 | 비중(%) | 적중/가드/헛침/피격 | 평균 ΔHP | 유리/불리 |",
                "|---:|---|---|---|---:|---:|---|---:|---|",
            ]
        )
        for rank, item in enumerate(usage["known_moves"][:10], start=1):
            src_label = "사용자 매핑" if item["mapping_source"] == "custom" else "레오 DB"
            outcome_summary = (
                f"{item['hit_count']}/{item['block_count']}/"
                f"{item['whiff_count']}/{item['punished_count']}"
            )
            adv_ratio = f"{item['in_advantage_count']}/{item['in_disadvantage_count']}"
            lines.append(
                f"| {rank} | `{item['command']}` | {item['name']} | {src_label} | "
                f"{item['count']} | {item['share_pct']:.1f}% | {outcome_summary} | "
                f"{item['avg_net_damage']:+.1f} | {adv_ratio} |"
            )
    else:
        lines.append("- 집계된 등록 기술 발동 기록이 없습니다.")

    if usage["unknown_moves"]:
        lines.append("")
        lines.append("- **미등록 move_id 감지 목록 (매핑 필요):**")
        for unk in usage["unknown_moves"]:
            samples = ", ".join(
                f"{s['match_id']}#F{s['frame']}" for s in unk["sample_frames"][:3]
            )
            lines.append(
                f"  - `move_id={unk['move_id']}`: {unk['count']}회 ({unk['share_pct']:.1f}%) "
                f"| 매치 {', '.join(unk['match_ids']) or '-'} | 샘플 {samples or '-'}"
            )
    else:
        lines.append("- 미등록 `move_id`가 감지되지 않았습니다.")

    opp_usage = usage.get("opponent_usage")
    if isinstance(opp_usage, dict) and int(opp_usage.get("total_activations", 0)) > 0:
        opp_char_label = opp_usage.get("character") or "상대"
        lines.extend(
            [
                "",
                f"### P2(상대: {opp_char_label}) 기술 사용 빈도 TOP & 미등록 move_id",
                "",
                f"- **총 유효 기술 발동 (P2 {opp_char_label}):** {opp_usage['total_activations']}회 "
                f"(등록 {opp_usage['known_activation_count']}회 / 미등록 {opp_usage['unknown_activation_count']}회)",
            ]
        )
        if opp_usage.get("known_moves"):
            lines.extend(
                [
                    "",
                    "| 순위 | 커맨드 | 기술명 | 출처 | 사용 | 비중(%) |",
                    "|---:|---|---|---|---:|---:|",
                ]
            )
            for rank, item in enumerate(opp_usage["known_moves"][:10], start=1):
                src_label = (
                    "사용자 매핑"
                    if item["mapping_source"] == "custom"
                    else f"{opp_char_label} DB"
                )
                lines.append(
                    f"| {rank} | `{item['command']}` | {item['name']} | {src_label} | "
                    f"{item['count']} | {item['share_pct']:.1f}% |"
                )
        if opp_usage.get("unknown_moves"):
            lines.append("")
            lines.append(f"- **P2({opp_char_label}) 미등록 move_id:**")
            for unk in opp_usage["unknown_moves"][:10]:
                lines.append(
                    f"  - `p2_move_id={unk['move_id']}`: {unk['count']}회 ({unk['share_pct']:.1f}%)"
                )

    return "\n".join(lines)
