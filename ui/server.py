"""Stdlib-only ThreadingHTTPServer backend for tekken8_analyzer local web GUI."""

from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable
import urllib.parse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from analyzer.core_engine import (
    audit_reasoning,
    calculate_advantage_ev,
    evaluate_punish_opportunities,
)
from analyzer.deathmatch_analyzer import (
    analyze_adaptation,
    recommend_counter_adjustment,
)
from analyzer.matchup_analyzer import analyze_matchups
from analyzer.matchup_prep import (
    build_matchup_prep,
    build_okizeme_move_url,
    explain_frame_notation,
    fetch_okizeme_presigned_url,
    fetch_opponent_moves,
    format_user_evasion_hint,
    get_default_sidestep_label,
    infer_sidestep_info,
    normalize_prep_command,
    resolve_character_names,
)
from analyzer.report_generator import (
    BUCKET_LABELS_KO,
    REACTION_LABELS_KO,
    _extract_special_remarks,
)
from analyzer.usage_profiler import analyze_move_usage
from db.database import (
    ALLOWED_EVASION_TAGS,
    delete_custom_move_mapping,
    delete_evasion_note,
    get_custom_move_mappings,
    get_evasion_notes,
    get_online_matches,
    init_db,
    insert_match,
    insert_raw_frame,
    insert_turn_event,
    upsert_custom_move_mapping,
    upsert_evasion_note,
    upsert_online_match,
)
from parser.move_classifier import (
    DEFAULT_MOVES_PATH,
    build_character_moves_map,
    build_moves_map,
    classify_move,
    load_moves,
)
from parser.turn_extractor import deduplicate_and_sort_frames, extract_turns
from tracker.wavu_wank_client import fetch_player_history, normalize_fight_id

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_DB_PATH = str(PROJECT_ROOT / "data" / "tekken8.db")
STATIC_DIR = Path(__file__).resolve().parent / "static"

PREP_CACHE_TTL_SEC = 600.0  # 10 minutes
VIDEO_CACHE_TTL_SEC = 300.0  # 5 minutes

CATEGORY_SPECS: tuple[tuple[str, str, str], ...] = (
    ("power_crush", "아머기", "파워 크러시 (하얀 갑옷 이펙트)"),
    ("heat_engager", "히트 발동", "히트 발동기 (붉은 히트 돌진)"),
    ("lows", "하단", "하단 기술 (앉아 막고 기상 딜캐)"),
    ("standing_punishable", "선자세 딜캐", "선자세 확정 딜캐 핵심 (-10F 이하)"),
    ("plus_on_block", "가드 이득(+)", "상대 가드 이득 (+) 주의 기술"),
)

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def _parse_int_param(
    query: dict[str, list[str]], key: str, default: int, *, minimum: int | None = None
) -> int:
    raw = (query.get(key) or [None])[0]
    if raw is None or str(raw).strip() == "":
        return default
    try:
        val = int(str(raw).strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer query parameter {key!r}: {raw!r}") from exc
    if minimum is not None and val < minimum:
        raise ValueError(f"Parameter {key!r} must be >= {minimum} (got {val})")
    return val


def _format_prep_move_row(move: dict[str, Any], category_key: str, slug: str) -> dict[str, Any]:
    startup_val = move.get("startup")
    on_block = move.get("on_block")
    block_raw = str(move.get("block_raw") or "").strip()
    if not block_raw and on_block is not None:
        block_raw = f"{int(on_block):+d}"

    hit_raw = str(move.get("hit_raw") or "").strip()
    block_hint = str(
        move.get("block_hint")
        or explain_frame_notation(block_raw, is_block=True)
    )
    hit_hint = str(
        move.get("hit_hint")
        or explain_frame_notation(hit_raw, is_block=False)
    )

    if move.get("sidestep_hint") and move.get("sidestep_source"):
        sidestep_hint = str(move["sidestep_hint"])
        sidestep_source = str(move["sidestep_source"])
        evasion_tags = list(move.get("evasion_tags") or [])
        evasion_note = str(move.get("evasion_note") or "")
    else:
        ss_info = infer_sidestep_info(move, slug)
        sidestep_hint = str(ss_info["sidestep_hint"])
        sidestep_source = str(ss_info["sidestep_source"])
        evasion_tags = list(ss_info["evasion_tags"])
        evasion_note = str(ss_info.get("evasion_note") or "")

    wavu_id = str(move.get("wavu_id") or "").strip()
    command = str(move.get("command") or "")
    move_key = wavu_id or normalize_prep_command(command)

    oki_cmd = move.get("okizeme_command")
    is_matched = move.get("video_source") == "okizeme" and bool(oki_cmd)
    return {
        "wavu_id": wavu_id,
        "move_key": move_key,
        "category": category_key,
        "slug": slug,
        "command": command,
        "name": str(move.get("name") or "") or "-",
        "ko_hit_level": str(move.get("hit_levels_ko") or "-"),
        "hit_level": str(move.get("hit_level") or ""),
        "startup": f"{startup_val}F" if startup_val is not None else (str(move.get("startup_raw") or "") or "-"),
        "startup_num": int(startup_val) if startup_val is not None else None,
        "block": block_raw or "-",
        "on_block": int(on_block) if on_block is not None else None,
        "hit": hit_raw or "-",
        "ch": str(move.get("ch_raw") or "") or "-",
        "block_hint": block_hint,
        "hit_hint": hit_hint,
        "sidestep_hint": sidestep_hint,
        "sidestep_source": sidestep_source,
        "evasion_tags": evasion_tags,
        "evasion_note": evasion_note,
        "visual_cues": list(move.get("visual_cues") or []),
        "leo_response": str(move.get("counter_action") or "-"),
        "video_url": str(move.get("video_url") or ""),
        "okizeme_command": str(oki_cmd) if oki_cmd else None,
        "wavu_url": str(move.get("fallback_wavu_url") or ""),
        "okizeme_char_url": str(move.get("fallback_okizeme_char_url") or ""),
        "is_okizeme_matched": is_matched,
    }


@dataclass
class UIAppState:
    """Thread-safe backend application state with TTL caches for Okizeme/Wavu lookups."""

    db_path: str = DEFAULT_DB_PATH
    default_fight_id: str | None = None
    moves_path: str = str(DEFAULT_MOVES_PATH)
    prep_ttl_sec: float = PREP_CACHE_TTL_SEC
    video_ttl_sec: float = VIDEO_CACHE_TTL_SEC
    fetch_opponent_fn: Callable[..., tuple[list[dict[str, Any]], dict[str, Any]]] = fetch_opponent_moves
    fetch_video_fn: Callable[..., str | None] = fetch_okizeme_presigned_url
    fetch_history_fn: Callable[..., dict[str, Any]] = fetch_player_history
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _prep_cache: dict[str, tuple[float, list[dict[str, Any]], dict[str, Any]]] = field(
        default_factory=dict, init=False, repr=False
    )
    _video_cache: dict[tuple[str, str], tuple[float, str]] = field(
        default_factory=dict, init=False, repr=False
    )

    def get_opponent_moves(
        self, opponent: str, *, refresh: bool = False
    ) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
        """Fetch opponent moves with 10-minute in-memory TTL cache."""
        names = resolve_character_names(opponent)
        slug = names["okizeme_slug"]
        now = time.monotonic()

        if not refresh:
            with self._lock:
                entry = self._prep_cache.get(slug)
                if entry is not None:
                    expires_at, cached_moves, cached_meta = entry
                    if now < expires_at:
                        return cached_moves, dict(cached_meta), True

        opp_moves, meta = self.fetch_opponent_fn(names["display"])
        with self._lock:
            self._prep_cache[slug] = (
                time.monotonic() + self.prep_ttl_sec,
                opp_moves,
                meta,
            )
        return opp_moves, dict(meta), False

    def get_video_presigned_url(
        self, slug: str, command: str
    ) -> tuple[str | None, bool, str]:
        """Resolve short-lived MP4 presignedUrl with 5-minute TTL cache."""
        clean_slug = slug.strip().lower()
        clean_cmd = command.strip()
        key = (clean_slug, clean_cmd)
        now = time.monotonic()

        with self._lock:
            cached_entry = self._video_cache.get(key)
            if cached_entry is not None and now < cached_entry[0]:
                return cached_entry[1], True, clean_cmd

        resolved_cmd = clean_cmd
        presigned = self.fetch_video_fn(clean_slug, clean_cmd)
        # Fallback if '+' in a raw query param got decoded into a space
        if not presigned and " " in clean_cmd:
            alt_cmd = clean_cmd.replace(" ", "+")
            presigned = self.fetch_video_fn(clean_slug, alt_cmd)
            if presigned:
                resolved_cmd = alt_cmd

        if presigned:
            with self._lock:
                self._video_cache[(clean_slug, clean_cmd)] = (
                    time.monotonic() + self.video_ttl_sec,
                    presigned,
                )
                if resolved_cmd != clean_cmd:
                    self._video_cache[(clean_slug, resolved_cmd)] = (
                        time.monotonic() + self.video_ttl_sec,
                        presigned,
                    )
        return presigned, False, resolved_cmd

    def _load_evasion_notes(self, slug: str) -> dict[str, dict[str, Any]]:
        if self.db_path == ":memory:" or not Path(self.db_path).exists():
            return {}
        with closing(init_db(self.db_path)) as conn:
            return get_evasion_notes(conn, slug)

    def build_prep_response(
        self, opponent: str, *, limit: int = 10, refresh: bool = False
    ) -> dict[str, Any]:
        names = resolve_character_names(opponent)
        slug = names["okizeme_slug"]
        opp_moves, meta, cached = self.get_opponent_moves(opponent, refresh=refresh)
        evasion_notes = self._load_evasion_notes(slug)

        # Overlay DB user-verified SS/SW notes onto shallow copies without mutating _prep_cache
        if evasion_notes:
            overlaid_moves: list[dict[str, Any]] = []
            for mv in opp_moves:
                wid = str(mv.get("wavu_id") or "").strip()
                ncmd = str(mv.get("norm_command") or normalize_prep_command(mv.get("command"))).strip()
                rcmd = str(mv.get("command") or "").strip()
                note_rec = (
                    evasion_notes.get(wid)
                    or evasion_notes.get(ncmd)
                    or evasion_notes.get(rcmd)
                )
                if note_rec is not None:
                    copy_mv = dict(mv)
                    copy_mv["sidestep_source"] = "verified_user"
                    copy_mv["evasion_tags"] = list(note_rec.get("tags") or [])
                    copy_mv["evasion_note"] = str(note_rec.get("note") or "")
                    copy_mv["sidestep_hint"] = format_user_evasion_hint(
                        copy_mv["evasion_tags"], copy_mv["evasion_note"]
                    )
                    overlaid_moves.append(copy_mv)
                else:
                    overlaid_moves.append(mv)
        else:
            overlaid_moves = opp_moves

        leo_moves = load_moves(self.moves_path)
        prep = build_matchup_prep(
            names["display"],
            overlaid_moves,
            leo_moves,
            limit=limit,
            meta=meta,
        )

        formatted_categories: dict[str, list[dict[str, Any]]] = {}
        counts: dict[str, int] = {}
        category_meta: list[dict[str, Any]] = []
        for key, short_label, title in CATEGORY_SPECS:
            raw_rows = prep["categories"].get(key, [])
            rows = [
                _format_prep_move_row(m, key, slug) for m in raw_rows
            ]
            formatted_categories[key] = rows
            counts[key] = len(rows)
            category_meta.append(
                {
                    "key": key,
                    "label": short_label,
                    "title": title,
                    "count": len(rows),
                }
            )

        stats = prep["video_match_stats"]
        return {
            "ok": True,
            "opponent": prep["opponent"],
            "slug": slug,
            "limit": int(limit),
            "cached": cached,
            "meta": {
                "opponent": prep["opponent"],
                "slug": slug,
                "default_sidestep": str(
                    stats.get("default_sidestep") or get_default_sidestep_label(slug)
                ),
                "total_moves": int(stats.get("total_moves") or 0),
                "matched_count": int(stats.get("matched_count") or 0),
                "match_rate": float(stats.get("match_rate") or 0.0),
                "okizeme_available": bool(stats.get("okizeme_available")),
                "okizeme_error": stats.get("okizeme_error"),
                "okizeme_db_url": str(
                    stats.get("okizeme_character_url")
                    or f"https://okizeme.gg/database/{slug}"
                ),
                "wavu_movelist_url": str(
                    stats.get("wavu_movelist_url")
                    or f"https://wavu.wiki/t/{names['wavu_page']}_movelist"
                ),
            },
            "category_meta": category_meta,
            "categories": formatted_categories,
            "punish_by_window": prep.get("punish_by_window", {}),
            "counts": counts,
            "total_listed": sum(counts.values()),
        }

    def save_evasion_tag(
        self,
        *,
        char_slug: str,
        move_key: str,
        tags: list[str] | tuple[str, ...],
        note: str = "",
    ) -> dict[str, Any]:
        """Persist or delete user-verified SS/SW evasion tags in SQLite and return refreshed hint."""
        raw_slug = str(char_slug or "").strip()
        clean_key = str(move_key or "").strip()
        if not raw_slug:
            raise ValueError("'char_slug' is required.")
        if not clean_key:
            raise ValueError("'move_key' is required.")
        try:
            clean_slug = resolve_character_names(raw_slug)["okizeme_slug"]
        except ValueError:
            clean_slug = raw_slug.lower().replace("_", "-").replace(" ", "-")

        if not isinstance(tags, (list, tuple)):
            raise ValueError("'tags' must be a JSON list of allowed evasion tags.")

        allowed_set = set(ALLOWED_EVASION_TAGS)
        clean_tags: list[str] = []
        for raw_tag in tags:
            tok = str(raw_tag or "").strip().upper()
            if not tok:
                continue
            if tok not in allowed_set:
                raise ValueError(
                    f"Unsupported evasion tag {raw_tag!r}. Allowed: {', '.join(ALLOWED_EVASION_TAGS)}"
                )
            if tok not in clean_tags:
                clean_tags.append(tok)

        clean_note = str(note or "").strip()

        with closing(init_db(self.db_path)) as conn:
            if not clean_tags and not clean_note:
                deleted = delete_evasion_note(conn, clean_slug, clean_key)
                matched_move: dict[str, Any] = {}
                with self._lock:
                    entry = self._prep_cache.get(clean_slug)
                    if entry is not None:
                        for mv in entry[1]:
                            if clean_key in (
                                str(mv.get("wavu_id") or "").strip(),
                                str(mv.get("norm_command") or "").strip(),
                                str(mv.get("command") or "").strip(),
                            ):
                                matched_move = mv
                                break
                auto_ss = infer_sidestep_info(matched_move, clean_slug)
                return {
                    "ok": True,
                    "deleted": deleted,
                    "char_slug": clean_slug,
                    "move_key": clean_key,
                    "tags": [],
                    "note": "",
                    "sidestep_hint": auto_ss["sidestep_hint"],
                    "sidestep_source": auto_ss["sidestep_source"],
                    "evasion_tags": auto_ss["evasion_tags"],
                    "evasion_note": "",
                }

            saved = upsert_evasion_note(conn, clean_slug, clean_key, clean_tags, clean_note)
            hint = format_user_evasion_hint(saved["tags"], saved["note"])
            return {
                "ok": True,
                "deleted": False,
                "char_slug": saved["char_slug"],
                "move_key": saved["move_key"],
                "tags": saved["tags"],
                "note": saved["note"],
                "updated_at": saved["updated_at"],
                "sidestep_hint": hint,
                "sidestep_source": "verified_user",
                "evasion_tags": saved["tags"],
                "evasion_note": saved["note"],
                "record": saved,
            }

    def build_matchups_response(
        self,
        *,
        fight_id: str | None = None,
        char_filter: str | None = "Leo",
        min_games: int = 3,
        top_n: int = 3,
        recent_n: int = 50,
    ) -> dict[str, Any]:
        raw_fid = (fight_id or "").strip() or (self.default_fight_id or "").strip()
        norm_id = normalize_fight_id(raw_fid) if raw_fid else None
        effective_char = char_filter.strip() if char_filter and char_filter.strip() else None

        if self.db_path != ":memory:" and not Path(self.db_path).exists():
            return {
                "ok": True,
                "has_data": False,
                "fight_id": norm_id or "",
                "char_filter": effective_char,
                "db_path": self.db_path,
                "message": (
                    f"DB 파일({self.db_path})이 아직 생성되지 않았습니다. "
                    "상단 입력창에 Tekken Fight ID를 넣고 'Wavu Wank 동기화'를 실행하세요."
                ),
                "summary": None,
            }

        with closing(init_db(self.db_path)) as conn:
            matches = get_online_matches(
                conn,
                fight_id=norm_id,
                p1_char=effective_char,
            )
            stored_fids = [
                row[0]
                for row in conn.execute(
                    "SELECT DISTINCT fight_id FROM online_matches WHERE fight_id IS NOT NULL ORDER BY fight_id"
                ).fetchall()
            ]

        if not matches:
            return {
                "ok": True,
                "has_data": False,
                "fight_id": norm_id or "",
                "char_filter": effective_char,
                "db_path": self.db_path,
                "available_fight_ids": stored_fids,
                "message": (
                    f"DB({self.db_path})에 조회 가능한 매치 기록이 없습니다"
                    + (f" (Fight ID: {norm_id})" if norm_id else "")
                    + ". Wavu Wank 동기화를 먼저 실행해 주세요."
                ),
                "summary": None,
            }

        summary = analyze_matchups(
            matches,
            char_filter=effective_char,
            min_games=min_games,
            top_n=top_n,
            recent_n=recent_n,
        )
        return {
            "ok": True,
            "has_data": True,
            "fight_id": norm_id or (stored_fids[0] if len(stored_fids) == 1 else ""),
            "char_filter": effective_char,
            "db_path": self.db_path,
            "available_fight_ids": stored_fids,
            "summary": summary,
        }

    def sync_wank(
        self,
        fight_id: str,
        *,
        char_filter: str | None = "Leo",
        min_games: int = 3,
        top_n: int = 3,
        recent_n: int = 50,
    ) -> dict[str, Any]:
        history = self.fetch_history_fn(fight_id)
        matches = history.get("matches") or []
        norm_id = history["fight_id"]

        with closing(init_db(self.db_path)) as conn:
            for match in matches:
                upsert_online_match(conn, match)
            stored_all = get_online_matches(conn, fight_id=norm_id)

        effective_char = char_filter.strip() if char_filter and char_filter.strip() else None
        filtered_matches = [
            m
            for m in stored_all
            if not effective_char or str(m.get("p1_char") or "").strip().lower() == effective_char.lower()
        ]
        summary = (
            analyze_matchups(
                filtered_matches,
                char_filter=effective_char,
                min_games=min_games,
                top_n=top_n,
                recent_n=recent_n,
            )
            if filtered_matches
            else None
        )
        self.default_fight_id = norm_id

        return {
            "ok": True,
            "has_data": bool(filtered_matches),
            "fight_id": norm_id,
            "player_name": history.get("player_name", norm_id),
            "platform": history.get("platform", ""),
            "source_url": history.get("source_url", ""),
            "fetched_games": len(matches),
            "total_stored": len(stored_all),
            "ratings": history.get("ratings", []),
            "summary": summary,
        }

    def build_leo_cheatsheet_response(self) -> dict[str, Any]:
        moves = load_moves(self.moves_path)
        meta_path = Path(self.moves_path).with_name("leo_moves_meta.json")
        meta: dict[str, Any] = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                meta = {}

        enriched: list[dict[str, Any]] = []
        for m in moves:
            item = dict(m)
            item["bucket"] = classify_move(m)
            item["bucket_label"] = BUCKET_LABELS_KO.get(item["bucket"], item["bucket"])
            item["remarks"] = _extract_special_remarks(m)
            enriched.append(item)

        standing_punishers = sorted(
            [
                m
                for m in enriched
                if m.get("can_punish") is True and str(m.get("stance", "standing")).lower() == "standing"
            ],
            key=lambda m: (int(m["startup"]), -int(m["on_hit"]), int(m["move_id"])),
        )
        ws_punishers = sorted(
            [
                m
                for m in enriched
                if m.get("can_punish") is True and str(m.get("stance", "")).lower() in ("ws", "crouching")
            ],
            key=lambda m: (int(m["startup"]), -int(m["on_hit"]), int(m["move_id"])),
        )

        return {
            "ok": True,
            "meta": meta,
            "total_moves": len(enriched),
            "standing_punishers": standing_punishers,
            "ws_punishers": ws_punishers,
            "moves": enriched,
        }

    def _load_custom_move_mappings(
        self, character: str = "Leo"
    ) -> dict[int, dict[str, Any]]:
        if self.db_path == ":memory:" or not Path(self.db_path).exists():
            return {}
        with closing(init_db(self.db_path)) as conn:
            return get_custom_move_mappings(conn, character=character)

    def _resolve_opponent_context(
        self,
        opponent_filter: str | None,
        matches_meta: dict[str, str],
    ) -> tuple[str | None, dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
        raw_filter = str(opponent_filter or "").strip()
        if raw_filter and raw_filter.lower() != "all":
            resolved_opp: str | None = raw_filter
        else:
            counts: Counter[str] = Counter(
                str(v).strip() for v in matches_meta.values() if str(v or "").strip()
            )
            resolved_opp = counts.most_common(1)[0][0] if counts else None

        if not resolved_opp:
            return None, {}, {}

        opp_moves_map = build_character_moves_map(resolved_opp)
        opp_custom = self._load_custom_move_mappings(character=resolved_opp)
        return resolved_opp, opp_moves_map, opp_custom

    def _load_replay_dataset(
        self,
        *,
        demo: bool = True,
        moves_map: dict[int, dict[str, Any]],
    ) -> tuple[bool, list[dict[str, Any]], list[dict[str, Any]], list[list[dict[str, Any]]], dict[str, str]]:
        if not demo and self.db_path != ":memory:" and Path(self.db_path).exists():
            with closing(init_db(self.db_path)) as conn:
                raw_cnt = int(
                    conn.execute("SELECT COUNT(*) FROM raw_frames").fetchone()[0]
                )
                turn_cnt = int(
                    conn.execute("SELECT COUNT(*) FROM turn_events").fetchone()[0]
                )
                if raw_cnt > 0 or turn_cnt > 0:
                    matches_meta = {
                        str(row["match_id"]): str(row["p2_char"] or "")
                        for row in conn.execute(
                            "SELECT match_id, p2_char FROM matches"
                        ).fetchall()
                    }
                    raw_frames = [
                        dict(row)
                        for row in conn.execute(
                            "SELECT * FROM raw_frames ORDER BY match_id, game_frame_count, id"
                        ).fetchall()
                    ]
                    events = [
                        dict(row)
                        for row in conn.execute(
                            "SELECT * FROM turn_events ORDER BY match_id, start_frame, turn_id"
                        ).fetchall()
                    ]
                    if not events and raw_frames:
                        frames_by_match: dict[str, list[dict[str, Any]]] = {}
                        for rf in raw_frames:
                            frames_by_match.setdefault(str(rf["match_id"]), []).append(rf)
                        derived: list[dict[str, Any]] = []
                        for mid, m_frames in frames_by_match.items():
                            extracted = extract_turns(m_frames, moves_map)
                            audited_m = audit_reasoning(extracted, moves_map)
                            for turn in audited_m:
                                turn["match_id"] = mid
                                derived.append(turn)
                        events = derived

                    grouped_matches: list[list[dict[str, Any]]] = []
                    by_match: dict[str, list[dict[str, Any]]] = {}
                    for event in events:
                        mid = str(event.get("match_id") or "")
                        if mid not in by_match:
                            by_match[mid] = []
                            grouped_matches.append(by_match[mid])
                        by_match[mid].append(event)
                    return False, raw_frames, events, grouped_matches, matches_meta

        from cli import build_demo_deathmatch_frames

        sim_matches = build_demo_deathmatch_frames()
        all_raw_frames: list[dict[str, Any]] = []
        matches_meta = {}
        with closing(init_db(":memory:")) as conn:
            for match_meta, raw_frames in sim_matches:
                matches_meta[str(match_meta["match_id"])] = str(
                    match_meta.get("p2_char") or ""
                )
                all_raw_frames.extend(raw_frames)
                insert_match(conn, match_meta)
                for frame in deduplicate_and_sort_frames(raw_frames):
                    insert_raw_frame(conn, frame)
                extracted = extract_turns(raw_frames, moves_map)
                audited = audit_reasoning(extracted, moves_map)
                for turn in audited:
                    turn["match_id"] = match_meta["match_id"]
                    insert_turn_event(conn, turn)

            events = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM turn_events ORDER BY match_id, start_frame, turn_id"
                ).fetchall()
            ]

        grouped_matches = []
        by_match = {}
        for event in events:
            mid = str(event["match_id"])
            if mid not in by_match:
                by_match[mid] = []
                grouped_matches.append(by_match[mid])
            by_match[mid].append(event)

        return True, all_raw_frames, events, grouped_matches, matches_meta

    def build_replay_response(
        self,
        *,
        demo: bool = True,
        opponent_filter: str | None = None,
    ) -> dict[str, Any]:
        moves = load_moves(self.moves_path)
        sibling_game_ids = Path(self.moves_path).with_name("leo_game_move_ids.json")
        game_ids_path = sibling_game_ids if sibling_game_ids.is_file() else None
        moves_map = build_moves_map(moves, game_move_ids_path=game_ids_path)
        is_demo, all_raw_frames, events, grouped_matches, matches_meta = (
            self._load_replay_dataset(demo=demo, moves_map=moves_map)
        )
        custom_mappings = self._load_custom_move_mappings(character="Leo")
        resolved_opp, opp_moves_map, opp_custom_mappings = (
            self._resolve_opponent_context(opponent_filter, matches_meta)
        )
        move_usage = analyze_move_usage(
            all_raw_frames,
            events,
            moves_map,
            custom_mappings=custom_mappings,
            opponent_filter=opponent_filter,
            matches_meta=matches_meta,
            opponent_char=resolved_opp,
            opponent_moves=opp_moves_map if opp_moves_map else None,
            opponent_custom_mappings=opp_custom_mappings,
        )

        adv_ev_raw = calculate_advantage_ev(events, moves_map)
        advantage_ev = [
            {
                "bucket": bucket,
                "label": BUCKET_LABELS_KO.get(bucket, bucket),
                **stats,
            }
            for bucket, stats in sorted(
                adv_ev_raw.items(),
                key=lambda kv: (-float(kv[1]["edmg"]), -int(kv[1]["count"])),
            )
        ]

        # Build merged opponent moves map (DB + custom) for missed punish attribution
        combined_opp_map: dict[int, dict[str, Any]] = dict(opp_moves_map)
        for mid, cm in opp_custom_mappings.items():
            if mid not in combined_opp_map:
                combined_opp_map[mid] = {
                    "move_id": mid,
                    "character": resolved_opp or "",
                    "command": cm["command"],
                    "name": cm.get("name") or "",
                }

        events_with_opp = [
            {
                **ev,
                "p2_char": matches_meta.get(str(ev.get("match_id") or ""), resolved_opp or ""),
            }
            for ev in events
        ]
        punish_eval = evaluate_punish_opportunities(
            events_with_opp,
            moves_map,
            opponent_moves_map=combined_opp_map if combined_opp_map else None,
            opponent_char=resolved_opp,
        )
        confirmed_misses = []
        for miss in punish_eval["confirmed_misses"]:
            uid = miss.get("p1_move_id")
            used_cmd = (
                f"{moves_map[uid]['command']} ({miss['used_startup']}F)"
                if uid is not None and uid in moves_map
                else "미입력 (가드/대기)"
            )
            leo_recs = miss.get("recommended_leo_punish") or []
            top_recs = (
                leo_recs[:5]
                if leo_recs and any("(" in str(r) for r in leo_recs)
                else list(reversed(miss["recommended_moves"]))[:5]
            )
            confirmed_misses.append(
                {
                    **miss,
                    "guard_stance_label": "앉아(WS)" if miss.get("guard_stance") == "crouching" else "선자세",
                    "used_move_label": used_cmd,
                    "top_recommendations": top_recs,
                }
            )

        audited = audit_reasoning(events, moves_map)
        verdict_counts = dict(Counter(e.get("reasoning_verdict") for e in audited))
        reasoning_warnings = []
        for entry in audited:
            if entry.get("reasoning_verdict") in (
                "unjustified_risk",
                "autopilot_repeat",
                "string_risk",
            ):
                mid = entry.get("p1_move_id")
                move_label = (
                    f"{moves_map[mid]['command']} ({moves_map[mid]['name']})"
                    if mid is not None and mid in moves_map
                    else "-"
                )
                reasoning_warnings.append(
                    {
                        "match_id": entry.get("match_id"),
                        "start_frame": entry.get("start_frame"),
                        "frame_adv": entry.get("frame_adv"),
                        "move_label": move_label,
                        "reasoning_verdict": entry.get("reasoning_verdict"),
                        "inferred_intent": entry.get("inferred_intent"),
                    }
                )

        adaptation_raw = analyze_adaptation(grouped_matches, moves_map)
        adaptation_rows = [
            {
                "bucket": bucket,
                "label": BUCKET_LABELS_KO.get(bucket, bucket),
                **trend,
            }
            for bucket, trend in adaptation_raw.get("bucket_trends", {}).items()
        ]

        counter_adj = recommend_counter_adjustment(events, moves_map)
        reaction_rates_labeled = [
            {
                "key": k,
                "label": REACTION_LABELS_KO.get(k, k),
                "rate": v,
            }
            for k, v in counter_adj.get("reaction_rates", {}).items()
            if v > 0
        ]
        recommended_counter_moves = [
            {
                "command": m["command"],
                "name": m["name"],
                "startup": m["startup"],
                "hit_level": m["hit_level"],
                "on_block": m["on_block"],
                "on_hit": m["on_hit"],
                "remarks": _extract_special_remarks(m),
            }
            for m in counter_adj.get("recommended_moves", [])
        ]

        banner_message = (
            "현재 데모 데이터 표시 중 — PC판 메모리 로거 연동 시 실전 리플레이 표시 예정"
            if is_demo
            else f"실전 리플레이 DB 분석 표시 중 ({len(grouped_matches)}판 / {self.db_path})"
        )

        return {
            "ok": True,
            "is_demo": is_demo,
            "banner_message": banner_message,
            "overview": {
                "match_count": len(grouped_matches),
                "turn_count": len(events),
                "total_net_damage": sum(int(e.get("net_damage") or 0) for e in events),
                "verdict_counts": verdict_counts,
            },
            "advantage_ev": advantage_ev,
            "punish_analysis": {
                "confirmed_misses": confirmed_misses,
                "borderline_excluded_count": len(punish_eval["borderline_misses"]),
                "pushback_safe_excluded_count": len(punish_eval["pushback_safe"]),
            },
            "reasoning_warnings": reasoning_warnings,
            "adaptation": {
                "early_match_count": adaptation_raw.get("early_match_count", 0),
                "late_match_count": adaptation_raw.get("late_match_count", 0),
                "stagnated_buckets": adaptation_raw.get("stagnated_buckets", []),
                "rows": adaptation_rows,
            },
            "counter_adjustment": {
                "sample_size": counter_adj.get("sample_size", 0),
                "dominant_reaction": counter_adj.get("dominant_reaction"),
                "dominant_rate": counter_adj.get("dominant_rate", 0.0),
                "strategy": counter_adj.get("strategy"),
                "reason": counter_adj.get("reason", ""),
                "reaction_rates": reaction_rates_labeled,
                "recommended_moves": recommended_counter_moves,
            },
            "move_usage": move_usage,
            "opponent_usage": move_usage.get("opponent_usage"),
            "custom_mappings": list(custom_mappings.values()),
            "opponent_custom_mappings": list(opp_custom_mappings.values()),
        }

    def build_replay_demo_response(
        self, *, opponent_filter: str | None = None
    ) -> dict[str, Any]:
        return self.build_replay_response(
            demo=True, opponent_filter=opponent_filter
        )

    def build_move_usage_response(
        self,
        *,
        demo: bool = False,
        opponent_filter: str | None = None,
    ) -> dict[str, Any]:
        moves = load_moves(self.moves_path)
        sibling_game_ids = Path(self.moves_path).with_name("leo_game_move_ids.json")
        game_ids_path = sibling_game_ids if sibling_game_ids.is_file() else None
        moves_map = build_moves_map(moves, game_move_ids_path=game_ids_path)
        is_demo, all_raw_frames, events, _grouped, matches_meta = (
            self._load_replay_dataset(demo=demo, moves_map=moves_map)
        )
        custom_mappings = self._load_custom_move_mappings(character="Leo")
        resolved_opp, opp_moves_map, opp_custom_mappings = (
            self._resolve_opponent_context(opponent_filter, matches_meta)
        )
        move_usage = analyze_move_usage(
            all_raw_frames,
            events,
            moves_map,
            custom_mappings=custom_mappings,
            opponent_filter=opponent_filter,
            matches_meta=matches_meta,
            opponent_char=resolved_opp,
            opponent_moves=opp_moves_map if opp_moves_map else None,
            opponent_custom_mappings=opp_custom_mappings,
        )
        return {
            "ok": True,
            "is_demo": is_demo,
            "opponent_filter": move_usage["opponent_filter"],
            "move_usage": move_usage,
            "opponent_usage": move_usage.get("opponent_usage"),
            "custom_mappings": list(custom_mappings.values()),
            "opponent_custom_mappings": list(opp_custom_mappings.values()),
        }

    def save_custom_move_mapping(
        self,
        *,
        move_id: Any,
        command: str = "",
        name: str = "",
        note: str = "",
        character: str = "Leo",
    ) -> dict[str, Any]:
        if isinstance(move_id, bool):
            raise ValueError("'move_id' must be a positive integer.")
        try:
            mid = int(move_id)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid 'move_id': {move_id!r}") from exc
        if mid <= 0:
            raise ValueError(f"'move_id' must be > 0 (got {mid}).")

        clean_char = str(character or "Leo").strip() or "Leo"
        clean_cmd = str(command or "").strip()
        clean_name = str(name or "").strip()
        clean_note = str(note or "").strip()

        with closing(init_db(self.db_path)) as conn:
            if not clean_cmd:
                deleted = delete_custom_move_mapping(conn, mid, character=clean_char)
                all_maps = list(
                    get_custom_move_mappings(conn, character=clean_char).values()
                )
                return {
                    "ok": True,
                    "deleted": deleted,
                    "character": clean_char,
                    "move_id": mid,
                    "custom_mappings": all_maps,
                }
            saved = upsert_custom_move_mapping(
                conn,
                mid,
                clean_cmd,
                name=clean_name,
                note=clean_note,
                character=clean_char,
            )
            all_maps = list(
                get_custom_move_mappings(conn, character=clean_char).values()
            )
            return {
                "ok": True,
                "deleted": False,
                "character": clean_char,
                "move_id": mid,
                "mapping": saved,
                "custom_mappings": all_maps,
            }


class LocalUIHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying an explicit UIAppState."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[BaseHTTPRequestHandler],
        app_state: UIAppState,
    ) -> None:
        self.app_state = app_state
        super().__init__(server_address, RequestHandlerClass)


class LocalUIRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler for static UI assets and JSON analyzer endpoints."""

    server: LocalUIHTTPServer

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Keep stdout clean for CLI/tests unless explicitly debugging
        return

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        payload: bytes,
        *,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        encoded = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", encoded)

    def _serve_static_file(self, relative_path: str) -> None:
        decoded = urllib.parse.unquote(relative_path)
        for candidate in (relative_path, decoded):
            if "\x00" in candidate or "\\" in candidate:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "Forbidden path"},
                )
                return
            parts = [p for p in candidate.split("/") if p != ""]
            if ".." in parts:
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {"ok": False, "error": "Path traversal blocked"},
                )
                return

        clean_rel = decoded.lstrip("/")
        if not clean_rel:
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})
            return

        static_root = STATIC_DIR.resolve()
        try:
            target = (static_root / clean_rel).resolve()
        except OSError:
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid path"})
            return

        if not target.is_relative_to(static_root):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"ok": False, "error": "Path outside static root"},
            )
            return

        if not target.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "File not found"})
            return

        ext = target.suffix.lower()
        ctype = CONTENT_TYPES.get(ext) or (
            mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        )
        self._send_bytes(
            HTTPStatus.OK,
            ctype,
            target.read_bytes(),
            cache_control="no-cache",
        )

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        state = self.server.app_state

        try:
            if path in ("/", "/index.html"):
                self._serve_static_file("index.html")
                return

            if path.startswith("/static/"):
                self._serve_static_file(path[len("/static/") :])
                return

            if path == "/api/health":
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "db_path": state.db_path,
                        "fight_id": state.default_fight_id or "",
                    },
                )
                return

            if path == "/api/prep":
                opp = (query.get("opp") or ["Heihachi"])[0].strip() or "Heihachi"
                limit = _parse_int_param(query, "limit", 10, minimum=0)
                refresh_raw = ((query.get("refresh") or ["0"])[0] or "").strip().lower()
                refresh = refresh_raw in ("1", "true", "yes")
                self._send_json(
                    HTTPStatus.OK,
                    state.build_prep_response(opp, limit=limit, refresh=refresh),
                )
                return

            if path == "/api/video":
                slug = (query.get("slug") or [""])[0].strip().lower()
                command = (query.get("command") or [""])[0].strip()
                if not slug or not command:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {
                            "ok": False,
                            "error": "Both 'slug' and 'command' query parameters are required.",
                        },
                    )
                    return

                char_url = f"https://okizeme.gg/database/{slug}"
                fallback_url = build_okizeme_move_url(slug, command)
                try:
                    presigned_url, cached, resolved_cmd = state.get_video_presigned_url(
                        slug, command
                    )
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": False,
                            "slug": slug,
                            "command": command,
                            "error": f"{type(exc).__name__}: {exc}",
                            "fallback_url": fallback_url,
                            "character_url": char_url,
                        },
                    )
                    return

                if presigned_url:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "slug": slug,
                            "command": resolved_cmd,
                            "presignedUrl": presigned_url,
                            "cached": cached,
                            "fallback_url": build_okizeme_move_url(slug, resolved_cmd),
                        },
                    )
                else:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": False,
                            "slug": slug,
                            "command": command,
                            "error": "Okizeme.gg did not return a presigned video URL for this command.",
                            "fallback_url": fallback_url,
                            "character_url": char_url,
                        },
                    )
                return

            if path == "/api/matchups":
                fid = (query.get("fight_id") or [None])[0]
                char_val = (query.get("char") or ["Leo"])[0]
                min_games = _parse_int_param(query, "min_games", 3, minimum=1)
                top_n = _parse_int_param(query, "top", 3, minimum=1)
                recent_n = _parse_int_param(query, "recent", 50, minimum=1)
                self._send_json(
                    HTTPStatus.OK,
                    state.build_matchups_response(
                        fight_id=fid,
                        char_filter=char_val,
                        min_games=min_games,
                        top_n=top_n,
                        recent_n=recent_n,
                    ),
                )
                return

            if path == "/api/leo-cheatsheet":
                self._send_json(HTTPStatus.OK, state.build_leo_cheatsheet_response())
                return

            if path == "/api/replay-demo":
                opp = (query.get("opponent") or [None])[0]
                self._send_json(
                    HTTPStatus.OK,
                    state.build_replay_demo_response(opponent_filter=opp),
                )
                return

            if path in ("/api/replay", "/api/replay/analyze"):
                demo_raw = ((query.get("demo") or ["0"])[0] or "").strip().lower()
                demo_flag = demo_raw in ("1", "true", "yes")
                opp = (query.get("opponent") or [None])[0]
                self._send_json(
                    HTTPStatus.OK,
                    state.build_replay_response(
                        demo=demo_flag, opponent_filter=opp
                    ),
                )
                return

            if path == "/api/move-usage":
                demo_raw = ((query.get("demo") or ["0"])[0] or "").strip().lower()
                demo_flag = demo_raw in ("1", "true", "yes")
                opp = (query.get("opponent") or [None])[0]
                self._send_json(
                    HTTPStatus.OK,
                    state.build_move_usage_response(
                        demo=demo_flag, opponent_filter=opp
                    ),
                )
                return

            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": f"Unknown endpoint: {path}"},
            )
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
            )

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path not in ("/api/sync-wank", "/api/evasion-tag", "/api/move-mapping"):
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"ok": False, "error": f"Unknown POST endpoint: {parsed.path}"},
            )
            return

        state = self.server.app_state
        try:
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            payload = json.loads(raw_body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("JSON request body must be an object.")

            if parsed.path == "/api/evasion-tag":
                result = state.save_evasion_tag(
                    char_slug=str(payload.get("char_slug") or ""),
                    move_key=str(payload.get("move_key") or ""),
                    tags=payload.get("tags") if "tags" in payload else [],
                    note=str(payload.get("note") or ""),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            if parsed.path == "/api/move-mapping":
                result = state.save_custom_move_mapping(
                    move_id=payload.get("move_id"),
                    command=str(payload.get("command") or ""),
                    name=str(payload.get("name") or ""),
                    note=str(payload.get("note") or ""),
                    character=str(payload.get("character") or "Leo"),
                )
                self._send_json(HTTPStatus.OK, result)
                return

            fight_id = str(payload.get("fight_id") or "").strip()
            if not fight_id:
                raise ValueError("'fight_id' is required.")

            result = state.sync_wank(
                fight_id,
                char_filter=str(payload.get("char") or "Leo"),
                min_games=int(payload.get("min_games") or 3),
                top_n=int(payload.get("top") or 3),
                recent_n=int(payload.get("recent") or 50),
            )
            self._send_json(HTTPStatus.OK, result)
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
        except json.JSONDecodeError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": f"Invalid JSON body: {exc}"},
            )
        except Exception as exc:  # noqa: BLE001
            self._send_json(
                HTTPStatus.BAD_GATEWAY,
                {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
            )


def create_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: str = DEFAULT_DB_PATH,
    fight_id: str | None = None,
    moves_path: str = str(DEFAULT_MOVES_PATH),
    **state_kwargs: Any,
) -> LocalUIHTTPServer:
    """Create a configured LocalUIHTTPServer bound to host:port (port=0 picks ephemeral port)."""
    state = UIAppState(
        db_path=db_path,
        default_fight_id=fight_id,
        moves_path=moves_path,
        **state_kwargs,
    )
    return LocalUIHTTPServer((host, int(port)), LocalUIRequestHandler, state)


def serve_ui(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: str = DEFAULT_DB_PATH,
    fight_id: str | None = None,
    moves_path: str = str(DEFAULT_MOVES_PATH),
    no_open: bool = False,
) -> int:
    """Start local web GUI server and optionally attempt opening browser until Ctrl+C."""
    server = create_server(
        host=host,
        port=port,
        db_path=db_path,
        fight_id=fight_id,
        moves_path=moves_path,
    )
    bound_host, bound_port = server.server_address[:2]
    url = f"http://{bound_host}:{bound_port}"
    print(f"tekken8_analyzer 로컬 웹 GUI 서버 실행 중: {url}", flush=True)
    print(f"  - DB 경로   : {db_path}", flush=True)
    if fight_id:
        print(f"  - Fight ID  : {fight_id}", flush=True)
    print("  - 종료하려면 Ctrl+C 를 누르세요.", flush=True)

    if not no_open:
        try:
            import webbrowser

            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n로컬 웹 GUI 서버를 종료합니다.", flush=True)
    finally:
        server.shutdown()
        server.server_close()
    return 0
