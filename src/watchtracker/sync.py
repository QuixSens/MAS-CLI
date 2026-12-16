"""Watch history on several devices (PC, phone, TV): each device publishes its own records, every device merges all.

Files in the shared place (watchtracker.sync_drive: the app's hidden folder in the viewer's Google Drive):

    <device>.<YYYY-MM>.json.gz   the viewing sessions this device recorded in that month
    <device>.state.json.gz       what is not a session: removals, manual "watched" marks, the watchlist,
                                 the Trakt / TMDB connections,
                                 the followed YouTube shows and subscribed channels (yt_sync.py)

Why it needs no locks and no conflict handling:
  * a file has one writer, its device; the others only read it, and a file is always replaced whole;
  * a session has a globally unique id and belongs to the device that recorded it, so two devices never change
    the same one; importing one twice changes nothing;
  * removals and withdrawn marks are the newest time they happened per title (only ever moves forward), marks are
    a set, a watchlist entry is decided by its newest change - the order in which files arrive does not matter;
  * only raw facts travel. Completion, rewatches, coverage and the resume point are worked out again on each
    device from all sessions (progress.py), so half an episode on the phone and half on the PC is one viewing.

Titles are matched by their identity key (identity.py), never by database ids, which differ between devices.
Not shared: file paths, stream addresses, which release was picked (a phone should not inherit a 60 GB remux),
merges / splits / notes / tags, and the settings (except the Trakt / TMDB connections, catalog_keys.py).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
import platform
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from . import catalog_keys, identity, progress, works, yt_sync
from .db import kv_get, kv_set, now_ms, open_db, transaction
from .parse import normalize_title

log = logging.getLogger("watchtracker.sync")

FORMAT = 1
PULL_EVERY_S = 60.0          # how often other devices' changes are looked for while the app runs
LOCAL_CHECK_S = 3.0          # how often this device's own history is checked for something to publish
MAX_BACKOFF_S = 900.0
MAX_FILE_BYTES = 32 << 20    # unpacked; a month of heavy use is far below 1 MB
OWNER = "sync"               # player_instance.owner of the stand-in row for another device
NAME_RE = re.compile(r"^([0-9a-f]{12})\.(state|\d{4}-\d{2})\.json\.gz$")

SESSION_FIELDS = ("source_app", "launcher", "locator_kind", "raw_title", "identity_json", "started_at", "first_play_at",
                  "ended_at", "start_position", "last_position", "last_position_at", "max_natural_position", "duration",
                  "speed", "active_seconds", "media_seconds", "seek_count", "pause_count", "state", "end_reason",
                  "reached_eof", "end_cause")
MEDIA_FIELDS = ("kind", "category", "title", "title_source", "year", "season_number", "episode_number",
                "episode_count", "duration", "provisional", "confidence", "provenance")


class SyncError(Exception):
    """`code`: offline | expired | refused | no_client | not_connected | bad_code | failed"""

    def __init__(self, message: str, code: str = "failed"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------- this device

def folder(paths) -> Path:
    return paths.data / "sync"


def read_json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    for n in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:          # Windows: someone is reading it
            if n == 4:
                raise
            time.sleep(0.05)


def _default_name() -> str:
    kind = os.environ.get("WATCHWEB_PLATFORM")
    if kind:
        return os.environ.get("WATCHWEB_DEVICE_NAME") or ("TV" if kind == "android-tv" else "Phone")
    return platform.node() or "PC"


def device(paths) -> dict:
    """{id, name, platform}; made once. A copy of the project folder on another PC becomes a device of its own:
    two writers for one set of files is the one thing this design does not allow."""
    path = folder(paths) / "device.json"
    d = read_json(path)
    host = platform.node() if os.name == "nt" else ""
    if not re.fullmatch(r"[0-9a-f]{12}", str(d.get("id") or "")) or d.get("host", "") != host:
        d = {"id": secrets.token_hex(6), "name": _default_name()[:60], "host": host,
             "platform": os.environ.get("WATCHWEB_PLATFORM") or "pc"}
        write_json(path, d)
    return d


# ---------------------------------------------------------------------------- publishing

def _instance(dev_id: str) -> str:
    return f"{OWNER}:{dev_id}"


def _describe(conn, media_id: int, cache: dict) -> dict | None:
    """What another device needs to make the same record: its identity key, its facts, its show."""
    if media_id in cache:
        return cache[media_id]
    m = conn.execute("SELECT * FROM media WHERE id=?", (media_id,)).fetchone()
    if m is None:
        return None
    d = {"key": m["identity_key"], **{k: m[k] for k in MEDIA_FIELDS if m[k] is not None}}
    ids = [[r[0], r[1]] for r in conn.execute(
        "SELECT namespace, value FROM media_external_id WHERE media_id=? AND namespace != 'file-sha256'"
        " ORDER BY namespace, value", (media_id,))]
    if ids:
        d["ids"] = ids
    if m["parent_id"]:
        d["parent"] = _describe(conn, m["parent_id"], cache)
    cache[media_id] = d
    return d


def _month(ms: int) -> str:
    return time.strftime("%Y-%m", time.gmtime(ms / 1000))


def export_sessions(conn, dev_id: str) -> dict[str, dict]:
    """{month: {session id: record}} of the sessions this device recorded."""
    out: dict[str, dict] = {}
    cache: dict = {}
    segs: dict[str, list] = {}
    for r in conn.execute("SELECT session_id, start_pos, end_pos FROM session_segment ORDER BY session_id, seg_index"):
        segs.setdefault(r[0], []).append([round(r[1], 2), round(r[2], 2)])
    for s in conn.execute(
            "SELECT s.* FROM playback_session s JOIN player_instance i ON i.id = s.instance_id"
            " WHERE (COALESCE(i.owner,'') != ? OR i.id = ?) AND s.state != 'failed' AND s.media_id IS NOT NULL"
            " AND s.last_position_at IS NOT NULL ORDER BY s.started_at, s.id", (OWNER, _instance(dev_id))):
        media = _describe(conn, s["media_id"], cache)
        if media is None:
            continue
        rec = {k: s[k] for k in SESSION_FIELDS if s[k] is not None}
        rec["media"] = media
        rec["segments"] = segs.get(s["id"], [])
        out.setdefault(_month(s["started_at"]), {})[s["id"]] = rec
    return out


def _watch_key(conn, w) -> str:
    if w["identity_key"]:
        return w["identity_key"]
    if w["media_id"]:
        r = conn.execute("SELECT identity_key FROM media WHERE id=?", (w["media_id"],)).fetchone()
        if r:
            return r[0]
    return "title:" + (normalize_title(w["title"]) or w["title"].strip().lower())


def _watchlist(conn) -> dict[str, dict]:
    out: dict[str, dict] = {}
    cache: dict = {}
    for w in conn.execute("SELECT * FROM watchlist ORDER BY added_at, id"):
        key = _watch_key(conn, w)
        e = out.setdefault(key, {"added": 0, "removed": 0, "active": False})
        e["added"] = max(e["added"], w["added_at"])
        e["removed"] = max(e["removed"], w["removed_at"] or 0)
        e["active"] = e["active"] or w["removed_at"] is None
        for k in ("title", "note", "kind", "year", "found_in", "artwork_url"):
            if w[k] is not None:
                e[k] = w[k]
        if w["media_id"]:
            e["media"] = _describe(conn, w["media_id"], cache)
    return out


REMOVED = "sync.removed."           # kv + identity key: newest removal known for a title, on any device
UNWATCHED = "sync.unwatched."       # kv + media id: when manual "watched" marks were last withdrawn


def note_unwatched(conn, media_id: int) -> None:
    """library.py calls this when manual marks are withdrawn (the marks themselves are deleted rows)."""
    kv_set(conn, f"{UNWATCHED}{media_id}", now_ms())


def _kv_prefix(conn, prefix: str) -> dict[str, int]:
    return {r[0][len(prefix):]: int(r[1] or 0) for r in conn.execute(
        "SELECT key, value FROM kv WHERE substr(key, 1, ?) = ?", (len(prefix), prefix))}


def removals(conn) -> dict[str, int]:
    """{identity key: newest removal}, from this device's own marks and from other devices'."""
    out = _kv_prefix(conn, REMOVED)
    for mid, at in _kv_prefix(conn, "history.removed.").items():
        r = conn.execute("SELECT identity_key FROM media WHERE id=?", (int(mid),)).fetchone()
        if r:
            out[r[0]] = max(out.get(r[0], 0), at)
    return out


def export_state(conn) -> dict:
    marks: dict[str, dict] = {}
    cache: dict = {}
    off = _kv_prefix(conn, UNWATCHED)
    rows: dict[int, list] = {int(m): [] for m in off}
    for r in conn.execute("SELECT media_id, completed_at FROM completion WHERE source='user' ORDER BY completed_at"):
        rows.setdefault(r[0], []).append(r[1])
    for mid, at in rows.items():
        d = _describe(conn, mid, cache)
        if d:
            marks[d["key"]] = {"media": d, "at": sorted(set(at)), "off": off.get(str(mid), 0)}
    return {"removed": removals(conn), "marks": marks, "watchlist": _watchlist(conn)}


def pack(dev: dict, kind: str, body: dict) -> bytes:
    doc = {"format": FORMAT, "device": {k: dev[k] for k in ("id", "name", "platform")}, "kind": kind, **body}
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return gzip.compress(raw, 6, mtime=0)            # the same content gives the same bytes: nothing to upload


def unpack(data: bytes) -> dict:
    """A published file. Raises ValueError for anything that is not one (damaged, or from a newer version)."""
    try:
        raw = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_FILE_BYTES + 1)
        if len(raw) > MAX_FILE_BYTES:
            raise ValueError("too large")
        doc = json.loads(raw)
    except (OSError, EOFError, ValueError) as e:
        raise ValueError(f"unreadable sync file: {e}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("device"), dict):
        raise ValueError("not a sync file")
    if doc.get("format") != FORMAT:
        raise ValueError(f"sync format {doc.get('format')} needs another version of the app")
    return doc


# ---------------------------------------------------------------------------- merging

def _ensure_media(conn, d: dict) -> int:
    """The local record of a described title (made if this device has never seen it)."""
    parent = _ensure_media(conn, d["parent"]) if d.get("parent") else None
    mid = identity.upsert_media(
        conn, key=str(d["key"]), kind=d["kind"], category=d.get("category") or "other", title=d.get("title") or "",
        title_source=d.get("title_source") or "filename", provenance=d.get("provenance") or "sync",
        confidence=float(d.get("confidence") or 0.5), provisional=bool(d.get("provisional")), year=d.get("year"),
        parent_id=parent, season_number=d.get("season_number"), episode_number=d.get("episode_number"),
        episode_count=d.get("episode_count"), duration=d.get("duration"))
    for ns, value in d.get("ids") or []:
        identity.add_external_id(conn, mid, str(ns), value, "sync")
    return mid


def _removed_for(conn, media_id: int, known: dict[str, int]) -> int:
    """When a title's history was last removed, on any device; a show's removal covers its episodes."""
    at = 0
    q = "SELECT identity_key, parent_id FROM media WHERE id=?"
    r = conn.execute(q, (media_id,)).fetchone()
    while r is not None:
        at = max(at, known.get(r["identity_key"], 0))
        r = conn.execute(q, (r["parent_id"],)).fetchone() if r["parent_id"] else None
    return at


def _refresh(conn, cfg, touched: set[int]) -> None:
    """Work everything derived out again for these titles, from all their sessions."""
    shows = set()
    for mid in sorted(touched):
        m = conn.execute("SELECT id, parent_id FROM media WHERE id=?", (mid,)).fetchone()
        if m is None:
            continue
        shows.add(m["parent_id"] or m["id"])
        for (sid,) in conn.execute("SELECT id FROM playback_session WHERE media_id=? AND state IN ('ended','crashed')"
                                   " ORDER BY started_at", (mid,)).fetchall():
            progress.finalize_session(conn, sid, cfg)
        progress.recompute(conn, mid, cfg)
        if not conn.execute("SELECT 1 FROM playback_session WHERE media_id=? UNION ALL SELECT 1 FROM completion"
                            " WHERE media_id=? UNION ALL SELECT 1 FROM imported_progress WHERE media_id=? LIMIT 1",
                            (mid, mid, mid)).fetchone():
            conn.execute("DELETE FROM media_progress WHERE media_id=?", (mid,))      # as library._delete_viewing
    for show in shows:
        if conn.execute("SELECT kind FROM media WHERE id=?", (show,)).fetchone()[0] == "series" and not conn.execute(
                "SELECT 1 FROM media c JOIN media_progress p ON p.media_id=c.id WHERE c.parent_id=? LIMIT 1",
                (show,)).fetchone():
            conn.execute("DELETE FROM media_progress WHERE media_id=?", (show,))
    if shows:
        works.sync(conn, sorted(shows))


_SAME = ("last_position_at", "last_position", "active_seconds", "seek_count", "ended_at", "state", "reached_eof")


def import_sessions(conn, cfg, doc: dict) -> int:
    """Merge one device's month. Sessions this device recorded itself are never touched."""
    dev = doc["device"]
    inst = _instance(str(dev["id"]))
    known = removals(conn)
    touched: set[int] = set()
    n = 0
    conn.execute(
        "INSERT INTO player_instance(id, source_app, launcher, spool_file, status, owner) VALUES (?, 'sync', ?, '',"
        " 'closed', ?) ON CONFLICT(id) DO UPDATE SET launcher=excluded.launcher",
        (inst, str(dev.get("name") or "")[:60], OWNER))
    for sid, rec in (doc.get("sessions") or {}).items():
        row = conn.execute("SELECT s.*, i.owner AS o FROM playback_session s JOIN player_instance i ON i.id=s.instance_id"
                           " WHERE s.id=?", (sid,)).fetchone()
        if row is not None and row["o"] != OWNER:
            continue
        mid = _ensure_media(conn, rec["media"])
        if int(rec["started_at"]) <= _removed_for(conn, mid, known):
            continue
        vals = {k: rec.get(k) for k in SESSION_FIELDS}
        if vals["state"] not in ("ended", "crashed"):
            # Still playing over there: here it is a viewing up to this point, not something playing now.
            vals["state"], vals["ended_at"] = "ended", rec.get("last_position_at")
        for k in ("active_seconds", "media_seconds", "seek_count", "pause_count", "reached_eof"):
            vals[k] = vals[k] or 0
        vals["source_app"] = vals["source_app"] or "mpv"
        if row is not None:
            if row["media_id"] == mid and all((row[k] or 0) == (vals[k] or 0) for k in _SAME):
                continue
            if (vals["last_position_at"] or 0) < (row["last_position_at"] or 0):
                continue                                   # an older copy of it (two devices knew this session)
            touched.add(row["media_id"])
        now = now_ms()
        cols = {**vals, "media_id": mid, "original_media_id": mid, "instance_id": inst, "updated_at": now}
        if row is None:
            cols.update(id=sid, created_at=now)
            conn.execute(f"INSERT INTO playback_session({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         tuple(cols.values()))
        else:
            conn.execute(f"UPDATE playback_session SET {', '.join(k + '=?' for k in cols)} WHERE id=?",
                         (*cols.values(), sid))
            conn.execute("UPDATE completion SET media_id=? WHERE session_id=?", (mid, sid))
            conn.execute("DELETE FROM session_segment WHERE session_id=?", (sid,))
        conn.executemany("INSERT INTO session_segment(session_id, seg_index, start_pos, end_pos) VALUES (?,?,?,?)",
                         [(sid, i, float(a), float(b)) for i, (a, b) in enumerate(rec.get("segments") or [])])
        touched.add(mid)
        n += 1
    _refresh(conn, cfg, touched)
    return n


def _apply_removal(conn, key: str, at: int) -> set[int]:
    """Delete what was watched up to `at` of a title (a show: of every episode). Later viewings stay."""
    from .library import REMOVED_KEY
    kv_set(conn, REMOVED + key, at)
    m = identity.get_by_key(conn, key)
    if m is None:
        return set()
    ids = {m["id"]} | {r[0] for r in conn.execute("SELECT id FROM media WHERE parent_id=?", (m["id"],))}
    for mid in ids:
        gone = [r[0] for r in conn.execute(
            "SELECT id FROM playback_session WHERE media_id=? AND started_at <= ? AND state != 'active'", (mid, at))]
        for sid in gone:
            for table in ("session_segment", "session_event", "completion"):
                conn.execute(f"DELETE FROM {table} WHERE session_id=?", (sid,))
            conn.execute("DELETE FROM playback_session WHERE id=?", (sid,))
        conn.execute("DELETE FROM completion WHERE media_id=? AND source='user' AND completed_at <= ?", (mid, at))
        conn.execute("DELETE FROM imported_progress WHERE media_id=? AND observed_at <= ?", (mid, at))
        if at > int(kv_get(conn, REMOVED_KEY.format(mid), 0) or 0):
            kv_set(conn, REMOVED_KEY.format(mid), at)
    return ids


def _merge_watchlist(conn, remote: dict[str, dict]) -> int:
    n = 0
    local = _watchlist(conn)
    for key, e in remote.items():
        mine = local.get(key)
        stamp = max(e.get("added") or 0, e.get("removed") or 0)
        if mine and (stamp <= max(mine["added"], mine["removed"]) or mine["active"] == bool(e.get("active"))):
            continue
        if not mine and not e.get("active"):
            continue
        if e.get("active"):
            mid = _ensure_media(conn, e["media"]) if e.get("media") else None
            conn.execute("INSERT INTO watchlist(media_id, title, note, added_at, identity_key, kind, year, found_in,"
                         " artwork_url) VALUES (?,?,?,?,?,?,?,?,?)",
                         (mid, e.get("title") or key, e.get("note"), e["added"],
                          None if key.startswith("title:") else key, e.get("kind"), e.get("year"), e.get("found_in"),
                          e.get("artwork_url")))
        else:
            for w in conn.execute("SELECT * FROM watchlist WHERE removed_at IS NULL").fetchall():
                if _watch_key(conn, w) == key:
                    conn.execute("UPDATE watchlist SET removed_at=? WHERE id=?", (e["removed"], w["id"]))
        n += 1
    return n


def import_state(conn, cfg, doc: dict) -> int:
    n = 0
    touched: set[int] = set()
    known = removals(conn)
    for key, at in (doc.get("removed") or {}).items():
        if int(at) > known.get(key, 0):
            touched |= _apply_removal(conn, key, int(at))
            n += 1
    known = removals(conn)
    for m in (doc.get("marks") or {}).values():
        mid = _ensure_media(conn, m["media"])
        off = int(m.get("off") or 0)
        mine = int(kv_get(conn, f"{UNWATCHED}{mid}", 0) or 0)
        if off > mine:
            n += conn.execute("DELETE FROM completion WHERE media_id=? AND source='user' AND completed_at <= ?",
                              (mid, off)).rowcount
            kv_set(conn, f"{UNWATCHED}{mid}", off)
            touched.add(mid)
        floor = max(off, mine, _removed_for(conn, mid, known))
        for at in m.get("at") or []:
            if at > floor and not conn.execute("SELECT 1 FROM completion WHERE media_id=? AND source='user' AND"
                                               " completed_at=?", (mid, at)).fetchone():
                conn.execute("INSERT INTO completion(media_id, session_id, completed_at, basis, source)"
                             " VALUES (?, NULL, ?, 'manual', 'user')", (mid, at))
                touched.add(mid)
                n += 1
    n += _merge_watchlist(conn, doc.get("watchlist") or {})
    _refresh(conn, cfg, touched)
    return n


# ---------------------------------------------------------------------------- one round

SEEN = "sync.seen."                 # kv + file name: the version of a shared file that is merged (or was written) here


def _seen_key(name: str) -> str:
    # State files are read once more since they carry the Trakt / TMDB connections: a version that did not know
    # them may have marked the file as merged.
    return f"{SEEN}{name}{'+keys' if '.state.' in name else ''}"


def run_once(conn, cfg, transport, dev: dict, web: Path | None = None) -> dict:
    """Merge what others published, then publish what changed here. `transport` has list() -> {name: md5},
    read(name) and write(name, bytes). `web` is where the Trakt / TMDB connections are kept. Safe to interrupt anywhere: a file counts as seen only in the same
    transaction that merged it."""
    remote = transport.list()
    pulled = 0
    devices: dict[str, dict] = {}
    skipped: list[str] = []
    for name in sorted(remote):
        m = NAME_RE.match(name)
        # Our own files too, when they are not what we last wrote: after a restored backup they still hold
        # viewings that are no longer in the database.
        if not m or kv_get(conn, _seen_key(name)) == remote[name]:
            continue
        try:
            doc = unpack(transport.read(name))
            if doc["device"].get("id") != m.group(1):
                raise ValueError("the file names another device")
            with transaction(conn):
                pulled += (import_state if m.group(2) == "state" else import_sessions)(conn, cfg, doc)
                if web and isinstance(doc.get("catalog"), dict):
                    pulled += catalog_keys.merge(web, doc["catalog"])
                if web and isinstance(doc.get("youtube"), dict) and m.group(1) != dev["id"]:
                    pulled += yt_sync.merge(web, doc["youtube"])
                kv_set(conn, _seen_key(name), remote[name])
        except (ValueError, KeyError, TypeError, AttributeError, sqlite3.IntegrityError) as e:
            log.warning("skipped %s: %s: %s", name, type(e).__name__, e)     # one bad file must not stop the rest
            skipped.append(name)
            continue
        if m.group(1) != dev["id"]:
            devices[m.group(1)] = {"name": doc["device"].get("name"), "platform": doc["device"].get("platform")}
    files = {f"{dev['id']}.{month}.json.gz": pack(dev, "sessions", {"sessions": s})
             for month, s in export_sessions(conn, dev["id"]).items()}
    files[f"{dev['id']}.state.json.gz"] = pack(dev, "state", {
        **export_state(conn), **({"catalog": c} if web and (c := catalog_keys.export(web)) else {}),
        **({"youtube": y} if web and (y := yt_sync.export(web)) else {})})
    for name in remote:              # a month whose history was removed altogether
        m = NAME_RE.match(name)
        if m and m.group(1) == dev["id"] and name not in files and name not in skipped:
            files[name] = pack(dev, "sessions", {"sessions": {}})
    pushed = 0
    for name, data in files.items():
        md5 = hashlib.md5(data, usedforsecurity=False).hexdigest()
        if remote.get(name) == md5:
            continue
        transport.write(name, data)
        with transaction(conn):
            kv_set(conn, _seen_key(name), md5)
        pushed += 1
    return {"pulled": pulled, "pushed": pushed, "devices": devices, "skipped": skipped}


def local_stamp(conn) -> tuple:
    """Changes when there may be something to publish. A film that is playing counts once a minute; a pause,
    a stop or a finished film at once."""
    s = conn.execute(
        "SELECT COUNT(*), MAX(CASE WHEN s.state != 'active' OR s.paused THEN s.updated_at END),"
        " SUM(s.state = 'active' AND NOT s.paused) FROM playback_session s JOIN player_instance i ON i.id=s.instance_id"
        " WHERE COALESCE(i.owner,'') != ?", (OWNER,)).fetchone()
    c = conn.execute("SELECT COUNT(*), MAX(id) FROM completion WHERE source='user'").fetchone()
    w = conn.execute("SELECT COUNT(*), SUM(removed_at IS NOT NULL), MAX(id) FROM watchlist").fetchone()
    k = conn.execute("SELECT COUNT(*), MAX(CAST(value AS INTEGER)) FROM kv WHERE key LIKE 'history.removed.%'"
                     " OR key LIKE 'sync.unwatched.%'").fetchone()
    return (s[0], s[1], int(time.time() // 60) if s[2] else 0, *c, *w, *k)


# ---------------------------------------------------------------------------- running

def status(paths) -> dict:
    return read_json(folder(paths) / "status.json")


def kick(paths) -> None:
    """Ask the running tracker (maybe another process) to sync now."""
    p = folder(paths) / "kick"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(str(now_ms()), encoding="ascii")


def _kicked(paths) -> int:
    try:
        return (folder(paths) / "kick").stat().st_mtime_ns
    except OSError:
        return 0


_round_lock = threading.Lock()


def sync_now(paths, cfg, transport=None) -> dict:
    """One round with its own connection; the outcome goes to status.json. Raises SyncError."""
    from . import sync_drive
    with _round_lock:
        transport = transport or sync_drive.transport(paths)
        if transport is None:
            return {"connected": False}
        dev = device(paths)
        before = status(paths)
        conn = open_db(paths.db)
        try:
            r = run_once(conn, cfg, transport, dev, catalog_keys.folder(paths))
        except SyncError as e:
            write_json(folder(paths) / "status.json",
                       {**before, "error": str(e), "code": e.code, "failed_at": now_ms()})
            raise
        finally:
            conn.close()
        skew = getattr(transport, "clock_skew_s", None)
        write_json(folder(paths) / "status.json", {
            "ok_at": now_ms(), "error": None, "devices": {**(before.get("devices") or {}), **r["devices"]},
            "skipped": r["skipped"],
            "changed_at": now_ms() if r["pulled"] else before.get("changed_at"),        # open pages load again then
            "clock_skew_s": round(skew) if skew is not None and abs(skew) > 120 else None})
        if r["pulled"] or r["pushed"]:
            log.info("sync: %d change(s) in, %d file(s) out", r["pulled"], r["pushed"])
        return r


def loop(paths, cfg, stop: threading.Event) -> None:
    """Runs beside the ingester. Does nothing until a Google account is connected; the network never holds
    the tracking up (own thread, own connection)."""
    from . import sync_drive
    last_stamp, last_round, fails, kicked = None, None, 0, 0
    while not stop.wait(LOCAL_CHECK_S):
        try:
            if not sync_drive.connected(paths):
                last_stamp, last_round, fails = None, None, 0
                continue
            now, k = time.monotonic(), _kicked(paths)
            conn = open_db(paths.db)
            try:
                stamp = local_stamp(conn) + catalog_keys.stamp(catalog_keys.folder(paths))
            finally:
                conn.close()
            wait = min(MAX_BACKOFF_S, 15.0 * 2 ** min(fails, 7)) if fails else PULL_EVERY_S
            if not (last_round is None or k != kicked or now - last_round >= wait or (stamp != last_stamp and not fails)):
                continue
            kicked, last_round = k, now
            sync_now(paths, cfg)
            last_stamp, fails = stamp, 0
        except SyncError as e:
            fails += 1
            log.log(logging.INFO if e.code == "offline" else logging.WARNING, "sync: %s", e)
        except Exception:                                        # must never reach the tracker
            fails += 1
            log.exception("sync round failed")
