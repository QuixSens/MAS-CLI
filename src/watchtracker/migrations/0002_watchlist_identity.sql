-- Watchlist entries for titles the tracker has not seen yet (Phase 3).
--
-- An entry could only point at a known media row (media_id) or carry free
-- text. A title found in MovieBox or AniList that was never played has no
-- media row, so the entry now also records the identity the tracker *will*
-- give it (the same key as identity.resolve_*: moviebox:<provider>:<subject>,
-- anilist:<id>) plus display metadata taken from the provider by the server.
-- Once that title is played, the entry resolves to its media row by key.
--
-- Existing rows are not touched: the new columns are NULL for them, and they
-- keep working exactly as before (media_id or title).

ALTER TABLE watchlist ADD COLUMN identity_key TEXT;
ALTER TABLE watchlist ADD COLUMN kind TEXT;
ALTER TABLE watchlist ADD COLUMN year INTEGER;
ALTER TABLE watchlist ADD COLUMN found_in TEXT;
ALTER TABLE watchlist ADD COLUMN artwork_url TEXT;

CREATE INDEX idx_watchlist_identity ON watchlist(identity_key) WHERE identity_key IS NOT NULL;
