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
    p1_action_type TEXT CHECK (p1_action_type IN ('attack', 'sidestep', 'guard')),
    p1_step_dir TEXT CHECK (p1_step_dir IN ('cw', 'ccw', 'none')),
    opp_step_dir TEXT CHECK (opp_step_dir IN ('cw', 'ccw', 'none')),
    outcome TEXT CHECK (outcome IN ('hit', 'counter', 'blocked_plus', 'blocked_safe', 'punished', 'whiffed', 'none')),
    net_damage INTEGER,
    opp_last_block_adv INTEGER,
    inferred_intent TEXT,
    reasoning_verdict TEXT
);

CREATE INDEX IF NOT EXISTS idx_raw_frames_match ON raw_frames(match_id);
CREATE INDEX IF NOT EXISTS idx_turn_events_match ON turn_events(match_id);
