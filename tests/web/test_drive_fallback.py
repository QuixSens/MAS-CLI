"""A Drive copy that was deleted from the Drive: Play falls back to another source's copy of the same film."""

from __future__ import annotations

import unittest

from tests.helpers import TrackerEnv
from tests.web.common import make_app
from watchtracker import identity, works
from watchtracker.db import transaction


class DriveFallback(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("drive-fallback")
        self.addCleanup(self.env.close)
        self.app = make_app(self.env)

    def test_a_deleted_drive_file_falls_back_to_the_hub_copy(self):
        c = self.env.conn
        with transaction(c):
            mb = identity.resolve_moviebox(c, {"provider": "fourkhdhub", "subject_id": "/heart-of-the-beast/",
                                               "title": "Heart of the Beast", "release_year": "2026", "stype": 1},
                                           duration=6290)
            d, _ = identity.resolve_session(
                c, identity={"src": "drive", "file_id": "f" * 24, "path": "Heart of the Beast (2026) 720p.mkv"},
                locator="http://127.0.0.1:5000/", locator_abs=None, stripped=False, duration=6299.9)
            works.sync(c, [mb, d])
        key, _label = self.app._stream_copy(d)
        self.assertEqual(key, "moviebox:fourkhdhub:/heart-of-the-beast/")

    def test_no_other_copy(self):
        with transaction(self.env.conn):
            d, _ = identity.resolve_session(
                self.env.conn, identity={"src": "drive", "file_id": "g" * 24, "path": "Lonely Film (2024).mkv"},
                locator="http://127.0.0.1:5000/", locator_abs=None, stripped=False, duration=5000)
            works.sync(self.env.conn, [d])
        self.assertIsNone(self.app._stream_copy(d))


if __name__ == "__main__":
    unittest.main()
