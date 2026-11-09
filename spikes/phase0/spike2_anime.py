"""Phase 0, spike 2: anime-sh in-process in the Starlette spike server.

Live: AniList search/details, provider availability, play_and_track through
the bundled mpv (muted), stopped like a viewer closing the window. Three
consecutive sessions:
  A  episode 1 from 0:00, ~30 s
  B  episode 1 again, after anime-sh's own anime.db was made stale (older and
     smaller) - must resume at the canonical watch.db position
  C  episode 2, ~10 s
Then: identities in watch.db, structured events (SSE + job record), no
duplicate import, and cleanup (players, proxy, daemon, container).

Run:  spikes\\phase0\\.venv\\Scripts\\python.exe spikes\\phase0\\spike2_anime.py
"""

from __future__ import annotations

import json
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx

from spikelib import NO_WINDOW, ROOT, SPIKE, Log, counts, new_run_dir, pid_alive, sessions

from watchtracker.adapters import anime_sh as anime_adapter  # noqa: E402
from watchtracker.config import Config  # noqa: E402
from watchtracker.db import open_db  # noqa: E402
from watchtracker.paths import Paths  # noqa: E402

VENV_PY = SPIKE / ".venv" / "Scripts" / "python.exe"
ANILIST = 154587          # Frieren: Beyond Journey's End (the earlier live test's title)


def main():
    run = new_run_dir("spike2")
    log = Log(run / "spike2.jsonl")
    srv = subprocess.Popen([str(VENV_PY), str(SPIKE / "web" / "spike_server.py"), "--state", str(run)],
                           cwd=str(ROOT), stdout=open(run / "server.stdout.log", "wb"),
                           stderr=open(run / "server.stderr.log", "wb"), creationflags=NO_WINDOW)
    web_json = run / "data" / "run" / "web.json"
    deadline = time.time() + 60
    while not web_json.exists():
        if srv.poll() is not None or time.time() > deadline:
            raise RuntimeError(f"server did not start ({srv.poll()}); see {run / 'server.stderr.log'}")
        time.sleep(0.2)
    info = json.loads(web_json.read_text(encoding="utf-8"))
    base = f"http://127.0.0.1:{info['port']}"
    log("server.started", pid=srv.pid, port=info["port"], startup_s=round(60 - (deadline - time.time()), 1))
    results = {"security": {}, "sessions": {}}
    sse_events = []
    pids = []
    try:
        # ------------------------------------------------------- security envelope
        sec = results["security"]
        raw = httpx.Client(base_url=base, timeout=30, follow_redirects=False)
        sec["no_cookie"] = raw.get("/api/health").status_code
        sec["bad_host"] = raw.get("/api/health", headers={"Host": "evil.example"}).status_code
        sec["rebind_host"] = raw.get("/", headers={"Host": f"attacker.test:{info['port']}"}).status_code
        sec["wrong_token"] = raw.get("/launch", params={"t": "nope"}).status_code
        r = raw.get("/launch", params={"t": info["token"]})
        sec["launch"] = r.status_code
        sec["cookie_flags"] = r.headers.get("set-cookie")
        sec["token_reuse"] = raw.get("/launch", params={"t": info["token"]}).status_code
        cookie = r.cookies.get("wt_session")
        api = httpx.Client(base_url=base, timeout=120, cookies={"wt_session": cookie})
        good = {"Origin": base, "X-WT": "1", "Content-Type": "application/json"}
        body = json.dumps({"anime": {"anilist": ANILIST, "episode": 1}})
        sec["post_no_origin"] = api.post("/api/play", content=body,
                                         headers={"X-WT": "1", "Content-Type": "application/json"}).status_code
        sec["post_foreign_origin"] = api.post("/api/play", content=body,
                                              headers={**good, "Origin": "http://evil.example"}).status_code
        sec["post_no_xwt"] = api.post("/api/play", content=body,
                                      headers={"Origin": base, "Content-Type": "application/json"}).status_code
        sec["post_form"] = api.post("/api/play", content="a=b",
                                    headers={**good, "Content-Type": "application/x-www-form-urlencoded"}).status_code
        h = api.get("/api/health")
        sec["health"] = h.status_code
        sec["headers"] = {k: h.headers.get(k) for k in ("content-security-policy", "cache-control",
                                                         "x-content-type-options")}
        log("security", **sec)
        hj = h.json()
        log("health", **hj)

        # ------------------------------------------------------- SSE listener
        def listen():
            with httpx.Client(base_url=base, timeout=None, cookies={"wt_session": cookie}) as c:
                with c.stream("GET", "/api/events") as s:
                    for line in s.iter_lines():
                        if line.startswith("data: "):
                            sse_events.append(json.loads(line[6:]))
        threading.Thread(target=listen, daemon=True).start()

        # ------------------------------------------------------- discovery
        t0 = time.time()
        sr = api.get("/api/anime/search", params={"q": "frieren"}).json()
        log("search", ms=sr["ms"], wall_ms=round((time.time() - t0) * 1000),
            top=[(x["anilist"], x["title"], x["year"], x["episodes"]) for x in sr["results"][:5]])
        det = api.get(f"/api/anime/{ANILIST}").json()
        log("details", title=det["title"], episodes=det["episodes"], aired=det["aired_through"],
            tracker=det["tracker"])
        t0 = time.time()
        av = api.get(f"/api/anime/{ANILIST}/availability").json()
        log("availability", wall_ms=round((time.time() - t0) * 1000), **av)

        def play(label, episode, watch_s):
            t0 = time.time()
            r = api.post("/api/play", content=json.dumps({"anime": {"anilist": ANILIST, "episode": episode}}),
                         headers=good)
            jid = r.json()["job"]
            log(f"{label}.accepted", status=r.status_code, job=jid, ms=round((time.time() - t0) * 1000))
            deadline = time.time() + 240
            job = None
            while time.time() < deadline:
                job = api.get(f"/api/jobs/{jid}").json()
                if job["state"] in ("playing", "failed", "done", "cancelled"):
                    break
                time.sleep(0.5)
            log(f"{label}.state", state=job["state"], after_s=round(time.time() - t0, 1),
                events=[(e["kind"], {k: v for k, v in e.items() if k not in ("job", "seq", "t", "kind")})
                        for e in job["events"]])
            if job["state"] != "playing":
                raise RuntimeError(f"{label}: job ended in {job['state']}")
            pid = next(e["pid"] for e in job["events"] if e["kind"] == "launched")
            pids.append(pid)
            launch_ev = [e for e in job["events"] if e["kind"] == "launching"][-1]
            # Watch, reading Now Playing from the tracker once a second.
            first = None
            samples = []
            deadline = time.time() + 120
            while time.time() < deadline:
                act = [a for a in api.get("/api/now-playing").json()["active"]
                       if (a["identity_key"] or "").startswith(f"anilist:{ANILIST}")]
                if act:
                    pos = act[0]["last_position"]
                    samples.append((round(time.time() - t0, 1), pos))
                    if first is None and pos is not None:
                        first = pos
                    if first is not None and pos is not None and pos >= first + watch_s:
                        break
                time.sleep(1.0)
            log(f"{label}.now_playing", samples=samples[-8:], n=len(samples))
            api.post(f"/api/jobs/{jid}/stop", content="{}", headers=good)
            deadline = time.time() + 60
            while time.time() < deadline:
                job = api.get(f"/api/jobs/{jid}").json()
                if job["state"] in ("done", "failed", "cancelled"):
                    break
                time.sleep(0.5)
            time.sleep(1.5)     # daemon poll + commit
            tail = [e["kind"] for e in job["events"]]
            log(f"{label}.finished", state=job["state"], kinds=tail, mpv_alive=pid_alive(pid),
                proxy_base=job["proxy_base"])
            return {"job": job, "launch": launch_ev, "pid": pid, "samples": samples}

        paths = Paths(root=ROOT, data=run / "data")
        key1 = f"anilist:{ANILIST}:e1"
        a = play("A", 1, 30)
        sa = sessions(paths.db, key1)
        log("A.db", sessions=sa)

        # anime-sh's own store after A, then make it stale: older and smaller.
        app_db = anime_adapter.app_db_path(paths)
        with sqlite3.connect(app_db) as adb:
            before = adb.execute("SELECT anilist_id, episode, position_s, duration_s, completed, updated_at"
                                 " FROM progress WHERE anilist_id=? AND episode=1", (ANILIST,)).fetchone()
            stale_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            adb.execute("UPDATE progress SET position_s=5, updated_at=? WHERE anilist_id=? AND episode=1",
                        (stale_at, ANILIST))
        log("A.anime_db", own_progress_after_A=before, made_stale={"position_s": 5, "updated_at": stale_at})

        b = play("B", 1, 12)
        sb = sessions(paths.db, key1)
        with sqlite3.connect(app_db) as adb:
            after_b = adb.execute("SELECT position_s, updated_at FROM progress WHERE anilist_id=? AND episode=1",
                                  (ANILIST,)).fetchone()
        log("B.db", sessions=sb, launch_start_s=b["launch"]["start_s"], anime_db_after_B=after_b)

        c = play("C", 2, 10)
        sc = sessions(paths.db, f"anilist:{ANILIST}")
        conn = open_db(paths.db)
        try:
            imp = anime_adapter.import_history(conn, paths, Config())
            parent = dict(conn.execute("SELECT id, kind, category, identity_key, title FROM media WHERE identity_key=?",
                                       (f"anilist:{ANILIST}",)).fetchone() or {})
        finally:
            conn.close()
        log("C.db", sessions=sc, import_report=imp, parent=parent, counts=counts(paths.db))
        results["sessions"] = {"A": a, "B": b, "C": c, "db_all": sc, "import": imp, "parent": parent,
                               "counts": counts(paths.db), "anime_db_after_A": before, "anime_db_after_B": after_b}
        proxy_base = c["job"]["proxy_base"] or b["job"]["proxy_base"] or a["job"]["proxy_base"]

        # ------------------------------------------------------- cleanup
        api.post("/api/shutdown", content="{}", headers=good)
        rc = srv.wait(60)
        # The venv's python.exe is a launcher; info["pid"] is the interpreter itself.
        results["server_interpreter_alive_after"] = pid_alive(info["pid"])
        time.sleep(1)
        proxy_open = None
        if proxy_base:
            host, port = proxy_base.removeprefix("http://").split(":")
            s = socket.socket()
            s.settimeout(1)
            proxy_open = s.connect_ex((host, int(port))) == 0
            s.close()
        shut = [json.loads(x) for x in (run / "server.jsonl").read_text(encoding="utf-8").splitlines()
                if '"shutdown"' in x]
        results["cleanup"] = {"server_exit": rc, "mpv_alive": {p: pid_alive(p) for p in pids},
                              "proxy_base": proxy_base, "proxy_port_open_after": proxy_open,
                              "shutdown_record": shut, "web_json_removed": not web_json.exists(),
                              "daemon_lock_held": __import__("watchtracker.daemon", fromlist=["x"]).status(paths)}
        log("cleanup", **results["cleanup"])
        results["sse"] = {"n": len(sse_events), "kinds": [e["kind"] for e in sse_events]}
        log("sse", **results["sse"])
    finally:
        if srv.poll() is None:
            srv.kill()
    (run / "results.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nresults: {run / 'results.json'}")


if __name__ == "__main__":
    sys.exit(main())
