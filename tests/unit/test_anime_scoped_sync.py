"""Phase 2 additions to the anime-sh adapter: sync_back(only=(id, episode))
writes back exactly one episode and stands back while the anime-sh TUI runs;
the unscoped form (what the CLI calls) behaves as before."""

import time
import unittest
from datetime import datetime, timezone

from tests.unit.test_ingest import AppsAndBackup, Base, Spool
from watchtracker.adapters import anime_sh as anime_adapter


class ScopedSyncBack(Base):
    _anime_db = AppsAndBackup._anime_db      # the same anime-sh schema fixture, without its tests

    def _seed(self):
        c = self._anime_db()
        old = datetime.fromtimestamp(time.time() - 7200, timezone.utc).isoformat()
        c.execute("INSERT INTO anime(anilist_id, title_english, format, episodes) VALUES (21,'One Piece','TV',1100)")
        for ep in (7, 8):
            c.execute("INSERT INTO progress VALUES (21, ?, 60, 1440, 0, ?)", (ep, old))
        c.commit()
        sp = Spool(self.env, src="anime-sh", launcher="anime-sh", t0=int(time.time() * 1000) - 600_000)
        for ep, end in ((7, 700), (8, 800)):              # canonical progress, newer than anime-sh's own
            sid = sp.session("http://127.0.0.1:1/x.m3u8", dur=1440.0,
                             ident={"src": "anime-sh", "anilist": 21, "episode": ep, "title": "One Piece"})
            sp.play(sid, end - 100, end, dur=1440.0)
            sp.end(sid, "quit", end, 1440)
        sp.bye()
        self.env.ingest()
        return c

    def row(self, c, ep):
        return c.execute("SELECT position_s FROM progress WHERE anilist_id=21 AND episode=?", (ep,)).fetchone()[0]

    def test_only_the_named_episode(self):
        c = self._seed()
        r = anime_adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg, only=(21, 8))
        self.assertEqual((r["updated"], r["items"]), (1, ["anilist:21 ep 8 -> 800s"]))
        self.assertEqual((self.row(c, 7), self.row(c, 8)), (60, 800))
        # The unscoped form (CLI) still writes everything that is behind.
        r = anime_adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual(r["updated"], 1)
        self.assertEqual(self.row(c, 7), 700)

    def test_stands_back_while_anime_sh_runs(self):
        c = self._seed()
        self.assertFalse(anime_adapter.tui_running(self.env.paths))
        # anime-sh running as its own process holds the lock (adapters.anime_sh.launch); simulate it:
        import subprocess
        import sys
        code = ("import sys,time; sys.path.insert(0, sys.argv[1]); from watchtracker.winproc import FileLock;"
                "l=FileLock(sys.argv[2]); assert l.acquire(); print('held', flush=True); time.sleep(30)")
        p = subprocess.Popen([sys.executable, "-c", code, str(self.env.paths.root / "src"),
                              str(self.env.paths.run / "anime-sh.lock")], stdout=subprocess.PIPE)
        self.assertEqual(p.stdout.readline().strip(), b"held")
        try:
            self.assertTrue(anime_adapter.tui_running(self.env.paths))
            r = anime_adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg, only=(21, 8))
            self.assertEqual(r["updated"], 0)
            self.assertIn("anime-sh is open", r["note"])
            self.assertEqual(self.row(c, 8), 60)
            # The CLI's unscoped call is unchanged (it runs before it starts anime-sh itself).
            self.assertEqual(anime_adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)["updated"], 2)
        finally:
            p.kill()
            p.wait()
        self.assertFalse(anime_adapter.tui_running(self.env.paths))


del AppsAndBackup   # imported for its fixture only; not collected again from this module

if __name__ == "__main__":
    unittest.main()
