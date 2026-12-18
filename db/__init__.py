"""SQLite database initialization and CRUD helpers."""

from db.database import (
    ALLOWED_EVASION_TAGS,
    SCHEMA_PATH,
    delete_custom_move_mapping,
    delete_evasion_note,
    get_connection,
    get_custom_move_mappings,
    get_evasion_notes,
    get_online_matches,
    init_db,
    insert_match,
    insert_raw_frame,
    insert_turn_event,
    list_custom_move_mappings,
    upsert_custom_move_mapping,
    upsert_evasion_note,
    upsert_online_match,
)

__all__ = [
    "ALLOWED_EVASION_TAGS",
    "SCHEMA_PATH",
    "delete_custom_move_mapping",
    "delete_evasion_note",
    "get_connection",
    "get_custom_move_mappings",
    "get_evasion_notes",
    "get_online_matches",
    "init_db",
    "insert_match",
    "insert_raw_frame",
    "insert_turn_event",
    "list_custom_move_mappings",
    "upsert_custom_move_mapping",
    "upsert_evasion_note",
    "upsert_online_match",
]
