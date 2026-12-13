"""The Trakt / TMDB connections entered on the Discover page: data\\web\\trakt.json and data\\web\\tmdb.json.

Kept apart from watchweb.catalog because the history sync (sync.py) carries them to the viewer's other devices,
through the same private Drive folder. Each file holds the key and when it was entered or removed (`at`, ms); the
newest change wins, so a removal travels too. Keys from config\\metadata.toml never end up here.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .db import now_ms

TMDB_TOKEN_RE = re.compile(r"^eyJ[A-Za-z0-9._-]{100,1000}$")   # v4 read access token (a JWT)
TMDB_KEY_RE = re.compile(r"^[0-9a-f]{32}$")                    # v3 API key
TRAKT_ID_RE = re.compile(r"^[0-9a-f]{64}$")                    # Trakt app Client ID
FIELDS = {"trakt": {"client_id": TRAKT_ID_RE}, "tmdb": {"read_token": TMDB_TOKEN_RE, "api_key": TMDB_KEY_RE}}


def folder(paths) -> Path:
    return paths.data / "web"


def read(web: Path, which: str) -> dict:
    """{"at": ms, <field>: key}; without a field when it was removed; {} when there never was one."""
    p = web / f"{which}.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        at = d.get("at") or int(p.stat().st_mtime * 1000)      # files from before the time was kept
    except (OSError, ValueError, AttributeError):
        return {}
    return _clean(which, {**d, "at": at})


def _clean(which: str, d: dict) -> dict:
    out = {"at": int(d["at"])}
    for field, pattern in FIELDS[which].items():
        if isinstance(d.get(field), str) and pattern.match(d[field]):
            return {**out, field: d[field]}
    return out


def write(web: Path, which: str, entry: dict) -> None:
    web.mkdir(parents=True, exist_ok=True)
    p = web / f"{which}.json"
    tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(entry), encoding="utf-8")
    os.replace(tmp, p)


def save(web: Path, which: str, field: str | None = None, value: str | None = None) -> None:
    """A key was entered, or (without a field) removed, on this device."""
    at = max(now_ms(), read(web, which).get("at", 0) + 1)      # also when another device's clock is ahead
    write(web, which, {"at": at, **({field: value} if field else {})})


def stamp(web: Path) -> tuple:
    """Changes when a key was entered or removed, here or by another device."""
    out = []
    for which in FIELDS:
        try:
            out.append((web / f"{which}.json").stat().st_mtime_ns)
        except OSError:
            out.append(0)
    return tuple(out)


def export(web: Path) -> dict:
    return {which: e for which in FIELDS if (e := read(web, which))}


def merge(web: Path, entries: dict) -> int:
    """Takes over what another device changed later than this one."""
    n = 0
    for which in FIELDS:
        if not isinstance(entries.get(which), dict):
            continue
        theirs, mine = _clean(which, entries[which]), read(web, which)
        order = lambda e: (e.get("at", 0), sorted(v for k, v in e.items() if k != "at"))
        if order(theirs) > order(mine):
            write(web, which, theirs)
            n += 1
    return n
