"""Film pages: canonical works over HTTP, mark completed, metadata and ratings, frame previews.

  * the Custom Weighted Score: normalisation, the 50/30/20 weights, renormalised
    weights when a source is missing (never zero), no score without any source
  * identification needs title + year (or runtime): a remake is not picked, two
    fitting candidates are "ambiguous"
  * fewer than two ratings: no score (one rating is not a blend)
  * the page metadata from (fake) Wikidata / Wikipedia / IMDb datasets: ratings with
    their source and date, Tomatometer and audience score kept apart, dated recorded
    values flagged, a failing provider reported without breaking the page
  * Letterboxd: the official embed URL (TMDB id, else IMDb id, else slug), never a
    number of ours; no id -> unavailable; TMDB's user score is its own rating
  * related films: posters from TMDb or the Wikipedia articles of Wikidata films
    (batched, cached); missing posters and a failing poster lookup leave title cards;
    a directing duo shares one rail; with TMDb / OMDb keys (faked) TMDb supplies the
    overview, people, trailer, the director's films and its score
  * /works/<id>: one film from a local file and MovieBox; mark completed is idempotent
    and moves the film from Continue Watching to Completed; a merged work redirects;
    split; notes; the film page works with every metadata provider offline
  * frame previews of local files (cached; undecodable files fail softly), and
    registering a library file that was never played (idempotent)
"""

from __future__ import annotations

import gzip
import json
import shutil
import time
import unittest
import urllib.parse

from tests.helpers import TrackerEnv, make_media
from tests.unit.test_ingest import Spool
from tests.web.common import GOOD, client, make_app, post, scratch_dir
from watchtracker import works as works_mod
from watchtracker.db import transaction
from watchtracker.ingest import Ingestor
from watchweb import ratings
from watchweb.metadata import Keys, MetadataService, letterboxd_embed, recorded_dated


def dead(pid, started):
    return False


class Weighted(unittest.TestCase):
    def test_all_three_sources(self):
        r = ratings.weighted({"letterboxd": {"value": 4.0, "scale": 5}, "imdb": {"value": 8.2, "scale": 10},
                              "rt_tomatometer": {"value": 93, "scale": 100}})
        self.assertEqual(r["score"], round(8 * 0.5 + 8.2 * 0.3 + 9.3 * 0.2, 1))          # 8.3
        self.assertEqual([c["effective_weight"] for c in r["contributions"]], [0.5, 0.3, 0.2])
        self.assertEqual(r["missing"], [])
        self.assertTrue(r["approximate"])

    def test_missing_source_is_renormalised_not_zero(self):
        r = ratings.weighted({"letterboxd": {"value": 4.0, "scale": 5}, "imdb": {"value": 8.2, "scale": 10},
                              "rt_tomatometer": None})
        self.assertEqual({c["key"]: c["effective_weight"] for c in r["contributions"]}, {"letterboxd": 0.625, "imdb": 0.375})
        self.assertEqual(r["score"], round((8 * 0.5 + 8.2 * 0.3) / 0.8, 1))              # 8.1, not 6.5
        self.assertEqual([m["key"] for m in r["missing"]], ["rt_tomatometer"])
        only = ratings.weighted({"imdb": {"value": 6.0, "scale": 10}})        # one rating is not a blend
        self.assertEqual((only["score"], only["contributions"], only["sources_used"], only["min_sources"]),
                         (None, [], 1, 2))
        self.assertEqual(ratings.weighted({"imdb": {"value": 6.0, "scale": 10}}, min_sources=1)["score"], 6.0)

    def test_nothing_or_nonsense_gives_no_score(self):
        self.assertIsNone(ratings.weighted({})["score"])
        self.assertIsNone(ratings.weighted({"imdb": {"value": None, "scale": 10}})["score"])
        self.assertIsNone(ratings.weighted({"imdb": {"value": 85, "scale": 100}})["score"])   # wrong scale: not guessed
        self.assertEqual(ratings.weighted({"letterboxd": {"value": 0, "scale": 5}, "imdb": {"value": 0, "scale": 10}})["score"],
                         0.0)                                                              # a real zero counts

    def test_weights_live_in_one_place(self):
        self.assertEqual(ratings.WEIGHTS, {"letterboxd": 0.5, "imdb": 0.3, "rt_tomatometer": 0.2})
        r = ratings.weighted({"letterboxd": {"value": 5, "scale": 5}, "imdb": {"value": 0, "scale": 10}},
                             weights={"letterboxd": 0.5, "imdb": 0.5, "rt_tomatometer": 0})
        self.assertEqual(r["score"], 5.0)


class Provenance(unittest.TestCase):
    def test_letterboxd_embed_url(self):
        url = "https://embed.letterboxd.com/{}/embed-histogram/?theme=dark"
        self.assertEqual(letterboxd_embed(399057, "tt5715874", "the-killing-of-a-sacred-deer"),
                         {"url": url.format("tmdb/399057"), "by": "tmdb"})            # TMDB id preferred
        self.assertEqual(letterboxd_embed("399057"), {"url": url.format("tmdb/399057"), "by": "tmdb"})
        self.assertEqual(letterboxd_embed(None, "tt5715874", "x"), {"url": url.format("imdb/tt5715874"), "by": "imdb"})
        self.assertEqual(letterboxd_embed(None, None, "the-killing-of-a-sacred-deer"),
                         {"url": url.format("film/the-killing-of-a-sacred-deer"), "by": "slug"})
        self.assertEqual(letterboxd_embed(1, theme="light")["url"],
                         "https://embed.letterboxd.com/tmdb/1/embed-histogram/?theme=light")
        self.assertEqual(letterboxd_embed(1, theme="evil")["url"], url.format("tmdb/1"))
        for bad in ({}, {"tmdb_id": 0}, {"tmdb_id": "12a"}, {"tmdb_id": -5}, {"imdb_id": "tt12"}, {"imdb_id": "nm0000001"},
                    {"slug": "../evil"}, {"slug": "a/b"}, {"slug": "Upper-Case"}, {"slug": "x?y=1"}):
            self.assertIsNone(letterboxd_embed(**bad), bad)

    def test_recorded_values_get_dated(self):
        now = time.mktime(time.strptime("2026-10-25", "%Y-%m-%d"))
        self.assertFalse(recorded_dated("2026-01-01", now))
        self.assertTrue(recorded_dated("2024-06-01", now))
        self.assertTrue(recorded_dated(None, now))
        self.assertTrue(recorded_dated("sometime", now))

    def test_catalog_runtime(self):
        from watchweb.app import _runtime_s
        self.assertEqual([_runtime_s(v) for v in ("169m", "2h 49m", "1h", "95 min", None, "", "abc", "0m", "99h")],
                         [10140.0, 10140.0, 3600.0, 5700.0, None, None, None, None, None])


class Identify(unittest.TestCase):
    VV = [{"qid": "Q1", "label": "Vikram Vedha", "names": ["Vikram Vedha"], "years": [2017], "imdb": "tt6148156",
           "tmdb": 1, "runtime": 8820},
          {"qid": "Q2", "label": "Vikram Vedha", "names": ["Vikram Vedha"], "years": [2022], "imdb": "tt13131350",
           "tmdb": 2, "runtime": 9480}]

    def test_year_picks_the_right_film_of_a_remake_pair(self):
        self.assertEqual(MetadataService.choose(self.VV, "Vikram Vedha", 2022, 9082)[0]["qid"], "Q2")
        self.assertEqual(MetadataService.choose(self.VV, "Vikram Vedha (Hindi)", 2017, None)[0]["qid"], "Q1")
        self.assertEqual(MetadataService.choose(self.VV, "Vikram Vedha", 2021, 9082)[0]["qid"], "Q2")   # off by one + runtime

    def test_ambiguous_and_none(self):
        self.assertEqual(MetadataService.choose(self.VV, "Vikram Vedha", None, 9082), (None, "ambiguous"))
        self.assertEqual(MetadataService.choose(self.VV, "Vikram Vedha", None, None), (None, "none"))
        self.assertEqual(MetadataService.choose(self.VV, "Vikram", 2022, 9082), (None, "none"))
        self.assertEqual(MetadataService.choose(self.VV, "Vikram Vedha", 2019, 9082), (None, "none"))


class FakeImages:
    def register(self, url, width=None):
        return f"/img?{url}" if url else None


def fake_web(calls=None):
    """Wikidata / Wikipedia / IMDb datasets for one film, Q100 'Night Film' (2020)."""
    calls = calls if calls is not None else []
    entity = {"id": "Q100", "labels": {"en": {"value": "Night Film"}}, "descriptions": {"en": {"value": "2020 film"}},
              "sitelinks": {"enwiki": {"title": "Night Film"}}, "claims": {}}

    def claim(p, value, qualifiers=None):
        entity["claims"].setdefault(p, []).append({"rank": "normal", "mainsnak": {"snaktype": "value", "datavalue": {"value": value}},
                                                    "qualifiers": qualifiers or {}})

    def q(p, value):
        return {p: [{"snaktype": "value", "datavalue": {"value": value}}]}
    claim("P577", {"time": "+2020-05-01T00:00:00Z"})
    claim("P2047", {"amount": "+95", "unit": "http://www.wikidata.org/entity/Q7727"})
    claim("P345", "tt0000100")
    claim("P4947", "555")
    claim("P6127", "night-film")
    claim("P1258", "m/night_film")
    claim("P57", {"id": "Q10"})
    claim("P161", {"id": "Q20"}, q("P453", {"id": "Q30"}))
    claim("P136", {"id": "Q40"})
    claim("P444", "91%", {**q("P447", {"id": "Q50"}), **q("P459", {"id": "Q51"}), **q("P585", {"time": "+2026-01-01T00:00:00Z"})})
    claim("P444", "85%", {**q("P447", {"id": "Q50"}), **q("P459", {"id": "Q52"}), **q("P585", {"time": "+2026-01-01T00:00:00Z"})})
    labels = {"Q10": "Ada Director", "Q20": "Ben Actor", "Q30": "The Detective", "Q40": "thriller film",
              "Q50": "Rotten Tomatoes", "Q51": "Tomatometer score", "Q52": "audience score"}
    imdb = gzip.compress(b"tconst\taverageRating\tnumVotes\ntt0000099\t5.0\t10\ntt0000100\t7.5\t1234\n")

    def transport(url, headers):
        calls.append(url)
        u = urllib.parse.urlsplit(url)
        qs = dict(urllib.parse.parse_qsl(u.query))
        body = None
        if u.hostname == "www.wikidata.org":
            if qs.get("list") == "search" and "haswbstatement:P57=Q10 " in qs["srsearch"]:      # films by the director
                body = {"query": {"search": [{"title": "Q100"}, {"title": "Q102"}, {"title": "Q103"}]}}
            elif qs.get("list") == "search":
                body = {"query": {"search": [{"title": "Q100"}, {"title": "Q101"}]}}
            elif qs.get("props") == "labels|descriptions|sitelinks":
                body = {"entities": {"Q102": {"labels": {"en": {"value": "Night Film 2"}},
                                              "descriptions": {"en": {"value": "2023 film by Ada Director"}},
                                              "sitelinks": {"enwiki": {"title": "Night Film 2"}}},
                                     "Q103": {"labels": {"en": {"value": "Lost Reel"}},          # no article: no poster
                                              "descriptions": {"en": {"value": "short film by Ada Director"}}}}}
            elif qs.get("props") == "labels|aliases":
                body = {"entities": {"Q100": {"labels": {"en": {"value": "Night Film"}}},
                                     "Q101": {"labels": {"en": {"value": "Night Film 2"}}}}}
            elif qs.get("props") == "labels|descriptions|claims|sitelinks":
                body = {"entities": {"Q100": entity}}
            elif qs.get("props") == "labels":
                body = {"entities": {i: {"labels": {"en": {"value": labels[i]}}} for i in qs["ids"].split("|") if i in labels}}
            elif qs.get("action") == "wbgetclaims":
                if qs["entity"] == "Q10":
                    return 400, {}, b""                                       # one provider call fails
                body = {"claims": {"P18": [{"rank": "normal", "mainsnak": {"datavalue": {"value": "Ben Actor 2019.jpg"}}}]}
                        if qs["entity"] == "Q20" else {}}
        elif u.hostname == "en.wikipedia.org" and u.path == "/w/api.php":           # posters of related films
            assert (qs["prop"], qs["pilicense"], qs["titles"]) == ("pageimages", "any", "Night Film 2"), qs
            body = {"query": {"redirects": [{"from": "Night Film 2", "to": "Night Film II"}],
                              "pages": [{"title": "Night Film II", "thumbnail": {
                                  "source": "https://upload.wikimedia.org/wikipedia/en/thumb/c/cd/Night_Film_II.jpg/330px-Night_Film_II.jpg"}}]}}
        elif u.hostname == "en.wikipedia.org":
            body = {"extract": "A detective works nights.", "title": "Night Film",
                    "originalimage": {"source": "https://upload.wikimedia.org/wikipedia/en/a/ab/Night_Film.jpg"},
                    "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Night_Film"}}}
        elif u.hostname == "datasets.imdbws.com":
            return 200, {}, imdb
        if body is None:
            return 404, {}, b""
        return 200, {"content-type": "application/json"}, json.dumps(body).encode()
    return transport


class Details(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("film-meta")
        self.addCleanup(self.env.close)
        self.calls = []
        self.svc = MetadataService(self.env.dir / "meta", Keys(), FakeImages(), transport=fake_web(calls=self.calls))
        self.addCleanup(self.svc.close)

    def test_identify_then_details(self):
        ident = self.svc.identify("Night Film", 2020, 5650)
        self.assertEqual((ident["status"], ident["imdb_id"], ident["wikidata_id"], ident["tmdb_id"]),
                         ("matched", "tt0000100", "Q100", 555))
        d = self.svc.details(ident)
        r = d["ratings"]
        self.assertEqual((r["imdb"]["value"], r["imdb"]["votes"], r["imdb"]["via"]), (7.5, 1234, "IMDb datasets"))
        self.assertEqual((r["rt_tomatometer"]["value"], r["rt_tomatometer"]["as_of"]), (91.0, "2026-01-01"))
        self.assertEqual(r["rt_audience"]["value"], 85.0)                 # separate, never the Tomatometer
        self.assertFalse(r["rt_tomatometer"]["dated"] or r["rt_audience"]["dated"])     # recorded 2026-01-01
        # Letterboxd: its official embed by the TMDB id (preferred over IMDb id and slug); never a number of ours
        self.assertEqual(r["letterboxd"]["status"], "embed")
        self.assertEqual(r["letterboxd"]["embed"], {"url": "https://embed.letterboxd.com/tmdb/555/embed-histogram/?theme=dark",
                                                    "by": "tmdb"})
        self.assertIsNone(r["letterboxd"]["value"])
        self.assertEqual(r["letterboxd"]["url"], "https://letterboxd.com/film/night-film/")
        self.assertEqual((r["tmdb"]["status"], r["tmdb"]["value"]), ("unavailable", None))   # no key: not substituted
        self.assertIn("TMDb key", r["tmdb"]["note"])
        self.assertEqual(d["weighted"]["score"], round((7.5 * 0.3 + 9.1 * 0.2) / 0.5, 1))
        self.assertEqual([m["key"] for m in d["weighted"]["missing"]], ["letterboxd"])
        self.assertEqual(d["weighted"]["sources_used"], 2)
        self.assertFalse(d["tmdb_used"])
        self.assertEqual(d["directors"][0]["name"], "Ada Director")
        self.assertEqual(d["cast"][0], {"name": "Ben Actor", "character": "The Detective",
                                        "image": "/img?https://upload.wikimedia.org/wikipedia/commons/thumb/"
                                                 + self._md5("Ben_Actor_2019.jpg") + "/Ben_Actor_2019.jpg/250px-Ben_Actor_2019.jpg"})
        self.assertEqual(d["genres"], ["thriller film"])
        self.assertEqual(d["runtime_minutes"], 95)
        self.assertEqual(d["synopsis"]["source"], "Wikipedia")
        self.assertEqual(d["poster_url"], "https://upload.wikimedia.org/wikipedia/en/a/ab/Night_Film.jpg")
        self.assertEqual(d["links"]["rotten_tomatoes"], "https://www.rottentomatoes.com/m/night_film")
        self.assertIsNone(d["trailer"])                                   # none known: none invented
        self.assertEqual(d["reviews"]["items"], [])
        self.assertTrue(d["reviews"]["elsewhere"])
        self.assertEqual([(g["kind"], [(i["title"], i["year"]) for i in g["items"]]) for g in d["related"]],
                         [("director", [("Night Film 2", 2023), ("Lost Reel", None)])])
        # related posters: the Wikipedia article's lead image (followed through a redirect); none -> None
        self.assertEqual([i["poster"] for i in d["related"][0]["items"]],
                         ["/img?https://upload.wikimedia.org/wikipedia/en/thumb/c/cd/Night_Film_II.jpg/330px-Night_Film_II.jpg",
                          None])
        self.assertEqual(d["related"][0]["poster_source"], "Wikipedia")
        # the director's photo request failed: reported, the rest of the page is intact
        self.assertIsNone(d["directors"][0]["image"])
        self.assertTrue(any(p["provider"] == "Wikidata" for p in d["problems"]))
        status = {p["name"]: p["status"] for p in d["providers"]}
        self.assertEqual((status["TMDb"], status["OMDb"], status["Letterboxd"]), ("not_configured", "not_configured", "embed"))

    def test_cached_not_refetched(self):
        ident = self.svc.identify("Night Film", 2020, 5650)
        self.svc.details(ident)
        n = len(self.calls)
        self.svc.identify("Night Film", 2020, 5650)
        self.svc.details(ident)
        self.assertEqual(self.calls[n:], [])                     # everything from the cache (the failure too, for a while)

    def test_everything_offline(self):
        def down(url, headers):
            from watchweb.metadata import MetadataError
            raise MetadataError("offline")
        svc = MetadataService(self.env.dir / "meta-off", Keys(), FakeImages(), transport=down)
        self.addCleanup(svc.close)
        self.assertEqual(svc.identify("Night Film", 2020, 5650)["status"], "error")
        d = svc.details({}, {"title": "Night Film", "description": "From MovieBox.", "imdb_rating": "7.1",
                             "genres": ["Thriller"], "source_name": "MovieBox"})
        self.assertEqual(d["synopsis"]["source"], "MovieBox")
        self.assertEqual((d["ratings"]["imdb"]["value"], d["ratings"]["imdb"]["via"]), (7.1, "as listed by MovieBox"))
        self.assertEqual(d["ratings"]["rt_tomatometer"]["status"], "unavailable")
        self.assertIsNone(d["weighted"]["score"])                           # IMDb alone is not a blend
        self.assertEqual(d["weighted"]["sources_used"], 1)
        self.assertEqual(d["ratings"]["letterboxd"]["status"], "unavailable")   # no id: no embed, no guess
        self.assertIsNone(d["ratings"]["letterboxd"]["embed"])
        self.assertEqual(d["related"], [])

    def test_related_posters_provider_failure(self):
        calls = []
        web = fake_web(calls)

        def posters_down(url, headers):
            if "en.wikipedia.org/w/api.php" in url:
                calls.append(url)
                return 500, {}, b""
            return web(url, headers)
        svc = MetadataService(self.env.dir / "meta-posters", Keys(), FakeImages(), transport=posters_down)
        self.addCleanup(svc.close)
        ident = svc.identify("Night Film", 2020, 5650)
        d = svc.details(ident)
        rail = d["related"][0]
        self.assertEqual(([i["title"] for i in rail["items"]], [i["poster"] for i in rail["items"]]),
                         (["Night Film 2", "Lost Reel"], [None, None]))        # the rail stays, with title cards
        self.assertIsNone(rail["poster_source"])
        self.assertTrue(any(p["provider"] == "Wikipedia" and "posters" in p["error"] for p in d["problems"]))
        self.assertEqual(d["synopsis"]["source"], "Wikipedia")              # the rest of the page is intact
        n = sum("/w/api.php" in u for u in calls)
        svc.details(ident)
        self.assertEqual(sum("/w/api.php" in u for u in calls), n)          # not asked again right away

    def test_directing_duo_shares_one_rail(self):
        films = [{"qid": "Q7", "title": "Va", "year": 2010, "imdb": None, "enwiki": "Va (film)"},
                 {"qid": "Q8", "title": "Oram Po", "year": 2007, "imdb": None, "enwiki": "Oram Po"}]
        self.svc.wd_related = lambda kind, qid, problems: [dict(f) for f in films]
        self.svc.wiki_thumbs = lambda titles, problems: {"Va (film)": "https://upload.wikimedia.org/wikipedia/en/d/d0/Va.jpg"}
        names = {"Q10": "Gayatri", "Q11": "Pushkar"}
        groups = self.svc._related({"qid": "Q1", "directors": ["Q10", "Q11"], "series": []}, None, [], None, names.get)
        self.assertEqual([(g["title"], [i["title"] for i in g["items"]]) for g in groups],
                         [("More by Gayatri and Pushkar", ["Va", "Oram Po"])])
        self.assertEqual([i["poster"] for i in groups[0]["items"]],
                         ["/img?https://upload.wikimedia.org/wikipedia/en/d/d0/Va.jpg", None])

    def test_with_tmdb_and_omdb_keys(self):
        calls = []
        web = fake_web(calls)
        movie = {"id": 555, "title": "Night Film", "original_title": "Night Film", "release_date": "2020-05-01",
                 "overview": "TMDb overview.", "tagline": "Nights.", "runtime": 96, "poster_path": "/p.jpg",
                 "backdrop_path": "/b.jpg", "vote_average": 7.84, "vote_count": 900, "genres": [{"name": "Thriller"}],
                 "spoken_languages": [{"english_name": "English"}], "production_countries": [], "production_companies": [],
                 "credits": {"crew": [{"id": 9, "name": "Ada Director", "job": "Director", "department": "Directing",
                                       "profile_path": None}],
                             "cast": [{"name": "Ben Actor", "character": "Det. Ben", "order": 0, "profile_path": "/ben.jpg"}]},
                 "videos": {"results": [{"site": "YouTube", "type": "Trailer", "key": "abcdef123", "official": True,
                                         "name": "Official Trailer", "published_at": "2020-01-01"}]},
                 "reviews": {"results": []},
                 "recommendations": {"results": [{"id": 901, "title": "Day Film", "release_date": "2021-02-02",
                                                  "poster_path": None}]}}
        directed = {"crew": [{"id": 555, "title": "Night Film", "job": "Director", "release_date": "2020-05-01", "poster_path": "/p.jpg"},
                             {"id": 777, "title": "Night Film 2", "job": "Director", "release_date": "2023-01-01",
                              "poster_path": "/n2.jpg"},
                             {"id": 778, "title": "Someone Else's", "job": "Writer", "release_date": "2024-01-01"}]}

        def transport(url, headers):
            u = urllib.parse.urlsplit(url)
            if u.hostname in ("api.tmdb.org", "api.themoviedb.org"):
                calls.append(url)
                body = {"/3/movie/555": movie, "/3/person/9/movie_credits": directed}.get(u.path)
                return (200, {}, json.dumps(body).encode()) if body else (404, {}, b"")
            if u.hostname == "www.omdbapi.com":
                calls.append(url)
                return 200, {}, json.dumps({"Response": "True", "imdbRating": "7.4",
                                            "Ratings": [{"Source": "Rotten Tomatoes", "Value": "88%"}]}).encode()
            return web(url, headers)
        svc = MetadataService(self.env.dir / "meta-keys", Keys(tmdb_key="k", omdb_key="o"), FakeImages(), transport=transport)
        self.addCleanup(svc.close)
        d = svc.details(svc.identify("Night Film", 2020, 5650))
        r = d["ratings"]
        self.assertEqual((d["synopsis"]["source"], d["synopsis"]["text"]), ("TMDb", "TMDb overview."))
        self.assertEqual((d["poster_url"], d["backdrop_url"]),
                         ("https://image.tmdb.org/t/p/w780/p.jpg", "https://image.tmdb.org/t/p/w1280/b.jpg"))
        self.assertEqual((d["genres"], d["runtime_minutes"], d["release_date"]), (["Thriller"], 96, "2020-05-01"))
        self.assertEqual(d["cast"][0]["character"], "Det. Ben")
        self.assertEqual(d["trailer"]["url"], "https://www.youtube.com/watch?v=abcdef123")
        # TMDB's own score, labelled as TMDB; never in a Letterboxd / Rotten Tomatoes slot or in the blend
        self.assertEqual((r["tmdb"]["status"], r["tmdb"]["value"], r["tmdb"]["votes"], r["tmdb"]["via"], r["tmdb"]["label"]),
                         ("ok", 7.8, 900, "TMDb", "TMDB user score"))
        self.assertEqual(r["letterboxd"]["status"], "embed")
        self.assertNotIn("tmdb", {c["key"] for c in d["weighted"]["contributions"]})
        # Tomatometer: OMDb's current value wins over the recorded one; the audience score stays separate
        self.assertEqual((r["rt_tomatometer"]["value"], r["rt_tomatometer"]["via"], r["rt_tomatometer"]["dated"]),
                         (88.0, "OMDb", False))
        self.assertEqual((r["rt_audience"]["value"], r["rt_audience"]["via"]), (85.0, "Wikidata (recorded value)"))
        self.assertEqual(d["weighted"]["score"], round((7.5 * 0.3 + 8.8 * 0.2) / 0.5, 1))
        # related: the director's other films from TMDb, with posters; own film and non-directing credits left out
        self.assertEqual([(g["kind"], g["source"]) for g in d["related"]], [("director", "TMDb"), ("similar", "TMDb")])
        self.assertEqual([(i["title"], i["year"], i["poster"]) for i in d["related"][0]["items"]],
                         [("Night Film 2", 2023, "/img?https://image.tmdb.org/t/p/w342/n2.jpg")])
        self.assertEqual(d["related"][1]["items"][0]["poster"], None)       # TMDb has no poster: title card
        self.assertFalse([u for u in calls if "en.wikipedia.org/w/api.php" in u])   # no Wikipedia poster lookups needed
        self.assertFalse([u for u in calls if "haswbstatement%3AP57" in u])        # nor Wikidata's director search
        self.assertTrue(d["tmdb_used"])
        n = len(calls)
        svc.details(svc.identify("Night Film", 2020, 5650))
        self.assertEqual(calls[n:], [])                                     # all cached

    @staticmethod
    def _md5(name):
        import hashlib
        h = hashlib.md5(name.encode()).hexdigest()
        return f"{h[0]}/{h[:2]}"


class FilmApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-films")
        cls.env.ingestor = Ingestor(cls.env.conn, cls.env.paths, cls.env.cfg, alive=dead, crash_grace_ms=0)
        cls.lib_dir = scratch_dir(cls.env, "library")
        src = make_media("web-60s.mkv", 60)
        cls.film = cls.lib_dir / "Night Film (2020).mkv"
        shutil.copyfile(src, cls.film)
        shutil.copyfile(src, cls.lib_dir / "Other Film (2019).mkv")
        (cls.lib_dir / "Broken Film (2018).mkv").write_bytes(b"not a video at all" * 100)
        t0 = 1_700_000_000_000
        sp = Spool(cls.env, src="moviebox", launcher="moviebox", t0=t0)       # watched part of it on MovieBox ...
        s = sp.session("https://cdn.example/night.mp4", dur=60.0, ident={
            "src": "moviebox", "provider": "moviebox", "subject_id": "77", "title": "Night Film", "release_year": "2020", "stype": 1})
        sp.play(s, 0, 35, dur=60.0)
        sp.end(s, "quit", 35, 60.0)
        sp.bye()
        sp = Spool(cls.env, t0=t0 + 3_600_000)                                # ... then 40 s of the local file
        s = sp.session(str(cls.film), dur=60.0)
        sp.play(s, 0, 40, dur=60.0)
        sp.end(s, "quit", 40, 60.0)
        sp.bye()
        cls.env.ingest()
        cls.local = cls.env.one("SELECT media_id FROM playback_session WHERE locator_kind='file'")[0]
        cls.mb = cls.env.one("SELECT id FROM media WHERE identity_key='moviebox:moviebox:77'")[0]
        cls.wid = cls.env.one("SELECT work_id FROM media WHERE id=?", (cls.local,))[0]
        cls.app = make_app(cls.env)
        cls.c = client(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        cls.app.metadata.close()
        cls.env.close()

    def get(self, path, status=200):
        r = self.c.get(path)
        self.assertEqual(r.status_code, status, r.text)
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    def test_1_one_film_two_sources(self):
        self.assertEqual(self.env.one("SELECT work_id FROM media WHERE id=?", (self.mb,))[0], self.wid)
        w = self.get(f"/api/v1/works/{self.wid}")
        self.assertEqual(sorted(s["id"] for s in w["sources"]), sorted([self.local, self.mb]))
        self.assertEqual((w["state"]["status"], w["state"]["lead"]), ("in_progress", self.local))
        self.assertEqual(w["sources"][0]["id"], self.local)                # the copy watched last leads
        self.assertTrue(w["sources"][0]["play"]["web"])
        self.assertEqual(w["sources"][0]["files"], [{"path": str(self.film), "exists": True}])
        self.assertEqual(w["frame"], f"/api/v1/frame/{self.local}")
        # lists: one entry for the film, carrying its work id; the other source as a copy
        cont = self.get("/api/v1/continue")["items"]
        mine = [i for i in cont if i["work_id"] == self.wid]
        self.assertEqual(len(mine), 1)
        self.assertEqual([c["media_id"] for c in mine[0]["copies"]], [self.mb])

    def test_2_page_and_playback_survive_offline_metadata(self):
        m = self.get(f"/api/v1/works/{self.wid}/metadata")
        self.assertEqual(m["identity"]["status"], "error")
        self.assertIsNone(m["weighted"]["score"])
        self.assertTrue(all(r["status"] == "unavailable" and r["value"] is None for r in m["ratings"].values()))
        self.assertTrue(all(p["status"] != "ok" for p in m["providers"]))
        self.assertEqual(self.get(f"/api/v1/works/{self.wid}")["sources"][0]["play"], {"web": True, "reason": None})

    def test_3_mark_completed(self):
        r1 = post(self.c, f"/api/v1/works/{self.wid}/completed", {"completed": True}).json()
        r2 = post(self.c, f"/api/v1/works/{self.wid}/completed", {"completed": True}).json()
        self.assertEqual((r1["changed"], r1["status"], r2["changed"], r2["message"]), (True, "watched", False, "already completed"))
        self.assertEqual(self.env.one("SELECT COUNT(*) FROM completion WHERE source='user'")[0], 1)
        self.assertFalse([i for i in self.get("/api/v1/continue")["items"] if i["work_id"] == self.wid])
        done = self.get("/api/v1/history?status=completed")["items"]
        self.assertEqual([i["work_id"] for i in done], [self.wid])
        self.assertTrue(self.get(f"/api/v1/works/{self.wid}")["state"]["completed"])
        self.assertEqual(post(self.c, f"/api/v1/works/{self.wid}/completed", {"completed": "yes"}).status_code, 400)
        r3 = post(self.c, f"/api/v1/works/{self.wid}/completed", {"completed": False}).json()
        self.assertTrue(r3["changed"])
        self.assertEqual(self.get(f"/api/v1/works/{self.wid}")["state"]["status"], "in_progress")

    def test_4_notes(self):
        r = post(self.c, f"/api/v1/media/{self.mb}/note", {"note": "  watch with subtitles  "})
        self.assertEqual(r.json()["note"], "watch with subtitles")
        self.assertEqual(self.get(f"/api/v1/works/{self.wid}")["notes"][0]["note"], "watch with subtitles")
        self.assertEqual(self.get(f"/api/v1/media/{self.mb}")["note"], "watch with subtitles")

    def test_5_frames(self):
        r = self.c.get(f"/api/v1/frame/{self.local}")
        self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/jpeg"))
        self.assertEqual(r.content[:2], b"\xff\xd8")
        before = self.film.stat().st_mtime_ns
        self.assertEqual(self.c.get(f"/api/v1/frame/{self.local}").content, r.content)
        self.assertEqual(len(list((self.env.dir / "cache-web" / "frames").glob("*.jpg"))), 1)       # decoded once
        self.assertEqual(self.film.stat().st_mtime_ns, before)                                     # source untouched
        self.assertEqual(self.c.get(f"/api/v1/frame/{self.mb}").status_code, 404)                 # no file: no frame
        self.assertEqual(self.c.get("/api/v1/frame/999999").status_code, 404)

    def test_6_register_library_files(self):
        r = post(self.c, "/api/v1/local/roots", {"path": str(self.lib_dir)})
        self.assertEqual(r.status_code, 200, r.text)
        root = next(x["index"] for x in r.json()["roots"] if x["path"].lower() == str(self.lib_dir).lower())
        files = {f["name"]: f for f in self.get(f"/api/v1/local/files?root={root}")["files"]}
        self.assertEqual(files["Night Film (2020).mkv"]["media"]["work_id"], self.wid)
        other = files["Other Film (2019).mkv"]
        self.assertNotIn("media", other)
        a = post(self.c, "/api/v1/local/register", {"file_id": other["id"]}).json()
        b = post(self.c, "/api/v1/local/register", {"file_id": other["id"]}).json()
        self.assertEqual((a["created"], b["created"], a["media_id"], a["work_id"]), (True, False, b["media_id"], b["work_id"]))
        self.assertIsNotNone(a["work_id"])
        self.assertEqual(self.env.one("SELECT duration FROM media WHERE id=?", (a["media_id"],))[0] // 1, 60)
        self.assertEqual(self.c.get(other["thumb"]).headers["content-type"], "image/jpeg")
        broken = files["Broken Film (2018).mkv"]
        self.assertEqual(self.c.get(broken["thumb"]).status_code, 404)                            # fails softly
        self.assertEqual(self.c.get(broken["thumb"]).status_code, 404)
        self.assertTrue(list((self.env.dir / "cache-web" / "frames").glob("*.fail")))
        self.assertEqual(post(self.c, "/api/v1/local/register", {"file_id": "nope"}).status_code, 404)

    def test_7_split_and_moved(self):
        r = post(self.c, f"/api/v1/works/{self.wid}/split", {"media_id": self.mb})
        self.assertEqual(r.status_code, 200, r.text)
        new = r.json()["work_id"]
        self.assertEqual([s["id"] for s in self.get(f"/api/v1/works/{self.wid}")["sources"]], [self.local])
        self.assertEqual(post(self.c, f"/api/v1/works/{self.wid}/split", {"media_id": self.local}).status_code, 409)
        # the same IMDb id would merge them - but a person split them, so they stay apart
        with transaction(self.env.conn):
            works_mod.set_external_ids(self.env.conn, self.wid, imdb_id="tt0000100")
            works_mod.set_external_ids(self.env.conn, new, imdb_id="tt0000100")
        self.assertNotEqual(self.env.one("SELECT work_id FROM media WHERE id=?", (self.mb,))[0], self.wid)
        # an unlocked pair with one id merges, and the old page id answers "moved"
        with transaction(self.env.conn):
            self.env.conn.execute("UPDATE work SET locked=0 WHERE id IN (?, ?)", (self.wid, new))
            works_mod.set_external_ids(self.env.conn, new, imdb_id="tt0000100")
        r = self.c.get(f"/api/v1/works/{max(self.wid, new)}")
        self.assertEqual((r.status_code, r.json()["error"]["code"], r.json()["error"]["work_id"]), (409, "moved", min(self.wid, new)))
        self.assertEqual(self.c.get("/api/v1/works/987654").status_code, 404)

    def test_8_requests_are_validated(self):
        self.assertEqual(post(self.c, f"/api/v1/works/{self.wid}/completed", {"completed": True, "x": 1}).status_code, 400)
        self.assertEqual(post(self.c, f"/api/v1/media/{self.mb}/note", {"note": "x" * 5000}).status_code, 400)
        self.assertEqual(self.c.post(f"/api/v1/works/{self.wid}/completed", content=b'{"completed": true}',
                                     headers={k: v for k, v in GOOD.items() if k != "X-WT"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
