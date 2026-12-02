"""Stopping players (watchtracker.player_ctl) with the real bundled mpv, headless.

A player that answers quits by itself; one that is frozen (its process suspended: the closest thing to a hung core)
is ended within the time limits; a pid that is not the player any more is never touched; overlapping stops share one;
the daemon's watch ends only what cannot be ended otherwise. A frozen player's session is recovered at its last
checkpoint and the next player is unaffected.
"""

from __future__ import annotations

import ctypes
import subprocess
import threading
import time
import unittest
import uuid
from types import SimpleNamespace

from tests.helpers import MPV, NO_WINDOW, TrackerEnv, make_media
from watchtracker import player_ctl
from watchtracker.ingest import Ingestor
from watchtracker.player_ctl import CHECK_EVERY_S, HUNG_AFTER_S, PlayerUnreachable, PlayerWatch, StopResult
from watchtracker.winproc import UNKNOWN_EXIT, ProcessWatch, pid_alive

_ntdll = ctypes.WinDLL("ntdll")
_k32 = ctypes.WinDLL("kernel32")
_k32.OpenProcess.restype = ctypes.c_void_p


def suspend(pid: int) -> None:
    h = _k32.OpenProcess(0x0800, False, pid)
    _ntdll.NtSuspendProcess(ctypes.c_void_p(h))
    _k32.CloseHandle(ctypes.c_void_p(h))


def wait(pred, timeout=10.0, what="condition"):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


class Base(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("playerctl")
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait(5)
        self.env.close()

    def mpv(self, *extra, media=None, pipe=True) -> tuple[subprocess.Popen, str]:
        name = rf"\\.\pipe\wt-ctl-{uuid.uuid4().hex[:8]}"
        p = subprocess.Popen([str(MPV), "--idle=no", "--no-terminal", *([f"--input-ipc-server={name}"] if pipe else []),
                              *extra, "--", str(media or make_media("web-60s.mkv", 60))],
                             env=self.env.env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        self.procs.append(p)
        if pipe:
            def up():
                try:
                    return player_ctl.request(name, ["get_property", "time-pos"], 1) is not None
                except PlayerUnreachable:
                    return False
            wait(up, 15, "mpv playing")
        return p, name


class Stop(Base):
    def test_a_player_that_answers_quits_by_itself(self):
        p, name = self.mpv("--pause")
        r = player_ctl.stop(p.pid, ipc=name)
        self.assertEqual((r.how, r.stopped), ("quit", True))
        self.assertLess(r.ms, 3000)
        self.assertEqual(p.wait(2), 0)                                # mpv's own exit code: a normal shutdown
        self.assertEqual(player_ctl.stop(p.pid, ipc=name).how, "gone")

    def test_a_frozen_player_is_ended_within_the_limits(self):
        p, name = self.mpv()
        suspend(p.pid)
        self.assertIs(player_ctl.responds(p.pid, name, 0.5), False)
        began = time.time()
        r = player_ctl.stop(p.pid, ipc=name, quit_wait=1.0, close_wait=0.5)
        self.assertEqual(r.how, "terminated", r)
        self.assertLess(time.time() - began, 4)
        self.assertEqual(p.wait(2), player_ctl.KILLED_EXIT)
        self.assertFalse(pid_alive(p.pid))

    def test_kill_false_leaves_it(self):
        p, name = self.mpv()
        suspend(p.pid)
        self.assertEqual(player_ctl.stop(p.pid, ipc=name, quit_wait=0.5, close_wait=0.3, kill=False).how, "failed")
        self.assertIsNone(p.poll())

    def test_a_player_without_a_pipe_is_still_ended(self):
        p, _ = self.mpv(pipe=False)
        time.sleep(1.5)
        r = player_ctl.stop(p.pid, ipc=r"\\.\pipe\no-such-pipe", quit_wait=0.5, close_wait=0.5)
        self.assertTrue(r.stopped, r)
        wait(lambda: p.poll() is not None, 3, "exit")

    def test_never_another_process(self):
        other = subprocess.Popen(["cmd.exe", "/c", "ping -n 30 127.0.0.1 >nul"], creationflags=NO_WINDOW)
        self.procs.append(other)
        self.assertEqual(player_ctl.stop(other.pid, quit_wait=0.3, close_wait=0.2).how, "not_a_player")
        p, name = self.mpv("--pause")                                 # an mpv, but younger than the player meant
        self.assertEqual(player_ctl.stop(p.pid, started_ms=int(time.time() * 1000) - 60_000, ipc=name).how, "not_a_player")
        self.assertIsNone(other.poll())
        self.assertIsNone(p.poll())

    def test_overlapping_stops_share_one(self):
        p, name = self.mpv()
        suspend(p.pid)
        out = []
        ts = [threading.Thread(target=lambda: out.append(player_ctl.stop(p.pid, ipc=name, quit_wait=0.6, close_wait=0.3)))
              for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(15)
        self.assertEqual(sorted(r.how for r in out), ["gone", "gone", "gone", "terminated"])

    def test_many_players_in_a_row(self):
        for _ in range(4):
            p, name = self.mpv()
            self.assertEqual(player_ctl.stop(p.pid, ipc=name).how, "quit")
            self.assertEqual(p.wait(2), 0)

    def test_a_process_gone_before_it_is_watched_has_no_invented_exit_code(self):
        self.assertEqual(ProcessWatch(0x7FFFFFF0).poll(), UNKNOWN_EXIT)

    def test_a_frozen_players_session_is_recovered_and_the_next_one_is_clean(self):
        ing = Ingestor(self.env.conn, self.env.paths, self.env.cfg, crash_grace_ms=0)
        p, name = self.mpv()
        wait(lambda: (player_ctl.request(name, ["get_property", "time-pos"], 1) or 0) > 3.2, 15, "3 s played")
        suspend(p.pid)
        self.assertEqual(player_ctl.stop(p.pid, ipc=name, quit_wait=0.5, close_wait=0.3).how, "terminated")
        p.wait(2)
        ing.run_once()
        ing.run_once()
        s = self.env.one("SELECT state, end_cause, last_position FROM playback_session")
        self.assertEqual((s[0], s[1]), ("crashed", "crash"))
        self.assertGreater(s[2], 1.5)
        p2, name2 = self.mpv()
        wait(lambda: (player_ctl.request(name2, ["get_property", "time-pos"], 1) or 0) > 1, 15, "second player")
        self.assertEqual(player_ctl.stop(p2.pid, ipc=name2).how, "quit")
        p2.wait(2)
        ing.run_once()
        rows = [tuple(r) for r in self.env.all("SELECT state FROM playback_session ORDER BY started_at")]
        self.assertEqual(rows, [("crashed",), ("ended",)])
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM ingest_error")[0], 0)


class Watch(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("playerwatch")
        self.c = self.env.conn
        self.t = 1000.0
        self.wall = 10_000_000
        self.state = SimpleNamespace(hung=False, answers=True, windows=[1], alive=True)
        self.stopped = []
        self.w = PlayerWatch(clock=lambda: self.t, alive=lambda pid, s: self.state.alive, hung=lambda pid: self.state.hung,
                             answers=lambda pid, ipc: self.state.answers, windows=lambda pid: self.state.windows,
                             stopper=lambda row: self.stopped.append(row["pid"]) or StopResult(row["pid"], "terminated", 1),
                             now_ms=lambda: self.wall)
        self.c.execute("INSERT INTO player_instance(id, pid, spool_file, status, started_at) VALUES ('i', 77, 'f', 'active', ?)",
                       (self.wall - 1000,))

    def tearDown(self):
        self.env.close()

    def run_for(self, seconds):
        end = self.t + seconds
        while self.t < end:
            self.w.check(self.c)
            self.t += CHECK_EVERY_S
            self.wall += int(CHECK_EVERY_S * 1000)

    def test_a_dead_player_is_ended_after_the_limit_and_only_then(self):
        self.state.hung, self.state.answers = True, False
        self.run_for(HUNG_AFTER_S - CHECK_EVERY_S)
        self.assertEqual(self.stopped, [])
        self.run_for(3 * CHECK_EVERY_S)
        self.assertEqual(self.stopped, [77])

    def test_a_busy_window_with_a_live_core_is_left_alone(self):
        self.state.hung = True
        for answers in (True, None):
            self.state.answers = answers
            self.run_for(200)
        self.assertEqual(self.stopped, [])

    def test_a_player_that_recovers_starts_over(self):
        self.state.hung, self.state.answers = True, False
        self.run_for(20)
        self.state.hung = False
        self.run_for(10)
        self.state.hung = True
        self.run_for(20)
        self.assertEqual(self.stopped, [])

    def test_time_asleep_does_not_count(self):
        self.state.hung, self.state.answers = True, False
        self.run_for(10)
        self.t += 8 * 3600
        self.run_for(15)
        self.assertEqual(self.stopped, [])

    def test_stuck_opening_without_a_window(self):
        self.state.windows = []
        self.c.execute("INSERT INTO playback_session(id, instance_id, source_app, started_at, created_at, updated_at)"
                       " VALUES ('s', 'i', 'moviebox', 1, 1, 1)")
        self.run_for(150)
        self.assertEqual(self.stopped, [])                            # it may still open
        self.run_for(120)
        self.assertEqual(self.stopped[:1], [77])

    def test_a_headless_player_that_plays_or_idles_is_left_alone(self):
        self.state.windows = []
        self.run_for(400)                                             # idle: nothing was opened
        self.c.execute("INSERT INTO playback_session(id, instance_id, source_app, started_at, first_play_at, created_at,"
                       " updated_at) VALUES ('s', 'i', 'mpv', 1, 2, 1, 1)")
        self.run_for(400)
        self.assertEqual(self.stopped, [])

    def test_a_gone_player_is_not_stopped(self):
        self.state.hung, self.state.answers, self.state.alive = True, False, False
        self.run_for(200)
        self.assertEqual(self.stopped, [])


if __name__ == "__main__":
    unittest.main()
