"""Real-time read-only move_id probe and 60Hz SQLite replay recorder for Tekken 8."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Any, Callable

from analyzer.core_engine import audit_reasoning
from analyzer.usage_profiler import analyze_move_usage
from collector.memory_reader import (
    UNIVERSAL_IDLE_MOVE_IDS,
    FrameSnapshot,
    Tekken8MemoryReader,
    is_attack_frame,
    snapshot_to_raw_frame,
)
from db.database import (
    get_custom_move_mappings,
    init_db,
    insert_match,
    insert_turn_event,
)
from parser.move_classifier import (
    DEFAULT_GAME_MOVE_IDS_PATH,
    build_character_moves_map,
    build_moves_map,
)
from parser.turn_extractor import extract_turns


def _normalize_moves_map(
    leo_moves: list[dict[str, Any]] | dict[int, dict[str, Any]] | None,
    game_move_ids_path: str | Path | None = DEFAULT_GAME_MOVE_IDS_PATH,
) -> dict[int, dict[str, Any]]:
    if not leo_moves:
        return {}
    if isinstance(leo_moves, dict):
        return {int(k): v for k, v in leo_moves.items()}
    return build_moves_map(leo_moves, game_move_ids_path=game_move_ids_path)


def _normalize_custom_map(
    custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None,
) -> dict[int, dict[str, Any]]:
    if not custom_mappings:
        return {}
    if isinstance(custom_mappings, dict):
        return {int(k): v for k, v in custom_mappings.items()}
    return {int(item["move_id"]): item for item in custom_mappings if "move_id" in item}


def _load_db_custom_mappings(
    db_path: str | Path | None,
    character: str,
) -> dict[int, dict[str, Any]]:
    if not db_path or str(db_path) == ":memory:":
        return {}
    if not Path(db_path).exists():
        return {}
    with closing(init_db(db_path)) as conn:
        return get_custom_move_mappings(conn, character=character)


def resolve_move_label(
    move_id: int,
    leo_moves_map: dict[int, dict[str, Any]],
    custom_mappings: dict[int, dict[str, Any]] | None = None,
) -> tuple[str, bool]:
    """Return (display_label, is_known) for a Tekken 8 move_id."""
    mid = int(move_id)
    if mid in leo_moves_map:
        mv = leo_moves_map[mid]
        cmd = str(mv.get("command") or f"id:{mid}")
        name = str(mv.get("name") or "")
        return (f"{cmd} ({name})" if name else cmd, True)

    custom_map = custom_mappings or {}
    if mid in custom_map:
        cm = custom_map[mid]
        cmd = str(cm.get("command") or f"id:{mid}")
        name = str(cm.get("name") or "")
        return (f"{cmd} ({name}) [커스텀]" if name else f"{cmd} [커스텀]", True)

    if mid in UNIVERSAL_IDLE_MOVE_IDS:
        return ("[대기/중립]", True)

    return ("[미등록]", False)


def format_probe_line(
    snapshot: FrameSnapshot,
    leo_moves_map: dict[int, dict[str, Any]],
    custom_mappings: dict[int, dict[str, Any]] | None = None,
    *,
    debug: bool = False,
    opp_moves_map: dict[int, dict[str, Any]] | None = None,
    opp_custom_mappings: dict[int, dict[str, Any]] | None = None,
    p2_char: str | None = None,
) -> str:
    """Format a single real-time probe stdout line when p1_move_id or p2_move_id changes."""
    fc = int(snapshot["frame_count"])
    p1_id = int(snapshot["p1_move_id"])
    p2_id = int(snapshot["p2_move_id"])
    p1_label, _ = resolve_move_label(p1_id, leo_moves_map, custom_mappings)
    p1_rem = int(snapshot.get("p1_rem_recovery", 0))
    p1_rec = int(snapshot.get("p1_recovery", 0))
    p2_rem = int(snapshot.get("p2_rem_recovery", 0))
    p2_rec = int(snapshot.get("p2_recovery", 0))

    if opp_moves_map is not None or opp_custom_mappings is not None or p2_char:
        p2_label, _ = resolve_move_label(
            p2_id, opp_moves_map or {}, opp_custom_mappings
        )
        p2_tag = f"P2({p2_char})" if p2_char else "P2"
        p2_col = f"{p2_tag}={p2_id} {p2_label}"
    else:
        p2_col = f"P2={p2_id}"

    parts = [
        f"F={fc:06d}",
        f"P1={p1_id} {p1_label}",
        p2_col,
        f"P1_rec={p1_rem}/{p1_rec}",
        f"P2_rec={p2_rem}/{p2_rec}",
    ]
    if debug:
        p1_startup = int(snapshot.get("p1_attack_startup", 0))
        p1_atk_type = int(snapshot.get("p1_attack_type", 0))
        p1_simple = int(snapshot.get("p1_simple_move_state", 0))
        parts.append(
            f"startup={p1_startup} atk_type={p1_atk_type} state={p1_simple}"
        )
    dist = snapshot.get("distance")
    if dist is not None:
        parts.append(f"dist={float(dist):.2f}m")
    return " | ".join(parts)


def format_pointer_chain_diagnostics(
    label: str, steps: list[dict[str, Any]]
) -> str:
    """Format a 1-time pointer-chain dereference trace for `cli.py probe --debug`."""
    lines = [f"[debug] 포인터 체인 진단 ({label}):"]
    if not steps:
        lines.append("  - 진단 단계 없음")
        return "\n".join(lines)

    for st in steps:
        idx = int(st.get("step", 0))
        base = int(st.get("base_addr", 0))
        off = int(st.get("offset", 0))
        read_addr = int(st.get("read_addr", 0))
        val = st.get("value")
        ok = bool(st.get("ok"))
        err = st.get("error")
        val_str = f"0x{int(val):X}" if val is not None else "READ_FAIL"
        status = "OK" if ok else f"FAIL ({err})"
        lines.append(
            f"  step {idx}: *(0x{base:X} + 0x{off:X} = 0x{read_addr:X}) -> {val_str} [{status}]"
        )

    last = steps[-1]
    if last.get("ok"):
        lines.append(f"  => 최종 해석 주소: 0x{int(last['value']):X}")
    else:
        lines.append(
            f"  => step {last.get('step')}에서 중단됨 (원인: {last.get('error')}). "
            "연습 모드/대전 화면 진입 여부 또는 오프셋 변경('py cli.py find-offsets --write')을 확인하세요."
        )
    return "\n".join(lines)


def format_probe_summary(
    move_counts: dict[int, int],
    leo_moves_map: dict[int, dict[str, Any]],
    custom_mappings: dict[int, dict[str, Any]] | None = None,
    *,
    p2_move_counts: dict[int, int] | None = None,
    opp_moves_map: dict[int, dict[str, Any]] | None = None,
    opp_custom_mappings: dict[int, dict[str, Any]] | None = None,
    p2_char: str | None = None,
) -> str:
    """Format end-of-session P1 (and optional P2) move_id frequency tables and unmapped ID lists."""
    lines = ["", "=== 프로브 세션 요약 (관측된 P1 move_id 발동 횟수) ==="]
    if not move_counts:
        lines.append("- 관측된 유효 P1 기술 발동이 없습니다.")
    else:
        total = sum(move_counts.values())
        lines.append(f"총 발동 횟수: {total}회 (고유 move_id {len(move_counts)}종)")
        lines.append("")
        lines.append(f"{'move_id':>8} | {'횟수':>5} | {'비중':>6} | 커맨드 / 기술명")
        lines.append("-" * 58)

        unknown_ids: list[tuple[int, int]] = []
        for mid, cnt in sorted(move_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            label, is_known = resolve_move_label(mid, leo_moves_map, custom_mappings)
            pct = (cnt / total) * 100.0 if total > 0 else 0.0
            lines.append(f"{mid:>8} | {cnt:>5} | {pct:5.1f}% | {label}")
            if not is_known:
                unknown_ids.append((mid, cnt))

        lines.append("")
        if unknown_ids:
            unk_summary = ", ".join(f"{mid}({cnt}회)" for mid, cnt in unknown_ids)
            lines.append(f"미등록 move_id 목록 ({len(unknown_ids)}종): {unk_summary}")
            lines.append(
                "  -> 웹 GUI 탭 4(리플레이 분석) 또는 POST /api/move-mapping 으로 커맨드를 매핑해 저장할 수 있습니다."
            )
        else:
            lines.append("미등록 move_id 없음 (모든 관측 기술이 매핑되어 있습니다).")

    if p2_move_counts:
        p2_label_name = p2_char or "상대"
        p2_total = sum(p2_move_counts.values())
        lines.extend(
            [
                "",
                f"=== 프로브 세션 요약 (관측된 P2 [{p2_label_name}] move_id 발동 횟수) ===",
                f"총 발동 횟수: {p2_total}회 (고유 move_id {len(p2_move_counts)}종)",
                "",
                f"{'move_id':>8} | {'횟수':>5} | {'비중':>6} | 커맨드 / 기술명",
                "-" * 58,
            ]
        )
        p2_unknowns: list[tuple[int, int]] = []
        for mid, cnt in sorted(p2_move_counts.items(), key=lambda kv: (-kv[1], kv[0])):
            label, is_known = resolve_move_label(
                mid, opp_moves_map or {}, opp_custom_mappings
            )
            pct = (cnt / p2_total) * 100.0 if p2_total > 0 else 0.0
            lines.append(f"{mid:>8} | {cnt:>5} | {pct:5.1f}% | {label}")
            if not is_known:
                p2_unknowns.append((mid, cnt))
        if p2_unknowns:
            p2_unk_str = ", ".join(f"{mid}({cnt}회)" for mid, cnt in p2_unknowns)
            lines.append(f"P2({p2_label_name}) 미등록 move_id ({len(p2_unknowns)}종): {p2_unk_str}")

    return "\n".join(lines)


def format_record_usage_summary(
    match_id: str,
    p1_char: str,
    p2_char: str,
    saved_frames: int,
    turn_count: int,
    usage: dict[str, Any],
) -> str:
    """Format post-recording SQLite save and analyze_move_usage summary (P1 + P2)."""
    lines = [
        "",
        "=== 리플레이 녹화 저장 완료 ===",
        f"- match_id      : {match_id}",
        f"- 매치업        : {p1_char} vs {p2_char}",
        f"- 저장 프레임   : {saved_frames}프레임 (중복 제거 완료, 추출 턴 {turn_count}건)",
        f"- P1 유효 발동  : 총 {usage['total_activations']}회 "
        f"(등록 {usage['known_activation_count']}회 / 미등록 {usage['unknown_activation_count']}회)",
    ]

    known = usage.get("known_moves", [])
    if known:
        lines.append("")
        lines.append("[P1 등록 기술 TOP]")
        for idx, item in enumerate(known[:10], start=1):
            src = "커스텀" if item["mapping_source"] == "custom" else "레오DB"
            lines.append(
                f"  {idx:2d}. {item['command']} ({item['name']}, {src}) — "
                f"{item['count']}회 ({item['share_pct']:.1f}%)"
            )

    unknowns = usage.get("unknown_moves", [])
    if unknowns:
        lines.append("")
        lines.append(f"[P1 미등록 move_id ({len(unknowns)}종)]")
        for unk in unknowns:
            samples = ", ".join(
                f"F{s['frame']}" for s in unk.get("sample_frames", [])[:3]
            )
            lines.append(
                f"  - move_id={unk['move_id']}: {unk['count']}회 ({unk['share_pct']:.1f}%) "
                f"| 샘플 {samples or '-'}"
            )
    else:
        lines.append("- P1 미등록 move_id가 감지되지 않았습니다.")

    opp_usage = usage.get("opponent_usage")
    if isinstance(opp_usage, dict) and int(opp_usage.get("total_activations", 0)) > 0:
        opp_name = str(opp_usage.get("character") or p2_char or "상대")
        lines.extend(
            [
                "",
                f"=== P2(상대: {opp_name}) 기술 사용 빈도 요약 ===",
                f"- P2 유효 발동  : 총 {opp_usage['total_activations']}회 "
                f"(등록 {opp_usage['known_activation_count']}회 / 미등록 {opp_usage['unknown_activation_count']}회)",
            ]
        )
        opp_known = opp_usage.get("known_moves", [])
        if opp_known:
            lines.append("")
            lines.append(f"[P2({opp_name}) 등록 기술 TOP]")
            for idx, item in enumerate(opp_known[:10], start=1):
                src = "커스텀" if item["mapping_source"] == "custom" else f"{opp_name}DB"
                lines.append(
                    f"  {idx:2d}. {item['command']} ({item['name']}, {src}) — "
                    f"{item['count']}회 ({item['share_pct']:.1f}%)"
                )
        opp_unknowns = opp_usage.get("unknown_moves", [])
        if opp_unknowns:
            lines.append("")
            lines.append(f"[P2({opp_name}) 미등록 p2_move_id ({len(opp_unknowns)}종)]")
            for unk in opp_unknowns[:10]:
                samples = ", ".join(
                    f"F{s['frame']}" for s in unk.get("sample_frames", [])[:3]
                )
                lines.append(
                    f"  - p2_move_id={unk['move_id']}: {unk['count']}회 ({unk['share_pct']:.1f}%) "
                    f"| 샘플 {samples or '-'}"
                )
        else:
            lines.append(f"- P2({opp_name}) 미등록 p2_move_id가 감지되지 않았습니다.")

    return "\n".join(lines)


def run_probe_loop(
    reader: Tekken8MemoryReader,
    *,
    leo_moves: list[dict[str, Any]] | dict[int, dict[str, Any]],
    custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None = None,
    p2_char: str | None = None,
    opp_moves_map: dict[int, dict[str, Any]] | None = None,
    opp_custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None = None,
    db_path: str | Path | None = None,
    interval: float = 0.016,
    max_seconds: float | None = None,
    max_iterations: int | None = None,
    raw: bool = False,
    debug: bool = False,
    min_hold_frames: int = 3,
    game_move_ids_path: str | Path | None = DEFAULT_GAME_MOVE_IDS_PATH,
    output_fn: Callable[[str], None] = print,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Poll Tekken 8 memory in read-only mode, printing move_id transitions until Ctrl+C.

    Resolves both P1 (Leo) and P2 (explicit --p2-char or auto-detected from p2_char_id).
    When raw=False (default), filters out non-attack stance/movement motions and <=2F
    simultaneous-input buffer transitions (e.g. 1F 1796 -> 1843).
    """
    leo_map = _normalize_moves_map(leo_moves, game_move_ids_path=game_move_ids_path)
    custom_map = _normalize_custom_map(custom_mappings)

    resolved_p2_char: str | None = (
        str(p2_char).strip() if p2_char and str(p2_char).strip() else None
    )
    resolved_opp_map: dict[int, dict[str, Any]] | None = (
        {int(k): v for k, v in opp_moves_map.items()}
        if opp_moves_map is not None
        else (
            build_character_moves_map(resolved_p2_char)
            if resolved_p2_char
            else None
        )
    )
    resolved_opp_custom: dict[int, dict[str, Any]] | None = (
        _normalize_custom_map(opp_custom_mappings)
        if opp_custom_mappings is not None
        else (
            _load_db_custom_mappings(db_path, resolved_p2_char)
            if resolved_p2_char
            else None
        )
    )
    auto_p2_loaded = resolved_p2_char is not None or resolved_opp_map is not None

    move_counts: Counter[int] = Counter()
    p2_move_counts: Counter[int] = Counter()
    prev_move_pair: tuple[int, int] | None = None
    prev_p1_active: int | None = None
    prev_p2_active: int | None = None
    last_frame_count: int | None = None
    pending: dict[str, Any] | None = None
    pending_p2: dict[str, Any] | None = None
    hold_threshold = max(1, int(min_hold_frames))
    total_polls = 0
    valid_frames = 0
    started = time.monotonic()

    def _emit_line(snap: FrameSnapshot) -> None:
        output_fn(
            format_probe_line(
                snap,
                leo_map,
                custom_map,
                debug=debug,
                opp_moves_map=resolved_opp_map,
                opp_custom_mappings=resolved_opp_custom,
                p2_char=resolved_p2_char,
            )
        )

    def _emit_pending(entry: dict[str, Any]) -> None:
        if entry["emitted"]:
            return
        move_counts[int(entry["move_id"])] += 1
        _emit_line(entry["snap"])
        entry["emitted"] = True

    def _emit_pending_p2(entry: dict[str, Any], *, print_line: bool = True) -> None:
        if entry["emitted"]:
            return
        p2_move_counts[int(entry["move_id"])] += 1
        if print_line:
            _emit_line(entry["snap"])
        entry["emitted"] = True

    try:
        while True:
            if max_iterations is not None and total_polls >= max_iterations:
                break
            if max_seconds is not None and (time.monotonic() - started) >= max_seconds:
                break

            total_polls += 1
            snap = reader.read_frame()
            if snap is not None:
                valid_frames += 1
                if not auto_p2_loaded:
                    det_name = str(snap.get("p2_char_name") or "").strip()
                    if det_name and not det_name.startswith("Unknown"):
                        resolved_p2_char = det_name
                        resolved_opp_map = build_character_moves_map(det_name)
                        if resolved_opp_custom is None:
                            resolved_opp_custom = _load_db_custom_mappings(db_path, det_name)
                        auto_p2_loaded = True

                fc = int(snap["frame_count"])
                p1_id = int(snap["p1_move_id"])
                p2_id = int(snap["p2_move_id"])

                if raw:
                    if last_frame_count != fc:
                        last_frame_count = fc
                        if p1_id > 0 and p1_id not in UNIVERSAL_IDLE_MOVE_IDS:
                            if p1_id != prev_p1_active:
                                move_counts[p1_id] += 1
                            prev_p1_active = p1_id
                        else:
                            prev_p1_active = None

                        if p2_id > 0 and p2_id not in UNIVERSAL_IDLE_MOVE_IDS:
                            if p2_id != prev_p2_active:
                                p2_move_counts[p2_id] += 1
                            prev_p2_active = p2_id
                        else:
                            prev_p2_active = None

                    pair = (p1_id, p2_id)
                    if pair != prev_move_pair:
                        _emit_line(snap)
                        prev_move_pair = pair
                elif last_frame_count != fc:
                    last_frame_count = fc
                    emitted_this_frame = False
                    if is_attack_frame(snap, player="p1"):
                        if pending is None:
                            pending = {
                                "move_id": p1_id,
                                "start_frame": fc,
                                "snap": snap,
                                "emitted": False,
                            }
                        elif pending["move_id"] == p1_id:
                            if (fc - int(pending["start_frame"])) >= hold_threshold:
                                if not pending["emitted"]:
                                    emitted_this_frame = True
                                _emit_pending(pending)
                        else:
                            span = fc - int(pending["start_frame"])
                            if span >= hold_threshold:
                                if not pending["emitted"]:
                                    emitted_this_frame = True
                                _emit_pending(pending)
                            pending = {
                                "move_id": p1_id,
                                "start_frame": fc,
                                "snap": snap,
                                "emitted": False,
                            }
                    else:
                        if pending is not None:
                            if not pending["emitted"]:
                                emitted_this_frame = True
                            _emit_pending(pending)
                            pending = None

                    if is_attack_frame(snap, player="p2"):
                        if pending_p2 is None:
                            pending_p2 = {
                                "move_id": p2_id,
                                "start_frame": fc,
                                "snap": snap,
                                "emitted": False,
                            }
                        elif pending_p2["move_id"] == p2_id:
                            if (fc - int(pending_p2["start_frame"])) >= hold_threshold:
                                _emit_pending_p2(
                                    pending_p2, print_line=not emitted_this_frame
                                )
                        else:
                            span2 = fc - int(pending_p2["start_frame"])
                            if span2 >= hold_threshold:
                                _emit_pending_p2(
                                    pending_p2, print_line=not emitted_this_frame
                                )
                            pending_p2 = {
                                "move_id": p2_id,
                                "start_frame": fc,
                                "snap": snap,
                                "emitted": False,
                            }
                    else:
                        if pending_p2 is not None:
                            _emit_pending_p2(
                                pending_p2, print_line=not emitted_this_frame
                            )
                            pending_p2 = None

            if interval > 0:
                sleep_fn(interval)
    except KeyboardInterrupt:
        pass

    if not raw and pending is not None:
        _emit_pending(pending)
    if not raw and pending_p2 is not None:
        _emit_pending_p2(pending_p2, print_line=pending is None)

    summary_text = format_probe_summary(
        dict(move_counts),
        leo_map,
        custom_map,
        p2_move_counts=dict(p2_move_counts) if p2_move_counts else None,
        opp_moves_map=resolved_opp_map,
        opp_custom_mappings=resolved_opp_custom,
        p2_char=resolved_p2_char,
    )
    output_fn(summary_text)

    unknown_ids = sorted(
        mid
        for mid in move_counts
        if mid not in leo_map and mid not in custom_map and mid not in UNIVERSAL_IDLE_MOVE_IDS
    )
    opp_map_safe = resolved_opp_map or {}
    opp_custom_safe = resolved_opp_custom or {}
    unknown_p2_ids = sorted(
        mid
        for mid in p2_move_counts
        if mid not in opp_map_safe
        and mid not in opp_custom_safe
        and mid not in UNIVERSAL_IDLE_MOVE_IDS
    )
    return {
        "total_polls": total_polls,
        "valid_frames": valid_frames,
        "p2_char": resolved_p2_char,
        "move_counts": dict(move_counts),
        "p2_move_counts": dict(p2_move_counts),
        "unknown_move_ids": unknown_ids,
        "unknown_p2_move_ids": unknown_p2_ids,
        "summary_text": summary_text,
    }


class ReplayRecorder:
    """In-memory frame deduplicator and SQLite batch writer for Tekken 8 recordings."""

    def __init__(self, match_id: str | None = None) -> None:
        if match_id and str(match_id).strip():
            self.match_id = str(match_id).strip()
        else:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            self.match_id = f"rec_{ts}"
        self.raw_frames: list[dict[str, Any]] = []
        self._seen_frame_counts: set[int] = set()
        self.detected_p1_char: str | None = None
        self.detected_p2_char: str | None = None

    def record_snapshot(self, snapshot: FrameSnapshot) -> bool:
        """Buffer a FrameSnapshot if its game_frame_count has not yet been recorded."""
        fc = int(snapshot["frame_count"])
        if fc in self._seen_frame_counts:
            return False
        self._seen_frame_counts.add(fc)

        p1_name = str(snapshot.get("p1_char_name") or "").strip()
        p2_name = str(snapshot.get("p2_char_name") or "").strip()
        if p1_name and not p1_name.startswith("Unknown") and self.detected_p1_char is None:
            self.detected_p1_char = p1_name
        if p2_name and not p2_name.startswith("Unknown") and self.detected_p2_char is None:
            self.detected_p2_char = p2_name

        self.raw_frames.append(snapshot_to_raw_frame(snapshot, self.match_id))
        return True

    def save_to_db(
        self,
        db_path: str | Path,
        *,
        leo_moves: list[dict[str, Any]] | dict[int, dict[str, Any]],
        p2_char: str | None = None,
        p1_char: str | None = None,
        match_type: str = "quick",
        version_tag: str = "3.03.02",
        custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None = None,
        opponent_custom_mappings: dict[int, dict[str, Any]] | list[dict[str, Any]] | None = None,
        game_move_ids_path: str | Path | None = DEFAULT_GAME_MOVE_IDS_PATH,
    ) -> dict[str, Any]:
        """Persist match + deduplicated raw_frames + derived turn_events into SQLite and profile P1+P2 usage."""
        resolved_p1 = (
            str(p1_char).strip()
            if p1_char and str(p1_char).strip()
            else (self.detected_p1_char or "Leo")
        )
        resolved_p2 = (
            str(p2_char).strip()
            if p2_char and str(p2_char).strip()
            else (self.detected_p2_char or "Unknown")
        )
        moves_map = _normalize_moves_map(
            leo_moves, game_move_ids_path=game_move_ids_path
        )
        opp_moves_map = (
            build_character_moves_map(resolved_p2)
            if resolved_p2 and resolved_p2 != "Unknown"
            else {}
        )

        extracted_turns = extract_turns(self.raw_frames, moves_map) if self.raw_frames else []
        audited_turns = audit_reasoning(extracted_turns, moves_map) if extracted_turns else []
        for turn in audited_turns:
            turn["match_id"] = self.match_id

        with closing(init_db(db_path)) as conn:
            loaded_custom = (
                _normalize_custom_map(custom_mappings)
                if custom_mappings is not None
                else get_custom_move_mappings(conn, character=resolved_p1)
            )
            loaded_opp_custom = (
                _normalize_custom_map(opponent_custom_mappings)
                if opponent_custom_mappings is not None
                else (
                    get_custom_move_mappings(conn, character=resolved_p2)
                    if resolved_p2 and resolved_p2 != "Unknown"
                    else {}
                )
            )
            existing = conn.execute(
                "SELECT 1 FROM matches WHERE match_id = ?",
                (self.match_id,),
            ).fetchone()
            if existing is None:
                insert_match(
                    conn,
                    {
                        "match_id": self.match_id,
                        "played_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "p1_char": resolved_p1,
                        "p2_char": resolved_p2,
                        "match_type": match_type,
                        "version_tag": version_tag,
                    },
                )

            if self.raw_frames:
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO raw_frames (
                        match_id,
                        game_frame_count,
                        p1_move_id,
                        p2_move_id,
                        p1_rem_recovery,
                        p2_rem_recovery,
                        p1_state_flags,
                        p2_state_flags,
                        p1_hp,
                        p2_hp,
                        distance
                    )
                    VALUES (
                        :match_id,
                        :game_frame_count,
                        :p1_move_id,
                        :p2_move_id,
                        :p1_rem_recovery,
                        :p2_rem_recovery,
                        :p1_state_flags,
                        :p2_state_flags,
                        :p1_hp,
                        :p2_hp,
                        :distance
                    )
                    """,
                    self.raw_frames,
                )
                conn.commit()

            for turn in audited_turns:
                insert_turn_event(conn, turn)

        usage = analyze_move_usage(
            self.raw_frames,
            audited_turns,
            moves_map,
            custom_mappings=loaded_custom,
            matches_meta={self.match_id: resolved_p2},
            game_move_ids_path=game_move_ids_path,
            opponent_char=resolved_p2 if resolved_p2 != "Unknown" else None,
            opponent_moves=opp_moves_map if opp_moves_map else None,
            opponent_custom_mappings=loaded_opp_custom,
        )
        return {
            "match_id": self.match_id,
            "p1_char": resolved_p1,
            "p2_char": resolved_p2,
            "saved_frames": len(self.raw_frames),
            "turn_count": len(audited_turns),
            "move_usage": usage,
        }


def run_record_loop(
    reader: Tekken8MemoryReader,
    *,
    db_path: str | Path,
    leo_moves: list[dict[str, Any]] | dict[int, dict[str, Any]],
    p2_char: str | None = None,
    match_id: str | None = None,
    version_tag: str = "3.03.02",
    interval: float = 0.016,
    max_seconds: float | None = None,
    max_iterations: int | None = None,
    game_move_ids_path: str | Path | None = DEFAULT_GAME_MOVE_IDS_PATH,
    output_fn: Callable[[str], None] = print,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Record ~60Hz frames until Ctrl+C / max_seconds, save to SQLite, and print usage summary."""
    recorder = ReplayRecorder(match_id=match_id)
    total_polls = 0
    started = time.monotonic()

    try:
        while True:
            if max_iterations is not None and total_polls >= max_iterations:
                break
            if max_seconds is not None and (time.monotonic() - started) >= max_seconds:
                break

            total_polls += 1
            snap = reader.read_frame()
            if snap is not None:
                recorder.record_snapshot(snap)

            if interval > 0:
                sleep_fn(interval)
    except KeyboardInterrupt:
        pass

    result = recorder.save_to_db(
        db_path,
        leo_moves=leo_moves,
        p2_char=p2_char,
        version_tag=version_tag,
        game_move_ids_path=game_move_ids_path,
    )
    summary_text = format_record_usage_summary(
        match_id=result["match_id"],
        p1_char=result["p1_char"],
        p2_char=result["p2_char"],
        saved_frames=result["saved_frames"],
        turn_count=result["turn_count"],
        usage=result["move_usage"],
    )
    output_fn(summary_text)
    result["total_polls"] = total_polls
    result["summary_text"] = summary_text
    return result
