"""Remove from History (POST /api/v1/media/<id>/remove).

  * a film goes with every source's copy (MovieBox + 4KHDHub): History, Continue
    watching, Home, title-page state, resume point and statistics no longer show it;
    other titles are untouched
  * an episode goes alone (with its copies), the rest of the show stays; show=true
    removes the whole show from every source
  * media / identity records, the watchlist entry and artwork stay; watching
    again starts a fresh history
  * a verified backup is made first; a title that is playing is refused; a
    database failure answers an error and changes nothing
  * the security envelope applies (no session or no CSRF header: refused)
"""

import sqlite3
import unittest
from pathlib import Path
from unittest import mock

from tests.web import test_web_works as tw
from tests.web.common import GOOD, client, post
from watchtracker import library as lib

MB, HUB = tw.MB, tw.HUB


class Remove(tw.WorksBase):
    def remove(self, media_id, body=None, status=200):
        r = post(self.c, f"/api/v1/media/{media_id}/remove", body or {})
        self.assertEqual(r.status_code, status, r.text)
        return r.json()

    def sessions_of(self, *ids):
        q = ",".join("?" * len(ids))
        return self.env.one(f"SELECT COUNT(*) FROM playback_session WHERE media_id IN ({q})", ids)[0]

    def test_film_goes_from_every_source_and_every_list(self):
        old = self.watch(MB, "359", "Backrooms", 2026, 60, ago_min=50)
        new = self.watch(HUB, "/backrooms-movie-7787/", "Backrooms", 2026, 90, ago_min=20)
        keep = self.watch(MB, "241", "The Odyssey", 2026, 200, ago_min=10)
        self.app._watchlist_write({}, None, {"identity_key": f"moviebox:{MB}:359", "title": "Backrooms",
                                             "kind": "movie", "year": 2026, "found_in": MB, "artwork_url": None})
        self.app.artwork.remember(f"moviebox:{MB}:359", "https://pbcdn.aoneroom.com/image/b.jpg")
        stats_before = self.get("/api/v1/stats")
        r = self.remove(new)                                        # from the 4KHDHub copy's History row
        self.assertEqual((r["ok"], r["sources"], r["sessions"], r["whole_show"]), (True, 2, 2, False))
        self.assertTrue(Path(r["backup"]).exists())
        self.assertEqual(self.sessions_of(old, new), 0)
        home = self.get("/api/v1/home")
        for rail in ("continue", "recent"):
            self.assertEqual(self.of(home[rail], "Backrooms"), [], rail)
        self.assertEqual(self.of(self.get("/api/v1/continue")["items"], "Backrooms"), [])
        self.assertEqual(self.of(self.get("/api/v1/history")["items"], "Backrooms"), [])
        self.assertEqual([s for s in self.get("/api/v1/sessions")["items"] if "Backrooms" in (s["label"] or "")], [])
        self.assertEqual(self.app._video_states(MB, "359"), {})
        self.assertFalse(self.app._video_resume(f"moviebox:{MB}:359"))           # starts at 0:00
        stats = self.get("/api/v1/stats")
        self.assertEqual(stats["sessions"], stats_before["sessions"] - 2)
        self.assertAlmostEqual(stats["viewing_seconds"], stats_before["viewing_seconds"] - 150, delta=3)
        self.assertFalse([t for t in stats["top_titles"] if "Backrooms" in t["label"]])
        # unrelated viewing, and everything that is not viewing history, stays
        self.assertEqual(self.sessions_of(keep), 1)
        self.assertEqual(len(self.of(self.get("/api/v1/continue")["items"], "The Odyssey")), 1)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM media WHERE id IN (?, ?)", (old, new))[0], 2)
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM media_external_id WHERE media_id IN (?, ?)",
                                      (old, new))[0], 2)
        wl = self.get("/api/v1/watchlist")["items"]
        self.assertEqual([(w["title"], w["watched"]) for w in wl], [("Backrooms", False)])
        self.assertIsNotNone(self.app.artwork.lookup(f"moviebox:{MB}:359"))
        self.assertEqual(self.get(f"/api/v1/media/{old}")["session_count"], 0)
        # watched again: a fresh history, counted from zero
        again = self.watch(HUB, "/backrooms-movie-7787/", "Backrooms", 2026, 40, ago_min=1)
        hist = self.of(self.get("/api/v1/history")["items"], "Backrooms")
        self.assertEqual([(h["id"], h["session_count"], h["copies"]) for h in hist], [(again, 1, [])])

    def test_episode_alone_or_the_whole_show(self):
        mb1 = self.watch(MB, "203", "Game of Thrones", 2011, 120, dur=3600, season=1, episode=1, ago_min=50)
        hub1 = self.watch(HUB, "/game-of-thrones-series-487/", "Game of Thrones", 2019, 400, dur=3600,
                          season=1, episode=1, ago_min=20)
        mb2 = self.watch(MB, "203", "Game of Thrones", 2011, 60, dur=3600, season=1, episode=2, ago_min=40)
        r = self.remove(hub1)
        self.assertEqual((r["sessions"], r["whole_show"], sorted(r["media_ids"])), (2, False, sorted([mb1, hub1])))
        hist = self.of(self.get("/api/v1/history")["items"], "Game of Thrones")
        self.assertEqual([h["id"] for h in hist], [mb2])            # S01E02 is still there
        self.assertEqual([i["id"] for i in self.of(self.get("/api/v1/continue")["items"], "Game of Thrones")], [mb2])
        self.assertNotIn("s1e1", self.app._video_states(HUB, "/game-of-thrones-series-487/"))
        r = self.remove(mb2, {"show": True})
        self.assertEqual((r["whole_show"], r["sessions"], r["sources"]), (True, 1, 2))
        self.assertEqual(self.of(self.get("/api/v1/history")["items"], "Game of Thrones"), [])
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM media WHERE title='Game of Thrones'")[0], 5)

    def test_other_origins_remove_their_own_records(self):
        r = self.remove(self.ids["anime"])                          # an anime-sh episode (no app store here)
        self.assertEqual(r["sessions"], 1)
        self.assertEqual([i for i in self.get("/api/v1/history")["items"] if i["id"] == self.ids["anime"]], [])
        self.assertEqual(self.remove(self.ids["clip"])["sessions"], 1)   # a local file
        self.assertEqual(self.remove(999999, status=404)["error"]["code"], "not_found")
        self.assertEqual(self.remove(self.ids["missing"], {"show": "yes"}, status=400)["error"]["code"], "bad_request")

    def test_a_playing_title_is_refused(self):
        mid = self.watch(MB, "359", "Backrooms", 2026, 60)
        self.env.conn.execute("UPDATE playback_session SET state='active' WHERE media_id=?", (mid,))
        self.assertEqual(self.remove(mid, status=409)["error"]["code"], "playing")
        self.assertEqual(self.sessions_of(mid), 1)

    def test_a_database_failure_is_reported_and_changes_nothing(self):
        old = self.watch(MB, "359", "Backrooms", 2026, 60, ago_min=50)
        new = self.watch(HUB, "/backrooms-movie-7787/", "Backrooms", 2026, 90, ago_min=20)
        real = lib._delete_viewing

        def broken(conn, ids):
            real(conn, ids)
            raise sqlite3.OperationalError("database is locked")
        with mock.patch.object(lib, "_delete_viewing", broken):
            r = self.remove(new, status=503)
        self.assertEqual(r["error"]["code"], "busy")
        self.assertEqual(self.sessions_of(old, new), 2)
        self.assertEqual(len(self.of(self.get("/api/v1/history")["items"], "Backrooms")), 1)

    def test_needs_a_session_and_the_csrf_header(self):
        mid = self.watch(MB, "359", "Backrooms", 2026, 60)
        anon = client(self.app, login=False)
        self.assertEqual(post(anon, f"/api/v1/media/{mid}/remove", {}).status_code, 401)
        no_csrf = {k: v for k, v in GOOD.items() if k != "X-WT"}
        self.assertEqual(post(self.c, f"/api/v1/media/{mid}/remove", {}, headers=no_csrf).status_code, 403)
        self.assertEqual(self.c.get(f"/api/v1/media/{mid}/remove").status_code, 405)
        self.assertEqual(self.sessions_of(mid), 1)


if __name__ == "__main__":
    unittest.main()
