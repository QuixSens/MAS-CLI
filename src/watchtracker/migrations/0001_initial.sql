-- Unified watch history: canonical schema, version 1.
--
-- Timestamps are integer milliseconds since the Unix epoch (UTC). Positions
-- and durations are REAL seconds of media time.

-- ---------------------------------------------------------------------------
-- Media identity

CREATE TABLE media (
    id               INTEGER PRIMARY KEY,
    -- movie | series | episode | video
    kind             TEXT    NOT NULL CHECK (kind IN ('movie','series','episode','video')),
    -- anime | tv | film | other
    category         TEXT    NOT NULL DEFAULT 'other' CHECK (category IN ('anime','tv','film','other')),
    title            TEXT    NOT NULL,
    title_norm       TEXT    NOT NULL,
    -- where the title came from: app | metadata | filename | media-title | user
    title_source     TEXT    NOT NULL DEFAULT 'filename',
    year             INTEGER,
    parent_id        INTEGER REFERENCES media(id) ON DELETE RESTRICT,
    season_number    INTEGER,
    episode_number   REAL,
    episode_count    INTEGER,
    duration         REAL,
    -- unique, stable identity string, e.g. anilist:21:e5, moviebox:moviebox:123:s1e2
    identity_key     TEXT    NOT NULL UNIQUE,
    provisional      INTEGER NOT NULL DEFAULT 0 CHECK (provisional IN (0,1)),
    confidence       REAL    NOT NULL DEFAULT 1.0,
    provenance       TEXT    NOT NULL,
    merged_into      INTEGER REFERENCES media(id) ON DELETE RESTRICT,
    note             TEXT,
    created_at       INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL
);
CREATE INDEX idx_media_parent  ON media(parent_id);
CREATE INDEX idx_media_norm    ON media(title_norm);
CREATE INDEX idx_media_merged  ON media(merged_into);

CREATE TABLE media_alias (
    media_id    INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    alias       TEXT    NOT NULL,
    alias_norm  TEXT    NOT NULL,
    source      TEXT    NOT NULL,
    PRIMARY KEY (media_id, alias)
);
CREATE INDEX idx_alias_norm ON media_alias(alias_norm);

-- Provider/app identifiers: anilist, mal, moviebox:<provider>, file-fp, ...
CREATE TABLE media_external_id (
    media_id    INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    namespace   TEXT    NOT NULL,
    value       TEXT    NOT NULL,
    source      TEXT    NOT NULL,
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (namespace, value, media_id)
);
CREATE INDEX idx_extid_media ON media_external_id(media_id);
CREATE INDEX idx_extid_lookup ON media_external_id(namespace, value);

-- Where a media item has been played from: a local file (with fingerprint)
-- or a sanitized URL. Never contains signed tokens.
CREATE TABLE media_source (
    id           INTEGER PRIMARY KEY,
    media_id     INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    kind         TEXT    NOT NULL CHECK (kind IN ('file','url','other')),
    locator      TEXT    NOT NULL,
    fingerprint  TEXT,
    file_size    INTEGER,
    replayable   INTEGER NOT NULL DEFAULT 0,
    first_seen   INTEGER NOT NULL,
    last_seen    INTEGER NOT NULL,
    UNIQUE (media_id, kind, locator)
);
CREATE INDEX idx_source_locator ON media_source(kind, locator);
CREATE INDEX idx_source_fp ON media_source(fingerprint);

CREATE TABLE media_tag (
    media_id  INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    tag       TEXT    NOT NULL,
    PRIMARY KEY (media_id, tag)
);

-- ---------------------------------------------------------------------------
-- Player instances and playback sessions (one session = one file played in
-- one mpv instance)

CREATE TABLE player_instance (
    id              TEXT    PRIMARY KEY,
    pid             INTEGER,
    mpv_version     TEXT,
    source_app      TEXT,
    launcher        TEXT,
    spool_file      TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active','closed','crashed')),
    started_at      INTEGER,
    last_event_at   INTEGER,
    ended_at        INTEGER,
    last_seq        INTEGER NOT NULL DEFAULT 0,
    checkpoint_interval REAL
);

CREATE TABLE playback_session (
    id                 TEXT    PRIMARY KEY,
    instance_id        TEXT    NOT NULL REFERENCES player_instance(id),
    media_id           INTEGER REFERENCES media(id) ON DELETE RESTRICT,
    -- the media the session was first attributed to, kept for audit / undo
    original_media_id  INTEGER REFERENCES media(id) ON DELETE SET NULL,
    source_app         TEXT    NOT NULL,
    launcher           TEXT,
    locator_kind       TEXT,
    locator            TEXT,
    raw_title          TEXT,
    identity_json      TEXT,
    started_at         INTEGER NOT NULL,
    first_play_at      INTEGER,
    ended_at           INTEGER,
    start_position     REAL,
    last_position      REAL,
    last_position_at   INTEGER,
    max_natural_position REAL,
    duration           REAL,
    speed              REAL,
    paused             INTEGER NOT NULL DEFAULT 0,
    active_seconds     REAL    NOT NULL DEFAULT 0,
    media_seconds      REAL    NOT NULL DEFAULT 0,
    seek_count         INTEGER NOT NULL DEFAULT 0,
    pause_count        INTEGER NOT NULL DEFAULT 0,
    -- active | ended | crashed | failed
    state              TEXT    NOT NULL DEFAULT 'active' CHECK (state IN ('active','ended','crashed','failed')),
    -- eof | stop | quit | error | redirect | crash | replaced | unknown
    end_reason         TEXT,
    reached_eof        INTEGER NOT NULL DEFAULT 0,
    completed          INTEGER NOT NULL DEFAULT 0,
    completion_basis   TEXT,
    completion_note    TEXT,
    is_rewatch         INTEGER NOT NULL DEFAULT 0,
    cp_count           INTEGER NOT NULL DEFAULT 0,
    cp_latency_sum_ms  REAL    NOT NULL DEFAULT 0,
    cp_latency_max_ms  REAL,
    cp_latency_n       INTEGER NOT NULL DEFAULT 0,
    cp_gap_max_ms      INTEGER,
    last_cp_wall       INTEGER,
    created_at         INTEGER NOT NULL,
    updated_at         INTEGER NOT NULL
);
CREATE INDEX idx_session_media   ON playback_session(media_id, last_position_at);
CREATE INDEX idx_session_started ON playback_session(started_at);
CREATE INDEX idx_session_state   ON playback_session(state);
CREATE INDEX idx_session_instance ON playback_session(instance_id);

-- Natural-playback intervals (media time) per session.
CREATE TABLE session_segment (
    session_id  TEXT    NOT NULL REFERENCES playback_session(id) ON DELETE CASCADE,
    seg_index   INTEGER NOT NULL,
    start_pos   REAL    NOT NULL,
    end_pos     REAL    NOT NULL,
    PRIMARY KEY (session_id, seg_index)
);

-- Discrete events that matter for audits and calculations (not checkpoints).
CREATE TABLE session_event (
    instance_id TEXT    NOT NULL,
    seq         INTEGER NOT NULL,
    session_id  TEXT,
    kind        TEXT    NOT NULL,
    at          INTEGER NOT NULL,
    position    REAL,
    data_json   TEXT,
    PRIMARY KEY (instance_id, seq)
);
CREATE INDEX idx_event_session ON session_event(session_id);

-- One row per completed viewing (rewatches are separate rows).
CREATE TABLE completion (
    id            INTEGER PRIMARY KEY,
    media_id      INTEGER NOT NULL REFERENCES media(id) ON DELETE RESTRICT,
    session_id    TEXT    REFERENCES playback_session(id) ON DELETE SET NULL,
    completed_at  INTEGER NOT NULL,
    basis         TEXT    NOT NULL,
    coverage_ratio REAL,
    source        TEXT    NOT NULL DEFAULT 'tracker',
    UNIQUE (session_id)
);
CREATE INDEX idx_completion_media ON completion(media_id, completed_at);

-- Progress learned from an app's own history (no session behind it). Used for
-- resume only when newer than everything the tracker observed.
CREATE TABLE imported_progress (
    id           INTEGER PRIMARY KEY,
    media_id     INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    source       TEXT    NOT NULL,
    import_key   TEXT    NOT NULL UNIQUE,
    position     REAL,
    duration     REAL,
    completed    INTEGER NOT NULL DEFAULT 0,
    observed_at  INTEGER NOT NULL,
    imported_at  INTEGER NOT NULL
);
CREATE INDEX idx_imported_media ON imported_progress(media_id, observed_at);

-- Derived, rebuildable summary per media item.
CREATE TABLE media_progress (
    media_id            INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
    resume_position     REAL,
    resume_at           INTEGER,
    resume_source       TEXT,
    resume_session_id   TEXT,
    duration            REAL,
    latest_completed    INTEGER NOT NULL DEFAULT 0,
    watched             INTEGER NOT NULL DEFAULT 0,
    completion_count    INTEGER NOT NULL DEFAULT 0,
    first_completed_at  INTEGER,
    last_completed_at   INTEGER,
    coverage_seconds    REAL    NOT NULL DEFAULT 0,
    coverage_json       TEXT,
    total_active_seconds REAL   NOT NULL DEFAULT 0,
    total_media_seconds REAL    NOT NULL DEFAULT 0,
    session_count       INTEGER NOT NULL DEFAULT 0,
    last_watched_at     INTEGER,
    updated_at          INTEGER NOT NULL
);
CREATE INDEX idx_progress_last ON media_progress(last_watched_at);

-- ---------------------------------------------------------------------------
-- Library state

CREATE TABLE watchlist (
    id         INTEGER PRIMARY KEY,
    media_id   INTEGER REFERENCES media(id) ON DELETE SET NULL,
    title      TEXT    NOT NULL,
    note       TEXT,
    added_at   INTEGER NOT NULL,
    removed_at INTEGER
);

-- Ambiguities and other things that need a human decision.
CREATE TABLE pending_reconciliation (
    id          INTEGER PRIMARY KEY,
    kind        TEXT    NOT NULL,
    media_id    INTEGER REFERENCES media(id) ON DELETE CASCADE,
    session_id  TEXT,
    detail      TEXT    NOT NULL,
    created_at  INTEGER NOT NULL,
    resolved_at INTEGER
);

-- ---------------------------------------------------------------------------
-- Ingestion bookkeeping

CREATE TABLE spool_file (
    name         TEXT    PRIMARY KEY,
    instance_id  TEXT,
    offset       INTEGER NOT NULL DEFAULT 0,
    size_seen    INTEGER NOT NULL DEFAULT 0,
    status       TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open','done','archived')),
    first_seen   INTEGER NOT NULL,
    updated_at   INTEGER NOT NULL
);

CREATE TABLE ingest_error (
    id         INTEGER PRIMARY KEY,
    spool_name TEXT    NOT NULL,
    offset     INTEGER NOT NULL,
    error      TEXT    NOT NULL,
    line       TEXT,
    created_at INTEGER NOT NULL,
    UNIQUE (spool_name, offset)
);

CREATE TABLE file_fingerprint (
    path        TEXT    NOT NULL,
    size        INTEGER NOT NULL,
    mtime_ns    INTEGER NOT NULL,
    fingerprint TEXT    NOT NULL,
    computed_at INTEGER NOT NULL,
    PRIMARY KEY (path, size, mtime_ns)
);

CREATE TABLE app_sync_log (
    id         INTEGER PRIMARY KEY,
    app        TEXT    NOT NULL,
    direction  TEXT    NOT NULL,
    item_key   TEXT    NOT NULL,
    detail     TEXT,
    at         INTEGER NOT NULL
);

CREATE TABLE kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);
