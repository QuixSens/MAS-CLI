"""Why a session ended (migration 0004_end_cause): stored from the player's report, NULL for history that predates it,
and never a reason to change what counts as watched (completion is still decided by how much was actually played)."""

import unittest

from tests.helpers import TrackerEnv
from tests.unit.test_ingest import Spool, dead
from watchtracker import db as dbmod
from watchtracker.ingest import Ingestor


class EndCauseTest(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("end-cause")
        self.env.ingestor = Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=dead, crash_grace_ms=0)

    def tearDown(self):
        self.env.conn.close()

    def session(self, cause, *, upto, dur=1400.0, reason="eof", name="Alpha", episode=1):
        sp = Spool(self.env, src="anime-sh", launcher="anime-sh")
        s = sp.session(f"http://127.0.0.1:1/{name}-{episode}.m3u8", dur=dur,
                       ident={"src": "anime-sh", "anilist": 777, "episode": episode, "title": name})
        sp.play(s, 0, upto, dur=dur)
        sp.emit("end", sid=s, reason=reason, pos=dur if reason == "eof" else upto, dur=dur, loaded=True, cause=cause)
        sp.bye()
        self.env.ingest()

    def row(self, episode):
        return self.env.one("SELECT s.end_cause, s.completed, s.end_reason FROM playback_session s JOIN media m ON m.id=s.media_id"
                            " WHERE m.identity_key=?", (f"anilist:777:e{episode}",))

    def test_schema_is_v4_with_a_nullable_cause(self):
        self.assertEqual(dbmod.schema_version(self.env.conn), 5)
        cols = {r[1]: r for r in self.env.conn.execute("PRAGMA table_info(playback_session)")}
        self.assertIn("end_cause", cols)
        self.assertEqual(cols["end_cause"][3], 0)           # nullable: old rows stay as they are

    def test_each_cause_is_stored(self):
        self.session("natural", upto=1400.0, episode=1)
        self.session("closed", upto=300.0, reason="quit", episode=2)
        self.session("next", upto=120.0, episode=3)
        self.session("seek_end", upto=60.0, episode=4)
        self.session("error", upto=30.0, reason="error", episode=5)
        got = {e: self.row(e)[0] for e in range(1, 6)}
        self.assertEqual(got, {1: "natural", 2: "closed", 3: "next", 4: "seek_end", 5: "error"})

    def test_a_skipped_episode_is_not_counted_as_watched_but_a_watched_one_is(self):
        self.session("natural", upto=1400.0, episode=1)
        self.session("next", upto=120.0, episode=2)           # pressed Next after 2 minutes
        self.session("seek_end", upto=90.0, episode=3)        # dragged to the end
        self.assertEqual(self.row(1)[1], 1)
        self.assertEqual(self.row(2)[1], 0)
        self.assertEqual(self.row(3)[1], 0)

    def test_next_after_actually_watching_most_of_it_still_counts(self):
        self.session("next", upto=1300.0, episode=1)          # 93 % played, then Next: honest coverage wins
        self.assertEqual(self.row(1)[1], 1)

    def test_unknown_values_are_stored_as_null_not_guessed(self):
        self.session("nonsense", upto=1400.0, episode=1)
        self.session(None, upto=200.0, reason="quit", episode=2)       # a script from before this change
        self.assertIsNone(self.row(1)[0])
        self.assertIsNone(self.row(2)[0])

    def test_history_recorded_before_the_migration_survives_it_unchanged(self):
        self.session("natural", upto=1400.0, episode=1)
        self.session("closed", upto=300.0, reason="quit", episode=2)
        c = self.env.conn
        cols = "id, media_id, state, end_reason, completed, last_position, active_seconds"
        before = [tuple(r) for r in c.execute(f"SELECT {cols} FROM playback_session ORDER BY id")]
        # take the database back to schema v3 (no end_cause column), then migrate it forward again
        c.execute("DROP INDEX IF EXISTS idx_session_cause")
        c.execute("ALTER TABLE playback_session DROP COLUMN end_cause")
        c.execute("DELETE FROM schema_migrations WHERE version=4")
        # ... and undo v5 (players and release choices), which follows it
        c.execute("DROP TABLE IF EXISTS release_choice")
        c.execute("DROP INDEX IF EXISTS idx_instance_status")
        c.execute("ALTER TABLE player_instance DROP COLUMN owner")
        c.execute("ALTER TABLE player_instance DROP COLUMN ipc_path")
        c.execute("DELETE FROM schema_migrations WHERE version=5")
        c.commit()
        self.assertEqual(dbmod.schema_version(c), 3)
        dbmod.migrate(c)
        self.assertEqual(dbmod.schema_version(c), 5)
        after = [tuple(r) for r in c.execute(f"SELECT {cols} FROM playback_session ORDER BY id")]
        self.assertEqual(before, after)
        self.assertEqual([r[0] for r in c.execute("SELECT end_cause FROM playback_session")], [None, None])

    def test_a_vanished_player_is_a_crash(self):
        sp = Spool(self.env, src="anime-sh", launcher="anime-sh")
        s = sp.session("http://127.0.0.1:1/c.m3u8", dur=1400.0, ident={"src": "anime-sh", "anilist": 777, "episode": 9, "title": "Alpha"})
        sp.play(s, 0, 200.0, dur=1400.0)
        self.env.ingest()                                               # no end, no bye, pid dead -> crashed
        self.assertEqual(self.row(9)[0], "crash")


if __name__ == "__main__":
    unittest.main()
