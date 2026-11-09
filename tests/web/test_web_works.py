"""The same film / show watched from MovieBox and 4KHDHub is one title on the website.

  * Home, Continue watching, History, search and statistics list it once: its
    most recently watched copy, with the other copies under "copies"
  * History adds up viewing time, sessions and completions of the copies
  * a film finished on one source leaves Continue watching, even though the
    other source's copy stopped part-way
  * title pages show progress recorded on the other source ("elsewhere") and
    Play resumes from the newest copy - also on a source never played before
  * the watchlist does not take a second source's copy of an entry
  * a copy without artwork borrows the other's poster; images come in CDN sizes
  * nothing is merged: each record keeps its sessions and identity
No network: MovieBox sessions are fed to the ingester like the mpv script writes them.
"""

import time
import unittest

from tests.unit.test_ingest import Spool
from tests.web.common import client, make_app, seeded_env
from watchweb.images import Images, sized

MB, HUB = "moviebox", "fourkhdhub"
NOW = int(time.time() * 1000)


class WorksBase(unittest.TestCase):
    """A seeded tracker + website, and MovieBox sessions on demand (no tests of its own)."""

    def setUp(self):
        self.env, self.ids = seeded_env(f"web-works-{self._testMethodName[:28]}")
        self.addCleanup(self.env.close)
        self.app = make_app(self.env)
        self.addCleanup(self.app.jobs.stop)
        self.c = client(self.app)
        self.n = 0

    def watch(self, provider, subject, title, year, upto, *, dur=1200.0, season=0, episode=0, ago_min=30):
        self.n += 1
        sp = Spool(self.env, src="moviebox", launcher="moviebox", pid=5000 + self.n, t0=NOW - ago_min * 60_000)
        ident = {"src": "moviebox", "provider": provider, "subject_id": subject, "title": title,
                 "release_year": str(year), "stype": 2 if season else 1, "season": season, "episode": episode}
        s = sp.session("https://cdn.example/v.mp4", dur=dur, ident=ident)
        sp.play(s, 0, upto, dur=dur)
        sp.end(s, "eof" if upto >= dur else "quit", upto, dur)
        sp.bye()
        self.env.ingest()
        key = f"moviebox:{provider}:{subject}" + (f":s{season}e{episode}" if season else "")
        return self.env.one("SELECT id FROM media WHERE identity_key=?", (key,))[0]

    def get(self, path):
        r = self.c.get(path)
        self.assertEqual(r.status_code, 200, f"{path}: {r.text}")
        return r.json()

    def of(self, items, title):
        return [i for i in items if (i["show"]["title"] if i["kind"] == "episode" else i["title"]) == title]


class Works(WorksBase):
    def test_one_title_across_sources_everywhere(self):
        old = self.watch(MB, "359", "Backrooms", 2026, 60, ago_min=50)
        new = self.watch(HUB, "/backrooms-movie-7787/", "Backrooms", 2026, 90, ago_min=20)
        home = self.get("/api/v1/home")
        cont = self.of(home["continue"], "Backrooms")
        self.assertEqual([i["id"] for i in cont], [new])                    # the newest copy leads
        self.assertEqual(cont[0]["provider"], HUB)
        self.assertAlmostEqual(cont[0]["resume_target"], 90, delta=1.5)
        self.assertEqual([(c["media_id"], c["provider"]) for c in cont[0]["copies"]], [(old, MB)])
        self.assertEqual(self.of(home["recent"], "Backrooms"), [])          # already in Continue watching
        self.assertEqual(len(self.of(self.get("/api/v1/continue")["items"], "Backrooms")), 1)
        hist = self.of(self.get("/api/v1/history")["items"], "Backrooms")
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["session_count"], 2)                       # both copies' sessions
        self.assertAlmostEqual(hist[0]["viewing_seconds"], 150, delta=3)
        self.assertEqual(len(self.get("/api/v1/history?incomplete=1&type=movie")["items"]), 2)  # + Missing Film
        self.assertEqual(len([i for i in self.get("/api/v1/search?q=backrooms")["items"]]), 1)
        top = [t for t in self.get("/api/v1/stats")["top_titles"] if "Backrooms" in t["label"]]
        self.assertEqual(len(top), 1)
        self.assertAlmostEqual(top[0]["active_seconds"], 150, delta=3)
        detail = self.get(f"/api/v1/media/{old}")
        self.assertEqual([c["media_id"] for c in detail["copies"]], [new])
        self.assertEqual(detail["session_count"], 1)                        # records are not merged
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM media WHERE merged_into IS NOT NULL")[0], 0)

    def test_remakes_and_other_titles_stay_apart(self):
        self.watch(MB, "1", "The Lion King", 1994, 60)
        self.watch(HUB, "/the-lion-king-movie-1/", "The Lion King", 2019, 60)
        self.assertEqual(len(self.of(self.get("/api/v1/continue")["items"], "The Lion King")), 2)

    def test_finished_on_another_source_leaves_continue_watching(self):
        self.watch(MB, "624", "Moana", 2026, 300, ago_min=60)              # stopped part-way
        self.watch(HUB, "/moana-movie-8014/", "Moana", 2026, 1200, ago_min=25)   # finished later
        self.assertEqual(self.of(self.get("/api/v1/continue")["items"], "Moana"), [])
        hist = self.of(self.get("/api/v1/history")["items"], "Moana")
        self.assertEqual(len(hist), 1)
        self.assertTrue(hist[0]["watched"])
        self.assertEqual(self.of(self.get("/api/v1/history?incomplete=1")["items"], "Moana"), [])

    def test_series_episode_across_sources_and_title_state(self):
        mb = self.watch(MB, "203", "Game of Thrones", 2011, 120, dur=3600, season=1, episode=1, ago_min=50)
        hub = self.watch(HUB, "/game-of-thrones-series-487/", "Game of Thrones", 2019, 400, dur=3600,
                         season=1, episode=1, ago_min=20)
        self.watch(MB, "203", "Game of Thrones", 2011, 60, dur=3600, season=1, episode=2, ago_min=40)
        home = self.get("/api/v1/home")
        self.assertEqual([i["id"] for i in self.of(home["continue"], "Game of Thrones")], [hub])  # one per show
        hist = self.of(self.get("/api/v1/history")["items"], "Game of Thrones")
        self.assertEqual(sorted(i["episode"] for i in hist), [1, 2])        # one row per episode
        e1 = next(i for i in hist if i["episode"] == 1)
        self.assertEqual((e1["id"], [c["media_id"] for c in e1["copies"]]), (hub, [mb]))
        st = self.app._video_states(MB, "203")
        self.assertEqual((st["s1e1"]["media_id"], st["s1e1"]["elsewhere"]), (hub, HUB))   # newer elsewhere
        self.assertIsNone(st["s1e2"]["elsewhere"])
        self.assertAlmostEqual(self.app._video_resume("moviebox:moviebox:203:s1e1"), 400, delta=1.5)
        self.assertAlmostEqual(self.app._video_resume("moviebox:fourkhdhub:/game-of-thrones-series-487/:s1e2"),
                               60, delta=1.5)

    def test_resume_on_a_source_never_played(self):
        self.watch(MB, "241", "The Odyssey", 2026, 200)
        meta = {"title": "The Odyssey", "year": 2026, "series": False}
        key = "moviebox:fourkhdhub:/the-odyssey-movie-9/"
        self.assertAlmostEqual(self.app._video_resume(key, meta), 200, delta=1.5)
        self.assertEqual(self.app._video_states(HUB, "/the-odyssey-movie-9/", meta)["movie"]["elsewhere"], MB)
        self.assertIsNone(self.app._video_resume(key, {**meta, "year": 1997}))       # another film
        self.assertEqual(self.app._video_states(HUB, "/the-odyssey-movie-9/", {**meta, "year": 1997}), {})

    def test_watchlist_takes_one_copy_of_a_title(self):
        self.watch(MB, "359", "Backrooms", 2026, 60)
        meta = lambda p, s, y=2026: {"identity_key": f"moviebox:{p}:{s}", "title": "Backrooms", "kind": "movie",  # noqa: E731
                                     "year": y, "found_in": p, "artwork_url": None}
        status, first = self.app._watchlist_write({}, None, meta(MB, "359"))
        self.assertEqual(status, 201)
        status, again = self.app._watchlist_write({}, None, meta(HUB, "/backrooms-movie-7787/"))
        self.assertEqual((status, again["id"], again["existing"]), (200, first["id"], True))
        status, _ = self.app._watchlist_write({}, None, meta(HUB, "/backrooms-movie-1/", 1990))
        self.assertEqual(status, 201)                                       # same name, other film

    def test_a_copy_without_artwork_borrows_the_others(self):
        self.watch(MB, "359", "Backrooms", 2026, 60, ago_min=50)
        new = self.watch(HUB, "/backrooms-movie-7787/", "Backrooms", 2026, 90, ago_min=20)
        poster = "https://pbcdn.aoneroom.com/image/2026/10/05/backrooms.jpg"
        self.app.artwork.remember(f"moviebox:{MB}:359", poster)
        it = next(i for i in self.get("/api/v1/continue")["items"] if i["id"] == new)
        for field, width in (("artwork", 342), ("backdrop", 780), ("thumb", 185)):
            self.assertTrue(it[field].startswith("/api/v1/img/"), it)
            self.assertEqual(self.app.images.url_of(it[field]), f"{poster}?x-oss-process=image/resize,w_{width}")


class Sizes(unittest.TestCase):
    def test_cdn_renditions(self):
        tmdb = "https://image.tmdb.org/t/p/w500/abc.jpg"
        self.assertEqual(sized(tmdb, 185), "https://image.tmdb.org/t/p/w185/abc.jpg")
        self.assertEqual(sized(tmdb, 300), "https://image.tmdb.org/t/p/w342/abc.jpg")
        self.assertEqual(sized("https://image.tmdb.org/t/p/original/abc.jpg", 2000), "https://image.tmdb.org/t/p/w780/abc.jpg")
        oss = "https://pbcdn.aoneroom.com/image/2026/x.jpg"
        once = sized(oss, 342)
        self.assertEqual(once, oss + "?x-oss-process=image/resize,w_342")
        self.assertEqual(sized(once, 185), oss + "?x-oss-process=image/resize,w_185")     # idempotent
        anilist = "https://s4.anilist.co/file/cover/21.jpg"
        self.assertEqual(sized(anilist, 185), anilist)                      # no renditions: unchanged
        self.assertEqual(sized(oss, None), oss)
        imdb = "https://m.media-amazon.com/images/M/MV5BMzBj@._V1_QL75_UX380_.jpg"   # hub copies' IMDb poster
        self.assertEqual(sized(imdb, 185), "https://m.media-amazon.com/images/M/MV5BMzBj@._V1_QL75_UX185_.jpg")
        self.assertEqual(sized(sized(imdb, 780), 342), "https://m.media-amazon.com/images/M/MV5BMzBj@._V1_QL75_UX342_.jpg")


class Cache(unittest.TestCase):
    def test_prune_keeps_the_newest_files_under_the_cap(self):
        from tests.helpers import TrackerEnv
        import os
        env = TrackerEnv("web-img-prune")
        self.addCleanup(env.close)
        img = env.dir / "img"
        img.mkdir()
        for i in range(10):
            p = img / f"{i:040x}.jpg"
            p.write_bytes(b"x" * 1000)
            os.utime(p, (1_000_000 + i, 1_000_000 + i))
        images = Images(img, max_bytes=5000)
        self.assertEqual(images.prune(), 6)                                 # down to 80 % of the cap
        self.assertEqual(sorted(p.name[:40] for p in img.iterdir()), [f"{i:040x}" for i in range(6, 10)])
        self.assertEqual(images.prune(), 0)


if __name__ == "__main__":
    unittest.main()
