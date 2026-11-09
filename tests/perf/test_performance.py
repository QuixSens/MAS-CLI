"""Performance and durability measurements with the real background daemon.

Writes tests\\results\\performance.json. Measured, not estimated:
  * checkpoint interval achieved during normal playback (from the spool);
  * delay from position sample to durable (fsync'd) SQLite commit;
  * position lost when mpv is killed (worst observed);
  * duplicate-event behaviour (re-ingesting everything);
  * contention with several players and a concurrent CLI writer;
  * daemon CPU and memory;
  * database and spool growth for a long session.
"""

import json
import os
import shutil
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import unittest

from tests.helpers import MEDIA, ROOT, Mpv, NO_WINDOW, TrackerEnv, make_media
from watchtracker.winproc import process_usage

RESULTS_FILE = MEDIA.parent / "results" / "performance.json"
RESULTS = {}


def pct(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None


def phases(samples):
    """Split latency samples into player start-up (the first 3 s, where the
    observer holds events until its clock is anchored and an idle ingester
    is still on its slow poll) and steady state."""
    out = {}
    for name, sel in (("startup_first_3s", lambda a: a < 3), ("steady_state_after_3s", lambda a: a >= 3)):
        xs = [lat for age, lat in samples if sel(age)]
        out[name] = {"n": len(xs), "p50": pct(xs, 0.5), "p95": pct(xs, 0.95), "max": max(xs) if xs else None}
    return out


class Daemon:
    def __init__(self, env: TrackerEnv):
        self.env = env
        e = os.environ.copy()
        e["WATCHTRACKER_DATA_DIR"] = str(env.paths.data)
        self.proc = subprocess.Popen(
            [str(ROOT / "vendor" / "python" / "python.exe"), "-s", "-E", str(ROOT / "src" / "watchtracker_main.py"),
             "daemon", "--no-idle-exit"], env=e, creationflags=NO_WINDOW,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 15
        while time.time() < deadline and not env.paths.daemon_pid.exists():
            time.sleep(0.05)
        self.samples = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._sample, daemon=True)
        self._t.start()

    def _sample(self):
        while not self._stop.is_set():
            u = process_usage(self.proc.pid)
            self.samples.append((time.time(), u["cpu_seconds"], u["working_set_mb"], u["peak_working_set_mb"]))
            self._stop.wait(1.0)

    def stop(self):
        self.env.paths.stop_flag.write_text("x")
        self.proc.wait(30)
        self._stop.set()
        self._t.join(5)
        s = [x for x in self.samples if x[1] is not None]
        if len(s) < 2:
            return {}
        span = s[-1][0] - s[0][0]
        return {"sampled_seconds": round(span, 1),
                "cpu_seconds": round(s[-1][1] - s[0][1], 3),
                "avg_cpu_percent_of_one_core": round(100 * (s[-1][1] - s[0][1]) / span, 3),
                "working_set_mb_max": round(max(x[2] for x in s), 1),
                "peak_working_set_mb": round(max(x[3] for x in s), 1)}


class Performance(unittest.TestCase):
    def test_1_normal_playback_with_daemon(self):
        env = TrackerEnv("perf-normal")
        video = make_media("perf-120s.mkv", 120)
        d = Daemon(env)
        db_before = env.paths.db.stat().st_size
        p = Mpv(video, env.env(), ipc=False)
        p.wait(200)
        time.sleep(1.5)
        usage = d.stop()
        conn = sqlite3.connect(env.paths.db)
        conn.row_factory = sqlite3.Row
        s = conn.execute("SELECT * FROM playback_session").fetchone()
        metrics = json.loads(conn.execute("SELECT value FROM kv WHERE key='daemon.metrics'").fetchone()[0])
        spool = next(env.paths.data.rglob("*.jsonl"))
        evs = [json.loads(l) for l in spool.read_text(encoding="utf-8").splitlines()]
        cps = [e for e in evs if e["t"] == "cp" and e["wa"] and not e["p"]]
        gaps = [(b["w"] - a["w"]) / 1000 for a, b in zip(cps, cps[1:])]
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db_after = env.paths.db.stat().st_size
        RESULTS["normal_playback"] = {
            "media_seconds": 120,
            "checkpoints": len(cps),
            "checkpoint_interval_s": {"mean": round(statistics.mean(gaps), 3), "p95": pct(gaps, 0.95),
                                      "max": round(max(gaps), 3)},
            "sample_to_durable_commit_ms": {
                "mean": round(s["cp_latency_sum_ms"] / s["cp_latency_n"], 1), "max": round(s["cp_latency_max_ms"], 1),
                "daemon_p50": metrics["latency_ms"]["p50"], "daemon_p95": metrics["latency_ms"]["p95"]},
            "commit_duration_ms": metrics["commit_ms"],
            "sample_to_durable_commit_ms_by_phase": phases(metrics["recent_samples"]),
            "daemon": usage,
            "db_growth_bytes": db_after - db_before,
            "db_bytes_per_checkpoint": round((db_after - db_before) / max(1, len(cps)), 1),
            "spool_bytes": spool.stat().st_size,
            "spool_bytes_per_checkpoint": round(spool.stat().st_size / max(1, len(cps)), 1),
        }
        conn.close()
        self.assertLessEqual(max(gaps), 1.3)
        steady = phases(metrics["recent_samples"])["steady_state_after_3s"]
        self.assertLess(steady["max"], 1000)
        self.assertEqual(s["completion_basis"], "eof")
        env.close()

    def test_2_kill_loss_and_duplicates(self):
        video = make_media("The Test Movie (2021).mkv", 60)
        losses = []
        for i in range(5):
            env = TrackerEnv(f"perf-kill-{i}")
            p = Mpv(video, env.env())
            p.wait_playing()
            p.wait_pos(4.0 + i * 0.37)
            actual = p.pos()
            p.kill()
            env.ingest()
            s = env.one("SELECT * FROM playback_session")
            losses.append(actual - s["last_position"])
            if i == 0:
                # Duplicate behaviour: feed every line again, twice, from copies.
                spool = next(env.paths.data.rglob("*.jsonl"))
                for k in range(2):
                    shutil.copy(spool, env.paths.spool / f"dup{k}-{spool.name}")
                before = env.one("SELECT COUNT(*) FROM session_event")[0]
                applied = env.ingest()
                RESULTS["duplicates"] = {"events_reapplied": applied,
                                         "duplicates_skipped": env.ingestor.duplicates_skipped,
                                         "session_events_before": before,
                                         "session_events_after": env.one("SELECT COUNT(*) FROM session_event")[0],
                                         "sessions": env.one("SELECT COUNT(*) FROM playback_session")[0]}
                self.assertEqual(applied, 0)
            env.close()
        RESULTS["kill_position_loss_s"] = {"samples": [round(x, 3) for x in losses],
                                           "max": round(max(losses), 3), "mean": round(statistics.mean(losses), 3)}
        self.assertLessEqual(max(losses), 1.3)

    def test_3_contention_three_players_and_cli_writer(self):
        env = TrackerEnv("perf-contention")
        videos = [make_media("The Test Movie (2021).mkv", 60), make_media("Test Show.S01E02.mkv", 40),
                  make_media("Hundred Seconds (2022).mkv", 100)]
        d = Daemon(env)
        players = [Mpv(v, env.env(), ipc=False) for v in videos]
        errors = []

        def cli_writer():   # watchlist edits while the daemon commits checkpoints
            from watchtracker import library as lib
            from watchtracker.db import open_db
            c = open_db(env.paths.db)
            for i in range(60):
                try:
                    lib.watchlist_add(c, f"Title {i}")
                except sqlite3.Error as e:
                    errors.append(repr(e))
                time.sleep(0.25)
            c.close()

        t = threading.Thread(target=cli_writer)
        t.start()
        time.sleep(25)
        for p in players:
            p.proc.terminate()
            p.wait(10)
        t.join(60)
        time.sleep(1.5)
        usage = d.stop()
        env.ingest()
        rows = env.all("SELECT * FROM playback_session")
        log = (env.paths.logs / "daemon.log")
        busy = 0
        if log.exists():
            busy = log.read_text(encoding="utf-8", errors="replace").count("database busy")
        lat = [r["cp_latency_sum_ms"] / r["cp_latency_n"] for r in rows if r["cp_latency_n"]]
        RESULTS["contention"] = {
            "players": 3, "sessions": len(rows), "cli_writes": 60, "cli_errors": errors,
            "daemon_busy_retries_logged": busy,
            "mean_commit_latency_ms_per_session": [round(x, 1) for x in lat],
            "max_commit_latency_ms": round(max(r["cp_latency_max_ms"] or 0 for r in rows), 1),
            "watchlist_rows": env.one("SELECT COUNT(*) FROM watchlist")[0],
            "daemon": usage,
        }
        self.assertEqual(errors, [])
        self.assertEqual(len(rows), 3)
        self.assertEqual(env.one("SELECT COUNT(*) FROM watchlist")[0], 60)
        env.close()

    def test_4_long_session_growth(self):
        """A 2-hour film at one checkpoint per second, through the real ingest
        path (synthetic spool, as the Lua script would write it)."""
        from tests.unit.test_ingest import Spool
        env = TrackerEnv("perf-long")
        env.ingestor.alive = lambda pid, started: True
        db0 = env.paths.db.stat().st_size
        sp = Spool(env, t0=int(time.time() * 1000) - 7_300_000)
        sid = sp.session(r"D:\Movies\Long Film (2020).mkv", dur=7200.0)
        t0 = time.perf_counter()
        sp.play(sid, 0, 7200, dur=7200.0)
        sp.end(sid, "eof", 7200, 7200)
        sp.bye()
        env.ingestor.alive = lambda pid, started: False
        env.ingest()
        dt = time.perf_counter() - t0
        env.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db1 = env.paths.db.stat().st_size
        spool = next(env.paths.data.rglob("*.jsonl"))
        RESULTS["long_session_2h"] = {
            "checkpoints": 7200, "db_growth_bytes": db1 - db0,
            "db_bytes_per_hour": round((db1 - db0) / 2),
            "spool_bytes": spool.stat().st_size, "spool_bytes_per_hour": round(spool.stat().st_size / 2),
            "rows_in_session_event": env.one("SELECT COUNT(*) FROM session_event")[0],
            "rows_in_session_segment": env.one("SELECT COUNT(*) FROM session_segment")[0],
            "bulk_ingest_seconds": round(dt, 2),
        }
        env.close()


def tearDownModule():
    RESULTS_FILE.parent.mkdir(exist_ok=True)
    old = {}
    if RESULTS_FILE.exists():
        old = json.loads(RESULTS_FILE.read_text(encoding="utf-8"))
    old.update(RESULTS)
    old["measured_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    old["python"] = sys.version.split()[0]
    RESULTS_FILE.write_text(json.dumps(old, indent=2), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
