"""Phase 0, spike 1b: the 4KHDHub path (episode_streams + resolve_release) through the bridge.
Short live check only: one movie, ~15 s of playback, identity in watch.db.

Run:  vendor\\python\\python.exe -s -E spikes\\phase0\\spike1b_fourkhdhub.py
"""

from __future__ import annotations

import time
import uuid

from spike1_moviebox import Bridge
from spikelib import ROOT, Log, MpvPipe, new_run_dir, sessions, wait_pid_exit

from watchtracker.adapters import moviebox as mb_adapter  # noqa: E402
from watchtracker.config import Config  # noqa: E402
from watchtracker.db import open_db  # noqa: E402
from watchtracker.ingest import Ingestor  # noqa: E402
from watchtracker.paths import Paths  # noqa: E402


def main():
    run = new_run_dir("spike1b")
    log = Log(run / "spike1b.jsonl")
    paths = Paths(root=ROOT, data=run / "data")
    paths.ensure()
    conn = open_db(paths.db)
    ing = Ingestor(conn, paths, Config())
    mb_adapter.seed_config(paths)
    env = mb_adapter.child_env(paths)
    (run / "tmp").mkdir()
    env.update({"MOVIEBOX_CACHE_DIR": str(run / "moviebox-cache"), "TMP": str(run / "tmp"),
                "TEMP": str(run / "tmp"), "WATCHTRACKER_SPOOL_DIR": str(paths.spool),
                "WATCHTRACKER_AUTOSTART": "0"})
    bridge = Bridge(env, run / "bridge.stderr.log")
    try:
        t0 = time.time()
        items = bridge.call("search", 90, provider="fourkhdhub", q="The Odyssey")
        log("search", ms=round((time.time() - t0) * 1000),
            top=[(i["title"], i.get("year"), i["media_type"], i["id"]["value"]) for i in items[:5]])
        movie = next(i for i in items if i["media_type"] == "movie")
        subj = movie["id"]["value"]
        d = bridge.call("details", 90, provider="fourkhdhub", subject=subj)
        log("details", title=d["title"], year=d.get("year"))
        t0 = time.time()
        rels = bridge.call("releases", 90, provider="fourkhdhub", subject=subj, season=0, episode=0)
        log("releases", ms=round((time.time() - t0) * 1000), n=len(rels),
            releases=[(r["release_id"], r["quality"], r["size_bytes"], r["mirrors"], r["host"]) for r in rels[:8]])
        # Smallest file: least bandwidth for a test.
        rel = sorted(rels, key=lambda r: r["size_bytes"] or 1 << 62)[0]
        pipe = rf"\\.\pipe\spike1b-{uuid.uuid4().hex[:10]}"
        t0 = time.time()
        started = bridge.call("play", 90, release_id=rel["release_id"], ipc_pipe=pipe)
        log("play", ms=round((time.time() - t0) * 1000), **started)
        mpv = MpvPipe(pipe, timeout=30)
        mpv.command("set_property", "mute", True)
        first = None
        deadline = time.time() + 120
        while time.time() < deadline:
            p = mpv.get("time-pos")
            if p is not None and first is None:
                first = p
                log("playing", time_pos=p, after_s=round(time.time() - t0, 1))
            if first is not None and p is not None and p >= first + 15:
                break
            time.sleep(1)
        else:
            raise TimeoutError("4KHDHub playback did not progress")
        mpv.quit()
        log("quit", mpv_exited=wait_pid_exit(started["pid"], 30))
        time.sleep(0.5)
        ing.run_once()
        log("db", sessions=sessions(paths.db, "moviebox:fourkhdhub:"))
        log("moviebox_history", items=bridge.call("history"))
    finally:
        log("bridge.closed", exit=bridge.close())
        conn.close()


if __name__ == "__main__":
    main()
