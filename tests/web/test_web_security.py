"""The website's security envelope and its refusal to start anything it was not
asked for in a validated way. mpv is never actually started here: the spawn
function is replaced, and every test that must not launch checks that it
was not called."""

import os
import shutil
import subprocess
import time
import unittest
from unittest import mock

from tests.helpers import NO_WINDOW
from tests.web.common import BASE, GOOD, PORT, client, make_app, post, scratch_dir, seeded_env
from watchtracker.db import now_ms, transaction
from watchweb import localmedia


class Envelope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env, cls.ids = seeded_env("web-sec")
        cls.app = make_app(cls.env)

    @classmethod
    def tearDownClass(cls):
        cls.app.jobs.stop()
        cls.env.close()

    def test_host_header(self):
        c = client(self.app)
        self.assertEqual(c.get("/api/v1/session").status_code, 200)
        self.assertEqual(c.get("/api/v1/session", headers={"Host": f"localhost:{PORT}"}).status_code, 200)
        for host in ("evil.example", f"attacker.test:{PORT}", "127.0.0.1", f"127.0.0.1:{PORT + 1}", f"0.0.0.0:{PORT}"):
            r = c.get("/api/v1/session", headers={"Host": host})
            self.assertEqual(r.status_code, 421, host)
        # The page itself and the launch link are covered too (DNS rebinding of the HTML).
        self.assertEqual(c.get("/", headers={"Host": "evil.example"}).status_code, 421)
        self.assertEqual(c.get("/launch?t=x", headers={"Host": "evil.example"}).status_code, 421)

    def test_session_required(self):
        anon = client(self.app, login=False)
        for path in ("/api/v1/home", "/api/v1/history", "/api/v1/media/1", "/api/v1/diagnostics", "/api/v1/local"):
            self.assertEqual(anon.get(path).status_code, 401, path)
        self.assertEqual(anon.get("/api/v1/home", cookies={"wt_session": "forged"}).status_code, 401)
        self.assertEqual(post(anon, "/api/v1/play", {"media": {"media_id": 1}}).status_code, 401)
        self.assertEqual(anon.get("/api/v1/home").json()["error"]["code"], "no_session")

    def test_only_a_missing_session_answers_401(self):
        """The page closes itself on 401 no_session. An outside service refusing this PC (Google Drive's sign-in
        ended, asked by every film page) must not look like that: it once closed the app on every film page."""
        from watchweb.mydrive import DriveError
        c = client(self.app)
        expired = DriveError("Google ended this PC's Drive sign-in. Press Reconnect.", 401, "drive_expired")
        with mock.patch.object(self.app.drive, "connected", return_value=True), \
                mock.patch.object(self.app.drive, "find", side_effect=expired):
            r = c.get("/api/v1/drive/find?title=Dune&year=2021")
        self.assertNotEqual(r.status_code, 401)
        self.assertEqual(r.json()["error"]["code"], "drive_expired")

    def test_launch_token_single_use_and_expiry(self):
        c = client(self.app, login=False)
        self.assertEqual(c.get("/launch?t=nope").status_code, 403)
        self.assertEqual(c.get("/launch").status_code, 403)
        tok = self.app.sessions.new_launch_token()
        r = c.get(f"/launch?t={tok}")
        self.assertEqual(r.status_code, 303)
        cookie = r.headers["set-cookie"].lower()
        for flag in ("httponly", "samesite=strict", "path=/"):
            self.assertIn(flag, cookie)
        self.assertEqual(client(self.app, login=False).get(f"/launch?t={tok}").status_code, 403)   # reused
        old = self.app.sessions.new_launch_token()
        self.app.sessions._tokens[old] = time.time() - 1                                         # expired
        self.assertEqual(client(self.app, login=False).get(f"/launch?t={old}").status_code, 403)

    def test_launch_next_is_an_internal_route_only(self):
        for nxt, where in (("%23/history", "/#/history"), ("%23/media/12", "/#/media/12"),
                           ("//evil.example", "/"), ("https://evil.example", "/"), ("%23/../x", "/"),
                           ("%23/history%0d%0aSet-Cookie:x", "/"), ("javascript:alert(1)", "/")):
            c = client(self.app, login=False)
            r = c.get(f"/launch?t={self.app.sessions.new_launch_token()}&next={nxt}")
            self.assertEqual((r.status_code, r.headers["location"]), (303, where), nxt)

    def test_session_expiry(self):
        c = client(self.app)
        sid = c.cookies.get("wt_session")
        self.app.sessions._sessions[sid] = time.time() - 1
        self.assertEqual(c.get("/api/v1/session").status_code, 401)

    def test_state_changing_requests(self):
        c = client(self.app)
        body = {"title": "Perfect Blue"}
        self.assertEqual(post(c, "/api/v1/watchlist", body, {"X-WT": "1", "Content-Type": "application/json"}).status_code, 403)
        self.assertEqual(post(c, "/api/v1/watchlist", body, {**GOOD, "Origin": "http://evil.example"}).status_code, 403)
        self.assertEqual(post(c, "/api/v1/watchlist", body, {**GOOD, "Origin": "null"}).status_code, 403)
        self.assertEqual(post(c, "/api/v1/watchlist", body, {**GOOD, "Origin": f"http://127.0.0.1:{PORT + 1}"}).status_code, 403)
        self.assertEqual(post(c, "/api/v1/watchlist", body, {k: v for k, v in GOOD.items() if k != "X-WT"}).status_code, 403)
        self.assertEqual(c.post("/api/v1/watchlist", content="title=x",
                                headers={**GOOD, "Content-Type": "application/x-www-form-urlencoded"}).status_code, 415)
        self.assertEqual(c.post("/api/v1/watchlist", content="title=x",
                                headers={**GOOD, "Content-Type": "text/plain"}).status_code, 415)
        self.assertEqual(c.post("/api/v1/watchlist", content="{not json", headers=GOOD).status_code, 400)
        big = "x" * (70 * 1024)
        self.assertEqual(post(c, "/api/v1/watchlist", {"title": big}).status_code, 413)
        self.assertEqual(c.request("DELETE", "/api/v1/watchlist", headers=GOOD).status_code, 405)

    def test_launcher_endpoints(self):
        c = client(self.app)          # a browser session does not unlock the launcher
        self.assertEqual(c.post("/_launcher/token").status_code, 403)
        self.assertEqual(c.post("/_launcher/token", headers={"X-WT-Launcher": "wrong"}).status_code, 403)
        self.assertEqual(c.get("/_launcher/token", headers={"X-WT-Launcher": self.app.sessions.launcher_secret}).status_code, 403)
        self.assertEqual(c.post("/_launcher/stop", headers=GOOD).status_code, 403)
        r = c.post("/_launcher/token", headers={"X-WT-Launcher": self.app.sessions.launcher_secret})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(client(self.app, login=False).get(f"/launch?t={r.json()['token']}").status_code, 303)

    def test_headers(self):
        c = client(self.app)
        for path in ("/api/v1/session", "/"):
            h = c.get(path).headers
            self.assertIn("default-src 'self'", h["content-security-policy"])
            self.assertIn("frame-ancestors 'none'", h["content-security-policy"])
            # the only third-party frame: Letterboxd's ratings embed on film pages
            self.assertIn("frame-src https://embed.letterboxd.com https://www.youtube-nocookie.com;", h["content-security-policy"])
            self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertEqual(c.get("/api/v1/session").headers["cache-control"], "no-store")
        self.assertNotIn("access-control-allow-origin", {k.lower() for k in c.get("/api/v1/session").headers})

    def test_static_traversal(self):
        dist = scratch_dir(self.env, "dist")
        (dist / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
        app = make_app(self.env, frontend_dir=dist)
        c = client(app)
        self.assertEqual(c.get("/").status_code, 200)
        for path in ("/../config/watchtracker.toml", "/..%2fconfig%2fwatchtracker.toml", "/%2e%2e/%2e%2e/data/watch.db",
                     "/assets/../../watch.db", "/..\\..\\data\\watch.db"):
            r = c.get(path)
            self.assertIn(r.status_code, (404, 400), path)
            self.assertNotIn(b"SQLite format", r.content)
        app.jobs.stop()


class PlayRequests(unittest.TestCase):
    """Every way of asking the website to start something it must refuse."""

    @classmethod
    def setUpClass(cls):
        cls.env, cls.ids = seeded_env("web-play")
        cls.app = make_app(cls.env)
        cls.c = client(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.app.jobs.stop()
        cls.env.close()

    def setUp(self):
        self.spawn = mock.patch("watchtracker.launch.spawn_detached").start()
        self.addCleanup(mock.patch.stopall)

    def refused(self, body, status, code=None):
        r = post(self.c, "/api/v1/play", body)
        self.assertEqual(r.status_code, status, f"{body}: {r.text}")
        if code:
            self.assertEqual(r.json()["error"]["code"], code)
        self.spawn.assert_not_called()
        return r

    def test_shape(self):
        self.refused({}, 400)
        self.refused([], 400)
        self.refused("C:\\Windows\\System32\\calc.exe", 400)
        self.refused({"media": {"media_id": self.ids["clip"]}, "local": {"file_id": "x"}}, 400)
        self.refused({"media": {"media_id": self.ids["clip"]}, "args": ["--script=evil.lua"]}, 400)
        self.refused({"media": {"media_id": self.ids["clip"], "path": "C:\\x.mkv"}}, 400)
        self.refused({"media": {"media_id": self.ids["clip"]}, "extra": "--ytdl-raw-options=exec=calc"}, 400)
        self.refused({"media": {"media_id": str(self.ids["clip"])}}, 400)
        self.refused({"media": {"media_id": True}}, 400)
        self.refused({"media": {"media_id": -1}}, 400)
        self.refused({"media": {"media_id": 1.5}}, 400)
        self.refused({"media": {"media_id": self.ids["clip"]}, "from_start": "yes"}, 400)
        self.refused({"url": "https://example.com/x.mp4"}, 400)
        self.refused({"exe": "C:\\Windows\\System32\\cmd.exe"}, 400)

    def test_paths_are_never_accepted(self):
        for fid in ("C:\\Windows\\System32\\calc.exe", "..\\..\\data\\watch.db", "\\\\server\\share\\x.mkv",
                    self.ids["clip_path"], "x" * 200, ""):
            self.refused({"local": {"file_id": fid}}, 404, "unknown_file")
        self.refused({"local": {"path": self.ids["clip_path"]}}, 400)

    def test_unknown_and_unplayable_media(self):
        self.refused({"media": {"media_id": 99999}}, 404)
        self.refused({"media": {"media_id": self.ids["missing"]}}, 409, "unavailable")
        # Phase 2: an anime title goes to the anime service (anime-sh), as AniList id + episode -
        # never to the plain-file launcher.
        fake_job = mock.Mock(dto=mock.Mock(return_value={"id": "j-test", "kind": "anime"}))
        with mock.patch.object(self.app.anime, "play", mock.AsyncMock(return_value=fake_job)) as aplay:
            r = post(self.c, "/api/v1/play", {"media": {"media_id": self.ids["anime"]}})
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual(aplay.await_args.args, (21, 3.0))
        self.spawn.assert_not_called()

    def test_recorded_executable_is_refused(self):
        """A media source pointing at a program (planted in the database) is never run."""
        exe = os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe")
        with transaction(self.env.conn):
            cur = self.env.conn.execute(
                "INSERT INTO media(kind, category, title, title_norm, identity_key, provenance, created_at, updated_at)"
                " VALUES ('video','other','Trap','trap','local:trap','test',?,?)", (now_ms(), now_ms()))
            mid = cur.lastrowid
            self.env.conn.execute(
                "INSERT INTO media_source(media_id, kind, locator, replayable, first_seen, last_seen)"
                " VALUES (?, 'file', ?, 1, ?, ?)", (mid, exe, now_ms(), now_ms()))
        self.refused({"media": {"media_id": mid}}, 403, "path_refused")

    def test_valid_request_reaches_launch_with_fixed_arguments(self):
        self.spawn.return_value = mock.Mock(pid=4242, poll=mock.Mock(return_value=None))
        r = post(self.c, "/api/v1/play", {"media": {"media_id": self.ids["clip"]}})
        self.assertEqual(r.status_code, 202, r.text)
        args, kw = self.spawn.call_args
        self.assertEqual(os.path.normcase(args[1]), os.path.normcase(os.path.realpath(self.ids["clip_path"])))
        self.assertEqual(kw["source"], "web")
        self.assertEqual(kw["extra"], [])
        self.assertAlmostEqual(kw["start"], 21.3, places=3)


class LocalFolders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env, cls.ids = seeded_env("web-local")
        cls.app = make_app(cls.env)
        cls.c = client(cls.app)
        cls.root = scratch_dir(cls.env, "library")
        shutil.copy(cls.ids["clip_path"], cls.root / "Short Clip (2020).mkv")
        (cls.root / "sub").mkdir()
        shutil.copy(cls.ids["clip_path"], cls.root / "sub" / "Other Clip.mp4")
        (cls.root / "evil.exe").write_bytes(b"MZ")
        (cls.root / "list.m3u").write_text("C:\\Windows\\System32\\calc.exe\n", encoding="utf-8")
        (cls.root / "notes.txt").write_text("x", encoding="utf-8")
        cls.outside = scratch_dir(cls.env, "outside")
        shutil.copy(cls.ids["clip_path"], cls.outside / "Secret.mkv")
        # A directory junction inside the library pointing outside it (no admin needed).
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(cls.root / "escape"), str(cls.outside)],
                       capture_output=True, creationflags=NO_WINDOW, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.app.jobs.stop()
        os.rmdir(cls.root / "escape")          # remove the junction itself, never its target
        cls.env.close()

    def add(self, path):
        return post(self.c, "/api/v1/local/roots", {"path": path})

    def test_root_validation(self):
        for bad in ("videos", ".\\videos", "C:videos", "\\\\server\\share", "\\\\?\\C:\\", "\\\\.\\PhysicalDrive0",
                    str(self.root / "missing"), str(self.root / "notes.txt"), "", "x" * 2000, 5, None):
            r = self.add(bad)
            self.assertIn(r.status_code, (400, 422), repr(bad))
        r = self.add(str(self.root))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.add(str(self.root) + "\\").status_code, 200)   # same folder: no duplicate
        self.assertEqual(len(self.c.get("/api/v1/local").json()["roots"]), 1)

    def test_listing_and_play_paths(self):
        self.add(str(self.root))
        idx = next(r["index"] for r in self.c.get("/api/v1/local").json()["roots"]
                   if os.path.normcase(r["path"]) == os.path.normcase(str(self.root)))
        data = self.c.get(f"/api/v1/local/files?root={idx}").json()
        names = sorted(f["rel"] for f in data["files"])
        self.assertEqual(names, ["Short Clip (2020).mkv", os.path.join("sub", "Other Clip.mp4")])
        self.assertGreaterEqual(data["scan"]["skipped_links"], 1)          # the junction was not followed
        self.assertTrue(all("Secret" not in f["name"] for f in data["files"]))
        # check_play_path itself: programs, playlists and files outside every library folder are refused.
        roots = [str(self.root)]
        for p in (self.root / "evil.exe", self.root / "list.m3u", self.outside / "Secret.mkv",
                  self.root / "escape" / "Secret.mkv"):
            with self.assertRaises(localmedia.PlayPathError, msg=str(p)):
                localmedia.check_play_path(str(p), roots)
        self.assertTrue(localmedia.check_play_path(str(self.root / "Short Clip (2020).mkv"), roots))

    def test_removed_folder_revokes_listed_files(self):
        self.add(str(self.root))
        data = self.c.get("/api/v1/local/files?root=0").json()
        fid = data["files"][0]["id"]
        self.assertEqual(post(self.c, "/api/v1/local/roots/remove", {"path": str(self.root)}).status_code, 200)
        with mock.patch("watchtracker.launch.spawn_detached") as spawn:
            r = post(self.c, "/api/v1/play", {"local": {"file_id": fid}})
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (403, "path_refused"))
            spawn.assert_not_called()
        self.assertEqual(self.c.get("/api/v1/local/files?root=0").status_code, 404)


if __name__ == "__main__":
    unittest.main()
