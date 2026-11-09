"""The website's API against a scratch tracker: real numbers out, writes only
through the library functions, and never a second progress writer."""

import hashlib
import sqlite3
import unittest

from tests.web.common import client, make_app, post, seeded_env
from watchtracker import library as lib

# Fields the frontend reads (web/src/api.ts: Item). A rename here breaks the UI.
ITEM_KEYS = {"id", "label", "title", "kind", "category", "year", "season", "episode", "parent_id", "origin", "provider",
             "provisional", "duration", "resume_position", "resume_target", "progress", "coverage_seconds", "coverage",
             "watched", "completion_count", "status", "last_watched_at", "viewing_seconds", "session_count",
             "source_app", "play", "show", "artwork", "backdrop", "thumb", "group", "copies",
             "frame", "work_id"}                         # film pages (schema v3 works)
PROGRESS_TABLES = ("playback_session", "media_progress", "session_segment", "session_event", "imported_progress",
                   "player_instance", "spool_file")


def table_digest(conn, tables, ignore=("updated_at",)) -> dict:
    """Hash of every row; bookkeeping timestamps (updated_at) are left out, so a
    recompute that changes no value compares equal."""
    out = {}
    for t in tables:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({t})") if r[1] not in ignore]
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM {t} ORDER BY rowid").fetchall()
        out[t] = hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest()
    return out


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env, cls.ids = seeded_env("web-api")
        cls.app = make_app(cls.env)
        cls.c = client(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.app.jobs.stop()
        cls.env.close()

    def get(self, path):
        r = self.c.get(path)
        self.assertEqual(r.status_code, 200, f"{path}: {r.text}")
        return r.json()

    def test_home_uses_tracker_data(self):
        h = self.get("/api/v1/home")
        resumable = lib.resumable(self.env.conn, self.env.cfg, limit=12)
        self.assertEqual([i["id"] for i in h["continue"]], [r["id"] for r in resumable])
        self.assertEqual(h["totals"]["sessions"], lib.stats(self.env.conn, "all")["sessions"])
        for i in h["continue"] + h["recent"]:
            self.assertEqual(set(i), ITEM_KEYS)

    def test_history_numbers_are_the_trackers(self):
        items = self.get("/api/v1/history?limit=50")["items"]
        rows = {r["id"]: r for r in lib.history(self.env.conn, self.env.cfg, limit=50)}
        self.assertEqual({i["id"] for i in items}, set(rows))
        clip = next(i for i in items if i["id"] == self.ids["clip"])
        r = rows[self.ids["clip"]]
        self.assertAlmostEqual(clip["resume_target"], 21.3, places=3)
        self.assertEqual(clip["viewing_seconds"], r["total_active_seconds"])
        self.assertEqual(clip["coverage_seconds"], r["coverage_seconds"])
        self.assertEqual(clip["origin"], "local")
        self.assertEqual(clip["play"], {"web": True, "reason": None})
        anime = next(i for i in items if i["id"] == self.ids["anime"])
        self.assertEqual((anime["origin"], anime["episode"], anime["play"]["web"]), ("anime", 3.0, True))   # Phase 2
        self.assertEqual(self.get("/api/v1/history?type=anime")["items"][0]["id"], self.ids["anime"])
        self.assertEqual(self.c.get("/api/v1/history?type=bogus").status_code, 400)

    def test_sessions_stats_search_media(self):
        s = self.get("/api/v1/sessions?limit=10")["items"]
        self.assertEqual(len(s), 3)
        st = self.get("/api/v1/stats?period=all")
        self.assertEqual(st["sessions"], 3)
        self.assertTrue(all("origin" in t for t in st["top_titles"]))
        self.assertEqual(self.c.get("/api/v1/stats?period=decade").status_code, 400)
        hits = self.get("/api/v1/search?q=one%20piece")["items"]
        self.assertEqual(hits[0]["origin"], "anime")
        d = self.get(f"/api/v1/media/{self.ids['clip']}")
        self.assertEqual(len(d["sessions"]), 1)
        self.assertEqual(d["coverage_intervals"], [[0.0, 21.3]])
        self.assertEqual(self.c.get("/api/v1/media/99999").status_code, 404)

    def test_reads_never_write(self):
        conn = self.env.conn
        before = table_digest(conn, PROGRESS_TABLES + ("media", "watchlist", "completion"))
        for p in ("/api/v1/home", "/api/v1/continue", "/api/v1/history", "/api/v1/sessions", "/api/v1/stats",
                  f"/api/v1/media/{self.ids['clip']}", "/api/v1/watchlist", "/api/v1/now-playing",
                  "/api/v1/diagnostics", "/api/v1/search?q=clip"):
            self.get(p)
        self.assertEqual(table_digest(conn, PROGRESS_TABLES + ("media", "watchlist", "completion")), before)
        # The read connections are query-only at the SQLite level.
        with self.app.ro() as ro:
            with self.assertRaises(sqlite3.OperationalError):
                ro.execute("UPDATE media_progress SET resume_position = 0")

    def test_writes_go_through_the_library_only(self):
        conn = self.env.conn
        progress_before = table_digest(conn, PROGRESS_TABLES)
        r = post(self.c, "/api/v1/watchlist", {"title": "Perfect Blue", "note": "next"})
        self.assertEqual(r.status_code, 201, r.text)
        r2 = post(self.c, "/api/v1/watchlist", {"media_id": self.ids["clip"]})
        self.assertEqual(r2.status_code, 201)
        wl = self.get("/api/v1/watchlist")["items"]
        self.assertEqual([w["title"] for w in wl][-2:], ["Perfect Blue", wl[-1]["title"]])
        self.assertEqual(wl[-1]["item"]["id"], self.ids["clip"])
        self.assertEqual(post(self.c, f"/api/v1/watchlist/{r.json()['id']}/remove", {}).status_code, 200)
        self.assertEqual(post(self.c, f"/api/v1/watchlist/{r.json()['id']}/remove", {}).status_code, 404)
        self.assertEqual(post(self.c, "/api/v1/watchlist", {"title": ""}).status_code, 400)
        self.assertEqual(post(self.c, "/api/v1/watchlist", {"title": "x", "rating": 5}).status_code, 400)
        self.assertEqual(post(self.c, "/api/v1/watchlist", {"media_id": 99999}).status_code, 404)
        # Manual "watched": a completion row with source=user, removable; tracked sessions untouched.
        mid = self.ids["missing"]
        self.assertEqual(post(self.c, f"/api/v1/media/{mid}/watched", {"watched": True}).status_code, 200)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM completion WHERE media_id=? AND source='user'",
                                      (mid,)).fetchone()[0], 1)
        self.assertTrue(self.get(f"/api/v1/media/{mid}")["watched"])
        self.assertEqual(post(self.c, f"/api/v1/media/{mid}/watched", {"watched": False}).status_code, 200)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM completion WHERE media_id=?", (mid,)).fetchone()[0], 0)
        self.assertEqual(post(self.c, f"/api/v1/media/{mid}/watched", {"watched": "yes"}).status_code, 400)
        # Sessions, positions, segments and ingestion state are exactly as before.
        after = table_digest(conn, PROGRESS_TABLES)
        self.assertEqual({k: v for k, v in after.items() if k != "media_progress"},
                         {k: v for k, v in progress_before.items() if k != "media_progress"})
        # media_progress was recomputed by the library (manual mark added, then removed): every value is
        # as before; only its updated_at bookkeeping timestamp moved.
        self.assertEqual(after["media_progress"], progress_before["media_progress"])

    def test_diagnostics(self):
        d = self.get("/api/v1/diagnostics")
        self.assertEqual(d["server"]["bind"], "127.0.0.1")
        self.assertEqual(d["counts"]["playback_session"], 3)


if __name__ == "__main__":
    unittest.main()
