"""Anime pages' catalogue half (watchweb.animeinfo), offline with fake AniList / Kitsu / MAL answers.

  * shaping: titles and aliases, spoiler-free synopsis and tags, trailer ids cleaned, unsafe links dropped,
    key staff merged per person, Japanese and English voice actors kept apart, studios
  * relations: story order (prequels first), side stories, alternatives, recaps; manga only as source
    material (opens on AniList); every anime once across rails and never the page's own; recommendations
    without votes dropped; the studio rail only from a main animation studio
  * ratings: AniList (weighted, distribution, rankings), Kitsu and MAL each on their own scale with their
    own counts; missing = unavailable (never 0); MAL only with a Client ID and an AniList-published MAL id;
    Kitsu only through Kitsu's own id mapping (two candidates = no match); no combined score
  * failures: AniList down -> the saved copy (stale) or a clear error; Kitsu / MAL down -> a note, the page
    stays; cached answers are not asked for again
  * the API: /api/v1/anime/<id>/info, "in your library", 404 / 502; an anime film opens its anime page (not
    the film page) from History and search; search hits name their anime / film page
"""

from __future__ import annotations

import asyncio
import copy
import json
import unittest
import urllib.parse

from tests.helpers import TrackerEnv
from tests.web.common import client, make_app
from watchtracker import identity as ident_mod
from watchtracker import works as works_mod
from watchtracker.db import transaction
from watchweb import animeinfo as ai
from watchweb.anilist import AniList, AniListError
from watchweb.metadata import Keys, MetadataError, MetadataService


def node(i, title, typ="ANIME", fmt="TV", year=2020, cover=True):
    return {"id": i, "idMal": i + 1000, "type": typ, "format": fmt, "status": "FINISHED",
            "title": {"romaji": title, "english": None, "native": None}, "seasonYear": year, "episodes": 12,
            "coverImage": {"large": f"https://s4.anilist.co/file/cover/{i}.jpg"} if cover else {"large": None}}


MEDIA = {
    "id": 100, "idMal": 5100, "title": {"romaji": "Yoru no Tabi", "english": "Night Journey", "native": "夜の旅"},
    "synonyms": ["Night Journey", "YnT", " ", "Yoru"], "format": "TV", "status": "RELEASING", "source": "LIGHT_NOVEL",
    "countryOfOrigin": "JP", "isAdult": False, "episodes": 12, "duration": 24, "season": "SPRING", "seasonYear": 2024,
    "startDate": {"year": 2024, "month": 4, "day": 6}, "endDate": {"year": None, "month": None, "day": None},
    "description": "A girl walks at night.<br>~!She was dead all along.!~ The end.",
    "coverImage": {"extraLarge": "https://s4.anilist.co/file/cover/100xl.jpg", "large": "https://s4.anilist.co/file/cover/100.jpg"},
    "bannerImage": "https://s4.anilist.co/file/banner/100.jpg", "genres": ["Drama", "Mystery"],
    "tags": [{"name": "Night", "rank": 90, "isMediaSpoiler": False, "isGeneralSpoiler": False},
             {"name": "Twist Ending", "rank": 95, "isMediaSpoiler": True, "isGeneralSpoiler": False},
             {"name": "Minor Thing", "rank": 20, "isMediaSpoiler": False, "isGeneralSpoiler": False}],
    "averageScore": 81, "meanScore": 80, "popularity": 50000, "favourites": 1200,
    "rankings": [{"rank": 40, "type": "RATED", "allTime": False, "season": "SPRING", "year": 2024, "context": "highest rated"},
                 {"rank": 300, "type": "RATED", "allTime": True, "season": None, "year": None, "context": "highest rated all time"},
                 {"rank": 900, "type": "POPULAR", "allTime": True, "season": None, "year": None, "context": "most popular all time"}],
    "stats": {"scoreDistribution": [{"score": 100, "amount": 50}, {"score": 10, "amount": 5}, {"score": 50, "amount": 45}]},
    "nextAiringEpisode": {"episode": 5, "airingAt": 1_800_000_000},
    "trailer": {"id": "abcDEF123\t", "site": "youtube"},
    "externalLinks": [{"site": "Crunchyroll", "url": "https://www.crunchyroll.com/series/x", "type": "STREAMING", "language": None, "isDisabled": False},
                      {"site": "crunchyroll", "url": "https://www.crunchyroll.com/series/y", "type": "STREAMING", "language": None, "isDisabled": False},
                      {"site": "OldTube", "url": "https://old.example/x", "type": "STREAMING", "language": None, "isDisabled": True},
                      {"site": "Evil", "url": "javascript:alert(1)", "type": "STREAMING", "language": None, "isDisabled": False},
                      {"site": "Plain", "url": "http://insecure.example/x", "type": "STREAMING", "language": None, "isDisabled": False},
                      {"site": "Official Site", "url": "https://yoru.example.jp/", "type": "INFO", "language": "Japanese", "isDisabled": False}],
    "studios": {"edges": [{"isMain": True, "node": {"id": 7, "name": "Studio Moon", "isAnimationStudio": True}},
                          {"isMain": False, "node": {"id": 8, "name": "Some Records", "isAnimationStudio": False}}]},
    "mainStudios": {"nodes": [{"id": 7, "name": "Studio Moon", "isAnimationStudio": True, "media": {"nodes": [
        node(100, "Yoru no Tabi"), node(101, "Yoru no Tabi 2"), node(300, "Moon Work A"), node(301, "Moon Work B", cover=False),
        node(500, "Recommended One")]}}]},
    "staff": {"edges": [{"role": "Original Creator", "node": {"id": 1, "name": {"full": "Ana Author ", "native": None}, "image": {"medium": None}}},
                        {"role": "Director", "node": {"id": 2, "name": {"full": "Dee Director", "native": "監督"}, "image": {"medium": "https://s4.anilist.co/file/staff/2.jpg"}}},
                        {"role": "Script (eps 1-3)", "node": {"id": 2, "name": {"full": "Dee Director", "native": "監督"}, "image": {"medium": None}}},
                        {"role": "Key Animation", "node": {"id": 3, "name": {"full": "Kay Animator", "native": None}, "image": {"medium": None}}},
                        {"role": "Music", "node": {"id": 4, "name": {"full": "Mu Composer", "native": None}, "image": {"medium": None}}}]},
    "characters": {"edges": [
        {"role": "MAIN", "node": {"id": 11, "name": {"full": "Yoru", "native": "ヨル"}, "image": {"medium": "https://s4.anilist.co/file/char/11.jpg"}},
         "voiceActors": [{"id": 21, "name": {"full": "Kana Seiyuu", "native": "声優"}, "image": {"medium": None}, "languageV2": "Japanese"},
                         {"id": 22, "name": {"full": "Kim Korean", "native": None}, "image": {"medium": None}, "languageV2": "Korean"},
                         {"id": 23, "name": {"full": "Erin English", "native": None}, "image": {"medium": None}, "languageV2": "English"}]},
        {"role": "SUPPORTING", "node": {"id": 12, "name": {"full": "Cat", "native": None}, "image": {"medium": None}}, "voiceActors": []}]},
    "relations": {"edges": [
        {"relationType": "SOURCE", "node": node(900, "Yoru no Tabi", typ="MANGA", fmt="NOVEL")},
        {"relationType": "SEQUEL", "node": node(101, "Yoru no Tabi 2", year=2026)},
        {"relationType": "PREQUEL", "node": node(99, "Yoru no Tabi 0", year=2022)},
        {"relationType": "SIDE_STORY", "node": node(102, "Yoru no Tabi OVA", fmt="OVA")},
        {"relationType": "ALTERNATIVE", "node": node(103, "Yoru no Tabi (2010)", year=2010)},
        {"relationType": "SUMMARY", "node": node(104, "Yoru Recap", fmt="MOVIE")},
        {"relationType": "CHARACTER", "node": node(105, "Yoru Chibi", fmt="ONA")},
        {"relationType": "OTHER", "node": node(101, "Yoru no Tabi 2", year=2026)},           # same anime again
        {"relationType": "ADAPTATION", "node": node(901, "Yoru Manga", typ="MANGA", fmt="MANGA")}]},
    "recommendations": {"nodes": [{"rating": 30, "mediaRecommendation": node(500, "Recommended One")},
                                  {"rating": 9, "mediaRecommendation": node(102, "Yoru no Tabi OVA", fmt="OVA")},   # already a side story
                                  {"rating": 0, "mediaRecommendation": node(501, "Nobody Voted")},
                                  {"rating": 5, "mediaRecommendation": node(502, "Some Manga", typ="MANGA")},
                                  {"rating": 4, "mediaRecommendation": node(100, "Yoru no Tabi")}]},           # itself
}

KITSU_ANIME = {"id": "4242", "type": "anime", "attributes": {
    "averageRating": "79.83", "ratingRank": 1500, "popularityRank": 2400, "userCount": 9000, "favoritesCount": 70,
    "ageRating": "PG", "ageRatingGuide": "Teens 13 or older", "slug": "yoru-no-tabi", "subtype": "TV"}}
MAL_ANIME = {"id": 5100, "mean": 8.04, "rank": 812, "popularity": 1503, "num_list_users": 120000, "num_scoring_users": 61000}


class Images:
    def register(self, url, width=None):
        return f"/img?{url}" if url else None


def anilist_fake(calls, media=MEDIA, fail=None):
    def transport(payload):
        calls.append(payload)
        if fail:
            raise fail
        assert payload["operationName"] == "Info", payload
        mid = payload["variables"]["id"]
        return {"data": {"Media": copy.deepcopy(media) if mid == media["id"] else None}}
    return transport


def web_fake(calls, kitsu=None, mal=None):
    """Kitsu mappings + MAL API. kitsu: {(site, id): [included anime...]} ; mal: body or an exception."""
    kitsu = {("anilist/anime", "100"): [KITSU_ANIME]} if kitsu is None else kitsu

    def transport(url, headers):
        calls.append((url, dict(headers)))
        u = urllib.parse.urlsplit(url)
        qs = dict(urllib.parse.parse_qsl(u.query))
        if u.hostname == "kitsu.app":
            if isinstance(kitsu, Exception):
                raise kitsu
            inc = kitsu.get((qs.get("filter[externalSite]"), qs.get("filter[externalId]")), [])
            return 200, {}, json.dumps({"data": [], "included": inc}).encode()
        if u.hostname == "api.myanimelist.net":
            if isinstance(mal, Exception):
                raise mal
            return (200, {}, json.dumps(mal).encode()) if mal else (404, {}, b"")
        return 404, {}, b""
    return transport


def run(coro):
    return asyncio.run(coro)


class Shaping(unittest.TestCase):
    def test_titles_synopsis_tags_trailer_links(self):
        t = ai.titles(MEDIA)
        self.assertEqual((t["display"], t["romaji"], t["native"]), ("Night Journey", "Yoru no Tabi", "夜の旅"))
        self.assertEqual(t["aka"], ["YnT", "Yoru"])                          # no blanks, nothing repeated
        self.assertEqual(ai.synopsis(MEDIA["description"]), "A girl walks at night.\n The end.")   # spoiler block gone
        self.assertEqual(ai.tags(MEDIA), {"items": ["Night"], "hidden_spoilers": 1})
        self.assertEqual(ai.trailer(MEDIA["trailer"])["url"], "https://www.youtube.com/watch?v=abcDEF123")
        self.assertIsNone(ai.trailer({"id": "abc<script>", "site": "youtube"}))
        self.assertIsNone(ai.trailer({"id": "abcDEF123", "site": "dailymotion"}))
        ln = ai.links(MEDIA, "yoru-no-tabi")
        self.assertEqual([s["site"] for s in ln["streaming"]], ["Crunchyroll"])   # disabled, unsafe, http, duplicate: out
        self.assertEqual((ln["official"], ln["kitsu"], ln["mal"]),
                         ("https://yoru.example.jp/", "https://kitsu.app/anime/yoru-no-tabi", "https://myanimelist.net/anime/5100"))
        self.assertIsNone(ai.links(MEDIA, "../evil")["kitsu"])
        for bad in ("javascript:x", "http://a.b", "https://user:pw@a.b/", "https://a.b/\nx", None, 5, "https://"):
            self.assertIsNone(ai.safe_url(bad), bad)

    def test_staff_characters_studios(self):
        st = ai.staff(MEDIA["staff"]["edges"])
        self.assertEqual([(p["name"], p["roles"]) for p in st],
                         [("Ana Author", ["Original creator"]), ("Dee Director", ["Director", "Screenplay"]), ("Mu Composer", ["Music"])])
        ch = ai.characters(MEDIA["characters"]["edges"])
        self.assertEqual([(c["name"], c["role"], (c["japanese"] or {}).get("name"), (c["english"] or {}).get("name")) for c in ch],
                         [("Yoru", "Main", "Kana Seiyuu", "Erin English"), ("Cat", "Supporting", None, None)])
        self.assertEqual(ai.studios(MEDIA), {"animation": ["Studio Moon"], "producers": ["Some Records"]})

    def test_relations_are_classified_and_deduplicated(self):
        r = ai.relations(MEDIA, {101})
        self.assertEqual([(i["relation"], i["anilist"]) for i in r["order"]], [("Prequel", 99), ("Sequel", 101)])
        self.assertTrue(next(i for i in r["order"] if i["anilist"] == 101)["in_library"])
        self.assertEqual([(g["kind"], [i["anilist"] for i in g["items"]]) for g in r["groups"]],
                         [("order", [99, 101]), ("side", [102]), ("alternative", [103]), ("recap", [104]), ("other", [105])])
        # manga only as source material, opened on AniList (not as an anime page)
        self.assertEqual([(s["title"], s["format"], s["anilist"], s["url"]) for s in r["source"]],
                         [("Yoru no Tabi", "Light novel", None, "https://anilist.co/manga/900"),
                          ("Yoru Manga", "Manga", None, "https://anilist.co/manga/901")])
        # recommendations: votes > 0, anime only, not already related, not itself
        self.assertEqual([(i["anilist"], i["votes"]) for i in r["recommendations"]], [(500, 30)])
        # studio rail: the main animation studio's other works, minus everything shown above
        self.assertEqual((r["studio"]["name"], [i["anilist"] for i in r["studio"]["items"]]), ("Studio Moon", [300, 301]))
        self.assertIsNone(r["studio"]["items"][1]["poster"])                 # no cover: the page draws a title card
        ids = [i["anilist"] for g in r["groups"] for i in g["items"]] + [i["anilist"] for i in r["recommendations"]] \
            + [i["anilist"] for i in r["studio"]["items"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn(100, ids)

    def test_studio_rail_needs_a_main_animation_studio(self):
        m = copy.deepcopy(MEDIA)
        m["studios"]["edges"][0]["isMain"] = False                           # the alias answer is not trusted alone
        self.assertIsNone(ai.relations(m, set())["studio"])
        m = copy.deepcopy(MEDIA)
        m["mainStudios"]["nodes"][0]["isAnimationStudio"] = False
        self.assertIsNone(ai.relations(m, set())["studio"])

    def test_ratings_keep_their_scales_and_never_invent_zero(self):
        a = ai.anilist_rating(MEDIA, 123, False)
        self.assertEqual((a["status"], a["value"], a["scale"], a["display"], a["votes"], a["members"], a["favourites"]),
                         ("ok", 81.0, 100.0, "81%", 100, 50000, 1200))
        self.assertEqual((a["rank"], a["popularity_rank"], a["mean"]), (300, 900, 80))
        self.assertEqual([d["score"] for d in a["distribution"]], [10, 50, 100])
        self.assertEqual([r["text"] for r in a["rankings"]],
                         ["#300 highest rated all time", "#900 most popular all time", "#40 highest rated Spring 2024"])
        none = ai.anilist_rating({**MEDIA, "averageScore": None}, 1, False)
        self.assertEqual((none["status"], none["value"], none["members"]), ("unavailable", None, 50000))   # counts stay
        m = ai.mal_rating(MAL_ANIME, 5100, True, 1, False)
        self.assertEqual((m["value"], m["scale"], m["display"], m["votes"], m["members"], m["rank"], m["popularity_rank"]),
                         (8.04, 10.0, "8.04/10", 61000, 120000, 812, 1503))
        self.assertIn("Client ID", ai.mal_rating(None, 5100, False, None, False)["note"])
        self.assertEqual(ai.mal_rating(None, 5100, False, None, False)["url"], "https://myanimelist.net/anime/5100")
        self.assertIsNone(ai.mal_rating(None, None, True, None, False)["url"])
        self.assertEqual(ai.mal_rating({**MAL_ANIME, "mean": None}, 5100, True, 1, False)["status"], "unavailable")
        self.assertEqual(ai.mal_rating({**MAL_ANIME, "mean": 0}, 5100, True, 1, False)["status"], "unavailable")
        k = ai.kitsu_rating(KITSU_ANIME, False, None, False)
        self.assertEqual((k["value"], k["display"], k["members"], k["rank"], k["url"]),
                         (79.8, "79.8%", 9000, 1500, "https://kitsu.app/anime/yoru-no-tabi"))
        bad = copy.deepcopy(KITSU_ANIME)
        bad["attributes"]["averageRating"] = "n/a"
        self.assertEqual(ai.kitsu_rating(bad, False, None, False)["status"], "unavailable")
        self.assertIn("could not be asked", ai.kitsu_rating(None, True, None, False)["note"])
        self.assertIn("no entry", ai.kitsu_rating(None, False, None, False)["note"])
        self.assertEqual(ai.age_rating(MEDIA, KITSU_ANIME), {"rating": "PG", "guide": "Teens 13 or older", "source": "Kitsu",
                                                              "adult": False})
        num = copy.deepcopy(KITSU_ANIME)
        num["attributes"]["ageRatingGuide"] = "13"
        self.assertIsNone(ai.age_rating(MEDIA, num)["guide"])
        self.assertEqual(ai.age_rating({"isAdult": True}, None)["rating"], "18+")
        self.assertIsNone(ai.age_rating({"isAdult": False}, None))


class Service(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("anime-info")
        self.addCleanup(self.env.close)
        self.al_calls, self.web_calls = [], []

    def svc(self, keys=Keys(), anilist=None, web=None, cache="meta"):
        md = MetadataService(self.env.dir / cache, keys, Images(), transport=web or web_fake(self.web_calls, mal=MAL_ANIME))
        self.addCleanup(md.close)
        return ai.AnimeInfo(AniList(anilist or anilist_fake(self.al_calls)), md, Images())

    def test_full_page_with_a_mal_client_id(self):
        s = self.svc(Keys(mal_client_id="cid"))
        d = run(s.info(100, {99}))
        self.assertEqual((d["anilist"], d["mal"], d["kitsu"], d["format"], d["status"], d["source"]),
                         (100, 5100, "4242", "TV", "Airing", "Light novel"))
        self.assertEqual((d["start_date"], d["end_date"], d["next_episode"]), ("2024-04-06", None,
                                                                              {"episode": 5, "at": 1_800_000_000_000}))
        self.assertEqual({k: v["status"] for k, v in d["ratings"].items()}, {"anilist": "ok", "mal": "ok", "kitsu": "ok"})
        self.assertNotIn("combined", d["ratings"])                            # no aggregate score
        self.assertEqual(d["poster"], "/img?https://s4.anilist.co/file/cover/100xl.jpg")
        self.assertEqual(d["characters"][0]["japanese"]["image"], None)
        self.assertEqual(d["characters"][0]["image"], "/img?https://s4.anilist.co/file/char/11.jpg")
        self.assertEqual(d["relations"]["order"][0]["poster"], "/img?https://s4.anilist.co/file/cover/99.jpg")
        self.assertTrue(d["relations"]["order"][0]["in_library"])
        self.assertEqual(d["trailer"]["thumbnail"], "/img?https://i.ytimg.com/vi/abcDEF123/hqdefault.jpg")
        self.assertEqual(d["age_rating"]["source"], "Kitsu")
        self.assertEqual([(p["name"], p["status"]) for p in d["providers"]],
                         [("AniList", "ok"), ("Kitsu", "ok"), ("MyAnimeList", "ok")])
        mal = [c for c in self.web_calls if "myanimelist" in c[0]]
        self.assertEqual(len(mal), 1)
        self.assertIn("/v2/anime/5100?", mal[0][0])
        self.assertEqual(mal[0][1]["X-MAL-CLIENT-ID"], "cid")
        kit = [c[0] for c in self.web_calls if "kitsu" in c[0]]
        self.assertEqual(len(kit), 1)
        self.assertIn("filter%5BexternalSite%5D=anilist%2Fanime&filter%5BexternalId%5D=100", kit[0])
        # cached: neither AniList nor Kitsu nor MAL is asked again
        n_al, n_web = len(self.al_calls), len(self.web_calls)
        run(s.info(100, set()))
        self.assertEqual((len(self.al_calls), len(self.web_calls)), (n_al, n_web))

    def test_without_a_mal_key_mal_is_never_asked(self):
        d = run(self.svc().info(100, set()))
        self.assertEqual(d["ratings"]["mal"]["status"], "unavailable")
        self.assertEqual(d["providers"][2]["status"], "not_configured")
        self.assertFalse([c for c in self.web_calls if "myanimelist" in c[0]])

    def test_kitsu_mapping_falls_back_to_mal_id_and_refuses_two_candidates(self):
        web = web_fake(self.web_calls, kitsu={("myanimelist/anime", "5100"): [KITSU_ANIME]})
        d = run(self.svc(web=web).info(100, set()))
        self.assertEqual(d["kitsu"], "4242")
        two = web_fake(self.web_calls, kitsu={("anilist/anime", "100"): [KITSU_ANIME, {**KITSU_ANIME, "id": "9"}]})
        d = run(self.svc(web=two, cache="meta2").info(100, set()))
        self.assertIsNone(d["kitsu"])
        self.assertEqual(d["ratings"]["kitsu"]["status"], "unavailable")
        self.assertIsNone(d["age_rating"])

    def test_kitsu_and_mal_failures_are_notes(self):
        web = web_fake(self.web_calls, kitsu=MetadataError("kitsu down"), mal=MetadataError("mal down"))
        d = run(self.svc(Keys(mal_client_id="cid"), web=web).info(100, set()))
        self.assertEqual((d["ratings"]["anilist"]["status"], d["ratings"]["kitsu"]["status"], d["ratings"]["mal"]["status"]),
                         ("ok", "unavailable", "unavailable"))
        self.assertEqual({p["name"]: p["status"] for p in d["providers"]}, {"AniList": "ok", "Kitsu": "error", "MyAnimeList": "error"})
        self.assertEqual({p["provider"] for p in d["problems"]}, {"Kitsu", "MyAnimeList"})
        self.assertTrue(d["relations"]["groups"])                           # the rest of the page is intact

    def test_anilist_down_serves_the_saved_copy_or_fails_clearly(self):
        run(self.svc().info(100, set()))                                     # saved to disk
        down = self.svc(anilist=anilist_fake(self.al_calls, fail=AniListError("AniList is unreachable")))
        d = run(down.info(100, set()))                                       # a new client: nothing in memory
        self.assertTrue(d["stale"])
        self.assertTrue(d["ratings"]["anilist"]["stale"])
        self.assertEqual(d["providers"][0]["status"], "stale")
        self.assertEqual(d["titles"]["display"], "Night Journey")
        empty = self.svc(anilist=anilist_fake(self.al_calls, fail=AniListError("AniList is unreachable")), cache="meta3")
        with self.assertRaises(AniListError):
            run(empty.info(100, set()))
        with self.assertRaises(LookupError):
            run(self.svc().info(4040, set()))                               # AniList has no such anime

    def test_formats_and_missing_fields(self):
        film = {"id": 7, "title": {"romaji": "Eiga", "english": None, "native": None}, "format": "MOVIE", "status": "FINISHED",
                "episodes": 1, "duration": 107, "averageScore": None, "stats": None, "relations": None, "studios": None,
                "mainStudios": None, "staff": None, "characters": None, "recommendations": None, "trailer": None,
                "externalLinks": None, "tags": None, "rankings": None, "description": None, "coverImage": None}
        s = self.svc(anilist=anilist_fake(self.al_calls, media=film), web=web_fake(self.web_calls, kitsu={}))
        d = run(s.info(7, set()))
        self.assertEqual((d["format"], d["episodes"], d["duration_min"], d["synopsis"], d["poster"], d["trailer"]),
                         ("Movie", 1, 107, None, None, None))
        self.assertEqual(d["relations"], {"order": [], "groups": [], "source": [], "recommendations": [], "studio": None})
        self.assertEqual((d["ratings"]["anilist"]["status"], d["ratings"]["mal"]["status"]), ("unavailable", "unavailable"))
        self.assertIn("no MyAnimeList entry", d["ratings"]["mal"]["note"])
        self.assertEqual((d["staff"], d["characters"], d["studios"]), ([], [], {"animation": [], "producers": []}))


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-anime-info")
        with transaction(cls.env.conn):
            cls.series = ident_mod.resolve_anime_sh(cls.env.conn, {"anilist": 99, "title": "Yoru no Tabi 0", "episodes": 12})
            cls.film = ident_mod.resolve_anime_sh(cls.env.conn, {"anilist": 104, "title": "Yoru Recap", "format": "MOVIE",
                                                                 "episodes": 1})
            cls.local = ident_mod.resolve_file(cls.env.conn, str(cls.env.dir / "Quiet Field (2019).mkv"), duration=6000)
            works_mod.sync(cls.env.conn)
        cls.al_calls, cls.web_calls = [], []
        cls.app = make_app(cls.env, anilist_transport=anilist_fake(cls.al_calls), metadata_transport=web_fake(cls.web_calls))
        cls.c = client(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        cls.app.metadata.close()
        cls.env.close()

    def test_info_endpoint(self):
        r = self.c.get("/api/v1/anime/100/info")
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(d["titles"]["display"], "Night Journey")
        lib = {i["anilist"]: i["in_library"] for g in d["relations"]["groups"] for i in g["items"]}
        self.assertEqual((lib[99], lib[104], lib[101]), (True, True, False))   # records the tracker has
        self.assertTrue(d["poster"].startswith("/api/v1/img/"))               # artwork through the site's own proxy
        self.assertEqual(self.c.get("/api/v1/anime/4040/info").json()["error"]["code"], "not_found")
        self.assertEqual(self.c.get("/api/v1/anime/abc/info").status_code, 404)

    def test_anilist_offline_without_a_saved_copy_is_502(self):
        app = make_app(self.env, web_cache=self.env.dir / "cache-web-offline")
        c = client(app)
        try:
            r = c.get("/api/v1/anime/100/info")
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (502, "anilist_unavailable"))
        finally:
            c.close()
            app.metadata.close()

    def test_anime_film_opens_its_anime_page_and_search_names_pages(self):
        from watchweb import views
        with self.app.ro() as c:
            works = self.app._works(c)
            row = dict(c.execute("SELECT m.*, mp.* FROM media m LEFT JOIN media_progress mp ON mp.media_id = m.id WHERE m.id=?",
                                 (self.film,)).fetchone())
            it = views.item(c, self.app.cfg, {**row, "id": self.film}, works)
            row = dict(c.execute("SELECT m.*, mp.* FROM media m LEFT JOIN media_progress mp ON mp.media_id = m.id WHERE m.id=?",
                                 (self.local,)).fetchone())
            film_item = views.item(c, self.app.cfg, {**row, "id": self.local}, works)
        self.assertEqual((it["kind"], it["work_id"], it["show"]["anime"]), ("movie", None, 104))   # not the film page
        self.assertIsNotNone(film_item["work_id"])                                                 # films unchanged
        hits = {h["id"]: h for h in self.c.get("/api/v1/search?q=yoru").json()["items"]}
        self.assertEqual((hits[self.film]["anime"], hits[self.film]["work_id"]), (104, None))
        self.assertEqual((hits[self.series]["anime"], hits[self.series]["work_id"]), (99, None))
        h = self.c.get("/api/v1/search?q=quiet").json()["items"]
        self.assertEqual([(x["anime"], x["work_id"] is not None) for x in h], [(None, True)])


if __name__ == "__main__":
    unittest.main()
