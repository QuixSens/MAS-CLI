"""Daily backups and the Up next list, on a scratch tracker."""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path

from tests.helpers import TrackerEnv
from tests.unit.test_ingest import Spool
from watchtracker import backup, library as lib
from watchtracker.ingest import Ingestor


def dead(pid, started):
    return False


class Daily(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("daily-backup")
        self.addCleanup(self.env.close)

    def files(self):
        return sorted(p.name for p in self.env.paths.backups.glob("daily-*.db"))

    def test_makes_a_verified_copy_once_a_day(self):
        made = backup.daily(self.env.paths, self.env.conn, 14)
        self.assertTrue(made["ok"])
        self.assertTrue(Path(made["path"] + ".sha256").exists())
        self.assertTrue(backup.validate(Path(made["path"]))["ok"])
        self.assertIsNone(backup.daily(self.env.paths, self.env.conn, 14))    # not due again yet
        self.assertEqual(len(self.files()), 1)

    def test_a_day_later_it_makes_another_and_prunes_to_the_limit(self):
        for i in range(3):
            made = backup.daily(self.env.paths, self.env.conn, 2)
            self.assertIsNotNone(made)
            old = time.time() - 2 * 86400 - i * 86400
            os.utime(made["path"], (old, old))
            time.sleep(1.1)          # one file per second: the name holds the time
        left = self.files()
        self.assertEqual(len(left), 2)
        for name in left:
            self.assertTrue((self.env.paths.backups / (name + ".sha256")).exists())

    def test_the_daemon_hook_makes_one_and_survives_a_failure(self):
        from unittest import mock

        from watchtracker import daemon

        daemon._daily_backup(self.env.paths, self.env.conn, self.env.cfg)
        self.assertEqual(len(self.files()), 1)
        with mock.patch.object(backup, "daily", side_effect=OSError("disk full")):
            daemon._daily_backup(self.env.paths, self.env.conn, self.env.cfg)     # logged, not raised

    def test_zero_turns_it_off(self):
        self.assertIsNone(backup.daily(self.env.paths, self.env.conn, 0))
        self.assertEqual(self.files(), [])


class UpNext(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("up-next")
        self.addCleanup(self.env.close)
        self.env.ingestor = Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=dead, crash_grace_ms=0)
        self.t0 = int(time.time() * 1000) - 3_600_000

    def watch(self, aid, ep, *, to=1400.0, episodes=None, t=0):
        sp = Spool(self.env, src="anime-sh", launcher="anime-sh", t0=self.t0 + t)
        ident = {"src": "anime-sh", "anilist": aid, "episode": ep, "title": f"Show {aid}"}
        if episodes:
            ident["episodes"] = episodes
        s = sp.session(f"http://127.0.0.1:1/{aid}-{ep}.m3u8", dur=1400.0, ident=ident)
        sp.play(s, 0, to, dur=1400.0)
        sp.end(s, "eof" if to >= 1400 else "quit", to, 1400.0)
        sp.bye()
        self.env.ingest()

    def nexts(self):
        return [(r["identity_key"], r["next_episode"]) for r in lib.up_next(self.env.conn)]

    def test_a_finished_episode_offers_the_next(self):
        self.watch(5, 3)
        self.assertEqual(self.nexts(), [("anilist:5:e3", 4)])

    def test_the_last_episode_offers_nothing(self):
        self.watch(5, 12, episodes=12)
        self.assertEqual(self.nexts(), [])

    def test_a_started_next_episode_is_left_to_continue_watching(self):
        self.watch(5, 3, t=0)
        self.watch(5, 4, to=300.0, t=10_000)
        self.assertEqual(self.nexts(), [])

    def test_a_next_episode_opened_for_seconds_stays_up_next(self):
        # Under Continue watching's 30 s it is not listed there; dropping it here too lost the show (Panchayat
        # S4E5 stopped at 8 s, 2026-12-10).
        self.watch(5, 3, t=0)
        self.watch(5, 4, to=8.0, t=10_000)
        self.assertEqual(self.nexts(), [("anilist:5:e3", 4)])

    def test_a_rewatch_skips_to_the_first_unfinished(self):
        self.watch(5, 3, t=0)
        self.watch(5, 4, t=10_000)
        self.watch(5, 3, t=20_000)         # the newest finish, but 4 is done
        self.assertEqual([n for _, n in self.nexts()], [5])

    def test_a_show_left_alone_drops_off(self):
        self.t0 -= 60 * 86_400_000
        self.watch(5, 3)
        self.assertEqual(self.nexts(), [])

    def test_shows_come_newest_first(self):
        self.watch(5, 1, t=0)
        self.watch(6, 1, t=10_000)
        self.assertEqual([k for k, _ in self.nexts()], ["anilist:6:e1", "anilist:5:e1"])

    def test_audio_language_round_trip(self):
        self.assertIsNone(lib.audio_language(self.env.conn, 5))
        lib.set_audio_language(self.env.conn, 5, "hi")
        self.assertEqual(lib.audio_language(self.env.conn, 5), "hi")
        lib.set_audio_language(self.env.conn, 5, None)
        self.assertIsNone(lib.audio_language(self.env.conn, 5))


if __name__ == "__main__":
    unittest.main()
