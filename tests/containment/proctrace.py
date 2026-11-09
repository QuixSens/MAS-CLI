"""Containment audit (from the Phase 0 spikes): follow a process tree and record files it holds open.

  proctrace.py <out.jsonl> <stop-flag> <marker> [<marker> ...]

Every 0.3 s: a process is tracked when its command line, executable or working
directory contains one of the markers, or when its parent is tracked. For
each tracked process it records the start (exe, command line, cwd) and every
file it has open (psutil.open_files) - direct attribution evidence that a
snapshot diff cannot give. Sampling misses files opened and closed between two
samples, so it complements the snapshot diff rather than replacing it.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "envs" / "web-test"))
import psutil  # noqa: E402

out = open(sys.argv[1], "a", encoding="utf-8")
stop = Path(sys.argv[2])
markers = [m.lower() for m in sys.argv[3:]]
tracked: dict[int, float] = {}          # pid -> create_time (guards against pid reuse)
seen_files: set[tuple[int, str]] = set()
me = psutil.Process().pid


def emit(kind, **d):
    out.write(json.dumps({"t": round(time.time(), 3), "kind": kind, **d}, ensure_ascii=False) + "\n")
    out.flush()


emit("start", markers=markers)
while not stop.exists():
    procs = {}
    for p in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
        procs[p.info["pid"]] = p
    for pid, p in procs.items():
        if pid == me or pid in tracked and tracked[pid] == p.info["create_time"]:
            continue
        parent_tracked = p.info["ppid"] in tracked
        hit = parent_tracked
        info = {}
        try:
            with p.oneshot():
                info = {"exe": p.exe(), "cmdline": " ".join(p.cmdline())[:1500], "cwd": p.cwd()}
        except (psutil.Error, OSError):
            info = {}
        if not hit:
            blob = " ".join(str(v) for v in info.values()).lower()
            hit = any(m in blob for m in markers)
        if hit:
            tracked[pid] = p.info["create_time"]
            emit("proc", pid=pid, ppid=p.info["ppid"], name=p.info["name"], via="parent" if parent_tracked else "marker",
                 **info)
    for pid in list(tracked):
        p = procs.get(pid)
        if p is None:
            tracked.pop(pid)
            emit("exit", pid=pid)
            continue
        try:
            for f in p.open_files():
                key = (pid, f.path)
                if key not in seen_files:
                    seen_files.add(key)
                    emit("file", pid=pid, name=p.info["name"], path=f.path)
        except (psutil.Error, OSError):
            pass
    time.sleep(0.3)
emit("stop", tracked_now=list(tracked))
