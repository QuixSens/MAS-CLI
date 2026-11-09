"""Downloads of video releases, for files that stream badly.

Some hosts serve a release whole but without byte ranges (KMMovies' Skydrop ends at a Google URL
that answers every Range request with the full file), so mpv can neither seek nor resume in them,
and a 30 GB remux arrives slower than it plays. Such a release is downloaded into
downloads\\video\\<title>\\<file> and played from there: through mpv's `appending://` while it is
still arriving (mpv then waits for data instead of stopping at the current end), as a plain file
once complete. Each file has a `<file>.json` sidecar (title identity, size, state), so finished
downloads are listed again after a restart.

Downloads run in threads (one per file, at most MAX_ACTIVE). A dropped connection is retried: with
a byte range where the host honours one, otherwise by reading past the bytes already saved. When
the address has expired, `refresh` asks the bridge for a new one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger("watchweb.downloads")

MAX_ACTIVE = 2
CHUNK = 1 << 20
RETRIES = 4
PLAYABLE_BYTES = 48 << 20          # mpv opens a growing file once this much has arrived
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def safe_name(name: str, limit: int = 150) -> str:
    out = _UNSAFE.sub(" ", name or "").strip(" .")
    out = re.sub(r"\s+", " ", out)
    return out[:limit].rstrip(" .") or "video"


@dataclass
class Download:
    id: str
    provider: str
    subject: str
    season: int
    episode: int
    title: str
    release: str                   # the release's name in the list
    path: Path
    size: int | None = None
    done: int = 0
    state: str = "queued"          # queued, downloading, complete, failed, cancelled
    error: str | None = None
    speed: float = 0.0             # bytes per second, recent
    seekable_source: bool | None = None
    started: float = field(default_factory=time.time)
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    _thread: threading.Thread | None = field(default=None, repr=False)

    def dto(self) -> dict:
        eta = None
        if self.state == "downloading" and self.size and self.speed > 0:
            eta = max(0, int((self.size - self.done) / self.speed))
        return {"download_id": self.id, "provider": self.provider, "subject": self.subject,
                "season": self.season, "episode": self.episode, "title": self.title, "release": self.release,
                "file": self.path.name, "size_bytes": self.size, "done_bytes": self.done, "state": self.state,
                "error": self.error, "speed_bps": round(self.speed), "eta_s": eta,
                "playable": self.state == "complete" or (self.state == "downloading" and self.done >= PLAYABLE_BYTES)}

    def sidecar(self) -> dict:
        return {"id": self.id, "provider": self.provider, "subject": self.subject, "season": self.season,
                "episode": self.episode, "title": self.title, "release": self.release, "size": self.size,
                "state": "complete" if self.state == "complete" else "partial"}


def download_id(provider: str, subject: str, season: int, episode: int, release: str) -> str:
    raw = f"{provider}\n{subject}\n{season}\n{episode}\n{release}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


class Downloads:
    def __init__(self, root: Path):
        self.root = root / "video"
        self._items: dict[str, Download] = {}
        self._lock = threading.Lock()
        self._loaded = False

    # ------------------------------------------------------------ listing
    def _load(self):
        """Downloads from earlier runs (their sidecars), once."""
        if self._loaded:
            return
        self._loaded = True
        if not self.root.is_dir():
            return
        for meta in self.root.glob("*/*.json"):
            try:
                m = json.loads(meta.read_text(encoding="utf-8"))
                path = meta.with_suffix("")
                if not path.is_file() or m.get("id") in self._items:
                    continue
                done = path.stat().st_size
                complete = m.get("state") == "complete"
                self._items[m["id"]] = Download(
                    id=m["id"], provider=m["provider"], subject=m["subject"], season=int(m["season"]),
                    episode=int(m["episode"]), title=m.get("title") or "", release=m.get("release") or path.name,
                    path=path, size=m.get("size"), done=done,
                    state="complete" if complete else "failed",
                    error=None if complete else "stopped before it finished; download it again to continue")
            except (OSError, ValueError, KeyError, TypeError):
                continue

    def list(self, provider: str | None = None, subject: str | None = None) -> list[dict]:
        with self._lock:
            self._load()
            items = [d for d in self._items.values()
                     if (provider is None or d.provider == provider) and (subject is None or d.subject == subject)]
        items.sort(key=lambda d: (d.state != "downloading", -d.started))
        return [d.dto() for d in items]

    def get(self, did: str) -> Download | None:
        with self._lock:
            self._load()
            return self._items.get(did)

    def active(self) -> int:
        return sum(1 for d in self._items.values() if d.state in ("queued", "downloading"))

    # ------------------------------------------------------------ start / stop
    def start(self, *, provider: str, subject: str, season: int, episode: int, title: str, release: str,
              url: str, headers: list, filename: str | None,
              refresh: Callable[[], tuple[str, list]] | None = None) -> Download:
        did = download_id(provider, subject, season, episode, release)
        with self._lock:
            self._load()
            d = self._items.get(did)
            if d is not None and (d.state in ("queued", "downloading", "complete")):
                return d
            if self.active() >= MAX_ACTIVE:
                raise RuntimeError(f"{MAX_ACTIVE} downloads are running already; wait for one to finish")
            name = safe_name(filename or release)
            if not re.search(r"\.(mkv|mp4|m4v|avi|webm|ts)$", name, re.I):
                name += ".mkv"
            folder = self.root / safe_name(title or "video", 80)
            if d is None:
                d = Download(id=did, provider=provider, subject=subject, season=season, episode=episode,
                             title=title, release=release, path=folder / name)
                self._items[did] = d
            d.state, d.error, d._cancel = "queued", None, threading.Event()
            d._thread = threading.Thread(target=self._work, args=(d, url, headers, refresh),
                                         name=f"download-{did}", daemon=True)
            d._thread.start()
            return d

    def cancel(self, did: str, *, delete: bool = False) -> bool:
        d = self.get(did)
        if d is None:
            return False
        d._cancel.set()
        if d._thread is not None:
            d._thread.join(timeout=10)
        if d.state in ("queued", "downloading"):
            d.state = "cancelled"
        if delete:
            for p in (d.path, d.path.with_name(d.path.name + ".json")):
                try:
                    p.unlink()
                except OSError:
                    pass
            try:
                d.path.parent.rmdir()          # only when empty: the title's other downloads stay
            except OSError:
                pass
            with self._lock:
                self._items.pop(did, None)
        return True

    # ------------------------------------------------------------ the transfer
    def _write_sidecar(self, d: Download):
        try:
            d.path.with_name(d.path.name + ".json").write_text(json.dumps(d.sidecar(), indent=1), encoding="utf-8")
        except OSError:
            pass

    def _work(self, d: Download, url: str, headers: list, refresh):
        d.path.parent.mkdir(parents=True, exist_ok=True)
        d.done = d.path.stat().st_size if d.path.exists() else 0
        d.state = "downloading"
        self._write_sidecar(d)
        attempts = 0
        while not d._cancel.is_set():
            try:
                if self._transfer(d, url, headers):
                    d.state, d.error = "complete", None
                    self._write_sidecar(d)
                    log.info("download %s complete: %s (%s bytes)", d.id, d.path, d.done)
                    return
                if d._cancel.is_set():
                    break
                raise OSError("the connection ended early")
            except (OSError, urllib.error.URLError) as e:
                attempts += 1
                log.warning("download %s: %s (attempt %s)", d.id, e, attempts)
                if attempts > RETRIES or d._cancel.is_set():
                    d.state, d.error = "failed", f"{e}"
                    self._write_sidecar(d)
                    return
                expired = isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404, 410)
                if expired and refresh is not None:
                    try:
                        url, headers = refresh()
                    except Exception as re_err:  # noqa: BLE001 - reported as the failure
                        d.state, d.error = "failed", f"the file's address expired and could not be renewed: {re_err}"
                        self._write_sidecar(d)
                        return
                time.sleep(min(30, 3 * attempts))
        d.state = "cancelled"
        self._write_sidecar(d)

    def _transfer(self, d: Download, url: str, headers: list) -> bool:
        """One connection. True when the file is complete."""
        offset = d.path.stat().st_size if d.path.exists() else 0
        h = {k: v for k, v in headers}
        h.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                   "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
        if offset:
            h["Range"] = f"bytes={offset}-"
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=60) as r:
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                raise OSError(f"the host answered with a page ({ctype}), not the file")
            ranged = r.status == 206
            d.seekable_source = ranged
            if ranged:
                total = r.headers.get("Content-Range", "").rpartition("/")[2]
                d.size = int(total) if total.isdigit() else d.size
                skip = 0
            else:
                length = r.headers.get("Content-Length")
                d.size = int(length) if length and length.isdigit() else d.size
                skip = offset            # the host ignored the range: read past what is saved
            self._write_sidecar(d)
            window_t, window_b = time.monotonic(), 0
            with open(d.path, "r+b" if d.path.exists() else "wb") as f:
                f.seek(offset)
                while not d._cancel.is_set():
                    chunk = r.read(CHUNK)
                    if not chunk:
                        break
                    if skip:
                        if len(chunk) <= skip:
                            skip -= len(chunk)
                            continue
                        chunk, skip = chunk[skip:], 0
                    f.write(chunk)
                    d.done += len(chunk)
                    window_b += len(chunk)
                    now = time.monotonic()
                    if now - window_t >= 2:
                        d.speed = window_b / (now - window_t)
                        window_t, window_b = now, 0
                        f.flush()
        if d._cancel.is_set():
            return False
        return d.size is None or d.done >= d.size

