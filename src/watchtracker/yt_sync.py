"""The YouTube shows and channels a viewer follows (data\\web\\youtube.json), for the history sync (sync.py) to carry
to the viewer's other devices through the same private Drive folder, as it does the Trakt / TMDB connections.

Each follow / subscription has `at` (ms of its newest change); a removal leaves `gone[kind][id] = ms`. For every id the
newest change wins, so adding on the PC, removing on the phone, and files arriving in any order all end the same, and
an id never appears twice. What belongs to one device (which episodes it has seen, its checks) stays with it.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from pathlib import Path

from .db import now_ms

KINDS = ("follows", "subs")
SHARED = {"follows": ("title", "channel", "thumb", "added"), "subs": ("title", "avatar", "added")}
_lock = threading.Lock()


def path(web: Path) -> Path:
    return web / "youtube.json"


def load(web: Path) -> dict:
    try:
        d = json.loads(path(web).read_text(encoding="utf-8"))
        if isinstance(d, dict):
            d.setdefault("follows", {})
            d.setdefault("subs", {})
            d.setdefault("gone", {})
            return d
    except (OSError, ValueError):
        pass
    return {"follows": {}, "subs": {}, "gone": {}}


def save(web: Path, d: dict) -> None:
    p = path(web)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def at_of(e: dict) -> int:
    """When an entry last changed; those from before this was kept count from the day they were added."""
    return int(e.get("at") or int(e.get("added") or 0) * 1000)


@contextlib.contextmanager
def lock(web: Path, wait_s: float = 8.0):
    """Between processes (the website and the tracker that runs the sync): a lock file, taken over when it is stale.
    Not getting it in `wait_s` goes on anyway: a lost update is rarer than a stuck page."""
    p = web / "youtube.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    end, held = time.monotonic() + wait_s, False
    while True:
        try:
            os.close(os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            held = True
            break
        except FileExistsError:
            try:
                if time.time() - p.stat().st_mtime > 10:
                    p.unlink()
                    continue
            except OSError:
                continue
            if time.monotonic() > end:
                break
            time.sleep(0.02)
        except OSError:
            break
    try:
        yield
    finally:
        if held:
            try:
                p.unlink()
            except OSError:
                pass


def put(d: dict, kind: str, key: str, entry: dict) -> None:
    now = now_ms()
    d[kind][key] = {**d[kind].get(key, {}), **entry, "at": now}
    d["gone"].get(kind, {}).pop(key, None)


def drop(d: dict, kind: str, key: str) -> None:
    d[kind].pop(key, None)
    d["gone"].setdefault(kind, {})[key] = now_ms()


def export(web: Path) -> dict:
    d = load(web)
    out: dict = {"gone": {k: v for k, v in d["gone"].items() if k in KINDS and v}}
    for kind in KINDS:
        out[kind] = {key: {**{f: e[f] for f in SHARED[kind] if e.get(f) is not None}, "at": at_of(e)}
                     for key, e in d[kind].items() if isinstance(e, dict)}
    return {k: v for k, v in out.items() if v}


def merge(web: Path, doc: dict) -> int:
    """Takes over what another device changed later than this one; returns how many entries changed here."""
    if not isinstance(doc, dict):
        return 0
    n = 0
    with _lock, lock(web):
        d = load(web)
        for kind in KINDS:
            theirs = doc.get(kind) if isinstance(doc.get(kind), dict) else {}
            gone = (doc.get("gone") or {}).get(kind) if isinstance(doc.get("gone"), dict) else None
            gone = gone if isinstance(gone, dict) else {}
            for key in set(theirs) | set(gone):
                if not isinstance(key, str) or len(key) > 64:
                    continue
                mine_e = d[kind].get(key)
                mine_gone = int(d["gone"].get(kind, {}).get(key, 0) or 0)
                mine = max(at_of(mine_e) if mine_e else 0, mine_gone)
                e = theirs.get(key) if isinstance(theirs.get(key), dict) else None
                their_add = at_of(e) if e else 0
                their_gone = int(gone.get(key, 0) or 0) if isinstance(gone.get(key, 0), (int, float)) else 0
                if their_add > mine and their_add >= their_gone:
                    clean = {f: e[f] for f in SHARED[kind] if isinstance(e.get(f), (str, int, float))}
                    d[kind][key] = {**(mine_e or {}), **clean, "at": their_add}
                    d["gone"].get(kind, {}).pop(key, None)
                    n += 1
                elif their_gone > mine and their_gone > their_add:
                    d[kind].pop(key, None)
                    d["gone"].setdefault(kind, {})[key] = their_gone
                    n += 1
        if n:
            save(web, d)
    return n
