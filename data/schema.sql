PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS matches (
    match_id TEXT PRIMARY KEY,
    played_at TEXT,
    p1_char TEXT,
    p2_char TEXT,
    match_type TEXT CHECK (match_type IN ('ranked', 'quick', 'deathmatch')),
    version_tag TEXT
);

CREATE TABLE IF NOT EXISTS raw_frames (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    game_frame_count INTEGER NOT NULL,
    p1_move_id INTEGER,
    p2_move_id INTEGER,
    p1_rem_recovery INTEGER,
    p2_rem_recovery INTEGER,
    p1_state_flags INTEGER,
    p2_state_flags INTEGER,
    p1_hp INTEGER,
    p2_hp INTEGER,
    distance REAL,
    UNIQUE(match_id, game_frame_count)
);

CREATE TABLE IF NOT EXISTS turn_events (
    turn_id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    start_frame INTEGER,
    frame_adv INTEGER,
    distance REAL,
    p1_move_id INTEGER,
    p2_move_id INTEGER,
    p1_action_type TEXT CHECK (p1_action_type IN ('attack', 'sidestep', 'guard')),
    guard_stance TEXT DEFAULT 'standing' CHECK (guard_stance IN ('standing', 'crouching')),
    action_context TEXT DEFAULT 'neutral' CHECK (action_context IN ('neutral', 'string_extension', 'stance_followup')),
    opp_recover_crouching INTEGER DEFAULT 0,
    p1_step_dir TEXT CHECK (p1_step_dir IN ('cw', 'ccw', 'none')),
    opp_step_dir TEXT CHECK (opp_step_dir IN ('cw', 'ccw', 'none')),
    outcome TEXT CHECK (outcome IN ('hit', 'counter', 'blocked_plus', 'blocked_safe', 'punished', 'whiffed', 'none')),
    net_damage INTEGER,
    opp_last_block_adv INTEGER,
    inferred_intent TEXT,
    reasoning_verdict TEXT
);

CREATE TABLE IF NOT EXISTS online_matches (
    battle_id TEXT PRIMARY KEY,
    fight_id TEXT NOT NULL,
    played_at TEXT NOT NULL,
    p1_char TEXT NOT NULL,
    p2_char TEXT NOT NULL,
    p2_fight_id TEXT,
    p2_name TEXT,
    p1_rounds INTEGER NOT NULL,
    p2_rounds INTEGER NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('win', 'loss', 'draw')),
    p1_rating_before REAL,
    p1_rating_delta REAL,
    p2_rating_before REAL,
    source TEXT DEFAULT 'wavu_wank'
);

CREATE INDEX IF NOT EXISTS idx_raw_frames_match ON raw_frames(match_id);
CREATE INDEX IF NOT EXISTS idx_turn_events_match ON turn_events(match_id);
CREATE INDEX IF NOT EXISTS idx_online_matches_fight_played ON online_matches(fight_id, played_at);

CREATE TABLE IF NOT EXISTS move_evasion_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    char_slug TEXT NOT NULL,
    move_key TEXT NOT NULL,
    tags_json TEXT NOT NULL,
    note TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(char_slug, move_key)
);

CREATE INDEX IF NOT EXISTS idx_evasion_notes_char
    ON move_evasion_notes(char_slug);

CREATE TABLE IF NOT EXISTS custom_move_mappings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    character TEXT NOT NULL DEFAULT 'Leo',
    move_id INTEGER NOT NULL,
    command TEXT NOT NULL,
    name TEXT DEFAULT '',
    note TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(character, move_id)
);

CREATE INDEX IF NOT EXISTS idx_custom_move_mappings_char
    ON custom_move_mappings(character);
