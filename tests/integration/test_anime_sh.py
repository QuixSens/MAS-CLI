"""anime-sh's real playback path: PlaybackService -> MpvPlayer -> bundled mpv.

Only the network side is replaced (a provider that returns a local file as the
episode stream). Everything else is anime-sh's own code: its IPC-driven
tracking loop, intro skip (a real seek), its SQLite progress store, and the
identity hand-off added by the integration patch.
"""

import asyncio
import os
import sys
import time
import unittest

from tests.helpers import MPV, ROOT, TrackerEnv, approx, make_media

ENV_DIR = ROOT / "envs" / "anime-sh"
HAVE_ANIME_SH = (ENV_DIR / "anime_sh").exists()
if HAVE_ANIME_SH and str(ENV_DIR) not in sys.path:
    sys.path.insert(0, str(ENV_DIR))

ANILIST_ID = 154587


def _fakes(path: str):
    from anime_sh.domain.models import (Episode, ProviderRef, SkipRange, SkipTimes, Stream, StreamCandidate,
                                        StreamKind)

    class LocalProvider:
        name = "localtest"
        priority = 100
        api_version = 1

        async def match(self, anime, audio):
            return ProviderRef(provider=self.name, anime_key="k", audio=audio)

        async def search(self, query, audio):
            return []

        async def episodes(self, ref, anime_id):
            return [Episode(anime_id=anime_id, number=n, provider_ref=ref, episode_key=f"e{n:g}")
                    for n in (1.0, 2.0, 3.0)]

        async def candidates(self, episode):
            return [StreamCandidate(host="localfile", url=path)]

    class LocalResolver:
        name = "localfile"
        api_version = 1

        def handles(self, c):
            return c.host == "localfile"

        async def resolve(self, c):
            # An opening at 2-5 s, like AniSkip data: anime-sh will seek over it.
            return [Stream(url=c.url, kind=StreamKind.MP4, skip_times=SkipTimes(op=SkipRange(2, 5)))]

    return LocalProvider(), LocalResolver()


@unittest.skipUnless(HAVE_ANIME_SH, "anime-sh is not installed in envs\\anime-sh")
class AnimeShPlayback(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv(self._testMethodName)
        self.saved_env = os.environ.copy()
        # What run-anime.ps1 sets for anime-sh, plus test isolation for mpv.
        from watchtracker.adapters import anime_sh as adapter
        os.environ.update(self.env.env(ANIME_SH_HOME=adapter.home(self.env.paths)))
        self.media = make_media("anime-ep.mkv", 14)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved_env)
        self.env.close()

    async def _play(self, episode: float):
        from anime_sh.app.playback import PlaybackService
        from anime_sh.app.providers import ProviderManager
        from anime_sh.config.paths import user_db_path
        from anime_sh.domain.models import Anime, AnimeId, Format, Title
        from anime_sh.infra.db.database import Database
        from anime_sh.infra.db.library import SqliteLibrary
        from anime_sh.infra.players.mpv import MpvPlayer

        provider, resolver = _fakes(str(self.media))
        db = Database(user_db_path(), migrations_dir="migrations")
        library = SqliteLibrary(db)
        svc = PlaybackService(
            providers=ProviderManager([provider]), resolvers=[resolver],
            player=MpvPlayer(binary=str(MPV)), library=library, quality="best",
            skip_intro=True, auto_next=False, tracker=None,     # AniList: not used
        )
        anime = Anime(id=AnimeId(anilist=ANILIST_ID, mal=52991),
                      title=Title(romaji="Sousou no Frieren", english="Frieren: Beyond Journey's End"),
                      format=Format.TV, episode_count=28, year=2023)
        await svc.play_and_track(anime, episode)
        progress = await library.get_progress(anime.id, episode)
        await db.close()
        return progress

    def test_anime_sh_playback_is_identified_and_recorded_once(self):
        app_progress = asyncio.run(self._play(2.0))
        self.assertIsNotNone(app_progress, "anime-sh recorded its own progress")
        self.assertTrue(app_progress.completed)
        self.env.ingest()
        sessions = self.env.all("SELECT * FROM playback_session")
        self.assertEqual(len(sessions), 1, "one viewing, one canonical session")
        s = sessions[0]
        m = self.env.one("SELECT * FROM media WHERE id=?", (s["media_id"],))
        self.assertEqual(m["identity_key"], f"anilist:{ANILIST_ID}:e2")
        self.assertEqual((s["source_app"], s["launcher"]), ("anime-sh", "anime-sh"))
        self.assertNotIn("anime-ep", m["title"], "identity came from anime-sh, not the file/URL")
        parent = self.env.one("SELECT * FROM media WHERE id=?", (m["parent_id"],))
        self.assertEqual(parent["title"], "Frieren: Beyond Journey's End")
        ext = {(r["namespace"], r["value"]) for r in self.env.all("SELECT * FROM media_external_id")}
        self.assertIn(("anilist", str(ANILIST_ID)), ext)
        self.assertIn(("mal", "52991"), ext)
        # The intro skip was a seek: 2-5 s is not counted as watched.
        self.assertEqual(s["seek_count"], 1)
        p = self.env.one("SELECT * FROM media_progress WHERE media_id=?", (s["media_id"],))
        approx(self, p["coverage_seconds"], 11.0, 1.0, "14 s minus the 3 s opening")
        self.assertEqual((s["completed"], s["completion_basis"]), (1, "eof"))

        # Both components observed the same playback; importing anime-sh's row
        # must not create a second viewing or override canonical progress.
        from watchtracker.adapters import anime_sh as adapter
        self.assertTrue(adapter.app_db_path(self.env.paths).exists())
        imp = adapter.import_history(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual((imp["progress_rows"], imp["imported"], imp["skipped_older_or_same"]), (1, 0, 1), imp)
        self.assertEqual(adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)["updated"], 0)

    def test_canonical_progress_reaches_anime_sh_resume(self):
        asyncio.run(self._play(3.0))
        self.env.ingest()
        from watchtracker.adapters import anime_sh as adapter
        # A newer viewing of the same episode recorded by the tracker (e.g. its
        # downloaded file played directly in mpv): stopped at 9 s.
        from tests.unit.test_ingest import Spool
        sp = Spool(self.env, t0=int(time.time() * 1000) + 5_000)
        sid = sp.session(r"D:\x\ep3.mkv", dur=14.0,
                         ident={"src": "anime-sh", "anilist": ANILIST_ID, "episode": 3, "title": "Frieren"})
        sp.play(sid, 0, 9, dur=14.0)
        sp.end(sid, "quit", 9, 14)
        sp.bye()
        self.env.ingestor.alive = lambda pid, started: False
        self.env.ingest()
        r = adapter.sync_back(self.env.conn, self.env.paths, self.env.cfg)
        self.assertEqual(r["updated"], 1, r)

        async def read():
            from anime_sh.config.paths import user_db_path
            from anime_sh.domain.models import AnimeId
            from anime_sh.infra.db.database import Database
            from anime_sh.infra.db.library import SqliteLibrary
            db = Database(user_db_path(), migrations_dir="migrations")
            lib = SqliteLibrary(db)
            prog = await lib.get_progress(AnimeId(anilist=ANILIST_ID), 3.0)
            await db.close()
            return prog

        prog = asyncio.run(read())
        self.assertEqual((prog.position_s, prog.completed), (9, False))
        self.assertTrue(prog.resumable)


if __name__ == "__main__":
    unittest.main()
