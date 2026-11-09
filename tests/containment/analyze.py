"""Containment audit (from the Phase 0 spikes): summarise a snapshot diff against the control window and
the process trace.

  analyze.py <diff.json> <control-diff.json> [<trace.jsonl> ...]

Groups every changed path by folder (first 6 components) and, per group, shows
counts, whether the idle control window touched the same group, and which
tracked processes had files open under it.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import PureWindowsPath

DEPTH = 6


def group(path: str) -> str:
    parts = PureWindowsPath(path).parts
    return str(PureWindowsPath(*parts[:DEPTH]))


def groups_of(diff: dict) -> dict:
    g = defaultdict(lambda: {"added": 0, "modified": 0, "removed": 0, "bytes_added": 0, "examples": []})
    for path, kind, size in diff["fs"]["added"]:
        e = g[group(path)]
        e["added"] += 1
        e["bytes_added"] += size
        if len(e["examples"]) < 3:
            e["examples"].append(path)
    for path, _size in diff["fs"]["modified"]:
        e = g[group(path)]
        e["modified"] += 1
        if len(e["examples"]) < 3:
            e["examples"].append(path)
    for path in diff["fs"]["removed"]:
        g[group(path)]["removed"] += 1
    return g


def main():
    diff = json.load(open(sys.argv[1], encoding="utf-8"))
    control = json.load(open(sys.argv[2], encoding="utf-8"))
    traced = defaultdict(set)      # group -> {process names}
    procs = {}
    for t in sys.argv[3:]:
        for line in open(t, encoding="utf-8"):
            r = json.loads(line)
            if r["kind"] == "proc":
                procs[r["pid"]] = r
            elif r["kind"] == "file":
                traced[group(r["path"])].add(r["name"])
    cg = groups_of(control)
    g = groups_of(diff)
    rows = []
    for k, e in sorted(g.items(), key=lambda kv: -(kv[1]["added"] + kv[1]["modified"])):
        rows.append({"group": k, **{x: e[x] for x in ("added", "modified", "removed", "bytes_added")},
                     "in_control": k in cg, "open_by": sorted(traced.get(k, ())), "examples": e["examples"]})
    out = {"window_s": diff["seconds"], "groups": rows,
           "reg": {"added": diff["reg"]["added"], "modified": diff["reg"]["modified"],
                   "removed": diff["reg"]["removed"],
                   "modified_not_in_control": sorted(set(diff["reg"]["modified"]) - set(control["reg"]["modified"]))},
           "tracked_processes": sorted({(p["name"], p.get("exe", "")) for p in procs.values()})}
    json.dump(out, sys.stdout, indent=1, default=list)


if __name__ == "__main__":
    main()
