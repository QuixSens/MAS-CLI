"""Local media: the video files under the library folders, and what the
tracker knows about each one.

The browser never sends a path to play. It gets opaque file ids from a scan;
an id is an HMAC of the path under a secret that exists only in this server
process, so a page cannot construct an id for a file that was not listed.
At play time the path is checked again: still a regular file, a video
extension, and still inside a configured library folder after resolving
links. Directory junctions and symlinks are not followed while scanning.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# Containers mpv plays as one video. No playlists (.m3u, .pls, .cue, .edl):
# they can point mpv at other files or URLs.
VIDEO_EXTENSIONS = frozenset({
    ".mkv", ".mp4", ".m4v", ".avi", ".mov", ".wmv", ".webm", ".ts", ".m2ts", ".mts", ".flv",
    ".mpg", ".mpeg", ".ogv", ".3gp", ".vob", ".divx", ".asf", ".rmvb",
})
MAX_FILES_PER_ROOT = 20000
MAX_DEPTH = 12
_SKIP_DIRS = {"$recycle.bin", "system volume information", "node_modules", ".git"}


class PlayPathError(ValueError):
    pass


@dataclass(frozen=True)
class LocalFile:
    id: str
    path: str
    root: str
    rel: str
    size: int
    mtime: float


def _is_link(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        st = entry.stat(follow_symlinks=False)
        return bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return True


def inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(path), os.path.normcase(root)]) == os.path.normcase(root)
    except ValueError:      # different drives
        return False


class LocalIndex:
    def __init__(self):
        self._key = secrets.token_bytes(32)
        self._by_id: dict[str, LocalFile] = {}
        self._lock = threading.Lock()

    def file_id(self, path: str) -> str:
        mac = hmac.new(self._key, os.path.normcase(path).encode("utf-8"), hashlib.sha256).digest()
        return base64.b32encode(mac[:15]).decode("ascii").lower()

    def scan(self, root: str) -> tuple[list[LocalFile], dict]:
        """Video files under one library folder (no links followed)."""
        out: list[LocalFile] = []
        stats = {"dirs": 0, "skipped_links": 0, "errors": 0, "truncated": False}
        t0 = time.perf_counter()
        stack = [(root, 0)]
        while stack:
            d, depth = stack.pop()
            stats["dirs"] += 1
            try:
                with os.scandir(d) as it:
                    entries = list(it)
            except OSError:
                stats["errors"] += 1
                continue
            for e in entries:
                if _is_link(e):
                    stats["skipped_links"] += 1
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        if depth < MAX_DEPTH and e.name.lower() not in _SKIP_DIRS and not e.name.startswith("."):
                            stack.append((e.path, depth + 1))
                        continue
                    if os.path.splitext(e.name)[1].lower() not in VIDEO_EXTENSIONS:
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    stats["errors"] += 1
                    continue
                out.append(LocalFile(self.file_id(e.path), e.path, root, os.path.relpath(e.path, root),
                                     st.st_size, st.st_mtime))
                if len(out) >= MAX_FILES_PER_ROOT:
                    stats["truncated"] = True
                    stack.clear()
                    break
        out.sort(key=lambda f: f.rel.lower())
        with self._lock:
            for f in out:
                self._by_id[f.id] = f
        stats["ms"] = round((time.perf_counter() - t0) * 1000)
        return out, stats

    def get(self, file_id) -> LocalFile | None:
        if not isinstance(file_id, str) or len(file_id) > 64:
            return None
        with self._lock:
            return self._by_id.get(file_id)


def check_play_path(path: str, roots: list[str]) -> str:
    """The file to hand to mpv, or PlayPathError. Run at play time, not trusted
    from an earlier scan: the folder list or the file may have changed."""
    if os.path.splitext(path)[1].lower() not in VIDEO_EXTENSIONS:
        raise PlayPathError("not a video file type the website plays")
    try:
        real = os.path.realpath(path, strict=True)
        st = os.stat(real)
    except (OSError, ValueError):
        raise PlayPathError("the file is no longer there") from None
    if not stat.S_ISREG(st.st_mode):
        raise PlayPathError("not a regular file")
    if real.startswith("\\\\"):
        raise PlayPathError("network locations are not played from the website")
    real_roots = []
    for r in roots:
        try:
            real_roots.append(os.path.realpath(r, strict=True))
        except (OSError, ValueError):
            continue
    if not any(inside(real, r) for r in real_roots):
        raise PlayPathError("the file is not inside a library folder")
    return real


def tracker_state(conn, paths: list[str]) -> dict[str, dict]:
    """What watch.db knows about each file, by its path (media_source rows the
    ingester registered). Keys are os.path.normcase(path)."""
    out: dict[str, dict] = {}
    if not paths:
        return out
    wanted = {os.path.normcase(p): p for p in paths}
    rows = conn.execute(
        "SELECT ms.locator, m.id, m.title, m.kind, m.category, m.year, m.provisional, m.identity_key,"
        " mp.resume_position, mp.duration, mp.latest_completed, mp.watched, mp.completion_count,"
        " mp.coverage_seconds, mp.last_watched_at, mp.session_count"
        " FROM media_source ms JOIN media m ON m.id = ms.media_id"
        " LEFT JOIN media_progress mp ON mp.media_id = m.id"
        " WHERE ms.kind = 'file' AND m.merged_into IS NULL").fetchall()
    for r in rows:
        k = os.path.normcase(os.path.normpath(r["locator"]))
        if k in wanted:
            prev = out.get(k)
            if prev is None or (r["last_watched_at"] or 0) > (prev["last_watched_at"] or 0):
                out[k] = dict(r)
    return out
