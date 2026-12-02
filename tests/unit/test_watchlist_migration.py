"""Schema migration 0002 (watchlist identity) and the pre-migration backup.

  * an existing v1 database is copied to data\\backups\\pre-migration-v1-v2-*.db
    (integrity-checked, still v1, same rows) before anything changes
  * every existing watchlist row keeps every value; the new columns are NULL
  * the rest of the database (media, sessions, progress) is untouched
  * a new database gets no backup; re-opening does not back up again
  * a failed backup stops the migration (schema stays v1)
  * watchlist_add by identity: never-watched titles, no duplicates, linked to
    the media row once the title is played; title-only / media_id adds as before
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
import unittest
from contextlib import closing
from unittest import mock

from tests.helpers import TrackerEnv
from tests.unit.test_ingest import Spool
from watchtracker import db as dbmod
from watchtracker import identity
from watchtracker import library as lib
from watchtracker.db import connect, migrate, schema_version, transaction

V1 = dbmod.MIGRATIONS_DIR / "0001_initial.sql"


def make_v1(path) -> sqlite3.Connection:
    """A database as Phases 0-2 left it: schema v1 only."""
    conn = connect(path)
    conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                 " applied_at INTEGER NOT NULL)")
    conn.execute("BEGIN IMMEDIATE")
    for stmt in dbmod._split_sql(V1.read_text(encoding="utf-8")):
        conn.execute(stmt)
    conn.execute("INSERT INTO schema_migrations VALUES (1, 'initial', 1)")
    conn.execute("COMMIT")
    return conn


def digest(conn, table, cols="*") -> str:
    rows = conn.execute(f"SELECT {cols} FROM {table} ORDER BY 1").fetchall()
    return hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest()


class Migration0002(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("migr")
        self.env.conn.close()
        self.env.paths.db.unlink()
        self.conn = make_v1(self.env.paths.db)
        c = self.conn
        with transaction(c):
            mid = identity.resolve_moviebox(c, {"provider": "moviebox", "subject_id": "42", "title": "Known Film",
                                                "stype": 1, "release_year": "2020"})
            c.execute("INSERT INTO watchlist(media_id, title, note, added_at) VALUES (?, 'Known Film', 'n1', 1000)",
                      (mid,))
            c.execute("INSERT INTO watchlist(media_id, title, note, added_at) VALUES (NULL, 'Free Text', NULL, 2000)")
            c.execute("INSERT INTO watchlist(media_id, title, note, added_at, removed_at)"
                      " VALUES (NULL, 'Gone', 'x', 3000, 4000)")
        self.mid = mid
        self.before = {t: digest(c, t) for t in ("watchlist", "media", "media_external_id", "media_progress")}

    def tearDown(self):
        self.conn.close()
        self.env.close()

    def backups(self):
        return sorted(self.env.paths.backups.glob("pre-migration-*.db"))

    def test_backup_then_migrate_preserving_rows(self):
        self.assertEqual(schema_version(self.conn), 1)
        self.assertEqual(migrate(self.conn), [2, 3, 4, 5])       # v3 (works) and v4 (end_cause) follow in the same run
        self.assertEqual(schema_version(self.conn), 5)
        # Backup: one file, v1, integrity ok, identical rows.
        b = self.backups()
        self.assertEqual(len(b), 1)
        self.assertRegex(b[0].name, r"^pre-migration-v1-v4-\d{8}-\d{6}\.db$")
        with closing(sqlite3.connect(b[0])) as bc:
            self.assertEqual(bc.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(bc.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], 1)
            self.assertEqual(digest(bc, "watchlist"), self.before["watchlist"])
            self.assertNotIn("identity_key", [r[1] for r in bc.execute("PRAGMA table_info(watchlist)")])
        # Existing rows: every old column unchanged, new columns NULL.
        old_cols = "id, media_id, title, note, added_at, removed_at"
        self.assertEqual(digest(self.conn, "watchlist", old_cols), self.before["watchlist"])
        new = self.conn.execute("SELECT identity_key, kind, year, found_in, artwork_url FROM watchlist").fetchall()
        self.assertEqual({tuple(r) for r in new}, {(None,) * 5})
        for t in ("media_external_id", "media_progress"):
            self.assertEqual(digest(self.conn, t), self.before[t], t)
        # media: every old column unchanged; v3 adds work_id, NULL until the works are linked
        old_media = ", ".join(r[1] for r in self.conn.execute("PRAGMA table_info(media)") if r[1] != "work_id")
        self.assertEqual(digest(self.conn, "media", old_media), self.before["media"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM media WHERE work_id IS NOT NULL").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertTrue(self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='idx_watchlist_identity'").fetchone())
        # Old entries list exactly as before (label, link, removed one hidden).
        listed = lib.watchlist_list(self.conn)
        self.assertEqual([(w["title"], w["media_id"], w["label"]) for w in listed],
                         [("Known Film", self.mid, "Known Film (2020)"), ("Free Text", None, "Free Text")])
        # Re-opening: nothing pending, no second backup.
        self.assertEqual(migrate(self.conn), [])
        self.assertEqual(len(self.backups()), 1)

    def test_new_database_needs_no_backup(self):
        env = TrackerEnv("migr-new")
        try:
            self.assertEqual(schema_version(env.conn), dbmod.latest_version())
            self.assertEqual(list(env.paths.backups.glob("pre-migration-*.db")), [])
        finally:
            env.close()

    def test_failed_backup_stops_the_migration(self):
        with mock.patch.object(dbmod, "backup_before_migration", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                migrate(self.conn)
        self.assertEqual(schema_version(self.conn), 1)
        self.assertNotIn("identity_key", [r[1] for r in self.conn.execute("PRAGMA table_info(watchlist)")])

    def test_watchlist_by_identity(self):
        migrate(self.conn)
        c = self.conn
        key = "moviebox:moviebox:777"
        r = lib.watchlist_add(c, "Never Seen", identity_key=key, kind="movie", year=2024, found_in="moviebox",
                              artwork_url="https://pbcdn.aoneroom.com/x.jpg", note="later")
        self.assertEqual(r["media_id"], None)
        dup = lib.watchlist_add(c, "Never Seen again", identity_key=key)
        self.assertEqual((dup["id"], dup.get("existing")), (r["id"], True))
        w = next(x for x in lib.watchlist_list(c) if x["id"] == r["id"])
        self.assertEqual((w["label"], w["media_id"], w["kind"], w["year"], w["found_in"], w["watched"]),
                         ("Never Seen", None, "movie", 2024, "moviebox", None))
        # Played later (the tracker creates the media row): the entry links by key.
        with transaction(c):
            mid = identity.resolve_moviebox(c, {"provider": "moviebox", "subject_id": "777", "title": "Never Seen",
                                                "stype": 1, "release_year": "2024"})
        w = next(x for x in lib.watchlist_list(c) if x["id"] == r["id"])
        self.assertEqual(w["media_id"], mid)
        self.assertEqual(c.execute("SELECT media_id FROM watchlist WHERE id=?", (r["id"],)).fetchone()[0], None)
        # Adding by identity a title already on the list by media id is the same entry.
        known = lib.watchlist_add(c, "Known Film", identity_key="moviebox:moviebox:42")
        self.assertTrue(known.get("existing"))
        # Removed entries do not block a new one; title-only adds are unchanged (no de-duplication).
        lib.watchlist_remove(c, r["id"])
        again = lib.watchlist_add(c, "Never Seen", identity_key=key)
        self.assertNotEqual(again["id"], r["id"])
        a = lib.watchlist_add(c, "Free Text")
        b = lib.watchlist_add(c, "Free Text")
        self.assertNotEqual(a["id"], b["id"])


if __name__ == "__main__":
    unittest.main()
