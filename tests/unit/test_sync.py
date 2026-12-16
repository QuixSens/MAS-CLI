"""Watch history between devices (watchtracker.sync, watchtracker.sync_drive).

Several complete trackers share one place kept in memory, or one fake Google Drive that answers like the real
API. What must hold: a viewing appears everywhere with its resume point, half here and half there is one
completed viewing, removals and withdrawn marks stick, rounds settle (nothing is sent back and forth), the order
of rounds does not matter, and a damaged file or a lost connection breaks nothing.
"""

from __future__ import annotations

import hashlib
import io
import json
import random
import re
import time
import urllib.error
import unittest
import urllib.parse
import urllib.request
from unittest import mock

from tests.helpers import TrackerEnv
from tests.unit.test_ingest import Spool, dead
from watchtracker import library as lib
from watchtracker import catalog_keys, sync, sync_drive
from watchtracker.db import kv_set, transaction
from watchtracker.ingest import Ingestor

HOUR = 3_600_000


class Shared:
    """list / read / write in memory; `writes` counts uploads."""

    def __init__(self):
        self.files: dict[str, bytes] = {}
        self.writes = 0
        self.offline = False

    def _check(self):
        if self.offline:
            raise sync.SyncError("no network", "offline")

    def list(self):
        self._check()
        return {n: hashlib.md5(d).hexdigest() for n, d in self.files.items()}

    def read(self, name):
        self._check()
        return self.files[name]

    def write(self, name, data):
        self._check()
        self.files[name] = data
        self.writes += 1


def tracker_env(name: str) -> TrackerEnv:
    env = TrackerEnv(name)
    unittest.addModuleCleanup(env.close)
    return env


class Dev:
    def __init__(self, name: str, shared):
        self.env = tracker_env(f"sync-{name}")
        self.env.ingestor = Ingestor(self.env.conn, self.env.paths, self.env.cfg, alive=dead, crash_grace_ms=0)
        self.shared = shared
        self.dev = {**sync.device(self.env.paths), "name": name}
        self.conn, self.cfg = self.env.conn, self.env.cfg
        self.web = catalog_keys.folder(self.env.paths)

    def watch(self, subject="1", start=0.0, end=600.0, *, dur=1200.0, t0=None, season=0, episode=0, title=None,
              ident=None, finish=True):
        sp = Spool(self.env, src="moviebox", launcher="moviebox", t0=t0 or int(time.time() * 1000) - HOUR)
        sid = sp.session("https://cdn/x.mp4?token=secret", dur=dur, ident=ident or {
            "src": "moviebox", "provider": "moviebox", "subject_id": subject, "title": title or f"Film {subject}",
            "release_year": "2020", "stype": 2 if season else 1, "season": season, "episode": episode})
        sp.play(sid, start, end, dur=dur)
        if finish:
            sp.end(sid, "quit", end, dur)
            sp.bye()
        self.env.ingestor.run_once()
        return sid

    def sync(self):
        return sync.run_once(self.conn, self.cfg, self.shared, self.dev, self.web)

    def media(self, key):
        r = self.conn.execute("SELECT id FROM media WHERE identity_key=?", (key,)).fetchone()
        return r and r[0]

    def progress(self, key):
        r = self.conn.execute("SELECT p.* FROM media_progress p JOIN media m ON m.id=p.media_id WHERE m.identity_key=?",
                              (key,)).fetchone()
        return dict(r) if r else None

    def picture(self):
        """Everything a viewer can see, without database ids."""
        rows = [tuple(r) for r in self.conn.execute(
            "SELECT m.identity_key, round(p.resume_position,1), p.resume_at, p.watched, p.latest_completed,"
            " p.completion_count, p.session_count, p.last_watched_at, round(p.total_active_seconds,1)"
            " FROM media_progress p JOIN media m ON m.id=p.media_id ORDER BY 1")]
        sess = [tuple(r) for r in self.conn.execute(
            "SELECT s.id, m.identity_key, round(s.last_position,1), s.completed, s.is_rewatch FROM playback_session s"
            " JOIN media m ON m.id=s.media_id ORDER BY 1")]
        wl = sorted(w["title"] for w in lib.watchlist_list(self.conn))
        return rows, sess, wl


FILM = "moviebox:moviebox:1"


class Merging(unittest.TestCase):
    def setUp(self):
        self.shared = Shared()
        self.pc, self.phone = Dev("PC", self.shared), Dev("Phone", self.shared)

    def settle(self, *devs):
        for _ in range(3):
            for d in devs or (self.pc, self.phone):
                d.sync()

    def test_resume_point_travels(self):
        self.pc.watch(end=600)
        self.pc.sync()
        self.assertEqual(self.phone.sync()["devices"], {self.pc.dev["id"]: {"name": "PC", "platform": "pc"}})
        p = self.phone.progress(FILM)
        self.assertAlmostEqual(p["resume_position"], 600, delta=1)
        self.assertEqual((p["latest_completed"], p["session_count"]), (0, 1))
        self.assertEqual([r["title"] for r in lib.resumable(self.phone.conn, self.phone.cfg)][:1], ["Film 1"])
        # on from there, on the phone: the PC follows
        self.phone.watch(start=600, end=900, t0=int(time.time() * 1000) - HOUR // 2)
        self.settle()
        self.assertAlmostEqual(self.pc.progress(FILM)["resume_position"], 900, delta=1)
        self.assertEqual(self.pc.picture(), self.phone.picture())

    def test_half_here_half_there_is_one_viewing(self):
        self.pc.watch(end=600)
        self.settle()
        self.phone.watch(start=600, end=1200, t0=int(time.time() * 1000) - HOUR // 2)
        self.settle()
        for d in (self.pc, self.phone):
            p = d.progress(FILM)
            self.assertEqual((p["watched"], p["completion_count"]), (1, 1), d.dev["name"])
        self.assertEqual(self.pc.picture(), self.phone.picture())

    def test_rounds_settle(self):
        self.pc.watch(end=600)
        self.phone.watch("2", end=1200)
        lib.watchlist_add(self.pc.conn, "Some title")
        self.settle()
        before = self.shared.writes
        for d in (self.pc, self.phone, self.pc, self.phone):
            r = d.sync()
            self.assertEqual((r["pulled"], r["pushed"]), (0, 0))
        self.assertEqual(self.shared.writes, before)

    def test_episodes_keep_their_show(self):
        self.pc.watch("9", season=1, episode=2, title="A Show", end=1200)
        self.settle()
        r = self.phone.conn.execute("SELECT m.*, p.identity_key AS show FROM media m JOIN media p ON p.id=m.parent_id"
                                    " WHERE m.identity_key='moviebox:moviebox:9:s1e2'").fetchone()
        self.assertEqual((r["show"], r["season_number"], r["episode_number"]), ("moviebox:moviebox:9", 1, 2.0))
        self.assertIsNotNone(self.phone.conn.execute(
            "SELECT work_id FROM media WHERE identity_key='moviebox:moviebox:9'").fetchone()[0])

    def test_anime(self):
        self.pc.watch(ident={"src": "anime-sh", "anilist": 21, "episode": 3, "title": "One Piece"}, end=300)
        self.settle()
        self.assertAlmostEqual(self.phone.progress("anilist:21:e3")["resume_position"], 300, delta=1)
        self.assertEqual(self.phone.conn.execute("SELECT value FROM media_external_id WHERE namespace='anilist'")
                         .fetchone()[0], "21")

    def test_playing_now_is_not_playing_there(self):
        self.pc.env.ingestor = Ingestor(self.pc.conn, self.pc.env.paths, self.pc.cfg, alive=lambda *a: True)
        self.pc.watch(end=300, finish=False, t0=int(time.time() * 1000) - 301_000)
        self.assertEqual(self.pc.conn.execute("SELECT state FROM playback_session").fetchone()[0], "active")
        self.settle()
        self.assertEqual(self.phone.conn.execute("SELECT state FROM playback_session").fetchone()[0], "ended")
        self.assertAlmostEqual(self.phone.progress(FILM)["resume_position"], 300, delta=1)

    def test_addresses_and_paths_stay_home(self):
        self.pc.watch(end=600)
        sp = Spool(self.pc.env)
        s = sp.session(r"C:\Users\Someone\Private\Clip (2001).mkv", dur=500.0)
        sp.play(s, 0, 100, dur=500.0)
        sp.end(s, "quit", 100, 500.0)
        sp.bye()
        self.pc.env.ingestor.run_once()
        self.pc.sync()
        text = "".join(json.dumps(sync.unpack(d)) for d in self.shared.files.values())
        self.assertIn("Clip", text)
        for secret in ("token", "cdn", "Someone", "Private"):
            self.assertNotIn(secret, text)

    # -------------------------------------------------------- removals, marks, watchlist
    def test_removal_sticks_everywhere(self):
        self.pc.watch(end=600, t0=int(time.time() * 1000) - 3 * HOUR)
        self.phone.watch(start=600, end=700, t0=int(time.time() * 1000) - 2 * HOUR)
        self.settle()
        lib.remove_from_history(self.phone.conn, self.phone.cfg, self.phone.media(FILM))
        self.settle()
        for d in (self.pc, self.phone):
            self.assertIsNone(d.progress(FILM), d.dev["name"])
            self.assertEqual(d.conn.execute("SELECT COUNT(*) FROM playback_session").fetchone()[0], 0)
        late = Dev("TV", self.shared)                  # a device that joins later does not bring it back either
        late.sync()
        self.assertIsNone(late.progress(FILM))
        # watched again after the removal: counts
        self.pc.watch(end=100, t0=int(time.time() * 1000) + 5000)
        self.settle()
        self.assertAlmostEqual(self.phone.progress(FILM)["resume_position"], 100, delta=1)

    def test_a_removed_show_takes_unseen_episodes_with_it(self):
        self.pc.watch("9", season=1, episode=1, title="A Show", t0=int(time.time() * 1000) - 3 * HOUR)
        self.settle()
        self.phone.watch("9", season=1, episode=2, title="A Show", t0=int(time.time() * 1000) - 2 * HOUR)  # offline
        lib.remove_from_history(self.pc.conn, self.pc.cfg, self.pc.media("moviebox:moviebox:9"))
        self.settle()
        for d in (self.pc, self.phone):
            self.assertEqual(d.picture()[:2], ([], []), d.dev["name"])

    def test_manual_marks(self):
        self.pc.watch(end=100)
        self.settle()
        lib.mark_watched(self.pc.conn, self.pc.cfg, self.pc.media(FILM), True)
        self.settle()
        self.assertEqual(self.phone.progress(FILM)["latest_completed"], 1)
        time.sleep(0.01)
        lib.mark_watched(self.phone.conn, self.phone.cfg, self.phone.media(FILM), False)
        self.settle()
        for d in (self.pc, self.phone):
            self.assertEqual((d.progress(FILM)["watched"], d.progress(FILM)["latest_completed"]), (0, 0))

    def test_watchlist(self):
        a = lib.watchlist_add(self.pc.conn, "Dune", identity_key="moviebox:moviebox:77", kind="movie", year=2021)
        lib.watchlist_add(self.phone.conn, "dune", identity_key="moviebox:moviebox:77")      # the same, added twice
        lib.watchlist_add(self.phone.conn, "Only a name")
        self.settle()
        for d in (self.pc, self.phone):
            self.assertEqual(len(lib.watchlist_list(d.conn)), 2, d.dev["name"])
        time.sleep(0.01)
        lib.watchlist_remove(self.pc.conn, a["id"])
        self.settle()
        self.assertEqual([w["title"] for w in lib.watchlist_list(self.phone.conn)], ["Only a name"])
        time.sleep(0.01)
        lib.watchlist_add(self.phone.conn, "Dune", identity_key="moviebox:moviebox:77")      # changed their mind
        self.settle()
        self.assertEqual(len(lib.watchlist_list(self.pc.conn)), 2)

    # -------------------------------------------------------- trouble
    def keys(self, dev):
        return {w: {k: v for k, v in e.items() if k != "at"} for w, e in catalog_keys.export(dev.web).items()}

    def test_trakt_and_tmdb_connections_travel(self):
        self.pc.web.mkdir(parents=True, exist_ok=True)
        (self.pc.web / "tmdb.json").write_text(json.dumps({"api_key": "a" * 32}))     # saved by an older version
        self.settle()
        self.assertEqual(self.keys(self.phone), {"tmdb": {"api_key": "a" * 32}})
        catalog_keys.save(self.phone.web, "trakt", "client_id", "b" * 64)
        catalog_keys.save(self.phone.web, "tmdb", "api_key", "c" * 32)                 # the newer key wins
        self.settle()
        want = {"trakt": {"client_id": "b" * 64}, "tmdb": {"api_key": "c" * 32}}
        self.assertEqual((self.keys(self.pc), self.keys(self.phone)), (want, want))
        n = self.shared.writes
        self.settle()
        self.assertEqual(self.shared.writes, n)
        catalog_keys.save(self.pc.web, "trakt")                                        # a removal travels too
        self.settle()
        self.assertEqual(self.keys(self.phone)["trakt"], {})

    def test_youtube_channels_and_follows_travel_and_settle(self):
        from watchtracker import yt_sync
        uc, pl = "UC" + "a" * 22, "PL" + "b" * 20
        d = yt_sync.load(self.pc.web)
        yt_sync.put(d, "subs", uc, {"title": "TVF", "added": 1})
        yt_sync.put(d, "follows", pl, {"title": "Kota Factory", "added": 1})
        yt_sync.save(self.pc.web, d)
        self.settle()
        p = yt_sync.load(self.phone.web)
        self.assertEqual((list(p["subs"]), list(p["follows"])), ([uc], [pl]))
        n = self.shared.writes
        self.settle()
        self.assertEqual(self.shared.writes, n)                       # nothing more to say: no writes
        time.sleep(0.01)
        yt_sync.drop(p, "subs", uc)                                   # removed on the phone
        yt_sync.save(self.phone.web, p)
        self.settle()
        self.assertEqual((yt_sync.load(self.pc.web)["subs"], list(yt_sync.load(self.pc.web)["follows"])), ({}, [pl]))

    def test_connections_a_version_without_them_passed_over_are_picked_up(self):
        catalog_keys.save(self.pc.web, "trakt", "client_id", "b" * 64)
        self.pc.sync()
        name = next(n for n in self.shared.files if ".state." in n)
        with transaction(self.phone.conn):
            kv_set(self.phone.conn, sync.SEEN + name, self.shared.list()[name])
        self.phone.sync()
        self.assertEqual(self.keys(self.phone), {"trakt": {"client_id": "b" * 64}})

    def test_a_key_that_is_not_one_is_not_kept(self):
        catalog_keys.merge(self.phone.web, {"trakt": {"client_id": "../x", "at": 5}, "other": {"at": 9}})
        self.assertEqual(self.keys(self.phone), {"trakt": {}})

    def test_offline_then_back(self):
        self.shared.offline = True
        self.pc.watch(end=600)
        with self.assertRaises(sync.SyncError):
            self.pc.sync()
        self.assertEqual(self.pc.progress(FILM)["session_count"], 1)
        self.shared.offline = False
        self.settle()
        self.assertIsNotNone(self.phone.progress(FILM))

    def test_damaged_file_stops_nothing(self):
        self.pc.watch(end=600)
        self.pc.sync()
        self.shared.files["0123456789ab.2026-01.json.gz"] = b"not gzip"
        self.shared.files["0123456789ac.state.json.gz"] = sync.pack(
            {"id": "0123456789ac", "name": "x", "platform": "pc"}, "state", {"marks": {"a": {"media": {"key": "k"}}}})
        self.shared.files["holiday.jpg"] = b"?"
        with self.assertLogs("watchtracker.sync", "WARNING"):
            r = self.phone.sync()
        self.assertEqual(len(r["skipped"]), 2)
        self.assertIsNotNone(self.phone.progress(FILM))
        self.assertIsNone(self.phone.media("k"))

    def test_interrupted_upload_is_made_up(self):
        self.pc.watch(end=600)
        real, n = self.shared.write, []

        def breaks(name, data):
            n.append(name)
            if len(n) == 2:
                raise sync.SyncError("lost", "offline")
            real(name, data)
        with mock.patch.object(self.shared, "write", breaks), self.assertRaises(sync.SyncError):
            self.pc.sync()
        self.settle()
        self.assertEqual(self.pc.picture(), self.phone.picture())

    def test_restored_backup_gets_its_history_back(self):
        self.pc.watch(end=600)
        self.pc.sync()
        old = Dev("PC", self.shared)                     # the same device with an empty database
        old.dev = dict(self.pc.dev)
        old.sync()
        self.assertAlmostEqual(old.progress(FILM)["resume_position"], 600, delta=1)
        old.sync()
        self.settle(old, self.phone)
        self.assertAlmostEqual(self.phone.progress(FILM)["resume_position"], 600, delta=1)

    def test_any_order_same_result(self):
        for seed in (7, 8, 9, 10):
            with self.subTest(seed=seed):
                self._random_story(seed)

    def _random_story(self, seed):
        shared = Shared()
        rnd = random.Random(seed)
        devs = [Dev(n, shared) for n in ("PC", "Phone", "TV")]
        t = int(time.time() * 1000) - 40 * HOUR
        for step in range(45):
            d = rnd.choice(devs)
            t += HOUR // 2
            what = rnd.random()
            if what < 0.55:
                a = rnd.choice([0, 300, 600])
                d.watch(str(rnd.randint(1, 3)), start=a, end=a + rnd.choice([60, 300, 600]), t0=t)
            elif what < 0.65:
                m = d.conn.execute("SELECT media_id FROM playback_session ORDER BY started_at LIMIT 1").fetchone()
                if m:
                    with mock.patch.object(lib, "now_ms", lambda: t + 1):        # the story's clock
                        lib.remove_from_history(d.conn, d.cfg, m[0])
            elif what < 0.75:
                lib.watchlist_add(d.conn, f"Title {rnd.randint(1, 3)}", 
                                  identity_key=f"moviebox:moviebox:{rnd.randint(5, 7)}")
            if rnd.random() < 0.5:
                rnd.choice(devs).sync()
        for _ in range(4):
            rnd.shuffle(devs)
            for d in devs:
                d.sync()
        pics = [d.picture()[:2] for d in devs]
        self.assertEqual(pics[0], pics[1])
        self.assertEqual(pics[0], pics[2])
        self.assertEqual(len({len(lib.watchlist_list(d.conn)) for d in devs}), 1)
        self.assertTrue(all(d.sync()["pushed"] == 0 for d in devs))

    def test_copied_folder_becomes_its_own_device(self):
        f = sync.folder(self.pc.env.paths) / "device.json"
        sync.write_json(f, {**json.loads(f.read_text("utf-8")), "host": "ANOTHER-PC"})
        self.assertNotEqual(sync.device(self.pc.env.paths)["id"], self.pc.dev["id"])


class FakeGoogle:
    """The parts of OAuth and Drive v3 the app uses."""

    def __init__(self):
        self.files, self.n, self.tokens, self.revoked, self.calls = {}, 0, set(), False, []
        self.codes = {}

    def __call__(self, url, *, method="GET", headers=None, data=None):
        self.calls.append((method, url))
        u = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        if url == sync_drive.TOKEN:
            f = dict(urllib.parse.parse_qsl(data.decode()))
            if f["grant_type"] == "authorization_code":
                want = self.codes[f["code"]]
                import base64
                got = base64.urlsafe_b64encode(hashlib.sha256(f["code_verifier"].encode()).digest()).rstrip(b"=").decode()
                assert got == want["code_challenge"] and f["redirect_uri"] == want["redirect_uri"]
                return json.dumps({"access_token": "x", "refresh_token": "refresh-token-1", "scope": sync_drive.SCOPE}).encode(), {}
            if self.revoked:
                raise sync.SyncError("ended", "expired")
            t = f"t{len(self.tokens)}"
            self.tokens.add(t)
            self.valid = t
            return json.dumps({"access_token": t, "expires_in": 3600}).encode(), {}
        if headers["Authorization"] != f"Bearer {self.valid}":
            raise sync.SyncError("401", "unauthorized")
        date = {"Date": "Sun, 13 Dec 2026 10:00:00 GMT"}
        if method == "GET" and u.path.endswith("/files"):
            assert q["spaces"] == "appDataFolder"
            return json.dumps({"files": [{"id": i, "name": n, "md5Checksum": hashlib.md5(d).hexdigest(),
                                          "modifiedTime": f"{v:09d}"} for i, (n, d, v) in self.files.items()]}).encode(), date
        self.n += 1
        fid = u.path.rsplit("/", 1)[1]
        if method == "GET":
            return self.files[fid][1], date
        if method == "DELETE":
            del self.files[fid]
            return b"", date
        if method == "PATCH":
            self.files[fid] = (self.files[fid][0], data, self.n)
            return b"{}", date
        mark = re.search("boundary=(.*)", headers["Content-Type"]).group(1).encode()
        _, meta, media, _ = data.split(b"--" + mark)
        meta = json.loads(meta.split(b"\r\n\r\n", 1)[1])
        assert meta["parents"] == ["appDataFolder"]
        self.files[f"id{self.n}"] = (meta["name"], media.split(b"\r\n\r\n", 1)[1][:-2], self.n)
        return json.dumps({"id": f"id{self.n}"}).encode(), date


ACC = {"client_id": "1234567890-abc.apps.googleusercontent.com", "client_secret": "GOCSPX-abcdefghij",
       "refresh_token": "1//refresh-token-value"}


class Google(unittest.TestCase):
    def setUp(self):
        self.g = FakeGoogle()

    def drive(self):
        return sync_drive.Drive(ACC, self.g)

    def test_two_devices_over_drive(self):
        pc, phone = Dev("PC", self.drive()), Dev("Phone", self.drive())
        pc.watch(end=600)
        for d in (pc, phone, pc, phone):
            d.sync()
        self.assertEqual(pc.picture(), phone.picture())
        pc.watch(start=600, end=650, t0=int(time.time() * 1000) - 60_000)
        pc.sync(), phone.sync()
        self.assertAlmostEqual(phone.progress(FILM)["resume_position"], 650, delta=1)
        self.assertEqual(len(self.g.files), 3)              # replaced in place, not piled up
        n = len(self.g.calls)
        phone.sync()
        self.assertEqual(len(self.g.calls) - n, 1)          # nothing new: one listing

    def test_renews_a_refused_token_once(self):
        d = self.drive()
        d.list()
        self.g.valid = "something else"
        self.assertEqual(d.list(), {})
        self.g.revoked, self.g.valid = True, "again"
        with self.assertRaises(sync.SyncError) as e:
            d.list()
        self.assertEqual(e.exception.code, "expired")

    def test_doubled_upload_is_cleaned_up(self):
        d = self.drive()
        d.list()
        d.write("a", b"old")
        d._ids.clear()
        d.write("a", b"new")
        fresh = self.drive()
        self.assertEqual(fresh.list(), {"a": hashlib.md5(b"new").hexdigest()})
        self.assertEqual(fresh.read("a"), b"new")
        self.assertEqual(len(self.g.files), 1)

    def test_pairing(self):
        a, b = tracker_env("sync-pair-a"), tracker_env("sync-pair-b")
        sync.write_json(sync_drive._account_file(a.paths), ACC)
        code = sync_drive.pair_code(a.paths)
        self.assertLess(len(code), 600)                     # has to fit a QR code a phone can read
        with mock.patch.object(sync_drive, "_request", self.g):
            sync_drive.pair(b.paths, " " + code[:40] + "\n" + code[40:])
            self.assertEqual(sync_drive.account(b.paths), ACC)
            for bad in ("", "hello", code[:60], "WTSYNC1:!!!!", code.replace("WTSYNC1", "WTSYNC2")):
                with self.assertRaises(sync.SyncError) as e:
                    sync_drive.pair(b.paths, bad)
                self.assertEqual(e.exception.code, "bad_code")

    def test_sign_in(self):
        env = tracker_env("sync-signin")
        with self.assertRaises(sync.SyncError) as e:
            sync_drive.sign_in(env.paths)
        self.assertEqual(e.exception.code, "no_client")
        (env.paths.data / "rclone").mkdir()
        (env.paths.data / "rclone" / "rclone.conf").write_text(
            f"[wtdrive]\ntype = drive\nclient_id = {ACC['client_id']}\nclient_secret = {ACC['client_secret']}\n", "utf-8")
        done = []
        with mock.patch.object(sync_drive, "_request", self.g):
            url = sync_drive.sign_in(env.paths, on_done=lambda: done.append(1))
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            self.assertEqual((q["scope"], q["access_type"]), (sync_drive.SCOPE, "offline"))
            self.assertTrue(q["redirect_uri"].startswith("http://127.0.0.1:"))
            self.g.codes["c0de"] = q
            with self.assertRaises(urllib.error.HTTPError):       # somebody else's answer
                urllib.request.urlopen(q["redirect_uri"] + "?code=c0de&state=wrong")
            self.assertFalse(sync_drive.connected(env.paths))
            page = urllib.request.urlopen(q["redirect_uri"] + "?" + urllib.parse.urlencode(
                {"code": "c0de", "state": q["state"]})).read().decode()
        self.assertIn("connected", page)
        self.assertEqual(sync_drive.account(env.paths)["refresh_token"], "refresh-token-1")
        self.assertEqual((done, sync_drive.flow_status()), ([1], {"signing_in": False, "sign_in_error": None}))


class Running(unittest.TestCase):
    def test_loop_publishes_soon_after_a_stop(self):
        import threading
        shared = Shared()
        pc = Dev("PC", shared)
        sync.write_json(sync_drive._account_file(pc.env.paths), ACC)
        stop = threading.Event()
        with mock.patch.object(sync, "LOCAL_CHECK_S", 0.05), mock.patch.object(sync_drive, "transport", lambda p: shared):
            th = threading.Thread(target=sync.loop, args=(pc.env.paths, pc.cfg, stop), daemon=True)
            th.start()
            end = time.time() + 5
            while not shared.files and time.time() < end:
                time.sleep(0.02)
            n = shared.writes
            pc.watch(end=600)
            while shared.writes == n and time.time() < end:
                time.sleep(0.02)
            stop.set()
            th.join(5)
        self.assertGreater(shared.writes, n)
        self.assertIsNone(sync.status(pc.env.paths)["error"])

    def test_open_pages_are_told_when_something_arrived(self):
        shared = Shared()
        pc, phone = Dev("PC", shared), Dev("Phone", shared)
        sync.sync_now(pc.env.paths, pc.cfg, shared)
        self.assertIsNone(sync.status(pc.env.paths)["changed_at"])
        phone.watch(end=600)
        phone.sync()
        sync.sync_now(pc.env.paths, pc.cfg, shared)
        at = sync.status(pc.env.paths)["changed_at"]
        self.assertIsNotNone(at)
        sync.sync_now(pc.env.paths, pc.cfg, shared)                       # a round with nothing new
        self.assertEqual(sync.status(pc.env.paths)["changed_at"], at)


if __name__ == "__main__":
    unittest.main()
