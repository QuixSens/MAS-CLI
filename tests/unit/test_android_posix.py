"""POSIX branches of winproc (fake /proc), WATCHTRACKER_ROOT, and the in-process ingester.

The POSIX code cannot run for real on Windows, so /proc is a temp folder (winproc._PROC) and
os.kill / os.waitpid are replaced by fakes - os.kill(pid, 0) would TERMINATE a process on Windows."""

import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers
from tests.helpers import TrackerEnv
from watchtracker import daemon, winproc
from watchtracker.paths import Paths

CLK = 100
BTIME = 1_700_000_000


def stat_line(pid, comm="python", state="S", start_ticks=5000, utime=300, stime=50):
    # pid (comm) state ppid pgrp session tty tpgid flags minflt cminflt majflt cmajflt utime stime
    # cutime cstime priority nice threads itrealvalue starttime vsize rss ...
    rest = [state, 1, 1, 1, 0, -1, 0, 0, 0, 0, 0, utime, stime, 0, 0, 20, 0, 1, 0, start_ticks, 123456, 789]
    return f"{pid} ({comm}) " + " ".join(str(x) for x in rest) + " 0 0\n"


class FakeProc:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="fakeproc-", dir=str(helpers.ROOT / "tmp")))
        (self.dir / "stat").write_text(f"cpu  1 2 3\nbtime {BTIME}\nprocesses 99\n", encoding="utf-8")

    def add(self, pid, **kw):
        d = self.dir / str(pid)
        d.mkdir(exist_ok=True)
        (d / "stat").write_text(stat_line(pid, **kw), encoding="utf-8")
        (d / "status").write_text("Name:\tpython\nVmHWM:\t  20480 kB\nVmRSS:\t  10240 kB\n", encoding="utf-8")

    def remove(self, pid):
        shutil.rmtree(self.dir / str(pid), ignore_errors=True)


class PosixProc(unittest.TestCase):
    def setUp(self):
        self.fp = FakeProc()
        self.addCleanup(shutil.rmtree, self.fp.dir, True)
        self.alive_pids: set[int] = set()

        def fake_kill(pid, sig):
            if sig != 0:
                raise AssertionError("tests never send real signals")
            if pid not in self.alive_pids:
                raise ProcessLookupError(pid)

        for p in (mock.patch.object(winproc, "_PROC", str(self.fp.dir)),
                  mock.patch.object(winproc, "IS_WINDOWS", False),
                  mock.patch.object(winproc, "_clk_tck", lambda: CLK),
                  mock.patch.object(winproc.os, "kill", fake_kill)):
            p.start()
            self.addCleanup(p.stop)

    def test_start_time_from_stat_and_btime(self):
        self.fp.add(4242, comm="my app (x)", start_ticks=5000)        # parentheses in the command name
        info = winproc.process_info(4242)
        self.assertTrue(info.alive)
        self.assertEqual(info.create_ms, int((BTIME + 5000 / CLK) * 1000))

    def test_missing_proc_entry_falls_back_to_signal_zero(self):
        self.assertFalse(winproc.process_info(777).alive)
        self.alive_pids.add(777)
        info = winproc.process_info(777)                               # hidden /proc/<pid>, process exists
        self.assertTrue(info.alive)
        self.assertIsNone(info.create_ms)

    def test_zombie_is_dead(self):
        self.fp.add(10, state="Z")
        self.assertFalse(winproc.pid_alive(10))

    def test_invalid_pids(self):
        for pid in (0, -1, None):
            self.assertFalse(winproc.pid_alive(pid))

    def test_boottime_fallback_without_proc_stat(self):
        (self.fp.dir / "stat").unlink()
        self.fp.add(5, start_ticks=100)
        info = winproc.process_info(5)
        self.assertTrue(info.alive)
        if hasattr(time, "CLOCK_BOOTTIME"):
            self.assertIsNotNone(info.create_ms)

    def test_mpv_instance_alive_same_pid_and_start(self):
        self.fp.add(300, start_ticks=5000)
        started = int((BTIME + 50) * 1000)
        self.assertTrue(winproc.mpv_instance_alive(300, started))
        self.assertTrue(winproc.mpv_instance_alive(300, started + 2000))   # within tolerance
        self.assertTrue(winproc.mpv_instance_alive(300, None))

    def test_pid_reuse_is_dead(self):
        # the instance started at t=50 s; pid 300 now belongs to a process that started 100 s later
        self.fp.add(300, start_ticks=15000)
        self.assertFalse(winproc.mpv_instance_alive(300, int((BTIME + 50) * 1000)))

    def test_gone_process_is_dead(self):
        self.assertFalse(winproc.mpv_instance_alive(301, int(BTIME * 1000)))
        self.assertFalse(winproc.mpv_instance_alive(None, 1))

    def test_usage_keys(self):
        self.fp.add(os.getpid(), utime=300, stime=50)
        for u in (winproc.self_usage(), winproc.process_usage(os.getpid())):
            self.assertEqual(sorted(u), ["cpu_seconds", "peak_working_set_mb", "working_set_mb"])
            self.assertAlmostEqual(u["cpu_seconds"], 3.5)
            self.assertAlmostEqual(u["working_set_mb"], 10.0)
            self.assertAlmostEqual(u["peak_working_set_mb"], 20.0)
        self.assertEqual(winproc.process_usage(98765), {"cpu_seconds": None, "working_set_mb": None,
                                                        "peak_working_set_mb": None})

    def test_process_watch_child_exit_code(self):
        self.fp.add(900)
        self.alive_pids.add(900)
        results = [(0, 0), (900, 3 << 8)]                              # running, then exited with 3

        def fake_waitpid(pid, flags):
            return results.pop(0)

        with mock.patch.object(winproc.os, "waitpid", fake_waitpid), \
                mock.patch.object(winproc.os, "WNOHANG", 1, create=True):
            w = winproc.ProcessWatch(900)
            self.assertIsNone(w.poll())
            self.assertEqual(w.poll(), 3)
            self.assertEqual(w.poll(), 3)                              # stays

    def test_process_watch_foreign_process_uses_proc(self):
        self.fp.add(901, start_ticks=5000)
        self.alive_pids.add(901)

        def not_a_child(pid, flags):
            raise ChildProcessError()

        with mock.patch.object(winproc.os, "waitpid", not_a_child), \
                mock.patch.object(winproc.os, "WNOHANG", 1, create=True):
            w = winproc.ProcessWatch(901)
            self.assertIsNone(w.poll())
            self.fp.remove(901)
            self.alive_pids.discard(901)
            self.assertEqual(w.poll(), 0)

    def test_process_watch_pid_reuse(self):
        self.fp.add(902, start_ticks=5000)
        self.alive_pids.add(902)

        def not_a_child(pid, flags):
            raise ChildProcessError()

        with mock.patch.object(winproc.os, "waitpid", not_a_child), \
                mock.patch.object(winproc.os, "WNOHANG", 1, create=True):
            w = winproc.ProcessWatch(902)
            self.assertIsNone(w.poll())
            self.fp.add(902, start_ticks=9000)                         # same pid, different process
            self.assertEqual(w.poll(), 0)

    def test_process_watch_already_gone(self):
        self.assertEqual(winproc.ProcessWatch(555).poll(), 0)


class FileLockSemantics(unittest.TestCase):
    def test_exclusive_and_released(self):
        d = Path(tempfile.mkdtemp(prefix="lock-", dir=str(helpers.ROOT / "tmp")))
        self.addCleanup(shutil.rmtree, d, True)
        a, b = winproc.FileLock(str(d / "x.lock")), winproc.FileLock(str(d / "x.lock"))
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        self.assertTrue(b.held_elsewhere())
        a.release()
        self.assertFalse(b.held_elsewhere())
        self.assertTrue(b.acquire())
        b.release()


class RootOverride(unittest.TestCase):
    def test_env_root_and_default(self):
        default = Paths.default()
        d = Path(tempfile.mkdtemp(prefix="root-", dir=str(helpers.ROOT / "tmp")))
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.dict(os.environ, {"WATCHTRACKER_ROOT": str(d)}):
            p = Paths.default()
            self.assertEqual(p.root, d)
            self.assertEqual(p.data, d / "data")
            self.assertEqual(p.config_file, d / "config" / "watchtracker.toml")
            self.assertEqual(p.logs, d / "logs")
            with mock.patch.dict(os.environ, {"WATCHTRACKER_DATA_DIR": str(d / "elsewhere")}):
                self.assertEqual(Paths.default().data, d / "elsewhere")
        with mock.patch.dict(os.environ):
            os.environ.pop("WATCHTRACKER_ROOT", None)
            self.assertEqual(Paths.default().root, default.root)


class InProcessIngester(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("inproc")
        self.addCleanup(self.cleanup)

    def cleanup(self):
        daemon.stop_inprocess()
        for h in list(__import__("logging").getLogger("watchtracker").handlers):
            h.close()
            __import__("logging").getLogger("watchtracker").removeHandler(h)
        self.env.close()

    def test_start_detached_delegates_to_a_thread_once(self):
        with mock.patch.dict(os.environ, {"WATCHTRACKER_INPROCESS_DAEMON": "1"}), \
                mock.patch.object(daemon.subprocess, "Popen", side_effect=AssertionError("no process")):
            self.assertTrue(daemon.start_detached(self.env.paths))
            self.assertTrue(daemon.status(self.env.paths)["running"])
            self.assertFalse(daemon.start_detached(self.env.paths))        # idempotent
            self.assertEqual(sum(t.name == "watchtracker-ingester" for t in threading.enumerate()), 1)
            for _ in range(50):
                if self.env.paths.heartbeat.exists():
                    break
                time.sleep(0.1)
            self.assertTrue(self.env.paths.heartbeat.exists())
            self.assertTrue(daemon.stop_inprocess())
            self.assertFalse(daemon.status(self.env.paths)["running"])
            self.assertFalse(self.env.paths.daemon_pid.exists())
            self.assertTrue(daemon.start_detached(self.env.paths))         # can start again after a stop

    def test_run_in_thread_stop_event(self):
        stop = threading.Event()
        t = daemon.run_in_thread(self.env.paths, self.env.cfg, stop)
        for _ in range(50):
            if daemon.status(self.env.paths)["running"]:
                break
            time.sleep(0.1)
        self.assertTrue(daemon.status(self.env.paths)["running"])
        stop.set()
        t.join(10)
        self.assertFalse(t.is_alive())


if __name__ == "__main__":
    unittest.main()
