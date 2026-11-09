"""Ingestion against synthetic spool files shaped exactly like the Lua
script's output: idempotency, partial lines, malformed lines, crash recovery,
stale-progress protection, identity, merges and backups."""

import json
import os
import shutil
import time
import unittest
import uuid

from tests.helpers import TrackerEnv
from watchtracker import backup as backup_mod
from watchtracker import library as lib
from watchtracker.adapters import anime_sh as anime_adapter
from watchtracker.adapters import moviebox as mb_adapter
from watchtracker.db import transaction
from watchtracker.ingest import Ingestor


class Spool:
    """Writes events like watchtracker.lua."""

    def __init__(self, env: TrackerEnv, *, pid=4242, src="mpv", launcher="direct", t0=None):
        self.env = env
        self.iid = f"20260101T000000Z-{pid}-{uuid.uuid4().hex[:8]}"
        self.path = env.paths.spool / f"{self.iid}.jsonl"
        self.seq = 0
        self.w = t0 or int(time.time() * 1000) - 3_600_000
        self.src, self.launcher, self.pid = src, launcher, pid
        self.emit("instance", pid=pid, mpv="test", src=src, launcher=launcher, interval=1)

    def emit(self, t, **f):
        self.seq += 1
        ev = {"fmt": 1, "t": t, "seq": self.seq, "iid": self.iid, "w": self.w, "wa": True, **f}
        with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(ev) + "\n")
        return ev

    def advance(self, ms):
        self.w += int(ms)

    def session(self, path, *, dur, ident=None, title=None, size=None):
        sid = f"{self.iid}-{uuid.uuid4().hex[:6]}"
        self.emit("start", sid=sid, src=self.src, launcher=self.launcher, path=path, stripped=False,
                  wd="C:\\", **({"ident": ident} if ident else {}))
        self.emit("load", sid=sid, dur=dur, title=title or os.path.basename(path), size=size, tags={})
        return sid

    def play(self, sid, start, end, *, speed=1.0, seg=1, act0=0.0, med0=0.0, dur=None):
        """Natural playback from start to end, one checkpoint per wall second."""
        pos = start
        act, med = act0, med0
        self.emit("play", sid=sid, pos=start)
        while pos < end - 1e-9:
            step = min(speed, end - pos)
            pos += step
            act += step / speed
            med += step
            self.advance(1000 * step / speed)
            self.emit("cp", sid=sid, pos=pos, dur=dur, spd=speed, p=False, pfc=False, act=act, med=med,
                      sg=[[seg, start, pos]])
        return act, med

    def end(self, sid, reason, pos, dur):
        self.emit("end", sid=sid, reason=reason, pos=pos, dur=dur, loaded=True)

    def bye(self):
        self.emit("bye")


def dead(pid, started):
    return False


class Base(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv(self._testMethodName)
        self.env.ingestor = Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=dead, crash_grace_ms=0)

    def tearDown(self):
        self.env.close()


class Ingestion(Base):
    def test_full_session_and_idempotency(self):
        sp = Spool(self.env)
        sid = sp.session(r"D:\Movies\Inception (2010).mkv", dur=100.0)
        sp.play(sid, 0, 100, dur=100.0)
        sp.emit("eofr", sid=sid, pos=100, dur=100)
        sp.end(sid, "eof", 100, 100)
        sp.bye()
        n1 = self.env.ingest()
        n2 = self.env.ingest()
        self.assertGreater(n1, 100)
        self.assertEqual(n2, 0)
        s = self.env.one("SELECT * FROM playback_session WHERE id=?", (sid,))
        self.assertEqual((s["state"], s["end_reason"], s["completed"], s["completion_basis"]),
                         ("ended", "eof", 1, "eof"))
        m = self.env.one("SELECT * FROM media WHERE id=?", (s["media_id"],))
        self.assertEqual((m["title"], m["year"], m["kind"]), ("Inception", 2010, "movie"))
        # Re-reading the same file from scratch must not duplicate anything.
        archived = list(self.env.paths.spool_archive.rglob("*.jsonl"))
        self.assertEqual(len(archived), 1)
        shutil.copy(archived[0], self.env.paths.spool / ("copy-" + archived[0].name))
        self.assertEqual(self.env.ingest(), 0)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], 1)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM completion")[0], 1)

    def test_partial_final_line_waits(self):
        self.env.ingestor.alive = lambda pid, started: True     # player still writing
        sp = Spool(self.env)
        sid = sp.session(r"D:\a.mkv", dur=50.0)
        with open(sp.path, "a", encoding="utf-8") as fh:
            fh.write('{"fmt":1,"t":"cp","seq":4,"iid":"' + sp.iid + '","w":1,"sid":"' + sid)
        self.env.ingest()
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM ingest_error")[0], 0)
        size_before = self.env.one("SELECT offset FROM spool_file")[0]
        self.assertLess(size_before, sp.path.stat().st_size)

    def test_malformed_line_is_recorded_not_dropped_silently(self):
        sp = Spool(self.env)
        with open(sp.path, "a", encoding="utf-8") as fh:
            fh.write("this is not json\n")
        sp.session(r"D:\b.mkv", dur=50.0)
        self.env.ingest()
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM ingest_error")[0], 1)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], 1)

    def test_crash_recovers_last_checkpoint_without_inventing_time(self):
        sp = Spool(self.env)
        sid = sp.session(r"D:\c.mkv", dur=600.0)
        act, _ = sp.play(sid, 0, 42, dur=600.0)
        last_w = sp.w
        with open(sp.path, "a", encoding="utf-8") as fh:
            fh.write('{"fmt":1,"t":"cp","seq":999')      # torn write at kill time
        self.env.ingest()
        s = self.env.one("SELECT * FROM playback_session WHERE id=?", (sid,))
        self.assertEqual((s["state"], s["end_reason"]), ("crashed", "crash"))
        self.assertEqual(s["last_position"], 42)
        self.assertEqual(s["ended_at"], last_w)
        self.assertAlmostEqual(s["active_seconds"], act)
        self.assertEqual(s["completed"], 0)
        p = self.env.one("SELECT * FROM media_progress WHERE media_id=?", (s["media_id"],))
        self.assertEqual(p["resume_position"], 42)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM ingest_error")[0], 1)

    def test_pause_seek_speed_accounting(self):
        sp = Spool(self.env)
        sid = sp.session(r"D:\d.mkv", dur=3600.0)
        act, med = sp.play(sid, 0, 10, dur=3600.0, seg=1)
        sp.emit("pause", sid=sid, pos=10)
        sp.advance(30_000)                              # paused 30 s
        sp.emit("unpause", sid=sid, pos=10)
        sp.emit("seek", sid=sid, **{"from": 10, "to": 600})
        act, med = sp.play(sid, 600, 620, speed=2.0, seg=2, act0=act, med0=med, dur=3600.0)
        sp.end(sid, "quit", 620, 3600)
        sp.bye()
        self.env.ingest()
        s = self.env.one("SELECT * FROM playback_session WHERE id=?", (sid,))
        self.assertAlmostEqual(s["active_seconds"], 20.0)      # 10 s + 20 s of media at 2x
        self.assertAlmostEqual(s["media_seconds"], 30.0)
        self.assertEqual(s["seek_count"], 1)
        self.assertEqual(s["pause_count"], 1)
        p = self.env.one("SELECT * FROM media_progress WHERE media_id=?", (s["media_id"],))
        self.assertAlmostEqual(p["coverage_seconds"], 30.0)    # 0-10 and 600-620, not 10-600
        self.assertEqual(p["resume_position"], 620)

    def test_rewatch_kept_separately(self):
        t0 = int(time.time() * 1000) - 7_200_000
        for i in range(2):
            sp = Spool(self.env, t0=t0 + i * 600_000)
            sid = sp.session(r"D:\Movies\Up (2009).mkv", dur=60.0)
            sp.play(sid, 0, 60, dur=60.0)
            sp.end(sid, "eof", 60, 60)
            sp.bye()
            self.env.ingest()
        rows = self.env.all("SELECT is_rewatch, completed FROM playback_session ORDER BY started_at")
        self.assertEqual([tuple(r) for r in rows], [(0, 1), (1, 1)])
        p = self.env.one("SELECT * FROM media_progress")
        self.assertEqual((p["completion_count"], p["latest_completed"]), (2, 1))
        self.assertEqual(lib.resumable(self.env.conn, self.env.cfg), [])   # restart policy

    def test_two_instances_do_not_mix(self):
        a, b = Spool(self.env, pid=1), Spool(self.env, pid=2)
        sa = a.session(r"D:\x\Show.S01E01.mkv", dur=100.0)
        sb = b.session(r"D:\x\Show.S01E02.mkv", dur=100.0)
        a.play(sa, 0, 30, dur=100.0)
        b.play(sb, 0, 70, dur=100.0)
        a.end(sa, "quit", 30, 100)
        b.end(sb, "quit", 70, 100)
        self.env.ingest()
        ra = self.env.one("SELECT * FROM playback_session WHERE id=?", (sa,))
        rb = self.env.one("SELECT * FROM playback_session WHERE id=?", (sb,))
        self.assertNotEqual(ra["media_id"], rb["media_id"])
        self.assertEqual((ra["last_position"], rb["last_position"]), (30, 70))
        ma = self.env.one("SELECT * FROM media WHERE id=?", (ra["media_id"],))
        mb = self.env.one("SELECT * FROM media WHERE id=?", (rb["media_id"],))
        self.assertEqual(ma["parent_id"], mb["parent_id"])

    def test_accidental_open_does_not_move_resume(self):
        sp = Spool(self.env)
        sid = sp.session(r"D:\e.mkv", dur=600.0)
        sp.play(sid, 0, 300, dur=600.0)
        sp.end(sid, "quit", 300, 600)
        sp.bye()
        sp2 = Spool(self.env)
        sid2 = sp2.session(r"D:\e.mkv", dur=600.0)
        sp2.play(sid2, 0, 1, dur=600.0)               # opened at 0, closed after 1 s
        sp2.end(sid2, "quit", 1, 600)
        sp2.bye()
        self.env.ingest()
        p = self.env.one("SELECT * FROM media_progress")
        self.assertEqual(p["resume_position"], 300)


class Identity(Base):
    def test_app_identity_beats_url(self):
        sp = Spool(self.env, src="anime-sh", launcher="anime-sh")
        ident = {"src": "anime-sh", "anilist": 154587, "mal": 52991, "title": "Frieren", "episode": 5,
                 "episodes": 28, "format": "TV"}
        sid = sp.session("http://127.0.0.1:5555/proxy/abc.m3u8?token=x", dur=1440.0, ident=ident)
        sid2 = None
        sp2 = Spool(self.env, src="anime-sh", launcher="anime-sh")
        sid2 = sp2.session("https://other-cdn.example/zzz/master.m3u8", dur=1441.0, ident=ident)
        self.env.ingest()
        a = self.env.one("SELECT media_id FROM playback_session WHERE id=?", (sid,))[0]
        b = self.env.one("SELECT media_id FROM playback_session WHERE id=?", (sid2,))[0]
        self.assertEqual(a, b)
        m = self.env.one("SELECT * FROM media WHERE id=?", (a,))
        self.assertEqual(m["identity_key"], "anilist:154587:e5")
        self.assertNotIn("token", json.dumps([dict(r) for r in self.env.all("SELECT * FROM playback_session")]))

    def test_moviebox_identity_and_meta(self):
        sp = Spool(self.env, src="moviebox", launcher="moviebox")
        ident = {"src": "moviebox", "provider": "moviebox", "subject_id": "8817", "season": 2, "episode": 3}
        sid = sp.session("https://cdn.example/x.mp4?sig=1", dur=2500.0, ident=ident, title="x.mp4")
        sp.emit("meta", sid=sid, src="moviebox", title="Severance", stype=2, release_year="2022")
        self.env.ingest()
        mid = self.env.one("SELECT media_id FROM playback_session WHERE id=?", (sid,))[0]
        self.assertEqual(lib.media_detail(self.env.conn, mid)["label"], "Severance S02E03")

    def test_ambiguous_same_name_different_content(self):
        sp = Spool(self.env)
        s1 = sp.session(r"D:\a\Movie (2020).mkv", dur=6000.0)
        s2 = sp.session(r"D:\b\Movie (2020).mkv", dur=3000.0)
        s3 = sp.session(r"D:\c\Movie (2020).mkv", dur=6010.0)
        self.env.ingest()
        ids = [self.env.one("SELECT media_id FROM playback_session WHERE id=?", (s,))[0] for s in (s1, s2, s3)]
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual(ids[0], ids[2])
        self.assertEqual(len(lib.pending(self.env.conn)), 1)

    def test_provisional_fix_merge_split_preserve_sessions(self):
        sp = Spool(self.env)
        s1 = sp.session(r"D:\dl\VID_0001.mp4", dur=100.0)
        sp.play(s1, 0, 50, dur=100.0)
        s2 = sp.session(r"D:\dl\VID_0002.mp4", dur=100.0)
        sp.play(s2, 50, 100, dur=100.0)
        self.env.ingest()
        a = self.env.one("SELECT media_id FROM playback_session WHERE id=?", (s1,))[0]
        b = self.env.one("SELECT media_id FROM playback_session WHERE id=?", (s2,))[0]
        self.assertEqual(self.env.one("SELECT provisional FROM media WHERE id=?", (a,))[0], 1)
        lib.edit_media(self.env.conn, self.env.cfg, a, title="Holiday Video", year=2024, kind="movie")
        lib.merge_media(self.env.conn, self.env.cfg, b, a)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session WHERE media_id=?", (a,))[0], 2)
        p = self.env.one("SELECT coverage_seconds FROM media_progress WHERE media_id=?", (a,))
        self.assertAlmostEqual(p[0], 100.0)
        new = lib.split_session(self.env.conn, self.env.cfg, s2, title="Other clip")
        self.assertEqual(self.env.one("SELECT media_id FROM playback_session WHERE id=?", (s2,))[0], new)
        self.assertEqual(self.env.one("SELECT original_media_id FROM playback_session WHERE id=?", (s2,))[0], b)


class AppsAndBackup(Base):
    def _anime_db(self):
        import sqlite3
        p = anime_adapter.app_db_path(self.env.paths)
        p.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(p)
        c.executescript(
            "CREATE TABLE anime(anilist_id INTEGER PRIMARY KEY, mal_id INTEGER, title_romaji TEXT,"
            " title_english TEXT, title_native TEXT, format TEXT, status TEXT, episodes INTEGER, season TEXT,"
            " year INTEGER, cover_url TEXT, synopsis TEXT, genres_json TEXT, fetched_at TEXT);"
            "CREATE TABLE progress(anilist_id INTEGER NOT NULL, episode REAL NOT NULL, position_s INTEGER NOT NULL,"
            " duration_s INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,"
            " PRIMARY KEY(anilist_id, episode));"
            "CREATE TABLE downloads(id INTEGER PRIMARY KEY, anilist_id INTEGER, episode REAL, path TEXT,"
            " status TEXT, bytes_total INTEGER, bytes_done INTEGER, created_at TEXT);")
        return c

    def test_anime_sh_newest_wins_both_ways(self):
        from datetime import datetime, timezone
        c = self._anime_db()
        old = datetime.fromtimestamp(time.time() - 7200, timezone.utc).isoformat()
        c.execute("INSERT INTO anime(anilist_id, title_english, format, episodes) VALUES (21,'One Piece','TV',1100)")
        c.execute("INSERT INTO progress VALUES (21, 7, 300, 1440, 0, ?)", (old,))
        c.commit()
        # canonical observation of ep 7, newer than anime-sh's value
        sp = Spool(self.env, src="anime-sh", launcher="anime-sh", t0=int(time.time() * 1000) - 600_000)
        sid = sp.session("http://127.0.0.1:1/x.m3u8", dur=1440.0,
                         ident={"src": "anime-sh", "anilist": 21, "episode": 7, "title": "One Piece"})
        sp.play(sid, 600, 700, dur=1440.0)
        sp.end(sid, "quit", 700, 1440)
        sp.bye()
        self.env.ingest()
        imp = anime_adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual(imp["skipped_older_or_same"], 1)
        r = anime_adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual(r["updated"], 1)
        row = c.execute("SELECT position_s, completed FROM progress WHERE anilist_id=21 AND episode=7").fetchone()
        self.assertEqual(row, (700, 0))
        # Running it again changes nothing.
        self.assertEqual(anime_adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)["updated"], 0)
        # An app value newer than canonical is imported; an older one never wins.
        newer = datetime.fromtimestamp(time.time(), timezone.utc).isoformat()
        c.execute("UPDATE progress SET position_s=900, updated_at=? WHERE anilist_id=21 AND episode=7", (newer,))
        c.commit()
        anime_adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)
        p = self.env.one("SELECT * FROM media_progress mp JOIN media m ON m.id=mp.media_id"
                         " WHERE m.identity_key='anilist:21:e7'")
        self.assertEqual((p["resume_position"], p["resume_source"]), (900, "import:anime-sh"))
        c.close()

    def test_moviebox_inbox_written_only_when_newer(self):
        hist = {"watched": [], "recent": [{
            "provider": "MovieBox", "subject_id": "77", "title": "Heat", "cover_url": None, "stype": 1,
            "release_year": "1995", "season": 0, "episode": 0, "timestamp": int(time.time()) - 7200,
            "duration_seconds": 10200, "progress_seconds": 100, "completed": False, "stream_filename": None}]}
        hp = mb_adapter.history_path(self.env.paths)
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_text(json.dumps(hist), encoding="utf-8")
        sp = Spool(self.env, src="moviebox", launcher="moviebox", t0=int(time.time() * 1000) - 600_000)
        sid = sp.session("https://cdn/x.mp4", dur=10200.0,
                         ident={"src": "moviebox", "provider": "MovieBox", "subject_id": "77", "season": 0, "episode": 0})
        sp.play(sid, 100, 160, dur=10200.0)
        sp.end(sid, "quit", 160, 10200)
        sp.bye()
        self.env.ingest()
        r = mb_adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual(r["updated"], 1)
        files = list(mb_adapter.inbox_dir(self.env.paths).glob("*.json"))
        self.assertEqual([f.name for f in files], ["MovieBox_77_0_0.json"])
        state = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual((state["progress_seconds"], state["title"], state["completed"]), (160, "Heat", False))
        # A pending native state file is never overwritten.
        self.assertEqual(mb_adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)["updated"], 0)

    def test_backup_restore_replay_export(self):
        sp = Spool(self.env)
        sid = sp.session(r"D:\Movies\Alien (1979).mkv", dur=100.0)
        sp.play(sid, 0, 100, dur=100.0)
        sp.end(sid, "eof", 100, 100)
        sp.bye()
        self.env.ingest()
        b = backup_mod.backup(self.env.paths, self.env.conn)
        self.assertTrue(b["ok"])
        # More viewing after the backup.
        sp2 = Spool(self.env)
        sid2 = sp2.session(r"D:\Movies\Aliens (1986).mkv", dur=100.0)
        sp2.play(sid2, 0, 40, dur=100.0)
        sp2.end(sid2, "quit", 40, 100)
        sp2.bye()
        self.env.ingest()
        self.env.conn.close()
        r = backup_mod.restore(self.env.paths, self.env.cfg, backup_mod.Path(b["path"]))
        self.assertTrue(r["integrity"]["ok"])
        self.assertTrue(os.path.exists(r["safety_copy"]))
        from watchtracker.db import open_db
        self.env.conn = open_db(self.env.paths.db)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], 2)   # replayed
        for fmt in ("json", "csv"):
            e = backup_mod.export(self.env.paths, self.env.conn, fmt)
            self.assertEqual(e["tables"]["playback_session"], 2)
        # A corrupted backup is refused.
        bad = self.env.paths.backups / "bad.db"
        bad.write_bytes(b"not a database" * 100)
        self.assertFalse(backup_mod.validate(bad)["ok"])

    def _anime_session(self, aid, ep, t0, title="Show"):
        sp = Spool(self.env, src="anime-sh", launcher="anime-sh", t0=t0)
        sid = sp.session("http://127.0.0.1:1/x.m3u8", dur=100.0,
                         ident={"src": "anime-sh", "anilist": aid, "episode": ep, "title": title})
        sp.play(sid, 0, 50, dur=100.0)
        sp.end(sid, "quit", 50, 100)
        sp.bye()
        return sid

    def test_history_remove_whole_show_and_app_copy(self):
        from datetime import datetime, timezone
        from watchtracker import forget as forget_mod
        c = self._anime_db()
        c.execute("CREATE TABLE history(id INTEGER PRIMARY KEY, anilist_id INTEGER, episode REAL,"
                  " watched_at TEXT, provider TEXT, seconds_watched INTEGER)")
        now = datetime.now(timezone.utc).isoformat()
        for aid in (21, 99):
            c.execute("INSERT INTO progress VALUES (?, 1, 50, 100, 0, ?)", (aid, now))
            c.execute("INSERT INTO history(anilist_id, episode, watched_at) VALUES (?, 1, ?)", (aid, now))
        c.commit()
        t0 = int(time.time() * 1000) - 3_600_000
        for ep in (1, 2):
            self._anime_session(21, ep, t0 + ep * 300_000, "One Piece")
        self._anime_session(99, 1, t0 + 900_000, "Other")
        self.env.ingest()
        ep1 = self.env.one("SELECT id FROM media WHERE identity_key='anilist:21:e1'")[0]
        r = forget_mod.forget(self.env.paths, self.env.conn, self.env.cfg, ep1)
        self.assertEqual(r["sessions"], 2)
        self.assertTrue(os.path.exists(r["backup"]))
        self.assertEqual(r["anime-sh"], {"progress": 1, "history": 1})
        left = {row[0] for row in self.env.all(
            "SELECT m.identity_key FROM playback_session s JOIN media m ON m.id=s.media_id")}
        self.assertEqual(left, {"anilist:99:e1"})
        self.assertEqual([h["title"] for h in lib.history(self.env.conn, self.env.cfg)], ["Other"])
        self.assertEqual(c.execute("SELECT anilist_id FROM progress").fetchall(), [(99,)])
        # Watching it again starts a fresh history.
        self._anime_session(21, 1, int(time.time() * 1000), "One Piece")
        self.env.ingest()
        self.assertEqual(len(lib.history(self.env.conn, self.env.cfg)), 2)
        c.close()

    def test_episode_only_removal_keeps_the_rest(self):
        from watchtracker import forget as forget_mod
        t0 = int(time.time() * 1000) - 3_600_000
        for ep in (1, 2):
            self._anime_session(21, ep, t0 + ep * 300_000)
        self.env.ingest()
        ep1 = self.env.one("SELECT id FROM media WHERE identity_key='anilist:21:e1'")[0]
        r = forget_mod.forget(self.env.paths, self.env.conn, self.env.cfg, ep1, whole_show=False, apps=False)
        self.assertEqual(r["sessions"], 1)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], 1)

    def test_shows_removed_in_anime_sh_are_forgotten_but_not_a_wiped_database(self):
        from datetime import datetime, timezone
        from watchtracker import forget as forget_mod
        c = self._anime_db()
        c.execute("CREATE TABLE history(id INTEGER PRIMARY KEY, anilist_id INTEGER, episode REAL,"
                  " watched_at TEXT, provider TEXT, seconds_watched INTEGER)")
        now = datetime.now(timezone.utc).isoformat()
        ids = [11, 12, 13, 14, 15, 16]
        for aid in ids:
            c.execute("INSERT INTO progress VALUES (?, 1, 50, 100, 0, ?)", (aid, now))
        c.commit()
        t0 = int(time.time() * 1000) - 3_600_000
        for i, aid in enumerate(ids):
            self._anime_session(aid, 1, t0 + i * 200_000)
        self.env.ingest()
        self.assertEqual(forget_mod.apply_anime_sh_removals(self.env.paths, self.env.conn, self.env.cfg), [])
        c.execute("DELETE FROM progress WHERE anilist_id=12")          # TUI `x`
        c.commit()
        out = forget_mod.apply_anime_sh_removals(self.env.paths, self.env.conn, self.env.cfg)
        self.assertEqual([r["identity_key"] for r in out], ["anilist:12"])
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], 5)
        c.execute("DELETE FROM progress")                               # database wiped
        c.commit()
        self.assertEqual(forget_mod.apply_anime_sh_removals(self.env.paths, self.env.conn, self.env.cfg), [])
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], 5)
        c.close()

    def test_watchlist(self):
        r = lib.watchlist_add(self.env.conn, "Perfect Blue", note="recommended")
        self.assertEqual(len(lib.watchlist_list(self.env.conn)), 1)
        self.assertTrue(lib.watchlist_remove(self.env.conn, r["id"]))
        self.assertEqual(lib.watchlist_list(self.env.conn), [])


if __name__ == "__main__":
    unittest.main()
