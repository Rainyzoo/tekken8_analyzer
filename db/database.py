"""SQLite3 database initialization and helper utilities for tekken8_analyzer."""

from __future__ import annotations

import sqlite3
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


def init_db(db_path: str | Path) -> sqlite3.Connection:
    """Initialize the SQLite3 database schema and return an active connection."""
    conn = get_connection(db_path)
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
            p1_action_type,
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
            :p1_action_type,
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
            "p1_action_type": event.get("p1_action_type"),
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
