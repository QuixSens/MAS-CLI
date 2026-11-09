"""Containment audit (from the Phase 0 spikes): filesystem + registry snapshots and diffs (no admin needed).

  snap.py take <out.json.gz>              filesystem (profile, ProgramData, Windows\\Temp,
                                          D:\\ except this project) + HKCU key last-write times
  snap.py diff <before> <after> <out.json> what was added / modified / removed

A snapshot diff shows WHAT changed in a time window, not WHO changed it; the
process sampler (proctrace.py) and an idle control window are what attribute
changes to a process tree. Contents are never read - only names, sizes, times.
"""

from __future__ import annotations

import gzip
import json
import os
import sys
import time
import winreg
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]          # the project root (tests\containment\..\..)
PROFILE = Path(os.environ["USERPROFILE"])
FS_ROOTS = [PROFILE, Path(os.environ.get("ProgramData", r"C:\ProgramData")),
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Temp", Path("D:\\")]
SKIP_NAMES = {"$RECYCLE.BIN", "System Volume Information"}


def _walk(root: Path, out: dict, errors: list):
    stack = [str(root)]
    proj = str(PROJECT).lower()
    while stack:
        d = stack.pop()
        if d.lower() == proj or d.lower().startswith(proj + os.sep):
            continue
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.name in SKIP_NAMES:
                        continue
                    try:
                        if e.is_symlink() or (hasattr(e, "is_junction") and e.is_junction()):
                            continue
                        st = e.stat(follow_symlinks=False)
                        if e.is_dir(follow_symlinks=False):
                            out[e.path] = ("d", 0, st.st_mtime_ns)
                            stack.append(e.path)
                        else:
                            out[e.path] = ("f", st.st_size, st.st_mtime_ns)
                    except OSError as ex:
                        errors.append(f"{e.path}: {ex.__class__.__name__}")
        except OSError as ex:
            errors.append(f"{d}: {ex.__class__.__name__}")


def _reg(out: dict, errors: list):
    def walk(hkey, path):
        try:
            k = winreg.OpenKey(hkey, path, 0, winreg.KEY_READ)
        except OSError as ex:
            errors.append(f"HKCU\\{path}: {ex.__class__.__name__}")
            return
        with k:
            nsub, nval, lw = winreg.QueryInfoKey(k)
            out["HKCU\\" + path] = (nsub, nval, lw)
            for i in range(nsub):
                try:
                    name = winreg.EnumKey(k, i)
                except OSError:
                    break
                walk(hkey, f"{path}\\{name}" if path else name)
    walk(winreg.HKEY_CURRENT_USER, "")


def take(out_path: Path):
    t0 = time.time()
    fs, reg, errors = {}, {}, []
    for r in FS_ROOTS:
        if r.exists():
            _walk(r, fs, errors)
    t_fs = time.time() - t0
    _reg(reg, errors)
    snap = {"taken_at": time.time(), "roots": [str(r) for r in FS_ROOTS], "excluded": str(PROJECT),
            "fs": fs, "reg": reg, "errors": errors[:2000], "n_errors": len(errors),
            "secs": {"fs": round(t_fs, 1), "total": round(time.time() - t0, 1)}}
    with gzip.open(out_path, "wt", encoding="utf-8") as fh:
        json.dump(snap, fh)
    print(json.dumps({"out": str(out_path), "files_and_dirs": len(fs), "reg_keys": len(reg),
                      "errors": len(errors), **snap["secs"]}))


def load(p):
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def diff(a_path, b_path, out_path):
    a, b = load(a_path), load(b_path)
    fa, fb = a["fs"], b["fs"]
    added = sorted(k for k in fb.keys() - fa.keys())
    removed = sorted(k for k in fa.keys() - fb.keys())
    modified = sorted(k for k in fa.keys() & fb.keys() if fa[k][0] == "f" and tuple(fa[k]) != tuple(fb[k]))
    ra, rb = a["reg"], b["reg"]
    r_added = sorted(rb.keys() - ra.keys())
    r_removed = sorted(ra.keys() - rb.keys())
    r_modified = sorted(k for k in ra.keys() & rb.keys() if ra[k][2] != rb[k][2])
    res = {"window": [a["taken_at"], b["taken_at"]], "seconds": round(b["taken_at"] - a["taken_at"], 1),
           "fs": {"added": [(k, fb[k][0], fb[k][1]) for k in added], "modified": [(k, fb[k][1]) for k in modified],
                  "removed": removed},
           "reg": {"added": r_added, "modified": r_modified, "removed": r_removed}}
    Path(out_path).write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(json.dumps({"out": out_path, "seconds": res["seconds"],
                      "fs_added": len(added), "fs_modified": len(modified), "fs_removed": len(removed),
                      "reg_added": len(r_added), "reg_modified": len(r_modified), "reg_removed": len(r_removed)}))


if __name__ == "__main__":
    if sys.argv[1] == "take":
        take(Path(sys.argv[2]))
    elif sys.argv[1] == "diff":
        diff(sys.argv[2], sys.argv[3], sys.argv[4])
