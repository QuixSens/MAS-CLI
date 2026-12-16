"""Which poster / banner belongs to which show, remembered across restarts.

Library rows (Home, Continue Watching, History, watchlist, local files) carry
no artwork of their own. Whatever metadata the website sees on the way
(AniList lists, MovieBox posters) is remembered here per *show* key -
`anilist:<id>` or `moviebox:<provider>:<subject>`, never an episode's - in
cache\\web\\artwork.json. A show with no entry yet gets a lazy
`/api/v1/art/<media id>` URL that resolves it on first view; a show that could
not be resolved gets a short-lived negative entry so lists do not retry on
every load. Image bytes stay in `Images` (cache\\web\\img).
"""

from __future__ import annotations

import json
import re
import logging
import os
import threading
import time
from pathlib import Path

from .images import POSTER, THUMB, WIDE, Images, allowed

log = logging.getLogger("watchweb.artwork")

MAX_ENTRIES = 20_000


def _now() -> int:
    return int(time.time() * 1000)


YT_KEY = re.compile(r"youtube:([\w-]{11})")


class Artwork:
    def __init__(self, path: Path, images: Images):
        self.path, self.images = path, images
        self._d: dict[str, dict] | None = None      # loaded lazily
        self._dirty = False
        self._lock = threading.Lock()               # views run in a threadpool

    def _data(self) -> dict[str, dict]:
        if self._d is None:
            d = {}
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    d = {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}
            except (OSError, ValueError):
                pass                                # missing or corrupt: start over, it is only a cache
            self._d = d
        return self._d

    def _set(self, key: str, entry: dict):
        d = self._data()
        d.pop(key, None)
        d[key] = entry
        while len(d) > MAX_ENTRIES:
            d.pop(next(iter(d)))                    # oldest written first
        self._dirty = True

    def remember(self, key: str, poster: str | None, banner: str | None = None):
        poster = poster if poster and allowed(poster) else None
        banner = banner if banner and allowed(banner) else None
        if not poster and not banner:
            return
        with self._lock:
            old = self._data().get(key)
            if old and old.get("poster") == poster and old.get("banner") == banner and not old.get("miss_until"):
                return
            self._set(key, {"poster": poster, "banner": banner, "at": _now()})

    def miss(self, key: str, ttl_s: float):
        now = _now()
        with self._lock:
            self._set(key, {"poster": None, "banner": None, "at": now, "miss_until": now + int(ttl_s * 1000)})

    def lookup(self, key: str) -> dict | None:
        with self._lock:
            e = self._data().get(key)
        if e and (e.get("poster") or e.get("banner")):
            return e
        # A YouTube video's picture follows from its id, so every device has it, also for history it never played
        # itself (the remembered entries above exist only on the device that played the video).
        m = YT_KEY.fullmatch(key or "")
        if m:
            url = f"https://i.ytimg.com/vi/{m.group(1)}/hqdefault.jpg"
            return {"poster": url, "banner": url}
        return None

    def missing(self, key: str) -> bool:
        with self._lock:
            e = self._data().get(key)
        return bool(e and e.get("miss_until") and e["miss_until"] > _now()
                    and not (e.get("poster") or e.get("banner")))

    def lookup_any(self, keys) -> dict | None:
        """The first entry among a show's keys (its own, then the other sources' copies of it)."""
        for k in keys:
            e = self.lookup(k) if k else None
            if e is not None:
                return e
        return None

    def paths(self, key: str, show_id, resolvable: bool, alt_keys=()) -> tuple[str | None, str | None, str | None]:
        """(poster, wide, thumbnail) paths: sized image tokens when known, else lazy /api/v1/art URLs."""
        e = self.lookup_any((key, *alt_keys))
        if e is not None:
            poster, banner = e.get("poster") or e.get("banner"), e.get("banner") or e.get("poster")
            return (self.images.register(poster, POSTER), self.images.register(banner, WIDE),
                    self.images.register(poster, THUMB))
        if self.missing(key) or not resolvable:
            return None, None, None
        return f"/api/v1/art/{show_id}", f"/api/v1/art/{show_id}?v=banner", f"/api/v1/art/{show_id}?v=thumb"

    def flush(self):
        with self._lock:
            if not self._dirty or self._d is None:
                return
            text = json.dumps(self._d, separators=(",", ":"))
            self._dirty = False
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:                        # one writer at a time on the tmp file
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, self.path)
        except OSError as e:
            log.warning("could not save the artwork index: %s", e)
            with self._lock:
                self._dirty = True
