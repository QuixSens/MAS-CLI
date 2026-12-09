"""Phase 2: anime through anime-sh inside the website, end to end and offline.

anime-sh's real Container, PlaybackService, ProviderManager, liveness probe,
de-obfuscating proxy and MpvPlayer run against local obfuscated HLS episodes
(tests.web.anime_fakes); the bundled mpv plays them headless and the real
ingester records them, as the daemon would.

Checked:
  * discovery, search, details, sources, episode list
  * the proxy: mpv only ever talks to it; it strips the PNG decoy
  * intro skip (a real seek, excluded from coverage), auto-next to episode 2
  * identity anilist:<id>:e<n>, one session per episode played, completions
  * scoped resume write-back: only the episode played; anime-sh then starts
    where the tracker says, and so does mpv; "start over" starts at 0
  * stop, the library's media route into anime-sh, two jobs at once
  * no duplicate sessions, nothing re-imported from anime-sh's own store
"""

import json
import os
import sqlite3
import subprocess
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from unittest import mock

from starlette.testclient import TestClient

from tests.helpers import TrackerEnv
from tests.web.anime_fakes import INTRO, ObfuscatedHls, anilist_transport, container_factory
from tests.web.common import BASE, GOOD, OFFLINE_METADATA, PORT, offline_anilist, post
from tests.web.test_web_playback import BackgroundIngest
from watchtracker.adapters import anime_sh as anime_adapter
from watchweb.app import WebApp

SHOWS = {9001: "Alpha Test Show", 9002: "Beta Test Show"}


def mpv_alive(pid) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return "mpv" in out.lower()


def wait(fn, timeout=90, every=0.25, what="condition"):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = fn()
        if v:
            return v
        time.sleep(every)
    raise AssertionError(f"timed out waiting for {what}")


class AnimeEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-anime")
        cls.envpatch = mock.patch.dict(os.environ, cls.env.env())     # mpv: scratch spool, headless
        cls.envpatch.start()
        cls.hls = ObfuscatedHls(cls.env.dir / "hls", list(SHOWS))
        cls.ingest = BackgroundIngest(cls.env.paths, cls.env.cfg)
        cls.ingest.start()
        cls.app = WebApp(cls.env.paths, cls.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                         anime_container_factory=container_factory(cls.hls, SHOWS),
                         anilist_transport=anilist_transport(SHOWS),
                         web_cache=cls.env.dir / "cache-web", **OFFLINE_METADATA)
        cls.c = TestClient(cls.app.asgi, base_url=BASE, follow_redirects=False)
        cls.c.__enter__()                                  # one event loop for the whole class (lifespan on)
        assert cls.c.get(f"/launch?t={cls.app.sessions.new_launch_token()}").status_code == 303

    @classmethod
    def tearDownClass(cls):
        cls.c.__exit__(None, None, None)                   # lifespan: anime-sh closes its proxy and clients
        cls.ingest.stop.set()
        cls.ingest.join(10)
        cls.hls.close()
        cls.envpatch.stop()
        cls.env.close()

    # ------------------------------------------------------------ helpers
    def get(self, path):
        r = self.c.get(path)
        self.assertEqual(r.status_code, 200, f"{path}: {r.text}")
        return r.json()

    def play(self, target, from_start=False):
        r = post(self.c, "/api/v1/play", {"anime": target, "from_start": from_start})
        self.assertEqual(r.status_code, 202, r.text)
        return r.json()

    def job(self, jid):
        return self.get(f"/api/v1/jobs/{jid}")

    def wait_state(self, jid, states, timeout=90):
        return wait(lambda: (lambda j: j if j["state"] in states else None)(self.job(jid)), timeout,
                    what=f"job {jid} in {states}")

    def kinds(self, job):
        return [e["kind"] for e in job["events"]]

    def sessions(self, key_like):
        return self.env.all("SELECT s.*, m.identity_key FROM playback_session s JOIN media m ON m.id = s.media_id"
                            " WHERE m.identity_key LIKE ? ORDER BY s.started_at", (key_like,))

    def anime_db(self):
        conn = sqlite3.connect(anime_adapter.app_db_path(self.env.paths), timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return closing(conn)

    def wait_ingested(self):
        """Until the ingester has the end of every player's session (mpv closing does not wait for it)."""
        wait(lambda: self.env.one("SELECT COUNT(*) FROM playback_session WHERE state='active'")[0] == 0
             and not list(self.env.paths.spool.glob("*.jsonl")), 30, what="the ingester to catch up")

    def stop_when_tracked_past(self, jid, key, seconds):
        wait(lambda: (lambda r: r and r[0] is not None and r[0] >= seconds)(self.env.one(
            "SELECT s.last_position FROM playback_session s JOIN media m ON m.id = s.media_id"
            " WHERE m.identity_key=? AND s.state='active'", (key,))), 60, what=f"{key} past {seconds}s")
        r = post(self.c, f"/api/v1/jobs/{jid}/stop", {})
        self.assertEqual(r.status_code, 200, r.text)
        return self.wait_state(jid, ("ended", "failed", "cancelled"))

    # ------------------------------------------------------------ tests (run in order)
    def test_99_stopping_the_site_closes_anime_and_keeps_its_progress(self):
        # Last: this closes the anime service. Stop-Web.ps1 and docs\WEB.md describe this behaviour.
        job = self.play({"anilist": 9002, "episode": 1}, from_start=True)
        wait(lambda: (lambda r: r and r[0] is not None and r[0] >= 4)(self.env.one(
            "SELECT s.last_position FROM playback_session s JOIN media m ON m.id = s.media_id"
            " WHERE m.identity_key='anilist:9002:e1' AND s.state='active'")), 60, what="playback past 4 s")
        pid = self.job(job["id"])["pid"]
        self.assertTrue(mpv_alive(pid))
        self.c.portal.call(self.app.anime.aclose)
        wait(lambda: not mpv_alive(pid), 20, what="mpv to close with the site")
        self.assertEqual(self.job(job["id"])["state"], "cancelled")
        wait(lambda: (lambda r: r and r[0] is not None and r[0] >= 4)(self.env.one(
            "SELECT mp.resume_position FROM media_progress mp JOIN media m ON m.id = mp.media_id"
            " WHERE m.identity_key='anilist:9002:e1'")), 30, what="the resume position")

    def test_1_discovery(self):
        st = self.get("/api/v1/anime/status")
        self.assertTrue(st["available"], st)
        d = self.get("/api/v1/anime/discover")
        self.assertEqual({a["anilist"] for a in d["trending"]["items"]}, set(SHOWS))
        self.assertEqual(d["airing"]["items"][0]["airing_episode"], 3)
        hits = self.get("/api/v1/anime/search?q=alpha")["items"]
        self.assertEqual([h["anilist"] for h in hits], [9001])
        det = self.get("/api/v1/anime/9001")
        self.assertEqual((det["title"], det["episodes"], det["tracker"]), ("Alpha Test Show", 2, {}))
        src = self.get("/api/v1/anime/9001/sources?audio=sub")["items"]
        self.assertEqual([(s["provider"], s["episodes"]) for s in src], [("fakeprov", 2)])
        eps = self.get(f"/api/v1/anime/9001/episodes?audio=sub&source={src[0]['id']}")
        self.assertEqual(eps["available"], [1.0, 2.0])
        self.assertEqual(self.c.get("/api/v1/anime/9001/episodes?source=forged").status_code, 404)
        type(self).source_id = src[0]["id"]

    def test_2_proxy_intro_skip_and_auto_next(self):
        job = self.play({"anilist": 9001, "episode": 1, "source": self.source_id})
        done = self.wait_state(job["id"], ("ended", "failed", "cancelled"), timeout=120)
        self.assertEqual((done["state"], done["message"]), ("ended", "finished"), done["events"][-5:])
        ev = done["events"]
        launches = [e for e in ev if e["kind"] == "launching"]
        self.assertEqual([e["episode"] for e in launches], [1.0, 2.0])
        self.assertTrue(all(e["proxied"] for e in launches), launches)          # mpv got the proxy URL
        self.assertTrue(any(e["kind"] == "seek" and e["to_s"] == INTRO[1] for e in ev))
        self.assertTrue(any(e["kind"] == "status" and "intro" in e["message"].lower() for e in ev))
        self.assertIn("next_episode", self.kinds(done))
        self.assertEqual([e["reason"] for e in ev if e["kind"] == "player_exit"], ["eof", "eof"])

        # The CDN only ever saw the proxy (it re-adds the Referer that mpv was not given).
        segs = [r for r in self.hls.requests if r["path"].startswith("show9001/") and r["path"].endswith(".ts")]
        self.assertGreaterEqual(len(segs), 6)
        self.assertTrue(all(r["referer"] == self.hls.base + "/" for r in self.hls.requests
                            if r["path"].startswith("show9001/")))
        # And what it hands mpv is MPEG-TS, not the PNG the CDN sends.
        from anime_sh.domain.models import Stream, StreamKind
        import httpx
        proxy = self.app.anime._c.stream_proxy
        raw = httpx.get(self.hls.base + "/show9001/ep1/seg000.ts").content
        via = proxy.rewrite(Stream(url=self.hls.base + "/show9001/ep1/seg000.ts", kind=StreamKind.HLS,
                                   headers={"Referer": self.hls.base + "/"}, obfuscated=True))
        cleaned = httpx.get(via.url).content
        self.assertTrue(raw.startswith(b"\x89PNG"))
        self.assertEqual(cleaned[0], 0x47)
        self.assertEqual(cleaned[188], 0x47)

        time.sleep(1)
        s1, s2 = self.sessions("anilist:9001:e1"), self.sessions("anilist:9001:e2")
        self.assertEqual((len(s1), len(s2)), (1, 1))
        for s in s1 + s2:
            self.assertEqual((s["source_app"], s["launcher"], s["end_reason"], s["completed"]),
                             ("anime-sh", "anime-sh", "eof", 1))
        self.assertGreaterEqual(s1[0]["seek_count"], 1)
        cov = self.env.one("SELECT coverage_seconds FROM media_progress WHERE media_id=?", (s1[0]["media_id"],))[0]
        self.assertLess(abs(cov - (12 - (INTRO[1] - INTRO[0]))), 1.5, cov)      # the skipped intro is not "seen"
        parent = self.env.one("SELECT identity_key, kind FROM media WHERE id=(SELECT parent_id FROM media WHERE id=?)",
                              (s1[0]["media_id"],))
        self.assertEqual(tuple(parent), ("anilist:9001", "series"))
        with self.anime_db() as adb:                         # anime-sh kept its own history too
            rows = adb.execute("SELECT episode, completed FROM progress WHERE anilist_id=9001 ORDER BY episode").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(1.0, 1), (2.0, 1)])

    def test_3_scoped_write_back_resume_and_start_over(self):
        # Rewatch part of episode 1 from the start, stop at ~8 s (past the intro skip).
        job = self.play({"anilist": 9001, "episode": 1}, from_start=True)
        first = wait(lambda: next((e for e in self.job(job["id"])["events"] if e["kind"] == "launching"), None), 60,
                     what="launch")
        self.assertEqual(first["start_s"], 0)
        self.assertNotIn("resume_sync", self.kinds(self.job(job["id"])))     # start over: no write-back
        done = self.stop_when_tracked_past(job["id"], "anilist:9001:e1", 8)
        self.assertEqual((done["state"], done["message"]), ("ended", "stopped"))
        self.assertNotIn("next_episode", self.kinds(done))                    # a stop does not roll on
        self.wait_ingested()
        canonical = self.env.one("SELECT mp.resume_position FROM media m JOIN media_progress mp ON mp.media_id=m.id"
                                 " WHERE m.identity_key='anilist:9001:e1'")[0]
        self.assertGreater(canonical, 7)

        # anime-sh's own store is now stale for both episodes (older, smaller).
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        with self.anime_db() as adb:
            adb.execute("UPDATE progress SET position_s=1, completed=0, updated_at=? WHERE anilist_id=9001", (old,))
        # Resume episode 1: only episode 1 is written back; anime-sh and mpv start there.
        job = self.play({"anilist": 9001, "episode": 1})
        launch = wait(lambda: next((e for e in self.job(job["id"])["events"] if e["kind"] == "launching"), None), 60,
                      what="launch")
        sync = next(e for e in self.job(job["id"])["events"] if e["kind"] == "resume_sync")
        self.assertEqual(sync["updated"], 1, sync)
        self.assertEqual(sync["items"], [f"anilist:9001 ep 1 -> {int(round(canonical))}s"])
        self.assertEqual(launch["start_s"], int(round(canonical)))
        self.assertEqual(launch["anime_sh_start_s"], int(round(canonical)))   # anime-sh read the written-back row
        with self.anime_db() as adb:
            ep2 = adb.execute("SELECT position_s, completed, updated_at FROM progress WHERE anilist_id=9001 AND episode=2").fetchone()
        self.assertEqual((ep2["position_s"], ep2["completed"], ep2["updated_at"]), (1, 0, old))   # untouched
        self.wait_state(job["id"], ("playing",), 60)
        # The resumed session's first checkpoint, once the ingester has it (not the previous session's).
        pos0 = wait(lambda: (lambda r: r[0] if r and r[0] is not None else None)(self.env.one(
            "SELECT s.start_position FROM playback_session s JOIN media m ON m.id=s.media_id"
            " WHERE m.identity_key='anilist:9001:e1' AND s.state='active'")), 30, what="resumed session")
        self.assertLess(abs(pos0 - canonical), 1.0, (pos0, canonical))
        # The episode is 12 s long and checkpoints come once a second: only just past the start.
        self.stop_when_tracked_past(job["id"], "anilist:9001:e1", pos0 + 0.5)
        self.wait_ingested()
        self.assertEqual(len(self.sessions("anilist:9001:e1")), 3)

    def test_4_library_route_into_anime_sh(self):
        mid = self.env.one("SELECT id FROM media WHERE identity_key='anilist:9001:e2'")[0]
        h = [i for i in self.get("/api/v1/history")["items"] if i["id"] == mid][0]
        self.assertEqual(h["play"], {"web": True, "reason": None})
        r = post(self.c, "/api/v1/play", {"media": {"media_id": mid}, "from_start": True})
        self.assertEqual(r.status_code, 202, r.text)
        j = r.json()
        self.assertEqual((j["kind"], j["target"]["anime"]["anilist"], j["target"]["anime"]["episode"]), ("anime", 9001, 2.0))
        self.stop_when_tracked_past(j["id"], "anilist:9001:e2", 1)

    def test_4b_resume_keeps_the_audio_it_was_watched_in(self):
        """Continue watching used to resume every anime as sub: the tracker's row knows the
        episode, not the language. The language is anime-sh's record of what actually played."""
        def play_until_seen(target, from_start=True):
            j = self.play(target, from_start=from_start) if "anilist" in target else post(
                self.c, "/api/v1/play", {"media": target, "from_start": from_start}).json()
            self.wait_state(j["id"], ("playing",))
            r = post(self.c, f"/api/v1/jobs/{j['id']}/stop", {})
            self.assertEqual(r.status_code, 200, r.text)
            self.wait_state(j["id"], ("ended", "failed", "cancelled"))
            return j

        play_until_seen({"anilist": 9002, "episode": 1, "audio": "dub"})
        with self.anime_db() as a:
            rows = a.execute("SELECT provider, audio, anime_key FROM provider_map WHERE anilist_id=9002").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("fakeprov", "DUB", "show9002")])
        self.assertEqual(self.get("/api/v1/anime/9002")["audio"], {"preferred": "dub", "why": "last_played"})
        self.assertEqual(anime_adapter.last_audio(self.env.paths, 9002), "dub")

        # Continue watching / the library: {"media": ...} -> anime-sh, now in dub.
        mid = self.env.one("SELECT id FROM media WHERE identity_key='anilist:9002:e1'")[0]
        time.sleep(4.5)                                   # past the double-click window for the same episode
        j = play_until_seen({"media_id": mid})
        self.assertEqual(j["target"]["anime"]["audio"], "dub")

        # Watching it in sub afterwards makes sub the language to resume in.
        time.sleep(4.5)
        play_until_seen({"anilist": 9002, "episode": 1, "audio": "sub"})
        self.assertEqual(self.get("/api/v1/anime/9002")["audio"], {"preferred": "sub", "why": "last_played"})

    def test_5_two_jobs_at_once(self):
        before = self.env.one("SELECT COUNT(*) FROM playback_session")[0]
        a = self.play({"anilist": 9001, "episode": 2}, from_start=True)
        b = self.play({"anilist": 9002, "episode": 2}, from_start=True)
        self.assertNotEqual(a["id"], b["id"])
        ja, jb = (self.wait_state(x["id"], ("ended", "failed"), 120) for x in (a, b))
        self.assertEqual((ja["state"], jb["state"]), ("ended", "ended"))
        pa = {e["pid"] for e in ja["events"] if e["kind"] == "launched"}
        pb = {e["pid"] for e in jb["events"] if e["kind"] == "launched"}
        self.assertEqual((len(pa), len(pb)), (1, 1), [(e["kind"], e.get("pid"), e.get("message") or e.get("detail")) for e in ja["events"]])
        self.assertFalse(pa & pb)                                          # each job saw only its own player
        self.assertTrue(all(e.get("episode") in (2.0, None) for e in ja["events"] + jb["events"]))
        self.wait_ingested()
        rows = self.env.all("SELECT s.instance_id, m.identity_key, s.started_at, s.launcher, s.state, s.end_reason,"
                            " s.start_position, s.last_position FROM playback_session s JOIN media m ON m.id = s.media_id"
                            " ORDER BY s.started_at")
        self.assertEqual(len(rows) - before, 2, [tuple(r) for r in rows[before - 1:]])
        self.assertEqual(sorted(r[1] for r in rows[-2:]), ["anilist:9001:e2", "anilist:9002:e2"])

    def test_6_no_duplicates_anywhere(self):
        rows = self.env.all("SELECT instance_id, COUNT(*) FROM playback_session GROUP BY instance_id")
        extra = [tuple(r) for r in self.env.all(
            "SELECT s.instance_id, s.state, s.end_reason, s.media_id, s.locator_kind, s.locator, s.start_position, s.last_position,"
            " s.first_play_at IS NOT NULL, s.started_at, s.ended_at FROM playback_session s WHERE s.instance_id IN"
            " (SELECT instance_id FROM playback_session GROUP BY instance_id HAVING COUNT(*) > 1)")]
        self.assertEqual(extra, [])                                        # one file per player, one session each
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM ingest_error")[0], 0)
        imp = anime_adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual(imp["imported"], 0, imp)                           # anime-sh's own saves are the same viewings
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM imported_progress")[0], 0)


class AnimeRequests(unittest.TestCase):
    """Validation and the not-installed path; no player is started."""

    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-anime-req")
        cls.app = WebApp(cls.env.paths, cls.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                         anilist_transport=offline_anilist, web_cache=cls.env.dir / "cache-web", **OFFLINE_METADATA)
        cls.c = TestClient(cls.app.asgi, base_url=BASE, follow_redirects=False)
        cls.c.get(f"/launch?t={cls.app.sessions.new_launch_token()}")

    @classmethod
    def tearDownClass(cls):
        cls.app.jobs.stop()
        cls.env.close()

    def test_validation(self):
        with mock.patch.object(self.app.anime, "play") as play:
            for target in ({"anilist": "21", "episode": 1}, {"anilist": 21}, {"anilist": 0, "episode": 1},
                           {"anilist": 21, "episode": -1}, {"anilist": 21, "episode": "1"},
                           {"anilist": 21, "episode": True}, {"anilist": 21, "episode": 1, "audio": "fr"},
                           {"anilist": 21, "episode": 1, "url": "https://x/y.m3u8"},
                           {"anilist": 21, "episode": 1, "source": 5},
                           {"anilist": 21, "episode": 1, "source": "x" * 100}):
                r = post(self.c, "/api/v1/play", {"anime": target})
                self.assertEqual(r.status_code, 400, (target, r.text))
            self.assertEqual(post(self.c, "/api/v1/play", {"anime": {"anilist": 21, "episode": 1},
                                                           "media": {"media_id": 1}}).status_code, 400)
            r = self.c.post("/api/v1/play", content='{"anime": {"anilist": 21, "episode": NaN}}', headers=GOOD)
            self.assertEqual(r.status_code, 400)
            play.assert_not_called()
        self.assertEqual(self.c.get("/api/v1/anime/21/sources?audio=fr").status_code, 400)
        self.assertEqual(self.c.get("/api/v1/img/" + "0" * 40).status_code, 404)
        self.assertEqual(self.c.get("/api/v1/img/../../etc").status_code, 404)
        self.assertEqual(post(self.c, "/api/v1/jobs/nope/stop", {}).status_code, 404)

    def test_not_installed(self):
        svc = self.app.anime
        with mock.patch.object(svc, "available", False), mock.patch.object(svc, "reason", "anime-sh is not installed"):
            # Catalog no longer needs anime-sh: AniList (offline here) answers or fails on its own.
            for path in ("/api/v1/anime/search?q=x", "/api/v1/anime/21"):
                r = self.c.get(path)
                self.assertEqual((r.status_code, r.json()["error"]["code"]), (502, "anilist_unavailable"), path)
            d = self.c.get("/api/v1/anime/discover")
            self.assertEqual(d.status_code, 200)
            self.assertIn("offline (tests)", d.json()["trending"]["error"])
            self.assertEqual(self.c.get("/api/v1/anime/status").json()["catalog"], True)
            r = post(self.c, "/api/v1/play", {"anime": {"anilist": 21, "episode": 1}})
            self.assertEqual(r.status_code, 503)

    def test_image_proxy_only_serves_registered_allowed_urls(self):
        from watchweb.images import allowed
        self.assertTrue(allowed("https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/x.jpg"))
        for bad in ("http://s4.anilist.co/x.jpg", "https://evil.example/x.jpg", "https://s4.anilist.co.evil.example/x",
                    "https://user@s4.anilist.co/x", "file:///C:/Windows/win.ini", "https://127.0.0.1/x"):
            self.assertFalse(allowed(bad), bad)
            self.assertIsNone(self.app.images.register(bad))
        tok = self.app.images.register("https://s4.anilist.co/file/x.jpg")
        self.assertTrue(tok.startswith("/api/v1/img/") and len(tok.rsplit("/", 1)[1]) == 40)


if __name__ == "__main__":
    unittest.main()
