"""Phase 0, spike 3 (extra): two Edge launch details, no snapshots.

  1. Does --inprivate still open the --app window, load the page, and avoid
     starting identity_helper.exe (Edge's implicit sign-in)?
  2. Does a WM_CLOSE posted to the app window (what clicking X does) shut the
     whole Edge process tree down, with nothing left behind?

Run:  spikes\\phase0\\.venv\\Scripts\\python.exe spikes\\phase0\\spike3_edge_close.py
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import time

import psutil

from spikelib import NO_WINDOW, ROOT, SPIKE, Log, new_run_dir

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
VENV_PY = SPIKE / ".venv" / "Scripts" / "python.exe"
user32 = ctypes.windll.user32
WM_CLOSE = 0x0010


def tree(profile):
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if profile.lower() in " ".join(p.info["cmdline"] or []).lower():
                out.append(p)
        except psutil.Error:
            pass
    return out


def visible_windows(pids):
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            found.append((hwnd, pid.value, buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return found


def trial(label, run, extra, log):
    srv = subprocess.Popen([str(VENV_PY), str(SPIKE / "web" / "spike_server.py"), "--state", str(run / label),
                            "--frontend", str(SPIKE / "frontend" / "dist")], cwd=str(ROOT),
                           stdout=subprocess.DEVNULL, stderr=open(run / f"{label}.stderr.log", "wb"),
                           creationflags=NO_WINDOW)
    web_json = run / label / "data" / "run" / "web.json"
    while not web_json.exists():
        time.sleep(0.2)
    info = json.loads(web_json.read_text(encoding="utf-8"))
    base = f"http://127.0.0.1:{info['port']}"
    profile = str(run / label / "edge-profile")
    tmp = run / label / "edge-tmp"
    tmp.mkdir()
    args = [EDGE, f"--user-data-dir={profile}", "--profile-directory=WatchTracker", f"--app={base}/launch?t={info['token']}",
            "--no-first-run", "--no-default-browser-check", "--disable-background-mode", *extra]
    edge = subprocess.Popen(args, env={**os.environ, "TMP": str(tmp), "TEMP": str(tmp)})
    probe = False
    deadline = time.time() + 30
    while time.time() < deadline and not probe:
        probe = '"ui.probe"' in (run / label / "server.jsonl").read_text(encoding="utf-8")
        time.sleep(0.5)
    time.sleep(5)
    procs = tree(profile)
    names = sorted({p.name() for p in procs})
    wins = visible_windows({p.pid for p in procs})
    log(f"{label}.open", page_loaded=probe, processes=len(procs), names=names,
        identity_helper=("identity_helper.exe" in names), windows=[w[2] for w in wins])
    t0 = time.time()
    for hwnd, _pid, _title in wins:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    deadline = time.time() + 30
    while time.time() < deadline and tree(profile):
        time.sleep(0.25)
    left = tree(profile)
    log(f"{label}.closed", via="WM_CLOSE to app window", all_exited=not left, seconds=round(time.time() - t0, 1),
        left=len(left), edge_tmp_left=sorted(x.name for x in tmp.iterdir()))
    for p in left:
        p.kill()
    srv.kill()
    for p in psutil.process_iter(["pid", "cmdline"]):   # the venv launcher's child interpreter
        try:
            if str(run / label).lower() in " ".join(p.info["cmdline"] or []).lower():
                p.kill()
        except psutil.Error:
            pass


def main():
    run = new_run_dir("spike3x")
    log = Log(run / "spike3x.jsonl")
    trial("normal", run, [], log)
    trial("inprivate", run, ["--inprivate"], log)


if __name__ == "__main__":
    main()
