"""Next / previous / episode-list in anime-sh's REAL playback loop, driven by the REAL wt-player in the bundled mpv.

Only the provider (a local file served as every episode) is replaced. The key press goes through mpv's own input layer
(`keypress`), wt-player sets the user-data handshake, anime-sh's patched MpvPlaybackHandle reads it, `_track` ends the
episode and `play_and_track` starts the chosen one - and the tracker records WHY the first session ended.

Asserted end to end:
  * pressing Next on episode 1 starts episode 2 (no seek to the end),
  * episode 1 is NOT recorded as completed - neither in anime-sh's library nor by the tracker - and its resume point
    is where the viewer was, not the end of the file,
  * the tracker's session for episode 1 says end_cause 'next',
  * an episode picked from the list (jump to 3) behaves the same.
"""

import asyncio
import os
import sys
import unittest

from tests.helpers import MPV, ROOT, TrackerEnv, make_media
from tests.integration.test_anime_sh import ANILIST_ID, ENV_DIR, HAVE_ANIME_SH, _fakes


@unittest.skipUnless(HAVE_ANIME_SH, "anime-sh is not installed in envs\\anime-sh")
class AnimeNext(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv(self._testMethodName)
        self.saved_env = os.environ.copy()
        from watchtracker.adapters import anime_sh as adapter
        os.environ.update(self.env.env(ANIME_SH_HOME=adapter.home(self.env.paths)))
        self.media = make_media("anime-ep.mkv", 14)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.saved_env)
        self.env.close()

    async def _run(self, plan, start_episode=1.0):
        """plan: per play() call, the action after ~2 s: 'next' | 'prev' | 'goto3' | 'quit'."""
        from anime_sh.app.playback import PlaybackService
        from anime_sh.app.providers import ProviderManager
        from anime_sh.config.paths import user_db_path
        from anime_sh.domain.models import Anime, AnimeId, Format, Title
        from anime_sh.infra.db.database import Database
        from anime_sh.infra.db.library import SqliteLibrary
        from anime_sh.infra.players.mpv import MpvPlayer

        calls = []

        class Driven(MpvPlayer):
            async def play(self, stream, *, title, start_s=0, context=None):
                handle = await super().play(stream, title=title, start_s=start_s, context=context)
                action = plan[len(calls)] if len(calls) < len(plan) else "quit"
                calls.append((context.episode, action))

                async def act():
                    await asyncio.sleep(2.5)
                    if action == "next":
                        handle._send("keypress", "n")
                    elif action == "prev":
                        handle._send("keypress", "p")
                    elif action == "goto3":
                        handle._send("set_property", "user-data/wt/skipped", "next")
                        handle._send("set_property", "user-data/wt/goto", "3")
                    else:
                        handle._send("quit")
                asyncio.ensure_future(act())
                return handle

        provider, resolver = _fakes(str(self.media))
        db = Database(user_db_path(), migrations_dir="migrations")
        library = SqliteLibrary(db)
        svc = PlaybackService(
            providers=ProviderManager([provider]), resolvers=[resolver], player=Driven(binary=str(MPV)),
            library=library, quality="best", skip_intro=False, auto_next=True, tracker=None)
        anime = Anime(id=AnimeId(anilist=ANILIST_ID, mal=52991),
                      title=Title(romaji="Sousou no Frieren", english="Frieren: Beyond Journey's End"),
                      format=Format.TV, episode_count=3, year=2023)
        await svc.play_and_track(anime, start_episode)
        progress = {n: await library.get_progress(anime.id, n) for n in (1.0, 2.0, 3.0)}
        await db.close()
        return calls, progress

    def sessions(self):
        self.env.ingest()
        rows = self.env.all("SELECT m.identity_key AS k, s.end_cause, s.completed, s.last_position, s.end_reason"
                            " FROM playback_session s JOIN media m ON m.id=s.media_id ORDER BY s.started_at")
        return [dict(r) for r in rows]

    def test_next_starts_the_following_episode_without_marking_the_skipped_one_watched(self):
        calls, progress = asyncio.run(self._run(["next", "quit"]))
        self.assertEqual([c[0] for c in calls], [1.0, 2.0])
        p1 = progress[1.0]
        self.assertIsNotNone(p1)
        self.assertFalse(p1.completed, "anime-sh must not record a skipped episode as completed")
        self.assertLess(p1.position_s, 10, "the resume point is where the viewer pressed Next, not the end of the file")
        self.assertIsNotNone(progress[2.0])
        rows = self.sessions()
        self.assertEqual([r["k"] for r in rows], [f"anilist:{ANILIST_ID}:e1", f"anilist:{ANILIST_ID}:e2"])
        self.assertEqual([r["end_cause"] for r in rows], ["next", "closed"])
        self.assertEqual(rows[0]["completed"], 0, "the tracker does not count the skipped episode either")

    def test_an_episode_picked_from_the_list_is_played_next(self):
        calls, progress = asyncio.run(self._run(["goto3", "quit"]))
        self.assertEqual([c[0] for c in calls], [1.0, 3.0])             # 2 was skipped over by the choice
        self.assertFalse(progress[1.0].completed)
        self.assertIsNone(progress[2.0])
        rows = self.sessions()
        self.assertEqual(rows[0]["end_cause"], "next")


if __name__ == "__main__":
    unittest.main()
