"""Shared fixtures for the website tests: a scratch tracker with known history
and a logged-in test client."""

from __future__ import annotations

import json
import os
import time
import uuid

from starlette.testclient import TestClient

from tests.helpers import MEDIA, ROOT, TrackerEnv, make_media
from tests.unit.test_ingest import Spool
from watchtracker.ingest import Ingestor
from watchweb.anilist import AniListError
from watchweb.app import WebApp
from watchweb.metadata import Keys, MetadataError

PORT = 47999
BASE = f"http://127.0.0.1:{PORT}"
GOOD = {"Origin": BASE, "X-WT": "1", "Content-Type": "application/json"}


def dead(pid, started):
    return False


def seeded_env(name: str) -> tuple[TrackerEnv, dict]:
    env = TrackerEnv(name)
    env.ingestor = Ingestor(env.conn, env.paths, env.cfg, alive=dead, crash_grace_ms=0)
    clip = str(make_media("clip.mkv", 30))
    t0 = int(time.time() * 1000) - 3_600_000
    sp = Spool(env, launcher="cli", t0=t0)
    s = sp.session(clip, dur=30.0)
    sp.play(s, 0, 21.3, dur=30.0)
    sp.end(s, "quit", 21.3, 30.0)
    s = sp.session(r"D:\Nowhere\Missing Film (1999).mkv", dur=100.0)
    sp.play(s, 0, 45, dur=100.0)
    sp.end(s, "quit", 45, 100.0)
    sp.bye()
    sa = Spool(env, src="anime-sh", launcher="anime-sh", t0=t0 + 600_000)
    s = sa.session("http://127.0.0.1:1/x.m3u8", dur=1400.0,
                   ident={"src": "anime-sh", "anilist": 21, "episode": 3, "title": "One Piece"})
    sa.play(s, 0, 60, dur=1400.0)
    sa.end(s, "quit", 60, 1400.0)
    sa.bye()
    env.ingest()
    one = lambda sql, *p: env.one(sql, p)[0]  # noqa: E731
    ids = {
        "clip": one("SELECT media_id FROM media_source WHERE locator=? COLLATE NOCASE", clip),
        "missing": one("SELECT id FROM media WHERE title='Missing Film'"),
        "anime": one("SELECT id FROM media WHERE identity_key='anilist:21:e3'"),
        "clip_path": clip,
    }
    return env, ids


def offline_anilist(payload):
    """The default AniList transport in tests: never touches the network."""
    raise AniListError("offline (tests)")


def offline_metadata(url, headers):
    """The default metadata transport in tests: never touches the network."""
    raise MetadataError("offline (tests)")


OFFLINE_METADATA = {"metadata_transport": offline_metadata, "metadata_keys": Keys()}


def make_app(env: TrackerEnv, **kw) -> WebApp:
    kw.setdefault("anilist_transport", offline_anilist)
    kw.setdefault("metadata_transport", offline_metadata)
    kw.setdefault("metadata_keys", Keys())                   # never the keys in the real config\metadata.toml
    kw.setdefault("web_cache", env.dir / "cache-web")       # never the real cache/web
    return WebApp(env.paths, env.cfg, frontend_dir=kw.pop("frontend_dir", None), start_daemon=False, port=PORT, **kw)


def client(app: WebApp, login: bool = True) -> TestClient:
    c = TestClient(app.asgi, base_url=BASE, follow_redirects=False)
    if login:
        r = c.get(f"/launch?t={app.sessions.new_launch_token()}")
        assert r.status_code == 303, r.text
    return c


def post(c: TestClient, path: str, body, headers=None):
    return c.post(path, content=json.dumps(body), headers=headers or GOOD)


def scratch_dir(env: TrackerEnv, name: str):
    d = env.dir / f"{name}-{uuid.uuid4().hex[:6]}"
    d.mkdir(parents=True)
    return d


__all__ = ["BASE", "GOOD", "MEDIA", "OFFLINE_METADATA", "PORT", "ROOT", "client", "make_app", "os", "post", "scratch_dir", "seeded_env"]
