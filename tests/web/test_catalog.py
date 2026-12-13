"""Discover from Trakt or TMDB: the key the viewer enters, the rows, search (fakes; never the network)."""

from __future__ import annotations

import json
import unittest
import urllib.parse

from tests.helpers import TrackerEnv
from watchweb.catalog import look_of, next_out, pick_title, plain_title
from watchweb.metadata import MetadataError
from tests.web.common import client, make_app, post

TOKEN = "eyJ" + "a" * 200
TRAKT_ID = "c" * 64


LOOK = {
    "original_language": "en", "backdrop_path": "/plain.jpg", "runtime": 101, "genres": [{"name": "Drama"}],
    "images": {"logos": [{"iso_639_1": "hi", "file_path": "/hi.png", "vote_average": 9},
                         {"iso_639_1": "en", "file_path": "/en.svg", "vote_average": 5}],
               "backdrops": [{"iso_639_1": "en", "file_path": "/named.jpg"}, {"iso_639_1": None, "file_path": "/wide.jpg"}]},
    "videos": {"results": [{"site": "YouTube", "type": "Teaser", "key": "teaser00001", "name": "Teaser"},
                           {"site": "Vimeo", "type": "Trailer", "key": "vimeo000001"},
                           {"site": "YouTube", "type": "Trailer", "key": "fan00000001", "official": False},
                           {"site": "YouTube", "type": "Trailer", "key": "official001", "official": True, "name": "Official"},
                           {"site": "YouTube", "type": "Trailer", "key": "bad key\"><"},
                           {"site": "YouTube", "type": "Featurette", "key": "feature0001"}]},
    "release_dates": {"results": [{"iso_3166_1": "US", "release_dates": [{"certification": "R"}]},
                                  {"iso_3166_1": "IN", "release_dates": [{"certification": ""}, {"certification": "UA"}]}]}}


def tmdb_fake(calls, blocked=()):
    def transport(url, headers):
        u = urllib.parse.urlsplit(url)
        if u.hostname in blocked:
            raise MetadataError("network: timed out")
        calls.append(u.path)
        if u.hostname == "api.trakt.tv":
            return trakt(u, headers)
        if u.hostname not in ("api.themoviedb.org", "api.tmdb.org"):
            return 404, {}, b""
        if headers.get("Authorization") != f"Bearer {TOKEN}":
            return 401, {}, b""
        p = u.path.removeprefix("/3")
        if p == "/configuration":
            body = {"images": {}}
        elif p == "/watch/providers/movie":
            body = {"results": [{"provider_name": "Netflix", "provider_id": 8},
                                {"provider_name": "Amazon Prime Video", "provider_id": 119}]}
        elif p in ("/trending/all/week", "/search/multi"):
            body = {"results": [
                {"media_type": "movie", "id": 1, "title": "Heart of the Beast", "release_date": "2026-11-20",
                 "vote_average": 7.24, "vote_count": 300, "poster_path": "/p1.jpg"},
                {"media_type": "tv", "id": 2, "name": "Panchayat", "first_air_date": "2020-04-03",
                 "vote_average": 8.9, "vote_count": 10, "poster_path": None},
                {"media_type": "person", "id": 3, "name": "Someone"}]}
        elif p == "/genre/movie/list":
            body = {"genres": [{"id": 28, "name": "Action"}, {"id": 35, "name": "Comedy"}]}
        elif p == "/trending/movie/week":
            body = {"results": [{"id": 1, "title": "Heart of the Beast", "release_date": "2026-11-20", "overview": "A dog.",
                                 "backdrop_path": "/b1.jpg", "vote_count": 300, "vote_average": 7.2},
                                {"id": 9, "title": "No picture", "overview": "x", "backdrop_path": None}]}
        elif p == "/movie/1":
            body = LOOK
        elif p == "/search/tv":
            body = {"results": [{"id": 2, "name": "Panchayat", "first_air_date": "2020-04-03", "vote_count": 10}]}
        elif p == "/tv/2" and "season" in u.query:
            body = {"season/1": {"episodes": [{"episode_number": n, "name": f"Part {n}", "overview": "Text",
                                              "air_date": "2020-04-03", "runtime": 33} for n in (1, 2, 3)]},
                    "season/2": {"episodes": [{"episode_number": 1, "name": "Return", "air_date": "2022-05-18"},
                                              {"episode_number": 2, "name": "Later", "air_date": "2999-01-01"}]}}
        elif p == "/tv/2":
            body = {"name": "Panchayat", "first_air_date": "2020-04-03", "overview": "A village.", "genres": [{"name": "Comedy"}],
                    "seasons": [{"season_number": 0}, {"season_number": 1}, {"season_number": 2}], "backdrop_path": "/b.jpg",
                    "external_ids": {"imdb_id": "tt1"}, "credits": {"cast": [{"name": "Jitendra Kumar"}]}}
        elif p.startswith("/discover/") or p.startswith("/movie/") or p.startswith("/trending/tv"):
            kind = "tv" if "/tv" in p else "movie"
            body = {"results": [{"id": 10 + len(calls), "name" if kind == "tv" else "title": f"{p} title",
                                 "vote_average": 6.0, "vote_count": 50}]}
        else:
            return 404, {}, b""
        return 200, {}, json.dumps(body).encode()
    return transport


def trakt(u, headers):
    if headers.get("trakt-api-key") != TRAKT_ID or headers.get("trakt-api-version") != "2":
        return 403, {}, b""
    q = dict(urllib.parse.parse_qsl(u.query))
    movie = {"title": "Dhurandhar", "year": 2025, "ids": {"trakt": 7}, "rating": 7.8, "votes": 500,
             "images": {"poster": ["walter-r2.trakt.tv/images/movies/000/000/007/posters/thumb/x.jpg.webp"]}}
    show = {"title": "Panchayat", "year": 2020, "ids": {"trakt": 8}, "rating": 9.0, "votes": 5, "aired_episodes": 32}
    if u.path == "/movies/trending":
        body = [{"watchers": 10, "movie": movie}] if q.get("countries") != "in" else []
    elif u.path == "/shows/trending":
        body = [{"watchers": 3, "show": show}]
    elif u.path == "/movies/popular":
        body = [movie]
    elif u.path == "/movies/anticipated":
        body = [{"list_count": 9, "movie": movie}]
    elif u.path == "/search/movie,show":
        body = [{"type": "movie", "score": 1, "movie": movie}, {"type": "show", "score": 1, "show": show}]
    else:
        return 404, {}, b""
    return 200, {}, json.dumps(body).encode()


class Catalog(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("catalog")
        self.addCleanup(self.env.close)
        self.calls = []
        self.app = make_app(self.env, metadata_transport=tmdb_fake(self.calls))
        self.c = client(self.app)

    def test_without_a_key_the_page_asks_for_one(self):
        r = self.c.get("/api/v1/catalog").json()
        self.assertEqual(r, {"configured": False, "sources": [], "source": None, "rows": []})
        self.assertEqual(self.calls, [])

    def test_a_titles_official_seasons(self):
        get = lambda t, y="": self.c.get("/api/v1/catalog/title", params={"title": t, "year": y, "series": "1"}).json()
        self.assertEqual(get("Panchayat"), {"matched": False})                 # nothing is connected
        post(self.c, "/api/v1/catalog/key", {"key": TOKEN})
        r = get("Panchayat [Hindi]", "2025")                                   # a source's name; the year of a later season
        self.assertTrue(r["matched"])
        self.assertEqual([(s["number"], [e["number"] for e in s["episodes"]]) for s in r["seasons"]], [(1, [1, 2, 3]), (2, [1, 2])])
        self.assertEqual((r["overview"], r["genres"], r["cast"]), ("A village.", ["Comedy"], ["Jitendra Kumar"]))
        self.assertTrue(r["backdrop"].startswith("/api/"))
        self.assertEqual(get("Panchayati Raj"), {"matched": False})            # another show's episodes are worse than none
        self.assertEqual(self.app.catalog.episodes_aired("Panchayat [Hindi]", 2025), {1: 3, 2: 1})

    def test_a_network_that_blocks_tmdb_gets_its_other_address(self):
        app = make_app(self.env, metadata_transport=tmdb_fake(self.calls, blocked=("api.tmdb.org",)))
        c = client(app)
        self.assertEqual(post(c, "/api/v1/catalog/key", {"key": TOKEN}).status_code, 200)
        self.assertEqual(c.get("/api/v1/catalog/search?q=heart").status_code, 200)
        self.assertEqual(app.catalog.meta._tmdb_host, "api.themoviedb.org")

    def test_a_wrong_key_is_refused_and_not_saved(self):
        r = post(self.c, "/api/v1/catalog/key", {"key": "eyJ" + "b" * 200})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["code"], "bad_key")
        self.assertFalse((self.env.paths.data / "web" / "tmdb.json").exists())
        self.assertEqual(post(self.c, "/api/v1/catalog/key", {"key": "not a key"}).status_code, 400)

    def test_rows_and_search_once_connected(self):
        r = post(self.c, "/api/v1/catalog/key", {"key": TOKEN})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue((self.env.paths.data / "web" / "tmdb.json").exists())
        home = self.c.get("/api/v1/catalog").json()
        titles = [row["title"] for row in home["rows"]]
        self.assertEqual(titles[0], "Trending this week")
        self.assertIn("Popular on Netflix", titles)
        self.assertIn("Popular on Prime Video", titles)
        self.assertNotIn("Popular on JioHotstar", titles)         # not offered in this (fake) region list
        first = home["rows"][0]["items"]
        self.assertEqual([(i["type"], i["title"], i["year"]) for i in first],
                         [("movie", "Heart of the Beast", "2026"), ("series", "Panchayat", "2020")])
        self.assertEqual(first[0]["rating"], 7.2)
        self.assertIsNone(first[1]["rating"])                     # too few votes to show
        self.assertTrue(first[0]["poster"].startswith("/api/v1/img/"))
        n = len(self.calls)
        self.c.get("/api/v1/catalog")                             # cached: TMDB is not asked again
        self.assertEqual(len(self.calls), n)
        found = self.c.get("/api/v1/catalog/search?q=heart").json()["items"]
        self.assertEqual(len(found), 2)                           # the person is not a title

    def test_movies_page_rows_and_filters(self):
        self.assertEqual(self.c.get("/api/v1/catalog/rows?k=movie").status_code, 409)      # not connected yet
        post(self.c, "/api/v1/catalog/key", {"key": TOKEN})
        rows = self.c.get("/api/v1/catalog/rows?k=movie").json()["rows"]
        self.assertEqual(rows[0]["title"], "Trending movies")
        self.assertEqual(next(r for r in rows if r["title"] == "Comedy")["filter"], {"genre": 35})
        r = self.c.get("/api/v1/catalog/browse?k=movie&genre=28&year=1990s&rating=7&sort=rating")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["page"], 1)
        for bad in ("k=book", "k=movie&lang=x1", ""):
            self.assertEqual(self.c.get(f"/api/v1/catalog/browse?{bad}").status_code, 400, bad)

    def test_the_opening_titles_have_a_picture_and_a_look(self):
        post(self.c, "/api/v1/catalog/key", {"key": TOKEN})
        items = self.c.get("/api/v1/catalog/spotlight?k=movie").json()["items"]
        self.assertEqual([i["title"] for i in items], ["Heart of the Beast"])
        look = items[0]["look"]
        self.assertTrue(look["logo"].startswith("/api/v1/img/"))
        self.assertTrue(all(t["thumb"].startswith("/api/v1/img/") for t in look["trailers"]))      # the page loads no outside picture

    def test_what_a_look_is_made_of(self):
        look = look_of(LOOK, False)
        self.assertTrue(look["logo"].endswith("/en.png"))             # ours first, whatever its votes; never an svg
        self.assertTrue(look["card"].endswith("/named.jpg"))
        self.assertTrue(look["backdrop"].endswith("/wide.jpg"))
        self.assertEqual([t["key"] for t in look["trailers"]], ["official001", "fan00000001", "teaser00001"])
        self.assertEqual(look["certificate"], "UA")
        self.assertEqual(look_of({}, True)["trailers"], [])

    def test_a_catalog_title_on_the_list(self):
        t = {"id": "tmdb:movie:1", "title": "Heart of the Beast", "kind": "movie", "year": 2026}
        r = post(self.c, "/api/v1/watchlist", {"catalog": t})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertTrue(post(self.c, "/api/v1/watchlist", {"catalog": t}).json()["existing"])
        same = post(self.c, "/api/v1/watchlist", {"catalog": {**t, "id": "trakt:77"}}).json()      # the other catalogue's number for it
        self.assertEqual((same["existing"], same["id"]), (True, r.json()["id"]))
        (w,) = self.c.get("/api/v1/watchlist").json()["items"]
        self.assertEqual(w["open"], {"find": {"title": "Heart of the Beast", "year": 2026, "kind": "movie"}})
        for bad in ({**t, "id": "imdb:1"}, {**t, "kind": "book"}):
            self.assertEqual(post(self.c, "/api/v1/watchlist", {"catalog": bad}).status_code, 400)

    def test_trakt_rows_search_and_removal(self):
        r = post(self.c, "/api/v1/catalog/key", {"key": TRAKT_ID})
        self.assertEqual((r.status_code, r.json()["source"]), (200, "trakt"))
        home = self.c.get("/api/v1/catalog").json()
        self.assertEqual(home["source"], "trakt")
        titles = [row["title"] for row in home["rows"]]
        self.assertEqual(titles, ["Trending movies", "Trending series", "Trending Indian series", "Most anticipated",
                                  "All-time popular"])                 # an empty row is left out
        m = home["rows"][0]["items"][0]
        self.assertEqual((m["type"], m["title"], m["year"], m["rating"]), ("movie", "Dhurandhar", "2025", 7.8))
        self.assertTrue(m["poster"].startswith("/api/v1/img/"))         # through the caching proxy
        s = home["rows"][1]["items"][0]
        self.assertEqual((s["type"], s["rating"]), ("series", None))    # 5 votes: no rating shown
        found = self.c.get("/api/v1/catalog/search?q=pan").json()["items"]
        self.assertEqual([i["type"] for i in found], ["movie", "series"])
        # Trakt wins over a TMDB key; removing it falls back to TMDB
        post(self.c, "/api/v1/catalog/key", {"key": TOKEN})
        self.assertEqual(self.c.get("/api/v1/catalog/status").json()["source"], "trakt")
        # with both connected, the page picks either (and MovieBox, which needs no key)
        self.assertEqual(self.c.get("/api/v1/catalog/status").json()["sources"], ["trakt", "tmdb"])
        self.assertEqual(self.c.get("/api/v1/catalog?source=tmdb").json()["rows"][0]["title"], "Trending this week")
        self.assertEqual(self.c.get("/api/v1/catalog?source=trakt").json()["rows"][0]["title"], "Trending movies")
        self.assertEqual(self.c.get("/api/v1/catalog?source=moviebox").json()["rows"], [])
        self.assertEqual(self.c.get("/api/v1/catalog/search?q=heart&source=tmdb").json()["items"][0]["id"], "tmdb:movie:1")
        post(self.c, "/api/v1/catalog/remove", {"which": "trakt"})
        self.assertEqual(self.c.get("/api/v1/catalog/status").json()["source"], "tmdb")
        self.assertNotIn(TRAKT_ID, (self.env.paths.data / "web" / "trakt.json").read_text())

    def test_a_wrong_trakt_id_is_refused(self):
        r = post(self.c, "/api/v1/catalog/key", {"key": "d" * 64})
        self.assertEqual(r.json()["error"]["code"], "bad_key")
        self.assertIsNone(self.c.get("/api/v1/catalog/status").json()["source"])

    def test_the_saved_key_is_used_after_a_restart(self):
        post(self.c, "/api/v1/catalog/key", {"key": TOKEN})
        again = make_app(self.env, metadata_transport=tmdb_fake(self.calls))
        self.assertTrue(again.catalog.configured)

    def test_a_key_from_another_device_is_used_at_once_and_so_is_its_removal(self):
        from watchtracker import catalog_keys
        web = self.env.paths.data / "web"
        self.assertIsNone(self.c.get("/api/v1/catalog/status").json()["source"])
        catalog_keys.merge(web, {"trakt": {"client_id": TRAKT_ID, "at": 1000}, "tmdb": {"read_token": TOKEN, "at": 1000}})
        st = self.c.get("/api/v1/catalog/status").json()
        self.assertEqual((st["sources"], st["tmdb_removable"]), (["trakt", "tmdb"], True))
        catalog_keys.merge(web, {"trakt": {"at": 2000}, "tmdb": {"at": 2000}})
        self.assertEqual(self.c.get("/api/v1/catalog/status").json()["sources"], [])


class Matching(unittest.TestCase):
    def test_the_title_must_be_this_one(self):
        def f(id, name, year, weight=0):
            return {"id": id, "names": [name], "year": year, "weight": weight}
        office = [f(1, "The Office", 2005, 5821), f(2, "The Office", 2001, 1037), f(3, "The Office PL", 2021)]
        pick = lambda found, *a: (pick_title(found, *a) or {}).get("id")
        self.assertEqual(pick(office, "The Office", 2005, True), 1)
        self.assertEqual(pick(office, "The Office", 2001, True), 2)
        self.assertEqual(pick(office, "The Office", None, True), 1)             # far better known
        self.assertIsNone(pick([f(1, "Frankenstein", 1931, 900), f(2, "Frankenstein", 2025, 2000)], "Frankenstein", None, False))
        self.assertIsNone(pick([f(1, "Jailer", 2023)], "Jailer", 2019, False))
        self.assertEqual(pick([f(1, "Scam 1992: The Harshad Mehta Story", 2020)], "Scam 1992", 2020, True), 1)

    def test_plain_title(self):
        for raw in ("Mirzapur [Hindi]", "Mirzapur (Season 2)", "Mirzapur S2", "Mirzapur S1-S3", "Mirzapur - Season 2", "Mirzapur"):
            self.assertEqual(plain_title(raw), "Mirzapur")
        self.assertEqual(plain_title("[REC]"), "[REC]")

    def test_where_a_show_goes_on(self):
        self.assertEqual(next_out({1: 8, 2: 8}, 1, 8), (1, 8))
        self.assertEqual(next_out({1: 8, 2: 8}, 1, 9), (2, 1))                  # the season is over
        self.assertIsNone(next_out({1: 8, 2: 0}, 1, 9))                         # the next one is not out
        self.assertIsNone(next_out({1: 8}, 1, 9))
        self.assertEqual(next_out(None, 1, 9), (1, 9))                          # nothing known: as before
        self.assertEqual(next_out({1: 8}, 5, 2), (5, 2))


if __name__ == "__main__":
    unittest.main()
