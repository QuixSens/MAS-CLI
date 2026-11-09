"""`watch resume` / `watch play` behaviour, pinned before the launch/resume
logic moved into watchtracker.actions (shared with the website), and kept as
the regression test afterwards.

The CLI runs in-process against an isolated data directory; only the steps
that would start a program (mpv, anime-sh) or touch an app's own store are
replaced by recorders. Expected output is spelled out literally, so any change
in what a user sees fails here.
"""

import contextlib
import io
import os
import unittest
from unittest import mock

from tests.helpers import MEDIA, TrackerEnv, make_media
from tests.unit.test_ingest import Spool
from watchtracker import cli
from watchtracker.ingest import Ingestor
from watchtracker.model import fmt_clock


def dead(pid, started):
    return False


class ResumeCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("resume-cli")
        cls.env.ingestor = Ingestor(cls.env.conn, cls.env.paths, cls.env.cfg, alive=dead, crash_grace_ms=0)
        cls.clip = str(make_media("clip.mkv", 30))
        sp = Spool(cls.env, launcher="cli")
        s = sp.session(cls.clip, dur=30.0)
        sp.play(s, 0, 21.3, dur=30.0)
        sp.end(s, "quit", 21.3, 30.0)
        s = sp.session(r"D:\Nowhere\Missing Film (1999).mkv", dur=100.0)
        sp.play(s, 0, 40, dur=100.0)
        sp.end(s, "quit", 40, 100.0)
        done = str(MEDIA / "anime-ep.mkv")
        s = sp.session(done, dur=20.0)
        sp.play(s, 0, 20, dur=20.0)
        sp.emit("eofr", sid=s, pos=20, dur=20)
        sp.end(s, "eof", 20, 20.0)
        sp.bye()
        sa = Spool(cls.env, src="anime-sh", launcher="anime-sh")
        s = sa.session("http://127.0.0.1:1/x.m3u8", dur=1400.0,
                       ident={"src": "anime-sh", "anilist": 21, "episode": 3, "title": "One Piece"})
        sa.play(s, 0, 40, dur=1400.0)
        sa.end(s, "quit", 40, 1400.0)
        sa.bye()
        sm = Spool(cls.env, src="moviebox", launcher="moviebox")
        s = sm.session("https://cdn.example/v.mp4", dur=6000.0,
                       ident={"src": "moviebox", "provider": "moviebox", "subject_id": "9001",
                              "season": 0, "episode": 0})
        sm.emit("meta", sid=s, src="moviebox", title="Test Movie", stype=1, release_year="2021")
        sm.play(s, 0, 50, dur=6000.0)
        sm.end(s, "quit", 50, 6000.0)
        sm.bye()
        cls.env.ingest()

        def mid(sql, *p):
            return cls.env.one(sql, p)[0]
        cls.file_id = mid("SELECT media_id FROM media_source WHERE locator=? COLLATE NOCASE", cls.clip)
        cls.missing_id = mid("SELECT id FROM media WHERE title='Missing Film'")
        cls.done_id = mid("SELECT media_id FROM media_source WHERE locator=? COLLATE NOCASE", done)
        cls.anime_id = mid("SELECT id FROM media WHERE identity_key='anilist:21:e3'")
        cls.mb_id = mid("SELECT id FROM media WHERE identity_key='moviebox:moviebox:9001'")

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def run_cli(self, *args):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"WATCHTRACKER_DATA_DIR": str(self.env.paths.data)}), \
                mock.patch("watchtracker.launch.play", return_value=0) as play, \
                mock.patch("watchtracker.adapters.anime_sh.launch", return_value=7) as a_launch, \
                mock.patch("watchtracker.adapters.anime_sh.sync_back", return_value={}) as a_sync, \
                mock.patch("watchtracker.adapters.moviebox.sync_back", return_value={}) as m_sync, \
                contextlib.redirect_stdout(out):
            rc = cli.main(list(args))
        return rc, out.getvalue(), {"play": play, "anime_launch": a_launch, "anime_sync": a_sync,
                                    "moviebox_sync": m_sync}

    def label(self, media_id):
        from watchtracker.identity import display_label
        return display_label(self.env.conn, media_id)

    def test_local_file_resumes_in_mpv(self):
        rc, out, m = self.run_cli("resume", str(self.file_id))
        self.assertEqual(rc, 0)
        self.assertEqual(out, f"Resuming {self.label(self.file_id)} at {fmt_clock(21.3)}\n")
        args, kw = m["play"].call_args
        self.assertEqual(os.path.normcase(args[1]), os.path.normcase(self.clip))
        self.assertAlmostEqual(kw["start"], 21.3, places=3)
        self.assertEqual(kw["detach"], False)
        m["anime_launch"].assert_not_called()

    def test_detach_is_passed_through(self):
        rc, _out, m = self.run_cli("resume", str(self.file_id), "--detach")
        self.assertEqual(m["play"].call_args.kwargs["detach"], True)

    def test_from_start(self):
        rc, out, m = self.run_cli("resume", str(self.file_id), "--from-start")
        self.assertEqual(rc, 0)
        self.assertEqual(out, f"Resuming {self.label(self.file_id)} at 00:00\n")
        self.assertEqual(m["play"].call_args.kwargs["start"], 0.0)

    def test_completed_title_restarts(self):
        rc, out, m = self.run_cli("resume", str(self.done_id))
        self.assertEqual(rc, 0)
        self.assertEqual(m["play"].call_args.kwargs["start"], 0.0)

    def test_missing_file(self):
        rc, out, m = self.run_cli("resume", str(self.missing_id))
        self.assertEqual(rc, 1)
        self.assertEqual(out, (
            f"{self.label(self.missing_id)}: no playable source is available (file moved or the stream link"
            " was not replayable).\n"
            "Resume position is 00:40; play the file with: .\\watch.ps1 play <path> --start 40\n"))
        m["play"].assert_not_called()

    def test_anime_goes_to_anime_sh(self):
        rc, out, m = self.run_cli("resume", str(self.anime_id))
        self.assertEqual(rc, 7)
        self.assertEqual(out, f"Opening {self.label(self.anime_id)} in anime-sh at 00:40 (synced progress)...\n")
        m["anime_sync"].assert_called_once()
        self.assertEqual(m["anime_launch"].call_args.args[1], ["play", "anilist:21", "-e", "3"])
        m["play"].assert_not_called()

    def test_moviebox_points_to_the_tui(self):
        rc, out, m = self.run_cli("resume", str(self.mb_id))
        self.assertEqual(rc, 0)
        self.assertEqual(out, (
            f"{self.label(self.mb_id)}: resume position 00:50.\n"
            "MovieBox streams use short-lived links, so it is resumed from MovieBox itself:\n"
            "  .\\run-moviebox.ps1   then open it from Continue Watching (the position is synced).\n"))
        m["moviebox_sync"].assert_called_once()
        m["play"].assert_not_called()

    def test_unknown_media(self):
        rc, out, _m = self.run_cli("resume", "99999")
        self.assertEqual((rc, out), (1, "No media with id 99999\n"))

    def test_list(self):
        rc, out, _m = self.run_cli("resume")
        self.assertEqual(rc, 0)
        for listed in (self.missing_id, self.anime_id, self.mb_id):
            self.assertIn(self.label(listed), out)
        self.assertIn("Resume one with: .\\watch.ps1 resume <ID>", out)
        # Not listed: stopped before resumable_min_seconds (21.3 s < 30 s), and a
        # completed title under resume_completed = "restart".
        self.assertNotIn(self.label(self.file_id), out)
        self.assertNotIn(self.label(self.done_id), out)

    def test_play_records_launcher_cli(self):
        with mock.patch("watchtracker.launch.run_foreground", return_value=0) as fg, \
                mock.patch("watchtracker.daemon.start_detached", return_value=True), \
                mock.patch.dict(os.environ, {"WATCHTRACKER_DATA_DIR": str(self.env.paths.data)}), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(["play", self.clip, "--start", "5"])
        self.assertEqual(rc, 0)
        cmd = fg.call_args.args[0]
        self.assertTrue(cmd[0].lower().endswith("mpv.exe"))
        self.assertEqual(cmd[1:4], ["--idle=no", "--script-opts-append=watchtracker-source=cli", "--start=5.000"])
        self.assertEqual(cmd[-2], "--")
        self.assertEqual(os.path.normcase(cmd[-1]), os.path.normcase(self.clip))


    def test_play_detach_same_command_and_flags(self):
        with mock.patch("watchtracker.launch.subprocess.Popen") as popen, \
                mock.patch("watchtracker.daemon.start_detached", return_value=True), \
                mock.patch.dict(os.environ, {"WATCHTRACKER_DATA_DIR": str(self.env.paths.data)}), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = cli.main(["play", self.clip, "--detach"])
        self.assertEqual(rc, 0)
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[1:3], ["--idle=no", "--script-opts-append=watchtracker-source=cli"])
        self.assertEqual(os.path.normcase(cmd[-1]), os.path.normcase(self.clip))
        kw = popen.call_args.kwargs
        self.assertEqual(kw["creationflags"], 0x00000008 | 0x00000200)
        self.assertEqual(kw["env"]["TMP"], str(self.env.paths.tmp / "mpv"))

    def test_resume_plan_matches_cli_routes(self):
        from watchtracker import actions
        plan = actions.resume_plan
        conn, cfg = self.env.conn, self.env.cfg
        self.assertIsNone(plan(conn, cfg, 99999))
        p = plan(conn, cfg, self.file_id)
        self.assertEqual((p.route, p.target_kind), ("mpv", "file"))
        self.assertAlmostEqual(p.position, 21.3, places=3)
        self.assertEqual(plan(conn, cfg, self.file_id, from_start=True).position, 0.0)
        self.assertEqual(plan(conn, cfg, self.missing_id).route, "unavailable")
        self.assertEqual(plan(conn, cfg, self.done_id).position, 0.0)
        a = plan(conn, cfg, self.anime_id)
        self.assertEqual((a.route, a.app_args), ("anime-sh", ("play", "anilist:21", "-e", "3")))
        self.assertEqual(plan(conn, cfg, self.mb_id).route, "moviebox")


if __name__ == "__main__":
    unittest.main()
