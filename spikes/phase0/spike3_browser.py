"""Phase 0, spike 3 (window 2): the built frontend in Microsoft Edge with a
project-local profile, served by the spike server, plus one anime playback.

Edge is started the way a launcher would start it:
  msedge.exe --user-data-dir=<spike state>\\edge-profile --app=http://127.0.0.1:<port>/launch?t=<token>
             --no-first-run --no-default-browser-check
Waits for the page's POST /api/ui-probe (proves the bundle ran under the CSP
and passed cookie + Origin + X-WT checks), plays ~15 s of anime through the
API, then closes Edge (WM_CLOSE first) and the server.

Run:  spikes\\phase0\\.venv\\Scripts\\python.exe spikes\\phase0\\spike3_browser.py
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time

import httpx
import psutil

from spikelib import NO_WINDOW, ROOT, SPIKE, Log, new_run_dir, pid_alive

EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
VENV_PY = SPIKE / ".venv" / "Scripts" / "python.exe"


def edge_procs(profile: str):
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if p.info["name"] == "msedge.exe" and profile.lower() in " ".join(p.info["cmdline"] or []).lower():
                out.append(p)
        except psutil.Error:
            pass
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mitigated", action="store_true",
                    help="own profile directory name, Edge TMP inside the project, no background mode")
    ap.add_argument("--no-play", action="store_true")
    opts = ap.parse_args()
    run = new_run_dir("spike3m" if opts.mitigated else "spike3")
    log = Log(run / "spike3.jsonl")
    profile = str(run / "edge-profile")
    srv = subprocess.Popen([str(VENV_PY), str(SPIKE / "web" / "spike_server.py"), "--state", str(run),
                            "--frontend", str(SPIKE / "frontend" / "dist"), "--driver-session"],
                           cwd=str(ROOT), stdout=open(run / "server.stdout.log", "wb"),
                           stderr=open(run / "server.stderr.log", "wb"), creationflags=NO_WINDOW)
    web_json = run / "data" / "run" / "web.json"
    deadline = time.time() + 60
    while not web_json.exists():
        if srv.poll() is not None or time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.2)
    info = json.loads(web_json.read_text(encoding="utf-8"))
    base = f"http://127.0.0.1:{info['port']}"
    log("server", port=info["port"], pid=info["pid"])
    result = {}
    try:
        t0 = time.time()
        edge_args = [EDGE, f"--user-data-dir={profile}", f"--app={base}/launch?t={info['token']}",
                     "--no-first-run", "--no-default-browser-check"]
        edge_env = None
        if opts.mitigated:
            edge_args += ["--profile-directory=WatchTracker", "--disable-background-mode"]
            edge_tmp = run / "edge-tmp"
            edge_tmp.mkdir()
            edge_env = {**os.environ, "TMP": str(edge_tmp), "TEMP": str(edge_tmp)}
        result["edge_args"] = edge_args[1:]
        edge = subprocess.Popen(edge_args, env=edge_env)
        log("edge.started", pid=edge.pid)
        probe = None
        deadline = time.time() + 90
        while time.time() < deadline and probe is None:
            for line in (run / "server.jsonl").read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                if r["what"] == "ui.probe":
                    probe = r
            time.sleep(0.5)
        reqs = [json.loads(x) for x in (run / "server.jsonl").read_text(encoding="utf-8").splitlines()]
        result["ui_probe"] = probe
        result["page_load_s"] = round(time.time() - t0, 1)
        result["browser_requests"] = [(r["method"], r["path"]) for r in reqs if r["what"] == "req"]
        result["denied"] = [r for r in reqs if r["what"] == "deny"]
        log("edge.page", ok=probe is not None, load_s=result["page_load_s"], origin=(probe or {}).get("origin"),
            requests=result["browser_requests"], denied=result["denied"])
        result["edge_processes_while_open"] = len(edge_procs(profile))

        api = httpx.Client(base_url=base, timeout=120, cookies={"wt_session": info["driver_session"]})
        good = {"Origin": base, "X-WT": "1", "Content-Type": "application/json"}
        if opts.no_play:
            time.sleep(10)
        # One anime playback in the same window, so mpv / anime-sh / daemon are audited too.
        jid = None if opts.no_play else api.post(
            "/api/play", content=json.dumps({"anime": {"anilist": 154587, "episode": 3}}), headers=good).json()["job"]
        mpv_pid = None
        while jid:
            deadline = time.time() + 240
            while time.time() < deadline:
                job = api.get(f"/api/jobs/{jid}").json()
                if job["state"] in ("playing", "failed", "done"):
                    break
                time.sleep(0.5)
            log("play.state", state=job["state"], kinds=[e["kind"] for e in job["events"]])
            mpv_pid = next((e["pid"] for e in job["events"] if e["kind"] == "launched"), None)
            time.sleep(15)
            api.post(f"/api/jobs/{jid}/stop", content="{}", headers=good)
            deadline = time.time() + 60
            while time.time() < deadline:
                job = api.get(f"/api/jobs/{jid}").json()
                if job["state"] in ("done", "failed"):
                    break
                time.sleep(0.5)
            result["play"] = {"state": job["state"], "mpv_pid": mpv_pid}
            log("play.done", state=job["state"])
            break

        # Close Edge like a user: WM_CLOSE to the browser process tree, force only if needed.
        main = edge_procs(profile)
        subprocess.run(["taskkill", "/PID", str(edge.pid), "/T"], capture_output=True, creationflags=NO_WINDOW)
        deadline = time.time() + 20
        while time.time() < deadline and edge_procs(profile):
            time.sleep(0.5)
        left = edge_procs(profile)
        result["edge_graceful_close"] = not left
        if left:
            for p in left:
                p.kill()
        log("edge.closed", graceful=result["edge_graceful_close"], had=len(main), forced=len(left))
        api.post("/api/shutdown", content="{}", headers=good)
        srv.wait(60)
        time.sleep(1)
        result["after"] = {"server_alive": pid_alive(info["pid"]), "mpv_alive": pid_alive(mpv_pid) if mpv_pid else None,
                           "edge_left": len(edge_procs(profile))}
        log("after", **result["after"])
    finally:
        if srv.poll() is None:
            srv.kill()
    (run / "results.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    print(f"\nresults: {run / 'results.json'}")


if __name__ == "__main__":
    main()
