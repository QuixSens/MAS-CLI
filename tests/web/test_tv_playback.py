"""WP-T: Play on the TV - the native player screen (FakePlayerHost) instead of mpv.

The website runs for real (WebApp + Starlette TestClient, anime-sh's real Container / PlaybackService /
ProviderManager / proxy with offline fakes, the real ingester in the background); only the player is a
simulated screen that talks contract C1 from its own thread. Checked:

  * anime: Play -> intro skip (a seek through the handle) -> auto-next -> tracked sessions (identity, eof,
    segments), resume from the tracker's position, Stop from the page, stream fallback after an open error,
    Now Playing, the host request (headers, mime, start, identity kept on the Python side);
  * Movies & Series: the bridge op "stream" (a bridge-level test double: the built bridge does not have it
    yet), tracker identity moviebox:<provider>:<subject>[:sXeY] with the seed meta, subtitle file, resume,
    release fallback after an open error, Stop, stream_close;
  * session info C4 and the 409 not_on_tv answers; the desktop path unchanged (no host: mpv).
"""

from __future__ import annotations

import asyncio
import base64
import io
import zlib
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from tests.helpers import MEDIA, TrackerEnv
from tests.web.anime_fakes import INTRO, ObfuscatedHls, anilist_transport, container_factory
from tests.web.common import BASE, GOOD, OFFLINE_METADATA, PORT, offline_anilist, post
from tests.web.test_tv_tracker import token
from watchtracker.db import open_db
from watchtracker.ingest import Ingestor
from watchweb import tvplayer
from watchweb.app import WebApp
from watchweb.moviebox import VideoError
from watchweb.tvplayer import FakePlayerHost

SHOWS = {9001: "Alpha Test Show", 9002: "Beta Test Show"}
SCALE = 4.0                      # the fake player runs 4x faster than the clock on the wall


class TvIngest(threading.Thread):
    """What the app's in-process ingester does, every 0.2 s; the test process stands in for the app."""

    def __init__(self, paths, cfg):
        super().__init__(daemon=True)
        self.paths, self.cfg, self.stop = paths, cfg, threading.Event()

    def run(self):
        conn = open_db(self.paths.db)
        ing = Ingestor(conn, self.paths, self.cfg, alive=lambda pid, started: pid == os.getpid())
        while not self.stop.is_set():
            ing.run_once()
            time.sleep(0.2)
        ing.run_once()
        conn.close()


def wait(fn, timeout=60, every=0.1, what="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = fn()
        if v:
            return v
        time.sleep(every)
    raise AssertionError(f"timed out waiting for {what}")


class TvBase(unittest.TestCase):
    """A WebApp with a FakePlayerHost, the ingester thread, and helpers."""

    NAME = "tv-playback"

    @classmethod
    def build_app(cls, host):
        raise NotImplementedError

    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv(cls.NAME)
        cls.envpatch = mock.patch.dict(os.environ, cls.env.env())
        cls.envpatch.start()
        os.environ.pop("WATCHWEB_PLATFORM", None)
        cls.host = FakePlayerHost(duration=12.0, time_scale=SCALE, spool_dir=cls.env.paths.spool)
        cls.ingest = TvIngest(cls.env.paths, cls.env.cfg)
        cls.ingest.start()
        cls.extra_setup()
        cls.app = cls.build_app(cls.host)
        cls.c = TestClient(cls.app.asgi, base_url=BASE, follow_redirects=False)
        cls.c.__enter__()                                  # one event loop for the class (lifespan on)
        assert cls.c.get(f"/launch?t={cls.app.sessions.new_launch_token()}").status_code == 303

    @classmethod
    def extra_setup(cls):
        pass

    @classmethod
    def extra_teardown(cls):
        pass

    @classmethod
    def tearDownClass(cls):
        cls.c.__exit__(None, None, None)                   # lifespan: the host says bye, the bridge/proxy close
        cls.ingest.stop.set()
        cls.ingest.join(10)
        cls.extra_teardown()
        cls.envpatch.stop()
        cls.env.close()

    # -- helpers
    def get(self, path, status=200):
        r = self.c.get(path)
        self.assertEqual(r.status_code, status, f"{path}: {r.text}")
        return r.json()

    def job(self, jid):
        return self.get(f"/api/v1/jobs/{jid}")

    def wait_state(self, jid, states, timeout=90):
        return wait(lambda: (lambda j: j if j["state"] in states else None)(self.job(jid)), timeout,
                    what=f"job {jid} in {states}")

    def sessions(self, key_like):
        return self.env.all("SELECT s.*, m.identity_key FROM playback_session s JOIN media m ON m.id = s.media_id"
                            " WHERE m.identity_key LIKE ? ORDER BY s.started_at", (key_like,))

    def wait_ingested(self, timeout=30):
        """Until every `end` line written so far is in the database (the ingester polls every 0.2 s)."""
        def caught_up():
            written = len(self.spool_events("end"))
            return (self.env.one("SELECT COUNT(*) FROM session_event WHERE kind='end'")[0] == written
                    and self.env.one("SELECT COUNT(*) FROM playback_session WHERE state='active'")[0] == 0)
        wait(caught_up, timeout, what="the ingester to catch up")

    def spool_events(self, kind):
        out = []
        for f in sorted(self.env.paths.spool.glob("**/*.jsonl")):
            out += [e for e in map(json.loads, f.read_text(encoding="utf-8").splitlines()) if e["t"] == kind]
        return out

    def progress(self, key):
        return self.env.one("SELECT mp.resume_position, mp.latest_completed FROM media_progress mp JOIN media m"
                            " ON m.id = mp.media_id WHERE m.identity_key = ?", (key,))


# ============================================================================ anime

class TvAnime(TvBase):
    NAME = "tv-anime"

    @classmethod
    def extra_setup(cls):
        cls.hls = ObfuscatedHls(MEDIA / "hls-tv", list(SHOWS))

    @classmethod
    def extra_teardown(cls):
        cls.hls.close()

    @classmethod
    def build_app(cls, host):
        return WebApp(cls.env.paths, cls.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                      anime_container_factory=container_factory(cls.hls, SHOWS),
                      anilist_transport=anilist_transport(SHOWS), web_cache=cls.env.dir / "cache-web",
                      player_host=host, **OFFLINE_METADATA)

    def play(self, aid, ep, from_start=False):
        r = post(self.c, "/api/v1/play", {"anime": {"anilist": aid, "episode": ep}, "from_start": from_start})
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    # -- tests (run in order)
    def test_1_session_info_and_the_tv_refusals(self):
        s = self.get("/api/v1/session")
        self.assertEqual((s["platform"], s["features"]),
                         ("android-tv", {"local": False, "downloads": False, "inspect": False, "drive": False, "stop_any": True, "sync_connect": False, "youtube": True, "sync": False, "app_update": False}))
        # The family TV keeps its own history: it never pairs with the phone and computer, nor signs in to YouTube.
        for path, body in (("/api/v1/sync/code", {}), ("/api/v1/sync/pair", {"code": "123456"}), ("/api/v1/sync/now", {})):
            r = post(self.c, path, body)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "not_on_tv"), path)
        for path in ("/api/v1/local", "/api/v1/local/files", "/api/v1/video/downloads", "/api/v1/video/inspect?release=v1",
                     "/api/v1/frame/1", "/api/v1/local/thumb/abc"):
            r = self.c.get(path)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "not_on_tv"), path)
        for path, body in (("/api/v1/local/roots", {"path": "C:\\x"}), ("/api/v1/local/register", {}),
                           ("/api/v1/video/download", {"release_id": "v1"}),
                           ("/api/v1/play", {"local": {"file_id": "abc"}}),
                           ("/api/v1/play", {"download": {"download_id": "d1"}})):
            r = post(self.c, path, body)
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "not_on_tv"), (path, body))
        self.assertEqual(self.get("/api/v1/anime/status")["available"], True)

    def test_2_catalog_still_works(self):
        src = self.get("/api/v1/anime/9001/sources?audio=sub")["items"]
        self.assertEqual([(s["provider"], s["episodes"]) for s in src], [("fakeprov", 2)])
        type(self).source_id = src[0]["id"]
        player = self.app.anime._c.__dict__["player"]
        self.assertEqual((player.name, type(player.inner).__name__), ("mpv", "TvAnimePlayer"))   # observed, TV inside

    def test_3_intro_skip_auto_next_and_tracking(self):
        self.host.requests.clear()
        job = self.play(9001, 1)
        done = self.wait_state(job["id"], ("ended", "failed", "cancelled"), timeout=120)
        self.assertEqual((done["state"], done["message"]), ("ended", "finished"), done["events"][-6:])
        ev = done["events"]
        self.assertEqual([e["episode"] for e in ev if e["kind"] == "launching"], [1.0, 2.0])
        self.assertTrue(all(e["proxied"] for e in ev if e["kind"] == "launching"))
        self.assertTrue(any(e["kind"] == "seek" and e["to_s"] == INTRO[1] for e in ev), "the intro skip went through the handle")
        self.assertTrue(any(e["kind"] == "status" and "intro" in e["message"].lower() for e in ev))
        self.assertIn("next_episode", [e["kind"] for e in ev])
        self.assertEqual([e["reason"] for e in ev if e["kind"] == "player_exit"], ["eof", "eof"])
        self.assertEqual(done["pid"], os.getpid())                               # the job's "process" is the app
        # what the player screen was asked to open (Kotlin gets exactly this JSON)
        r1, r2 = self.host.requests
        for r in (r1, r2):
            self.assertTrue(r["url"].startswith("http://127.0.0.1:"), r["url"])
            self.assertEqual((r["mime"], r["audio_lang"], r["subtitles"], r["start_s"]), ("application/x-mpegURL", None, [], 0.0))
            self.assertTrue(r["title"] and r["item_id"])
            self.assertIn("User-Agent", r["headers"])
            json.dumps(r)                                                        # JSON-serializable for Kotlin
        self.assertNotEqual(r1["item_id"], r2["item_id"])
        self.assertNotIn("identity", r1)                                          # tracking stays on the Python side

        self.wait_ingested()
        s1, s2 = self.sessions("anilist:9001:e1"), self.sessions("anilist:9001:e2")
        self.assertEqual((len(s1), len(s2)), (1, 1))
        for s in s1 + s2:
            self.assertEqual((s["source_app"], s["launcher"], s["end_reason"], s["completed"], s["state"]),
                             ("anime-sh", "anime-sh", "eof", 1, "ended"))
        self.assertGreaterEqual(s1[0]["seek_count"], 1)
        cov = self.env.one("SELECT coverage_seconds FROM media_progress WHERE media_id=?", (s1[0]["media_id"],))[0]
        self.assertLess(abs(cov - (12 - (INTRO[1] - INTRO[0]))), 1.6, cov)        # the skipped intro is not "seen"
        parent = self.env.one("SELECT identity_key, kind FROM media WHERE id=(SELECT parent_id FROM media WHERE id=?)",
                              (s1[0]["media_id"],))
        self.assertEqual(tuple(parent), ("anilist:9001", "series"))
        # one instance for the whole run: this process; its spool file is the only one
        inst = self.env.all("SELECT pid, status FROM player_instance")
        self.assertEqual([(r["pid"], r["status"]) for r in inst], [(os.getpid(), "active")])
        self.assertEqual(len(list(self.env.paths.spool.glob("*.jsonl"))), 1)
        starts = self.spool_events("start")
        self.assertEqual(starts[0]["ident"]["anilist"], 9001)
        self.assertEqual(starts[0]["ident"]["episode"], 1.0)
        # anime-sh kept its own history too
        from watchtracker.adapters import anime_sh as anime_adapter
        self.assertTrue(anime_adapter.app_db_path(self.env.paths).exists())

    def test_4_stop_from_the_page_and_now_playing(self):
        self.host.duration = {"show9002/ep1": 600.0}
        job = self.play(9002, 1)
        wait(lambda: self.env.one("SELECT COUNT(*) FROM playback_session s JOIN media m ON m.id=s.media_id"
                                  " WHERE m.identity_key='anilist:9002:e1' AND s.state='active'"
                                  " AND s.last_position > 6")[0], 60, what="playback past 6 s")
        now = self.get("/api/v1/now-playing")
        act = [a for a in now["active"] if a["pid"] == os.getpid() and "Beta" in (a["label"] or "")]
        self.assertEqual(len(act), 1, now)
        self.assertEqual((act[0]["source_app"], act[0]["paused"]), ("anime-sh", 0))
        self.assertTrue(any(j["id"] == job["id"] for j in now["jobs"]))
        r = post(self.c, f"/api/v1/jobs/{job['id']}/stop", {})
        self.assertEqual(r.status_code, 200, r.text)
        done = self.wait_state(job["id"], ("ended", "failed", "cancelled"))
        self.assertEqual((done["state"], done["message"]), ("ended", "stopped"))
        self.wait_ingested()
        s = self.sessions("anilist:9002:e1")
        self.assertEqual((len(s), s[0]["end_reason"], s[0]["completed"]), (1, "quit", 0))
        self.assertGreater(s[0]["last_position"], 6)
        self.assertTrue(self.host.players[-1].finished)

    def test_5_resume_from_the_trackers_position(self):
        pos = self.progress("anilist:9002:e1")[0]
        self.assertGreater(pos, 6)
        self.host.requests.clear()
        self.host.scripts.append(lambda p: (p.play(3), p.quit()))
        job = self.play(9002, 1)
        self.wait_state(job["id"], ("ended", "failed", "cancelled"))
        self.assertEqual(len(self.host.requests), 1)
        self.assertLessEqual(abs(self.host.requests[0]["start_s"] - pos), 1.0)       # int(round(tracker's position))
        self.assertTrue(any(e["kind"] == "launching" and abs(e["start_s"] - pos) <= 1.0 for e in self.job(job["id"])["events"]))
        # "start over"
        self.host.requests.clear()
        self.host.scripts.append(lambda p: (p.play(2), p.quit()))
        job2 = self.play(9002, 1, from_start=True)
        self.wait_state(job2["id"], ("ended", "failed", "cancelled"))
        self.assertEqual(self.host.requests[0]["start_s"], 0.0)
        self.wait_ingested()

    def test_6_stream_that_will_not_open_falls_through_to_a_retry(self):
        self.host.requests.clear()
        self.host.duration = 12.0
        self.host.fail_next("HTTP 403")
        job = self.play(9001, 2)
        done = self.wait_state(job["id"], ("ended", "failed", "cancelled"), timeout=120)
        self.assertEqual((done["state"], done["message"]), ("ended", "finished"), done["events"][-6:])
        self.assertEqual(len(self.host.requests), 2)                       # the first would not open, the retry played
        self.wait_ingested()
        rows = self.env.all("SELECT state, end_reason, media_id FROM playback_session ORDER BY started_at")
        self.assertIn(("failed", "error"), [(r["state"], r["end_reason"]) for r in rows])
        self.assertEqual(self.sessions("anilist:9001:e2")[-1]["end_reason"], "eof")
        self.assertEqual(len([e for e in self.spool_events("end") if e.get("loaded") is False]), 1)

    def test_7_replacing_the_item_ends_the_old_one_as_replaced(self):
        self.host.duration = 600.0
        h1 = self.app.player_host.open({"url": "http://127.0.0.1:9/a.m3u8", "title": "A"}, None)
        wait(lambda: h1.opened, 10, what="item 1 to open")
        self.assertTrue(h1.alive)

        async def second():
            return self.app.player_host.open({"url": "http://127.0.0.1:9/b.m3u8", "title": "B"}, None)
        h2 = self.c.portal.call(second)
        self.assertFalse(h1.alive)
        self.assertEqual(h1.close_reason, "replaced")
        wait(lambda: h2.opened, 10, what="item 2 to open")
        self.c.portal.call(self._stop_and_wait, h2)
        self.wait_ingested()
        reasons = [r["end_reason"] for r in self.env.all("SELECT end_reason FROM playback_session ORDER BY started_at")][-2:]
        self.assertEqual(reasons, ["replaced", "quit"])

    @staticmethod
    async def _stop_and_wait(h):
        h.stop()
        await h.wait_closed(10)


# ============================================================================ movies & series

MOVIE, SHOW = "9000000000000000001", "9000000000000000002"
CDN = "http://cdn.example"


class FakeStreamBridge:
    """A bridge-level test double for what the TV path needs (contract C3): `releases`, `captions`, `stream`,
    `stream_close`. The built moviebox-bridge.exe has no `stream` op yet; this stands in for it."""

    generation = 1
    pid = 4242

    def __init__(self, subtitle_file: Path):
        self.calls: list[tuple] = []
        self.subtitle_file = subtitle_file
        self.closed: list[str] = []
        self.gone: set[str] = set()              # release ids whose address cannot be renewed
        self._n = 0

    def status(self):
        return {"running": True, "pid": self.pid, "generation": 1, "starts_in_window": 1, "last_exit": None}

    def close(self, timeout=5.0):
        pass

    def kill(self, reason):
        pass

    @staticmethod
    def _release(rid, name, res=720, **kw):
        return {"release_id": rid, "filename": name, "quality": f"{res}p", "resolution": res, "size_bytes": None,
                "codec": "h264", "language": None, "mirrors": [], "host": "cdn.example", "dash": False,
                "captions": False, **kw}

    async def acall(self, op, timeout=45.0, **args):
        self.calls.append((op, args))
        if op == "releases":
            key = (args["subject"], args["season"], args["episode"])
            if key == (MOVIE, 0, 0):
                return [self._release("rel-a", "Night.Harbor.2021.720p.A.mp4"),
                        self._release("rel-b", "Night.Harbor.2021.720p.B.mp4")]
            if key == (SHOW, 1, 1):
                return [self._release("rel-s1", "Lantern.Street.S01E01.720p.mp4")]
            if key == (SHOW, 1, 2):
                return [self._release("rel-s2", "Lantern.Street.S01E02.720p.mp4", captions=True)]
            return []
        if op == "captions":
            return [{"caption_id": "cap-en", "name": "English"}]
        if op == "stream":
            self._n += 1
            rid = args["release_id"]
            show = rid.startswith("rel-s")
            res = {"url": f"{CDN}/files/{rid}.mp4?sig=SECRET", "headers": {"Referer": f"{CDN}/", "User-Agent": "FakeUA/1"},
                   "title": "Lantern Street" if show else "Night Harbor", "year": "2019" if show else "2021",
                   "stype": 2 if show else 1, "season": 1 if show else 0,
                   "episode": int(rid[-1]) if show else 0, "subtitle_file": None, "subtitle_url": None, "dash": False,
                   "via_sidecar": False, "stream_id": f"st{self._n}", "source_label": "Fake CDN"}
            if args.get("caption_id"):
                res["subtitle_file"] = str(self.subtitle_file)
            return res
        if op == "stream_close":
            self.closed.append(args["stream_id"])
            return {"closed": True}
        if op == "resolve":
            if args["release_id"] in self.gone:
                raise VideoError("the file is gone", 502, "no_stream")
            return {"url": f"{CDN}/files/{args['release_id']}.mp4?sig=FRESH", "headers": [["Referer", f"{CDN}/"]]}
        if op == "details" and args["subject"] == SHOW:
            return {"seasons": [{"number": 1, "episodes": [{"number": 1}, {"number": 2}]}]}
        raise AssertionError(f"unexpected bridge op {op}")


class TvVideo(TvBase):
    NAME = "tv-video"

    @classmethod
    def extra_setup(cls):
        cls.subtitle = cls.env.dir / "Lantern Street - S01E02.srt"
        cls.subtitle.write_text("1\n00:00:00,500 --> 00:00:03,000\nHello\n", encoding="utf-8")
        cls.bridge = FakeStreamBridge(cls.subtitle)

    @classmethod
    def build_app(cls, host):
        app = WebApp(cls.env.paths, cls.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                     video_exe=Path(sys.executable), anilist_transport=offline_anilist,
                     web_cache=cls.env.dir / "cache-web", player_host=host, **OFFLINE_METADATA)
        app.video._bridge = cls.bridge
        return app

    def releases(self, subject, season=0, episode=0):
        return self.get(f"/api/v1/video/releases?provider=moviebox&subject={subject}&season={season}&episode={episode}")

    def play(self, release_id, caption_id=None, from_start=False):
        body = {"video": {"release_id": release_id, **({"caption_id": caption_id} if caption_id else {})},
                "from_start": from_start}
        r = post(self.c, "/api/v1/play", body)
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def ops(self, op):
        return [a for o, a in self.bridge.calls if o == op]

    def release(self, subject, name_part, **kw):
        items = self.releases(subject, **kw)["items"]
        return next(r for r in items if name_part in r["filename"])["release_id"]

    def key_sessions(self, key):
        return self.sessions(key)

    # -- tests (run in order)
    def test_1_stop_from_the_page_now_playing_stream_close(self):
        self.host.duration = 600.0
        rid = self.release(MOVIE, "720p.A")
        self.host.requests.clear()
        job = self.play(rid)
        wait(lambda: self.job(job["id"])["state"] == "playing", 60, what="the job to reach playing (session found by pid)")
        j = self.job(job["id"])
        self.assertEqual(j["pid"], os.getpid())
        self.assertIsNotNone(j["session_id"])
        self.assertTrue(any(e["kind"] == "launched" and e.get("player") == "native" for e in j["events"]))
        req = self.host.requests[0]
        self.assertEqual(req["url"], f"{CDN}/files/rel-a.mp4?sig=SECRET")
        self.assertEqual(req["headers"], {"Referer": f"{CDN}/", "User-Agent": "FakeUA/1"})
        self.assertEqual((req["title"], req["start_s"], req["subtitles"], req["mime"]), ("Night Harbor", 0.0, [], None))
        self.assertEqual(self.ops("stream")[0], {"release_id": "rel-a"})                  # no resume_seconds, no player args
        self.assertEqual([a for a in self.ops("play")], [])                               # `play` (mpv) was never called
        time.sleep(2)
        now = self.get("/api/v1/now-playing")
        act = [a for a in now["active"] if a["pid"] == os.getpid()]
        self.assertEqual(len(act), 1, now)
        self.assertEqual((act[0]["source_app"], act[0]["label"]), ("moviebox", "Night Harbor (2021)"))
        r = post(self.c, f"/api/v1/jobs/{job['id']}/stop", {})
        self.assertEqual((r.status_code, r.json()["result"]), (200, "stop sent to the player"))
        done = self.wait_state(job["id"], ("ended", "failed"))
        self.assertEqual((done["state"], done["message"]), ("ended", "player closed"))
        wait(lambda: "st1" in self.bridge.closed, 10, what="stream_close")
        self.wait_ingested()
        s = self.key_sessions(f"moviebox:moviebox:{MOVIE}")
        self.assertEqual((len(s), s[0]["end_reason"], s[0]["source_app"], s[0]["launcher"]), (1, "quit", "moviebox", "moviebox"))
        m = self.env.one("SELECT title, kind, year FROM media WHERE identity_key=?", (f"moviebox:moviebox:{MOVIE}",))
        self.assertEqual((m[0], m[1]), ("Night Harbor", "movie"))
        start = self.spool_events("start")[-1]
        self.assertEqual(start["ident"], {"src": "moviebox", "provider": "moviebox", "subject_id": MOVIE, "season": 0,
                                          "episode": 0})
        self.assertEqual(start["path"], f"{CDN}/files/rel-a.mp4")                      # the signed query is not kept
        meta = self.spool_events("meta")[-1]
        self.assertEqual((meta["title"], meta["stype"], meta["release_year"]), ("Night Harbor", 1, "2021"))

    def test_2_resume_from_the_trackers_position(self):
        pos = self.progress(f"moviebox:moviebox:{MOVIE}")[0]
        self.assertGreater(pos, 2)
        self.host.requests.clear()
        self.host.scripts.append(lambda p: (p.play(2), p.quit()))
        job = self.play(self.release(MOVIE, "720p.A"))
        self.wait_state(job["id"], ("ended", "failed"))
        self.assertLessEqual(abs(self.host.requests[0]["start_s"] - pos), 1.0)
        self.assertEqual(self.ops("stream")[-1], {"release_id": "rel-a"})
        self.host.requests.clear()
        self.host.scripts.append(lambda p: (p.play(1), p.quit()))
        job = self.play(self.release(MOVIE, "720p.A"), from_start=True)
        self.wait_state(job["id"], ("ended", "failed"))
        self.assertEqual(self.host.requests[0]["start_s"], 0.0)
        self.wait_ingested()
        self.assertEqual(len(self.key_sessions(f"moviebox:moviebox:{MOVIE}")), 3)

    def test_3_episode_with_a_subtitle_plays_out(self):
        self.host.duration = 12.0
        self.host.requests.clear()
        rid = self.release(SHOW, "S01E02", season=1, episode=2)
        # captions come with the release token
        r = self.c.get(f"/api/v1/video/captions?release={rid}")
        self.assertEqual(r.status_code, 200, r.text)
        cid = r.json()["items"][0]["caption_id"]
        job = self.play(rid, cid)
        done = self.wait_state(job["id"], ("ended", "failed"), timeout=90)
        self.assertEqual(done["state"], "ended", done["events"][-4:])
        req = self.host.requests[0]
        self.assertEqual(req["subtitles"], [{"path": str(self.subtitle), "lang": None, "label": "English", "default": True}])
        self.assertEqual(self.ops("stream")[-1], {"release_id": "rel-s2", "caption_id": "cap-en"})
        self.wait_ingested()
        key = f"moviebox:moviebox:{SHOW}:s1e2"
        s = self.key_sessions(key)
        self.assertEqual((len(s), s[0]["end_reason"], s[0]["completed"]), (1, "eof", 1))
        m = self.env.one("SELECT kind, season_number, episode_number FROM media WHERE identity_key=?", (key,))
        self.assertEqual(tuple(m), ("episode", 1, 2))
        parent = self.env.one("SELECT identity_key FROM media WHERE id=(SELECT parent_id FROM media WHERE identity_key=?)", (key,))[0]
        self.assertEqual(parent, f"moviebox:moviebox:{SHOW}")
        wait(lambda: f"st{self.bridge._n}" in self.bridge.closed, 10, what="stream_close of the last stream")

    def test_4_release_that_will_not_open_falls_back_to_the_next(self):
        self.host.requests.clear()
        self.host.duration = 12.0
        self.host.fail_next("source error 403")
        n0 = len(self.ops("stream"))
        # a fresh title page listing, so neither copy is remembered as down
        rid = self.release(MOVIE, "720p.B")
        job = self.play(rid)
        done = self.wait_state(job["id"], ("ended", "failed"), timeout=90)
        self.assertEqual(done["state"], "ended", (done["message"], done["events"][-5:]))
        streams = self.ops("stream")[n0:]
        self.assertEqual([a["release_id"] for a in streams], ["rel-b", "rel-a"])      # B would not open, A played
        self.assertEqual(len(self.host.requests), 2)
        self.assertTrue(any(e["kind"] == "release" and e.get("fallback") for e in done["events"]))
        self.assertIn("could not open", " ".join(d["reason"] for d in done["details"]))
        self.wait_ingested()
        failed = self.env.all("SELECT state, end_reason FROM playback_session WHERE state='failed'")
        self.assertEqual([(r[0], r[1]) for r in failed], [("failed", "error")])

    def test_5_no_other_release_is_a_failed_job_with_the_reason(self):
        self.host.requests.clear()
        self.host.fail_next("source error 500")
        rid = self.release(SHOW, "S01E01", season=1, episode=1)
        job = self.play(rid)
        done = self.wait_state(job["id"], ("ended", "failed"), timeout=60)
        self.assertEqual(done["state"], "failed", done["events"][-4:])
        self.assertIn("the player could not open it", done["message"])
        self.assertEqual(len(self.host.requests), 1)

    def test_6_stop_while_still_resolving_cancels(self):
        # a job with no player yet: the stop button cancels the task
        async def slow(op, timeout=45.0, **args):
            if op == "stream":
                await asyncio.sleep(30)
            return await FakeStreamBridge.acall(self.bridge, op, timeout, **args)
        rid = self.release(SHOW, "S01E01", season=1, episode=1)
        with mock.patch.object(self.bridge, "acall", slow):
            job = self.play(rid)
            time.sleep(0.5)
            r = post(self.c, f"/api/v1/jobs/{job['id']}/stop", {})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["result"], "cancelled before the player started")
            self.wait_state(job["id"], ("cancelled", "failed", "ended"), 10)

    def _relink(self, p, seconds=2):
        """What the player screen does when its address answers 403: ask, and wait for the answer."""
        n = len(self.host.relinks)
        p._emit("relink", position_s=round(p.pos, 3), code="ERROR_CODE_IO_BAD_HTTP_STATUS")
        end = time.time() + 20
        while len(self.host.relinks) == n and not p.finished and time.time() < end:
            time.sleep(0.05)
            p._drain()
        p.play(seconds)

    def test_7_a_link_that_dies_is_renewed_then_another_release_takes_over(self):
        app = self.app.video
        app._down.clear()
        self.host.duration = 600.0
        self.host.requests.clear()
        self.host.relinks.clear()
        self.host.scripts.append(lambda p: (p.play(4), self._relink(p), self._relink(p), p.play(30)))
        self.host.scripts.append(lambda p: (p.play(2), p.quit()))
        job = self.play(self.release(MOVIE, "720p.A"), from_start=True)
        self.wait_state(job["id"], ("ended", "failed"), 60)
        self.assertEqual([(a["url"], a["headers"]) for a in self.host.relinks],
                         [(f"{CDN}/files/rel-a.mp4?sig=FRESH", {"Referer": f"{CDN}/"})])
        # It died again 2 s later: the other release goes on from there, in the same screen.
        wait(lambda: len(self.host.requests) == 2, 20, what="the other release")
        self.assertIn("rel-b", self.host.requests[1]["url"])
        self.assertAlmostEqual(self.host.requests[1]["start_s"], 6.0, delta=1.5)
        wait(lambda: not self.app.jobs.active(), 20, what="the second job to end")

    def test_8_the_next_episode_follows(self):
        self.app.video._down.clear()
        self.host.duration = 8.0
        self.host.requests.clear()
        self.host.offered.clear()
        job = self.play(self.release(SHOW, "S01E01", season=1, episode=1), from_start=True)
        self.wait_state(job["id"], ("ended", "failed"), 60)
        wait(lambda: len(self.host.requests) == 2, 30, what="the next episode")
        self.assertEqual([o[1] for o in self.host.offered][:1], ["S01E02"])
        self.assertIn("rel-s2", self.host.requests[1]["url"])
        wait(lambda: not self.app.jobs.active(), 40, what="the second episode to end")
        time.sleep(1)
        self.assertEqual(len(self.host.requests), 2)               # nothing follows the last one

    def test_9_a_downloaded_episode_plays_without_the_source(self):
        video = self.app.video
        with mock.patch.object(video, "on_phone", True), mock.patch.object(video.downloads, "offline", True):
            body = b"x" * 4096
            with mock.patch("watchweb.downloads.urllib.request.urlopen", lambda req, timeout: FakeFile(body)):
                token = self.release(SHOW, "S01E02", season=1, episode=2)
                r = self.c.portal.call(video.download, token)
                wait(lambda: video.downloads.get(r["download_id"]).state == "complete", 10, what="the download")
            self.assertEqual(self.ops("stream")[-1], {"release_id": "rel-s2", "caption_id": "cap-en"})
            self.host.requests.clear()
            self.host.scripts.append(lambda p: (p.play(2), p.quit()))

            async def down(op, timeout=45.0, **args):
                raise VideoError("no network", 502, "provider")
            with mock.patch.object(self.bridge, "acall", down):
                job = self.c.portal.call(lambda: video.play_identity(f"moviebox:moviebox:{SHOW}:s1e2", from_start=True))
                done = self.wait_state(job.id, ("ended", "failed"), 30)
            self.assertEqual(done["state"], "ended", done["events"][-4:])
            req = self.host.requests[0]
            self.assertTrue(req["url"].startswith("file:///") and req["url"].endswith("S01E02.720p.mp4"), req["url"])
            self.assertEqual(req["title"], "Lantern Street · S01E02")
            self.assertIn("Hello", Path(req["subtitles"][0]["path"]).read_text(encoding="utf-8"))      # kept with the film
        self.wait_ingested()
        self.assertEqual(self.key_sessions(f"moviebox:moviebox:{SHOW}:s1e2")[-1]["end_reason"], "quit")


    def test_a_file_that_cannot_seek_is_never_played(self):
        self.app.video._down.clear()
        self.host.requests.clear()
        for _ in range(2):                       # neither copy of the film can seek
            self.host.fail_next("no ranges", code="not_seekable")
        job = self.play(self.release(MOVIE, "720p.B"), from_start=True)
        done = self.wait_state(job["id"], ("ended", "failed"), 60)
        self.assertEqual(done["state"], "failed", done["events"][-4:])
        self.assertEqual(["rel-b" in r["url"] for r in self.host.requests], [True, False])     # each asked once
        self.assertEqual(len(self.app.video._down), 2)              # and left out for a while
        self.app.video._down.clear()

    def test_leaving_in_the_moment_the_search_starts_ends_it_too(self):
        self.app.video._down.clear()
        self.host.requests.clear()
        self.host.fail_next("source error 403")
        slow = self.app.video._fallback_candidates

        async def left(job):                     # noted, but there was no task to cancel yet
            job._stopping = True
            return await slow(job)
        with mock.patch.object(self.app.video, "_fallback_candidates", left):
            job = self.play(self.release(MOVIE, "720p.A"), from_start=True)
            done = self.wait_state(job["id"], ("ended", "failed", "cancelled"), 30)
        self.assertEqual((done["state"], len(self.host.requests)), ("cancelled", 1))

    def test_leaving_while_another_source_is_looked_for_ends_the_search(self):
        self.app.video._down.clear()
        self.host.requests.clear()
        self.host.fail_next("source error 403")
        slow = self.app.video._fallback_candidates

        async def waiting(job):
            tvplayer.on_player_event(json.dumps({"ev": "giveup", "item_id": "x"}))
            await asyncio.sleep(1)
            return await slow(job)
        with mock.patch.object(self.app.video, "_fallback_candidates", waiting):
            job = self.play(self.release(MOVIE, "720p.A"), from_start=True)
            done = self.wait_state(job["id"], ("ended", "failed", "cancelled"), 30)
        time.sleep(1)
        self.assertEqual((done["state"], len(self.host.requests)), ("cancelled", 1))


class FakeFile(io.BytesIO):
    """urlopen's answer for a small file."""
    status = 200

    def __init__(self, body):
        super().__init__(body)
        self.headers = {"Content-Type": "video/mp4", "Content-Length": str(len(body))}


# ============================================================================ the real bridge's "stream" op

from tests.web.test_web_video import BRIDGE, bridge_env  # noqa: E402
from tests.web.video_fakes import FakeCdn, write_catalog, MOVIE as RMOVIE  # noqa: E402


@unittest.skipUnless(BRIDGE.exists(), "the MovieBox bridge is not built")
class TvVideoRealBridge(TvBase):
    """The same Play, against the real moviebox-bridge.exe (test catalog) and its `stream` op."""

    NAME = "tv-video-real"

    @classmethod
    def extra_setup(cls):
        cls.cdn = FakeCdn(MEDIA / "cdn")
        cls.catalog = write_catalog(cls.env.dir / "catalog.json", cls.cdn)

    @classmethod
    def extra_teardown(cls):
        cls.cdn.close()

    @classmethod
    def build_app(cls, host):
        return WebApp(cls.env.paths, cls.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                      video_bridge_env=bridge_env(cls.env, cls.catalog), anilist_transport=offline_anilist,
                      web_cache=cls.env.dir / "cache-web", player_host=host, **OFFLINE_METADATA)

    def test_stream_op_feeds_the_native_player(self):
        r = self.c.get(f"/api/v1/video/releases?provider=moviebox&subject={RMOVIE}&season=0&episode=0")
        if r.status_code != 200 or not r.json()["items"]:
            self.skipTest(f"no test catalog releases: {r.text[:200]}")
        items = r.json()["items"]
        rid = next(i for i in items if "720p" in i["filename"])["release_id"]
        self.host.duration = 600.0
        self.host.scripts.append(lambda p: (p.play(3), p.quit()))
        j = post(self.c, "/api/v1/play", {"video": {"release_id": rid}})
        self.assertEqual(j.status_code, 202, j.text)
        done = self.wait_state(j.json()["id"], ("ended", "failed"), 60)
        self.assertEqual(done["state"], "ended", done["events"][-4:])
        req = self.host.requests[0]
        self.assertTrue(req["url"].startswith(("http://127.0.0.1", "http://localhost")), req["url"])
        self.assertTrue(req["title"])
        self.wait_ingested()
        s = self.sessions(f"moviebox:moviebox:{RMOVIE}")
        self.assertEqual((len(s), s[0]["end_reason"]), (1, "quit"))
        meta = self.spool_events("meta")[-1]
        self.assertTrue(meta["title"] and meta["stype"] in (1, 2))


# ============================================================================ the Android host (Kotlin stubbed)

class AndroidHostContract(unittest.TestCase):
    """AndroidPlayerHost talks to com.watchtracker.tv.PlayerBridge through Chaquopy's `java.jclass`; here a stub
    module plays Kotlin, and its thread calls on_player_event the way the real one does."""

    def setUp(self):
        self.env = TrackerEnv("tv-android")
        self.calls: list[tuple] = []
        calls = self.calls

        class PlayerBridge:
            @staticmethod
            def open(js):
                calls.append(("open", json.loads(js)))

            @staticmethod
            def seek(item_id, seconds):
                calls.append(("seek", item_id, seconds))

            @staticmethod
            def stop(item_id):
                calls.append(("stop", item_id))

        import types
        mod = types.ModuleType("java")
        mod.jclass = lambda name: (calls.append(("class", name)), PlayerBridge)[1]
        self.patch = mock.patch.dict(sys.modules, {"java": mod})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.env.close()

    def test_commands_and_events_across_threads(self):
        from watchweb.tvplayer import AndroidPlayerHost, on_player_event
        host = AndroidPlayerHost(spool_dir=self.env.paths.spool)

        def kotlin(item_id, script):
            def run():
                for ev in script:
                    time.sleep(0.05)
                    on_player_event(json.dumps({**ev, "item_id": item_id}))
            t = threading.Thread(target=run)
            t.start()
            return t

        async def go():
            h = host.open({"url": "http://127.0.0.1:1/x.m3u8", "title": "T", "start_s": 5.0,
                           "headers": {"Referer": "http://r/"}, "audio_lang": "en"},
                          {"identity": token({"src": "anime-sh", "anilist": 9301, "episode": 1, "title": "Android Show"})})
            self.assertTrue(h.alive)
            t = kotlin(h.item_id, [
                {"ev": "opened", "duration_s": 100.0, "tracks": []},
                {"ev": "tick", "position_s": 5.0, "duration_s": 100.0, "paused": False, "buffering": False, "speed": 1.0},
                {"ev": "tick", "position_s": 6.0, "duration_s": 100.0, "paused": False, "buffering": False, "speed": 1.0},
                {"ev": "pause", "position_s": 6.5},
                {"ev": "resume", "position_s": 6.5},
                {"ev": "seek", "from_s": 7.0, "to_s": 50.0},
                {"ev": "closed", "reason": "quit", "position_s": 50.0, "duration_s": 100.0}])
            h.seek(33.0)
            seen = [ev["ev"] async for ev in h.events()]
            t.join()
            return h, seen
        h, seen = asyncio.run(go())
        self.assertEqual(seen, ["opened", "tick", "tick", "pause", "resume", "seek", "closed"])
        self.assertFalse(h.alive)
        self.assertEqual(h.close_reason, "quit")
        self.assertEqual(self.calls[0], ("class", "com.watchtracker.tv.PlayerBridge"))
        op = next(c for c in self.calls if c[0] == "open")[1]
        self.assertEqual((op["url"], op["title"], op["start_s"], op["headers"], op["audio_lang"]),
                         ("http://127.0.0.1:1/x.m3u8", "T", 5.0, {"Referer": "http://r/"}, "en"))
        self.assertEqual(op["item_id"], h.item_id)
        self.assertIn(("seek", h.item_id, 33.0), self.calls)
        asyncio.run(host.aclose())
        Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=lambda *a: False).run_once()
        s = self.env.one("SELECT state, end_reason, last_position, start_position, seek_count, pause_count FROM playback_session")
        self.assertEqual((s[0], s[1], s[3], s[4], s[5]), ("ended", "quit", 5.0, 1, 1))
        self.assertEqual(s[2], 50.0)
        key = self.env.one("SELECT m.identity_key FROM media m JOIN playback_session s ON s.media_id=m.id")[0]
        self.assertEqual(key, "anilist:9301:e1")

    def test_unknown_items_and_garbage_are_ignored(self):
        from watchweb.tvplayer import on_player_event
        on_player_event("not json")
        on_player_event(json.dumps({"ev": "tick", "item_id": "nobody", "position_s": 1}))
        on_player_event(json.dumps([1, 2]))

    def test_a_failing_native_open_is_an_error_event_not_an_exception(self):
        from watchweb.tvplayer import AndroidPlayerHost
        host = AndroidPlayerHost(spool_dir=self.env.paths.spool)
        with mock.patch.object(host, "_native_open", side_effect=RuntimeError("no screen")):
            async def go():
                h = host.open({"url": "http://127.0.0.1:1/x.m3u8", "title": "T"}, None)
                return h, [ev["ev"] async for ev in h.events()]
            h, seen = asyncio.run(go())
        self.assertEqual(seen, ["error", "closed"])
        self.assertEqual((h.alive, h.exit_code), (False, 2))
        asyncio.run(host.aclose())


# ============================================================================ the phone, and sync

class PhoneSync(unittest.TestCase):
    """The phone is the TV's host with its own name; the sync routes on it and on the PC (no Google here)."""

    def _app(self, platform, host):
        env = TrackerEnv("phone-sync")
        self.addCleanup(env.close)
        p = mock.patch.dict(os.environ, {**env.env(), "WATCHWEB_PLATFORM": platform or ""})
        p.start()
        self.addCleanup(p.stop)
        app = WebApp(env.paths, env.cfg, frontend_dir=None, start_daemon=False, port=PORT, player_host=host,
                     web_cache=env.dir / "cache-web", **OFFLINE_METADATA)
        c = TestClient(app.asgi, base_url=BASE, follow_redirects=False)
        c.__enter__()
        self.addCleanup(c.__exit__, None, None, None)
        self.assertEqual(c.get(f"/launch?t={app.sessions.new_launch_token()}").status_code, 303)
        return app, c

    def test_phone(self):
        app, c = self._app("android-phone", None)
        s = c.get("/api/v1/session").json()
        self.assertEqual((s["platform"], s["features"]["local"], s["features"]["sync_connect"]), ("android-phone", False, False))
        self.assertFalse(c.get("/api/v1/sync").json()["connected"])
        app.open_browser = lambda url: self.fail("the phone never opens Google's sign-in")
        self.assertEqual(post(c, "/api/v1/sync/connect", {}).status_code, 409)
        r = post(c, "/api/v1/sync/pair", {"code": "WTSYNC1:nonsense"})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "sync_bad_code"))
        self.assertFalse(c.get("/api/v1/sync").json()["connected"])
        # a good code: the sign-in is kept, and never sent back by the status
        from watchtracker import sync_drive
        code = sync_drive.PAIR_PREFIX + base64.urlsafe_b64encode(zlib.compress(json.dumps(
            ["client-id-12345", "client-secret-1", "refresh-token-1"]).encode())).rstrip(b"=").decode()
        with mock.patch.object(sync_drive.Drive, "list", return_value={}):
            r = post(c, "/api/v1/sync/pair", {"code": code[:30] + "\n " + code[30:]})
        self.assertEqual((r.status_code, r.json()["connected"]), (200, True), r.text)
        self.assertNotIn("refresh-token-1", r.text)
        self.assertFalse(post(c, "/api/v1/sync/disconnect", {}).json()["connected"])

    def test_pc(self):
        app, c = self._app(None, None)
        app.open_browser = lambda url: self.fail("no client, so nothing to open")
        r = post(c, "/api/v1/sync/connect", {})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "sync_no_client"))
        r = post(c, "/api/v1/sync/code", {})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "sync_not_connected"))
        self.assertEqual(c.post("/api/v1/sync/code", json={}).status_code, 403)   # another site cannot ask for it


# ============================================================================ desktop unchanged

class DesktopUnchanged(unittest.TestCase):
    """No player host: the website is what it was (mpv, local files, downloads)."""

    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("tv-desktop")
        cls.envpatch = mock.patch.dict(os.environ, cls.env.env())
        cls.envpatch.start()
        os.environ.pop("WATCHWEB_PLATFORM", None)
        cls.hls = ObfuscatedHls(MEDIA / "hls-tv", [9001])
        cls.app = WebApp(cls.env.paths, cls.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                         anime_container_factory=container_factory(cls.hls, SHOWS),
                         anilist_transport=anilist_transport(SHOWS), web_cache=cls.env.dir / "cache-web",
                         **OFFLINE_METADATA)
        cls.c = TestClient(cls.app.asgi, base_url=BASE, follow_redirects=False)
        cls.c.__enter__()
        assert cls.c.get(f"/launch?t={cls.app.sessions.new_launch_token()}").status_code == 303

    @classmethod
    def tearDownClass(cls):
        cls.c.__exit__(None, None, None)
        cls.hls.close()
        cls.envpatch.stop()
        cls.env.close()

    def test_session_info_and_features(self):
        s = self.c.get("/api/v1/session").json()
        self.assertEqual((s["ok"], s["platform"], s["features"]),
                         (True, "desktop", {"local": True, "downloads": True, "inspect": True, "drive": True, "stop_any": False, "sync_connect": True, "youtube": True, "sync": True, "app_update": False}))
        self.assertIsNone(self.app.player_host)

    def test_desktop_endpoints_are_not_refused(self):
        self.assertEqual(self.c.get("/api/v1/local").status_code, 200)
        self.assertEqual(self.c.get("/api/v1/video/downloads").status_code, 200)
        r = self.c.get("/api/v1/local/files?root=0")
        self.assertNotEqual(r.json().get("error", {}).get("code"), "not_on_tv")
        r = post(self.c, "/api/v1/play", {"local": {"file_id": "nope"}})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (404, "unknown_file"))

    def test_anime_still_uses_mpv(self):
        self.assertEqual(self.c.get("/api/v1/anime/9001/sources?audio=sub").status_code, 200)
        player = self.app.anime._c.__dict__["player"]
        self.assertEqual((player.name, type(player.inner).__name__), ("mpv", "MpvPlayer"))

    def test_any_job_can_be_stopped(self):
        job = self.app.jobs.register(kind="video", target={"video": {}}, label="x", start=0.0, state="resolving")
        r = post(self.c, f"/api/v1/jobs/{job.id}/stop", {})
        self.assertEqual((r.status_code, r.json()["result"]), (200, "cancelled before the player started"))
        r = post(self.c, "/api/v1/players/nope/stop", {})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (404, "not_found"))

    def test_android_platform_env_makes_the_android_host(self):
        from watchweb.tvplayer import AndroidPlayerHost
        with mock.patch.dict(os.environ, {"WATCHWEB_PLATFORM": "android-tv"}):
            app = WebApp(self.env.paths, self.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                         anilist_transport=offline_anilist, web_cache=self.env.dir / "cache-web2", **OFFLINE_METADATA)
        self.assertIsInstance(app.player_host, AndroidPlayerHost)
        self.assertEqual((app.platform, app.features["stop_any"], app.features["local"]), ("android-tv", True, False))
        app.jobs.stop()
        self.assertNotIn("java", sys.modules)                    # Chaquopy's module is never imported off Android


if __name__ == "__main__":
    unittest.main()
