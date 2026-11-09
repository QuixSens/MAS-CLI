"""Real playback through the bundled mpv and its real configuration/script.

Each test acts as a viewer through mpv's IPC (pause, seek, speed, quit, kill)
and then checks what the tracker recorded. Player output is headless
(WATCHTRACKER_TEST_HEADLESS) and the spool is redirected into a per-test data
directory (WATCHTRACKER_SPOOL_DIR); otherwise the command lines are exactly
what a user runs.
"""

import functools
import http.server
import json
import shutil
import threading
import time
import unittest

from tests.helpers import MEDIA, MPV, Mpv, TrackerEnv, approx, make_media
from watchtracker import launch
from watchtracker.model import merge_intervals

RESULTS = {}


def media():
    return {
        "clip": make_media("Short Clip (2020).mkv", 12),
        "movie": make_media("The Test Movie (2021).mkv", 60),
        "hundred": make_media("Hundred Seconds (2022).mkv", 100),
        "episode": make_media("Test Show.S01E02.mkv", 40),
        "unknown": make_media("clip.mkv", 15),
    }


def unicode_media():
    folder = MEDIA / "folder with spaces"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "Ünïcödé Fïlm ★ (2019).mkv"
    if not target.exists():
        shutil.copy(make_media("unicode-src.mkv", 12), target)
    return target


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = media()

    def setUp(self):
        self.env = TrackerEnv(self._testMethodName)

    def tearDown(self):
        self.env.close()

    def run_to_end(self, cmd_target, *, extra=None, exe=MPV, ipc=False, timeout=90):
        p = Mpv(cmd_target, self.env.env(), extra=extra, exe=exe, ipc=ipc)
        rc = p.wait(timeout)
        self.assertEqual(rc, 0)
        return p

    def sessions(self):
        return self.env.all("SELECT * FROM playback_session ORDER BY started_at")


class LaunchPaths(Base):
    def test_01_direct_and_wrapper_produce_the_same_records(self):
        clip = self.m["clip"]
        # 1. `.\vendor\mpv\mpv.exe "file"` - no arguments added at all
        self.run_to_end(clip)
        # 2. `.\watch.ps1 play "file"` - the exact command the wrapper builds
        cmd = launch.mpv_command(self.env.paths, str(clip))
        p = Mpv(cmd[-1], self.env.env(), extra=cmd[1:-2], ipc=False)
        self.assertEqual(p.wait(90), 0)
        self.env.ingest()
        s = self.sessions()
        self.assertEqual(len(s), 2)
        self.assertEqual(s[0]["media_id"], s[1]["media_id"])
        self.assertEqual([x["launcher"] for x in s], ["direct", "cli"])
        self.assertEqual({x["source_app"] for x in s}, {"mpv"})
        self.assertEqual([x["completed"] for x in s], [1, 1])
        self.assertEqual([x["completion_basis"] for x in s], ["eof", "eof"])
        self.assertEqual([x["is_rewatch"] for x in s], [0, 1])
        m = self.env.one("SELECT * FROM media WHERE id=?", (s[0]["media_id"],))
        self.assertEqual((m["title"], m["year"], m["kind"]), ("Short Clip", 2020, "movie"))
        p = self.env.one("SELECT * FROM media_progress WHERE media_id=?", (m["id"],))
        self.assertEqual(p["completion_count"], 2)
        approx(self, p["coverage_seconds"], 12, 0.6, "coverage")


class Accounting(Base):
    def test_02_pause_is_excluded(self):
        p = Mpv(self.m["movie"], self.env.env())
        p.wait_playing()
        p.wait_pos(4.0)
        p.set("pause", True)
        time.sleep(5.0)
        p.set("pause", False)
        p.wait_pos(9.0)
        p.quit()
        self.env.ingest()
        s = self.sessions()[0]
        approx(self, s["active_seconds"], 9.0, 1.0, "active time excludes the 5 s pause")
        self.assertGreaterEqual((s["ended_at"] - s["started_at"]) / 1000, 13.5)
        self.assertEqual(s["pause_count"], 1)
        approx(self, s["last_position"], 9.0, 0.7, "resume position")
        RESULTS["pause"] = {"active": s["active_seconds"], "wall": (s["ended_at"] - s["started_at"]) / 1000}

    def test_03_seeks_are_not_counted(self):
        p = Mpv(self.m["movie"], self.env.env())
        p.wait_playing()
        p.wait_pos(5.0)
        p.seek(40)
        p.wait_pos(45.0)
        p.seek(10)
        p.wait_pos(15.0)
        p.quit()
        self.env.ingest()
        s = self.sessions()[0]
        segs = merge_intervals([(r[0], r[1]) for r in self.env.all(
            "SELECT start_pos, end_pos FROM session_segment WHERE session_id=?", (s["id"],))])
        covered = sum(b - a for a, b in segs)
        approx(self, covered, 15.0, 1.6, "coverage = 0-5, 10-15, 40-45")
        approx(self, s["active_seconds"], 15.0, 1.6, "active time")
        for a, b in segs:   # nothing between 16 and 39 was watched
            self.assertFalse(a < 38 and b > 17, f"skipped range counted: {segs}")
        self.assertEqual(s["seek_count"], 2)
        approx(self, s["last_position"], 15.0, 0.7, "resume after backward seek")
        RESULTS["seek"] = {"segments": segs, "active": s["active_seconds"]}

    def test_04_speed_changes(self):
        p = Mpv(self.m["movie"], self.env.env())
        p.wait_playing()
        p.wait_pos(2.0)
        p.set("speed", 2.0)
        time.sleep(6.0)
        p.set("speed", 0.5)
        time.sleep(2.0)
        p.quit()
        self.env.ingest()
        s = self.sessions()[0]
        # ~2 s at 1x + 6 s at 2x + 2 s at 0.5x = ~10 s of viewing, ~15 s of media
        approx(self, s["active_seconds"], 10.0, 1.2, "viewing time is wall time")
        approx(self, s["media_seconds"], 15.0, 1.6, "media time follows speed")
        p_ = self.env.one("SELECT * FROM media_progress WHERE media_id=?", (s["media_id"],))
        approx(self, p_["coverage_seconds"], s["media_seconds"], 1.0, "coverage matches media time")
        speeds = [json.loads(r[0])["to"] for r in self.env.all(
            "SELECT data_json FROM session_event WHERE kind='speed' ORDER BY seq")]
        self.assertEqual(speeds, [2.0, 0.5])
        RESULTS["speed"] = {"active": s["active_seconds"], "media": s["media_seconds"]}

    def test_05_resume_to_the_nearest_second(self):
        p = Mpv(self.m["movie"], self.env.env(), extra=["--start=17.4"])
        p.wait_playing()
        p.wait_pos(21.3)
        p.quit()
        self.env.ingest()
        prog = self.env.one("SELECT * FROM media_progress")
        saved = prog["resume_position"]
        approx(self, saved, 21.3, 0.6, "saved position")
        s = self.sessions()[0]
        approx(self, s["start_position"], 17.4, 0.3, "start position")
        cmd = launch.mpv_command(self.env.paths, str(self.m["movie"]), start=saved)
        p2 = Mpv(cmd[-1], self.env.env(), extra=cmd[1:-2])
        p2.wait_playing()
        first = p2.pos()
        p2.quit()
        self.assertLessEqual(abs(first - saved), 0.5, f"reopened at {first}, saved {saved}")
        RESULTS["resume"] = {"saved": saved, "reopened_at": first}


class Completion(Base):
    def stop_at(self, fraction):
        p = Mpv(self.m["hundred"], self.env.env(), extra=["--speed=8"])
        p.wait_playing()
        if fraction >= 1.0:
            p.wait(60)
        else:
            p.wait_pos(100 * fraction)
            p.quit()
        self.env.ingest()
        return self.sessions()[-1]

    def test_06_stop_at_30_89_90_and_eof(self):
        out = {}
        for frac, expect, basis in ((0.30, 0, None), (0.89, 0, None), (0.905, 1, "threshold"), (1.0, 1, "eof")):
            self.env.close()
            self.env = TrackerEnv(f"{self._testMethodName}-{frac}")
            s = self.stop_at(frac)
            out[frac] = (s["last_position"], s["completed"], s["completion_basis"], s["end_reason"])
            self.assertEqual((s["completed"], s["completion_basis"]), (expect, basis), f"stop at {frac}: {out[frac]}")
            if frac == 0.89:
                self.assertLess(s["last_position"], 90.0)
        RESULTS["completion"] = {str(k): v for k, v in out.items()}


class Recovery(Base):
    def test_07_kill_recovers_last_durable_checkpoint(self):
        p = Mpv(self.m["movie"], self.env.env())
        p.wait_playing()
        p.wait_pos(7.3)
        actual = p.pos()
        killed_at = time.time()
        p.kill()
        time.sleep(0.5)
        self.env.ingest()
        s = self.sessions()[0]
        self.assertEqual((s["state"], s["end_reason"]), ("crashed", "crash"))
        loss = actual - s["last_position"]
        self.assertGreaterEqual(loss, -0.05)
        self.assertLessEqual(loss, 1.3, f"lost {loss:.2f}s of position")
        self.assertLessEqual(s["ended_at"] / 1000, killed_at + 0.1, "no activity invented after the kill")
        approx(self, s["active_seconds"], s["last_position"], 1.0, "viewing time up to the checkpoint")
        prog = self.env.one("SELECT * FROM media_progress")
        self.assertEqual(prog["resume_position"], s["last_position"])
        RESULTS["crash"] = {"position_at_kill": actual, "recovered": s["last_position"], "loss_s": loss}

    def test_08_concurrent_players_do_not_interfere(self):
        uni = unicode_media()
        players = {
            "movie": Mpv(self.m["movie"], self.env.env()),
            "episode": Mpv(self.m["episode"], self.env.env(), extra=["--speed=2"]),
            "unicode": Mpv(uni, self.env.env()),
        }
        stop = threading.Event()
        errors = []

        def ingest_loop():   # what the daemon does, concurrently with playback
            from watchtracker.db import open_db
            from watchtracker.ingest import Ingestor
            conn = open_db(self.env.paths.db)
            ing = Ingestor(conn, self.env.paths, self.env.cfg)
            while not stop.is_set():
                try:
                    ing.run_once()
                except Exception as e:  # noqa: BLE001
                    errors.append(repr(e))
                time.sleep(0.25)
            ing.run_once()
            RESULTS["concurrency_latency_ms"] = sorted(ing.latencies)[len(ing.latencies) // 2] if ing.latencies else None
            conn.close()

        t = threading.Thread(target=ingest_loop)
        t.start()
        for p in players.values():
            p.wait_playing()
        time.sleep(6)
        finals = {}
        for name in ("movie", "episode"):
            finals[name] = players[name].pos()
            players[name].quit()
        players["unicode"].wait(60)
        time.sleep(1.0)
        stop.set()
        t.join(30)
        self.env.ingest()
        self.assertEqual(errors, [])
        inst = self.env.all("SELECT id, pid FROM player_instance")
        self.assertEqual(len({r["id"] for r in inst}), 3)
        self.assertEqual(len({r["pid"] for r in inst}), 3)
        rows = {r["locator"]: r for r in self.sessions()}
        self.assertEqual(len(rows), 3)
        mv = rows[str(self.m["movie"])]
        ep = rows[str(self.m["episode"])]
        un = rows[str(uni)]
        approx(self, mv["last_position"], finals["movie"], 0.6, "movie position")
        approx(self, ep["last_position"], finals["episode"], 1.2, "episode position")
        self.assertEqual(un["completion_basis"], "eof")
        self.assertEqual(len({mv["media_id"], ep["media_id"], un["media_id"]}), 3)
        m = self.env.one("SELECT * FROM media WHERE id=?", (un["media_id"],))
        self.assertEqual((m["title"], m["year"]), ("Ünïcödé Fïlm ★", 2019))
        e = self.env.one("SELECT * FROM media WHERE id=?", (ep["media_id"],))
        self.assertEqual((e["kind"], e["season_number"], e["episode_number"]), ("episode", 1, 2.0))


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


class Streams(Base):
    def test_09_http_stream_with_token_is_tracked_and_redacted(self):
        handler = functools.partial(_Handler, directory=str(MEDIA))
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            url = (f"http://127.0.0.1:{srv.server_address[1]}/Short%20Clip%20(2020).mkv"
                   f"?token=SECRET-TOKEN-123&Expires=999")
            p = Mpv(url, self.env.env())
            p.wait_playing()
            p.wait(60)
        finally:
            srv.shutdown()
        self.env.ingest()
        s = self.sessions()[0]
        self.assertEqual(s["locator_kind"], "url")
        self.assertEqual(s["completion_basis"], "eof")
        dump = json.dumps([dict(r) for t in ("playback_session", "media", "media_source", "session_event", "media_alias")
                           for r in self.env.all(f"SELECT * FROM {t}")])
        self.assertNotIn("SECRET-TOKEN-123", dump)
        spool_text = "".join(f.read_text(encoding="utf-8") for f in self.env.paths.data.rglob("*.jsonl"))
        self.assertNotIn("SECRET-TOKEN-123", spool_text)
        src = self.env.one("SELECT * FROM media_source WHERE kind='url'")
        self.assertEqual(src["replayable"], 0)   # the token was needed; we did not keep it

    def test_10_unidentifiable_file_becomes_provisional(self):
        self.run_to_end(self.m["unknown"])
        self.env.ingest()
        s = self.sessions()[0]
        m = self.env.one("SELECT * FROM media WHERE id=?", (s["media_id"],))
        self.assertEqual((m["provisional"], m["kind"]), (1, "video"))
        self.assertEqual(s["completion_basis"], "eof")
        from watchtracker import library as lib
        lib.edit_media(self.env.conn, self.env.cfg, m["id"], title="Birthday 2024", year=2024, kind="movie")
        m2 = self.env.one("SELECT * FROM media WHERE id=?", (m["id"],))
        self.assertEqual((m2["provisional"], m2["title"]), (0, "Birthday 2024"))
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session WHERE media_id=?", (m["id"],))[0], 1)


class Switching(Base):
    def test_11_playlist_media_switch_creates_separate_sessions(self):
        clip, ep = self.m["clip"], self.m["episode"]
        p = Mpv(clip, self.env.env(), extra=[str(ep)])   # mpv.exe clip.mkv episode.mkv
        p.wait_playing()
        p.wait_pos(3.0)
        p.command("playlist-next")                      # switch media mid-file
        time.sleep(1.5)
        p.wait_pos(4.0)
        p.quit()
        self.env.ingest()
        s = self.sessions()
        self.assertEqual(len(s), 2)
        self.assertEqual(s[0]["instance_id"], s[1]["instance_id"])
        self.assertNotEqual(s[0]["media_id"], s[1]["media_id"])
        self.assertEqual((s[0]["end_reason"], s[0]["completed"]), ("stop", 0))
        approx(self, s[0]["last_position"], 3.0, 0.6, "first file position at the switch")
        approx(self, s[1]["last_position"], 4.0, 0.6, "second file position")
        self.assertEqual(s[1]["end_reason"], "quit")


def tearDownModule():
    out = MEDIA.parent / "results"
    out.mkdir(exist_ok=True)
    (out / "integration-measurements.json").write_text(json.dumps(RESULTS, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
