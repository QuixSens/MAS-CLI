-- One canonical record per film or show ("work") across every source (schema v3).
--
-- A media row is what one source knows: a local file's parsed name
-- (local:...), a MovieBox or 4KHDHub subject (moviebox:<provider>:<subject>),
-- an AniList id. The same film watched from a file, MovieBox and 4KHDHub is
-- three such rows, each with its own sessions and resume point - that stays,
-- because it is what plays each copy again. `work` is the film itself: every
-- show-level row (a movie, or a series with its episodes) points at exactly
-- one work, and lists, status and the film page are per work.
--
-- Rows are linked by watchtracker.works (IMDb / TMDb ids when known,
-- otherwise the conservative title / year / duration rules), never by
-- rewriting sessions, so nothing recorded is moved and a wrong link is undone
-- by pointing one row at a new work. Existing rows get their work the first
-- time the tracker or the website opens the database after this migration.

CREATE TABLE work (
    id            INTEGER PRIMARY KEY,
    kind          TEXT    NOT NULL CHECK (kind IN ('movie','series')),
    title         TEXT    NOT NULL,
    -- works.work_title(title): case, accents, punctuation, "The", language tags ignored
    title_key     TEXT    NOT NULL,
    year          INTEGER,
    imdb_id       TEXT,
    tmdb_id       INTEGER,
    wikidata_id   TEXT,
    -- how the members were linked: single | title | external-id | user
    basis         TEXT    NOT NULL DEFAULT 'single',
    -- 1 = a person decided this grouping: never regrouped automatically
    locked        INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0,1)),
    -- external id lookup: when it last ran and what it concluded (matched | ambiguous | none | error)
    identified_at INTEGER,
    identify_note TEXT,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL
);
CREATE INDEX idx_work_key  ON work(kind, title_key);
CREATE INDEX idx_work_imdb ON work(imdb_id) WHERE imdb_id IS NOT NULL;

ALTER TABLE media ADD COLUMN work_id INTEGER REFERENCES work(id) ON DELETE SET NULL;
CREATE INDEX idx_media_work ON media(work_id);
