"""Boots watchweb.android_host.start() the way the Android app does, in a scratch files dir, and
prints one JSON report. Run with envs\\android-py311 (Python 3.11); see test_android_boot.py.

Never uses the real data folder; the port is chosen by the OS (server.DEFAULT_PORT = 0)."""
import http.client
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "android" / "python-shims"), str(ROOT / "envs" / "android-py311" / "extra")]
for k in [k for k in os.environ if k.startswith(("WATCHTRACKER_", "WATCHWEB_", "ANIME_SH_"))]:
    del os.environ[k]

files = ROOT / "tmp" / ("android-boot-" + uuid.uuid4().hex[:8])
(files / "wt" / "web").mkdir(parents=True)
(files / "wt" / "config").mkdir(parents=True)
shutil.copytree(ROOT / "web" / "dist", files / "wt" / "web" / "dist")
shutil.copy(ROOT / "config" / "watchtracker.toml", files / "wt" / "config" / "watchtracker.toml")
lib = files / "lib"
lib.mkdir()

rep: dict = {"python": sys.version.split()[0], "steps": {}}
from watchweb import android_host, server  # noqa: E402

server.DEFAULT_PORT = 0
try:
    t0 = time.time()
    info = json.loads(android_host.start(str(files), str(lib), "test"))
    rep["start_s"] = round(time.time() - t0, 2)
    rep["info_keys"] = sorted(info)
    rep["root_ok"] = Path(info["root"]) == files / "wt"
    port, secret = info["port"], info["launcher_secret"]
    rep["port_is_47615"] = port == 47615

    def call(method, path, headers=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        out = (r.status, {k.title(): v for k, v in r.getheaders()}, data)
        c.close()
        return out

    st, h, body = call("GET", "/")
    rep["steps"]["GET /"] = [st, h.get("Content-Type"), b"<html" in body.lower() or b"<!doctype" in body.lower()]
    st, h, body = call("POST", "/_launcher/token", {"X-WT-Launcher": secret, "Content-Type": "application/json"}, b"{}")
    token = json.loads(body)["token"]
    rep["steps"]["POST /_launcher/token"] = [st, bool(token)]
    st, _, _ = call("POST", "/_launcher/token", {"X-WT-Launcher": "wrong", "Content-Type": "application/json"}, b"{}")
    rep["steps"]["token with wrong secret"] = [st]
    st, h, body = call("GET", "/launch?t=" + token)
    cookie = h.get("Set-Cookie", "").split(";")[0]
    rep["steps"]["GET /launch"] = [st, h.get("Location"), bool(cookie)]
    st, _, body = call("GET", "/api/v1/session", {"Cookie": cookie})
    rep["steps"]["GET /api/v1/session"] = [st, json.loads(body)]
    st, _, body = call("GET", "/api/v1/anime/status", {"Cookie": cookie})
    rep["steps"]["GET /api/v1/anime/status"] = [st, json.loads(body)]
    st, _, body = call("GET", "/api/v1/session")
    rep["steps"]["session without cookie"] = [st]
    rep["status"] = json.loads(android_host.status())
    rep["start_twice_same_port"] = json.loads(android_host.start(str(files), str(lib), "test"))["port"] == port
    th_names = sorted(t.name for t in __import__("threading").enumerate())
    rep["threads"] = th_names
    android_host.stop()
    rep["stopped_running"] = json.loads(android_host.status())["running"]
    try:
        call("GET", "/")
        rep["port_closed_after_stop"] = False
    except OSError:
        rep["port_closed_after_stop"] = True
    rep["web_json_removed"] = not (files / "wt" / "data" / "run" / "web.json").exists()
    rep["daemon_files_removed"] = not (files / "wt" / "data" / "run" / "daemon.pid").exists()
    rep["ingester_thread_left"] = any(t.name == "watchtracker-ingester" and t.is_alive()
                                      for t in __import__("threading").enumerate())
    # restart works (same process)
    info2 = json.loads(android_host.start(str(files), str(lib), "test"))
    rep["restart_ok"] = bool(info2["port"])
    android_host.stop()
except Exception as e:  # noqa: BLE001
    import traceback
    rep["error"] = traceback.format_exc()[-3000:]
    try:
        android_host.stop()
    except Exception:  # noqa: BLE001
        pass
finally:
    shutil.rmtree(files, ignore_errors=True)
print("REPORT " + json.dumps(rep))
