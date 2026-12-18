"""SQLite3 database initialization and helper utilities for tekken8_analyzer."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "data" / "schema.sql"


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open a SQLite3 connection with row factory and foreign key enforcement."""
    db_path_str = str(db_path)
    if db_path_str != ":memory:" and not db_path_str.startswith("file:"):
        Path(db_path_str).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path_str)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _migrate_existing_schema(conn: sqlite3.Connection) -> None:
    """Safely migrate legacy SQLite databases in-place without data loss."""
    tables = {
        str(r["name"])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }

    if "custom_move_mappings" in tables:
        cols = [
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(custom_move_mappings)").fetchall()
        ]
        if "character" not in cols:
            conn.executescript(
                """
                ALTER TABLE custom_move_mappings RENAME TO _custom_move_mappings_legacy;
                CREATE TABLE custom_move_mappings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    character TEXT NOT NULL DEFAULT 'Leo',
                    move_id INTEGER NOT NULL,
                    command TEXT NOT NULL,
                    name TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    updated_at TEXT NOT NULL,
                    UNIQUE(character, move_id)
                );
                INSERT INTO custom_move_mappings (character, move_id, command, name, note, updated_at)
                SELECT 'Leo', move_id, command, COALESCE(name, ''), COALESCE(note, ''), updated_at
                FROM _custom_move_mappings_legacy;
                DROP TABLE _custom_move_mappings_legacy;
                """
            )

    if "turn_events" in tables:
        turn_cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(turn_events)").fetchall()
        }
        if "p2_move_id" not in turn_cols:
            conn.execute("ALTER TABLE turn_events ADD COLUMN p2_move_id INTEGER")


def init_db(db_path: str | Path) -> sqlite3.Connection:
    """Initialize the SQLite3 database schema (auto-migrating legacy tables) and return an active connection."""
    conn = get_connection(db_path)
    _migrate_existing_schema(conn)
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(schema_sql)
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.commit()
    return conn


def insert_match(conn: sqlite3.Connection, match: dict[str, Any]) -> None:
    """Insert a match record into the matches table."""
    conn.execute(
        """
        INSERT INTO matches (match_id, played_at, p1_char, p2_char, match_type, version_tag)
        VALUES (:match_id, :played_at, :p1_char, :p2_char, :match_type, :version_tag)
        """,
        {
            "match_id": match["match_id"],
            "played_at": match.get("played_at"),
            "p1_char": match.get("p1_char"),
            "p2_char": match.get("p2_char"),
            "match_type": match.get("match_type"),
            "version_tag": match.get("version_tag"),
        },
    )
    conn.commit()


def insert_raw_frame(conn: sqlite3.Connection, frame: dict[str, Any]) -> int:
    """Insert a raw frame record and return its inserted row id."""
    cursor = conn.execute(
        """
        INSERT INTO raw_frames (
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
        {
            "match_id": frame["match_id"],
            "game_frame_count": frame["game_frame_count"],
            "p1_move_id": frame.get("p1_move_id"),
            "p2_move_id": frame.get("p2_move_id"),
            "p1_rem_recovery": frame.get("p1_rem_recovery"),
            "p2_rem_recovery": frame.get("p2_rem_recovery"),
            "p1_state_flags": frame.get("p1_state_flags"),
            "p2_state_flags": frame.get("p2_state_flags"),
            "p1_hp": frame.get("p1_hp"),
            "p2_hp": frame.get("p2_hp"),
            "distance": frame.get("distance"),
        },
    )
    conn.commit()
    return int(cursor.lastrowid)


def insert_turn_event(conn: sqlite3.Connection, event: dict[str, Any]) -> int:
    """Insert a turn event record and return its inserted turn_id."""
    cursor = conn.execute(
        """
        INSERT INTO turn_events (
            match_id,
            start_frame,
            frame_adv,
            distance,
            p1_move_id,
            p2_move_id,
            p1_action_type,
            guard_stance,
            action_context,
            opp_recover_crouching,
            p1_step_dir,
            opp_step_dir,
            outcome,
            net_damage,
            opp_last_block_adv,
            inferred_intent,
            reasoning_verdict
        )
        VALUES (
            :match_id,
            :start_frame,
            :frame_adv,
            :distance,
            :p1_move_id,
            :p2_move_id,
            :p1_action_type,
            :guard_stance,
            :action_context,
            :opp_recover_crouching,
            :p1_step_dir,
            :opp_step_dir,
            :outcome,
            :net_damage,
            :opp_last_block_adv,
            :inferred_intent,
            :reasoning_verdict
        )
        """,
        {
            "match_id": event["match_id"],
            "start_frame": event.get("start_frame"),
            "frame_adv": event.get("frame_adv"),
            "distance": event.get("distance"),
            "p1_move_id": event.get("p1_move_id"),
            "p2_move_id": event.get("p2_move_id"),
            "p1_action_type": event.get("p1_action_type"),
            "guard_stance": event.get("guard_stance", "standing"),
            "action_context": event.get("action_context", "neutral"),
            "opp_recover_crouching": int(bool(event.get("opp_recover_crouching", False))),
            "p1_step_dir": event.get("p1_step_dir", "none"),
            "opp_step_dir": event.get("opp_step_dir", "none"),
            "outcome": event.get("outcome", "none"),
            "net_damage": event.get("net_damage", 0),
            "opp_last_block_adv": event.get("opp_last_block_adv"),
            "inferred_intent": event.get("inferred_intent"),
            "reasoning_verdict": event.get("reasoning_verdict"),
        },
    )
    conn.commit()
    return int(cursor.lastrowid)


def upsert_online_match(conn: sqlite3.Connection, match: dict[str, Any]) -> None:
    """Insert or update an online match record keyed by battle_id."""
    conn.execute(
        """
        INSERT INTO online_matches (
            battle_id,
            fight_id,
            played_at,
            p1_char,
            p2_char,
            p2_fight_id,
            p2_name,
            p1_rounds,
            p2_rounds,
            result,
            p1_rating_before,
            p1_rating_delta,
            p2_rating_before,
            source
        )
        VALUES (
            :battle_id,
            :fight_id,
            :played_at,
            :p1_char,
            :p2_char,
            :p2_fight_id,
            :p2_name,
            :p1_rounds,
            :p2_rounds,
            :result,
            :p1_rating_before,
            :p1_rating_delta,
            :p2_rating_before,
            :source
        )
        ON CONFLICT(battle_id) DO UPDATE SET
            fight_id = excluded.fight_id,
            played_at = excluded.played_at,
            p1_char = excluded.p1_char,
            p2_char = excluded.p2_char,
            p2_fight_id = excluded.p2_fight_id,
            p2_name = excluded.p2_name,
            p1_rounds = excluded.p1_rounds,
            p2_rounds = excluded.p2_rounds,
            result = excluded.result,
            p1_rating_before = excluded.p1_rating_before,
            p1_rating_delta = excluded.p1_rating_delta,
            p2_rating_before = excluded.p2_rating_before,
            source = excluded.source
        """,
        {
            "battle_id": match["battle_id"],
            "fight_id": match["fight_id"],
            "played_at": match["played_at"],
            "p1_char": match["p1_char"],
            "p2_char": match["p2_char"],
            "p2_fight_id": match.get("p2_fight_id"),
            "p2_name": match.get("p2_name"),
            "p1_rounds": int(match["p1_rounds"]),
            "p2_rounds": int(match["p2_rounds"]),
            "result": match["result"],
            "p1_rating_before": match.get("p1_rating_before"),
            "p1_rating_delta": match.get("p1_rating_delta"),
            "p2_rating_before": match.get("p2_rating_before"),
            "source": match.get("source", "wavu_wank"),
        },
    )
    conn.commit()


def get_online_matches(
    conn: sqlite3.Connection,
    fight_id: str | None = None,
    p1_char: str | None = None,
) -> list[dict[str, Any]]:
    """Query stored online matches ordered chronologically."""
    clauses: list[str] = []
    params: list[Any] = []

    if fight_id is not None:
        clauses.append("fight_id = ?")
        params.append(fight_id)
    if p1_char is not None:
        clauses.append("LOWER(p1_char) = LOWER(?)")
        params.append(p1_char)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM online_matches {where_sql} ORDER BY played_at ASC, battle_id ASC",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


ALLOWED_EVASION_TAGS: tuple[str, ...] = (
    "SSR",
    "SWR",
    "SSL",
    "SWL",
    "BOTH_SS",
    "TRACKS_BOTH",
)


def _normalize_evasion_tags(tags: list[str] | tuple[str, ...] | None) -> list[str]:
    cleaned: list[str] = []
    allowed_set = set(ALLOWED_EVASION_TAGS)
    for raw in tags or []:
        tok = str(raw or "").strip().upper()
        if not tok:
            continue
        if tok not in allowed_set:
            raise ValueError(
                f"Invalid evasion tag {raw!r}. Allowed: {', '.join(ALLOWED_EVASION_TAGS)}"
            )
        if tok not in cleaned:
            cleaned.append(tok)
    return cleaned


def get_evasion_notes(
    conn: sqlite3.Connection, char_slug: str
) -> dict[str, dict[str, Any]]:
    """Return user-verified SS/SW evasion notes for char_slug keyed by move_key."""
    slug = str(char_slug or "").strip().lower()
    if not slug:
        return {}
    rows = conn.execute(
        """
        SELECT id, char_slug, move_key, tags_json, note, updated_at
        FROM move_evasion_notes
        WHERE char_slug = ?
        ORDER BY move_key ASC
        """,
        (slug,),
    ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        try:
            tags_raw = json.loads(row["tags_json"] or "[]")
            tags = [str(t) for t in tags_raw] if isinstance(tags_raw, list) else []
        except json.JSONDecodeError:
            tags = []
        key = str(row["move_key"])
        result[key] = {
            "id": int(row["id"]),
            "char_slug": str(row["char_slug"]),
            "move_key": key,
            "tags": tags,
            "note": str(row["note"] or ""),
            "updated_at": str(row["updated_at"]),
        }
    return result


def upsert_evasion_note(
    conn: sqlite3.Connection,
    char_slug: str,
    move_key: str,
    tags: list[str] | tuple[str, ...] | None,
    note: str = "",
) -> dict[str, Any]:
    """Insert or update a user-verified SS/SW evasion note by (char_slug, move_key)."""
    slug = str(char_slug or "").strip().lower()
    key = str(move_key or "").strip()
    if not slug:
        raise ValueError("'char_slug' must not be empty.")
    if not key:
        raise ValueError("'move_key' must not be empty.")

    clean_tags = _normalize_evasion_tags(tags)
    clean_note = str(note or "").strip()
    tags_json = json.dumps(clean_tags, ensure_ascii=False)
    updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    conn.execute(
        """
        INSERT INTO move_evasion_notes (char_slug, move_key, tags_json, note, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(char_slug, move_key) DO UPDATE SET
            tags_json = excluded.tags_json,
            note = excluded.note,
            updated_at = excluded.updated_at
        """,
        (slug, key, tags_json, clean_note, updated_at),
    )
    conn.commit()
    row = conn.execute(
        """
        SELECT id, char_slug, move_key, tags_json, note, updated_at
        FROM move_evasion_notes
        WHERE char_slug = ? AND move_key = ?
        """,
        (slug, key),
    ).fetchone()
    return {
        "id": int(row["id"]),
        "char_slug": str(row["char_slug"]),
        "move_key": str(row["move_key"]),
        "tags": clean_tags,
        "note": clean_note,
        "updated_at": str(row["updated_at"]),
    }


def delete_evasion_note(
    conn: sqlite3.Connection, char_slug: str, move_key: str
) -> bool:
    """Delete a user-verified SS/SW evasion note and return True if a row was removed."""
    slug = str(char_slug or "").strip().lower()
    key = str(move_key or "").strip()
    if not slug or not key:
        return False
    cur = conn.execute(
        "DELETE FROM move_evasion_notes WHERE char_slug = ? AND move_key = ?",
        (slug, key),
    )
    conn.commit()
    return cur.rowcount > 0


def _validate_custom_move_id(move_id: Any) -> int:
    if isinstance(move_id, bool):
        raise ValueError("'move_id' must be a positive integer (not bool).")
    try:
        mid = int(move_id)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid 'move_id': {move_id!r}") from exc
    if mid <= 0:
        raise ValueError(f"'move_id' must be > 0 (got {mid}).")
    return mid


def _normalize_character_name(character: str | None) -> str:
    clean = str(character or "Leo").strip()
    return clean if clean else "Leo"


def get_custom_move_mappings(
    conn: sqlite3.Connection,
    character: str = "Leo",
) -> dict[int, dict[str, Any]]:
    """Return user-defined move_id mappings for a character keyed by integer move_id."""
    char_name = _normalize_character_name(character)
    rows = conn.execute(
        """
        SELECT character, move_id, command, name, note, updated_at
        FROM custom_move_mappings
        WHERE LOWER(character) = LOWER(?)
        ORDER BY move_id ASC
        """,
        (char_name,),
    ).fetchall()
    result: dict[int, dict[str, Any]] = {}
    for row in rows:
        mid = int(row["move_id"])
        result[mid] = {
            "character": str(row["character"] or char_name),
            "move_id": mid,
            "command": str(row["command"]),
            "name": str(row["name"] or ""),
            "note": str(row["note"] or ""),
            "updated_at": str(row["updated_at"]),
        }
    return result


def list_custom_move_mappings(
    conn: sqlite3.Connection,
    character: str | None = None,
) -> list[dict[str, Any]]:
    """Return user-defined move_id mappings as a list, optionally filtered by character."""
    if character is not None and str(character).strip():
        char_name = _normalize_character_name(character)
        rows = conn.execute(
            """
            SELECT character, move_id, command, name, note, updated_at
            FROM custom_move_mappings
            WHERE LOWER(character) = LOWER(?)
            ORDER BY character ASC, move_id ASC
            """,
            (char_name,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT character, move_id, command, name, note, updated_at
            FROM custom_move_mappings
            ORDER BY character ASC, move_id ASC
            """
        ).fetchall()
    return [
        {
            "character": str(row["character"] or "Leo"),
            "move_id": int(row["move_id"]),
            "command": str(row["command"]),
            "name": str(row["name"] or ""),
            "note": str(row["note"] or ""),
            "updated_at": str(row["updated_at"]),
        }
        for row in rows
    ]


def upsert_custom_move_mapping(
    conn: sqlite3.Connection,
    move_id: int,
    command: str,
    name: str = "",
    note: str = "",
    character: str = "Leo",
) -> dict[str, Any]:
    """Insert or update a character-scoped user-defined move_id mapping."""
    mid = _validate_custom_move_id(move_id)
    char_name = _normalize_character_name(character)
    clean_command = str(command or "").strip()
    if not clean_command:
        raise ValueError("'command' must not be empty.")
    clean_name = str(name or "").strip()
    clean_note = str(note or "").strip()
    updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # Normalize existing casing if a row with different character case exists
    existing = conn.execute(
        """
        SELECT character
        FROM custom_move_mappings
        WHERE LOWER(character) = LOWER(?) AND move_id = ?
        """,
        (char_name, mid),
    ).fetchone()
    if existing is not None:
        conn.execute(
            """
            UPDATE custom_move_mappings
            SET character = ?, command = ?, name = ?, note = ?, updated_at = ?
            WHERE LOWER(character) = LOWER(?) AND move_id = ?
            """,
            (char_name, clean_command, clean_name, clean_note, updated_at, char_name, mid),
        )
    else:
        conn.execute(
            """
            INSERT INTO custom_move_mappings (character, move_id, command, name, note, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(character, move_id) DO UPDATE SET
                command = excluded.command,
                name = excluded.name,
                note = excluded.note,
                updated_at = excluded.updated_at
            """,
            (char_name, mid, clean_command, clean_name, clean_note, updated_at),
        )
    conn.commit()
    row = conn.execute(
        """
        SELECT character, move_id, command, name, note, updated_at
        FROM custom_move_mappings
        WHERE LOWER(character) = LOWER(?) AND move_id = ?
        """,
        (char_name, mid),
    ).fetchone()
    return {
        "character": str(row["character"]),
        "move_id": int(row["move_id"]),
        "command": str(row["command"]),
        "name": str(row["name"] or ""),
        "note": str(row["note"] or ""),
        "updated_at": str(row["updated_at"]),
    }


def delete_custom_move_mapping(
    conn: sqlite3.Connection,
    move_id: int,
    character: str = "Leo",
) -> bool:
    """Delete a character-scoped user-defined move_id mapping and return True if removed."""
    if isinstance(move_id, bool):
        return False
    try:
        mid = int(move_id)
    except (TypeError, ValueError):
        return False
    if mid <= 0:
        return False
    char_name = _normalize_character_name(character)
    cur = conn.execute(
        "DELETE FROM custom_move_mappings WHERE LOWER(character) = LOWER(?) AND move_id = ?",
        (char_name, mid),
    )
    conn.commit()
    return cur.rowcount > 0
