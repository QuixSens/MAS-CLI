"""MovieBox-TUI's real player launch and history code, via the test-only
examples\\watchtracker_probe built from the patched source.

The probe calls MovieBox's own `player::command()` (identical arguments to
the TUI, including its Lua tracker and --script-opts) and its own
`HistoryManager` reconcile, so both trackers observe the same playback.
"""

import json
import subprocess
import time
import unittest

from tests.helpers import MPV, NO_WINDOW, ROOT, TrackerEnv, approx, make_media
from watchtracker.adapters import moviebox as adapter

PROBE = ROOT / "build" / "moviebox-test" / "watchtracker_probe.exe"


@unittest.skipUnless(PROBE.exists(), "build\\moviebox-test\\watchtracker_probe.exe not built (Build-MovieBox.ps1 -Probe)")
class MovieBoxPlayback(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv(self._testMethodName)
        e = adapter.child_env(self.env.paths)
        e.update(self.env.env())
        e["MOVIEBOX_LOG_DIR"] = str(self.env.dir / "logs")
        e["MOVIEBOX_MPV_PATH"] = str(MPV)
        self.mb_env = e

    def tearDown(self):
        self.env.close()

    def probe(self, *args, timeout=120):
        p = subprocess.run([str(PROBE), *map(str, args)], env=self.mb_env, capture_output=True,
                           timeout=timeout, creationflags=NO_WINDOW)
        out = p.stdout.decode("utf-8", "replace").strip()
        return p.returncode, json.loads(out.splitlines()[-1]) if out else None, p.stderr.decode(errors="replace")

    def test_movie_recorded_once_with_moviebox_identity(self):
        clip = make_media("Short Clip (2020).mkv", 12)
        rc, out, err = self.probe("play", clip, "MovieBox", "9001", 0, 0, "Test Movie", 1, "2021")
        self.assertEqual(rc, 0, err)
        native = out["history_item"]
        self.assertTrue(native["completed"], "MovieBox's own tracker still works")
        self.env.ingest()
        rows = self.env.all("SELECT * FROM playback_session")
        self.assertEqual(len(rows), 1, "two trackers watched; one canonical session")
        s = rows[0]
        m = self.env.one("SELECT * FROM media WHERE id=?", (s["media_id"],))
        self.assertEqual((m["identity_key"], m["kind"], m["title"], m["year"]),
                         ("moviebox:moviebox:9001", "movie", "Test Movie", 2021))
        self.assertEqual((s["source_app"], s["completed"], s["completion_basis"]), ("moviebox", 1, "eof"))
        imp = adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual((imp["imported"], imp["skipped_older_or_same"]), (0, 1), imp)
        self.assertEqual(adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)["updated"], 0)
        # MovieBox's history, tracker script and state live in the project's
        # app-state folder; nothing was created under %LOCALAPPDATA%.
        data = self.env.paths.apps_state / "moviebox" / "data"
        self.assertTrue((data / "history.json").exists())
        self.assertTrue((data / "scripts" / "moviebox_tracker.lua").exists())
        import os
        self.assertFalse(os.path.exists(os.path.join(os.environ["LOCALAPPDATA"], "moviebox-tui")))

    def test_episode_crash_newer_canonical_progress_flows_back(self):
        video = make_media("The Test Movie (2021).mkv", 60)
        proc = subprocess.Popen([str(PROBE), "play", str(video), "MovieBox", "9002", "1", "2", "Test Show", "2", "2024"],
                                env=self.mb_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=NO_WINDOW)
        # Watch our own spool until ~8 s have been played, then kill mpv hard.
        pid, pos = None, 0.0
        deadline = time.time() + 60
        while time.time() < deadline and pos < 8.0:
            for f in self.env.paths.spool.glob("*.jsonl"):
                for line in f.read_text(encoding="utf-8").splitlines():
                    ev = json.loads(line)
                    if ev["t"] == "instance":
                        pid = ev["pid"]
                    if ev["t"] == "cp" and ev.get("pos"):
                        pos = max(pos, ev["pos"])
            time.sleep(0.2)
        self.assertIsNotNone(pid)
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW)
        out, err = proc.communicate(timeout=60)
        native = json.loads(out.decode().strip().splitlines()[-1])["history_item"]
        self.env.ingest()
        s = self.env.one("SELECT * FROM playback_session")
        self.assertEqual(s["state"], "crashed")
        m = self.env.one("SELECT * FROM media WHERE id=?", (s["media_id"],))
        self.assertEqual(m["identity_key"], "moviebox:moviebox:9002:s1e2")
        self.assertEqual(lib_label(self.env, m["id"]), "Test Show S01E02")
        canonical = s["last_position"]
        self.assertGreaterEqual(canonical, 7.5)
        # MovieBox's own tracker writes every 5 s, so its value is older.
        self.assertLessEqual(native["progress_seconds"], canonical)
        r = adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)
        if native["progress_seconds"] == round(canonical):
            self.assertEqual(r["updated"], 0)
            return
        self.assertEqual(r["updated"], 1, r)
        rc, after, err = self.probe("history")       # MovieBox's startup path
        self.assertEqual(rc, 0, err)
        item = next(i for i in after if i["subject_id"] == "9002")
        approx(self, item["progress_seconds"], canonical, 0.6, "MovieBox resumes at canonical position")
        self.assertEqual((item["season"], item["episode"]), (1, 2))
        self.assertTrue(item["timestamp"] * 1000 >= s["last_position_at"] - 1000)


def lib_label(env, mid):
    from watchtracker.identity import display_label
    return display_label(env.conn, mid)


if __name__ == "__main__":
    unittest.main()
