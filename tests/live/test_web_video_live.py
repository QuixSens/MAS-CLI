"""Live (internet; opt-in): Movies & Series through the website with MovieBox-TUI's
real providers, in an isolated data directory, mpv headless.

  vendor\\python\\python.exe -s -m unittest tests.live.test_web_video_live -v

Steps, each reported as passed / failed / not_executed (with the reason) in
tests\\results\\web-video-live.json:

  moviebox_movie    search, details, releases, an external subtitle when the
                    release has one, Play, the right identity in watch.db,
                    Resume within 1 s of the tracker's position, MovieBox-TUI's
                    own history shows the same progress, nothing re-imported
  moviebox_episode  a series episode (identity ...:s1e1, kind episode)
  moviebox_dash     a release served as DASH: played through MovieBox's sidecar
  fourkhdhub_movie  4KHDHub search, releases, resolution, Play
  artwork           posters through the website's image proxy

A step whose provider does not answer (unavailable, blocked, timed out, no
release or stream right now) is "not_executed", never "passed".
"""

from __future__ import annotations

import json
import os
import time
import unittest
from contextlib import closing
from unittest import mock

import tests.web  # noqa: F401  - envs\\web + envs\\web-test on sys.path
from starlette.testclient import TestClient

from tests.helpers import ROOT, TrackerEnv
from tests.web.common import BASE, PORT, post
from tests.web.test_web_playback import BackgroundIngest, Pipe
from watchtracker import actions
from watchtracker.adapters import moviebox as mb
from watchtracker.db import connect
from watchweb.app import WebApp

RESULTS = ROOT / "tests" / "results" / "web-video-live.json"
PROVIDER_DOWN = ("unavailable", "timeout", "provider", "no_stream", "not_found", "bridge_stopped", "gone")


class NotExecuted(Exception):
    pass


class LiveVideo(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv("web-video-live")
        self.patch = mock.patch.dict(os.environ, self.env.env())
        self.patch.start()
        self.ingest = BackgroundIngest(self.env.paths, self.env.cfg)
        self.ingest.start()
        self.app = WebApp(self.env.paths, self.env.cfg, frontend_dir=None, start_daemon=False, port=PORT,
                          video_bridge_env={"MOVIEBOX_BRIDGE_TEST_OPS": "1", "WATCHWEB_TEST_IPC": "1",
                                            "MOVIEBOX_CACHE_DIR": str(self.env.dir / "cache-moviebox")})
        self.c = TestClient(self.app.asgi, base_url=BASE, follow_redirects=False)
        self.c.__enter__()
        self.c.get(f"/launch?t={self.app.sessions.new_launch_token()}")

    def tearDown(self):
        self.c.__exit__(None, None, None)
        self.ingest.stop.set()
        self.ingest.join(10)
        self.patch.stop()
        self.env.close(keep=False)

    # ------------------------------------------------------------ helpers
    def api(self, path):
        t = time.time()
        r = self.c.get(path)
        body = r.json()
        if r.status_code != 200:
            err = body.get("error", {})
            if err.get("code") in PROVIDER_DOWN or r.status_code in (502, 503, 504):
                raise NotExecuted(f"{path.split('?')[0]}: {err.get('code')}: {err.get('message')}")
            raise AssertionError(f"{path}: {r.status_code} {body}")
        body["_ms"] = round((time.time() - t) * 1000)
        return body

    def play(self, release_id, caption_id=None, from_start=True):
        body = {"video": {"release_id": release_id, **({"caption_id": caption_id} if caption_id else {})},
                "from_start": from_start}
        r = post(self.c, "/api/v1/play", body)
        self.assertEqual(r.status_code, 202, r.text)
        jid = r.json()["id"]
        deadline = time.time() + 120
        while time.time() < deadline:
            j = self.c.get(f"/api/v1/jobs/{jid}").json()
            if j["state"] == "failed":
                code = next((e.get("code") for e in reversed(j["events"]) if e["kind"] == "failed"), None)
                raise NotExecuted(f"play: {code}: {j['message']}")
            if j["pid"]:
                break
            time.sleep(0.5)
        else:
            raise NotExecuted("play: no player within 120 s")
        return j, Pipe(rf"\\.\pipe\watchweb-test-{jid}", timeout=30)

    def watch(self, pipe, seconds, timeout=120):
        try:
            return pipe.wait_pos(seconds, timeout=timeout)
        except TimeoutError:
            raise NotExecuted(f"the stream did not reach {seconds} s within {timeout} s (provider CDN)") from None

    def sessions(self, key):
        return self.env.all("SELECT s.*, m.kind, m.title FROM playback_session s JOIN media m ON m.id = s.media_id"
                            " WHERE m.identity_key=? ORDER BY s.started_at", (key,))

    def ended(self, key, n):
        deadline = time.time() + 30
        while time.time() < deadline:
            rows = self.sessions(key)
            if len(rows) >= n and rows[-1]["state"] == "ended":
                return rows
            time.sleep(0.25)
        raise AssertionError(f"{n} ended session(s) of {key} not recorded")

    def first_movie(self, provider, queries):
        for q in queries:
            hits = self.api(f"/api/v1/video/search?provider={provider}&q={q}")["items"]
            movies = [h for h in hits if h["type"] == "movie"]
            if movies:
                return movies[0], q
        raise NotExecuted(f"{provider}: no movie found for {queries}")

    # ------------------------------------------------------------ steps
    def step_moviebox_movie(self, rep):
        m, q = self.first_movie("moviebox", ["interstellar", "inception", "the martian"])
        rep["title"] = {"query": q, "subject": m["subject"], "title": m["title"]}
        t = self.api(f"/api/v1/video/title?provider=moviebox&subject={m['subject']}")
        rel = self.api(f"/api/v1/video/releases?provider=moviebox&subject={m['subject']}&season=0&episode=0")
        if not rel["items"]:
            raise NotExecuted("MovieBox listed no release")
        rep["releases"] = {"ms": rel["_ms"], "list": [(r["quality"], r["dash"], r["captions"], r["host"]) for r in rel["items"]]}
        pick = next((r for r in rel["items"] if r["captions"] and not r["dash"]), None) or \
            next(r for r in rel["items"] if r["release_id"] == rel["suggested"])
        cap = None
        if pick["captions"]:
            caps = self.api(f"/api/v1/video/captions?release={pick['release_id']}")["items"]
            rep["captions"] = [c["name"] for c in caps][:12]
            cap = next((c for c in caps if "english" in c["name"].lower()), caps[0] if caps else None)
        j, p = self.play(pick["release_id"], cap["caption_id"] if cap else None)
        self.watch(p, 12)
        if cap:
            subs = [x for x in (p.command("get_property", "track-list") or []) if x.get("type") == "sub" and x.get("external")]
            rep["subtitle"] = {"chosen": cap["name"], "loaded_in_mpv": bool(subs)}
            assert subs, "the chosen subtitle is not loaded in mpv"
        p.quit()
        key = rel["identity"]
        s1 = self.ended(key, 1)[-1]
        rep["session1"] = {"identity": key, "kind": s1["kind"], "title": s1["title"], "last_position": s1["last_position"]}
        assert s1["kind"] == "movie" and s1["last_position"] >= 11
        with closing(connect(self.env.paths.db)) as c:
            mid = c.execute("SELECT id FROM media WHERE identity_key=?", (key,)).fetchone()[0]
            plan = actions.resume_plan(c, self.env.cfg, mid)
        j2, p = self.play(pick["release_id"], from_start=False)
        first = p.first_pos(60)
        rep["resume"] = {"tracker_position": plan.position, "mpv_first_position": first,
                         "bridge_start": next(e["start_s"] for e in self.c.get(f"/api/v1/jobs/{j2['id']}").json()["events"]
                                              if e["kind"] == "launched")}
        assert abs(first - plan.position) < 1.0, rep["resume"]
        self.watch(p, plan.position + 4)
        p.quit()
        rows = self.ended(key, 2)
        tui = self.app.video.bridge.call("tui_history")
        item = next(i for i in tui if i["subject_id"] == m["subject"])
        rep["moviebox_tui_history"] = {"progress_seconds": item["progress_seconds"], "tracker": rows[-1]["last_position"]}
        assert abs(item["progress_seconds"] - rows[-1]["last_position"]) < 2.0
        with closing(connect(self.env.paths.db)) as c:
            imp = mb.import_history(c, self.env.paths, self.env.cfg)
        rep["import_history"] = imp
        assert imp["imported"] == 0 and len(self.sessions(key)) == 2
        rep["title_tracker_after"] = self.api(f"/api/v1/video/title?provider=moviebox&subject={m['subject']}")["tracker"]
        rep["poster"] = t["poster"]

    def step_moviebox_episode(self, rep):
        hits = self.api("/api/v1/video/search?provider=moviebox&q=breaking%20bad")["items"]
        show = next((h for h in hits if h["type"] == "series"), None)
        if show is None:
            raise NotExecuted("no series found")
        t = self.api(f"/api/v1/video/title?provider=moviebox&subject={show['subject']}")
        orig = next((d["subject"] for d in t["dubs"] if "original" in d["label"].lower()), show["subject"])
        rel = self.api(f"/api/v1/video/releases?provider=moviebox&subject={orig}&season=1&episode=1")
        if not rel["items"]:
            raise NotExecuted("no release for S01E01")
        rep["title"] = {"subject": orig, "dubs": [d["label"] for d in t["dubs"]],
                        "releases": [(r["quality"], r["dash"]) for r in rel["items"]]}
        j, p = self.play(rel["suggested"])
        self.watch(p, 8)
        p.quit()
        s = self.ended(rel["identity"], 1)[-1]
        rep["session"] = {"identity": rel["identity"], "kind": s["kind"], "title": s["title"],
                          "last_position": s["last_position"], "label": j["label"]}
        assert s["kind"] == "episode" and rel["identity"].endswith(":s1e1")

    def step_moviebox_dash(self, rep):
        home = self.api("/api/v1/video/home")["items"]
        tried = []
        for v in [h for h in home if h["type"] == "movie"][:10]:
            try:
                rel = self.api(f"/api/v1/video/releases?provider=moviebox&subject={v['subject']}&season=0&episode=0")
            except NotExecuted:
                continue
            tried.append(v["title"])
            dash = next((r for r in rel["items"] if r["dash"]), None)
            if dash:
                rep["title"] = {"subject": v["subject"], "title": v["title"], "release": dash["filename"], "host": dash["host"]}
                j, p = self.play(dash["release_id"])
                self.watch(p, 8)
                ev = next(e for e in self.c.get(f"/api/v1/jobs/{j['id']}").json()["events"] if e["kind"] == "launched")
                p.quit()
                s = self.ended(rel["identity"], 1)[-1]
                rep["play"] = {"via_sidecar": ev["via_sidecar"], "last_position": s["last_position"]}
                assert ev["via_sidecar"], "DASH did not go through the sidecar"
                return
        raise NotExecuted(f"no DASH release among {len(tried)} homepage movies: {tried}")

    def step_fourkhdhub_movie(self, rep):
        m, q = self.first_movie("fourkhdhub", ["dune", "interstellar", "oppenheimer"])
        rel = self.api(f"/api/v1/video/releases?provider=fourkhdhub&subject={m['subject']}&season=0&episode=0")
        if not rel["items"]:
            raise NotExecuted("4KHDHub listed no release")
        rep["title"] = {"subject": m["subject"], "title": m["title"],
                        "releases": [(r["quality"], r["size_bytes"], r["host"]) for r in rel["items"]][:8]}
        last = None
        # Smallest first: a quick start, and 4KHDHub's hosts vary per release.
        for r in sorted(rel["items"], key=lambda r: r["size_bytes"] or 1 << 62)[:3]:
            try:
                j, p = self.play(r["release_id"])
                self.watch(p, 8, timeout=150)
                p.quit()
                s = self.ended(rel["identity"], 1)[-1]
                rep["play"] = {"release": r["filename"], "identity": rel["identity"], "kind": s["kind"],
                               "last_position": s["last_position"]}
                return
            except NotExecuted as e:
                last = str(e)
                rep.setdefault("attempts", []).append({"release": r["filename"], "error": last})
        raise NotExecuted(f"no 4KHDHub release played: {last}")

    def step_artwork(self, rep):
        home = self.api("/api/v1/video/home")["items"]
        four = self.api("/api/v1/video/search?provider=fourkhdhub&q=dune")["items"]
        for name, v in (("moviebox", next((h for h in home if h["poster"]), None)),
                        ("fourkhdhub", next((h for h in four if h["poster"]), None))):
            if v is None:
                rep[name] = "no poster"
                continue
            r = self.c.get(v["poster"])
            rep[name] = {"status": r.status_code, "type": r.headers.get("content-type"), "bytes": len(r.content)}
        assert all(isinstance(x, dict) and x["status"] == 200 for x in rep.values()), rep

    def test_live(self):
        results = {"run_at": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": {}}
        for name in ("moviebox_movie", "moviebox_episode", "moviebox_dash", "fourkhdhub_movie", "artwork"):
            rep = {}
            t0 = time.time()
            try:
                getattr(self, f"step_{name}")(rep)
                rep["status"] = "passed"
            except NotExecuted as e:
                rep["status"], rep["reason"] = "not_executed", str(e)
            except Exception as e:  # noqa: BLE001 - recorded, then asserted below
                rep["status"], rep["error"] = "failed", f"{type(e).__name__}: {e}"
            rep["seconds"] = round(time.time() - t0, 1)
            results["steps"][name] = rep
            print(name, rep["status"], rep.get("reason") or rep.get("error") or "")
        results["bridge"] = self.app.video.status()["bridge"]
        RESULTS.parent.mkdir(parents=True, exist_ok=True)
        RESULTS.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
        failed = {k: v for k, v in results["steps"].items() if v["status"] == "failed"}
        self.assertEqual(failed, {})


if __name__ == "__main__":
    unittest.main()
