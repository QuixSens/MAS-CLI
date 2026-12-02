"""Canonical works (schema v3): one record per film across local files, MovieBox and 4KHDHub.

  * the same film played from a file, MovieBox and 4KHDHub is one work, linked at ingest
  * remakes, other films with the same name, films vs series stay separate; a row that
    fits two works joins neither and is flagged
  * repeated ingests / syncs / restarts create no extra works (idempotent)
  * a v2 database with duplicates is linked on migration, after a backup, without
    changing any recorded data
  * the same IMDb id merges two works (unless a person decided), old ids redirect,
    and a split is never regrouped automatically
  * "mark completed": idempotent, persists across restarts, moves the film out of
    Continue Watching, works when the player never saw the last seconds, and the
    newest state of any copy decides the film's status
"""

from __future__ import annotations

import hashlib
import unittest
from unittest import mock

from tests.helpers import TrackerEnv
from tests.unit.test_ingest import Spool, dead
from watchtracker import db as dbmod
from watchtracker import identity
from watchtracker import library as lib
from watchtracker import works
from watchtracker.db import open_db, transaction
from watchtracker.ingest import Ingestor


def mb(title, year, subject, provider="moviebox", stype=1, **kw):
    return {"src": "moviebox", "provider": provider, "subject_id": subject, "title": title,
            "release_year": str(year or ""), "stype": stype, **kw}


def digest(conn, table) -> str:
    rows = conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
    return hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest()


class Base(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv(self._testMethodName[:40])
        self.env.ingestor = Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=dead, crash_grace_ms=0)
        self.addCleanup(lambda: self.env.close())

    def watch(self, locator, *, dur, until, ident=None, t0=None, reason="quit", src="mpv"):
        """One session of natural playback 0 -> until; returns the media id it was recorded on."""
        sp = Spool(self.env, src=src, t0=t0)
        sid = sp.session(locator, dur=dur, ident=ident)
        sp.play(sid, 0, until, dur=dur)
        if reason == "eof":
            sp.emit("eofr", sid=sid, pos=until, dur=dur)
        sp.end(sid, reason, until, dur)
        sp.bye()
        self.env.ingest()
        return self.env.one("SELECT media_id FROM playback_session WHERE id=?", (sid,))[0]

    def work(self, media_id):
        return self.env.one("SELECT work_id FROM media WHERE id=?", (media_id,))[0]

    def nworks(self):
        return self.env.one("SELECT COUNT(*) FROM work")[0]


class Linking(Base):
    def test_one_film_from_three_sources_is_one_work(self):
        t0 = 1_700_000_000_000
        local = self.watch(r"D:\Films\Maharaj (2024).mkv", dur=1000, until=20, t0=t0)
        mbx = self.watch("https://cdn.example/x.mp4", dur=1010, until=20, ident=mb("Maharaj", 2024, "620"), t0=t0 + 10**6)
        k4 = self.watch("https://cdn.example/y.mkv", dur=995, until=20,
                        ident=mb("Maharaj (Hindi)", 2024, "/maharaj-movie-1/", "fourkhdhub"), t0=t0 + 2 * 10**6)
        self.assertEqual(len({local, mbx, k4}), 3)                    # each source keeps its own record ...
        self.assertEqual(len({self.work(local), self.work(mbx), self.work(k4)}), 1)   # ... of one film
        self.assertEqual(works.members(self.env.conn, self.work(local)), sorted([local, mbx, k4]))
        self.assertEqual(self.env.one("SELECT basis FROM work WHERE id=?", (self.work(local),))[0], "title")

    def test_remakes_namesakes_and_series_stay_apart(self):
        orig = self.watch(r"D:\Films\Vikram Vedha (2017).mkv", dur=8400, until=10)
        remake = self.watch("https://cdn.example/vv.mp4", dur=9080, until=10, ident=mb("Vikram Vedha", 2022, "159"))
        remake_file = self.watch(r"D:\Films\Vikram Vedha (2022).mkv", dur=9082, until=10)
        self.assertNotEqual(self.work(orig), self.work(remake))
        self.assertEqual(self.work(remake), self.work(remake_file))
        # a series of the same name never joins a film
        ep = self.watch("https://cdn.example/s.mp4", dur=1800, until=10,
                        ident=mb("Vikram Vedha", 2022, "777", stype=2, season=1, episode=1))
        series = self.env.one("SELECT parent_id FROM media WHERE id=?", (ep,))[0]
        self.assertNotEqual(self.work(series), self.work(remake))
        # same title, no year (parsed as a feature-length video), clearly different length: another film
        other = self.watch(r"D:\Films\Vikram Vedha.mkv", dur=5400, until=10)
        self.assertNotIn(self.work(other), (self.work(orig), self.work(remake)))
        # same title, no year, a length that fits only the remake: the remake
        fits = self.watch(r"D:\Old\Vikram.Vedha.1080p.mkv", dur=9070, until=10)
        self.assertEqual(self.work(fits), self.work(remake))

    def test_a_row_that_fits_two_works_joins_neither(self):
        a = self.watch(r"D:\Films\Dune (1984).mkv", dur=8220, until=10)
        b = self.watch(r"D:\Films\Dune (2021).mkv", dur=8460, until=10)
        self.assertNotEqual(self.work(a), self.work(b))
        c = self.watch(r"D:\Films\Dune.mkv", dur=8340, until=10)        # no year, fits both lengths
        self.assertNotIn(self.work(c), (self.work(a), self.work(b)))
        flags = self.env.all("SELECT detail FROM pending_reconciliation WHERE kind='ambiguous-work' AND media_id=?", (c,))
        self.assertEqual(len(flags), 1)
        with transaction(self.env.conn):
            works.sync_all(self.env.conn)
        self.assertEqual(len(self.env.all("SELECT 1 FROM pending_reconciliation WHERE kind='ambiguous-work'")), 1)

    def test_anime_is_its_own_work(self):
        a = self.watch("https://x/ep.m3u8", dur=1400, until=10, src="anime-sh",
                       ident={"src": "anime-sh", "anilist": 5, "format": "MOVIE", "episodes": 1, "title": "Moana"})
        m = self.watch("https://cdn.example/m.mp4", dur=1400, until=10, ident=mb("Moana", None, "1"))
        self.assertNotEqual(self.work(a), self.work(m))

    def test_idempotent_across_reingest_sync_and_restart(self):
        local = self.watch(r"D:\Films\Maharaj (2024).mkv", dur=1000, until=20)
        self.watch("https://cdn.example/x.mp4", dur=1000, until=20, ident=mb("Maharaj", 2024, "620"))
        snapshot = self.env.all("SELECT id, work_id FROM media ORDER BY id"), self.nworks()
        self.env.ingest()
        with transaction(self.env.conn):
            works.sync_all(self.env.conn)
            works.sync(self.env.conn, [local])
        self.env.conn.close()
        self.env.conn = open_db(self.env.paths.db)                      # a restart
        self.env.ingestor = Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=dead, crash_grace_ms=0)
        self.env.ingest()
        # the same film discovered again from the same source: same record, same work
        self.watch(r"D:\Films\Maharaj (2024).mkv", dur=1000, until=5)
        self.assertEqual((self.env.all("SELECT id, work_id FROM media ORDER BY id"), self.nworks()), snapshot)

    def test_unconfirmed_single_row_joins_when_its_title_becomes_known(self):
        # MovieBox reported no title at first: a placeholder record of its own ...
        raw = self.watch("https://cdn.example/p.mp4", dur=1000, until=10, ident={"src": "moviebox", "provider": "moviebox",
                                                                                "subject_id": "999", "stype": 1})
        film = self.watch(r"D:\Films\Backrooms (2026).mkv", dur=1000, until=10)
        self.assertNotEqual(self.work(raw), self.work(film))
        # ... then the app tells us the title: the record joins the film it is
        with transaction(self.env.conn):
            identity.resolve_moviebox(self.env.conn, mb("Backrooms", 2026, "999"))
            works.sync(self.env.conn, [raw])
        self.assertEqual(self.work(raw), self.work(film))
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM work WHERE id NOT IN (SELECT work_id FROM media"
                                      " WHERE work_id IS NOT NULL)")[0], 0)        # no orphan works


class Migration(unittest.TestCase):
    def test_v2_database_with_duplicates_is_linked_after_a_backup(self):
        env = TrackerEnv("works-migr")
        self.addCleanup(env.close)
        env.conn.close()
        env.paths.db.unlink()
        two = [f for f in dbmod._migration_files() if f[0] <= 2]
        with mock.patch.object(dbmod, "_migration_files", return_value=two):
            conn = open_db(env.paths.db)                                 # a database as Phase 3 left it
        self.assertEqual(dbmod.schema_version(conn), 2)
        with transaction(conn):
            a = identity.resolve_file(conn, r"D:\Films\Maharaj (2024).mkv", duration=7873)
            b = identity.resolve_moviebox(conn, mb("Maharaj", 2024, "620"), duration=7882)
            c = identity.resolve_moviebox(conn, mb("Maharaj", 2024, "/maharaj/", "fourkhdhub"), duration=7880)
            d = identity.resolve_file(conn, r"D:\Films\Vikram Vedha (2017).mkv", duration=8406)
            e = identity.resolve_moviebox(conn, mb("Vikram Vedha", 2022, "159"), duration=9082)
            conn.execute("UPDATE media SET note='loved it' WHERE id=?", (a,))
            conn.execute("INSERT INTO completion(media_id, session_id, completed_at, basis, source)"
                         " VALUES (?, NULL, 1000, 'manual', 'user')", (b,))
        before = {t: digest(conn, t) for t in ("playback_session", "media_progress", "completion", "media_source",
                                               "media_external_id", "watchlist")}
        conn.close()
        conn = open_db(env.paths.db)                                     # the upgrade
        self.addCleanup(conn.close)
        self.assertEqual(dbmod.schema_version(conn), 5)
        self.assertEqual(len(list(env.paths.backups.glob("pre-migration-v2-v4-*.db"))), 1)
        w = {m: conn.execute("SELECT work_id FROM media WHERE id=?", (m,)).fetchone()[0] for m in (a, b, c, d, e)}
        self.assertEqual(w[a], w[b])
        self.assertEqual(w[b], w[c])
        self.assertEqual(len({w[a], w[d], w[e]}), 3)
        for t, h in before.items():
            self.assertEqual(digest(conn, t), h, t)                      # no recorded data changed
        self.assertEqual(conn.execute("SELECT note FROM media WHERE id=?", (a,)).fetchone()[0], "loved it")
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class ExternalIds(Base):
    def test_same_imdb_id_merges_and_old_ids_redirect(self):
        a = self.watch(r"D:\Films\Kimi no Na wa (2016).mkv", dur=6400, until=10)
        b = self.watch("https://cdn.example/yn.mp4", dur=6420, until=10, ident=mb("Your Name", 2016, "55"))
        wa, wb = self.work(a), self.work(b)
        self.assertNotEqual(wa, wb)                                      # different titles: not linked by title
        with transaction(self.env.conn):
            works.set_external_ids(self.env.conn, wa, imdb_id="tt5311514", wikidata_id="Q2")
            kept = works.set_external_ids(self.env.conn, wb, imdb_id="tt5311514", wikidata_id="Q2")
        self.assertEqual(self.work(a), self.work(b))
        self.assertEqual(kept, min(wa, wb))
        self.assertEqual(works.moved_to(self.env.conn, max(wa, wb)), kept)
        self.assertEqual(self.env.one("SELECT basis FROM work WHERE id=?", (kept,))[0], "external-id")

    def test_split_is_respected(self):
        a = self.watch(r"D:\Films\Maharaj (2024).mkv", dur=1000, until=10)
        b = self.watch("https://cdn.example/x.mp4", dur=1000, until=10, ident=mb("Maharaj", 2024, "620"))
        with transaction(self.env.conn):
            new = works.split(self.env.conn, a)
        self.assertNotEqual(self.work(a), self.work(b))
        self.assertEqual(self.work(a), new)
        with transaction(self.env.conn):
            works.sync_all(self.env.conn)
            works.set_external_ids(self.env.conn, self.work(a), imdb_id="tt1")
            works.set_external_ids(self.env.conn, self.work(b), imdb_id="tt1")
        self.assertNotEqual(self.work(a), self.work(b))                 # a person's decision wins over the id
        # a new copy that fits both separated works joins neither (it is flagged for a person)
        c = self.watch("https://cdn.example/k.mkv", dur=1000, until=10, ident=mb("Maharaj", 2024, "/m/", "fourkhdhub"))
        self.assertNotIn(self.work(c), (self.work(a), self.work(b)))


class Completion(Base):
    def test_mark_completed_is_idempotent_and_persists(self):
        cfg = self.env.cfg
        m = self.watch(r"D:\Films\Long Film (2020).mkv", dur=1000, until=500)    # stopped at 50 %
        wid = self.work(m)
        self.assertEqual(lib.work_progress(self.env.conn, cfg, wid)["status"], "in_progress")
        self.assertIn(m, [r["id"] for r in lib.resumable(self.env.conn, cfg)])
        r1 = lib.mark_work(self.env.conn, cfg, wid, True)
        r2 = lib.mark_work(self.env.conn, cfg, wid, True)
        self.assertEqual((r1["changed"], r2["changed"]), (True, False))
        self.assertEqual(lib.mark_watched(self.env.conn, cfg, m, True), "already completed")
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM completion WHERE media_id=?", (m,))[0], 1)
        st = lib.work_progress(self.env.conn, cfg, wid)
        self.assertEqual((st["status"], st["completed"], st["completed_by"]), ("watched", True, "manual"))
        self.assertNotIn(m, [r["id"] for r in lib.resumable(self.env.conn, cfg)])
        p = self.env.one("SELECT * FROM media_progress WHERE media_id=?", (m,))
        self.assertEqual((p["latest_completed"], p["watched"], p["completion_count"]), (1, 1, 1))
        self.assertAlmostEqual(p["resume_position"], 500, delta=1)      # the real last position is kept
        self.assertIsNotNone(p["last_completed_at"])
        # survives a restart and a full rebuild of the derived table
        self.env.conn.close()
        self.env.conn = open_db(self.env.paths.db)
        from watchtracker import progress
        with transaction(self.env.conn):
            progress.rebuild_all(self.env.conn, cfg)
        self.assertEqual(lib.work_progress(self.env.conn, cfg, wid)["status"], "watched")
        # withdrawing the mark brings the film back where it was
        r3 = lib.mark_work(self.env.conn, cfg, wid, False)
        self.assertTrue(r3["changed"])
        self.assertEqual(lib.work_progress(self.env.conn, cfg, wid)["status"], "in_progress")

    def test_keep_policy_still_drops_a_marked_film_from_continue_watching(self):
        self.env.cfg.tracking.resume_completed = "keep"
        m = self.watch(r"D:\Films\Kept (2020).mkv", dur=1000, until=800)  # stopped before the 90 % threshold
        self.assertIn(m, [r["id"] for r in lib.resumable(self.env.conn, self.env.cfg)])
        lib.mark_work(self.env.conn, self.env.cfg, self.work(m), True)
        self.assertNotIn(m, [r["id"] for r in lib.resumable(self.env.conn, self.env.cfg)])

    def test_newest_state_of_any_copy_decides(self):
        cfg = self.env.cfg
        t0 = 1_700_000_000_000
        mbx = self.watch("https://cdn.example/x.mp4", dur=100, until=100, reason="eof",
                         ident=mb("Two Copies", 2020, "1"), t0=t0)       # finished on MovieBox
        local = self.watch(r"D:\Films\Two Copies (2020).mkv", dur=100, until=60, t0=t0 + 10**6)   # rewatching the file
        wid = self.work(mbx)
        self.assertEqual(self.work(local), wid)
        st = lib.work_progress(cfg=cfg, conn=self.env.conn, work_id=wid)
        self.assertEqual((st["status"], st["lead"], st["ever_completed"]), ("in_progress", local, True))
        lib.mark_work(self.env.conn, cfg, wid, True)                     # marks the copy watched last
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM completion WHERE media_id=? AND source='user'", (local,))[0], 1)
        self.assertEqual(lib.work_progress(self.env.conn, cfg, wid)["status"], "watched")
        # series are marked per episode, not as a whole
        ep = self.watch("https://cdn.example/s.mp4", dur=100, until=10, ident=mb("Show", 2020, "9", stype=2, season=1, episode=1))
        series_work = self.work(self.env.one("SELECT parent_id FROM media WHERE id=?", (ep,))[0])
        with self.assertRaises(ValueError):
            lib.mark_work(self.env.conn, cfg, series_work, True)


if __name__ == "__main__":
    unittest.main()
