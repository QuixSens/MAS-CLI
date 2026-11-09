"""Containment audit, Phase 1: one realistic website session, production code
paths only, against an isolated data directory.

  vendor\\python\\python.exe -s -E tests\\containment\\phase1_session.py <state-dir> <report.json> [edge|none]

  1. `watchweb_main.py start` (Edge app window, project profile in data\\browser)
  2. a session through the launcher secret, exactly as the launcher gets one
  3. add a library folder, list it, play a silent 12 s clip in the bundled mpv
     until it ends by itself
  4. close the Edge window like a user (WM_CLOSE), `watchweb_main.py stop`,
     stop the background tracker this run started
"""

import ctypes
import ctypes.wintypes as wt
import http.cookiejar
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "envs" / "web-test"))
import psutil  # noqa: E402

from tests.helpers import make_media  # noqa: E402
from watchtracker import daemon  # noqa: E402
from watchtracker.paths import Paths  # noqa: E402

PY = ROOT / "vendor" / "python" / "python.exe"
ENTRY = ROOT / "src" / "watchweb_main.py"
user32 = ctypes.windll.user32


def cli(env, *args):
    p = subprocess.run([str(PY), "-s", "-E", str(ENTRY), *args], env=env, capture_output=True, timeout=90)
    return p.returncode, p.stdout.decode("utf-8", "replace")


def edge_procs():
    prof = str(ROOT / "data" / "browser").lower()
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if p.info["name"] == "msedge.exe" and prof in " ".join(p.info["cmdline"] or []).lower():
                out.append(p)
        except psutil.Error:
            pass
    return out


def windows(pids):
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value:
                found.append((hwnd, buf.value))
        return True
    user32.EnumWindows(cb, 0)
    return found


def main():
    state = Path(sys.argv[1]).resolve()
    report_path = Path(sys.argv[2])
    data = state / "data"
    lib = state / "library"
    lib.mkdir(parents=True, exist_ok=True)
    shutil.copy(make_media("audit-silent-12s.mkv", 12, audio=False), lib / "Night Train (2020).mkv")
    # Both variables: the tracker's Python side honours WATCHTRACKER_DATA_DIR, but the mpv
    # script only WATCHTRACKER_SPOOL_DIR (without it, events go to the real data\spool).
    env = {**os.environ, "WATCHTRACKER_DATA_DIR": str(data), "WATCHTRACKER_SPOOL_DIR": str(data / "spool"),
           "PYTHONPYCACHEPREFIX": str(ROOT / "cache" / "pycache")}
    browser = sys.argv[3] if len(sys.argv) > 3 else "edge"
    rep = {}
    t0 = time.time()

    rc, out = cli(env, "start", "--browser", browser)
    rep["start"] = {"rc": rc, "out": out.strip()}
    info = json.loads((data / "run" / "web.json").read_text(encoding="utf-8"))
    base = f"http://127.0.0.1:{info['port']}"
    deadline = time.time() + 30
    titles = []
    while browser == "edge" and time.time() < deadline:
        titles = [t for _, t in windows({p.pid for p in edge_procs()})]
        if any("Watch Tracker" in t for t in titles):
            break
        time.sleep(0.5)
    rep["edge_window_titles"] = titles
    rep["edge_processes"] = len(edge_procs())

    # A session exactly the way the launcher gets one.
    req = urllib.request.Request(f"{base}/_launcher/token", data=b"{}", method="POST",
                                 headers={"X-WT-Launcher": info["launcher_secret"], "Content-Type": "application/json"})
    token = json.loads(urllib.request.urlopen(req, timeout=10).read())["token"]
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.open(f"{base}/launch?t={token}", timeout=10).read()

    def call(path, body=None):
        if body is None:
            return json.loads(op.open(base + path, timeout=30).read())
        r = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                   headers={"Origin": base, "X-WT": "1", "Content-Type": "application/json"})
        return json.loads(op.open(r, timeout=30).read())

    call("/api/v1/local/roots", {"path": str(lib)})
    files = call("/api/v1/local/files?root=0")["files"]
    job = call("/api/v1/play", {"local": {"file_id": files[0]["id"]}})
    rep["job_started"] = job
    deadline = time.time() + 40
    while time.time() < deadline:
        job = call(f"/api/v1/jobs/{job['id']}")
        if job["state"] in ("ended", "failed"):
            break
        time.sleep(0.5)
    rep["job_final"] = job
    time.sleep(2)
    rep["history_after"] = [(i["label"], i["status"], i["viewing_seconds"]) for i in call("/api/v1/history")["items"]]
    rep["sessions_after"] = [(s["launcher"], s["end_reason"], round(s["viewing_seconds"], 1))
                             for s in call("/api/v1/sessions")["items"]]
    for p in ("/api/v1/home", "/api/v1/stats", "/api/v1/diagnostics", "/api/v1/now-playing"):
        call(p)

    # Close Edge as a user would (the window's close button = WM_CLOSE).
    for hwnd, _ in windows({p.pid for p in edge_procs()}):
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
    deadline = time.time() + 20
    while edge_procs() and time.time() < deadline:
        time.sleep(0.3)
    rep["edge_left_after_close"] = len(edge_procs())
    rep["stop"] = cli(env, "stop")
    paths = Paths(root=ROOT, data=data)
    rep["tracker_daemon_stopped"] = daemon.request_stop(paths, 15)
    rep["seconds"] = round(time.time() - t0, 1)
    report_path.write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
    print(json.dumps(rep, indent=1, default=str)[:3000])


if __name__ == "__main__":
    main()
