"""A stream found ahead of Play is handed to that play, once, and the engine's own walk still follows."""
import asyncio
import unittest
from types import SimpleNamespace

from watchweb.anime import AnimeService


class PreparedAnimeStream(unittest.TestCase):
    def test_it_comes_first_then_the_ordinary_walk_and_only_once(self):
        walked = []

        async def walk(anime, episode, audio, refs=None, *, allow_local=False, report=None):
            walked.append(episode)
            yield ("ep", SimpleNamespace(url="https://a/1"), "p", "h")
        service = AnimeService.__new__(AnimeService)
        c = SimpleNamespace(playback=SimpleNamespace(_candidate_streams=walk))
        anime = SimpleNamespace(id=SimpleNamespace(anilist=7))

        async def urls():
            return [s.url async for _e, s, _p, _h in c.playback._candidate_streams(anime, 1, "sub")]

        async def go():
            ready = service._ready_streams(c)
            ready[(7, 1.0, "sub", False, "None")] = (__import__("time").monotonic(), ("ep", SimpleNamespace(url="https://a/early"), "p", "h"))
            return await urls(), await urls()
        first, second = asyncio.run(go())
        self.assertEqual(first, ["https://a/early", "https://a/1"])
        self.assertEqual(second, ["https://a/1"])
        self.assertEqual(walked, [1, 1])
