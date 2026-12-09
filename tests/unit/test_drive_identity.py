"""Google Drive plays (My Drive on the website): named from the Drive file's name and joined to the
film's or show's work, and resumed through the website."""

from __future__ import annotations

import unittest

from tests.helpers import TrackerEnv
from watchtracker import actions, identity, works
from watchtracker.db import transaction


class DriveIdentity(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("drive")
        self.addCleanup(self.env.close)

    def drive(self, path, file_id="f" * 24, dur=None, media_title=None):
        with transaction(self.env.conn):
            mid, how = identity.resolve_session(
                self.env.conn, identity={"src": "drive", "file_id": file_id, "path": path},
                locator="http://127.0.0.1:5000/", locator_abs=None, stripped=False,
                duration=dur, media_title=media_title)
            works.sync(self.env.conn, [mid])
        self.assertEqual(how, "drive")
        return mid

    def row(self, mid):
        return self.env.one("SELECT * FROM media WHERE id=?", (mid,))

    def test_a_drive_film_joins_the_film_watched_elsewhere(self):
        with transaction(self.env.conn):
            mb = identity.resolve_moviebox(self.env.conn, {"provider": "hdhub4u", "subject_id": "/heart-of-the-beast/",
                                                           "title": "Heart of the Beast", "release_year": "2025",
                                                           "stype": 1}, duration=6290)
            works.sync(self.env.conn, [mb])
        d = self.drive("Heart of the Beast (2025) 1080p WEB-DL DDP5.1 x265-PSA.mkv", dur=6299.9,
                       media_title="OlaMovies")
        r = self.row(d)
        self.assertEqual((r["kind"], r["title"], r["year"]), ("movie", "Heart of the Beast", 2025))
        self.assertTrue(r["identity_key"].startswith("drive:"))
        self.assertEqual(r["work_id"], self.row(mb)["work_id"])
        # the same file again is the same record
        self.assertEqual(self.drive("Heart of the Beast (2025) 1080p WEB-DL DDP5.1 x265-PSA.mkv", dur=6299.9), d)

    def test_episodes_get_their_show_and_number(self):
        e = self.drive("Panchayat S04/Panchayat.S04E05.1080p.AMZN.WEB-DL.mkv", file_id="e" * 24, dur=2100)
        r = self.row(e)
        self.assertEqual((r["kind"], r["season_number"], r["episode_number"]), ("episode", 4, 5.0))
        self.assertEqual(self.row(r["parent_id"])["kind"], "series")

    def test_resumed_through_the_website(self):
        d = self.drive("Hard Boiled 1992 1080p BluRay.mkv", file_id="abc123" * 4, dur=7600)
        plan = actions.resume_plan(self.env.conn, self.env.cfg, d)
        self.assertEqual((plan.route, plan.target), ("drive", "abc123" * 4))

    def test_another_cut_with_the_same_name_is_kept_apart(self):
        a = self.drive("Inception.mkv", file_id="a" * 24, dur=8880)
        b = self.drive("Inception.mkv", file_id="b" * 24, dur=5400)
        self.assertNotEqual(a, b)
        self.assertEqual(self.row(a)["kind"], "movie")


class ResumeLead(unittest.TestCase):
    """A short peek at one copy does not take the resume point away from another copy."""

    def row(self, id, pos, at, completed=False):
        return {"id": id, "resume_position": pos, "resume_at": at, "latest_completed": int(completed),
                "last_completed_at": at if completed else None, "last_watched_at": at}

    def test_a_peek_does_not_override_a_real_position(self):
        from watchtracker.config import Config
        from watchtracker.library import _resume_lead
        cfg = Config()
        mb, drive = self.row(1, 176.0, 1000), self.row(2, 24.7, 2000)
        self.assertEqual(_resume_lead([mb, drive], cfg)["id"], 1)
        # watched on long enough, the newer copy wins
        self.assertEqual(_resume_lead([mb, self.row(2, 300.0, 2000)], cfg)["id"], 2)
        # only peeks: the newest
        self.assertEqual(_resume_lead([self.row(1, 5, 1000), self.row(2, 9, 2000)], cfg)["id"], 2)
        # a completion counts as real
        self.assertEqual(_resume_lead([self.row(1, 0, 1000, completed=True), drive], cfg)["id"], 1)


if __name__ == "__main__":
    unittest.main()
