"""Phase 0 spike server: anime-sh in-process behind a minimal Starlette app.

Not the Phase 1 backend. It exists to answer three questions:
  * can anime-sh's own services (search, details, availability, play_and_track)
    run inside a long-lived asyncio web process, with structured status events?
  * does playback started this way land in watch.db with the right identity?
  * does the loopback security envelope (Host / Origin / one-time launch token
    -> HttpOnly session cookie) work from a real browser? (spike 3)

Process-local environment is set BEFORE anime_sh (or tempfile) is imported:
ANIME_SH_HOME, TMP/TEMP, XDG_CACHE_HOME, WATCHTRACKER_DATA_DIR/_SPOOL_DIR.

Run:  spikes\\phase0\\.venv\\Scripts\\python.exe spikes\\phase0\\web\\spike_server.py --state <dir>
"""

from __future__ import annotations

import argparse
import asyncio
import contextvars
import itertools
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]
ap = argparse.ArgumentParser()
ap.add_argument("--state", required=True, help="scratch state directory (inside the spike folder)")
ap.add_argument("--frontend", default=None, help="built frontend (dist) to serve at /")
ap.add_argument("--port", type=int, default=0)
ap.add_argument("--driver-session", action="store_true",
                help="spike tests only: also write a ready session id to web.json for the test driver")
ARGS = ap.parse_args()
STATE = Path(ARGS.state).resolve()
DATA = STATE / "data"                         # tracker data dir (scratch watch.db, spool, run, logs)
ANIME_HOME = DATA / "apps" / "anime-sh"        # == watchtracker.adapters.anime_sh.home(paths)
TMP = STATE / "tmp"
for d in (DATA / "spool", DATA / "run", ANIME_HOME, TMP, STATE / "cache"):
    d.mkdir(parents=True, exist_ok=True)
os.environ.update({
    "WATCHTRACKER_DATA_DIR": str(DATA),
    "WATCHTRACKER_SPOOL_DIR": str(DATA / "spool"),
    "WATCHTRACKER_AUTOSTART": "0",            # the spike runs its own scratch daemon
    "ANIME_SH_HOME": str(ANIME_HOME),
    "ANIME_SH_DOWNLOADS__DIR": str(STATE / "downloads"),
    "TMP": str(TMP), "TEMP": str(TMP),
    "XDG_CACHE_HOME": str(STATE / "cache"),
})
sys.pycache_prefix = str(ROOT / "cache" / "pycache")
sys.path.insert(0, str(ROOT / "src"))

import tempfile  # noqa: E402

assert tempfile.gettempdir() == str(TMP), tempfile.gettempdir()

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse  # noqa: E402
from starlette.routing import Mount, Route  # noqa: E402
from starlette.staticfiles import StaticFiles  # noqa: E402
import contextlib  # noqa: E402

from anime_sh.cli.container import build_container  # noqa: E402
from anime_sh.domain.errors import AnimeShError, NoStreamsFound  # noqa: E402
from anime_sh.domain.models import AnimeId, Audio  # noqa: E402
from anime_sh.infra.players import MpvPlayer  # noqa: E402

from watchtracker import daemon as wt_daemon  # noqa: E402
from watchtracker.adapters import anime_sh as anime_adapter  # noqa: E402
from watchtracker.config import load_config as wt_load_config  # noqa: E402
from watchtracker.db import open_db  # noqa: E402
from watchtracker.paths import Paths  # noqa: E402

PATHS = Paths.default()
assert PATHS.data == DATA, PATHS.data
WT_CFG = wt_load_config(PATHS.config_file)
MPV_EXE = ROOT / "vendor" / "mpv" / "mpv.exe"


def log(what, **data):
    line = json.dumps({"t": round(time.time(), 3), "what": what, **data}, default=str, ensure_ascii=False)
    with open(STATE / "server.jsonl", "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


# --------------------------------------------------------------------------- jobs

@dataclass
class Job:
    id: str
    target: dict
    state: str = "queued"
    events: list = field(default_factory=list)
    task: asyncio.Task | None = None
    handle: object | None = None
    proxy_base: str | None = None

    def emit(self, kind: str, **data):
        ev = {"job": self.id, "seq": len(self.events) + 1, "t": round(time.time(), 3), "kind": kind, **data}
        self.events.append(ev)
        if kind in ("resolving", "launching", "playing", "ended", "failed", "cancelled", "done"):
            self.state = kind
        log("job.event", **ev)
        for q in list(SUBSCRIBERS):
            q.put_nowait(ev)


JOBS: dict[str, Job] = {}
SUBSCRIBERS: set[asyncio.Queue] = set()
STOPPING = asyncio.Event()
CURRENT_JOB: contextvars.ContextVar[Job | None] = contextvars.ContextVar("job", default=None)
_job_ids = itertools.count(1)


class ObservedHandle:
    """Wraps anime-sh's MpvPlaybackHandle to turn its events into job events.
    PlaybackService still consumes every event; this only watches them."""

    def __init__(self, inner, job: Job):
        self.inner, self.job = inner, job

    async def events(self):
        started = False
        last_report = 0.0
        async for ev in self.inner.events():
            if not started and ev.position_s > 0:
                started = True
                self.job.emit("playing", position_s=ev.position_s, duration_s=ev.duration_s)
            if started and time.monotonic() - last_report >= 5:
                last_report = time.monotonic()
                self.job.emit("progress", position_s=ev.position_s, duration_s=ev.duration_s, paused=ev.paused)
            if ev.eof:
                self.job.emit("player_exit", reason=ev.reason, position_s=ev.position_s)
            yield ev

    async def seek(self, seconds):
        self.job.emit("seek", to_s=seconds)
        await self.inner.seek(seconds)

    async def stop(self):
        await self.inner.stop()


class ObservedPlayer:
    """The real MpvPlayer (bundled mpv by absolute path), observed."""

    name = "mpv"

    def __init__(self, inner: MpvPlayer):
        self.inner = inner

    def available(self) -> bool:
        return self.inner.available()

    async def play(self, stream, *, title, start_s=0, context=None):
        job = CURRENT_JOB.get()
        job.emit("launching", host=urlsplit(stream.url).netloc, proxied=stream.url.startswith("http://127.0.0.1"),
                 start_s=start_s, identity={"anilist": context.anime_id.anilist, "episode": context.episode,
                                            "provider": context.provider} if context else None)
        handle = await self.inner.play(stream, title=title, start_s=start_s, context=context)
        job.handle = handle
        try:
            handle._send("set_property", "mute", True)   # spike: no sound during live tests
        except Exception:
            pass
        job.emit("launched", pid=handle._proc.pid)
        return ObservedHandle(handle, job)


# --------------------------------------------------------------------------- anime-sh

C = build_container()
C.__dict__["player"] = ObservedPlayer(MpvPlayer(binary=str(MPV_EXE), extra_args=C.config.player.args))
C.playback.set_on_event(lambda msg: (CURRENT_JOB.get() or _NoJob).emit("status", message=msg))


class _NoJob:
    @staticmethod
    def emit(*a, **k):
        log("status.nojob", args=a, kw=k)


def _anime_dto(a) -> dict:
    return {"anilist": a.id.anilist, "mal": a.id.mal, "title": a.title.preferred, "year": a.year,
            "format": getattr(a.format, "value", None), "status": getattr(a.status, "value", None),
            "episodes": a.episode_count, "aired_through": a.aired_through(), "cover": a.cover_url,
            "banner": a.banner_url, "score": a.average_score, "genres": list(a.genres)}


def _ro_tracker():
    conn = sqlite3.connect(PATHS.db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _episode_states(aid: int) -> dict:
    """Per-episode tracker state for an episode grid: one indexed query."""
    if not PATHS.db.exists():
        return {}
    with _ro_tracker() as c:
        rows = c.execute(
            "SELECT m.episode_number, mp.resume_position, mp.duration, mp.watched, mp.completion_count,"
            " mp.coverage_seconds FROM media m LEFT JOIN media_progress mp ON mp.media_id = m.id"
            " WHERE m.identity_key LIKE ? AND m.kind='episode' AND m.merged_into IS NULL",
            (f"anilist:{aid}:e%",)).fetchall()
    return {f"{r['episode_number']:g}": dict(r) for r in rows}


def _scoped_sync_back(aid: int, episode: float) -> dict:
    """Canonical progress into anime-sh's anime.db before it reads its resume
    position. Phase 2 adds a per-episode filter to adapters.anime_sh.sync_back;
    the spike's scratch database only holds this test's titles."""
    conn = open_db(PATHS.db)
    try:
        return anime_adapter.sync_back(conn, PATHS, WT_CFG)
    finally:
        conn.close()


async def run_job(job: Job, aid: int, episode: float, audio: Audio):
    CURRENT_JOB.set(job)
    try:
        job.emit("resolving", stage="metadata")
        anime = await C.search.get(AnimeId(anilist=aid))
        sync = await asyncio.to_thread(_scoped_sync_back, aid, episode)
        job.emit("resolving", stage="sources", sync_back={k: v for k, v in sync.items() if k != "items"},
                 sync_items=sync.get("items"))
        await C.playback.play_and_track(anime, episode, audio=audio)
        job.emit("done")
    except NoStreamsFound as e:
        job.emit("failed", error={"kind": "no_stream", "message": str(e)})
    except AnimeShError as e:
        job.emit("failed", error={"kind": type(e).__name__, "message": str(e)})
    except asyncio.CancelledError:
        job.emit("cancelled")
        raise
    except Exception as e:  # noqa: BLE001 - a spike reports everything
        job.emit("failed", error={"kind": type(e).__name__, "message": repr(e)})
    finally:
        proxy = C.__dict__.get("stream_proxy")
        job.proxy_base = getattr(proxy, "_base", None)


# --------------------------------------------------------------------------- security envelope

PORT = ARGS.port or (lambda s: (s.bind(("127.0.0.1", 0)), s.getsockname()[1], s.close())[1])(socket.socket())
ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
LAUNCH_TOKEN = secrets.token_urlsafe(32)      # single use; exchanged for a session cookie
SESSIONS: set[str] = set()
COOKIE = "wt_session"


class Envelope:
    """Pure ASGI middleware: Host allowlist (DNS rebinding), session cookie on
    /api, same-origin + custom header on state-changing requests, strict CSP."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope)
        path = scope["path"]
        host = req.headers.get("host", "")
        deny = None
        if host not in HOSTS:
            deny = (421, "bad host")
        elif path.startswith("/api/"):
            if req.cookies.get(COOKIE) not in SESSIONS:
                deny = (401, "no session")
            elif req.method not in ("GET", "HEAD"):
                if req.headers.get("origin") not in ORIGINS:
                    deny = (403, "bad origin")
                elif req.headers.get("x-wt") != "1":
                    deny = (403, "missing x-wt")
                elif not req.headers.get("content-type", "").startswith("application/json"):
                    deny = (415, "json only")
        if deny:
            log("deny", path=path, status=deny[0], reason=deny[1], host=host, origin=req.headers.get("origin"))
            return await PlainTextResponse(deny[1], status_code=deny[0])(scope, receive, send)

        async def send_wrapped(msg):
            if msg["type"] == "http.response.start":
                h = list(msg.get("headers", []))
                h += [(b"content-security-policy", b"default-src 'self'; img-src 'self'; object-src 'none';"
                       b" base-uri 'none'; frame-ancestors 'none'"),
                      (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer")]
                if path.startswith("/api/"):
                    h.append((b"cache-control", b"no-store"))
                msg["headers"] = h
            await send(msg)

        log("req", method=req.method, path=path, ua=req.headers.get("user-agent", "")[:80])
        return await self.app(scope, receive, send_wrapped)


async def launch(request: Request):
    global LAUNCH_TOKEN
    if not secrets.compare_digest(request.query_params.get("t", ""), LAUNCH_TOKEN or "\0"):
        return PlainTextResponse("invalid or used launch token", status_code=403)
    LAUNCH_TOKEN = None                         # single use
    sid = secrets.token_urlsafe(32)
    SESSIONS.add(sid)
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, sid, httponly=True, samesite="strict", path="/")
    log("launch.ok")
    return resp


# --------------------------------------------------------------------------- routes

async def health(request):
    return JSONResponse({"ok": True, "pid": os.getpid(), "port": PORT, "tmp": tempfile.gettempdir(),
                         "anime_sh_home": os.environ["ANIME_SH_HOME"], "tracker_db": str(PATHS.db),
                         "daemon": wt_daemon.status(PATHS)})


async def anime_search(request):
    q = request.query_params.get("q", "").strip()[:200]
    t0 = time.perf_counter()
    res = await C.search.search(q, limit=10)
    return JSONResponse({"ms": round((time.perf_counter() - t0) * 1000), "results": [
        {**_anime_dto(r.anime), "availability": r.availability} for r in res]})


async def anime_detail(request):
    aid = int(request.path_params["aid"])
    a = await C.search.get(AnimeId(anilist=aid))
    return JSONResponse({**_anime_dto(a), "tracker": await asyncio.to_thread(_episode_states, aid)})


async def anime_availability(request):
    aid = int(request.path_params["aid"])
    audio = Audio.DUB if request.query_params.get("audio") == "dub" else Audio.SUB
    a = await C.search.get(AnimeId(anilist=aid))
    t0 = time.perf_counter()
    try:
        eps = await C.playback.available_episodes(a, audio=audio)
    except AnimeShError as e:
        return JSONResponse({"error": {"kind": type(e).__name__, "message": str(e)}}, status_code=502)
    return JSONResponse({"ms": round((time.perf_counter() - t0) * 1000), "episodes": eps})


async def play(request):
    body = await request.json()
    t = body.get("anime") or {}
    try:
        aid, episode = int(t["anilist"]), float(t["episode"])
    except (KeyError, TypeError, ValueError):
        return JSONResponse({"error": "anime.anilist (int) and anime.episode (number) are required"}, status_code=400)
    if any(j.state in ("queued", "resolving", "launching", "playing") for j in JOBS.values()):
        return JSONResponse({"error": "a playback job is already active"}, status_code=409)
    audio = Audio.DUB if t.get("audio") == "dub" else Audio.SUB
    job = Job(id=f"j{next(_job_ids)}", target={"anilist": aid, "episode": episode, "audio": audio.value})
    JOBS[job.id] = job
    job.task = asyncio.create_task(run_job(job, aid, episode, audio), context=contextvars.copy_context())
    return JSONResponse({"job": job.id}, status_code=202)


async def job_get(request):
    j = JOBS.get(request.path_params["jid"])
    if j is None:
        return JSONResponse({"error": "no such job"}, status_code=404)
    return JSONResponse({"id": j.id, "state": j.state, "target": j.target, "events": j.events,
                         "proxy_base": j.proxy_base})


async def job_stop(request):
    """Like the viewer closing the window: mpv 'quit' over anime-sh's own IPC
    pipe. PlaybackService sees end-file and runs its normal save path."""
    j = JOBS.get(request.path_params["jid"])
    if j is None or j.handle is None:
        return JSONResponse({"error": "no running player for this job"}, status_code=409)
    j.emit("stop_requested")
    j.handle._send("quit")
    return JSONResponse({"ok": True})


async def events(request):
    q: asyncio.Queue = asyncio.Queue()
    SUBSCRIBERS.add(q)

    async def gen():
        last_ka = time.monotonic()
        try:
            yield "retry: 2000\n\n"
            # Ends on shutdown, or uvicorn's graceful shutdown waits on this stream forever.
            while not STOPPING.is_set():
                try:
                    ev = await asyncio.wait_for(q.get(), 1)
                    yield f"id: {ev['job']}-{ev['seq']}\nevent: job\ndata: {json.dumps(ev, default=str)}\n\n"
                except asyncio.TimeoutError:
                    if time.monotonic() - last_ka >= 15:
                        last_ka = time.monotonic()
                        yield ": keepalive\n\n"
        finally:
            SUBSCRIBERS.discard(q)

    return StreamingResponse(gen(), media_type="text/event-stream")


async def now_playing(request):
    """From watch.db (the tracker), not from job memory."""
    if not PATHS.db.exists():
        return JSONResponse({"active": []})
    with _ro_tracker() as c:
        rows = c.execute(
            "SELECT s.id, s.source_app, s.last_position, s.last_position_at, s.duration, s.active_seconds,"
            " s.paused, m.identity_key, m.title FROM playback_session s LEFT JOIN media m ON m.id = s.media_id"
            " WHERE s.state='active' ORDER BY s.started_at DESC").fetchall()
    return JSONResponse({"active": [dict(r) for r in rows], "at": int(time.time() * 1000)})


async def ui_probe(request):
    """The built page posts here once it has loaded (spike 3): proof that a real
    browser passes the Origin / X-WT / cookie checks."""
    body = await request.json()
    log("ui.probe", origin=request.headers.get("origin"), body=body)
    return JSONResponse({"ok": True})


async def shutdown(request):
    STOPPING.set()
    SERVER.should_exit = True
    return JSONResponse({"ok": True})


routes = [
    Route("/launch", launch),
    Route("/api/health", health),
    Route("/api/anime/search", anime_search),
    Route("/api/anime/{aid:int}", anime_detail),
    Route("/api/anime/{aid:int}/availability", anime_availability),
    Route("/api/play", play, methods=["POST"]),
    Route("/api/jobs/{jid}", job_get),
    Route("/api/jobs/{jid}/stop", job_stop, methods=["POST"]),
    Route("/api/events", events),
    Route("/api/now-playing", now_playing),
    Route("/api/ui-probe", ui_probe, methods=["POST"]),
    Route("/api/shutdown", shutdown, methods=["POST"]),
]


@contextlib.asynccontextmanager
async def lifespan(app):
    # The real daemon code, against the scratch data dir.
    DAEMON = subprocess.Popen(
        [str(ROOT / "vendor" / "python" / "python.exe"), "-s", "-E", str(ROOT / "src" / "watchtracker_main.py"),
         # Normal idle exit, as in production: a crashed server cannot orphan it for good.
         "daemon", "--if-not-running", "--idle-exit-minutes", "2"], env=os.environ.copy(), cwd=str(ROOT),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
    log("startup", port=PORT, pid=os.getpid(), daemon_pid=DAEMON.pid, tmp=tempfile.gettempdir())
    info = {"port": PORT, "pid": os.getpid(), "token": LAUNCH_TOKEN}
    if ARGS.driver_session:
        info["driver_session"] = secrets.token_urlsafe(32)
        SESSIONS.add(info["driver_session"])
    (DATA / "run" / "web.json").write_text(json.dumps(info), encoding="utf-8")
    try:
        yield
    finally:
        STOPPING.set()
        for j in JOBS.values():
            if j.task and not j.task.done():
                j.task.cancel()
        await asyncio.gather(*(j.task for j in JOBS.values() if j.task), return_exceptions=True)
        proxy = C.__dict__.get("stream_proxy")
        await C.aclose()
        stopped = await asyncio.to_thread(wt_daemon.request_stop, PATHS, 15)
        if not stopped:
            DAEMON.kill()
        log("shutdown", container_closed=C._closed, proxy_base=getattr(proxy, "_base", None),
            daemon_stopped=stopped)
        (DATA / "run" / "web.json").unlink(missing_ok=True)


if ARGS.frontend:
    routes.append(Mount("/", app=StaticFiles(directory=ARGS.frontend, html=True), name="ui"))
APP = Envelope(Starlette(routes=routes, lifespan=lifespan))

if __name__ == "__main__":
    SERVER = uvicorn.Server(uvicorn.Config(APP, host="127.0.0.1", port=PORT, log_level="warning",
                                           lifespan="on", access_log=False, timeout_graceful_shutdown=5))
    SERVER.run()
