"""Artwork through the website's own origin (the page's CSP allows no other).

Only URLs the server itself took from metadata are ever fetched: views call
`register(url)` and hand the page an opaque token; `/api/v1/img/<token>`
serves only registered tokens. A URL must also be https on an allowed host,
the response must be an image under 6 MB, and redirects are not followed.
Files are cached under cache\\web\\img, so covers keep working offline.

Sizes: where the CDN offers renditions (TMDB's fixed widths, MovieBox's Aliyun
OSS resize) `register(url, width)` asks for one, so a 46 px History thumbnail
no longer downloads a 4 MB poster. The original URL stays the identity in the
artwork index; each size is its own token and file.

The cache is bounded (MAX_CACHE_BYTES, least recently used first); one
upstream request per token at a time; a definitive failure (404, not an
image) is remembered for an hour so lists do not ask again on every load.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

log = logging.getLogger("watchweb.images")

# AniList (anime), MovieBox posters (pbcdn / pbcdnw.aoneroom.com), 4KHDHub posters (TMDB).
ALLOWED_HOSTS = ("s4.anilist.co", "s1.anilist.co", "img.anili.st", "anilist.co", "aoneroom.com", "image.tmdb.org",
                 # film pages: Wikipedia posters / Wikimedia Commons photos, YouTube trailer stills
                 "upload.wikimedia.org", "i.ytimg.com",
                 # YouTube channel pictures
                 "yt3.googleusercontent.com",
                 # hub-site copies: the IMDb poster of the title their posts link
                 "m.media-amazon.com",
                 # Discover from Trakt (its CDN asks that images be cached by the server: this proxy does)
                 "walter-r2.trakt.tv")
MAX_BYTES = 6 * 1024 * 1024
TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif"}
MAX_CACHE_BYTES = 200 * 1024 * 1024
PRUNE_EVERY = 40                      # writes between cache size checks
TOUCH_AFTER_S = 86400                 # refresh a hit's mtime (its LRU age) at most once a day
FAIL_TTL_S = 3600
UA = "WatchTrackerLocal/1.0 (personal, non-commercial film tracker running on one PC)"

# Widths the page asks for: list thumbnails, poster cards, wide slots (hero, landscape cards).
THUMB, POSTER, WIDE = 185, 342, 780
_TMDB_WIDTHS = (92, 154, 185, 342, 500, 780)
_TMDB_PATH = re.compile(r"^/t/p/(?:w\d+|original)/")
_YT_STILL = re.compile(r"^/vi(?:_webp)?/([\w-]{11})/\w+\.(?:jpg|webp)$")
_IMDB_SIZE = re.compile(r"\._V1_[^/]*\.(jpg|png)$")


def allowed(url: str) -> bool:
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS) and not u.username


def sized(url: str, width: int | None) -> str:
    """The CDN's rendition of `url` at least `width` px wide; other URLs unchanged. Idempotent."""
    if not width:
        return url
    try:
        u = urlsplit(url)
    except ValueError:
        return url
    host = (u.hostname or "").lower()
    if host == "image.tmdb.org" and _TMDB_PATH.match(u.path):
        w = next((x for x in _TMDB_WIDTHS if x >= width), _TMDB_WIDTHS[-1])
        return urlunsplit(u._replace(path=_TMDB_PATH.sub(f"/t/p/w{w}/", u.path, count=1)))
    if host == "m.media-amazon.com" and _IMDB_SIZE.search(u.path):
        return urlunsplit(u._replace(path=_IMDB_SIZE.sub(lambda m: f"._V1_QL75_UX{int(width)}_.{m.group(1)}", u.path)))
    if host.endswith(".aoneroom.com") and u.path.startswith("/image/"):
        q = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True) if k != "x-oss-process"]
        q.append(("x-oss-process", f"image/resize,w_{int(width)}"))
        return urlunsplit(u._replace(query=urlencode(q, safe="/,")))
    if host == "i.ytimg.com" and width >= WIDE and (m := _YT_STILL.match(u.path)):
        # The full 16:9 picture: the listed one is small and has black bars above and below.
        return f"https://i.ytimg.com/vi/{m.group(1)}/maxresdefault.jpg"
    return url


class Images:
    def __init__(self, cache_dir: Path, max_bytes: int = MAX_CACHE_BYTES):
        self.dir = cache_dir
        self.max_bytes = max_bytes
        self._urls: dict[str, str] = {}
        self._lock = threading.Lock()
        self._client = None
        self._client_loop = None
        self._wikimedia = None
        self._inflight: dict[str, asyncio.Task] = {}
        self._failed: dict[str, float] = {}           # token -> until (definitive upstream failures)
        self._writes = 0

    def register(self, url: str | None, width: int | None = None) -> str | None:
        """Token path for an artwork URL from metadata (at a CDN size when offered), or None if not allowed."""
        if not url or not isinstance(url, str) or not allowed(url):
            return None
        url = sized(url, width)
        tok = hashlib.sha256(url.encode("utf-8")).hexdigest()[:40]
        with self._lock:
            if len(self._urls) > 50_000:
                self._urls.clear()
            self._urls[tok] = url
        return f"/api/v1/img/{tok}"

    def url_of(self, path: str | None) -> str | None:
        """The registered URL behind a token path from register() (to store it)."""
        if not path or not path.startswith("/api/v1/img/"):
            return None
        with self._lock:
            return self._urls.get(path.rsplit("/", 1)[1])

    def _cached(self, tok: str) -> tuple[bytes, str] | None:
        for ctype, ext in TYPES.items():
            p = self.dir / (tok + ext)
            try:
                data = p.read_bytes()
            except OSError:
                continue
            try:
                if time.time() - p.stat().st_mtime > TOUCH_AFTER_S:
                    os.utime(p)                       # recently used: last to be pruned
            except OSError:
                pass
            return data, ctype
        return None

    async def get(self, tok: str) -> tuple[bytes, str] | None:
        if not isinstance(tok, str) or len(tok) != 40 or any(c not in "0123456789abcdef" for c in tok):
            return None
        hit = self._cached(tok)
        if hit:
            return hit
        with self._lock:
            url = self._urls.get(tok)
        if url is None or not allowed(url) or self._failed.get(tok, 0) > time.time():
            return None
        # Many cards can show the same cover at once: one upstream request per token.
        loop = asyncio.get_running_loop()
        task = self._inflight.get(tok)
        if task is None or task.get_loop() is not loop:
            task = loop.create_task(self._fetch(tok, url))
            self._inflight[tok] = task
            task.add_done_callback(lambda t, tok=tok: self._inflight.pop(tok, None) if self._inflight.get(tok) is t else None)
        return await asyncio.shield(task)

    async def _fetch(self, tok: str, url: str) -> tuple[bytes, str] | None:
        import httpx   # anime-sh's dependency; only needed once artwork is shown
        loop = asyncio.get_running_loop()
        if self._client is None or self._client_loop is not loop:     # a client belongs to one event loop
            # Wikimedia asks for a descriptive User-Agent and throttles bursts (429): a film page shows many
            # posters and cast photos from upload.wikimedia.org at once, so at most two of those at a time.
            self._client = httpx.AsyncClient(timeout=15, follow_redirects=False, headers={"User-Agent": UA})
            self._client_loop = loop
            self._wikimedia = asyncio.Semaphore(2)
        host = (urlsplit(url).hostname or "").lower()
        gate = self._wikimedia if host == "upload.wikimedia.org" else contextlib.nullcontext()
        r = None
        async with gate:
            for attempt in (1, 2):                    # one retry for a dropped connection, a 5xx or a 429
                try:
                    r = await self._client.get(url)
                except httpx.HTTPError as e:
                    log.info("artwork fetch failed (attempt %s): %s", attempt, e)
                    r = None
                if r is not None and r.status_code < 500 and r.status_code != 429:
                    break
                if attempt == 1:
                    try:
                        wait = float(r.headers.get("retry-after") or 0) if r is not None and r.status_code == 429 else 0
                    except ValueError:
                        wait = 0
                    await asyncio.sleep(min(max(wait, 0.4 if r is None or r.status_code != 429 else 1.5), 3))
            if r is not None and r.status_code == 404 and url.endswith("/maxresdefault.jpg"):
                with contextlib.suppress(httpx.HTTPError):       # a video without the large one has this
                    r = await self._client.get(url.replace("/maxresdefault.jpg", "/hqdefault.jpg"))
        if r is None or r.status_code >= 500 or r.status_code == 429:
            return None                               # transient: the next request tries again
        ctype = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if r.status_code != 200 or ctype not in TYPES or len(r.content) > MAX_BYTES:
            self._failed[tok] = time.time() + FAIL_TTL_S
            if len(self._failed) > 5000:
                now = time.time()
                self._failed = {k: v for k, v in self._failed.items() if v > now}
            return None
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f"{tok}.part"
            tmp.write_bytes(r.content)
            os.replace(tmp, self.dir / (tok + TYPES[ctype]))
        except OSError as e:
            log.warning("could not cache artwork: %s", e)
        self._writes += 1
        if self._writes % PRUNE_EVERY == 0:
            await asyncio.to_thread(self.prune)
        return r.content, ctype

    def prune(self) -> int:
        """Keep the cache under max_bytes, deleting the least recently used files (down to 80 %)."""
        try:
            files = []
            for e in os.scandir(self.dir):
                if e.is_file():
                    st = e.stat()
                    files.append((st.st_mtime, st.st_size, e.path))
        except OSError:
            return 0
        total = sum(f[1] for f in files)
        if total <= self.max_bytes:
            return 0
        removed = 0
        for _, size, path in sorted(files):
            if total <= self.max_bytes * 0.8:
                break
            try:
                os.remove(path)
                total -= size
                removed += 1
            except OSError:
                pass
        log.info("artwork cache pruned: %s files removed", removed)
        return removed

    async def aclose(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None
