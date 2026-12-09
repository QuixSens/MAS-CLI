"""Frame previews of local video files, for titles no poster is known for.

A preview is one representative frame (ffmpeg's `thumbnail` filter picks the
most typical of a few dozen frames, which skips black frames and fades) taken
about a fifth of the way in, scaled to 480 px wide JPEG and cached under
cache\\web\\frames by path + size + modification time, so a file is decoded
once - and again only when the file itself changes. The source file is only
ever read. A file that cannot be decoded (missing, unreadable, an unsupported
codec, no video stream) is remembered for a day, so lists do not retry it on
every load; the page then shows its placeholder. At most two ffmpeg processes
run at a time.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import subprocess
import time
from pathlib import Path

log = logging.getLogger("watchweb.thumbs")

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
TIMEOUT_S = 45
FAIL_TTL_S = 86400
MAX_CACHE_BYTES = 150 * 1024 * 1024
WIDTH = 480
_DURATION = re.compile(rb"Duration:\s*(\d+):(\d{2}):(\d{2}(?:\.\d+)?)")


class Frames:
    def __init__(self, cache_dir: Path, ffmpeg: Path):
        self.dir, self.ffmpeg = cache_dir, ffmpeg
        self._sem: asyncio.Semaphore | None = None
        self._inflight: dict[str, asyncio.Task] = {}

    @property
    def available(self) -> bool:
        return self.ffmpeg.is_file()

    def _key(self, path: str) -> str | None:
        try:
            st = os.stat(path)
        except OSError:
            return None
        raw = f"{os.path.normcase(os.path.abspath(path))}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:40]

    def cached(self, path: str) -> bytes | None:
        key = self._key(path)
        if key is None:
            return None
        try:
            return (self.dir / f"{key}.jpg").read_bytes()
        except OSError:
            return None

    async def get(self, path: str, duration: float | None = None, *, key: str | None = None) -> bytes | None:
        """The JPEG preview of a video file, generating it on first use; None when there cannot be one.
        `key` names the cache entry for a file that is not on disk (a Drive file read over the local rclone
        server: its id + size + modification time)."""
        key = key or self._key(path)
        if key is None or not self.available:
            return None
        out = self.dir / f"{key}.jpg"
        try:
            return out.read_bytes()
        except OSError:
            pass
        fail = self.dir / f"{key}.fail"
        try:
            if time.time() - fail.stat().st_mtime < FAIL_TTL_S:
                return None
        except OSError:
            pass
        task = self._inflight.get(key)
        if task is None or task.get_loop() is not asyncio.get_running_loop():
            task = asyncio.get_running_loop().create_task(self._make(path, key, duration))
            self._inflight[key] = task
            task.add_done_callback(lambda t: self._inflight.pop(key, None) if self._inflight.get(key) is t else None)
        return await asyncio.shield(task)

    async def _make(self, path: str, key: str, duration: float | None) -> bytes | None:
        if self._sem is None:
            self._sem = asyncio.Semaphore(2)
        async with self._sem:
            return await asyncio.to_thread(self._make_sync, path, key, duration)

    def _make_sync(self, path: str, key: str, duration: float | None) -> bytes | None:
        self.dir.mkdir(parents=True, exist_ok=True)
        out, tmp = self.dir / f"{key}.jpg", self.dir / f"{key}.part.jpg"
        if not duration:
            duration = self.probe_duration(path)
        starts = [min(max(duration * 0.2, 5.0), max(duration - 5.0, 0.0))] if duration else [60.0]
        starts.append(0.0)                                   # short or unseekable files: the start
        for ss in starts:
            cmd = [str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                   "-ss", f"{ss:.2f}", "-i", path, "-map", "0:v:0", "-an", "-sn", "-dn",
                   "-vf", f"thumbnail=30,scale={WIDTH}:-2", "-frames:v", "1", "-c:v", "mjpeg", "-q:v", "4",
                   "-f", "image2", str(tmp)]
            try:
                r = subprocess.run(cmd, cwd=str(self.dir), capture_output=True, timeout=TIMEOUT_S,
                                   creationflags=NO_WINDOW)
            except (OSError, subprocess.TimeoutExpired) as e:
                log.info("frame preview of %s failed: %s", os.path.basename(path), e)
                break
            if r.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                os.replace(tmp, out)
                self._prune()
                return out.read_bytes()
            log.info("frame preview of %s at %.0fs: %s", os.path.basename(path), ss,
                     r.stderr.decode("utf-8", "replace").strip()[-300:] or f"exit {r.returncode}")
        try:
            tmp.unlink(missing_ok=True)
            (self.dir / f"{key}.fail").write_bytes(b"")
        except OSError:
            pass
        return None

    def probe_duration(self, path: str) -> float | None:
        """The container's duration (ffmpeg reads only the header), or None."""
        if not self.available:
            return None
        try:
            r = subprocess.run([str(self.ffmpeg), "-hide_banner", "-nostdin", "-i", path], capture_output=True,
                               timeout=20, creationflags=NO_WINDOW, cwd=str(self.dir) if self.dir.is_dir() else None)
        except (OSError, subprocess.TimeoutExpired):
            return None
        m = _DURATION.search(r.stderr)
        if not m:
            return None
        h, mi, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
        d = h * 3600 + mi * 60 + s
        return d if d > 1 else None

    def _prune(self):
        try:
            files = [(p.stat().st_mtime, p.stat().st_size, p) for p in self.dir.glob("*.jpg")]
        except OSError:
            return
        total = sum(s for _, s, _ in files)
        for _, size, p in sorted(files):
            if total <= MAX_CACHE_BYTES:
                break
            try:
                p.unlink()
                total -= size
            except OSError:
                pass
