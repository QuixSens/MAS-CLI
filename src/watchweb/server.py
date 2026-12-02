"""Run the website: one process, bound to 127.0.0.1 only.

The listening socket is created here, on the IPv4 loopback address and with
SO_EXCLUSIVEADDRUSE on Windows (no other program can bind the same port while it
runs; on Linux / Android a plain bind without SO_REUSEADDR is already exclusive),
and handed to uvicorn - there is no setting that could make it listen on
another interface. data\\run\\web.json tells the local launcher the port and
the launcher secret; a file lock keeps it to one instance.
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import socket
import threading
import time
from contextlib import contextmanager

import uvicorn

from watchtracker.db import connect, open_db
from watchtracker.winproc import FileLock

from . import __version__
from .app import OWNER, WebApp

log = logging.getLogger("watchweb.server")

HOST = "127.0.0.1"
DEFAULT_PORT = 47615
IDLE_EXIT_S = 1800          # no page activity, nothing launching or playing


def info_path(paths):
    return paths.run / "web.json"


def setup_logging(paths, verbose=False):
    paths.logs.mkdir(parents=True, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(paths.logs / "web.log", maxBytes=2 * 1024 * 1024, backupCount=3,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    # anime_sh: its provider / resolver outcomes are the only record of why a play failed.
    for name in ("watchweb", "uvicorn", "uvicorn.error", "anime_sh"):
        lg = logging.getLogger(name)
        lg.handlers[:] = [h]
        lg.setLevel(logging.DEBUG if verbose else logging.INFO)
        lg.propagate = False


class _Server(uvicorn.Server):
    """uvicorn.Server that can run in a background thread (Android): `signals=False`
    never touches signal handlers (uvicorn itself only skips them off the main thread)."""

    signals = True

    @contextmanager
    def capture_signals(self):
        if not self.signals:
            yield
            return
        with super().capture_signals():
            yield


def loopback_socket(port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((HOST, port))
        assert s.getsockname()[0] == HOST
        s.listen(64)
        s.setblocking(False)
    except BaseException:
        s.close()          # a failed bind (preferred port busy) used to leak the socket -> ResourceWarning on Android
        raise
    return s


def _bind(preferred: int) -> socket.socket:
    for port in ([preferred] if preferred else []) + [0]:
        try:
            return loopback_socket(port)
        except OSError:
            continue
    raise OSError("could not bind a loopback port")


def serve(paths, cfg, *, frontend_dir, port: int = DEFAULT_PORT, idle_exit_s: float = IDLE_EXIT_S,
          verbose: bool = False, signals: bool = True, on_ready=None) -> int:
    """Run the website until stopped. `idle_exit_s=0` never exits on idle; `signals=False`
    for a background thread (Android); `on_ready(server, app, port)` is called once the
    socket is bound and web.json written, before the server starts serving (the host keeps
    `server` to poll `server.started` and to stop it with `server.should_exit = True`)."""
    paths.ensure()
    lock = FileLock(str(paths.run / "web.lock"))
    if not lock.acquire():
        return 3
    setup_logging(paths, verbose)
    os.environ["WATCHTRACKER_OWNER"] = OWNER       # inherited by every player started for the website
    try:
        open_db(paths.db).close()           # create / migrate exactly as the CLI does
        sock = _bind(port)
        bound = sock.getsockname()[1]
        app = WebApp(paths, cfg, frontend_dir=frontend_dir, port=bound)
        config = uvicorn.Config(app.asgi, lifespan="on", log_config=None, access_log=False, server_header=False,
                                date_header=False, timeout_graceful_shutdown=5, ws="none")
        server = _Server(config)
        server.signals = signals
        app.should_exit = lambda: setattr(server, "should_exit", True)
        tmp = info_path(paths).with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "port": bound, "host": HOST, "version": __version__,
                                   "launcher_secret": app.sessions.launcher_secret,
                                   "started_at": int(time.time() * 1000)}), encoding="utf-8")
        os.replace(tmp, info_path(paths))
        log.info("website %s listening on http://%s:%d (pid %d)", __version__, HOST, bound, os.getpid())

        def idle_watch():
            while not server.should_exit:
                time.sleep(15)
                if time.time() - app.last_request < idle_exit_s or app.jobs.active():
                    continue
                try:
                    with connect(paths.db) as c:
                        playing = c.execute("SELECT COUNT(*) FROM playback_session WHERE state='active'").fetchone()[0]
                except Exception:  # noqa: BLE001
                    playing = 1
                if not playing:
                    log.info("idle for %.0f minutes, exiting", idle_exit_s / 60)
                    server.should_exit = True
        if idle_exit_s:
            threading.Thread(target=idle_watch, name="watchweb-idle", daemon=True).start()
        if on_ready is not None:
            on_ready(server, app, bound)
        server.run(sockets=[sock])
        log.info("website stopped")
        return 0
    finally:
        try:
            info_path(paths).unlink()
        except OSError:
            pass
        lock.release()
