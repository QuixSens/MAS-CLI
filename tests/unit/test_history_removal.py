"""Removing a title from the history stays removed.

  * app progress observed before the removal is not imported again - from
    anime-sh's database or MovieBox's history.json, e.g. when MovieBox was open
    and kept its own copy - while viewing after the removal imports normally
  * MovieBox's pending inbox state for the title is dropped, other titles' kept
  * several records (one film's copies from two sources) go in one transaction:
    a failure part-way leaves every record as it was
"""

from __future__ import annotations

import json
import sqlite3
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from tests.unit import test_ingest as ti
from tests.unit.test_ingest import Spool
from watchtracker import forget as forget_mod
from watchtracker import library as lib
from watchtracker.adapters import anime_sh as anime_adapter
from watchtracker.adapters import moviebox as mb_adapter


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


class RemovalSticks(ti.Base):
    _anime_db = ti.AppsAndBackup._anime_db

    def _mb_session(self, subject, t0, upto=60.0, provider="moviebox"):
        sp = Spool(self.env, src="moviebox", launcher="moviebox", t0=t0)
        sid = sp.session("https://cdn/x.mp4", dur=1200.0, ident={
            "src": "moviebox", "provider": provider, "subject_id": subject, "title": f"Film {subject}",
            "release_year": "2020", "stype": 1, "season": 0, "episode": 0})
        sp.play(sid, 0, upto, dur=1200.0)
        sp.end(sid, "quit", upto, 1200)
        sp.bye()
        self.env.ingest()
        return self.env.one("SELECT id FROM media WHERE identity_key=?", (f"moviebox:{provider}:{subject}",))[0]

    def _mb_history(self, *items):
        hp = mb_adapter.history_path(self.env.paths)
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_text(json.dumps({"watched": [], "recent": [
            {"provider": "MovieBox", "subject_id": s, "title": f"Film {s}", "stype": 1, "release_year": "2020",
             "season": 0, "episode": 0, "timestamp": int(ts), "duration_seconds": 1200, "progress_seconds": 500,
             "completed": False} for s, ts in items]}), encoding="utf-8")

    def test_moviebox_copy_is_not_imported_back(self):
        mid = self._mb_session("77", int(time.time() * 1000) - 3_600_000)
        forget_mod.forget(self.env.paths, self.env.conn, self.env.cfg, mid, apps=False)   # MovieBox kept its copy
        self._mb_history(("77", time.time() - 1800))
        r = mb_adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual((r["imported"], r.get("skipped_removed")), (0, 1))
        self.assertEqual(lib.history(self.env.conn, self.env.cfg), [])
        self.assertEqual(lib.resumable(self.env.conn, self.env.cfg), [])
        self._mb_history(("77", time.time() + 5))                   # watched in MovieBox after the removal
        self.assertEqual(mb_adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)["imported"], 1)
        self.assertEqual([h["id"] for h in lib.history(self.env.conn, self.env.cfg)], [mid])

    def test_anime_sh_copy_is_not_imported_back(self):
        c = self._anime_db()
        c.execute("INSERT INTO anime(anilist_id, title_english, format, episodes) VALUES (21,'One Piece','TV',1100)")
        c.execute("INSERT INTO progress VALUES (21, 7, 300, 1440, 0, ?)", (iso(time.time() - 1800),))
        c.commit()
        sp = Spool(self.env, src="anime-sh", launcher="anime-sh", t0=int(time.time() * 1000) - 3_600_000)
        sid = sp.session("http://127.0.0.1:1/x.m3u8", dur=1440.0,
                         ident={"src": "anime-sh", "anilist": 21, "episode": 7, "title": "One Piece"})
        sp.play(sid, 0, 60, dur=1440.0)
        sp.end(sid, "quit", 60, 1440)
        sp.bye()
        self.env.ingest()
        ep = self.env.one("SELECT id FROM media WHERE identity_key='anilist:21:e7'")[0]
        forget_mod.forget(self.env.paths, self.env.conn, self.env.cfg, ep, apps=False)
        r = anime_adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual((r["imported"], r.get("skipped_removed")), (0, 1))
        self.assertIsNone(self.env.one("SELECT * FROM media_progress WHERE media_id=?", (ep,)))
        c.execute("UPDATE progress SET updated_at=? WHERE anilist_id=21", (iso(time.time() + 5),))
        c.commit()
        self.assertEqual(anime_adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)["imported"], 1)
        c.close()

    def test_moviebox_inbox_state_for_the_title_is_dropped(self):
        inbox = mb_adapter.inbox_dir(self.env.paths)
        inbox.mkdir(parents=True)
        for name in ("MovieBox_77_0_0.json", "MovieBox_77_1_2.json", "MovieBox_770_0_0.json", "MovieBox_8_0_0.json"):
            (inbox / name).write_text("{}", encoding="utf-8")
        r = mb_adapter.forget(self.env.paths, "moviebox", "77", 1, 2)
        self.assertEqual(r["inbox_removed"], 1)
        r = mb_adapter.forget(self.env.paths, "moviebox", "77")
        self.assertEqual(r["inbox_removed"], 1)
        self.assertEqual(sorted(f.name for f in inbox.iterdir()), ["MovieBox_770_0_0.json", "MovieBox_8_0_0.json"])

    def test_several_records_go_together_or_not_at_all(self):
        t0 = int(time.time() * 1000) - 3_600_000
        a = self._mb_session("1", t0)
        b = self._mb_session("/film-1/", t0 + 600_000, provider="fourkhdhub")
        before = self.env.one("SELECT COUNT(*) FROM playback_session")[0]
        real = lib._delete_viewing

        def broken(conn, ids):
            real(conn, ids)
            raise sqlite3.OperationalError("disk I/O error")
        with mock.patch.object(lib, "_delete_viewing", broken), self.assertRaises(sqlite3.OperationalError):
            lib.remove_titles(self.env.conn, self.env.cfg, [a, b])
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], before)
        self.assertEqual(lib.removed_at(self.env.conn, a), 0)
        r = lib.remove_titles(self.env.conn, self.env.cfg, [a, b])
        self.assertEqual((r["sessions"], r["media_ids"]), (2, sorted([a, b])))
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], before - 2)
        self.assertGreater(lib.removed_at(self.env.conn, b), 0)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM media WHERE id IN (?, ?)", (a, b))[0], 2)  # kept


if __name__ == "__main__":
    unittest.main()
