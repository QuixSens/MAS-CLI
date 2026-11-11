"""Opt-in (RP_RUN=1): the real-playback control matrix as a unittest. Drives YOUR pointer and keyboard (real OS input) against a
real mpv window, so it is not part of run_all. Local sources always; live sources only with RP_LIVE=1 (internet).

  set RP_RUN=1 & vendor\python\python.exe -s -m unittest tests.realplay.test_matrix -v      (PYTHONPATH=".;src;envs/web;envs/web-test")
Results: tests\results\realplay.json / realplay.md. A FAIL row fails the test; N/A and UNVERIFIED rows are reported, never counted as passes.
"""
import json
import os
import unittest

from tests.realplay import run_matrix as R


@unittest.skipUnless(os.environ.get("RP_RUN") == "1", "drives the real pointer/keyboard: set RP_RUN=1")
class Matrix(unittest.TestCase):
    def run_source(self, name):
        R.main([name])
        rows = json.loads((R.RESULTS / "realplay.json").read_text("utf-8"))[name]["rows"]
        failed = [f"{r['control']}: {r['detail'][:200]}" for r in rows if r["status"] == "FAIL"]
        self.assertFalse(failed, "\n".join(failed))

    def test_local_movie(self):
        self.run_source("local-movie")

    def test_local_series(self):
        self.run_source("local-series")

    @unittest.skipUnless(os.environ.get("RP_LIVE") == "1", "live: RP_LIVE=1")
    def test_anime(self):
        self.run_source("anime")

    @unittest.skipUnless(os.environ.get("RP_LIVE") == "1", "live: RP_LIVE=1")
    def test_moviebox_movie(self):
        self.run_source("moviebox-movie")

    @unittest.skipUnless(os.environ.get("RP_LIVE") == "1", "live: RP_LIVE=1")
    def test_moviebox_series(self):
        self.run_source("moviebox-series")


if __name__ == "__main__":
    unittest.main()
