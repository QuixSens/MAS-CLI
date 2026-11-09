"""Phase 0, spike 1: MovieBox-TUI's library through spikes\\phase0\\bin\\moviebox-bridge.exe.

Live: real provider search, details, releases and playback in the bundled mpv
(muted; quit over IPC the way a viewer closes the window). Checks:
  * watch.db sessions under moviebox:<provider>:<subject>[:s<S>e<E>];
  * resume: a second session starts at the canonical resume position;
  * MovieBox's own startup code (HistoryManager::new) shows matching progress,
    one entry per title;
  * no duplicate import, and stale progress does not overwrite newer progress
    in either direction.

Run:  vendor\\python\\python.exe -s -E spikes\\phase0\\spike1_moviebox.py
"""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import threading
import time
import uuid

from spikelib import (NO_WINDOW, ROOT, SPIKE, Log, MpvPipe, counts, media_progress, new_run_dir, sessions,
                      wait_pid_exit)

from watchtracker.adapters import moviebox as mb_adapter  # noqa: E402
from watchtracker.config import Config  # noqa: E402
from watchtracker.db import open_db  # noqa: E402
from watchtracker.ingest import Ingestor  # noqa: E402
from watchtracker.model import resume_target  # noqa: E402
from watchtracker.paths import Paths  # noqa: E402

BRIDGE = SPIKE / "bin" / "moviebox-bridge.exe"
MOVIE_QUERIES = ["The Odyssey", "Backrooms"]   # free-tier titles verified in docs\MODIFICATIONS.md
SERIES_QUERIES = ["The Night Manager"]


class Bridge:
    def __init__(self, env: dict, stderr_path):
        self.proc = subprocess.Popen([str(BRIDGE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=open(stderr_path, "wb"), env=env, cwd=str(ROOT),
                                     creationflags=NO_WINDOW)
        self.ids = itertools.count(1)
        self.waiting: dict[int, dict] = {}
        self.cv = threading.Condition()
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self):
        for raw in self.proc.stdout:
            msg = json.loads(raw)
            with self.cv:
                self.waiting[msg.get("id")] = msg
                self.cv.notify_all()

    def call(self, op: str, timeout: float = 60.0, **kw):
        rid = next(self.ids)
        self.proc.stdin.write((json.dumps({"id": rid, "op": op, **kw}) + "\n").encode())
        self.proc.stdin.flush()
        deadline = time.time() + timeout
        with self.cv:
            while rid not in self.waiting:
                left = deadline - time.time()
                if left <= 0:
                    raise TimeoutError(f"bridge {op} timed out")
                self.cv.wait(left)
            msg = self.waiting.pop(rid)
        if not msg["ok"]:
            raise RuntimeError(f"bridge {op} failed: {msg['error']}")
        return msg["result"]

    def close(self):
        self.proc.stdin.close()
        try:
            return self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return None


def main():
    run = new_run_dir("spike1")
    log = Log(run / "spike1.jsonl")
    paths = Paths(root=ROOT, data=run / "data")
    paths.ensure()
    cfg = Config()
    conn = open_db(paths.db)
    ing = Ingestor(conn, paths, cfg)

    seeded = mb_adapter.seed_config(paths)          # the real launcher's seed: auto_update off, mpv, download dir
    env = mb_adapter.child_env(paths)               # the real launcher's environment for MovieBox
    tmp = run / "tmp"
    tmp.mkdir()
    env.update({
        "MOVIEBOX_CACHE_DIR": str(run / "moviebox-cache"),   # scratch, not ROOT\cache\moviebox
        "TMP": str(tmp), "TEMP": str(tmp),
        "WATCHTRACKER_SPOOL_DIR": str(paths.spool), "WATCHTRACKER_AUTOSTART": "0",
    })
    log("setup", run=str(run), seeded=seeded, mpv=env["MOVIEBOX_MPV_PATH"],
        data_dir=env["MOVIEBOX_DATA_DIR"], config_dir=env["MOVIEBOX_CONFIG_DIR"])

    bridge = Bridge(env, run / "bridge.stderr.log")
    results = {}
    try:
        log("bridge.version", **bridge.call("version"))

        def find(queries, want_series):
            for q in queries:
                t0 = time.time()
                items = bridge.call("search", provider="moviebox", q=q)
                log("search", q=q, n=len(items), ms=round((time.time() - t0) * 1000),
                    top=[(i["title"], i.get("year"), i["media_type"], i["id"]["value"]) for i in items[:5]])
                for it in items:
                    is_series = str(it["media_type"]).lower() in ("series", "tv", "show")
                    if is_series == want_series:
                        return it
            return None

        def play_once(label, item, season, episode, resume, watch_s):
            subject = item["id"]["value"]
            t0 = time.time()
            rels = bridge.call("releases", provider="moviebox", subject=subject, season=season, episode=episode)
            log(f"{label}.releases", ms=round((time.time() - t0) * 1000), n=len(rels),
                releases=[(r["release_id"], r["quality"], r["resolution"], r["size_bytes"], r["host"]) for r in rels])
            if not rels:
                raise RuntimeError("no releases")
            # Lowest resolution that is not 0: the least bandwidth for a test.
            rel = sorted(rels, key=lambda r: (r["resolution"] or 99999))[0]
            pipe = rf"\\.\pipe\spike1-{uuid.uuid4().hex[:10]}"
            t0 = time.time()
            started = bridge.call("play", release_id=rel["release_id"], resume_seconds=resume, ipc_pipe=pipe)
            log(f"{label}.play", ms=round((time.time() - t0) * 1000), **started)
            mpv = MpvPipe(pipe, timeout=30)
            mpv.command("set_property", "mute", True)
            # Wait for playback to begin, then watch, sampling the tracker once a second.
            first = None
            deadline = time.time() + 90
            while time.time() < deadline:
                p = mpv.get("time-pos")
                if p is not None and (first is None):
                    first = p
                    log(f"{label}.playing", time_pos=p, after_s=round(time.time() - t0, 1))
                if first is not None and p is not None and p >= first + watch_s:
                    break
                ing.run_once()
                s = sessions(paths.db, "moviebox:")
                if s:
                    cur = s[-1]
                    log(f"{label}.checkpoint", mpv_pos=p, db_pos=cur["last_position"], cp_count=cur["cp_count"])
                time.sleep(1.0)
            else:
                raise TimeoutError("playback did not progress")
            pos_at_quit = mpv.get("time-pos")
            mpv.quit()
            exited = wait_pid_exit(started["pid"], 30)
            time.sleep(0.5)
            ing.run_once()
            log(f"{label}.quit", pos_at_quit=pos_at_quit, mpv_exited=exited)
            return started, pos_at_quit

        def mb_history():
            return bridge.call("history")

        # ------------------------------------------------------------- movie
        movie = find(MOVIE_QUERIES, want_series=False)
        if movie is None:
            raise RuntimeError("no movie found")
        details = bridge.call("details", provider="moviebox", subject=movie["id"]["value"])
        log("movie.details", title=details["title"], year=details.get("year"), duration=details.get("duration"),
            seasons=len(details.get("seasons") or []))
        subj = movie["id"]["value"]
        key = f"moviebox:moviebox:{subj}"
        _, pos_a = play_once("movie.A", movie, 0, 0, None, 30)
        sa = sessions(paths.db, key)
        log("movie.A.db", sessions=sa, progress=media_progress(paths.db, key))
        hist = [h for h in mb_history() if h["subject_id"] == subj]
        log("movie.A.moviebox_history", items=hist)

        p = media_progress(paths.db, key)
        resume = int(resume_target(p["resume_position"], bool(p["latest_completed"]), cfg.tracking.resume_completed))
        _, pos_b = play_once("movie.B", movie, 0, 0, resume, 12)
        sb = sessions(paths.db, key)
        log("movie.B.db", sessions=sb, progress=media_progress(paths.db, key))
        hist_b = [h for h in mb_history() if h["subject_id"] == subj]
        log("movie.B.moviebox_history", items=hist_b)

        imp = mb_adapter.import_history(conn, paths, cfg)
        back = mb_adapter.sync_back(conn, paths, cfg, dry_run=True)
        log("movie.sync_after_B", import_report=imp, sync_back_dry=back)

        # Stale app value: MovieBox's history.json claims an older, smaller position.
        hp = mb_adapter.history_path(paths)
        h = json.loads(hp.read_text(encoding="utf-8"))
        for it in h["recent"]:
            if it["subject_id"] == subj:
                it["progress_seconds"] = 5
                it["timestamp"] = int(time.time()) - 3600
        hp.write_text(json.dumps(h), encoding="utf-8")
        imp_stale = mb_adapter.import_history(conn, paths, cfg)
        prog_after_stale = media_progress(paths.db, key)
        back_stale = mb_adapter.sync_back(conn, paths, cfg)     # canonical is newer: delivered via MovieBox's inbox
        inbox = sorted(x.name for x in mb_adapter.inbox_dir(paths).glob("*.json"))
        hist_c = [h for h in mb_history() if h["subject_id"] == subj]   # MovieBox startup applies the inbox
        log("movie.stale", import_report=imp_stale, canonical_resume=prog_after_stale["resume_position"],
            sync_back=back_stale, inbox_before_reconcile=inbox, moviebox_history_after=hist_c,
            inbox_after_reconcile=sorted(x.name for x in mb_adapter.inbox_dir(paths).glob("*.json")))
        results["movie"] = {"key": key, "sessions": sb, "pos_a": pos_a, "pos_b": pos_b, "resume_used": resume,
                            "moviebox_after_A": hist, "moviebox_after_B": hist_b, "moviebox_after_stale": hist_c,
                            "import_after_B": imp, "import_stale": imp_stale, "sync_back_stale": back_stale,
                            "canonical_after_stale": prog_after_stale["resume_position"]}

        # ------------------------------------------------------------- series
        show = find(SERIES_QUERIES, want_series=True)
        if show is None:
            raise RuntimeError("no series found")
        sd = bridge.call("details", provider="moviebox", subject=show["id"]["value"])
        seasons = sd.get("seasons") or []
        log("series.details", title=sd["title"], seasons=[(s["number"], len(s["episodes"])) for s in seasons])
        season = seasons[0]["number"] if seasons else 1
        episode = seasons[0]["episodes"][0]["number"] if seasons and seasons[0]["episodes"] else 1
        ssubj = show["id"]["value"]
        skey = f"moviebox:moviebox:{ssubj}:s{season}e{episode}"
        _, pos_s = play_once("series.A", show, season, episode, None, 25)
        ss = sessions(paths.db, f"moviebox:moviebox:{ssubj}")
        with conn:
            parent = conn.execute("SELECT id, kind, category, identity_key, title FROM media WHERE identity_key=?",
                                  (f"moviebox:moviebox:{ssubj}",)).fetchone()
        shist = [h for h in mb_history() if h["subject_id"] == ssubj]
        imp_s = mb_adapter.import_history(conn, paths, cfg)
        log("series.A.db", sessions=ss, parent=dict(parent) if parent else None, moviebox_history=shist,
            import_report=imp_s)
        results["series"] = {"key": skey, "sessions": ss, "parent": dict(parent) if parent else None,
                             "pos": pos_s, "moviebox_history": shist, "import": imp_s}
        results["counts"] = counts(paths.db)
        log("counts", **results["counts"])
    finally:
        rc = bridge.close()
        log("bridge.closed", exit=rc)
        conn.close()
    (run / "results.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    print(f"\nresults: {run / 'results.json'}")


if __name__ == "__main__":
    main()
