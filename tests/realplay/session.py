"""Start REAL playback through the website's own API (real anime-sh providers / real MovieBox bridge), in a real mpv window,
in an isolated data directory, and hand back a Run attached to that mpv. Nothing here is mocked or served locally."""
from __future__ import annotations

import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

import tests.web  # noqa: F401,E402  - envs\web + envs\web-test on sys.path
from starlette.testclient import TestClient  # noqa: E402

from tests.helpers import TrackerEnv  # noqa: E402
from tests.realplay.rp import Run, list_pipes  # noqa: E402
from tests.web.common import BASE, PORT, post  # noqa: E402
from tests.web.test_web_playback import BackgroundIngest  # noqa: E402
from watchweb.app import WebApp  # noqa: E402


class Site:
    """The real website back end on an isolated database, window visible (no WATCHTRACKER_TEST_HEADLESS)."""

    def __init__(self, name="realplay", keep=True):
        self.env = TrackerEnv(name)
        e = self.env.env()
        e.pop("WATCHTRACKER_TEST_HEADLESS", None)
        e["WATCHTRACKER_DATA_DIR"] = str(self.env.paths.data)
        e["WATCHTRACKER_PLAYER_DEBUG"] = "1"
        e["WATCHTRACKER_LOG_DIR"] = str(self.env.dir / "logs")
        self.logfile = self.env.dir / "logs" / "wt-player.log"
        self.patch = mock.patch.dict(os.environ, e)
        self.patch.start()
        os.environ.pop("WATCHTRACKER_TEST_HEADLESS", None)
        self.ingest = BackgroundIngest(self.env.paths, self.env.cfg)
        self.ingest.start()
        self.app = WebApp(self.env.paths, self.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                          video_bridge_env={"MOVIEBOX_BRIDGE_TEST_OPS": "1", "WATCHWEB_TEST_IPC": "1",
                                            "MOVIEBOX_CACHE_DIR": str(self.env.dir / "cache-moviebox")})
        self.c = TestClient(self.app.asgi, base_url=BASE, follow_redirects=False)
        self.c.__enter__()
        self.c.get(f"/launch?t={self.app.sessions.new_launch_token()}")
        self.keep = keep

    def close(self):
        try:
            self.c.__exit__(None, None, None)
        finally:
            self.ingest.stop.set()
            self.ingest.join(10)
            self.patch.stop()
            self.env.close(keep=self.keep)

    def get(self, path):
        r = self.c.get(path)
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text

    def job(self, jid):
        return self.c.get(f"/api/v1/jobs/{jid}").json()

    def wait_job(self, jid, states=("playing", "failed", "ended", "cancelled"), timeout=150):
        end = time.time() + timeout
        j = self.job(jid)
        while time.time() < end and j["state"] not in states:
            time.sleep(0.5)
            j = self.job(jid)
        return j

    # ------------------------------------------------------------------------------------------ anime
    def play_anime(self, anilist, episode, audio="sub", source=None, from_start=True):
        before = set(list_pipes("anime-sh-"))
        body = {"anime": {"anilist": anilist, "episode": episode, **({"source": source} if source else {})},
                "from_start": from_start}
        r = post(self.c, "/api/v1/play", body)
        if r.status_code not in (200, 202):
            raise RuntimeError(f"play: {r.status_code} {r.text}")
        jid = r.json()["id"]
        end = time.time() + 150
        pipe = None
        while time.time() < end:
            new = [p for p in list_pipes("anime-sh-") if p not in before]
            if new:
                pipe = rf"\\.\pipe\{new[0]}"
                break
            j = self.job(jid)
            if j["state"] in ("failed", "cancelled"):
                raise RuntimeError(f"job {j['state']}: {j['message']}")
            time.sleep(0.4)
        if not pipe:
            raise RuntimeError("no mpv started within 150 s")
        return jid, pipe

    # ------------------------------------------------------------------------------------------ MovieBox
    def play_moviebox_release(self, release_id, caption_id=None, from_start=True):
        body = {"video": {"release_id": release_id, **({"caption_id": caption_id} if caption_id else {})}, "from_start": from_start}
        r = post(self.c, "/api/v1/play", body)
        if r.status_code not in (200, 202):
            raise RuntimeError(f"play: {r.status_code} {r.text}")
        jid = r.json()["id"]
        end = time.time() + 150
        while time.time() < end:
            j = self.job(jid)
            if j["state"] == "failed":
                code = next((e.get("code") for e in reversed(j["events"]) if e["kind"] == "failed"), None)
                raise RuntimeError(f"play failed: {code}: {j['message']}")
            if j["pid"]:
                return jid, rf"\\.\pipe\watchweb-test-{jid}", j["pid"]
            time.sleep(0.5)
        raise RuntimeError("no player within 150 s")
