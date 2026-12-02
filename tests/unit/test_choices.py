"""Remembered releases (watchtracker.choices) and schema migration 0005.

  * the viewer's pick is kept whatever plays in its place; only another pick replaces it
  * lookup: this film / episode on any copy first, the viewer's before automatic ones, then the show's other episodes
  * rows hang on identity keys only; a removed title takes its rows with it
  * migration 0005 adds to a v4 database with data: every existing row keeps every value, a backup is made first
"""

from __future__ import annotations

import sqlite3
import unittest

from tests.helpers import TrackerEnv
from watchtracker import choices
from watchtracker import db as dbmod
from watchtracker.db import connect, migrate, schema_version

FILM = "moviebox:fourkhdhub:/some-film-1/"
OTHER = "moviebox:movies4u:/film/some-film-2026/"
EP1, EP2 = "moviebox:moviesdrive:/series/show/:s1e1", "moviebox:moviesdrive:/series/show/:s1e2"


def rel(filename, resolution=1080, **kw):
    return {"filename": filename, "quality": f"{resolution}p", "resolution": resolution, **kw}


class Choices(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("choices")
        self.c = self.env.conn

    def tearDown(self):
        self.env.close()

    def put(self, key, release, basis):
        _, provider, rest = key.split(":", 2)
        return choices.record(self.c, identity_key=key, provider=provider, subject=rest, season=0, episode=0,
                              release=release, basis=basis)

    def top(self, *keys):
        found = choices.lookup(self.c, list(keys))
        return (found[0]["filename"], found[0]["basis"], found[0]["exact"]) if found else None

    def test_only_another_pick_replaces_a_pick(self):
        self.assertIsNone(self.top(FILM))
        self.put(FILM, rel("auto.mkv"), "auto")
        self.assertEqual(self.top(FILM), ("auto.mkv", "auto", True))
        self.put(FILM, rel("mine.2160p.mkv", 2160), "chosen")
        for basis in ("auto", "fallback"):
            self.assertFalse(self.put(FILM, rel("other.720p.mkv", 720), basis))
            self.assertEqual(self.top(FILM), ("mine.2160p.mkv", "chosen", True))
        self.put(FILM, rel("new pick.mkv"), "chosen")
        self.assertEqual(self.top(FILM), ("new pick.mkv", "chosen", True))
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM release_choice").fetchone()[0], 1)

    def test_a_pick_on_any_copy_beats_what_was_played_automatically(self):
        self.put(OTHER, rel("picked.mkv"), "chosen")
        self.put(FILM, rel("stand-in.mkv"), "fallback")           # later, and on the copy being opened
        self.assertEqual(self.top(FILM, OTHER), ("picked.mkv", "chosen", True))
        self.assertEqual(self.top(FILM), ("stand-in.mkv", "fallback", True))

    def test_the_next_episode_follows_the_show(self):
        self.put(EP1, rel("show.s01e01.2160p.mkv", 2160), "chosen")
        found = choices.lookup(self.c, [EP2])
        self.assertEqual([(f["filename"], f["exact"]) for f in found], [("show.s01e01.2160p.mkv", False)])
        self.put(EP2, rel("show.s01e02.2160p.mkv", 2160), "auto")
        self.assertEqual(self.top(EP2), ("show.s01e02.2160p.mkv", "auto", True))

    def test_films_do_not_follow_each_other(self):
        self.put(FILM, rel("a.mkv"), "chosen")
        self.assertEqual(choices.lookup(self.c, ["moviebox:fourkhdhub:/another/"]), [])

    def test_title_keys(self):
        self.assertEqual(choices.title_key(EP1), "moviebox:moviesdrive:/series/show/")
        for k in (FILM, "moviebox:moviebox:123", "moviebox:x:/s1e2/"):
            self.assertEqual(choices.title_key(k), k)

    def test_nothing_without_a_file_and_no_unknown_basis(self):
        self.assertFalse(self.put(FILM, rel(""), "chosen"))
        with self.assertRaises(ValueError):
            self.put(FILM, rel("x"), "guess")

    def test_forget(self):
        self.put(EP1, rel("1"), "chosen")
        self.put(EP2, rel("2"), "chosen")
        self.put(FILM, rel("f"), "chosen")
        self.assertEqual(choices.forget(self.c, EP1), 1)
        self.assertEqual(choices.forget(self.c, choices.title_key(EP2)), 1)
        self.assertEqual(self.top(FILM)[0], "f")


class Migration0005(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("migr5")
        self.env.conn.close()
        for p in self.env.paths.data.glob("watch.db*"):
            p.unlink()

    def tearDown(self):
        self.env.close()

    def v4(self):
        conn = connect(self.env.paths.db)
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                     " applied_at INTEGER NOT NULL)")
        for version, name, path in dbmod._migration_files():
            if version > 4:
                break
            for stmt in dbmod._split_sql(path.read_text(encoding="utf-8")):
                conn.execute(stmt)
            conn.execute("INSERT INTO schema_migrations VALUES (?,?,1)", (version, name))
        return conn

    def test_existing_data_is_kept(self):
        conn = self.v4()
        conn.execute("INSERT INTO media(id, kind, title, title_norm, identity_key, provenance, created_at, updated_at)"
                     " VALUES (1,'movie','Film','film',?,'moviebox',1,1)", (FILM,))
        conn.execute("INSERT INTO player_instance(id, pid, spool_file, status, started_at) VALUES ('i1', 5, 'i1.jsonl', 'closed', 9)")
        conn.execute("INSERT INTO playback_session(id, instance_id, media_id, source_app, started_at, last_position, state,"
                     " created_at, updated_at) VALUES ('s1','i1',1,'moviebox',9,176.05,'ended',1,1)")
        conn.execute("INSERT INTO media_progress(media_id, resume_position, updated_at) VALUES (1, 176.05, 1)")
        conn.execute("INSERT INTO watchlist(title, added_at) VALUES ('Later', 3)")
        before = {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t}")]
                  for t in ("media", "playback_session", "media_progress", "watchlist")}
        inst = [tuple(r) for r in conn.execute("SELECT * FROM player_instance")]
        self.assertEqual(migrate(conn), [5])
        self.assertEqual(schema_version(conn), 5)
        for t, rows in before.items():
            self.assertEqual([tuple(r) for r in conn.execute(f"SELECT * FROM {t}")], rows, t)
        self.assertEqual([tuple(r)[:len(inst[0])] for r in conn.execute("SELECT * FROM player_instance")], inst)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(migrate(conn), [])                                   # again: nothing to do
        copies = list((self.env.paths.data / "backups").glob("pre-migration-v4-v5-*.db"))
        self.assertEqual(len(copies), 1)
        b = sqlite3.connect(copies[0])
        self.assertEqual(b.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], 4)
        self.assertEqual(b.execute("SELECT resume_position FROM media_progress").fetchone()[0], 176.05)
        b.close()
        conn.close()


if __name__ == "__main__":
    unittest.main()
