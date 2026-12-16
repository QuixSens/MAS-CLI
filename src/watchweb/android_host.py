"""Entry points for the Android TV app (Kotlin -> Chaquopy). Nothing here is used on the desktop.

    start(files_dir, native_lib_dir, app_version) -> '{"port": 47615, "launcher_secret": "...", "root": "..."}'
    stop() -> None
    status() -> '{"running": ..., ...}'
    sync_now() -> bool              publish / fetch watch history (background work when the app is left)

One Android process runs everything: the ingester (daemon thread, WATCHTRACKER_INPROCESS_DAEMON=1)
and the website (uvicorn in a background thread, 127.0.0.1 only). The Kotlin side then fetches a
launch token exactly like the desktop launcher (POST /_launcher/token with the secret in the
X-WT-Launcher header) and loads /launch?t=<token> in the WebView.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

START_TIMEOUT_S = 60.0
STOP_TIMEOUT_S = 20.0

log = logging.getLogger("watchweb.android")

_lock = threading.RLock()
_state: dict = {}          # thread, server, app, port, secret, root, error, started_at, version


def _tail(path: Path, n: int = 15) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


def _info() -> dict:
    return {"port": _state["port"], "launcher_secret": _state["secret"], "root": str(_state["root"])}


def _prepare_environment(files_dir: str, native_lib_dir: str, platform: str = "android-tv", device: str = "") -> Path:
    root = Path(files_dir) / "wt"
    for sub in ("", "config", "data", "tmp", "cache", "logs", "web", "home"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    os.environ["WATCHTRACKER_ROOT"] = str(root)
    os.environ["WATCHTRACKER_INPROCESS_DAEMON"] = "1"
    os.environ["WATCHWEB_PLATFORM"] = platform          # android-tv | android-phone
    if device:
        os.environ["WATCHWEB_DEVICE_NAME"] = device
    os.environ["WATCHWEB_BRIDGE_EXE"] = str(Path(native_lib_dir) / "libmoviebox_bridge.so")
    qjs = Path(native_lib_dir) / "libqjs.so"
    if qjs.is_file():                           # yt-dlp's engine for signed-in videos (Build-QuickJS-Android.ps1)
        os.environ["WATCHTRACKER_JS_RUNTIME"] = f"quickjs:{qjs}"
    # The app's folder on shared storage, which a computer on USB can write to and other apps cannot.
    package = Path(files_dir).parent.name
    os.environ["WATCHWEB_HANDOFF_DIR"] = f"/storage/emulated/0/Android/data/{package}/files"
    os.environ["TMPDIR"] = str(root / "tmp")
    tempfile.tempdir = None                     # re-evaluate TMPDIR
    if not os.environ.get("HOME"):
        os.environ["HOME"] = str(root / "home")
    if importlib.util.find_spec("anime_sh") is not None:
        os.environ["WATCHWEB_ANIME_SH_IMPORTABLE"] = "1"
    return root


def start(files_dir: str, native_lib_dir: str, app_version: str, platform: str = "android-tv", device: str = "",
          app_code: int = 0) -> str:
    """Start the tracker and the website; return once the server answers (up to ~60 s)."""
    with _lock:
        th = _state.get("thread")
        if th is not None and th.is_alive() and _state.get("ready"):
            return json.dumps(_info())                      # idempotent
        if th is not None and th.is_alive():
            raise RuntimeError("watchweb is still starting or stopping")
        _state.clear()
        root = _prepare_environment(files_dir, native_lib_dir, platform, device)
        os.environ["WATCHWEB_APP_VERSION"] = f"{int(app_code)} {app_version}"      # app_update: what is installed

        frontend = root / "web" / "dist"
        if not (frontend / "index.html").is_file():
            raise FileNotFoundError(f"web UI missing: {frontend / 'index.html'} (the app must copy web/dist there)")

        from watchtracker import daemon, dnsfallback
        from watchtracker.config import load_config, write_default
        from watchtracker.paths import Paths
        from watchweb import server

        dnsfallback.install()
        paths = Paths.default()
        if paths.root != root:
            raise RuntimeError(f"WATCHTRACKER_ROOT not honoured ({paths.root} != {root})")
        paths.ensure()
        write_default(paths.config_file)                    # the app normally copies it from assets first
        cfg = load_config(paths.config_file)

        _state.update(root=root, version=app_version, started_at=time.time(), error=None, ready=False,
                      server=None, app=None, port=None, secret=None, paths=paths)

        def on_ready(srv, app, port):
            _state.update(server=srv, app=app, port=port, secret=app.sessions.launcher_secret)

        def target():
            try:
                code = server.serve(paths, cfg, frontend_dir=frontend, port=server.DEFAULT_PORT, idle_exit_s=0,
                                    signals=False, on_ready=on_ready)
                if code:
                    _state["error"] = f"serve() returned {code} (another instance holds data/run/web.lock?)"
            except BaseException as e:  # noqa: BLE001
                log.exception("website thread failed")
                _state["error"] = f"{type(e).__name__}: {e}"

        th = threading.Thread(target=target, name="watchweb-server", daemon=True)
        _state["thread"] = th
        th.start()

    deadline = time.time() + START_TIMEOUT_S
    while time.time() < deadline:
        srv = _state.get("server")
        if srv is not None and getattr(srv, "started", False):
            try:
                _ping()
            except OSError:
                time.sleep(0.1)
                continue
            with _lock:
                _state["ready"] = True
            try:
                daemon.start_detached(paths)                # in-process ingester (env flag set above)
            except Exception:  # noqa: BLE001 - tracking must not stop the UI
                log.exception("could not start the ingester")
            return json.dumps(_info())
        if not th.is_alive():
            break
        time.sleep(0.1)
    err = _state.get("error") or ("website did not start within %d s" % START_TIMEOUT_S if th.is_alive()
                                  else "website thread exited")
    detail = _tail(paths.logs / "web.log")
    stop()
    raise RuntimeError(f"watchweb failed to start: {err}" + (f"\n--- web.log ---\n{detail}" if detail else ""))


def _ping() -> None:
    req = urllib.request.Request(f"http://127.0.0.1:{_state['port']}/_launcher/ping", data=b"{}", method="POST",
                                 headers={"X-WT-Launcher": _state["secret"], "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3) as r:      # noqa: S310 - loopback only
        r.read()


def stop() -> None:
    """Graceful shutdown: server (jobs, anime-sh, MovieBox bridge via the lifespan), then the ingester."""
    with _lock:
        th, srv = _state.get("thread"), _state.get("server")
        if srv is not None:
            srv.should_exit = True
    if th is not None:
        th.join(STOP_TIMEOUT_S)
        if th.is_alive():
            if srv is not None:
                srv.force_exit = True
            th.join(5)
    from watchtracker import daemon
    daemon.stop_inprocess()
    with _lock:
        if th is None or not th.is_alive():
            _state.clear()


def sync_now() -> bool:
    """One sync round, waited for. False: try again later (no network). Never raises."""
    from watchtracker import sync
    from watchtracker.config import load_config
    from watchtracker.paths import Paths
    paths = Paths.default()
    try:
        time.sleep(1.5)                                     # let the ingester record the stop that led here
        sync.sync_now(paths, load_config(paths.config_file))
        return True
    except sync.SyncError as e:
        return e.code != "offline"
    except Exception:  # noqa: BLE001
        log.exception("background sync failed")
        return True


def status() -> str:
    """JSON for diagnostics (never raises)."""
    try:
        from watchtracker import daemon
        th = _state.get("thread")
        out = {"running": bool(th is not None and th.is_alive() and _state.get("ready")),
               "port": _state.get("port"), "root": str(_state["root"]) if _state.get("root") else None,
               "version": _state.get("version"), "error": _state.get("error"),
               "uptime_s": round(time.time() - _state["started_at"], 1) if _state.get("started_at") else None,
               "bridge_exe": os.environ.get("WATCHWEB_BRIDGE_EXE"),
               "bridge_exists": bool(os.environ.get("WATCHWEB_BRIDGE_EXE")
                                     and Path(os.environ["WATCHWEB_BRIDGE_EXE"]).exists()),
               "anime_sh_importable": importlib.util.find_spec("anime_sh") is not None}
        paths = _state.get("paths")
        if paths is not None:
            out["ingester"] = daemon.status(paths)
        from watchtracker.winproc import self_usage
        out["process"] = self_usage()
        return json.dumps(out)
    except Exception as e:  # noqa: BLE001
        return json.dumps({"running": False, "error": f"{type(e).__name__}: {e}"})
