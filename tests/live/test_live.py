"""Live acceptance tests (internet required; opt-in).

  python -s -m unittest tests.live.test_live -v

They exercise the real launchers end to end - `watch launch anime` (anime-sh
search -> provider -> resolver -> bundled mpv) and `watch play <url>` - in an
isolated data directory, with mpv headless. Streaming sources change, so a
failure here can be the source rather than this project; the test output says
which step failed.
"""

import json
import os
import subprocess
import time
import unittest

from tests.helpers import NO_WINDOW, ROOT, TrackerEnv

PY = ROOT / "vendor" / "python" / "python.exe"
ENTRY = ROOT / "src" / "watchtracker_main.py"
PUBLIC_STREAM = "https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8"   # public HLS test stream (Big Buck Bunny)


class Live(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv(self._testMethodName)
        self.osenv = os.environ.copy()
        self.osenv.update(self.env.env(WATCHTRACKER_DATA_DIR=self.env.paths.data))

    def tearDown(self):
        subprocess.run([str(PY), "-s", "-E", str(ENTRY), "stop"], env=self.osenv, capture_output=True)
        self.env.close(keep=True)

    def wait_for_position(self, proc, seconds, timeout):
        deadline = time.time() + timeout
        pid, pos = None, 0.0
        while time.time() < deadline:
            for f in self.env.paths.spool.glob("*.jsonl"):
                for line in f.read_text(encoding="utf-8").splitlines():
                    ev = json.loads(line)
                    if ev["t"] == "instance":
                        pid = ev["pid"]
                    if ev["t"] == "cp" and ev.get("pos"):
                        pos = max(pos, ev["pos"])
            if pos >= seconds:
                return pid, pos
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        return pid, pos

    def test_anime_sh_episode_through_launcher(self):
        proc = subprocess.Popen([str(PY), "-s", "-E", str(ENTRY), "launch", "anime", "play", "frieren", "-e", "1"],
                                env=self.osenv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                creationflags=NO_WINDOW)
        pid, pos = self.wait_for_position(proc, 12, timeout=180)
        if pid is None:
            proc.kill()
            out = proc.communicate()[0].decode("utf-8", "replace")
            self.skipTest(f"anime-sh could not start a stream (provider/network): {out[-600:]}")
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        proc.wait(120)
        self.env.ingest()
        s = self.env.one("SELECT * FROM playback_session WHERE state != 'failed' ORDER BY started_at DESC")
        m = self.env.one("SELECT * FROM media WHERE id=?", (s["media_id"],))
        self.assertTrue(m["identity_key"].startswith("anilist:") and m["identity_key"].endswith(":e1"), m["identity_key"])
        self.assertEqual(s["source_app"], "anime-sh")
        self.assertGreaterEqual(s["last_position"], 10)
        dump = json.dumps([dict(r) for r in self.env.all("SELECT * FROM playback_session")])
        self.assertNotIn("token=", dump)
        print(f"\nlive anime-sh: {m['identity_key']} '{m['title']}' at {s['last_position']:.1f}s, "
              f"locator {s['locator']}")

    def test_online_stream_from_terminal(self):
        p = subprocess.run([str(PY), "-s", "-E", str(ENTRY), "play", PUBLIC_STREAM, "--length=12"],
                           env=self.osenv, capture_output=True, timeout=180, creationflags=NO_WINDOW)
        out = p.stdout.decode("utf-8", "replace")
        self.env.ingest()
        s = self.env.one("SELECT * FROM playback_session ORDER BY started_at DESC")
        if s is None or not s["cp_count"]:
            self.skipTest(f"stream unavailable: {out[-400:]}")
        self.assertEqual(s["locator_kind"], "url")
        self.assertEqual(s["launcher"], "cli")
        self.assertGreaterEqual(s["last_position"], 10)
        self.assertEqual(s["completed"], 0, "12 s of a 10-minute film is not a completion")
        self.assertIn("Recorded:", out)
        print(f"\nlive stream: {s['locator']} -> {s['last_position']:.1f}s, note: {s['completion_note']}")


if __name__ == "__main__":
    unittest.main()
