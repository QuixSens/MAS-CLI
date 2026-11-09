"""The direct AniList client (watchweb.anilist): cache, in-flight sharing, stale on
error, backoff, batched covers, and the pure helpers. A fake transport only -
nothing here touches the network."""

import asyncio
import io
import json
import time
import unittest
import urllib.error
from unittest import mock

from tests.helpers import TrackerEnv
from tests.web.anime_fakes import _anime, _media_json, anilist_transport
from tests.web.common import make_app
from watchweb import anilist as al
from watchweb.anilist import AniList, AniListError, aired_through

SHOWS = {1: "One", 2: "Two", 3: "Three"}
DISABLED = "The AniList API has been temporarily disabled due to severe stability issues."


def run(coro):
    return asyncio.run(coro)


class Client(unittest.TestCase):
    def test_cache_hit_does_not_call_transport(self):
        t = anilist_transport(SHOWS)

        async def go():
            a = AniList(t)
            first = await a.trending(5)
            second = await a.trending(5)
            self.assertEqual(first, second)
            self.assertEqual(len(first), 3)
            await a.trending(6)                          # another key
        run(go())
        self.assertEqual(t.calls, ["Trending", "Trending"])

    def test_identical_concurrent_queries_share_one_request(self):
        t = anilist_transport(SHOWS)

        async def go():
            a = AniList(t)
            r = await asyncio.gather(a.search("on"), a.search("ON "), a.search("on"))
            self.assertEqual([len(x) for x in r], [1, 1, 1])
        run(go())
        self.assertEqual(t.calls, ["Search"])

    def test_stale_value_served_on_error(self):
        t = anilist_transport(SHOWS)
        state = {"down": False}

        def flaky(payload):
            if state["down"]:
                raise AniListError("AniList is unreachable: boom")
            return t(payload)

        async def go():
            a = AniList(flaky)
            fresh = await a.trending(5)
            key, (exp, stored, data) = next(iter(a._cache.items()))
            a._cache[key] = (time.time() - 10, stored, data)          # expired, still stored
            state["down"] = True
            self.assertEqual(await a.trending(5), fresh)
            a._cache[key] = (time.time() - 10, time.time() - 8 * 86400, data)    # too old to trust
            with self.assertRaises(AniListError):
                await a.trending(5)
        run(go())

    def test_error_without_stale_value_raises(self):
        def down(payload):
            raise AniListError("AniList is unreachable: boom")

        with self.assertRaises(AniListError):
            run(AniList(down).trending())

    def test_429_backs_off_and_does_not_call_the_transport(self):
        calls = []

        def limited(payload):
            calls.append(payload["operationName"])
            raise AniListError("AniList is rate-limiting requests", 429, 30.0)

        async def go():
            a = AniList(limited)
            with self.assertRaises(AniListError) as first:
                await a.trending()
            self.assertEqual(first.exception.status, 429)
            with self.assertRaises(AniListError) as second:
                await a.search("x")
            self.assertIn("try again in about", str(second.exception))
            self.assertIn("rate-limiting", str(second.exception))
        run(go())
        self.assertEqual(calls, ["Trending"])

    def test_403_disabled_message_is_surfaced_and_backs_off(self):
        calls = []

        def disabled(payload):
            calls.append(1)
            raise AniListError(f"AniList: {DISABLED}", 403)

        async def go():
            a = AniList(disabled)
            for _ in range(2):
                with self.assertRaises(AniListError) as e:
                    await a.seasonal("FALL", 2026)
                self.assertIn("temporarily disabled", str(e.exception))
            self.assertGreater(a._blocked_until, time.time() + 30)
        run(go())
        self.assertEqual(len(calls), 1)

    def test_200_body_with_errors_and_null_data(self):
        body = {"errors": [{"message": DISABLED, "status": 403}], "data": None}
        with self.assertRaises(AniListError) as e:
            run(AniList(lambda p: body).trending())
        self.assertIn("temporarily disabled", str(e.exception))

    def test_media_404_when_null(self):
        with self.assertRaises(AniListError) as e:
            run(AniList(anilist_transport(SHOWS)).media(99))
        self.assertEqual(e.exception.status, 404)
        m = run(AniList(anilist_transport(SHOWS)).media(1))
        self.assertEqual(m["relations"], {"edges": []})

    def test_airing_returns_episode_airing_at_and_media(self):
        rows = run(AniList(anilist_transport(SHOWS)).airing(0, 10**10))
        self.assertEqual({r["media"]["id"] for r in rows}, set(SHOWS))
        self.assertTrue(all(r["episode"] == 3 and r["airingAt"] > time.time() for r in rows))

    def test_cache_is_capped(self):
        a = AniList(anilist_transport(SHOWS))

        async def go():
            for i in range(al.CACHE_MAX + 20):
                await a.search(f"q{i}")
        run(go())
        self.assertEqual(len(a._cache), al.CACHE_MAX)


class Covers(unittest.TestCase):
    def test_concurrent_calls_become_one_request(self):
        t = anilist_transport(SHOWS)
        seen = []

        def spy(payload):
            seen.append(payload["variables"]["ids"])
            return t(payload)

        async def go():
            a = AniList(spy)
            r = await asyncio.gather(a.covers([1]), a.covers([2, 3]), a.covers([1, 99]))
            self.assertEqual(sorted(r[0]), [1])
            self.assertEqual(sorted(r[1]), [2, 3])
            self.assertEqual(sorted(r[2]), [1])                          # 99: AniList did not return it -> absent
            self.assertEqual(r[0][1]["poster"], "https://s4.anilist.co/file/cover/1.jpg")
            self.assertEqual(r[0][1]["banner"], "https://s4.anilist.co/file/banner/1.jpg")
            await a.covers([1, 2])                                       # per-id cache: no new request
        run(go())
        self.assertEqual(len(seen), 1)
        self.assertEqual(sorted(seen[0]), [1, 2, 3, 99])

    def test_more_than_50_ids_are_chunked(self):
        seen = []

        def spy(payload):
            seen.append(len(payload["variables"]["ids"]))
            return {"data": {"Page": {"media": []}}}

        r = run(AniList(spy).covers(list(range(1, 121))))
        self.assertEqual((r, sorted(seen)), ({}, [20, 50, 50]))

    def test_errors_reach_every_waiter(self):
        def down(payload):
            raise AniListError(f"AniList: {DISABLED}", 403)

        async def go():
            a = AniList(down)
            res = await asyncio.gather(a.covers([1]), a.covers([2]), return_exceptions=True)
            self.assertTrue(all(isinstance(x, AniListError) and "disabled" in str(x) for x in res), res)
        run(go())


class Transport(unittest.TestCase):
    def http_error(self, code, body, headers=None):
        return urllib.error.HTTPError(al.API, code, "x", headers or {}, io.BytesIO(json.dumps(body).encode()))

    def test_http_errors_map_to_anilist_errors(self):
        body = {"errors": [{"message": DISABLED, "status": 403}], "data": None}
        with mock.patch.object(al.urllib.request, "urlopen", side_effect=self.http_error(403, body)):
            with self.assertRaises(AniListError) as e:
                al.urllib_transport({"operationName": "X", "query": "query X { a }"})
        self.assertEqual(e.exception.status, 403)
        self.assertIn(DISABLED, str(e.exception))
        with mock.patch.object(al.urllib.request, "urlopen",
                               side_effect=self.http_error(429, {}, {"Retry-After": "42"})):
            with self.assertRaises(AniListError) as e:
                al.urllib_transport({})
        self.assertEqual((e.exception.status, e.exception.retry_after), (429, 42.0))
        with mock.patch.object(al.urllib.request, "urlopen", side_effect=urllib.error.URLError("no route")):
            with self.assertRaises(AniListError) as e:
                al.urllib_transport({})
        self.assertIsNone(e.exception.status)

    def test_success_returns_parsed_body(self):
        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        with mock.patch.object(al.urllib.request, "urlopen", return_value=Resp(b'{"data": {"ok": 1}}')) as m:
            self.assertEqual(al.urllib_transport({"operationName": "X"}), {"data": {"ok": 1}})
        req = m.call_args[0][0]
        self.assertEqual(req.get_header("User-agent"), "watch-tracker-web")
        self.assertEqual(m.call_args[1]["timeout"], 12)


class Helpers(unittest.TestCase):
    def test_aired_through(self):
        now_ms = 1_000_000_000_000
        nxt = lambda ep, at: {"nextAiringEpisode": {"episode": ep, "airingAt": at}}   # noqa: E731
        self.assertIsNone(aired_through({}))
        self.assertIsNone(aired_through({"nextAiringEpisode": None}))
        self.assertEqual(aired_through(nxt(5, now_ms // 1000 + 3600), now_ms), 4)       # still ahead
        self.assertEqual(aired_through(nxt(5, now_ms // 1000 - 3600), now_ms), 5)       # already aired
        self.assertEqual(aired_through(nxt(1, now_ms // 1000 + 3600), now_ms), 0)

    def test_title_synopsis_studio(self):
        self.assertEqual(al.preferred_title({"title": {"romaji": "R", "native": "N"}}), "R")
        self.assertEqual(al.preferred_title({"title": {"english": "E", "romaji": "R"}}), "E")
        self.assertEqual(al.preferred_title({}), "Unknown")
        self.assertEqual(al.clean_synopsis("a<br>b &amp; <i>c</i>"), "a\nb & c")
        self.assertIsNone(al.clean_synopsis(None))
        self.assertEqual(al.main_studio({"nodes": [{"name": "A"}, {"name": "B", "isAnimationStudio": True}]}), "B")
        self.assertIsNone(al.main_studio(None))


class Shaping(unittest.TestCase):
    """dto_raw (AniList JSON) and dto (anime-sh's model) must give the page the same shape."""

    @classmethod
    def setUpClass(cls):
        cls.env = TrackerEnv("web-anilist-shape")
        cls.app = make_app(cls.env)

    @classmethod
    def tearDownClass(cls):
        cls.app.jobs.stop()
        cls.env.close()

    def test_dto_raw_has_the_keys_of_dto(self):
        if not self.app.anime.available:
            self.skipTest("anime-sh is not installed")
        self.app.anime.dto(_anime(7, "Seven"))                        # imports anime_sh models via the fakes
        raw = self.app.anime.dto_raw(_media_json(7, "Seven"))
        self.assertEqual(set(raw), set(self.app.anime.dto(_anime(7, "Seven"))))
        self.assertEqual((raw["anilist"], raw["title"], raw["format"], raw["status"], raw["year"]),
                         (7, "Seven", "TV", "FINISHED", 2020))
        self.assertTrue(raw["cover"].startswith("/api/v1/img/"))
        self.assertEqual(self.app.artwork.lookup("anilist:7")["poster"], "https://s4.anilist.co/file/cover/7.jpg")

    def test_dto_raw_keys_are_the_documented_ones(self):
        raw = self.app.anime.dto_raw(_media_json(7, "Seven"))
        self.assertEqual(set(raw), {
            "anilist", "mal", "title", "titles", "format", "status", "episodes", "aired_through", "season", "year",
            "genres", "synopsis", "score", "popularity", "studio", "duration_min", "cover", "banner",
            "next_airing_episode", "next_airing_at"})
        m = {**_media_json(8, "Eight"), "format": "UNKNOWN",
             "nextAiringEpisode": {"episode": 4, "airingAt": 2_000_000_000}}
        d = self.app.anime.dto_raw(m)
        self.assertEqual((d["format"], d["next_airing_episode"], d["next_airing_at"]), (None, 4, 2_000_000_000_000))


if __name__ == "__main__":
    unittest.main()
