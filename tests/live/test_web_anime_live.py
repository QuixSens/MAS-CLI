"""Live (internet; opt-in): anime through the website with anime-sh's real
providers, resolvers and proxy, in an isolated data directory, mpv headless.

  vendor\\python\\python.exe -s -m unittest tests.live.test_web_anime_live -v

Plays episode 1 of a well-known show with the best available source, then
pinned to each other provider anime-sh lists for it, and records whether the
de-obfuscating proxy was used for that host (it is only needed by some CDNs,
so that part is reported, not asserted). Results: tests\\results\\web-anime-live.json.
Streaming sites change; a failure here names the step that failed.
"""

import json
import os
import time
import unittest
from unittest import mock

import tests.web  # noqa: F401  - envs\\web + envs\\web-test on sys.path
from starlette.testclient import TestClient

from tests.helpers import ROOT, TrackerEnv
from tests.web.common import BASE, PORT, post
from tests.web.test_web_playback import BackgroundIngest
from watchweb.app import WebApp

ANILIST = 154587          # Frieren: Beyond Journey's End


class LiveAnime(unittest.TestCase):
    def test_live_search_sources_play(self):
        env = TrackerEnv("web-anime-live")
        patch = mock.patch.dict(os.environ, env.env())
        patch.start()
        ingest = BackgroundIngest(env.paths, env.cfg)
        ingest.start()
        app = WebApp(env.paths, env.cfg, frontend_dir=None, start_daemon=False, port=PORT)
        c = TestClient(app.asgi, base_url=BASE, follow_redirects=False)
        c.__enter__()
        report = {"plays": []}
        try:
            c.get(f"/launch?t={app.sessions.new_launch_token()}")
            t0 = time.time()
            r = c.get("/api/v1/anime/search?q=frieren")
            if r.status_code == 200:
                hits = r.json()["items"]
                report["search"] = {"ms": round((time.time() - t0) * 1000), "top": [(h["anilist"], h["title"]) for h in hits[:3]]}
                self.assertIn(ANILIST, [h["anilist"] for h in hits])
            else:
                # AniList down: record it, and give anime-sh's own cache the show (as a user who
                # watched it before would have), which is what the website falls back to.
                report["search"] = {"status": r.status_code, "error": r.json()["error"]}
                from anime_sh.domain.models import Anime, AnimeId, Format, Status, Title
                frieren = Anime(id=AnimeId(anilist=ANILIST, mal=52991),
                                title=Title(romaji="Sousou no Frieren", english="Frieren: Beyond Journey’s End",
                                            native="葬送のフリーレン"),
                                format=Format.TV, status=Status.FINISHED, episode_count=28, year=2023, duration_min=24)
                svc = app.anime
                c.portal.call(svc.container)
                c.portal.call(svc._c.library.save_anime, frieren)
                report["seeded_from_cache"] = True
            det = c.get(f"/api/v1/anime/{ANILIST}").json()
            report["detail"] = {"title": det["title"], "episodes": det["episodes"], "cover": bool(det["cover"])}
            if det["cover"]:
                img = c.get(det["cover"])
                report["cover_fetch"] = (img.status_code, img.headers.get("content-type"), len(img.content))
            t0 = time.time()
            sources = c.get(f"/api/v1/anime/{ANILIST}/sources?audio=sub").json()["items"]
            report["sources"] = {"ms": round((time.time() - t0) * 1000), "list": [(s["provider"], s["title"], s["episodes"]) for s in sources]}
            self.assertTrue(sources, "no provider lists the show")
            eps = c.get(f"/api/v1/anime/{ANILIST}/episodes?audio=sub").json()
            report["episodes"] = {"ms": eps["ms"], "available": len(eps["available"]), "error": eps["error"]}

            def play(source_id=None):
                body = {"anime": {"anilist": ANILIST, "episode": 1, **({"source": source_id} if source_id else {})},
                        "from_start": True}
                t = time.time()
                j = post(c, "/api/v1/play", body).json()
                deadline = time.time() + 150
                while time.time() < deadline:
                    j = c.get(f"/api/v1/jobs/{j['id']}").json()
                    if j["state"] in ("playing", "failed", "ended", "cancelled"):
                        break
                    time.sleep(0.5)
                out = {"source": source_id, "state": j["state"], "message": j["message"], "after_s": round(time.time() - t, 1),
                       "launches": [{k: e.get(k) for k in ("host", "proxied", "provider", "start_s")}
                                    for e in j["events"] if e["kind"] == "launching"],
                       "status": [e["message"] for e in j["events"] if e["kind"] == "status"][-6:]}
                if j["state"] == "playing":
                    time.sleep(10)
                    post(c, f"/api/v1/jobs/{j['id']}/stop", {})
                    deadline = time.time() + 30
                    while time.time() < deadline and c.get(f"/api/v1/jobs/{j['id']}").json()["state"] not in ("ended", "failed"):
                        time.sleep(0.5)
                    time.sleep(1.5)
                    s = env.one("SELECT s.launcher, s.end_reason, s.active_seconds, m.identity_key FROM playback_session s"
                                " JOIN media m ON m.id = s.media_id ORDER BY s.started_at DESC LIMIT 1")
                    out["session"] = dict(s) if s else None
                report["plays"].append(out)
                return out

            best = play()
            self.assertEqual(best["state"], "playing", best)
            self.assertEqual(best["session"]["identity_key"], "anilist:154587:e1")
            self.assertEqual(best["session"]["launcher"], "anime-sh")
            used = {l["provider"] for l in best["launches"]}
            for s in sources:
                if s["provider"] not in used:
                    play(s["id"])
                    used.add(s["provider"])
        finally:
            (ROOT / "tests" / "results" / "web-anime-live.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            c.__exit__(None, None, None)
            ingest.stop.set()
            ingest.join(10)
            patch.stop()
            env.close(keep=True)


if __name__ == "__main__":
    unittest.main()
