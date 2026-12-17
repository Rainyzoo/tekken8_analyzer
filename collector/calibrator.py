"""Interactive Tekken 8 Leo move_id calibrator for Practice Mode (read-only).

Captures clean attack move_id sequences (single hits and multi-hit strings) while
filtering non-attack posture/movement motions and <=2F simultaneous-input buffers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import select
import sys
import time
from typing import Any, Callable, Iterable

from collector.memory_reader import (
    UNIVERSAL_IDLE_MOVE_IDS,
    FrameSnapshot,
    Tekken8MemoryReader,
    is_attack_frame,
)
from parser.move_classifier import (
    DEFAULT_GAME_MOVE_IDS_PATH,
    _normalize_command_key,
    load_game_move_ids,
    save_game_move_ids,
)

DEFAULT_CALIBRATION_PATCH = "3.03.06"
DEFAULT_MIN_HOLD_FRAMES = 3
DEFAULT_IDLE_SETTLE_FRAMES = 8


@dataclass(frozen=True)
class CapturedMoveHit:
    """Single confirmed attack move_id observed inside a calibration capture sequence."""

    move_id: int
    start_frame: int
    end_frame: int
    duration_frames: int
    attack_startup: int = 0
    recovery: int = 0


class _NonBlockingLineReader:
    """Poll-friendly stdin line reader for `s + Enter` / `q + Enter` during 60Hz capture."""

    def __init__(self) -> None:
        self._win_buf: list[str] = []

    def poll_command(self) -> str | None:
        if not sys.stdin or sys.stdin.closed:
            return None
        if sys.platform == "win32":
            try:
                import msvcrt  # type: ignore[import-not-found]
            except ImportError:
                return None
            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\r", "\n"):
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                    line = "".join(self._win_buf).strip().lower()
                    self._win_buf.clear()
                    if line:
                        return line
                elif ch == "\x03":  # Ctrl+C
                    raise KeyboardInterrupt
                elif ch == "\x08":  # Backspace
                    if self._win_buf:
                        self._win_buf.pop()
                        sys.stdout.write("\b \b")
                        sys.stdout.flush()
                else:
                    self._win_buf.append(ch)
                    sys.stdout.write(ch)
                    sys.stdout.flush()
            return None

        # POSIX non-blocking check when stdin is a real selectable descriptor
        try:
            ready, _, _ = select.select([sys.stdin], [], [], 0.0)
        except (OSError, ValueError, TypeError):
            return None
        if ready:
            line = sys.stdin.readline()
            if not line:
                return "q"
            cleaned = line.strip().lower()
            return cleaned or None
        return None


def _is_calibrator_attack(
    snap: FrameSnapshot, *, raw: bool, player: str = "p1"
) -> bool:
    mid = int(snap.get(f"{player}_move_id") or 0)
    if mid <= 0 or mid in UNIVERSAL_IDLE_MOVE_IDS:
        return False
    if raw:
        return True
    return is_attack_frame(snap, player=player)


def extract_attack_sequence_from_snapshots(
    snapshots: Iterable[FrameSnapshot | None],
    *,
    min_hold_frames: int = DEFAULT_MIN_HOLD_FRAMES,
    idle_settle_frames: int = DEFAULT_IDLE_SETTLE_FRAMES,
    raw: bool = False,
    player: str = "p1",
) -> list[CapturedMoveHit]:
    """Extract the first complete attack sequence from a stream of FrameSnapshots.

    Filters out non-attack posture transitions (crouch/stand/dash) and <=2F direct
    attack->attack simultaneous-input buffers (e.g. 1F 1796 -> 1843).
    """
    hold_threshold = max(1, int(min_hold_frames))
    settle_threshold = max(1, int(idle_settle_frames))

    captured: list[CapturedMoveHit] = []
    last_fc: int | None = None
    in_sequence = False
    idle_start_fc: int | None = None
    idle_samples = 0

    # Pending segment: dict tracking start/last frame & observed attack metadata
    pending: dict[str, Any] | None = None

    def _finalize_segment(seg: dict[str, Any], end_fc: int) -> CapturedMoveHit:
        duration = max(1, end_fc - int(seg["start_frame"]) + 1)
        return CapturedMoveHit(
            move_id=int(seg["move_id"]),
            start_frame=int(seg["start_frame"]),
            end_frame=end_fc,
            duration_frames=duration,
            attack_startup=int(seg["attack_startup"]),
            recovery=int(seg["recovery"]),
        )

    for snap in snapshots:
        if snap is None:
            continue
        fc = int(snap["frame_count"])
        if last_fc == fc:
            continue
        last_fc = fc

        is_atk = _is_calibrator_attack(snap, raw=raw, player=player)
        if is_atk:
            move_id = int(snap[f"{player}_move_id"])
            startup = int(snap.get(f"{player}_attack_startup") or 0)
            recovery = int(snap.get(f"{player}_recovery") or 0)
            idle_start_fc = None
            idle_samples = 0
            in_sequence = True

            if pending is None:
                pending = {
                    "move_id": move_id,
                    "start_frame": fc,
                    "last_frame": fc,
                    "attack_startup": startup,
                    "recovery": recovery,
                }
            elif int(pending["move_id"]) == move_id:
                pending["last_frame"] = fc
                if startup > int(pending["attack_startup"]):
                    pending["attack_startup"] = startup
                if recovery > int(pending["recovery"]):
                    pending["recovery"] = recovery
            else:
                span = fc - int(pending["start_frame"])
                if raw or span >= hold_threshold:
                    captured.append(_finalize_segment(pending, fc - 1))
                # Otherwise discard <=2F simultaneous-input buffer
                pending = {
                    "move_id": move_id,
                    "start_frame": fc,
                    "last_frame": fc,
                    "attack_startup": startup,
                    "recovery": recovery,
                }
        else:
            if pending is not None:
                captured.append(_finalize_segment(pending, int(pending["last_frame"])))
                pending = None

            if in_sequence:
                if idle_start_fc is None:
                    idle_start_fc = fc
                idle_samples += 1
                if (fc - idle_start_fc + 1) >= settle_threshold or idle_samples >= settle_threshold:
                    break

    if pending is not None:
        captured.append(_finalize_segment(pending, int(pending["last_frame"])))

    return captured


def capture_move_sequence(
    reader: Tekken8MemoryReader,
    *,
    interval: float = 0.016,
    min_hold_frames: int = DEFAULT_MIN_HOLD_FRAMES,
    idle_settle_frames: int = DEFAULT_IDLE_SETTLE_FRAMES,
    timeout_sec: float | None = 60.0,
    raw: bool = False,
    player: str = "p1",
    poll_command_fn: Callable[[], str | None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[str, list[CapturedMoveHit]]:
    """Live-poll Tekken8MemoryReader until one clean attack sequence returns to neutral.

    Returns (status, hits) where status is one of:
      - 'captured' : hits contains 1+ CapturedMoveHit items
      - 'skip'     : user typed 's'
      - 'quit'     : user typed 'q' or KeyboardInterrupt
      - 'timeout'  : timeout_sec elapsed without an attack
    """
    hold_threshold = max(1, int(min_hold_frames))
    settle_threshold = max(1, int(idle_settle_frames))
    started = time.monotonic()

    captured: list[CapturedMoveHit] = []
    last_fc: int | None = None
    ready_after_idle = False
    in_sequence = False
    idle_start_fc: int | None = None
    idle_samples = 0
    pending: dict[str, Any] | None = None

    def _finalize(seg: dict[str, Any], end_fc: int) -> CapturedMoveHit:
        return CapturedMoveHit(
            move_id=int(seg["move_id"]),
            start_frame=int(seg["start_frame"]),
            end_frame=end_fc,
            duration_frames=max(1, end_fc - int(seg["start_frame"]) + 1),
            attack_startup=int(seg["attack_startup"]),
            recovery=int(seg["recovery"]),
        )

    try:
        while True:
            if poll_command_fn is not None:
                cmd = poll_command_fn()
                if cmd in ("s", "skip"):
                    return "skip", []
                if cmd in ("q", "quit", "exit"):
                    return "quit", []

            if timeout_sec is not None and (time.monotonic() - started) >= timeout_sec:
                if pending is not None:
                    captured.append(_finalize(pending, int(pending["last_frame"])))
                return ("captured", captured) if captured else ("timeout", [])

            snap = reader.read_frame()
            if snap is not None:
                fc = int(snap["frame_count"])
                if last_fc != fc:
                    last_fc = fc
                    is_atk = _is_calibrator_attack(snap, raw=raw, player=player)

                    # Ensure we wait for neutral/non-attack first if previous move is still finishing
                    if not ready_after_idle:
                        if not is_atk:
                            ready_after_idle = True
                    elif is_atk:
                        move_id = int(snap[f"{player}_move_id"])
                        startup = int(snap.get(f"{player}_attack_startup") or 0)
                        recovery = int(snap.get(f"{player}_recovery") or 0)
                        idle_start_fc = None
                        idle_samples = 0
                        in_sequence = True

                        if pending is None:
                            pending = {
                                "move_id": move_id,
                                "start_frame": fc,
                                "last_frame": fc,
                                "attack_startup": startup,
                                "recovery": recovery,
                            }
                        elif int(pending["move_id"]) == move_id:
                            pending["last_frame"] = fc
                            if startup > int(pending["attack_startup"]):
                                pending["attack_startup"] = startup
                            if recovery > int(pending["recovery"]):
                                pending["recovery"] = recovery
                        else:
                            span = fc - int(pending["start_frame"])
                            if raw or span >= hold_threshold:
                                captured.append(_finalize(pending, fc - 1))
                            pending = {
                                "move_id": move_id,
                                "start_frame": fc,
                                "last_frame": fc,
                                "attack_startup": startup,
                                "recovery": recovery,
                            }
                    else:
                        if pending is not None:
                            captured.append(_finalize(pending, int(pending["last_frame"])))
                            pending = None
                        if in_sequence:
                            if idle_start_fc is None:
                                idle_start_fc = fc
                            idle_samples += 1
                            if (
                                (fc - idle_start_fc + 1) >= settle_threshold
                                or idle_samples >= settle_threshold
                            ):
                                return "captured", captured

            if interval > 0:
                sleep_fn(interval)
    except KeyboardInterrupt:
        return "quit", []


def _is_move_punishable(move: dict[str, Any]) -> bool:
    if "is_punishable" in move:
        return bool(move["is_punishable"])
    on_block = move.get("on_block")
    return on_block is not None and int(on_block) <= -10


def select_calibration_targets(
    moves: list[dict[str, Any]],
    existing_mappings: dict[str, dict[str, Any]],
    *,
    only_command: str | None = None,
    missing_only: bool = False,
    punishable_only: bool = False,
) -> list[dict[str, Any]]:
    """Filter moves for calibration based on --only, --missing-only, and --punishable-only flags."""
    if only_command:
        needle = _normalize_command_key(only_command)
        matched: list[dict[str, Any]] = []
        for mv in moves:
            keys = [_normalize_command_key(str(mv.get("command") or ""))]
            for alias in mv.get("aliases") or []:
                keys.append(_normalize_command_key(str(alias)))
            if needle in keys:
                matched.append(mv)
        if not matched:
            available = ", ".join(str(m.get("command") or "") for m in moves[:25])
            raise ValueError(
                f"Unknown command {only_command!r}. Sample available: {available}"
            )
        return matched

    pool = [mv for mv in moves if _is_move_punishable(mv)] if punishable_only else list(moves)

    if missing_only:
        existing_keys = {_normalize_command_key(cmd) for cmd in existing_mappings}
        pool = [
            mv
            for mv in pool
            if _normalize_command_key(str(mv.get("command") or "")) not in existing_keys
        ]

    return pool


def _format_captured_hits(hits: list[CapturedMoveHit]) -> str:
    ids = [h.move_id for h in hits]
    primary = ids[-1]
    lines = [f"  포착된 move_id: {ids} (대표 primary_move_id={primary})"]
    for idx, hit in enumerate(hits, start=1):
        lines.append(
            f"    - {idx}타: move_id={hit.move_id} | "
            f"발동(startup)={hit.attack_startup}F | 전체경직(rec)={hit.recovery}F | "
            f"관측지속={hit.duration_frames}F (F={hit.start_frame}~{hit.end_frame})"
        )
    return "\n".join(lines)


def run_calibration_session(
    reader: Tekken8MemoryReader,
    *,
    leo_moves: list[dict[str, Any]],
    output_path: str | Path = DEFAULT_GAME_MOVE_IDS_PATH,
    character: str = "Leo",
    player: str = "p1",
    only_command: str | None = None,
    missing_only: bool = False,
    punishable_only: bool = False,
    patch_tag: str | None = None,
    interval: float = 0.016,
    min_hold_frames: int = DEFAULT_MIN_HOLD_FRAMES,
    idle_settle_frames: int = DEFAULT_IDLE_SETTLE_FRAMES,
    timeout_sec: float | None = 60.0,
    raw: bool = False,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    poll_command_fn: Callable[[], str | None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run interactive calibration loop across character moves, saving after every confirmed entry."""
    store = load_game_move_ids(output_path)
    mappings: dict[str, dict[str, Any]] = dict(store.get("mappings", {}))
    resolved_patch = (
        str(patch_tag).strip()
        if patch_tag and str(patch_tag).strip()
        else (store.get("patch") or DEFAULT_CALIBRATION_PATCH)
    )

    targets = select_calibration_targets(
        leo_moves,
        mappings,
        only_command=only_command,
        missing_only=missing_only,
        punishable_only=punishable_only,
    )
    tag = "calibrate-leo" if character.lower() == "leo" else f"calibrate-opponent:{character}"
    if not targets:
        output_fn(f"[{tag}] 캘리브레이션할 대상 기술이 없습니다 (모두 매핑 완료).")
        return {
            "saved_count": 0,
            "skipped_count": 0,
            "total_targets": 0,
            "output_path": str(output_path),
            "mappings": mappings,
        }

    if poll_command_fn is None and input_fn is input:
        line_reader = _NonBlockingLineReader()
        poll_fn: Callable[[], str | None] | None = line_reader.poll_command
    else:
        poll_fn = poll_command_fn

    saved_count = 0
    skipped_count = 0
    total = len(targets)

    for idx, move in enumerate(targets, start=1):
        cmd = str(move.get("command") or "")
        name = str(move.get("name") or "")
        existing = mappings.get(cmd)
        existing_hint = f" [기존: {existing['move_ids']}]" if existing else ""
        blk_label = move.get("block_raw") or f"-{move.get('punish_window')}"
        punish_tag = (
            f" [{blk_label} / {move.get('punish_stance', 'standing')}]"
            if move.get("is_punishable")
            else ""
        )

        while True:
            output_fn(
                f"[{idx}/{total}] {cmd} ({name or '-'}){punish_tag}{existing_hint} — "
                f"연습 모드({player.upper()})에서 이 기술을 1회 입력한 뒤 잠시 멈추세요 "
                "(건너뛰기: s + Enter / 종료: q + Enter)"
            )
            status, hits = capture_move_sequence(
                reader,
                interval=interval,
                min_hold_frames=min_hold_frames,
                idle_settle_frames=idle_settle_frames,
                timeout_sec=timeout_sec,
                raw=raw,
                player=player,
                poll_command_fn=poll_fn,
                sleep_fn=sleep_fn,
            )

            if status == "quit":
                output_fn(
                    f"[{tag}] 사용자 종료 — 지금까지 저장된 항목({len(mappings)}종)이 유지됩니다."
                )
                return {
                    "saved_count": saved_count,
                    "skipped_count": skipped_count,
                    "total_targets": total,
                    "output_path": str(output_path),
                    "mappings": mappings,
                }

            if status == "skip":
                output_fn(f"  -> {cmd} 건너뜀")
                skipped_count += 1
                break

            if status == "timeout" or not hits:
                output_fn("  -> 시간 내에 공격 입력이 감지되지 않았습니다.")
                try:
                    choice = input_fn("  재시도: Enter(또는 r) / 건너뛰기: s / 종료: q > ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    choice = "q"
                if choice in ("q", "quit"):
                    return {
                        "saved_count": saved_count,
                        "skipped_count": skipped_count,
                        "total_targets": total,
                        "output_path": str(output_path),
                        "mappings": mappings,
                    }
                if choice in ("s", "skip"):
                    skipped_count += 1
                    break
                continue

            output_fn(_format_captured_hits(hits))
            try:
                decision = (
                    input_fn("  확정 저장: Enter / 재입력: r / 건너뛰기: s / 종료: q > ")
                    .strip()
                    .lower()
                )
            except (EOFError, KeyboardInterrupt):
                decision = "q"

            if decision in ("", "y", "yes"):
                dedup_ids: list[int] = []
                for h in hits:
                    if h.move_id not in dedup_ids:
                        dedup_ids.append(h.move_id)
                mappings[cmd] = {
                    "move_ids": dedup_ids,
                    "primary_move_id": dedup_ids[-1],
                }
                payload: dict[str, Any] = {
                    "patch": resolved_patch,
                    "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "mappings": mappings,
                }
                if character.lower() != "leo":
                    payload["character"] = character
                save_game_move_ids(payload, output_path)
                saved_count += 1
                output_fn(f"  -> 저장 완료: {cmd} = {dedup_ids} ({output_path})")
                break
            if decision in ("r", "retry"):
                output_fn(f"  -> {cmd} 재입력 대기...")
                continue
            if decision in ("s", "skip"):
                output_fn(f"  -> {cmd} 건너뜀")
                skipped_count += 1
                break
            if decision in ("q", "quit"):
                output_fn(
                    f"[{tag}] 사용자 종료 — 지금까지 저장된 항목({len(mappings)}종)이 유지됩니다."
                )
                return {
                    "saved_count": saved_count,
                    "skipped_count": skipped_count,
                    "total_targets": total,
                    "output_path": str(output_path),
                    "mappings": mappings,
                }

    output_fn(
        f"\n[{tag}] 완료! 이번 세션 저장 {saved_count}종 / 건너뜀 {skipped_count}종 "
        f"(전체 매핑 {len(mappings)}/{len(leo_moves)}종, 파일: {output_path})"
    )
    return {
        "saved_count": saved_count,
        "skipped_count": skipped_count,
        "total_targets": total,
        "output_path": str(output_path),
        "mappings": mappings,
    }
