-- Players can be reached and stopped (player_ctl): who started them, and the pipe they answer on.
ALTER TABLE player_instance ADD COLUMN owner TEXT;
ALTER TABLE player_instance ADD COLUMN ipc_path TEXT;
CREATE INDEX idx_instance_status ON player_instance(status);

-- Which release of a film / episode was played, so that Continue Watching and History open the same one again
-- (watchtracker.choices). One row per film / episode of one source's copy, under the tracker's own identity key,
-- never a title, a URL or a list position. basis: 'chosen' = picked by the viewer, 'auto' = picked for them,
-- 'fallback' = played because another would not open. Only another choice replaces a choice.
CREATE TABLE release_choice (
    identity_key TEXT    PRIMARY KEY,
    title_key    TEXT    NOT NULL,
    provider     TEXT    NOT NULL,
    subject      TEXT    NOT NULL,
    season       INTEGER NOT NULL DEFAULT 0,
    episode      INTEGER NOT NULL DEFAULT 0,
    filename     TEXT    NOT NULL,
    quality      TEXT,
    resolution   INTEGER,
    tier         TEXT,
    codec        TEXT,
    language     TEXT,
    size_bytes   INTEGER,
    basis        TEXT    NOT NULL CHECK (basis IN ('chosen','auto','fallback')),
    played_at    INTEGER NOT NULL
);
CREATE INDEX idx_choice_title ON release_choice(title_key, played_at);
