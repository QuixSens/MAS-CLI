-- Why a viewing session ended, as the player knows it (playback completion semantics, 2026-11).
--
--   natural   the file played out to its end
--   next      the viewer pressed the player's "next episode" control (the playhead was sent to the end)
--   seek_end  the viewer dragged or jumped to the end and let it finish
--   closed    the player was closed, or playback was stopped, part-way
--   error     the player reported a playback error
--   crash     the player disappeared without saying goodbye (found by the ingester afterwards)
--
-- NULL for every session recorded before this migration: the cause was not captured then, and it is not guessed
-- now. Completion is still decided by how much was actually played (coverage), exactly as before; the cause is
-- the explanation shown to the viewer and the input for rules that need to tell "skipped" from "finished".
ALTER TABLE playback_session ADD COLUMN end_cause TEXT
    CHECK (end_cause IS NULL OR end_cause IN ('natural','next','seek_end','closed','error','crash'));
