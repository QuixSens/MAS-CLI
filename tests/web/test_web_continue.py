"""Continue Watching, the viewer's quality, switching films and stopping players - through the website with the real
MovieBox bridge (fake catalog) and the real bundled mpv (headless); the ingester runs like the daemon.

  1 a picked release is resumed at its position by Continue Watching, also after a website restart, a re-listed catalog
    (reordered, more releases) and when it is no longer offered (closest one, the pick is kept and comes back)
  2 a release that will not open: the next one of that quality, then a lower one; never a failed Continue; the pick stays
  3 the next episode follows the show's quality
  4 starting another film ends the first one (its place is saved); a frozen player neither blocks that nor the page's Stop
  5 a newer request replaces one that is still resolving; no player is left behind
"""

from __future__ import annotations

import json
import os
import unittest
from contextlib import closing
from unittest import mock

from tests.helpers import MEDIA, TrackerEnv
from tests.integration.test_player_ctl import suspend
from tests.web import test_web_video as base
from tests.web.common import post
from tests.web.test_web_anime import wait
from tests.web.test_web_playback import BackgroundIngest
from tests.web.video_fakes import MOVIE, SHOW, FakeCdn, _release, write_catalog
from watchtracker.db import connect
from watchtracker.winproc import pid_alive
from watchweb import moviebox as mb

FILM = base.MOVIE_KEY


class Similarity(unittest.TestCase):
    W = {"provider": "fourkhdhub", "filename": "F.2026.2160p.HDR10.WEB-DL.x265.mkv", "resolution": 2160, "tier": "WEB-DL",
         "codec": "x265", "size_bytes": 19_000_000_000}

    def r(self, name, res, **kw):
        return {"filename": name, "resolution": res, "tier": "WEB-DL", "rank": [1], **kw}

    def test_the_file_itself_then_its_kind_never_another_resolution(self):
        same = self.r(self.W["filename"], 2160)
        hdr = self.r("F.2026.2160p.DV.WEB-DL.mkv", 2160, size_bytes=18_000_000_000)
        sdr = self.r("F.2026.2160p.WEB-DL.mkv", 2160, size_bytes=9_000_000_000)
        low = self.r("F.2026.1080p.WEB-DL.mkv", 1080)
        pick = lambda *c: (mb.closest_release([("movies4u", x) for x in c], self.W) or (0, {}))[1].get("filename")  # noqa: E731
        self.assertEqual(mb.closest_release([("movies4u", hdr), ("fourkhdhub", same)], self.W)[1], same)
        self.assertEqual(pick(low, sdr, hdr), hdr["filename"])
        self.assertIsNone(pick(low))
        self.assertIsNone(pick({**hdr, "down": True}, {**sdr, "theatre": True}))

    def test_cropped_frames_count_as_their_class(self):
        self.assertEqual([mb._bucket(x) for x in (1080, 1072, 800, 720, 534, 0, None)], [1080, 1080, 720, 720, 480, 0, 0])
        self.assertEqual((mb.resolution_of("X.4K.mkv"), mb.resolution_of("X.720p.mkv"), mb.resolution_of("X")), (2160, 720, None))


@unittest.skipUnless(base.BRIDGE.exists(), "the MovieBox bridge is not built (scripts\\Build-MovieBoxBridge.ps1)")
class Continue(unittest.TestCase):
    for _n in ("get", "q", "releases", "play", "job", "wait_state", "pipe", "sessions", "wait_ended", "media_id", "events"):
        locals()[_n] = getattr(base.WebVideo, _n)
    open_app, close_app = classmethod(base.WebVideo.open_app.__func__), classmethod(base.WebVideo.close_app.__func__)

    def setUp(self):
        cls = type(self)
        cls.env = TrackerEnv("web-continue")
        cls.envpatch = mock.patch.dict(os.environ, cls.env.env(WATCHTRACKER_DATA_DIR=cls.env.paths.data))
        cls.envpatch.start()
        cls.cdn = FakeCdn(MEDIA / "cdn")
        cls.catalog = write_catalog(cls.env.dir / "catalog.json", cls.cdn)
        cls.ingest = BackgroundIngest(cls.env.paths, cls.env.cfg)
        cls.ingest.start()
        cls.open_app()

    def tearDown(self):
        cls = type(self)
        cls.close_app()
        cls.ingest.stop.set()
        cls.ingest.join(10)
        cls.cdn.close()
        cls.envpatch.stop()
        cls.env.close()

    def film_releases(self, *rels, key=f"moviebox|{MOVIE}|0|0"):
        """Change what the source lists (the bridge re-reads its catalog when it restarts)."""
        cat = json.loads(self.catalog.read_text("utf-8"))
        cat["releases"][key] = list(rels)
        self.catalog.write_text(json.dumps(cat), "utf-8")
        b = self.app.video.bridge
        if b.pid is not None:
            b.submit("test_crash")
            wait(lambda: b.pid is None, 10, what="bridge restart")

    def rel(self, name, q, file="night-720.mp4", size=700_000_000):
        return _release(name, q, f"{self.cdn.base}/files/{file}", size=size)

    def watch(self, body, upto=7.0):
        """Play, watch a little, close like a viewer. (job, first position, release events)."""
        job = self.play(body)
        self.wait_state(job["id"], ("playing",))               # not a first player that could not open its release
        p = self.pipe(job["id"])
        first = self.wait_state(job["id"], ("playing",))["start"] or p.first_pos(30)
        self.assertLess(p.first_pos(30) - first, 6)
        p.wait_pos(max(upto, first + 1.5), timeout=60)
        j = self.wait_state(job["id"], ("playing",))
        p.quit()
        self.wait_state(job["id"], ("ended",))
        return j, first

    def choice(self):
        with closing(connect(self.env.paths.db)) as c:
            r = c.execute("SELECT filename, basis FROM release_choice WHERE identity_key=?", (FILM,)).fetchone()
            return tuple(r) if r else None

    def cont(self, **kw):
        j, first = self.watch({"media": {"media_id": self.media_id(FILM)}}, **kw)
        played = [e for e in j["events"] if e["kind"] == "release"][-1]["filename"]
        return played, first, j

    def test_1_the_pick_is_kept(self):
        pick = next(r for r in self.releases()["items"] if r["quality"] == "720p")       # not the suggested 1080p
        self.watch({"video": {"release_id": pick["release_id"]}}, upto=8.0)
        self.wait_ended(FILM, 1)
        self.assertEqual(self.choice(), ("Night.Harbor.2021.720p.mp4", "chosen"))
        played, first, _ = self.cont()
        self.assertEqual(played, "Night.Harbor.2021.720p.mp4")
        self.assertGreater(first, 6.5)                                                   # and where it was left
        rel = self.releases()                                                            # the title page agrees
        self.assertEqual([r["filename"] for r in rel["items"] if r["last_played"]], ["Night.Harbor.2021.720p.mp4"])
        # A restart of the website, and the source lists other things first.
        type(self).close_app()
        type(self).open_app()
        mine = self.rel("Night.Harbor.2021.720p.mp4", "720p")
        self.film_releases(self.rel("Night.Harbor.2021.1080p.BluRay.mkv", "1080p", size=9_000_000_000),
                           self.rel("Night.Harbor.2021.720p.HDTV.mkv", "720p"), mine)
        played, first, _ = self.cont()
        self.assertEqual(played, "Night.Harbor.2021.720p.mp4")
        self.assertGreater(first, 6.5)
        # It is gone: the same quality from what there is; it comes back: it is played again.
        self.film_releases(self.rel("Night.Harbor.2021.1080p.BluRay.mkv", "1080p", size=9_000_000_000),
                           self.rel("Night.Harbor.2021.720p.HDTV.mkv", "720p"))
        played, _, j = self.cont()
        self.assertEqual(played, "Night.Harbor.2021.720p.HDTV.mkv")
        self.assertTrue(any("not offered now" in (e.get("message") or "") for e in j["events"]))
        self.assertEqual(self.choice(), ("Night.Harbor.2021.720p.mp4", "chosen"))
        self.film_releases(self.rel("Night.Harbor.2021.720p.HDTV.mkv", "720p"), mine)
        self.assertEqual(self.cont()[0], "Night.Harbor.2021.720p.mp4")
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM media WHERE kind='movie'")[0], 1)      # one record throughout
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM ingest_error")[0], 0)

    def test_2_a_release_that_will_not_open(self):
        dead, live = self.rel("Night.Harbor.2021.2160p.WEB.mkv", "2160p", size=19_000_000_000), None
        self.film_releases(dead)
        rid = self.releases()["items"][0]["release_id"]
        self.watch({"video": {"release_id": rid}}, upto=8.0)
        self.wait_ended(FILM, 1)
        gone = "missing.mp4"                                        # the CDN answers 404 for it
        dead = self.rel("Night.Harbor.2021.2160p.WEB.mkv", "2160p", file=gone, size=19_000_000_000)
        twin = self.rel("Night.Harbor.2021.2160p.AMZN.mkv", "2160p", size=11_000_000_000)
        low = self.rel("Night.Harbor.2021.1080p.WEB.mkv", "1080p")
        self.film_releases(low, dead, twin)
        played, first, j = self.cont()
        self.assertEqual(played, "Night.Harbor.2021.2160p.AMZN.mkv")           # the same quality first
        self.assertGreater(first, 6.5)
        self.assertEqual(self.choice(), ("Night.Harbor.2021.2160p.WEB.mkv", "chosen"))
        self.film_releases(low, dead, self.rel("Night.Harbor.2021.2160p.AMZN2.mkv", "2160p", file=gone))
        self.app.video._down.clear()
        played, first, j = self.cont()
        self.assertEqual(played, "Night.Harbor.2021.1080p.WEB.mkv")            # rather lower than not at all
        self.assertGreater(first, 6.5)
        self.assertTrue(any("lower quality" in (e.get("message") or "") for e in j["events"]), j["events"])
        self.assertEqual(self.choice(), ("Night.Harbor.2021.2160p.WEB.mkv", "chosen"))
        # Nothing opens: a clear failure, and nothing left running.
        self.film_releases(dead)
        self.app.video._down.clear()
        job = self.play({"media": {"media_id": self.media_id(FILM)}})
        j = self.wait_state(job["id"], ("failed",))
        self.assertIn("no other release", j["message"])
        self.assertEqual(self.app.jobs.active(), [])

    def test_3_the_next_episode_follows(self):
        k = f"moviebox|{SHOW}|1|"
        for n in (1, 2):
            self.film_releases(self.rel(f"L.S01E0{n}.1080p.mp4", "1080p", file=f"lantern-s1e{n}.mp4", size=2_000_000_000),
                               self.rel(f"L.S01E0{n}.720p.mp4", "720p", file=f"lantern-s1e{n}.mp4"), key=k + str(n))
        pick = next(r for r in self.releases(SHOW, 1, 1)["items"] if r["quality"] == "720p")
        self.watch({"video": {"release_id": pick["release_id"]}}, upto=4.0)
        two = self.releases(SHOW, 1, 2)
        sug = next(r for r in two["items"] if r["release_id"] == two["suggested"])
        self.assertEqual((sug["quality"], sug["last_played"], sug["match"] > 0), ("720p", False, True))

    def test_4_switching_and_frozen_players(self):
        rid = next(r for r in self.releases()["items"] if r["quality"] == "720p")["release_id"]
        a = self.play({"video": {"release_id": rid}})
        self.pipe(a["id"]).wait_pos(6.5, timeout=60)
        pid_a = self.wait_state(a["id"], ("playing",))["pid"]
        b = self.play({"video": {"release_id": self.releases(SHOW, 1, 1)["items"][0]["release_id"]}})
        pb = self.pipe(b["id"])
        pb.wait_pos(2.0, timeout=60)
        wait(lambda: not pid_alive(pid_a), 15, what="the first player to end")
        self.wait_state(a["id"], ("ended",))
        s = wait(lambda: (lambda r: r if r and r[-1]["state"] != "active" else None)(self.sessions(FILM)), 15, what="session A")
        self.assertGreater(s[-1]["last_position"], 5)
        pid_b = self.wait_state(b["id"], ("playing",))["pid"]
        # The page's Stop ends a player that has frozen.
        suspend(pid_b)
        live = wait(lambda: [n for n in self.get("/api/v1/now-playing")["active"] if n["pid"] == pid_b], 10, what="now playing")
        r = post(self.c, f"/api/v1/players/{live[0]['id']}/stop", {})
        self.assertEqual((r.status_code, r.json()["how"]), (200, "terminated"), r.text)
        self.assertFalse(pid_alive(pid_b))
        self.wait_state(b["id"], ("ended",))
        # ... and the next film opens as if nothing had happened.
        _, first = self.watch({"media": {"media_id": self.media_id(FILM)}}, upto=1)
        self.assertGreater(first, 5)

    def test_5_the_newest_request_wins(self):
        rid = next(r for r in self.releases()["items"] if r["quality"] == "720p")["release_id"]
        ep = self.releases(SHOW, 1, 1)["items"][0]["release_id"]
        jobs = [self.play({"video": {"release_id": x}}) for x in (rid, ep, rid)]
        p = self.pipe(jobs[-1]["id"])
        p.wait_pos(2.0, timeout=60)
        last = self.wait_state(jobs[-1]["id"], ("playing",))
        for j in jobs[:-1]:
            self.wait_state(j["id"], ("cancelled", "ended"))
        with closing(connect(self.env.paths.db)) as c:
            pids = [r[0] for r in c.execute("SELECT pid FROM player_instance WHERE pid IS NOT NULL")]
        wait(lambda: [x for x in pids if pid_alive(x)] == [last["pid"]], 15, what="one player left")
        # Stop from the job: an ordinary end.
        r = post(self.c, f"/api/v1/jobs/{last['id']}/stop", {})
        self.assertEqual(r.status_code, 200, r.text)
        self.wait_state(last["id"], ("ended",))


if __name__ == "__main__":
    unittest.main()
