"""Movies & Series through the website, offline, with the real MovieBox engine.

The bridge is the real build\\moviebox-bridge\\moviebox-bridge.exe (MovieBox-TUI's
library); only the provider answers come from a fake catalog
(tests\\web\\video_fakes.py) pointing at a local CDN. mpv is the real bundled
mpv (headless); the ingester runs in the background like the daemon.

BridgeSupervision - the Python supervisor around the bridge process:
  timeouts, a stuck bridge restarted, crash recovery, restart budget,
  structured errors, safe shutdown, exit when the website's pipe closes.
WebVideo (in order) -
  1  catalog, title, releases, subtitles through the API; no stream URL reaches
     the page; hostile ids refused
  2  a DASH movie: MovieBox's sidecar proxy is used (mpv never touches the CDN);
     the canonical session is the right movie; Resume hands mpv the tracker's
     position (+-1 s); MovieBox-TUI's own history shows the same progress; nothing
     re-imported, no duplicate history
  3  an episode with an external subtitle: downloaded by MovieBox's code, loaded
     by mpv, deleted after playback; identity moviebox:...:s1e2
  4  Play from the library picks MovieBox's last-played release
  5  bridge restarted between listing and playing: the release is found again
  6  bridge killed during playback: mpv keeps playing and the session is whole
  7  the real tracker daemon killed and restarted during playback
  8  website restarted during playback: Now Playing comes from watch.db
  9  watchlist: a never-watched title added from its page, then linked once played
 10  consistency: one session per player, no ingest errors
 11  film pages from Discover: MovieBox and 4KHDHub titles reach the same canonical
     work as History (registering a never-played film links it by the works rules);
     an ambiguous fit is flagged, never merged; series and hostile input refused
MovieBoxTuiAtTheSameTime - the real moviebox-tui.exe running on the same data
  while the website plays; afterwards its startup history shows the session.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import unittest
from contextlib import closing
from unittest import mock
from urllib.parse import quote

from starlette.testclient import TestClient

from tests.helpers import MEDIA, NO_WINDOW, ROOT, TrackerEnv
from tests.web.common import BASE, OFFLINE_METADATA, PORT, offline_anilist, post
from tests.web.test_web_anime import wait
from tests.web.test_web_playback import BackgroundIngest, Pipe
from tests.web.video_fakes import MOVIE, SHOW, FakeCdn, write_catalog
from watchtracker import actions, daemon
from watchtracker.adapters import moviebox as mb
from watchtracker.db import connect
from watchtracker.winproc import pid_alive
from watchweb.app import WebApp
from watchweb.moviebox import Bridge, VideoError

BRIDGE = ROOT / "build" / "moviebox-bridge" / "moviebox-bridge.exe"
MOVIE_KEY = f"moviebox:moviebox:{MOVIE}"
EP1_KEY = f"moviebox:moviebox:{SHOW}:s1e1"
EP2_KEY = f"moviebox:moviebox:{SHOW}:s1e2"


def bridge_env(env: TrackerEnv, catalog=None, **extra) -> dict:
    e = {"MOVIEBOX_BRIDGE_TEST_OPS": "1", "WATCHWEB_TEST_IPC": "1",
         "MOVIEBOX_CACHE_DIR": str(env.dir / "cache-moviebox")}
    if catalog:
        e["MOVIEBOX_BRIDGE_TEST_CATALOG"] = str(catalog)
    e.update(extra)
    return e


@unittest.skipUnless(BRIDGE.exists(), "the MovieBox bridge is not built (scripts\\Build-MovieBoxBridge.ps1)")
class BridgeSupervision(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("bridge-sup")
        self.bridges = []

    def tearDown(self):
        for b in self.bridges:
            b.close(2)
        self.env.close()

    def make(self, test_ops=True, **kw) -> Bridge:
        e = mb.child_env(self.env.paths)
        e.update(bridge_env(self.env))
        if not test_ops:
            e.pop("MOVIEBOX_BRIDGE_TEST_OPS")
        b = Bridge(BRIDGE, env=e, cwd=str(ROOT), log_path=self.env.dir / "bridge.log", **kw)
        self.bridges.append(b)
        return b

    def test_calls_errors_and_timeouts(self):
        b = self.make()
        v = b.call("version")
        self.assertEqual((v["bridge"], v["test_ops"]), ("1.0.0", True))
        self.assertEqual(b.call("test_sleep", ms=20), {"slept": True})
        with self.assertRaises(VideoError) as e:
            b.call("no_such_op")
        self.assertEqual((e.exception.code, e.exception.status), ("bad_request", 400))
        with self.assertRaises(VideoError) as e:
            b.call("details", provider="dramachi", subject="1")
        self.assertEqual(e.exception.code, "unsupported")
        # One slow call times out; the bridge stays up and answers others meanwhile.
        with self.assertRaises(VideoError) as e:
            b.call("test_sleep", timeout=0.3, ms=2000)
        self.assertEqual((e.exception.code, e.exception.status), ("timeout", 504))
        self.assertEqual(b.call("version")["pid"], v["pid"])
        # Three in a row: the bridge is considered stuck and replaced.
        gen = b.generation
        for _ in range(3):
            with self.assertRaises(VideoError):
                b.call("test_sleep", timeout=0.2, ms=3000)
        wait(lambda: b.pid is None, 10, what="stuck bridge killed")
        self.assertNotEqual(b.call("version")["pid"], v["pid"])
        self.assertEqual(b.generation, gen + 1)
        # A huge request line is refused without taking the bridge down.
        fut = b.submit("search", provider="moviebox", q="x" * (1 << 21))
        time.sleep(0.5)
        self.assertEqual(b.call("version")["pid"], b.pid)
        fut.cancel()
        self.assertIn("generation 2", (self.env.dir / "bridge.log").read_text(encoding="utf-8"))

    def test_test_ops_are_off_by_default(self):
        b = self.make(test_ops=False)
        self.assertFalse(b.call("version")["test_ops"])
        for op in ("test_sleep", "test_crash", "test_play_url", "tui_history"):
            with self.assertRaises(VideoError) as e:
                b.call(op)
            self.assertEqual(e.exception.code, "bad_request", op)

    def test_crash_recovery_and_restart_budget(self):
        b = self.make(max_starts=2, window_s=60)
        pid1 = b.call("version")["pid"]
        slow = b.submit("test_sleep", ms=8000)
        b.submit("test_crash")
        with self.assertRaises(VideoError) as e:
            slow.result(10)
        self.assertEqual((e.exception.code, e.exception.status), ("bridge_stopped", 503))
        self.assertIn("exit 3", str(e.exception))
        self.assertEqual(b.last_exit[1], 3)
        pid2 = b.call("version")["pid"]                   # next call: a fresh bridge
        self.assertNotEqual(pid1, pid2)
        b.submit("test_crash")
        wait(lambda: b.pid is None, 10, what="second crash")
        with self.assertRaises(VideoError) as e:          # third start is over budget
            b.call("version")
        self.assertEqual(e.exception.code, "bridge_unavailable")
        self.assertIn("moviebox-bridge.log", str(e.exception))

    def test_safe_shutdown(self):
        b = self.make()
        pid = b.call("version")["pid"]
        slow = b.submit("test_sleep", ms=60000)
        t0 = time.time()
        b.close(timeout=3)
        self.assertLess(time.time() - t0, 10)
        self.assertFalse(pid_alive(pid))
        with self.assertRaises(VideoError) as e:
            slow.result(5)
        self.assertEqual(e.exception.code, "bridge_stopped")
        with self.assertRaises(VideoError):
            b.call("version")

    def test_exits_when_the_website_disappears(self):
        e = mb.child_env(self.env.paths)
        p = subprocess.Popen([str(BRIDGE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=e, creationflags=NO_WINDOW)
        p.stdin.write(b'{"id": 1, "op": "version"}\n')
        p.stdin.flush()
        self.assertTrue(json.loads(p.stdout.readline())["ok"])
        p.stdin.close()                                   # what a crashed website leaves behind
        self.assertEqual(p.wait(10), 0)


@unittest.skipUnless(BRIDGE.exists(), "the MovieBox bridge is not built (scripts\\Build-MovieBoxBridge.ps1)")
class WebVideo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-video")
        cls.envpatch = mock.patch.dict(os.environ, cls.env.env(WATCHTRACKER_DATA_DIR=cls.env.paths.data))
        cls.envpatch.start()
        cls.cdn = FakeCdn(MEDIA / "cdn")
        cls.catalog = write_catalog(cls.env.dir / "catalog.json", cls.cdn)
        cls.ingest = BackgroundIngest(cls.env.paths, cls.env.cfg)
        cls.ingest.start()
        cls.open_app()

    @classmethod
    def open_app(cls):
        cls.app = WebApp(cls.env.paths, cls.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                         video_bridge_env=bridge_env(cls.env, cls.catalog), anilist_transport=offline_anilist,
                         web_cache=cls.env.dir / "cache-web", **OFFLINE_METADATA)
        cls.c = TestClient(cls.app.asgi, base_url=BASE, follow_redirects=False)
        cls.c.__enter__()                                  # one event loop (lifespan on)
        assert cls.c.get(f"/launch?t={cls.app.sessions.new_launch_token()}").status_code == 303

    @classmethod
    def close_app(cls):
        cls.c.__exit__(None, None, None)                   # lifespan: the bridge is shut down

    @classmethod
    def tearDownClass(cls):
        cls.close_app()
        cls.ingest.stop.set()
        cls.ingest.join(10)
        daemon.request_stop(cls.env.paths, 5)
        cls.cdn.close()
        cls.envpatch.stop()
        cls.env.close()

    # ------------------------------------------------------------ helpers
    def get(self, path, status=200):
        r = self.c.get(path)
        self.assertEqual(r.status_code, status, f"{path}: {r.text}")
        return r.json()

    def q(self, subject=MOVIE, provider="moviebox"):
        return f"provider={provider}&subject={subject}"

    def releases(self, subject=MOVIE, season=0, episode=0):
        return self.get(f"/api/v1/video/releases?{self.q(subject)}&season={season}&episode={episode}")

    def play(self, body, status=202):
        r = post(self.c, "/api/v1/play", body)
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def job(self, jid):
        return self.get(f"/api/v1/jobs/{jid}")

    def wait_state(self, jid, states, timeout=60):
        return wait(lambda: (lambda j: j if j["state"] in states else None)(self.job(jid)), timeout,
                    what=f"job {jid} in {states}")

    def pipe(self, jid) -> Pipe:
        try:
            return Pipe(rf"\\.\pipe\watchweb-test-{jid}", timeout=30)
        except OSError:
            j = self.job(jid)
            raise AssertionError(f"mpv for job {jid} did not come up: {j['state']} {j['message']} {j['events'][-4:]}")

    def sessions(self, key):
        return self.env.all("SELECT s.*, m.identity_key, m.kind, m.title FROM playback_session s"
                            " JOIN media m ON m.id = s.media_id WHERE m.identity_key = ? ORDER BY s.started_at", (key,))

    def wait_ended(self, key, n):
        return wait(lambda: (lambda rows: rows if len(rows) >= n and rows[-1]["state"] == "ended" else None)(
            self.sessions(key)), 30, what=f"{n} ended session(s) of {key}")

    def media_id(self, key):
        return self.env.one("SELECT id FROM media WHERE identity_key=?", (key,))[0]

    def events(self, job, kind):
        return [e for e in job["events"] if e["kind"] == kind]

    # ------------------------------------------------------------ tests (in order)
    def test_00_a_partial_listing_says_so(self):
        # Through the real bridge process: its {"items", "incomplete"} answer reaches the page.
        self.assertIsNone(self.releases(SHOW, 1, 1)["incomplete"])
        partial = self.releases(SHOW, 1, 2)
        self.assertEqual(partial["incomplete"], "1 page(s) could not be read")
        self.assertEqual(len(partial["items"]), 1)

    def test_01_catalog_api(self):
        st = self.get("/api/v1/video/status")
        self.assertTrue(st["available"], st)
        home = self.get("/api/v1/video/home")
        self.assertEqual([(i["subject"], i["type"]) for i in home["items"]], [(MOVIE, "movie"), (SHOW, "series")])
        self.assertEqual(home["items"][0]["metrics"]["rating"], 7.1)
        hits = self.get("/api/v1/video/search?provider=moviebox&q=lantern")["items"]
        self.assertEqual({h["subject"] for h in hits}, {SHOW})
        t = self.get(f"/api/v1/video/title?{self.q()}")
        self.assertEqual((t["title"], t["series"], t["year"], t["tracker"]), ("Night Harbor", False, "2021", {}))
        s = self.get(f"/api/v1/video/title?{self.q(SHOW)}")
        self.assertEqual([(x["number"], len(x["episodes"])) for x in s["seasons"]], [(1, 2)])
        rel = self.releases()
        self.assertEqual([(r["quality"], r["dash"], r["captions"]) for r in rel["items"]],
                         [("1080p", True, False), ("720p", False, True)])
        self.assertEqual(rel["suggested"], rel["items"][0]["release_id"])
        self.assertEqual(rel["identity"], MOVIE_KEY)
        text = json.dumps(rel)
        self.assertNotIn("index.mpd", text)               # stream URLs never reach the page
        self.assertNotIn("/files/", text)
        self.assertNotIn("Referer", text)
        ep2 = self.releases(SHOW, 1, 2)
        subs = self.get(f"/api/v1/video/captions?release={ep2['items'][0]['release_id']}")["items"]
        self.assertEqual([c["name"] for c in subs], ["English"])
        self.assertNotIn("srt", json.dumps(subs))
        # Hostile or malformed ids
        for bad in ("abc", "1/../2", "https://evil.example/x", ""):
            self.get(f"/api/v1/video/title?provider=moviebox&subject={bad}", 400)
        for bad in ("https://evil.example/x", "//evil.example/x", "/a/../../etc", "/x?y=1"):
            self.get(f"/api/v1/video/title?provider=fourkhdhub&subject={bad}", 400)
        self.get("/api/v1/video/title?provider=dramachi&subject=1", 400)
        self.get("/api/v1/video/search?provider=bogus&q=x", 400)
        self.play({"video": {"release_id": "v999999"}}, 404)
        self.play({"video": {"release_id": rel["items"][0]["release_id"], "caption_id": subs[0]["caption_id"]}}, 404)
        self.play({"video": {"release_id": rel["items"][0]["release_id"], "url": "http://x"}}, 400)
        self.play({"video": {"release_id": rel["items"][0]["release_id"]}, "media": {"media_id": 1}}, 400)
        # Sign-in may land on a title page, and on nothing else of that shape.
        for nxt, ok in ((f"#/title?p=moviebox&s={MOVIE}", True), ("#/title?p=fourkhdhub&s=%2Fdune-movie-195%2F", True),
                        ("#/title?p=evil&s=1", False), (f"#/title?p=moviebox&s={MOVIE}&x=//evil.example", False),
                        ("#/title?p=moviebox&s=1#//evil", False)):
            r = self.c.get(f"/launch?t={self.app.sessions.new_launch_token()}&next={quote(nxt, safe='')}")
            self.assertEqual(r.status_code, 303)
            self.assertEqual(r.headers["location"], "/" + nxt if ok else "/", nxt)

    def test_02_dash_movie_play_and_resume(self):
        before = len(self.cdn.requests)
        rel = self.releases()
        dash = rel["items"][0]
        job = self.play({"video": {"release_id": dash["release_id"]}})
        self.assertEqual((job["kind"], job["state"], job["label"]), ("video", "resolving", "Night Harbor"))
        p = self.pipe(job["id"])
        p.wait_pos(8.0, timeout=60)
        j = self.wait_state(job["id"], ("playing",))
        launched = self.events(j, "launched")[0]
        self.assertEqual((launched["dash"], launched["via_sidecar"], launched["start_s"]), (True, True, 0))
        p.quit()
        self.wait_state(job["id"], ("ended",))
        s1 = self.wait_ended(MOVIE_KEY, 1)[-1]
        self.assertEqual((s1["kind"], s1["title"], s1["source_app"], s1["launcher"]),
                         ("movie", "Night Harbor", "moviebox", "moviebox"))
        self.assertGreaterEqual(s1["last_position"], 7.5)
        # The DASH sidecar fetched everything; mpv never contacted the CDN itself.
        dash_hits = [r for r in self.cdn.requests[before:] if r["path"].startswith("dash/")]
        self.assertTrue(any(r["path"].endswith(".m4s") for r in dash_hits), dash_hits[:3])
        self.assertFalse([r for r in dash_hits if "lavf" in r["ua"].lower() or "mpv" in r["ua"].lower()])

        # Resume: the start handed to mpv is the tracker's own resume point.
        with closing(connect(self.env.paths.db)) as c:
            plan = actions.resume_plan(c, self.env.cfg, self.media_id(MOVIE_KEY))
        self.assertGreater(plan.position, 7.0)
        job2 = self.play({"video": {"release_id": dash["release_id"]}})
        p = self.pipe(job2["id"])
        first = p.first_pos(30)
        j2 = self.wait_state(job2["id"], ("playing",))
        self.assertEqual(self.events(j2, "resume")[0]["start_s"], plan.position)
        self.assertEqual(self.events(j2, "launched")[0]["start_s"], int(round(plan.position)))
        self.assertLess(abs(first - plan.position), 1.0, (first, plan.position))
        p.wait_pos(plan.position + 4, timeout=30)
        p.quit()
        rows = self.wait_ended(MOVIE_KEY, 2)
        self.assertEqual(len(rows), 2)
        self.assertLess(abs(rows[1]["start_position"] - plan.position), 1.0)

        # MovieBox-TUI's own store: its Lua tracker wrote the inbox; what the TUI
        # loads at startup shows the same position as the tracker.
        state = mb.inbox_dir(self.env.paths) / f"moviebox_{MOVIE}_0_0.json"
        self.assertTrue(state.exists())
        tui = self.app.video.bridge.call("tui_history")
        item = next(i for i in tui if i["subject_id"] == MOVIE)
        last = rows[1]["last_position"]
        self.assertLess(abs(item["progress_seconds"] - last), 2.0, (item, last))
        self.assertEqual((item["title"], item["stream_filename"]), ("Night Harbor", "Night.Harbor.2021.1080p.DASH"))
        # No stale or duplicate history: importing MovieBox's store adds nothing.
        with closing(connect(self.env.paths.db)) as c:
            rep = mb.import_history(c, self.env.paths, self.env.cfg)
        self.assertEqual(rep["imported"], 0, rep)
        self.assertEqual(len(self.sessions(MOVIE_KEY)), 2)
        with closing(connect(self.env.paths.db)) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM imported_progress").fetchone()[0], 0)

    def test_03_episode_with_subtitle(self):
        before = len(self.cdn.requests)
        rel = self.releases(SHOW, 1, 2)
        rid = rel["items"][0]["release_id"]
        cid = self.get(f"/api/v1/video/captions?release={rid}")["items"][0]["caption_id"]
        job = self.play({"video": {"release_id": rid, "caption_id": cid}})
        p = self.pipe(job["id"])
        p.wait_pos(3.0, timeout=60)
        tracks = p.command("get_property", "track-list") or []
        subs = [t for t in tracks if t.get("type") == "sub"]
        self.assertTrue(subs and subs[0].get("external"), tracks)
        self.assertIn("Lantern Street", subs[0].get("external-filename", ""))     # MovieBox's file name
        j = self.wait_state(job["id"], ("playing",))
        ev = self.events(j, "launched")[0]
        self.assertEqual((ev["subtitle"], ev["subtitle_downloaded"]), (True, True))
        self.assertEqual(j["label"], "Lantern Street S01E02")
        sub_hits = [r for r in self.cdn.requests[before:] if r["path"].startswith("subs/")]
        self.assertEqual(len(sub_hits), 1)                # MovieBox downloaded it once; mpv read the file
        p.wait_pos(4.0, timeout=30)
        p.quit()
        s = self.wait_ended(EP2_KEY, 1)[-1]
        self.assertEqual(s["kind"], "episode")
        series = self.env.one("SELECT m.title, m.kind FROM media m JOIN media e ON e.parent_id = m.id"
                              " WHERE e.identity_key=?", (EP2_KEY,))
        self.assertEqual(tuple(series), ("Lantern Street", "series"))
        subs_dir = self.env.dir / "cache-moviebox" / "subs"
        wait(lambda: not [f for f in subs_dir.glob("*Lantern*")], 15, what="subtitle file removed after playback")

    def test_04_library_route_uses_last_played_release(self):
        mid = self.media_id(MOVIE_KEY)
        detail = self.get(f"/api/v1/media/{mid}")
        self.assertTrue(detail["play"]["web"], detail["play"])
        job = self.play({"media": {"media_id": mid}, "from_start": True})
        p = self.pipe(job["id"])
        first = p.first_pos(30)
        j = self.wait_state(job["id"], ("playing",))
        rel = self.events(j, "release")[0]
        self.assertEqual((rel["filename"], rel["last_played"]), ("Night.Harbor.2021.1080p.DASH", True))
        self.assertLess(first, 1.5)                       # start over
        p.wait_pos(4.0, timeout=30)
        p.quit()
        self.wait_ended(MOVIE_KEY, 3)

    def test_05_bridge_restart_between_list_and_play(self):
        rid = self.releases(SHOW, 1, 1)["items"][0]["release_id"]
        b = self.app.video.bridge
        gen = b.generation
        b.submit("test_crash")
        wait(lambda: b.pid is None, 10, what="bridge crash")
        job = self.play({"video": {"release_id": rid}, "from_start": True})
        p = self.pipe(job["id"])
        p.wait_pos(3.0, timeout=60)
        self.assertEqual(b.generation, gen + 1)
        self.wait_state(job["id"], ("playing",))
        p.quit()
        self.wait_ended(EP1_KEY, 1)

    def test_06_bridge_killed_during_playback(self):
        rid = self.releases(SHOW, 1, 1)["items"][0]["release_id"]
        job = self.play({"video": {"release_id": rid}, "from_start": True})
        p = self.pipe(job["id"])
        p.wait_pos(3.0, timeout=60)
        mpv_pid = self.wait_state(job["id"], ("playing",))["pid"]
        self.app.video.bridge.kill("test")
        wait(lambda: self.app.video.bridge.pid is None, 10, what="bridge gone")
        p.wait_pos(7.0, timeout=30)                       # mpv plays on
        self.assertTrue(pid_alive(mpv_pid))
        p.quit()
        s = self.wait_ended(EP1_KEY, 2)[-1]
        self.assertGreaterEqual(s["last_position"], 6.5)
        self.assertEqual(self.wait_state(job["id"], ("ended",))["message"], "mpv closed")
        self.assertTrue(self.get("/api/v1/video/status")["available"])
        self.get(f"/api/v1/video/title?{self.q()}")       # next request: a new bridge

    def test_07_tracker_daemon_restarted_during_playback(self):
        # Hand ingestion to the real daemon process, then kill it mid-play.
        type(self).ingest.stop.set()
        type(self).ingest.join(10)
        self.assertTrue(daemon.start_detached(self.env.paths))
        rid = self.releases()["items"][1]["release_id"]   # the 720p MP4
        job = self.play({"video": {"release_id": rid}, "from_start": True})
        p = self.pipe(job["id"])
        p.wait_pos(4.0, timeout=60)
        wait(lambda: (lambda r: r and r[0] is not None and r[0] >= 3)(self.env.one(
            "SELECT s.last_position FROM playback_session s JOIN media m ON m.id = s.media_id"
            " WHERE m.identity_key=? AND s.state='active'", (MOVIE_KEY,))), 20, what="daemon ingesting")
        pid = daemon.status(self.env.paths)["pid"]
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, creationflags=NO_WINDOW)
        wait(lambda: not daemon.status(self.env.paths)["running"], 10, what="daemon killed")
        p.wait_pos(9.0, timeout=30)                       # mpv keeps writing its spool meanwhile
        self.assertTrue(daemon.start_detached(self.env.paths))
        wait(lambda: (lambda r: r and r[0] is not None and r[0] >= 8)(self.env.one(
            "SELECT s.last_position FROM playback_session s JOIN media m ON m.id = s.media_id"
            " WHERE m.identity_key=? AND s.state='active'", (MOVIE_KEY,))), 20, what="caught up after restart")
        p.quit()
        rows = self.wait_ended(MOVIE_KEY, 4)
        self.assertEqual(len(rows), 4)
        self.assertGreaterEqual(rows[-1]["last_position"], 9.0)
        daemon.request_stop(self.env.paths, 10)
        type(self).ingest = BackgroundIngest(self.env.paths, self.env.cfg)
        type(self).ingest.start()

    def test_08_website_restarted_during_playback(self):
        rid = self.releases(SHOW, 1, 2)["items"][0]["release_id"]
        job = self.play({"video": {"release_id": rid}, "from_start": True})
        p = self.pipe(job["id"])
        p.wait_pos(3.0, timeout=60)
        mpv_pid = self.wait_state(job["id"], ("playing",))["pid"]
        bridge_pid = self.app.video.bridge.pid
        type(self).close_app()                            # the website stops; the bridge with it
        wait(lambda: not pid_alive(bridge_pid), 10, what="bridge stopped with the website")
        self.assertTrue(pid_alive(mpv_pid))
        type(self).open_app()
        now = self.get("/api/v1/now-playing")
        active = [a for a in now["active"] if a["pid"] == mpv_pid]
        self.assertEqual(len(active), 1, now)
        self.assertIn("Lantern Street", active[0]["label"])
        p.wait_pos(6.0, timeout=30)
        p.quit()
        rows = self.wait_ended(EP2_KEY, 2)
        self.assertEqual(len(rows), 2)
        wait(lambda: not [a for a in self.get("/api/v1/now-playing")["active"] if a["pid"] == mpv_pid], 15,
             what="now playing cleared")

    def test_09_watchlist_for_titles_never_watched(self):
        # Never played: no media row yet; the entry carries the provider's metadata.
        never = "9000000000000000003"
        cat = json.loads(self.catalog.read_text(encoding="utf-8"))
        cat["details"][f"moviebox|{never}"] = dict(cat["details"][f"moviebox|{MOVIE}"], title="Quiet Orbit",
                                                   id={"provider": "moviebox", "value": never})
        self.catalog.write_text(json.dumps(cat), encoding="utf-8")
        self.app.video.bridge.kill("reload the test catalog")
        wait(lambda: self.app.video.bridge.pid is None, 10, what="bridge restart")
        r = post(self.c, "/api/v1/watchlist", {"video": {"provider": "moviebox", "subject": never}, "note": "later"})
        self.assertEqual(r.status_code, 201, r.text)
        again = post(self.c, "/api/v1/watchlist", {"video": {"provider": "moviebox", "subject": never}})
        self.assertEqual((again.status_code, again.json()["existing"]), (200, True))
        r2 = post(self.c, "/api/v1/watchlist", {"video": {"provider": "moviebox", "subject": SHOW}})
        self.assertEqual(r2.status_code, 201, r2.text)
        wl = {w["identity_key"]: w for w in self.get("/api/v1/watchlist")["items"]}
        q = wl[f"moviebox:moviebox:{never}"]
        self.assertEqual((q["label"], q["kind"], q["year"], q["found_in"], q["media_id"], q["note"]),
                         ("Quiet Orbit", "movie", 2021, "moviebox", None, "later"))
        self.assertEqual(q["open"], {"video": {"provider": "moviebox", "subject": never}})
        self.assertNotIn("item", q)
        # A title the tracker knows links at once (the series of the episodes played above).
        show = wl[f"moviebox:moviebox:{SHOW}"]
        self.assertEqual(show["media_id"], self.media_id(f"moviebox:moviebox:{SHOW}"))
        # Validation: only provider ids, never metadata from the page.
        for body in ({"video": {"provider": "moviebox", "subject": "x"}},
                     {"video": {"provider": "moviebox", "subject": never, "title": "Spoofed"}},
                     {"video": {"provider": "evil", "subject": never}},
                     {"anime": {"anilist": "1"}},
                     {"video": {"provider": "moviebox", "subject": never}, "media_id": 1}):
            self.assertEqual(post(self.c, "/api/v1/watchlist", body).status_code, 400, body)

    def test_10_consistency(self):
        per_instance = self.env.all("SELECT instance_id, COUNT(*) n FROM playback_session GROUP BY instance_id HAVING n > 1")
        self.assertEqual(per_instance, [])
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM ingest_error")[0], 0)
        with closing(connect(self.env.paths.db)) as c:
            self.assertEqual(mb.import_history(c, self.env.paths, self.env.cfg)["imported"], 0)
        counts = {k: len(self.sessions(k)) for k in (MOVIE_KEY, EP1_KEY, EP2_KEY)}
        self.assertEqual(counts, {MOVIE_KEY: 4, EP1_KEY: 2, EP2_KEY: 2})

    def test_11_film_pages_from_discover(self):
        """Discover -> MovieBox / 4KHDHub -> film page: the same canonical film (work) History opens, with the
        provider's copy and its own playback reference as one of its sources; ambiguous matches never merge."""
        four, orbit, echo = "/night-harbor-2021/", "9000000000000000003", "9000000000000000013"
        cat = json.loads(self.catalog.read_text(encoding="utf-8"))
        base = cat["details"][f"moviebox|{MOVIE}"]
        cat["details"][f"fourkhdhub|{four}"] = dict(base, id={"provider": "fourkhdhub", "value": four})
        cat["details"][f"moviebox|{orbit}"] = dict(base, title="Quiet Orbit", duration="95m",
                                                    id={"provider": "moviebox", "value": orbit})
        cat["details"][f"moviebox|{echo}"] = dict(base, title="Echo Valley", year="2020",
                                                   id={"provider": "moviebox", "value": echo})
        self.catalog.write_text(json.dumps(cat), encoding="utf-8")
        self.app.video.bridge.kill("reload the test catalog")
        wait(lambda: self.app.video.bridge.pid is None, 10, what="bridge restart")
        # two different films called Echo Valley (2020): a new copy without a runtime fits both
        from watchtracker import identity as ident_mod, works as works_mod
        from watchtracker.db import transaction
        with transaction(self.env.conn):
            e1 = ident_mod.resolve_moviebox(self.env.conn, {"provider": "moviebox", "subject_id": "9000000000000000011",
                                                            "title": "Echo Valley", "release_year": "2020", "stype": 1}, duration=5400)
            e2 = ident_mod.resolve_moviebox(self.env.conn, {"provider": "moviebox", "subject_id": "9000000000000000012",
                                                            "title": "Echo Valley", "release_year": "2020", "stype": 1}, duration=7200)
            works_mod.sync(self.env.conn, [e1, e2])
        echo_works = {self.env.one("SELECT work_id FROM media WHERE id=?", (m,))[0] for m in (e1, e2)}
        self.assertEqual(len(echo_works), 2)

        # MovieBox, a film with history: its title page names the same work as History
        wid = self.env.one("SELECT work_id FROM media WHERE identity_key=?", (MOVIE_KEY,))[0]
        self.assertEqual(self.get(f"/api/v1/video/title?{self.q()}")["work_id"], wid)
        hist = [i for i in self.get("/api/v1/history")["items"] if i["id"] == self.media_id(MOVIE_KEY)]
        self.assertEqual([i["work_id"] for i in hist], [wid])
        r = post(self.c, "/api/v1/video/register", {"provider": "moviebox", "subject": MOVIE}).json()
        self.assertEqual((r["media_id"], r["work_id"], r["created"]), (self.media_id(MOVIE_KEY), wid, False))

        # 4KHDHub, never opened before: no work yet; registering links it to the same film (title + year)
        q4 = f"provider=fourkhdhub&subject={quote(four, safe='')}"
        self.assertIsNone(self.get(f"/api/v1/video/title?{q4}")["work_id"])
        a = post(self.c, "/api/v1/video/register", {"provider": "fourkhdhub", "subject": four}).json()
        b = post(self.c, "/api/v1/video/register", {"provider": "fourkhdhub", "subject": four}).json()
        self.assertEqual((a["work_id"], a["created"], b["created"], b["media_id"]), (wid, True, False, a["media_id"]))
        self.assertEqual(self.get(f"/api/v1/video/title?{q4}")["work_id"], wid)
        page = self.get(f"/api/v1/works/{wid}")
        src = {s["id"]: s for s in page["sources"]}
        self.assertIn(self.media_id(MOVIE_KEY), src)
        self.assertEqual(src[a["media_id"]]["show"]["video"], {"provider": "fourkhdhub", "subject": four})
        self.assertEqual(src[self.media_id(MOVIE_KEY)]["show"]["video"], {"provider": "moviebox", "subject": MOVIE})
        self.assertEqual(page["state"]["lead"], self.media_id(MOVIE_KEY))   # the copy that was watched still leads
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM work WHERE title='Night Harbor'")[0], 1)   # no duplicate

        # MovieBox, never played and no other copy: a film of its own, with the catalog's runtime
        o = post(self.c, "/api/v1/video/register", {"provider": "moviebox", "subject": orbit}).json()
        self.assertTrue(o["created"])
        self.assertNotEqual(o["work_id"], wid)
        self.assertEqual(self.env.one("SELECT duration FROM media WHERE id=?", (o["media_id"],))[0], 5700)
        self.assertEqual(self.get(f"/api/v1/works/{o['work_id']}")["state"]["status"], "unwatched")
        self.assertIsNone(self.get(f"/api/v1/video/title?provider=moviebox&subject={orbit}")["tracker"].get("movie"))
        # opening pages is not watching: History and Continue Watching are unchanged
        listed = {i["id"] for i in self.get("/api/v1/history")["items"]} | {i["id"] for i in self.get("/api/v1/continue")["items"]}
        self.assertFalse(listed & {a["media_id"], o["media_id"]})

        # ambiguous: fits both Echo Valley films -> its own work, flagged, nothing merged
        e = post(self.c, "/api/v1/video/register", {"provider": "moviebox", "subject": echo}).json()
        self.assertNotIn(e["work_id"], echo_works)
        self.assertEqual({self.env.one("SELECT work_id FROM media WHERE id=?", (m,))[0] for m in (e1, e2)}, echo_works)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM pending_reconciliation WHERE kind='ambiguous-work'"
                                      " AND media_id=?", (e["media_id"],))[0], 1)

        # series keep their own pages; validation
        self.assertIsNone(self.get(f"/api/v1/video/title?{self.q(SHOW)}")["work_id"])
        r = post(self.c, "/api/v1/video/register", {"provider": "moviebox", "subject": SHOW})
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "not_a_film"))
        for body in ({"provider": "evil", "subject": MOVIE}, {"provider": "moviebox", "subject": "x"},
                     {"provider": "fourkhdhub", "subject": "https://evil.example/x"}, {"provider": "moviebox"},
                     {"provider": "moviebox", "subject": MOVIE, "title": "Spoofed"}):
            self.assertEqual(post(self.c, "/api/v1/video/register", body).status_code, 400, body)

    def test_12_hdhub4u_catalog(self):
        """HDHub4u (4KHDHub's sister site) through the same bridge: search, title page and releases with their
        size and codec; its copy of a film watched on MovieBox is the same work and resumes where MovieBox left off."""
        hd = "/night-harbor-2021-hindi-webrip-full-movie/"
        hub = "https://hubcloud.example/drive/"
        cat = json.loads(self.catalog.read_text(encoding="utf-8"))
        cat["search"].append({"id": {"provider": "hdhub4u", "value": hd}, "title": "Night Harbor", "media_type": "movie",
                              "year": "2021", "poster_url": None, "season_count": None})
        cat["details"][f"hdhub4u|{hd}"] = dict(cat["details"][f"moviebox|{MOVIE}"], audios="Hindi",
                                               id={"provider": "hdhub4u", "value": hd})
        rel = lambda label, quality, size, codec: {  # noqa: E731
            "provider": "hdhub4u", "filename": f"Night Harbor – {label}", "quality": quality, "codec": codec,
            "language": "Hindi", "size_bytes": size, "season": None, "episode": None, "resource_id": None,
            "mirrors": [{"label": label, "resolver_url": hub + label.split()[0], "headers": [], "direct_file": False}]}
        cat["releases"][f"hdhub4u|{hd}|0|0"] = [rel("4K [2160p SDR WEB-DL – 17.4GB]", "2160p", 18_683_085_619, None),
                                                rel("1080p WEB-DL [6.2GB]", "1080p", 6_657_199_308, None),
                                                rel("1080p x264 [3GB]", "1080p", 3_221_225_472, "H.264")]
        self.catalog.write_text(json.dumps(cat), encoding="utf-8")
        self.app.video.bridge.kill("reload the test catalog")
        wait(lambda: self.app.video.bridge.pid is None, 10, what="bridge restart")

        self.assertIn("hdhub4u", self.get("/api/v1/video/status")["providers"])
        hits = self.get("/api/v1/video/search?provider=hdhub4u&q=night")["items"]
        self.assertEqual([(h["provider"], h["subject"], h["year"]) for h in hits], [("hdhub4u", hd, "2021")])
        q = f"provider=hdhub4u&subject={quote(hd, safe='')}"
        t = self.get(f"/api/v1/video/title?{q}")
        self.assertEqual((t["title"], t["series"], t["identity"]), ("Night Harbor", False, f"moviebox:hdhub4u:{hd}"))
        # Watched on MovieBox before (test_02): this copy shows that progress before it is ever played here.
        mb_resume = self.app._video_resume(MOVIE_KEY)
        self.assertGreater(mb_resume, 7.0)
        self.assertEqual(t["tracker"]["movie"]["elsewhere"], "moviebox")
        r = self.get(f"/api/v1/video/releases?{q}&season=0&episode=0")
        self.assertEqual([(x["quality"], x["size_bytes"], x["codec"], x["language"]) for x in r["items"]],
                         [("2160p", 18_683_085_619, None, "Hindi"), ("1080p", 6_657_199_308, None, "Hindi"),
                          ("1080p", 3_221_225_472, "H.264", "Hindi")])
        self.assertEqual(r["identity"], f"moviebox:hdhub4u:{hd}")
        self.assertNotIn("/drive/", json.dumps(r))                  # resolver links never reach the page
        # The same film: registering joins the MovieBox copy's work, and playback would start at its resume point.
        reg = post(self.c, "/api/v1/video/register", {"provider": "hdhub4u", "subject": hd}).json()
        wid = self.env.one("SELECT work_id FROM media WHERE identity_key=?", (MOVIE_KEY,))[0]
        self.assertEqual((reg["work_id"], reg["created"]), (wid, True))
        self.assertEqual(self.env.one("SELECT identity_key FROM media WHERE id=?", (reg["media_id"],))[0],
                         f"moviebox:hdhub4u:{hd}")
        self.assertEqual(self.app._video_resume(f"moviebox:hdhub4u:{hd}"), mb_resume)
        # Hostile ids, and sign-in may land on an HDHub4u title page.
        for bad in ("https://evil.example/x", "//evil.example/x", "/a/../../etc", "/x?y=1", "9000000000000000001"):
            self.get(f"/api/v1/video/title?provider=hdhub4u&subject={quote(bad, safe='')}", 400)
        nxt = f"#/title?p=hdhub4u&s={quote(hd, safe='')}"
        r = self.c.get(f"/launch?t={self.app.sessions.new_launch_token()}&next={quote(nxt, safe='')}")
        self.assertEqual(r.headers["location"], "/" + nxt)

    def test_13_search_all_providers(self):
        """One search asks every provider and lists each film / show once with all its copies; a copy found
        there and never played resumes where another provider's copy left off."""
        md, m4 = "/film/night-harbor-2021/", "/series/lantern-street/"
        cat = json.loads(self.catalog.read_text(encoding="utf-8"))
        item = lambda p, s, title, kind, year, seasons=None: {  # noqa: E731
            "id": {"provider": p, "value": s}, "title": title, "media_type": kind, "year": year,
            "poster_url": None, "season_count": seasons}
        cat["search"] += [item("moviesdrive", md, "Night Harbor", "movie", "2021"),
                          item("movies4u", m4, "Lantern Street", "series", None, 1),
                          item("dudefilms", "/film/night-harbor-1990/", "Night Harbor", "movie", "1990")]
        cat["details"][f"moviesdrive|{md}"] = dict(cat["details"][f"moviebox|{MOVIE}"], id={"provider": "moviesdrive", "value": md})
        self.catalog.write_text(json.dumps(cat), encoding="utf-8")
        self.app.video.bridge.kill("reload the test catalog")
        wait(lambda: self.app.video.bridge.pid is None, 10, what="bridge restart")

        res = self.get("/api/v1/video/search?provider=all&q=night")
        self.assertEqual(set(res["sources"]), {"moviebox", "fourkhdhub", "hdhub4u", "moviesdrive", "movies4u", "dudefilms", "kmmovies", "vegamovies", "rogmovies", "zinkmovies", "cinevood"})
        self.assertEqual({k: v for k, v in res["sources"].items() if v != "ok"}, {})
        films = [g for g in res["items"] if g["title"] == "Night Harbor"]
        # The 2021 film once, with its MovieBox, HDHub4u and MoviesDrive copies; a 1990 film of that name apart.
        self.assertEqual(len(films), 2)
        night = next(g for g in films if g["year"] == "2021")
        self.assertEqual([(c["provider"], c["subject"]) for c in night["copies"]],
                         [("moviebox", MOVIE), ("hdhub4u", "/night-harbor-2021-hindi-webrip-full-movie/"), ("moviesdrive", md)])
        self.assertEqual((night["provider"], night["subject"], night["sources"]),
                         ("moviebox", MOVIE, ["moviebox", "hdhub4u", "moviesdrive"]))   # MovieBox leads (richest metadata)
        self.assertEqual(next(g for g in films if g["year"] == "1990")["sources"], ["dudefilms"])
        shows = self.get("/api/v1/video/search?provider=all&q=lantern")["items"]
        lantern = next(g for g in shows if g["title"] == "Lantern Street")
        self.assertEqual((lantern["type"], lantern["sources"]), ("series", ["moviebox", "movies4u"]))

        # The title page's copies: the whole group, from any of its copies.
        cp = self.get(f"/api/v1/video/copies?provider=moviesdrive&subject={quote(md, safe='')}")["items"]
        self.assertEqual([c["provider"] for c in cp], ["moviebox", "hdhub4u", "moviesdrive"])
        # Never played on MoviesDrive: it starts where MovieBox's copy of the film left off.
        mb_resume = self.app._video_resume(MOVIE_KEY)
        self.assertGreater(mb_resume, 7.0)
        self.assertEqual(self.app._video_resume(f"moviebox:moviesdrive:{md}", self.app.video._meta[("moviesdrive", md)]),
                         mb_resume)
        # A copy no search-all has listed: its title is searched for; not found there, it is its own only copy.
        lone = self.get(f"/api/v1/video/copies?provider=fourkhdhub&subject={quote('/night-harbor-2021/', safe='')}")["items"]
        self.assertEqual([(c["provider"], c["subject"]) for c in lone], [("fourkhdhub", "/night-harbor-2021/")])
        self.get("/api/v1/video/search?provider=everything&q=night", 400)
        self.get("/api/v1/video/copies?provider=moviesdrive&subject=https%3A%2F%2Fevil.example%2Fx", 400)

    def test_14_search_all_series_as_moviebox_lists_them(self):
        """MovieBox's search names a show "Stranger Things S1-S5", lists its dubs apart (with the dub's
        own year), and may list another show of that name: the show is one entry, led by its original."""
        dub, other, fk = "9000000000000000003", "9000000000000000004", "/lantern-street-series-77/"
        cat = json.loads(self.catalog.read_text(encoding="utf-8"))
        item = lambda p, s, title, year: {"id": {"provider": p, "value": s}, "title": title,  # noqa: E731
                                          "media_type": "series", "year": year, "poster_url": None, "season_count": None}
        # The dub ranks first, as on MovieBox; SHOW is also listed once per season.
        cat["search"] = [item("moviebox", dub, "Lantern Street [Hindi] S1-S2", "2024"),
                         item("moviebox", other, "Lantern Street S1-S3", "2003"),
                         *[i for i in cat["search"] if "Lantern" not in i["title"]],
                         item("moviebox", SHOW, "Lantern Street S1-S2", "2019"),
                         item("moviebox", SHOW, "Lantern Street S1-S2", "2020"),
                         item("fourkhdhub", fk, "Lantern Street", "2020")]
        self.catalog.write_text(json.dumps(cat), encoding="utf-8")
        self.app.video.bridge.kill("reload the test catalog")
        wait(lambda: self.app.video.bridge.pid is None, 10, what="bridge restart")
        self.app.video._searches.clear()      # the catalog changed under an earlier cached search

        shows = [g for g in self.get("/api/v1/video/search?provider=all&q=lantern")["items"] if g["type"] == "series"]
        self.assertEqual([(g["subject"], g["year"]) for g in shows], [(SHOW, "2019"), (other, "2003")])
        self.assertEqual(shows[0]["sources"], ["moviebox", "fourkhdhub"])
        self.assertEqual([(c["provider"], c["subject"]) for c in shows[0]["copies"]],
                         [("moviebox", SHOW), ("moviebox", dub), ("fourkhdhub", fk)])


@unittest.skipUnless(BRIDGE.exists() and (ROOT / "build" / "moviebox" / "moviebox-tui.exe").exists(),
                     "MovieBox-TUI or the bridge is not built")
class MovieBoxTuiAtTheSameTime(unittest.TestCase):
    """The real MovieBox-TUI open on the same data while the website plays."""

    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-video-tui")
        cls.envpatch = mock.patch.dict(os.environ, cls.env.env())
        cls.envpatch.start()
        cls.cdn = FakeCdn(MEDIA / "cdn")
        cls.catalog = write_catalog(cls.env.dir / "catalog.json", cls.cdn)
        cls.ingest = BackgroundIngest(cls.env.paths, cls.env.cfg)
        cls.ingest.start()

    @classmethod
    def tearDownClass(cls):
        cls.ingest.stop.set()
        cls.ingest.join(10)
        cls.cdn.close()
        cls.envpatch.stop()
        cls.env.close()

    def start_tui(self):
        mb.seed_config(self.env.paths)
        e = mb.child_env(self.env.paths)
        e["MOVIEBOX_CACHE_DIR"] = str(self.env.dir / "cache-moviebox")
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0                                # SW_HIDE: a real console, not shown
        return subprocess.Popen([str(ROOT / "build" / "moviebox" / "moviebox-tui.exe")], env=e, cwd=str(ROOT),
                                creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=si)

    def test_website_and_tui_together(self):
        tui = self.start_tui()
        try:
            time.sleep(3)
            self.assertIsNone(tui.poll(), "MovieBox-TUI exited at startup")
            self.assertTrue(mb.is_running())
            app = WebApp(self.env.paths, self.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                         video_bridge_env=bridge_env(self.env, self.catalog), anilist_transport=offline_anilist,
                         web_cache=self.env.dir / "cache-web", **OFFLINE_METADATA)
            with TestClient(app.asgi, base_url=BASE, follow_redirects=False) as c:
                assert c.get(f"/launch?t={app.sessions.new_launch_token()}").status_code == 303
                rel = c.get(f"/api/v1/video/releases?provider=moviebox&subject={SHOW}&season=1&episode=1").json()
                r = post(c, "/api/v1/play", {"video": {"release_id": rel["items"][0]["release_id"]}})
                self.assertEqual(r.status_code, 202, r.text)
                jid = r.json()["id"]
                p = Pipe(rf"\\.\pipe\watchweb-test-{jid}", timeout=30)
                p.wait_pos(6.0, timeout=60)
                self.assertIsNone(tui.poll(), "MovieBox-TUI died while the website played")
                p.quit()
                rows = wait(lambda: (lambda rs: rs if rs and rs[-1]["state"] == "ended" else None)(self.env.all(
                    "SELECT s.* FROM playback_session s JOIN media m ON m.id = s.media_id WHERE m.identity_key=?",
                    (EP1_KEY,))), 30, what="session ended")
                self.assertEqual(len(rows), 1)
                last = rows[0]["last_position"]
                self.assertIsNone(tui.poll())
                # MovieBox's own tracker left the progress in its inbox for the TUI.
                state = json.loads((mb.inbox_dir(self.env.paths) / f"moviebox_{SHOW}_1_1.json").read_text(encoding="utf-8"))
                self.assertLess(abs(state["progress_seconds"] - last), 2.0, (state, last))
        finally:
            tui.kill()
            tui.wait(10)
        # MovieBox-TUI started again on the same data loads the same entry (its own history.json).
        tui2 = self.start_tui()
        try:
            wait(lambda: not (mb.inbox_dir(self.env.paths) / f"moviebox_{SHOW}_1_1.json").exists(), 20,
                 what="MovieBox-TUI applied its inbox at startup")
            time.sleep(1)
        finally:
            tui2.kill()
            tui2.wait(10)
        hist = json.loads(mb.history_path(self.env.paths).read_text(encoding="utf-8"))["recent"]
        item = next(i for i in hist if i["subject_id"] == SHOW and i["episode"] == 1)
        self.assertLess(abs(item["progress_seconds"] - last), 2.0)
        with closing(connect(self.env.paths.db)) as cc:
            self.assertEqual(mb.import_history(cc, self.env.paths, self.env.cfg)["imported"], 0)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM playback_session")[0], 1)


if __name__ == "__main__":
    unittest.main()
