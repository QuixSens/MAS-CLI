"""Local playback started from the website, with the real bundled mpv
(headless) and the real ingester running in the background like the daemon.

  1. Play a library file from the website; quit at ~21.3 s like a viewer.
  2. watch.db: launcher "web", the file's identity, positions within the
     tracker's durability window.
  3. Resume from the website: same start as `watch resume` would use, and mpv
     really starts within 1 s of the recorded position.
  4. "Start over" starts at 0.
  5. The same file played directly in mpv is the same media record.
The tracker's own rules apply unchanged: a session under
min_resume_session_seconds does not move the resume point.
"""

import json
import os
import shutil
import threading
import time
import unittest

from tests.helpers import Mpv, make_media
from tests.web.common import client, make_app, post, scratch_dir
from tests.helpers import TrackerEnv
from watchtracker import actions
from watchtracker.config import Config
from watchtracker.db import open_db
from watchtracker.ingest import Ingestor


class Pipe:
    """Acts as the viewer over the job's private IPC pipe (test hook only)."""

    def __init__(self, name: str, timeout: float = 20.0):
        deadline = time.time() + timeout
        while True:
            try:
                self.fh = open(name, "r+b", buffering=0)
                break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.05)
        self.rid = 0
        self.command("disable_event", "all")

    def _line(self):
        buf = b""
        while not buf.endswith(b"\n"):
            ch = self.fh.read(1)
            if not ch:
                return b""
            buf += ch
        return buf

    def command(self, *cmd):
        self.rid += 1
        rid = self.rid
        try:
            self.fh.write((json.dumps({"command": list(cmd), "request_id": rid}) + "\n").encode())
            while True:
                line = self._line()
                if not line:
                    return None
                msg = json.loads(line)
                if msg.get("request_id") == rid:
                    return msg.get("data") if msg.get("error") == "success" else None
        except (OSError, ValueError):
            return None

    def pos(self):
        return self.command("get_property", "time-pos")

    def wait_pos(self, target, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            p = self.pos()
            if p is not None and p >= target:
                return p
            time.sleep(0.02)
        raise TimeoutError(f"position {target} not reached")

    def first_pos(self, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            p = self.pos()
            if p is not None:
                return p
            time.sleep(0.02)
        raise TimeoutError("playback did not start")

    def quit(self):
        self.command("quit")
        self.fh.close()


class BackgroundIngest(threading.Thread):
    """What the daemon does, on its own connection, every 0.25 s."""

    def __init__(self, paths, cfg):
        super().__init__(daemon=True)
        self.paths, self.cfg, self.stop = paths, cfg, threading.Event()

    def run(self):
        conn = open_db(self.paths.db)
        ing = Ingestor(conn, self.paths, self.cfg)
        while not self.stop.is_set():
            ing.run_once()
            time.sleep(0.25)
        ing.run_once()
        conn.close()


class WebLocalPlayback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-playback")
        cls.cfg = Config()
        cls.ingest = BackgroundIngest(cls.env.paths, cls.cfg)
        cls.ingest.start()
        cls.app = make_app(cls.env, mpv_env={**cls.env.env(), "WATCHWEB_TEST_IPC_DIR": "1"})
        cls.c = client(cls.app)
        cls.root = scratch_dir(cls.env, "library")
        cls.file = cls.root / "Night Train (2020).mkv"
        shutil.copy(make_media("web-60s.mkv", 60), cls.file)

    @classmethod
    def tearDownClass(cls):
        cls.ingest.stop.set()
        cls.ingest.join(10)
        cls.app.jobs.stop()
        cls.env.close()

    def job_pipe(self, job):
        return Pipe(rf"\\.\pipe\watchweb-test-{job['id']}")

    def wait_job(self, job_id, states, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            j = self.c.get(f"/api/v1/jobs/{job_id}").json()
            if j["state"] in states:
                return j
            time.sleep(0.2)
        self.fail(f"job {job_id} never reached {states}: {j}")

    def sessions(self):
        return self.env.all("SELECT s.*, m.title, m.year, m.kind, m.identity_key FROM playback_session s"
                            " LEFT JOIN media m ON m.id = s.media_id ORDER BY s.started_at")

    def test_play_resume_start_over(self):
        self.assertEqual(post(self.c, "/api/v1/local/roots", {"path": str(self.root)}).status_code, 200)
        files = self.c.get("/api/v1/local/files?root=0").json()["files"]
        self.assertEqual([f["name"] for f in files], ["Night Train (2020).mkv"])
        self.assertNotIn("media", files[0])

        # 1. play from the library, stop at ~21.3 s
        r = post(self.c, "/api/v1/play", {"local": {"file_id": files[0]["id"]}})
        self.assertEqual(r.status_code, 202, r.text)
        job = r.json()
        self.assertEqual(job["start"], 0.0)
        pipe = self.job_pipe(job)
        quit_at = pipe.wait_pos(21.3)
        self.assertEqual(self.wait_job(job["id"], ("playing",))["state"], "playing")
        pipe.quit()
        j = self.wait_job(job["id"], ("ended", "failed"))
        self.assertEqual((j["state"], j["exit_code"]), ("ended", 0), j)
        time.sleep(0.6)

        s1 = self.sessions()[-1]
        self.assertEqual((s1["source_app"], s1["launcher"], s1["end_reason"]), ("mpv", "web", "quit"))
        self.assertEqual((s1["title"], s1["year"], s1["kind"]), ("Night Train", 2020, "movie"))
        self.assertLess(abs(s1["last_position"] - quit_at), 1.0)
        self.assertEqual(j["session_id"], s1["id"])
        src = self.env.one("SELECT locator FROM media_source WHERE media_id=? AND kind='file'", (s1["media_id"],))
        self.assertEqual(os.path.normcase(src[0]), os.path.normcase(os.path.realpath(self.file)))

        # The library now shows it with the tracker's resume position.
        f = self.c.get("/api/v1/local/files?root=0").json()["files"][0]
        self.assertEqual(f["media"]["id"], s1["media_id"])
        self.assertAlmostEqual(f["media"]["resume_target"], s1["last_position"], places=3)

        # 2. resume from the website: the same plan `watch resume` acts on
        plan = actions.resume_plan(self.env.conn, self.env.cfg, s1["media_id"])
        r = post(self.c, "/api/v1/play", {"media": {"media_id": s1["media_id"]}})
        self.assertEqual(r.status_code, 202, r.text)
        job2 = r.json()
        self.assertEqual(job2["start"], plan.position)
        pipe = self.job_pipe(job2)
        started_at = pipe.first_pos()
        self.assertLess(abs(started_at - s1["last_position"]), 1.0, (started_at, s1["last_position"]))
        # Longer than min_resume_session_seconds (3 s), or the tracker rightly keeps the old resume point.
        pipe.wait_pos(started_at + 6)
        pipe.quit()
        self.wait_job(job2["id"], ("ended", "failed"))
        time.sleep(0.6)
        s2 = self.sessions()[-1]
        self.assertEqual(s2["media_id"], s1["media_id"])
        self.assertEqual(s2["launcher"], "web")
        self.assertLess(abs(s2["start_position"] - s1["last_position"]), 1.0, (s2["start_position"], s1["last_position"]))
        self.assertEqual(s2["is_rewatch"], 0)
        m = self.env.one("SELECT resume_position FROM media_progress WHERE media_id=?", (s1["media_id"],))
        self.assertAlmostEqual(m[0], s2["last_position"], places=3)

        # 3. start over (a 1.5 s session: under min_resume_session_seconds, so it must NOT move the resume point)
        r = post(self.c, "/api/v1/play", {"local": {"file_id": f["id"]}, "from_start": True})
        job3 = r.json()
        self.assertEqual(job3["start"], 0.0)
        pipe = self.job_pipe(job3)
        self.assertLess(pipe.first_pos(), 1.0)
        pipe.wait_pos(1.5)
        pipe.quit()
        self.wait_job(job3["id"], ("ended", "failed"))
        time.sleep(0.6)
        m = self.env.one("SELECT resume_position FROM media_progress WHERE media_id=?", (s1["media_id"],))
        self.assertAlmostEqual(m[0], s2["last_position"], places=3)

        # 4. the same file played directly in mpv is the same title
        mpv = Mpv(self.file, self.env.env())
        mpv.wait_pos(1.0)
        mpv.quit()
        time.sleep(0.8)
        sessions = self.sessions()
        self.assertEqual(len(sessions), 4)
        self.assertEqual({s["media_id"] for s in sessions}, {s1["media_id"]})
        self.assertEqual([s["launcher"] for s in sessions], ["web", "web", "web", "direct"])
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM ingest_error")[0], 0)


if __name__ == "__main__":
    unittest.main()
