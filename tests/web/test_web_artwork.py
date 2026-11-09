"""Artwork for library rows: show identity on every item, one entry per show in the
Home rails, the lazy /api/v1/art route (AniList through a fake transport, images
pre-seeded in the cache so nothing is fetched), caching headers and negative
entries. No network."""

import hashlib
import json
import time
import unittest
from unittest import mock

from tests.web.anime_fakes import anilist_transport
from tests.web.common import client, make_app, offline_anilist, seeded_env
from tests.unit.test_ingest import Spool
from watchweb.anilist import AniListError

COVER = "https://s4.anilist.co/file/cover/21.jpg"
BANNER = "https://s4.anilist.co/file/banner/21.jpg"
POSTER_BYTES, BANNER_BYTES = b"\xff\xd8poster", b"\xff\xd8banner"


def token(url):
    return hashlib.sha256(url.encode()).hexdigest()[:40]


class Base(unittest.TestCase):
    transport = staticmethod(lambda: anilist_transport({21: "One Piece"}))

    def setUp(self):
        self.env, self.ids = seeded_env(f"web-art-{self._testMethodName[:30]}")
        self.addCleanup(self.env.close)
        self.t = self.transport()
        self.app = make_app(self.env, anilist_transport=self.t)
        self.addCleanup(self.app.jobs.stop)
        patch = mock.patch.object(self.app.anime, "cached_art", mock.AsyncMock(return_value=None))
        self.cached_art = patch.start()
        self.addCleanup(patch.stop)
        self.c = client(self.app)
        img = self.env.dir / "cache-web" / "img"
        img.mkdir(parents=True, exist_ok=True)
        (img / (token(COVER) + ".jpg")).write_bytes(POSTER_BYTES)
        (img / (token(BANNER) + ".jpg")).write_bytes(BANNER_BYTES)

    def get(self, path):
        r = self.c.get(path)
        self.assertEqual(r.status_code, 200, f"{path}: {r.text}")
        return r.json()

    def anime_item(self):
        return next(i for i in self.get("/api/v1/history")["items"] if i["id"] == self.ids["anime"])

    def add_episode(self, n):
        sa = Spool(self.env, src="anime-sh", launcher="anime-sh", t0=int(time.time() * 1000) - 600_000 + n)
        s = sa.session("http://127.0.0.1:1/x.m3u8", dur=1400.0,
                       ident={"src": "anime-sh", "anilist": 21, "episode": n, "title": "One Piece"})
        sa.play(s, 0, 60, dur=1400.0)
        sa.end(s, "quit", 60, 1400.0)
        sa.bye()
        self.env.ingest()


class ItemArtwork(Base):
    def test_show_identity_of_an_episode(self):
        it = self.anime_item()
        parent = self.env.one("SELECT parent_id FROM media WHERE id=?", (self.ids["anime"],))[0]
        self.assertEqual(it["show"]["title"], "One Piece")
        self.assertEqual(it["show"]["anime"], 21)
        self.assertIsNone(it["show"]["video"])
        self.assertEqual(it["show"]["id"], parent or it["id"])
        self.assertEqual(it["title"], self.env.one("SELECT title FROM media WHERE id=?", (it["id"],))[0])

    def test_artwork_is_a_lazy_path_before_resolution(self):
        it = self.anime_item()
        self.assertEqual(it["artwork"], f"/api/v1/art/{it['show']['id']}")
        self.assertEqual(it["backdrop"], f"/api/v1/art/{it['show']['id']}?v=banner")

    def test_local_file_has_no_artwork(self):
        it = next(i for i in self.get("/api/v1/history")["items"] if i["id"] == self.ids["clip"])
        self.assertEqual((it["artwork"], it["backdrop"]), (None, None))
        self.assertEqual((it["show"]["anime"], it["show"]["video"]), (None, None))
        self.assertEqual(it["show"]["id"], it["id"])

    def test_home_has_one_entry_per_show(self):
        self.add_episode(4)
        eps = [i for i in self.get("/api/v1/history")["items"] if i["show"]["anime"] == 21]
        self.assertEqual(len(eps), 2)                               # History stays per episode
        home = self.get("/api/v1/home")
        for rail in ("recent", "continue"):
            shows = [i["show"]["id"] for i in home[rail]]
            self.assertEqual(len(shows), len(set(shows)), rail)
        newest = max(eps, key=lambda i: i["last_watched_at"])
        self.assertEqual([i["id"] for i in home["continue"] if i["show"]["anime"] == 21], [newest["id"]])
        # Recently watched does not repeat what Continue watching shows.
        self.assertEqual([i for i in home["recent"] if i["show"]["anime"] == 21], [])
        self.assertFalse({i["group"] for i in home["recent"]} & {i["group"] for i in home["continue"]})
        cont = self.get("/api/v1/continue?limit=10")["items"]
        self.assertEqual(sum(1 for i in cont if i["show"]["anime"] == 21), 1)


class Resolution(Base):
    def test_resolves_through_anilist_and_serves_the_image(self):
        it = self.anime_item()
        r = self.c.get(it["artwork"])
        self.assertEqual((r.status_code, r.content), (200, POSTER_BYTES))
        self.assertEqual(r.headers["cache-control"], "private, max-age=604800")
        self.assertEqual(r.headers["content-type"], "image/jpeg")
        b = self.c.get(it["backdrop"])
        self.assertEqual(b.content, BANNER_BYTES)
        self.assertEqual(self.t.calls.count("Covers"), 1)           # one lookup, then the index
        home = self.get("/api/v1/home")
        later = next(i for i in home["continue"] + home["recent"] if i["show"]["anime"] == 21)
        self.assertTrue(later["artwork"].startswith("/api/v1/img/"), later["artwork"])
        self.assertTrue(later["backdrop"].startswith("/api/v1/img/"))
        img = self.c.get(later["artwork"])
        self.assertEqual((img.status_code, img.headers["cache-control"]), (200, "private, max-age=604800"))
        saved = json.loads((self.env.dir / "cache-web" / "artwork.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["anilist:21"]["poster"], COVER)
        self.assertEqual(self.c.get(f"/api/v1/art/{self.ids['anime']}").content, POSTER_BYTES)   # any id of the show

    def test_unknown_media_and_image_errors_are_not_cacheable(self):
        r = self.c.get("/api/v1/art/999999")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(self.c.get("/api/v1/img/" + "0" * 40).headers["cache-control"], "no-store")
        self.assertEqual(self.c.get(f"/api/v1/art/{self.ids['clip']}").status_code, 404)    # local file

    def test_art_needs_a_session(self):
        self.assertEqual(client(self.app, login=False).get(f"/api/v1/art/{self.ids['anime']}").status_code, 401)


class NotFound(Base):
    transport = staticmethod(lambda: anilist_transport({}))       # AniList answers, without this show

    def test_unresolvable_title_is_404_with_a_negative_entry(self):
        it = self.anime_item()
        r = self.c.get(it["artwork"])
        self.assertEqual((r.status_code, r.headers["cache-control"]), (404, "no-store"))
        self.assertTrue(self.app.artwork.missing("anilist:21"))
        again = self.c.get(it["artwork"])
        self.assertEqual(again.status_code, 404)
        self.assertEqual(self.t.calls.count("Covers"), 1)           # remembered: not asked again
        nxt = self.anime_item()
        self.assertEqual((nxt["artwork"], nxt["backdrop"]), (None, None))
        e = self.app.artwork._d["anilist:21"]
        self.assertGreater(e["miss_until"] - e["at"], 12 * 3600 * 1000)      # AniList answered: a long miss


class Offline(Base):
    transport = staticmethod(lambda: offline_anilist)

    def test_anilist_offline_without_fallback_is_a_short_miss(self):
        it = self.anime_item()
        r = self.c.get(it["artwork"])
        self.assertEqual((r.status_code, r.headers["cache-control"]), (404, "no-store"))
        self.cached_art.assert_awaited_once_with(21)
        e = self.app.artwork._d["anilist:21"]
        self.assertEqual(e["miss_until"] - e["at"], 600_000)
        self.assertIsNone(self.anime_item()["artwork"])

    def test_anime_sh_copy_is_the_fallback(self):
        self.cached_art.return_value = (COVER, BANNER)
        it = self.anime_item()
        r = self.c.get(it["artwork"])
        self.assertEqual((r.status_code, r.content), (200, POSTER_BYTES))
        self.assertTrue(self.anime_item()["artwork"].startswith("/api/v1/img/"))

    def test_a_later_remember_overrides_a_miss(self):
        self.app.artwork.miss("anilist:21", 600)
        self.assertIsNone(self.anime_item()["artwork"])
        self.app.artwork.remember("anilist:21", COVER, None)
        it = self.anime_item()
        self.assertTrue(it["artwork"].startswith("/api/v1/img/"))
        self.assertEqual(it["backdrop"], it["artwork"])             # no banner: the poster stands in


class Index(unittest.TestCase):
    def setUp(self):
        from watchweb.artwork import Artwork
        from watchweb.images import Images
        from tests.helpers import TrackerEnv
        self.env = TrackerEnv("web-art-index")
        self.addCleanup(self.env.close)
        self.file = self.env.dir / "cache" / "artwork.json"
        self.images = Images(self.env.dir / "img")
        self.make = lambda: Artwork(self.file, self.images)

    def test_remember_filters_persists_and_flushes_only_when_dirty(self):
        a = self.make()
        a.remember("anilist:1", "https://evil.example/x.jpg", None)
        a.remember("anilist:1", None, None)
        a.flush()
        self.assertFalse(self.file.exists())                        # nothing allowed, nothing dirty
        a.remember("anilist:1", COVER, BANNER)
        a.flush()
        self.assertEqual(self.make().lookup("anilist:1")["banner"], BANNER)
        before = self.file.stat().st_mtime_ns
        a.remember("anilist:1", COVER, BANNER)                      # unchanged: not dirty
        a.flush()
        self.assertEqual(self.file.stat().st_mtime_ns, before)
        self.assertFalse(list(self.file.parent.glob("*.tmp")))

    def test_corrupt_file_is_tolerated(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text("{not json", encoding="utf-8")
        a = self.make()
        self.assertIsNone(a.lookup("anilist:1"))
        a.remember("anilist:1", COVER)
        a.flush()
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8"))["anilist:1"]["poster"], COVER)

    def test_paths(self):
        a = self.make()
        self.assertEqual(a.paths("anilist:1", 7, True),
                         ("/api/v1/art/7", "/api/v1/art/7?v=banner", "/api/v1/art/7?v=thumb"))
        self.assertEqual(a.paths("anilist:1", 7, False), (None, None, None))
        a.remember("anilist:2", COVER)
        self.assertTrue(a.paths("anilist:1", 7, True, ["anilist:2"])[0].startswith("/api/v1/img/"))  # a copy's art
        a.miss("anilist:1", 60)
        self.assertEqual(a.paths("anilist:1", 7, True), (None, None, None))
        a.miss("anilist:1", -1)                                     # expired miss: lazy again
        self.assertEqual(a.paths("anilist:1", 7, True)[0], "/api/v1/art/7")


if __name__ == "__main__":
    unittest.main()
